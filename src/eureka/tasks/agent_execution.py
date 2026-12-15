"""Unified read-only Agent Loop execution with progressive tool disclosure."""
from __future__ import annotations

from dataclasses import replace
from datetime import datetime
from hashlib import sha256
import json
import logging

from eureka.agent.budget import MAX_AGENT_STEPS, MAX_COMPOSED_READ_STEPS
from eureka.agent.planner import CALENDAR_ZONE, WEEKDAYS, PlanningFailed
from eureka.agent.runtime import AgentDecision, AgentState, Observation, run_read_loop
from eureka.agent.telemetry import log_fields
from eureka.agent.tool_availability import disclose_tools
from eureka.tasks.agent_directory import GroupReadOutcome, execute_directory_tool
from eureka.tasks.agent_message_search import observe_scoped_message_search
from eureka.tasks.agent_model_steps import take_followup
from eureka.tasks.ai_card_stream import escape_card_markdown
from eureka.tasks.group_history_summary import GroupHistoryOutcome, classify_group_history, read_group_history
from eureka.tasks.model_read_outcomes import group_detail_outcome
from eureka.tasks.request_context import RequestContext
from eureka.tools.gateway import (
    GROUP_DETAIL_TOOL,
    GROUP_MESSAGES_TOOL,
    GROUP_SEARCH_TOOL,
    MESSAGE_SEARCH_TOOL,
    GroupMessagesOutcome,
    read_group_detail,
)

logger = logging.getLogger(__name__)

_GROUP_FOLLOWUP_GUIDANCE = (
    "A single DingTalk group has already been verified by the server (see observations). "
    "The server pins that verified group ID automatically. "
    "If the user ONLY asked to find or check whether the group exists, stop and call NO tool. "
    "If the user wants to summarize, review, or read messages/discussions/content from this group over a time range "
    "(e.g. '总结下这周的内容', '昨天聊了什么', '最近3天的聊天记录'), call read_group_messages with inclusive "
    "Beijing dates (YYYY-MM-DD, up to 14 days, end_date <= today_beijing) and set summarize=true for summaries/recaps "
    "or summarize=false for raw message lists. "
    "If the user wants group members/owner/count, call read_group_detail. "
    "If the user wants to search messages by a specific keyword in this group, call search_group_messages."
)


