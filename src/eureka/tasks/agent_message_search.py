"""Bounded model-directed continuation of a scoped message search."""
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime
import logging
import re
from time import monotonic

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.planner import CALENDAR_ZONE, PlanningFailed
from eureka.agent.runtime import AgentDecision, AgentState, DecisionContext, Observation, run_read_loop
from eureka.agent.skills import group_summary_kind, is_review_request
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.dws_messages import MessageSearchHit
from eureka.tasks.agent_model_steps import checkpoint_observation, take_followup
from eureka.tasks.agent_policy import ExecutionMode
from eureka.tasks.agent_runtime import checkpoint_fixed_tool, require_tool_dispatch
from eureka.tasks.ai_card_stream import escape_card_markdown
from eureka.tasks.group_read import run_group_read
from eureka.tasks.group_messages_reply import unclassified_messages
from eureka.tasks.group_summary_model import classify_message_excerpts
from eureka.tools.gateway import MessageSearchOutcome, search_messages
from eureka.tools.group_tools import MESSAGE_SEARCH, REFERENCE_SEARCH, SCOPED_SEARCH
from eureka.workplace.entities import Candidate


_DECISION_REF = re.compile(r"(?<![A-Za-z0-9-])(?:ADR|DEC)-[0-9]{1,8}(?![A-Za-z0-9-])")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class MessageSearchAction:
    keyword: str
    start_date: date | None
    end_date: date | None
    group_ref: str | None = None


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


