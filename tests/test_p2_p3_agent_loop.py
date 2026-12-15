"""Unit tests for P2 (dynamic tool disclosure & unified read loop) and P3 (unified NL decision)."""
from datetime import date, datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest
import requests

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.agent.runtime import AgentState, Observation
from eureka.agent.tool_availability import (
    disclose_group_chat_tools,
    disclose_group_followup_tools,
    disclose_private_tools,
    disclose_tools,
)
from eureka.identity.authorization import Principal
from eureka.tasks.group_intent import GroupRequest
from eureka.tasks.model_tool_executors import ToolCapabilities
from eureka.tasks.request_context import RequestContext
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL, CALENDAR_RANGE
from eureka.tools.todo_tools import TODO_LIST, TODO_MANAGE
from eureka.tools.gateway import (
    GROUP_DETAIL_TOOL,
    GROUP_MESSAGES_TOOL,
    GROUP_SEARCH_TOOL,
    MESSAGE_SEARCH_TOOL,
)
from eureka.tools.group_tools import (
    BOUND_GROUP_DETAIL,
    BOUND_GROUP_MESSAGES,
    BOUND_MESSAGE_SEARCH,
    GROUP_MESSAGES,
    GROUP_SEARCH,
    MESSAGE_SEARCH,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _streamed(payload: dict):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=200,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(side_effect=lambda **_: iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def _caps(**overrides) -> ToolCapabilities:
    defaults = dict(
        calendar_enabled=True,
        calendar_write_enabled=True,
        todo_read_enabled=True,
        todo_write_enabled=True,
        todo_manage_enabled=True,
        todo_mcp_enabled=False,
        dws_mcp_enabled=True,
        contact_search_enabled=True,
        group_search_enabled=True,
        group_messages_enabled=True,
        doc_search_enabled=True,
        meeting_invite_enabled=True,
        form_card_enabled=True,
    )
    defaults.update(overrides)
    return ToolCapabilities(**defaults)


def _dm_ctx(question: str) -> RequestContext:
    principal = Principal("T", "I", "user-A")
    lease = SimpleNamespace(
        tenant="T", installation="I", task_id=uuid4(),
        actor="user-A", conversation="dm-A", kind="private", bot_user_ref="bot-1",
    )
    return RequestContext.from_private(lease, principal, question, received_at=datetime(2026, 12, 15, 10, 0, tzinfo=SHANGHAI))


def _group_ctx(question: str, *, quote: str = "") -> RequestContext:
    principal = Principal("T", "I", "user-A")
    lease = SimpleNamespace(
        tenant="T", installation="I", task_id=uuid4(),
        actor="user-A", conversation="cid-grp-1", kind="group", bot_user_ref="bot-1",
    )
    req = GroupRequest("route", "cid-grp-1", question=question, quote=quote, message_id="m-q1" if quote else "")
    return RequestContext.from_group(lease, principal, req, received_at=datetime(2026, 12, 15, 10, 0, tzinfo=SHANGHAI))


def test_progressive_tool_disclosure_private_step0_vs_step2_vs_group_chat():
    caps = _caps()

    # Step 0 private chat: GROUP_SEARCH and MESSAGE_SEARCH visible; raw GROUP_MESSAGES hidden!
    dm_ctx = _dm_ctx("总结下测试群这周的内容")
    step0 = disclose_tools(dm_ctx, caps)
    step0_names = {t.name for t in step0}
    assert GROUP_SEARCH.name in step0_names
    assert MESSAGE_SEARCH.name in step0_names
    assert GROUP_MESSAGES.name not in step0_names

    # Step 2 private chat AFTER GROUP_SEARCH verified one group: dynamically discloses bound group tools!
    state = AgentState(
        dm_ctx.question,
        remaining_steps=1,
        observations=(Observation("ok", True, (GROUP_SEARCH_TOOL, object())),),
    )
    step2 = disclose_tools(dm_ctx, caps, state)
    assert step2 == [BOUND_GROUP_MESSAGES, BOUND_GROUP_DETAIL, BOUND_MESSAGE_SEARCH]
    # Bound tools NEVER allow the model to specify group_name (server pins verified group_id).
    assert "group_name" not in BOUND_GROUP_MESSAGES.parameters["properties"]
    assert "group_name" not in BOUND_GROUP_DETAIL.parameters["properties"]
    assert "group_name" not in BOUND_MESSAGE_SEARCH.parameters["properties"]
    assert disclose_group_followup_tools(group_messages_enabled=False) == []

    # Group chat Step 0: source_group_id already known -> skips GROUP_SEARCH, discloses bound-group actions!
    grp_no_quote = disclose_tools(_group_ctx("总结昨天讨论"), caps)
    grp_names = {t["function"]["name"] for t in grp_no_quote}
    assert GROUP_SEARCH.name not in grp_names
    assert "summarize_group_history" in grp_names
    assert "search_group_messages" in grp_names
    assert "read_group_detail" in grp_names
    assert "handoff_to_private" in grp_names
    assert "summarize_quote" not in grp_names

    # Group chat WITH quote: progressively discloses summarize_quote!
    grp_with_quote = disclose_tools(_group_ctx("总结一下", quote="周五发版"), caps)
    assert "summarize_quote" in {t["function"]["name"] for t in grp_with_quote}

    # Private bound-group resume omits handoff_to_private.
    private_resume = disclose_group_chat_tools(has_quote=False, private=True)
    assert "handoff_to_private" not in {t["function"]["name"] for t in private_resume}


def test_bound_group_tools_reject_group_name_and_parse_summarize_flag():
    prop = BOUND_GROUP_MESSAGES.parse_arguments({
        "start_date": "2026-12-14", "end_date": "2026-12-15", "summarize": True,
    })
    assert prop.tool_id == GROUP_MESSAGES_TOOL
    assert prop.group_query is None
    assert prop.start_date == date(2026, 12, 14) and prop.end_date == date(2026, 12, 15)
    assert prop.group_summarize is True

    with pytest.raises(ValueError):
        BOUND_GROUP_MESSAGES.parse_arguments({
            "group_name": "其他群", "start_date": "2026-12-14", "end_date": "2026-12-15",
        })
    with pytest.raises(ValueError):
        BOUND_MESSAGE_SEARCH.parse_arguments({"keyword": "上线", "group_name": "其他群"})
    assert BOUND_GROUP_DETAIL.parse_arguments({}).tool_id == GROUP_DETAIL_TOOL
    assert BOUND_MESSAGE_SEARCH.parse_arguments({"keyword": "上线"}).tool_id == MESSAGE_SEARCH_TOOL


def test_planner_decide_unifies_private_group_and_followup_decisions(monkeypatch):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    caps = _caps()

    # 1. Private Step 0 -> CALL_TOOL (GROUP_SEARCH) for natural-language "总结下测试群这周的内容"
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function", "function": {"name": GROUP_SEARCH.name, "arguments": '{"name":"测试群"}'},
        }]}}],
    })))
    dm_ctx = _dm_ctx("总结下测试群这周的内容")
    d1 = planner.decide(dm_ctx, caps=caps)
    assert d1.kind == "CALL_TOOL"
    assert d1.proposal.tool_id == GROUP_SEARCH_TOOL and d1.proposal.group_query == "测试群"

    # 2. Private Step 2 follow-up -> CALL_TOOL (BOUND_GROUP_MESSAGES with summarize=True)
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {
                "name": BOUND_GROUP_MESSAGES.name,
                "arguments": '{"start_date":"2026-12-14","end_date":"2026-12-15","summarize":true}',
            },
        }]}}],
    })))
    state = AgentState(dm_ctx.question, remaining_steps=1, observations=(Observation("ok", True, (GROUP_SEARCH_TOOL, object())),))
    d2 = planner.decide(
        dm_ctx, state, caps=caps,
        observations={"resolved_group_name": "测试群", "today_beijing": "2026-12-15"},
        checkpoint=lambda dispatch, parse: parse(dispatch()),
    )
    assert d2.kind == "CALL_TOOL"
    assert d2.proposal.tool_id == GROUP_MESSAGES_TOOL
    assert d2.proposal.group_summarize is True

    # 3. Private Step 2 follow-up -> FINISH when model decides no further read needed
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "stop", "message": {"content": "", "tool_calls": []}}],
    })))
    d_done = planner.decide(
        _dm_ctx("帮我找一下测试群"), state, caps=caps,
        observations={"resolved_group_name": "测试群"},
        checkpoint=lambda dispatch, parse: parse(dispatch()),
    )
    assert d_done.kind == "FINISH" and d_done.proposal is None

    # 4. Private Step 0 write tool -> PROPOSE_WRITE
    monkeypatch.setattr(requests, "post", Mock(return_value=_streamed({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {
                "name": "propose_my_calendar_event",
                "arguments": json.dumps({
                    "summary": "评审会", "is_all_day": False,
                    "start_at": "2026-12-16T15:00:00+08:00", "end_at": "2026-12-16T16:00:00+08:00",
                }, ensure_ascii=False),
            },
        }]}}],
    })))
    d_write = planner.decide(_dm_ctx("明天下午3点到4点建个评审会"), caps=caps)
    assert d_write.kind == "PROPOSE_WRITE" and d_write.proposal.tool_id == CALENDAR_PROPOSE_TOOL

    # 5. Group chat -> CALL_TOOL / CLARIFY / HANDOFF_PRIVATE / PROPOSE_WRITE via the SAME planner.decide()!
    for tool_name, arguments, expected_kind in [
        ("summarize_group_history", {"start_date": "2026-12-14", "end_date": "2026-12-15"}, "CALL_TOOL"),
        ("reply_in_group", {"reason": "greeting"}, "CLARIFY"),
        ("handoff_to_private", {"scope": "personal", "reason": "personal_data"}, "HANDOFF_PRIVATE"),
        ("schedule_whole_group_meeting", {}, "PROPOSE_WRITE"),
    ]:
        monkeypatch.setattr(planner._session, "post", Mock(return_value=Mock(
            status_code=200,
            json=lambda tn=tool_name, a=arguments: {"choices": [{"finish_reason": "tool_calls", "message": {
                "tool_calls": [{"type": "function", "function": {"name": tn, "arguments": json.dumps(a)}}],
            }}]},
        )))
        dg = planner.decide(_group_ctx("测试请求"), today=date(2026, 12, 15))
        assert dg.kind == expected_kind and dg.group_route is not None


def test_disclose_private_tools_no_longer_narrows_by_regex():
    # Even for "总结测试群讨论" or "找群：测试群", disclose_private_tools exposes ALL enabled capabilities
    # so the LLM makes the natural-language decision without regex pre-locking.
    tools = disclose_private_tools(
        calendar_enabled=True, group_search_enabled=True, group_messages_enabled=True,
        todo_read_enabled=True, todo_write_enabled=True, todo_manage_enabled=True,
    )
    names = {t.name for t in tools}
    assert {GROUP_SEARCH.name, MESSAGE_SEARCH.name, "check_my_chat_inbox",
            CALENDAR_RANGE.name, TODO_LIST.name, TODO_MANAGE.name} <= names
    assert "read_group_messages" not in names