def execute_group_read_loop(
    conn,
    lease,
    execution,
    request_ctx: RequestContext,
    initial_proposal,
    *,
    caps,
    oauth,
    dws_mcp,
    question_cipher,
    planner,
    stream,
    message_search_outcome_factory,
):
    """Run Step 1 group discovery + progressive Step 2 bound-group read via `run_read_loop`.

    Step 1 executes `search_visible_groups` under the step-1 observation checkpoint.
    Only if Step 1 resolves to a single visible group AND `group_messages_enabled` is true
    does the loop progressively disclose `BOUND_GROUP_MESSAGES` / `BOUND_GROUP_DETAIL` /
    `BOUND_MESSAGE_SEARCH` for Step 2, pinning `verified_group_id` server-side (skipping C06).
    """
    ref = execution.credential_ref
    step_limit = MAX_AGENT_STEPS
    now_local = (
        execution.received_at.astimezone(CALENDAR_ZONE)
        if isinstance(execution.received_at, datetime)
        else datetime.now(CALENDAR_ZONE)
    )
    today = now_local.date()

    verified_group: dict[str, str] = {}

    def observe_group_search(decision, _state):
        outcome, _ = execute_directory_tool(
            conn, lease, execution, decision.action, oauth=oauth, dws_mcp=dws_mcp,
            contact_enabled=caps.contact_search_enabled, group_enabled=caps.group_search_enabled,
            stream=stream, question_cipher=question_cipher, step_no=1, step_limit=step_limit,
        )
        if isinstance(outcome, GroupReadOutcome) and outcome.result.status == "resolved" and len(outcome.result.candidates) == 1:
            target = outcome.result.candidates[0]
            verified_group["id"] = target.ref
            verified_group["name"] = target.label
            verified_group["hint"] = target.hint or ""
            return Observation("ok", True, (GROUP_SEARCH_TOOL, outcome))
        status = outcome.result.status if isinstance(outcome, GroupReadOutcome) else "denied"
        return Observation(status, True, (GROUP_SEARCH_TOOL, outcome))

    def observe_bound_history(decision, _state):
        proposal = decision.action
        group_id = verified_group.get("id")
        group_name = verified_group.get("name", "")
        if not group_id or not caps.group_messages_enabled or proposal.start_date is None or proposal.end_date is None:
            return Observation("denied", True, (GROUP_MESSAGES_TOOL, GroupHistoryOutcome(GroupMessagesOutcome("denied"), ref)))
        if proposal.end_date > today:
            return Observation(
                "invalid_period", True,
                (GROUP_MESSAGES_TOOL, GroupHistoryOutcome(GroupMessagesOutcome("invalid_period", group_name), ref)),
            )
        bound = replace(proposal, group_query=group_name)
        span = (
            bound.start_date.isoformat()
            if bound.start_date == bound.end_date
            else f"{bound.start_date.isoformat()} 至 {bound.end_date.isoformat()}"
        )
        if stream is not None:
            stream.start_step(escape_card_markdown(f"读取群历史消息：{group_name}（{span}）"))
        outcome = read_group_history(
            conn, lease, execution, bound, oauth=oauth, dws_mcp=dws_mcp,
            question_cipher=question_cipher, expected_group_ref=group_id,
            group_id=group_id, step_no=2, step_limit=step_limit,
        )
        if bound.group_summarize and dws_mcp is not None and dws_mcp.group_summary_model_enabled:
            outcome = classify_group_history(
                conn, lease, execution, outcome, planner=planner, question_cipher=question_cipher,
                step_no=3, step_limit=MAX_COMPOSED_READ_STEPS,
            )
        wrapped = GroupHistoryOutcome(outcome, ref, summarize=bound.group_summarize)
        return Observation(outcome.status, outcome.status in {"ok", "no_match"}, (GROUP_MESSAGES_TOOL, wrapped))

    def observe_bound_detail(_decision, _state):
        group_id = verified_group.get("id")
        group_name = verified_group.get("name", "")
        if not group_id or not caps.group_messages_enabled:
            return Observation("denied", True, (GROUP_DETAIL_TOOL, None))
        if stream is not None:
            stream.start_step(escape_card_markdown(f"查询群详情与成员：{group_name}"))
        detail = read_group_detail(
            conn, oauth, lease, conversation_id=group_id, dws_mcp=dws_mcp, credential_ref=ref,
        )
        if not detail.group_name and group_name:
            detail = replace(detail, group_name=group_name)
        wrapped = group_detail_outcome(detail, ref)
        return Observation(detail.status, detail.status in {"ok", "no_match"}, (GROUP_DETAIL_TOOL, wrapped))

    def observe_bound_search(decision, _state):
        group_id = verified_group.get("id")
        group_name = verified_group.get("name", "")
        proposal = decision.action
        if not group_id or not caps.group_messages_enabled or not proposal.message_keyword:
            return Observation("denied", True, (MESSAGE_SEARCH_TOOL, None))
        bound = replace(proposal, group_query=group_name)
        if stream is not None:
            stream.start_step(escape_card_markdown(f"在群「{group_name}」搜索消息：「{bound.message_keyword}」"))
        outcome = observe_scoped_message_search(
            conn, oauth, lease, execution, bound, question_cipher, dws_mcp,
            group_ref=group_id, step_no=2, step_limit=step_limit,
        )
        wrapped = message_search_outcome_factory(outcome, ref)
        return Observation(outcome.status, outcome.status in {"ok", "no_match"}, (MESSAGE_SEARCH_TOOL, wrapped))

    def decide(state: AgentState):
        if len(state.observations) != 1 or not verified_group.get("id"):
            return None
        if execution.checkpoint is None or planner is None or not callable(getattr(type(planner), "decide", None)):
            return None
        followup_tools = disclose_tools(request_ctx, caps, state)
        if not followup_tools:
            return None
        facts = {
            "resolved_group_name": verified_group["name"],
            "resolved_group_hint": verified_group["hint"],
            "today_beijing": today.isoformat(),
            "weekday_beijing": WEEKDAYS[today.weekday()],
        }
        evidence_key = sha256(json.dumps(facts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        step_checkpoint = take_followup(
            conn, lease, execution.principal, question_cipher, ref,
            observation_key=evidence_key, step_no=2, step_limit=step_limit,
        )
        if step_checkpoint is None:
            return None
        try:
            decision = planner.decide(
                request_ctx,
                state,
                tools=followup_tools,
                observations=facts,
                checkpoint=step_checkpoint,
                guidance=_GROUP_FOLLOWUP_GUIDANCE,
                phase="group_progressive_read",
            )
        except PlanningFailed:
            return None
        if decision.kind != "CALL_TOOL" or decision.proposal is None:
            return None
        logger.info("progressive_group_decision", extra=log_fields(
            "agent_tool_decision", tool_id=decision.proposal.tool_id, step_id=2, decision_source="model",
        ))
        return AgentDecision("model", decision.proposal.tool_id, decision.proposal)

    handlers = {
        GROUP_SEARCH_TOOL: observe_group_search,
        GROUP_MESSAGES_TOOL: observe_bound_history,
        GROUP_DETAIL_TOOL: observe_bound_detail,
        MESSAGE_SEARCH_TOOL: observe_bound_search,
    }
    state = run_read_loop(
        AgentState(request_ctx.question, remaining_steps=2),
        AgentDecision("model", initial_proposal.tool_id, initial_proposal),
        handlers,
        decide,
    )
    logger.info("progressive_group_loop_finished", extra=log_fields(
        "agent_loop_finished", stop_reason=state.stop_reason,
        step_count=len(state.observations), remaining_steps=state.remaining_steps,
    ))
    _, final_outcome = state.observations[-1].payload
    if final_outcome is None:
        _, final_outcome = state.observations[0].payload
    return final_outcome, stream
