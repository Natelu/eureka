"""Read one explicitly named group's messages through the unified Agent Loop."""
from dataclasses import asdict, dataclass, field, replace
from datetime import date, datetime
import logging
from time import monotonic
from uuid import UUID

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.telemetry import log_fields
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.group_messages_reply import unclassified_messages
from eureka.tasks.group_summary_model import MAX_CLASSIFIED_MESSAGES, classify_message_excerpts
from eureka.tools.gateway_messages import GroupMessagesOutcome, read_group_messages
from eureka.tools.group_tools import GROUP_MESSAGES
from eureka.workplace.entities import Candidate
from eureka.workplace.retrieval import Evidence, SearchScope

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GroupHistoryOutcome:
    outcome: GroupMessagesOutcome = field(repr=False)
    credential_ref: UUID = field(repr=False)
    summarize: bool = False


def _encode(outcome):
    payload = asdict(outcome)
    if outcome.date_range is not None:
        payload["date_range"] = [day.isoformat() for day in outcome.date_range]
    for item in payload["messages"]:
        if item["occurred_at"] is not None:
            item["occurred_at"] = item["occurred_at"].isoformat()
    return payload


def _decode(saved):
    if saved["date_range"] is not None:
        saved["date_range"] = tuple(date.fromisoformat(day) for day in saved["date_range"])
    saved["group_candidates"] = tuple(Candidate(**item) for item in saved["group_candidates"])
    for item in saved["messages"]:
        item["scope"] = SearchScope(**item["scope"])
        if item["occurred_at"] is not None:
            item["occurred_at"] = datetime.fromisoformat(item["occurred_at"])
    saved["messages"] = tuple(Evidence(**item) for item in saved["messages"])
    saved["summary_labels"] = tuple(tuple(entry) for entry in saved["summary_labels"])
    return GroupMessagesOutcome(**saved)


def classify_group_history(conn, lease, execution, outcome, *, planner, question_cipher,
                           step_no=2, step_limit=MAX_AGENT_STEPS):
    if outcome.status not in {"ok", "partial"}:
        return outcome
    candidates = unclassified_messages(outcome.messages, "discussion")[-MAX_CLASSIFIED_MESSAGES:]
    if not candidates or any(item.scope != candidates[0].scope for item in candidates):
        return outcome
    labels = classify_message_excerpts(
        conn, lease, execution, planner=planner, question_cipher=question_cipher,
        group_ref=candidates[0].scope.container_ref, excerpts=((item.resource_ref, item.snippet) for item in candidates),
        step_no=step_no, step_limit=step_limit,
    )
    return replace(outcome, summary_labels=labels)


def read_group_history(conn, lease, execution, proposal, *, oauth, dws_mcp, question_cipher,
                       expected_group_ref=None, group_id=None, step_no=1, step_limit=MAX_AGENT_STEPS):
    request = [proposal.group_query, proposal.start_date.isoformat(), proposal.end_date.isoformat(),
               expected_group_ref, group_id]

    def observe():
        started = monotonic()
        outcome = read_group_messages(
            conn, oauth, lease, proposal.group_query or "", proposal.start_date, proposal.end_date,
            dws_mcp=dws_mcp, credential_ref=execution.credential_ref, expected_group_ref=expected_group_ref,
            group_id=group_id,
        )
        logger.info("group_history_read", extra=log_fields(
            "agent_tool_result", tool_id=GROUP_MESSAGES.tool_id, step_id=step_no,
            tool_call_id=f"{lease.task_id}:{step_no}", outcome=outcome.status,
            elapsed_ms=int((monotonic() - started) * 1000),
        ))
        return outcome

    def encode(outcome):
        return {"tool": GROUP_MESSAGES.tool_id, "request": request, "outcome": _encode(outcome)}

    def decode(saved):
        if (saved.get("tool"), saved.get("request")) != (GROUP_MESSAGES.tool_id, request):
            return GroupMessagesOutcome("unavailable")
        return _decode(saved["outcome"])

    if execution.checkpoint is None:
        return observe()
    return checkpoint_observation(
        conn, lease, execution.principal, question_cipher, execution.credential_ref, step_no, observe,
        encode=encode, decode=decode, failed=GroupMessagesOutcome, step_limit=step_limit,
    )
