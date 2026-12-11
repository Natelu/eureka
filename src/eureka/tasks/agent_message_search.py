"""Bounded model-directed continuation of a scoped message search."""
from dataclasses import asdict, replace
from datetime import date, datetime
import json
import logging
import re
from time import monotonic

from eureka.agent.planner import CALENDAR_ZONE, PlanningFailed, parse_tool_proposal
from eureka.agent.skills import group_summary_kind, is_review_request
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_messages import MessageSearchHit
from eureka.tasks.agent_model_steps import checkpoint_observation, take_followup
from eureka.tasks.agent_policy import ExecutionMode
from eureka.tasks.agent_runtime import require_tool_dispatch
from eureka.tasks.ai_card_stream import escape_card_markdown
from eureka.tasks.group_messages_reply import unclassified_messages
from eureka.tasks.group_summary_model import classify_message_excerpts
from eureka.tools.gateway import MessageSearchOutcome, search_messages
from eureka.tools.group_tools import MESSAGE_SEARCH
from eureka.tools.registry import admitted_tools
from eureka.workplace.entities import Candidate


_DECISION_REF = re.compile(r"(?<![A-Za-z0-9-])(?:ADR|DEC)-[0-9]{1,8}(?![A-Za-z0-9-])")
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


def _review_reference(question, first):
    if first.status != "ok" or not is_review_request(question):
        return None
    refs = {ref for hit in first.hits for ref in _DECISION_REF.findall(hit.snippet)}
    return next(iter(refs)) if len(refs) == 1 else None


def _decode_search(saved):
    if saved["date_range"] is not None:
        saved["date_range"] = tuple(date.fromisoformat(value) for value in saved["date_range"])
    saved["group_candidates"] = tuple(Candidate(**item) for item in saved["group_candidates"])
    saved["hits"] = tuple(
        MessageSearchHit(**{**item, "occurred_at": datetime.fromisoformat(item["occurred_at"])})
        for item in saved["hits"]
    )
    saved["conflicting_keys"] = tuple(tuple(key) for key in saved.get("conflicting_keys", ()))
    saved["followup_message_ids"] = tuple(saved.get("followup_message_ids", ()))
    saved["summary_labels"] = tuple(tuple(entry) for entry in saved.get("summary_labels", ()))
    saved.pop("review_summary", None)
    return MessageSearchOutcome(**saved)


def _checkpoint_search(conn, lease, principal, cipher, credential_ref, step_no, call):
    def encode(outcome):
        payload = asdict(outcome)
        if outcome.date_range is not None:
            payload["date_range"] = [day.isoformat() for day in outcome.date_range]
        for hit in payload["hits"]:
            hit["occurred_at"] = hit["occurred_at"].isoformat()
        return payload

    return checkpoint_observation(
        conn, lease, principal, cipher, credential_ref, step_no, call,
        encode=encode, decode=_decode_search, failed=MessageSearchOutcome,
    )


def search_message_for_todo(conn, oauth, lease, execution, proposal, question_cipher, dws_mcp, *, group_ref=None):
    return _checkpoint_search(
        conn, lease, execution.principal, question_cipher, execution.credential_ref, 1,
        lambda: _search_with_telemetry(
            conn, oauth, lease, proposal.message_keyword, step_id=1, group_name=proposal.group_query,
            dws_mcp=dws_mcp, credential_ref=execution.credential_ref,
            sender_name=proposal.message_sender, start_date=proposal.start_date, end_date=proposal.end_date,
            expected_group_ref=group_ref,
            reference_day=execution.received_at.astimezone(CALENDAR_ZONE).date(),
        ),
    )

