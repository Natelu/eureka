"""Unit tests for C07 historical group message retrieval, planning, and formatting."""
from datetime import date, datetime, time, timedelta, timezone
import json
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DwsMcpSettings,
    IM_MESSAGES_MCP_URL,
)
from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource,
    MAX_MESSAGE_HISTORY_DAYS,
    MESSAGE_PAGE_BUDGET,
    MESSAGE_PAGE_SIZE,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.group_messages_reply import MAX_DISPLAYED_MESSAGES, format_group_messages_reply
from eureka.tools.gateway_messages import GROUP_MESSAGES_TOOL, GroupMessagesOutcome
from eureka.tools.group_tools import (
    GROUP_MESSAGES,
    direct_lookup_kind,
    is_group_lookup_request,
)
from eureka.workplace.entities import Candidate
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import Evidence, SearchRequest, SearchScope, retrieve

SHANGHAI = ZoneInfo("Asia/Shanghai")
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


def _resp(payload, *, status=200):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=status,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(return_value=iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def _mcp_resp(inner, *, req_id=1):
    return _resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}],
        },
    })


def _profile_resp(corp_id="T", staff_id="A"):
    return _mcp_resp({"success": True, "result": [{"orgEmployeeModel": {"corpId": corp_id, "orgUserId": staff_id}}]})


def _settings(*, group_messages_enabled=True, group_search_enabled=False):
    return DwsMcpSettings(
        binding=StreamBinding("T", "I", "bot"),
        actors=frozenset({"A"}),
        group_search_enabled=group_search_enabled,
        group_messages_enabled=group_messages_enabled,
    )


def _request(cid="cid-alpha", start_day=date(2026, 12, 8), end_day=date(2026, 12, 8)):
    start_utc = datetime.combine(start_day, time.min, SHANGHAI).astimezone(timezone.utc)
    end_utc = datetime.combine(end_day + timedelta(days=1), time.min, SHANGHAI).astimezone(timezone.utc)
    return SearchRequest(
        SearchScope("T", "I", "message", cid),
        DateRange(start_utc, end_utc, SHANGHAI.key),
    )


def test_dws_messages_paginates_filters_sanitizes_and_stops_at_range_start(monkeypatch):
    cursor_ms = int(datetime(2026, 12, 8, 10, 0, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    get_mock = Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}}))
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": True,
                "nextCursor": cursor_ms,
                "messages": [
                    {
                        "openMessageId": "m-3",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 11:30:00",
                        "sender": "张三\n",
                        "content": '{"text": "下午三点开评审会\\n请准时"}',
                    },
                    {
                        "openMessageId": "m-opaque",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 10:15:00",
                        "sender": "李四",
                        "content": '{"mediaId": "abc123"}',
                    },
                ],
            },
        }, req_id=2),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": True,
                "nextCursor": cursor_ms - 86_400_000,
                "messages": [
                    {
                        "openMessageId": "m-1",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 09:05:00",
                        "sender": "王五",
                        "content": "纪要已同步",
                    },
                    {
                        "openMessageId": "m-old",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-07 23:55:00",
                        "sender": "王五",
                        "content": "昨天的旧消息",
                    },
                ],
            },
        }, req_id=3),
    ])
    monkeypatch.setattr("requests.get", get_mock)
    monkeypatch.setattr("requests.post", post_mock)

    source = DwsGroupMessagesMcpSource(ACTOR_A, _settings(), "cid-alpha", "secret-tok", lambda: True)
    result = retrieve(source, ACTOR_A, _request(), page_budget=MESSAGE_PAGE_BUDGET)

    assert result.status == "ok"
    assert [ev.resource_ref for ev in result.items] == ["m-3", "m-opaque", "m-1"]
    assert result.items[0].title == "张三"
    assert result.items[0].snippet == "下午三点开评审会 请准时"
    assert result.items[1].snippet == "[非文本消息]"
    assert result.items[2].snippet == "纪要已同步"
    assert "secret-tok" not in repr(source)

    # Verify strict read-only parameters (forward=False, mark_as_read=False) and cursor conversion
    assert get_mock.call_args.args[0] == DEFAULT_ADMISSION_URL
    assert post_mock.call_args_list[0].args[0] == DEFAULT_CONTACT_MCP_URL
    p1_call = post_mock.call_args_list[1]
    p2_call = post_mock.call_args_list[2]
    assert p1_call.args[0] == IM_MESSAGES_MCP_URL
    assert p1_call.kwargs["json"]["params"]["name"] == "list_conversation_message_v2"
    assert p1_call.kwargs["json"]["params"]["arguments"] == {
        "openconversation_id": "cid-alpha",
        "time": "2026-12-09 00:00:00",
        "limit": MESSAGE_PAGE_SIZE,
        "forward": False,
        "mark_as_read": False,
    }
    assert p2_call.kwargs["json"]["params"]["arguments"]["time"] == "2026-12-08 10:00:00"
    assert p2_call.kwargs["json"]["params"]["arguments"]["mark_as_read"] is False


