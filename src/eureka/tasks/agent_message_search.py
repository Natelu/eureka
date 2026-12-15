"""Checkpointed scoped message search and evidence merging for the unified Agent Loop."""
from dataclasses import asdict, replace
from datetime import date, datetime
import logging
from time import monotonic

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.planner import CALENDAR_ZONE
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_messages import MessageSearchHit, visible_message_hits
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tools.gateway import MessageSearchOutcome, search_messages
from eureka.tools.group_tools import MESSAGE_SEARCH
from eureka.workplace.entities import Candidate


logger = logging.getLogger(__name__)


def _search_with_telemetry(conn, oauth, lease, keyword, *, step_id, **scope):
    started = monotonic()
    result = search_messages(conn, oauth, lease, keyword, **scope)
    logger.info("group_message_search", extra=log_fields(
        "agent_tool_result", tool_id=MESSAGE_SEARCH.tool_id, step_id=step_id,
        tool_call_id=f"{lease.task_id}:{step_id}", outcome=result.status,
        elapsed_ms=int((monotonic() - started) * 1000),
    ))
    return result


def _decode_search(saved, *, bot_conversation_id=None):
    if saved["date_range"] is not None:
        saved["date_range"] = tuple(date.fromisoformat(value) for value in saved["date_range"])
    saved["group_candidates"] = tuple(Candidate(**item) for item in saved["group_candidates"])
    hits = tuple(
        MessageSearchHit(**{**item, "msg_types": frozenset(item.get("msg_types", ())), "occurred_at": datetime.fromisoformat(item["occurred_at"])})
        for item in saved["hits"]
    )
    # Older checkpoints may contain questions from the bot DM.
    saved["hits"] = visible_message_hits(hits, bot_conversation_id=bot_conversation_id)
    if hits and not saved["hits"] and saved["status"] == "ok":
        saved["status"] = "no_match"
    saved["conflicting_keys"] = tuple(tuple(key) for key in saved.get("conflicting_keys", ()))
    saved["followup_message_ids"] = tuple(saved.get("followup_message_ids", ()))
    saved["summary_labels"] = tuple(tuple(entry) for entry in saved.get("summary_labels", ()))
    saved.pop("review_summary", None)
    return MessageSearchOutcome(**saved)


def _checkpoint_search(conn, lease, principal, cipher, credential_ref, step_no, call, *,
                       step_limit=MAX_AGENT_STEPS):
    def encode(outcome):
        payload = asdict(outcome)
        if outcome.date_range is not None:
            payload["date_range"] = [day.isoformat() for day in outcome.date_range]
        for hit in payload["hits"]:
            hit["msg_types"] = sorted(hit["msg_types"])
            hit["occurred_at"] = hit["occurred_at"].isoformat()
        return payload

    return checkpoint_observation(
        conn, lease, principal, cipher, credential_ref, step_no, call,
        encode=encode, decode=lambda saved: _decode_search(
            saved, bot_conversation_id=lease.conversation if lease.kind == "private" else None,
        ),
        failed=MessageSearchOutcome, step_limit=step_limit,
    )


def observe_scoped_message_search(conn, oauth, lease, execution, proposal, question_cipher, dws_mcp, *,
                                  step_no=1, step_limit=MAX_AGENT_STEPS, group_ref=None):
    return _checkpoint_search(
        conn, lease, execution.principal, question_cipher, execution.credential_ref, step_no,
        lambda: _search_with_telemetry(
            conn, oauth, lease, proposal.message_keyword, step_id=step_no, group_name=proposal.group_query,
            dws_mcp=dws_mcp, credential_ref=execution.credential_ref,
            sender_name=proposal.message_sender, start_date=proposal.start_date, end_date=proposal.end_date,
            expected_group_ref=group_ref,
            reference_day=execution.received_at.astimezone(CALENDAR_ZONE).date(), received_at=execution.received_at,
        ),
        step_limit=step_limit,
    )


def restrict_group_search_outcome(outcome, allowed_group):
    if allowed_group is None:
        return outcome
    if outcome.group_candidates or (outcome.status in {"ok", "no_match", "partial"}
                                    and outcome.group_ref != allowed_group):
        return MessageSearchOutcome("unavailable")
    return outcome


def merge_scoped_message_evidence(first, second, keyword):
    """Keep both searches' evidence and drop incompatible versions of one message."""
    if second.group_ref != first.group_ref or second.date_range != first.date_range:
        return MessageSearchOutcome("unavailable")
    hits = dict.fromkeys((*first.conflicting_keys, *second.conflicting_keys))
    for hit in (*first.hits, *second.hits):
        key = (hit.open_conversation_id, hit.open_message_id)
        if key not in hits:
            hits[key] = hit
        elif hits[key] != hit:
            hits[key] = None
    conflicting = any(hit is None for hit in hits.values())
    visible = (hit for hit in hits.values() if hit is not None)
    return replace(
        first, status="partial" if conflicting or first.status == "partial" else second.status, followup_keyword=keyword,
        followup_message_ids=tuple(hit.open_message_id for hit in second.hits),
        review_unverified=conflicting,
        hits=tuple(sorted(visible, key=lambda hit: hit.occurred_at, reverse=True)),
    )
