import json
from unittest.mock import Mock

import pytest

from eureka.agent.planner import _TOOLS_BY_ID, parse_tool_proposal
from eureka.tasks.model_tool_executors import TOOL_EXECUTORS, ToolContext, execute_tool
from eureka.tools.calendar_tools import CALENDAR_CANCEL_TOOL, CALENDAR_MANAGE, CALENDAR_UPDATE_TOOL
from eureka.tools.gateway import CALENDAR_TODAY_TOOL
from eureka.tools.group_tools import CHAT_INBOX, MY_MENTIONS_TOOL, UNREAD_CHATS_TOOL
from eureka.tools.proposals import ToolProposal


def test_executor_registry_covers_planner_tool_ids():
    # These schemas emit one of several normalized operation IDs.
    composite_ids = {CALENDAR_MANAGE.tool_id, CHAT_INBOX.tool_id}
    direct_ids = set(_TOOLS_BY_ID) - composite_ids
    assert direct_ids | {CALENDAR_TODAY_TOOL} <= TOOL_EXECUTORS.keys()


_EVENT_DAYS = {"target_start_date": "2026-12-11", "target_end_date": "2026-12-11"}


@pytest.mark.parametrize(("tool", "arguments", "expected"), [
    (CALENDAR_MANAGE, {"action": "update", "offset_minutes": 30, **_EVENT_DAYS}, CALENDAR_UPDATE_TOOL),
    (CALENDAR_MANAGE, {"action": "cancel", **_EVENT_DAYS}, CALENDAR_CANCEL_TOOL),
    (CHAT_INBOX, {"kind": "mentions"}, MY_MENTIONS_TOOL),
    (CHAT_INBOX, {"kind": "unread"}, UNREAD_CHATS_TOOL),
])
def test_composite_planner_tools_emit_registered_executor_ids(tool, arguments, expected):
    body = {"choices": [{
        "finish_reason": "tool_calls",
        "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": tool.name, "arguments": json.dumps(arguments)},
        }]},
    }]}
    proposal = parse_tool_proposal(body, {tool.name: tool.tool_id})
    assert proposal.tool_id == expected
    assert proposal.tool_id in TOOL_EXECUTORS


def test_unregistered_proposal_returns_unsupported_without_using_context():
    context = Mock(spec_set=ToolContext)
    result, stream = execute_tool(context, ToolProposal("fixture.unregistered"))
    assert result.status == "Unsupported"
    assert stream is None
    assert context.mock_calls == []


def test_quoted_group_meeting_without_source_group_cannot_create_a_personal_event():
    from types import SimpleNamespace
    from uuid import uuid4

    from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL

    context = SimpleNamespace(
        caps=SimpleNamespace(calendar_write_enabled=True), source_group=None, credential_ref=uuid4(),
    )
    outcome, stream = execute_tool(context, ToolProposal(
        CALENDAR_PROPOSE_TOOL, calendar_request="fixture", calendar_invite_source_group=True,
    ))
    assert stream is None and outcome.status == "error"
    assert "无法确认原群" in outcome.render(False)[1]