def test_dws_messages_fails_closed_on_stagnant_cursor_empty_has_more_and_disabled(monkeypatch):
    # Disabled C07 makes zero network calls
    get_mock, post_mock = Mock(), Mock()
    monkeypatch.setattr("requests.get", get_mock)
    monkeypatch.setattr("requests.post", post_mock)
    disabled_source = DwsGroupMessagesMcpSource(
        ACTOR_A, _settings(group_messages_enabled=False), "cid-alpha", "tok", lambda: True,
    )
    assert retrieve(disabled_source, ACTOR_A, _request(), page_budget=MESSAGE_PAGE_BUDGET).status == "denied"
    get_mock.assert_not_called()
    post_mock.assert_not_called()

    # Wrong actor makes zero network calls
    enabled_source = DwsGroupMessagesMcpSource(ACTOR_A, _settings(), "cid-alpha", "tok", lambda: True)
    assert retrieve(enabled_source, ACTOR_B, _request(), page_budget=MESSAGE_PAGE_BUDGET).status == "denied"
    get_mock.assert_not_called()
    post_mock.assert_not_called()

    # Stagnant cursor (>= anchor_ms) -> partial (not silent ok)
    stagnant_ms = int(datetime(2026, 12, 9, 0, 0, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": True,
                "nextCursor": stagnant_ms,
                "messages": [{
                    "openMessageId": "m-1",
                    "openConversationId": "cid-alpha",
                    "createTime": "2026-12-08 12:00:00",
                    "sender": "张三",
                    "content": "消息一",
                }],
            },
        }, req_id=2),
    ]))
    stagnant = retrieve(enabled_source, ACTOR_A, _request(), page_budget=MESSAGE_PAGE_BUDGET)
    assert stagnant.status == "partial" and len(stagnant.items) == 1

    # Empty page with hasMore=True -> partial
    empty_source = DwsGroupMessagesMcpSource(ACTOR_A, _settings(), "cid-alpha", "tok", lambda: True)
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {"hasMore": True, "nextCursor": stagnant_ms - 60_000, "messages": []},
        }, req_id=2),
    ]))
    empty_more = retrieve(empty_source, ACTOR_A, _request(), page_budget=MESSAGE_PAGE_BUDGET)
    assert empty_more.status == "partial" and empty_more.items == ()

    # Cross-conversation row in upstream response -> fails closed (unavailable, zero items)
    cross_source = DwsGroupMessagesMcpSource(ACTOR_A, _settings(), "cid-alpha", "tok", lambda: True)
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": False,
                "messages": [{
                    "openMessageId": "m-wrong-cid",
                    "openConversationId": "cid-other",
                    "createTime": "2026-12-08 11:00:00",
                    "sender": "越权群成员",
                    "content": "绝不应泄露",
                }],
            },
        }, req_id=2),
    ]))
    cross_res = retrieve(cross_source, ACTOR_A, _request(), page_budget=MESSAGE_PAGE_BUDGET)
    assert cross_res.status == "unavailable" and cross_res.items == ()


def test_dws_messages_revocation_mid_pagination_aborts(monkeypatch):
    cursor_ms = int(datetime(2026, 12, 8, 10, 0, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    checks = iter([True, True, True, True, False])
    source = DwsGroupMessagesMcpSource(ACTOR_A, _settings(), "cid-alpha", "tok", lambda: next(checks))
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": True,
                "nextCursor": cursor_ms,
                "messages": [{
                    "openMessageId": "m-1",
                    "openConversationId": "cid-alpha",
                    "createTime": "2026-12-08 12:00:00",
                    "sender": "张三",
                    "content": "消息一",
                }],
            },
        }, req_id=2),
    ])
    monkeypatch.setattr("requests.post", post_mock)
    res = retrieve(source, ACTOR_A, _request(), page_budget=MESSAGE_PAGE_BUDGET)
    assert res.status == "denied" and res.items == ()
    assert post_mock.call_count == 2


