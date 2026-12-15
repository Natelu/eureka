"""Bind group message search and DWS Doc MCP document reads to bounded read composition."""
from dataclasses import replace

from eureka.agent.budget import MAX_COMPOSED_READ_STEPS
from eureka.agent.runtime import Observation
from eureka.tasks.agent_message_search import (
    merge_scoped_message_evidence, observe_scoped_message_search, restrict_group_search_outcome,
)
from eureka.tasks.composed_read import ReadHandler, execute_composed_read
from eureka.tasks.contact_read_reply import COMPOSED_GROUP_DOCUMENTS
from eureka.tasks.document_content import DocumentReadOutcome
from eureka.tasks.document_read_handlers import document_read_handlers
from eureka.tasks.evidence_comparison import compare_evidence
from eureka.tasks.group_messages_reply import format_message_search_reply
from eureka.tools.document_tools import DOCUMENT_CONTENT, DOCUMENT_SEARCH
from eureka.tools.gateway import MessageSearchOutcome
from eureka.tools.group_tools import MESSAGE_SEARCH


def _observation(tool, outcome):
    return Observation(outcome.status, outcome.status in {"ok", "no_match"}, (tool.tool_id, outcome))


def _group_context(result):
    return {
        "coverage": result.status,
        **{f"message_{index}": hit.snippet[:200] for index, hit in enumerate(result.hits[:8], 1)
           if result.group_ref and not hit.single_chat and hit.open_conversation_id == result.group_ref},
    }


def execute_group_document_read(conn, lease, execution, initial, *, oauth, dws_mcp, cipher, planner):
    def group_search(decision, state):
        action = decision.action
        previous = next((item.payload[1] for item in state.observations
                         if item.payload[0] == MESSAGE_SEARCH.tool_id), None)
        group_ref = dws_mcp.composed_group_ref
        if previous is not None:
            if (not previous.group_ref or not previous.date_range
                    or action.group_query or action.message_sender or action.start_date or action.end_date
                    or action.message_keyword.casefold() == previous.keyword.casefold()):
                return _observation(MESSAGE_SEARCH, MessageSearchOutcome("unavailable"))
            group_ref = previous.group_ref
            action = replace(
                action, group_query=initial.group_query, message_sender=initial.message_sender,
                start_date=previous.date_range[0], end_date=previous.date_range[1],
            )
        outcome = observe_scoped_message_search(
            conn, oauth, lease, execution, action, cipher, dws_mcp, group_ref=group_ref,
            step_no=len(state.observations) + 1, step_limit=MAX_COMPOSED_READ_STEPS,
        )
        outcome = restrict_group_search_outcome(outcome, group_ref)
        if (outcome.status in {"ok", "no_match", "partial"} and
                (not outcome.group_ref or (previous is not None and outcome.date_range != previous.date_range))):
            outcome = MessageSearchOutcome("unavailable")
        return _observation(MESSAGE_SEARCH, outcome)

    scoped_search = replace(
        MESSAGE_SEARCH, description="Try a different keyword in the already verified group, date, and sender scope.",
        parameters={"type": "object", "properties": {"keyword": MESSAGE_SEARCH.parameters["properties"]["keyword"]},
                    "required": ["keyword"], "additionalProperties": False},
    )
    handlers = {
        MESSAGE_SEARCH.tool_id: ReadHandler(
            scoped_search, group_search, _group_context,
            lambda state: len(state.observations) == 1 and bool(state.observations[0].payload[1].date_range),
        ),
        **document_read_handlers(conn, lease, execution, oauth=oauth, dws_mcp=dws_mcp, cipher=cipher),
    }
    state = execute_composed_read(conn, lease, execution, cipher, planner, initial, handlers)
    _, group = state.observations[0].payload
    document_search_result = None
    for tool_id, result in (item.payload for item in state.observations[1:]):
        if tool_id == MESSAGE_SEARCH.tool_id and result.status in {"ok", "partial"} and result.hits:
            group = merge_scoped_message_evidence(group, result, result.keyword)
        elif tool_id == DOCUMENT_SEARCH.tool_id:
            document_search_result = result
    if document_search_result is None:
        return group

    last = state.observations[-1]
    if last.status == "denied":
        return DocumentReadOutcome(
            "partial", (), execution.credential_ref, "composition_document_denied",
            group_evidence=format_message_search_reply(group, authorized=True),
            group_kind=COMPOSED_GROUP_DOCUMENTS,
        )

    preview_text = None
    status = document_search_result.status
    items = document_search_result.items
    if last.payload[0] == DOCUMENT_CONTENT.tool_id and last.status in {"ok", "partial"}:
        evidence = last.payload[1]
        preview = evidence.preview
        status = preview.status
        items = evidence.search.items
        preview_text = preview.text
        if dws_mcp.evidence_comparison_enabled and preview.status == "ok" and group.status == "ok":
            excerpts = tuple(value for key, value in _group_context(group).items() if key.startswith("message_"))
            conflict = compare_evidence(
                conn, lease, execution, cipher, planner, left=excerpts, right=preview_text,
            )
            if conflict is not None:
                preview_text += (
                    f"\n\n两项来源的说法存在冲突。群消息写的是「{conflict[0]}」，"
                    f"文档摘录写的是「{conflict[1]}」。目前无法确认哪一项是最终口径。"
                )
    elif last.status == "unavailable":
        return replace(group, status="partial", review_unverified=True)
    notice = None
    if preview_text is None and len(items) > 1:
        notice = "select_document_partial" if status == "partial" else "select_document"
    return DocumentReadOutcome(
        status, items, execution.credential_ref, notice, preview=preview_text,
        group_evidence=format_message_search_reply(group, authorized=True),
        group_kind=COMPOSED_GROUP_DOCUMENTS,
    )