def _checkpoint_search(conn, lease, principal, cipher, credential_ref, step_no, call, *,
                       step_limit=MAX_AGENT_STEPS):
    def encode(outcome):
        payload = asdict(outcome)
        if outcome.date_range is not None:
            payload["date_range"] = [day.isoformat() for day in outcome.date_range]
        for hit in payload["hits"]:
            hit["occurred_at"] = hit["occurred_at"].isoformat()
        return payload

    return checkpoint_observation(
        conn, lease, principal, cipher, credential_ref, step_no, call,
        encode=encode, decode=_decode_search, failed=MessageSearchOutcome, step_limit=step_limit,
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
            reference_day=execution.received_at.astimezone(CALENDAR_ZONE).date(),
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


def execute_exact_group_search(conn, lease, execution, proposal, arguments, *, oauth, dws_mcp,
                               question_cipher, planner, stream):
    approved = dws_mcp.composed_group_ref if dws_mcp.composed_read_enabled else None

    def read(selected, group_ref):
        stream.start_step(escape_card_markdown(
            f"在群「{selected.group_query}」搜索消息：「{selected.message_keyword}」"
        ))
        result = observe_scoped_message_search(
            conn, oauth, lease, execution, selected, question_cipher, dws_mcp, group_ref=group_ref,
        )
        result = restrict_group_search_outcome(result, group_ref)
        if result.status in {"ok", "no_match", "partial"} and (
            result.keyword != selected.message_keyword
            or result.date_range != (selected.start_date, selected.end_date)
            or result.sender_name != (selected.message_sender or "")
            or any(hit.single_chat or not result.group_ref or hit.open_conversation_id != result.group_ref
                   for hit in result.hits)
        ):
            return MessageSearchOutcome("unavailable")
        return result

    result = run_group_read(execution, MESSAGE_SEARCH, proposal, read, group_ref=approved, fixed_arguments=arguments)
    if _review_reference(execution.question, result) is not None:
        result = replace(result, status="partial", review_unverified=True)
    return _finish_search(conn, lease, execution, result, dws_mcp, question_cipher, planner, ExecutionMode.SINGLE_STEP)


def execute_message_search(conn, lease, execution, proposal, *, oauth, dws_mcp, cipher, question_cipher,
                           planner, policy, stream):
    approved_group = dws_mcp.composed_group_ref if dws_mcp is not None and dws_mcp.composed_read_enabled else None
    if approved_group is not None and not proposal.group_query:
        return MessageSearchOutcome("unavailable")
    checkpoint_ready = execution.checkpoint is not None
    mode = policy.for_message_search(
        checkpoint_ready=checkpoint_ready, group_scoped=bool(proposal.group_query),
    )
    if mode is ExecutionMode.SINGLE_STEP and not checkpoint_ready:
        require_tool_dispatch(conn, lease, execution, cipher)
    reference_day = execution.received_at.astimezone(CALENDAR_ZONE).date()
    scope_hint = f"群「{proposal.group_query}」" if proposal.group_query else "可见会话"
    stream.start_step(escape_card_markdown(f"在{scope_hint}搜索消息：「{proposal.message_keyword}」"))
    if checkpoint_ready:
        result = search_with_followup(
            conn, lease, execution.principal, question_cipher, execution.credential_ref,
            planner=planner, question=execution.question, proposal=proposal, oauth=oauth, dws_mcp=dws_mcp,
            reference_day=reference_day, model_followup=mode is ExecutionMode.BOUNDED_LOOP,
            expected_group_ref=approved_group, step_budget=1 if mode is ExecutionMode.SINGLE_STEP else MAX_AGENT_STEPS,
            on_followup=lambda: stream.start_step("尝试用另一关键词在同一群继续搜索"),
        )
    else:
        def handle_direct_search(decision, _state):
            action = decision.action
            outcome = _search_with_telemetry(
                conn, oauth, lease, action.keyword, step_id=1,
                group_name=proposal.group_query, sender_name=proposal.message_sender,
                start_date=action.start_date, end_date=action.end_date,
                dws_mcp=dws_mcp, credential_ref=execution.credential_ref, reference_day=reference_day,
                expected_group_ref=action.group_ref,
            )
            outcome = restrict_group_search_outcome(outcome, approved_group)
            return Observation(outcome.status, outcome.status in {"ok", "no_match"}, outcome)

        state = run_read_loop(
            AgentState(execution.question, 1),
            AgentDecision(
                "direct", MESSAGE_SEARCH.tool_id,
                MessageSearchAction(proposal.message_keyword, proposal.start_date, proposal.end_date, approved_group),
            ),
            {MESSAGE_SEARCH.tool_id: handle_direct_search}, lambda _: None,
        )
        result = state.observations[0].payload
        if _review_reference(execution.question, result) is not None:
            result = replace(result, status="partial", review_unverified=True)
    return _finish_search(conn, lease, execution, result, dws_mcp, question_cipher, planner, mode)


def _finish_search(conn, lease, execution, result, dws_mcp, question_cipher, planner, mode):
    checkpoint_ready = execution.checkpoint is not None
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


def _select_scoped_search(planner, state, first, checkpoint, has_reference):
    hint = (
        "The complete search returned one recognized decision reference. "
        'The server holds it. To look it up, use keyword "decision-reference". '
        if has_reference else
        "The approved search was complete and returned zero results. Try a meaningfully different keyword "
        "in the same group when a plausible term exists. "
    )
    scoped_search = REFERENCE_SEARCH if has_reference else SCOPED_SEARCH

    def validate(selection):
        if any((selection.group_query, selection.message_sender, selection.start_date, selection.end_date)):
            raise PlanningFailed("follow-up must preserve the original search scope")
        if has_reference and selection.message_keyword != "decision-reference":
            raise PlanningFailed("follow-up must use the server's decision reference")

    return planner.select_read_tool(
        DecisionContext(state.goal, {"previous_keyword": first.keyword}), (scoped_search,),
        checkpoint=checkpoint, guidance=hint + "Use only a keyword. Do not change the group, sender, or dates.",
        phase="message_followup", validate=validate,
    )


def search_with_followup(conn, lease, principal, cipher, credential_ref, *, planner, question, proposal,
                         oauth, dws_mcp, on_followup, reference_day=None, model_followup=True,
                         step_budget=MAX_AGENT_STEPS, expected_group_ref=None):
    def handle_search(decision, state):
        action = decision.action
        step = len(state.observations) + 1
        result = _checkpoint_search(
            conn, lease, principal, cipher, credential_ref, step,
            lambda: _search_with_telemetry(
                conn, oauth, lease, action.keyword, step_id=step,
                group_name=proposal.group_query, sender_name=proposal.message_sender,
                start_date=action.start_date, end_date=action.end_date, dws_mcp=dws_mcp,
                credential_ref=credential_ref, expected_group_ref=action.group_ref, reference_day=reference_day,
            ),
        )
        result = restrict_group_search_outcome(result, expected_group_ref)
        return Observation(result.status, result.status in {"ok", "no_match"}, result)

    def decide(state):
        first = state.observations[-1].payload
        if not first.group_ref or not first.date_range:
            return None
        reference = _review_reference(state.goal, first)
        if first.status != "no_match" and reference is None:
            return None
        fixed_keyword = "decision-reference" if reference else {"评审结论": "评审"}.get(first.keyword)
        if not model_followup and fixed_keyword is None:
            return None
        checkpoint = take_followup(conn, lease, principal, cipher, credential_ref, model_dispatch=model_followup)
        if checkpoint is None:
            return None
        try:
            if model_followup:
                next_step = _select_scoped_search(planner, state, first, checkpoint, reference is not None)
            else:
                next_step = checkpoint_fixed_tool(checkpoint, MESSAGE_SEARCH, {"keyword": fixed_keyword})
        except PlanningFailed:
            return None
        if next_step is None:
            return None
        keyword = reference or next_step.message_keyword
        if keyword.casefold() == first.keyword.casefold():
            return None
        on_followup()
        return AgentDecision(
            "model" if model_followup else "workflow", MESSAGE_SEARCH.tool_id,
            MessageSearchAction(keyword, *first.date_range, group_ref=first.group_ref),
        )

    state = run_read_loop(
        AgentState(question, step_budget),
        AgentDecision(
            "direct", MESSAGE_SEARCH.tool_id,
            MessageSearchAction(proposal.message_keyword, proposal.start_date, proposal.end_date, expected_group_ref),
        ),
        {MESSAGE_SEARCH.tool_id: handle_search}, decide,
    )
    logger.info("agent_read_loop_finished", extra=log_fields(
        "agent_read_loop_finished", stop_reason=state.stop_reason,
        step_count=len(state.observations), remaining_steps=state.remaining_steps,
    ))
    first = state.observations[0].payload
    reference = _review_reference(question, first) if first.group_ref and first.date_range else None
    incomplete = replace(first, status="partial", review_unverified=True) if reference is not None else first
    if len(state.observations) == 1:
        return incomplete
    second = state.observations[-1].payload
    keyword = reference or second.keyword
    if reference is None:
        return second
    if second.status in {"no_match", "unavailable"}:
        return replace(incomplete, followup_keyword=keyword)
    if second.status not in {"ok", "partial"}:
        return second
    return merge_scoped_message_evidence(first, second, keyword)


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