def test_group_messages_tool_parser_and_planner_gating(monkeypatch):
    # C06 narrow shortcut must NOT hijack group message history queries
    assert direct_lookup_kind("看看测试群今天的消息") is None
    assert direct_lookup_kind("查一下测试群聊天记录") is None
    assert is_group_lookup_request("看看测试群今天的历史消息") is False
    assert is_group_lookup_request("帮我找测试评审群") is True

    today = date(2026, 12, 8)
    parsed_single = GROUP_MESSAGES.parse_arguments({
        "group_name": " 项目评审群 ", "start_date": "2026-12-08", "end_date": "2026-12-08",
    })
    assert (parsed_single.tool_id, parsed_single.group_query, parsed_single.start_date, parsed_single.end_date) == (
        GROUP_MESSAGES_TOOL, "项目评审群", today, today,
    )
    parsed_span = GROUP_MESSAGES.parse_arguments({
        "group_name": "项目评审群", "start_date": "2026-12-01", "end_date": "2026-12-08",
    })
    assert (parsed_span.start_date, parsed_span.end_date) == (date(2026, 12, 1), date(2026, 12, 8))

    # Reject inverted, > MAX_MESSAGE_HISTORY_DAYS, missing fields, or empty group_name
    too_wide = (today - timedelta(days=MAX_MESSAGE_HISTORY_DAYS)).isoformat()
    for bad in (
        {"group_name": "项目评审群", "start_date": "2026-12-08", "end_date": "2026-12-07"},
        {"group_name": "项目评审群", "start_date": too_wide, "end_date": today.isoformat()},
        {"group_name": "", "start_date": "2026-12-08", "end_date": "2026-12-08"},
        {"group_name": "项目评审群"},
    ):
        with pytest.raises(ValueError):
            GROUP_MESSAGES.parse_arguments(bad)

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    # Disabled -> model does not receive GROUP_MESSAGES and cannot select it
    post_disabled = Mock(return_value=_resp({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": GROUP_MESSAGES.name, "arguments": '{"group_name":"项目评审群"}'},
        }]}}],
    }))
    monkeypatch.setattr("requests.post", post_disabled)
    with pytest.raises(PlanningFailed):
        planner.plan_tool("看看项目评审群今天的消息", group_messages_enabled=False)
    sent_names = {t["function"]["name"] for t in post_disabled.call_args.kwargs["json"]["tools"]}
    assert GROUP_MESSAGES.name not in sent_names

    # Enabled -> planner returns ToolProposal for GROUP_MESSAGES_TOOL
    post_enabled = Mock(return_value=_resp({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {
                "name": GROUP_MESSAGES.name,
                "arguments": '{"group_name":"项目评审群","start_date":"2026-12-07","end_date":"2026-12-08"}',
            },
        }]}}],
    }))
    monkeypatch.setattr("requests.post", post_enabled)
    proposal = planner.plan_tool("看看项目评审群最近两天的历史消息", group_messages_enabled=True)
    assert proposal is not None
    assert proposal.tool_id == GROUP_MESSAGES_TOOL
    assert proposal.group_query == "项目评审群"
    assert proposal.start_date == date(2026, 12, 7)
    assert proposal.end_date == date(2026, 12, 8)


def test_format_group_messages_reply_all_branches():
    today = date(2026, 12, 8)
    scope = SearchScope("T", "I", "message", "cid-alpha")
    # ok with > MAX_DISPLAYED_MESSAGES keeps recent 15
    items = tuple(
        Evidence(
            scope=scope,
            resource_ref=f"m-{i}",
            title=f"成员{i}",
            snippet=f"内容{i}",
            occurred_at=datetime(2026, 12, 8, 9, i, tzinfo=SHANGHAI).astimezone(timezone.utc),
        )
        for i in range(MAX_DISPLAYED_MESSAGES + 3)
    )
    ok_text = format_group_messages_reply(
        GroupMessagesOutcome("ok", "项目评审群", messages=items, date_range=(today, today)),
        authorized=True, today=today,
    )
    assert f"共 {MAX_DISPLAYED_MESSAGES + 3} 条" in ok_text
    assert f"仅展示最近 {MAX_DISPLAYED_MESSAGES} 条" in ok_text
    assert "内容0" not in ok_text
    assert f"内容{MAX_DISPLAYED_MESSAGES + 2}" in ok_text

    # multi-day timestamp includes MM-DD
    multi = format_group_messages_reply(
        GroupMessagesOutcome("partial", "项目评审群", messages=items[:1], date_range=(date(2026, 12, 7), today)),
        authorized=True, today=today,
    )
    assert "12-08 09:00" in multi and "部分历史消息" in multi

    # no_match, group_not_found, clarify_group, group_partial
    assert "没有查到历史消息" in format_group_messages_reply(
        GroupMessagesOutcome("no_match", "项目评审群", date_range=(today, today)), authorized=True, today=today,
    )
    assert "未找到「不存在群」" in format_group_messages_reply(
        GroupMessagesOutcome("group_not_found", "不存在群", date_range=(today, today)), authorized=True, today=today,
    )
    clarify = format_group_messages_reply(
        GroupMessagesOutcome(
            "clarify_group", "评审",
            group_candidates=(
                Candidate("T", "I", "group", "c1", "项目评审群", "5 人"),
                Candidate("T", "I", "group", "c2", "设计评审群", "8 人"),
            ),
            date_range=(today, today),
        ),
        authorized=True, today=today,
    )
    assert "项目评审群（5 人）" in clarify and "设计评审群（8 人）" in clarify and "c1" not in clarify

    # Revocation after ok fetch (authorized=False, status="ok") must NOT leak messages
    revoked_text = format_group_messages_reply(
        GroupMessagesOutcome("ok", "项目评审群", messages=items[:1], date_range=(today, today)),
        authorized=False, today=today,
    )
    assert "个人授权" in revoked_text and "内容0" not in revoked_text
    assert "请稍后重试" in format_group_messages_reply(
        GroupMessagesOutcome("unavailable", "项目评审群", date_range=(today, today)),
        authorized=False, today=today,
    )