def execute_message_search(conn, lease, execution, proposal, *, oauth, dws_mcp, cipher, question_cipher,
                           planner, policy, stream):
    checkpoint_ready = execution.checkpoint is not None
    mode = policy.for_message_search(
        checkpoint_ready=checkpoint_ready, group_scoped=bool(proposal.group_query),
    )
    if mode is ExecutionMode.SINGLE_STEP and not checkpoint_ready:
        require_tool_dispatch(conn, lease, execution, cipher)
    reference_day = execution.received_at.astimezone(CALENDAR_ZONE).date()
    scope_hint = f"群「{proposal.group_query}」" if proposal.group_query else "可见会话"
    stream.start_step(escape_card_markdown(f"在{scope_hint}搜索消息：「{proposal.message_keyword}」"))
    if mode is not ExecutionMode.SINGLE_STEP:
        result = search_with_followup(
            conn, lease, execution.principal, question_cipher, execution.credential_ref,
            planner=planner, question=execution.question, proposal=proposal, oauth=oauth, dws_mcp=dws_mcp,
            reference_day=reference_day, model_followup=mode is ExecutionMode.BOUNDED_LOOP,
            on_followup=lambda: stream.start_step("尝试用另一关键词在同一群继续搜索"),
        )
    else:
        def search():
            return _search_with_telemetry(
                conn, oauth, lease, proposal.message_keyword, step_id=1,
                group_name=proposal.group_query, sender_name=proposal.message_sender,
                start_date=proposal.start_date, end_date=proposal.end_date,
                dws_mcp=dws_mcp, credential_ref=execution.credential_ref, reference_day=reference_day,
            )

        result = (_checkpoint_search(
            conn, lease, execution.principal, question_cipher, execution.credential_ref, 1, search,
        ) if checkpoint_ready else search())
        if _review_reference(execution.question, result) is not None:
            result = replace(result, status="partial", review_unverified=True)
    if result.group_ref:
        result = replace(result, summary_kind=group_summary_kind(execution.question))
    if (checkpoint_ready and dws_mcp is not None and dws_mcp.group_summary_model_enabled and result.summary_kind
            and result.status in {"ok", "partial"} and result.date_range is not None
            and all(hit.open_conversation_id == result.group_ref and not hit.single_chat for hit in result.hits)):
        excerpts = unclassified_messages(result.hits, result.summary_kind)
        labels = classify_message_excerpts(
            conn, lease, execution, planner=planner, question_cipher=question_cipher, group_ref=result.group_ref,
            excerpts=((hit.open_message_id, hit.snippet) for hit in excerpts),
        )
        result = replace(result, summary_labels=labels)
    logger.info("group_message_search_finished", extra=log_fields(
        "message_search_finished", mode=mode.value, outcome=result.status, evidence_count=len(result.hits),
    ))
    return result


def _fixed_followup(checkpoint, keyword):
    def selection():
        return {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": MESSAGE_SEARCH.name, "arguments": json.dumps({"keyword": keyword})},
        }]}}]}

    return checkpoint(selection, lambda body: parse_tool_proposal(body, admitted_tools(MESSAGE_SEARCH)))


def search_with_followup(conn, lease, principal, cipher, credential_ref, *, planner, question, proposal,
                         oauth, dws_mcp, on_followup, reference_day=None, model_followup=True):
    def search(step_id, keyword, start_date, end_date, expected_group_ref=None):
        return _search_with_telemetry(
            conn, oauth, lease, keyword, step_id=step_id,
            group_name=proposal.group_query, sender_name=proposal.message_sender,
            start_date=start_date, end_date=end_date, dws_mcp=dws_mcp, credential_ref=credential_ref,
            expected_group_ref=expected_group_ref, reference_day=reference_day,
        )

    first = _checkpoint_search(
        conn, lease, principal, cipher, credential_ref, 1,
        lambda: search(1, proposal.message_keyword, proposal.start_date, proposal.end_date),
    )
    if not first.group_ref or not first.date_range:
        return first
    reference = _review_reference(question, first)
    if first.status != "no_match" and reference is None:
        return first
    incomplete = replace(first, status="partial", review_unverified=True) if reference is not None else first
    fixed_keyword = "decision-reference" if reference else {"评审结论": "评审"}.get(first.keyword)
    if not model_followup and fixed_keyword is None:
        return incomplete
    checkpoint = take_followup(conn, lease, principal, cipher, credential_ref, model_dispatch=model_followup)
    if checkpoint is None:
        return incomplete
    try:
        if model_followup:
            next_step = planner.plan_message_search_followup(
                question, previous_keyword=first.keyword, checkpoint=checkpoint, has_reference=reference is not None,
            )
        else:
            next_step = _fixed_followup(checkpoint, fixed_keyword)
    except PlanningFailed:
        return incomplete
    if next_step is None:
        return incomplete
    keyword = reference or next_step.message_keyword
    if keyword.casefold() == first.keyword.casefold():
        return incomplete
    on_followup()
    second = _checkpoint_search(
        conn, lease, principal, cipher, credential_ref, 2,
        lambda: search(2, keyword, *first.date_range, expected_group_ref=first.group_ref),
    )
    if reference is None:
        return second
    if second.status in {"no_match", "unavailable"}:
        return replace(incomplete, followup_keyword=keyword)
    if second.status not in {"ok", "partial"}:
        return second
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
        first, status="partial" if conflicting else second.status, followup_keyword=keyword,
        followup_message_ids=tuple(hit.open_message_id for hit in second.hits),
        review_unverified=conflicting,
        hits=tuple(sorted(visible, key=lambda hit: hit.occurred_at, reverse=True)),
    )
