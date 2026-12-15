"""Unit tests for C07 historical group message retrieval, planning, and formatting."""
from dataclasses import replace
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
    MAX_SEARCH_DAYS,
    MESSAGE_PAGE_BUDGET,
    MESSAGE_PAGE_SIZE,
    MessageSearchHit,
    search_messages_by_keyword_mcp,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.group_messages_reply import (
    MAX_DISPLAYED_HITS,
    MAX_DISPLAYED_MESSAGES,
    format_group_messages_reply,
    format_message_search_reply,
)
from eureka.tools.gateway_messages import (
    GROUP_MESSAGES_TOOL,
    MESSAGE_SEARCH_TOOL,
    GroupMessagesOutcome,
    MessageSearchOutcome,
)
from eureka.tools.group_tools import (
    GROUP_MESSAGES,
    MESSAGE_SEARCH,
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
        iter_content=Mock(side_effect=lambda **_kwargs: iter([text.encode("utf-8")])),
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
    # Disabled -> model receives neither MESSAGE_SEARCH nor GROUP_MESSAGES
    post_disabled = Mock(return_value=_resp({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": MESSAGE_SEARCH.name, "arguments": '{"keyword":"评审"}'},
        }]}}],
    }))
    monkeypatch.setattr("requests.post", post_disabled)
    with pytest.raises(PlanningFailed):
        planner.plan_tool("找项目评审群的评审结论和异议", group_messages_enabled=False)
    sent_names = {t["function"]["name"] for t in post_disabled.call_args.kwargs["json"]["tools"]}
    assert "# Group message review" not in post_disabled.call_args.kwargs["json"]["messages"][0]["content"]
    assert MESSAGE_SEARCH.name not in sent_names
    assert GROUP_MESSAGES.name not in sent_names

    # Enabled -> planner exposes cohesive C08 MESSAGE_SEARCH and hides raw C07 GROUP_MESSAGES
    post_enabled = Mock(return_value=_resp({
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {
                "name": MESSAGE_SEARCH.name,
                "arguments": '{"keyword":"评审方案","group_name":"项目评审群","sender_name":"张三","start_date":"2026-12-01","end_date":"2026-12-08"}',
            },
        }]}}],
    }))
    monkeypatch.setattr("requests.post", post_enabled)
    proposal = planner.plan_tool("找一下项目评审群张三发过的评审方案", group_messages_enabled=True)
    enabled_names = {t["function"]["name"] for t in post_enabled.call_args.kwargs["json"]["tools"]}
    assert "# Group message review" not in post_enabled.call_args.kwargs["json"]["messages"][0]["content"]
    assert MESSAGE_SEARCH.name in enabled_names
    assert GROUP_MESSAGES.name not in enabled_names
    assert proposal is not None
    assert proposal.tool_id == MESSAGE_SEARCH_TOOL
    assert proposal.message_keyword == "评审方案"
    assert proposal.group_query == "项目评审群"
    assert proposal.message_sender == "张三"
    assert proposal.start_date == date(2026, 12, 1)
    assert proposal.end_date == date(2026, 12, 8)


def test_group_history_date_scope_uses_beijing_inbox_time_and_preserves_topic_routing():
    from eureka.tasks.group_history_summary import GroupHistoryRequest, group_history_request

    received_at = datetime(2026, 12, 6, 16, 15, tzinfo=timezone.utc)  # Monday, 00:15 Beijing.
    assert group_history_request("总结一下「项目评审群」上周的聊天记录", received_at) == GroupHistoryRequest({
        "group_name": "项目评审群", "start_date": "2026-11-30", "end_date": "2026-12-06",
    }, summarize=True)
    assert group_history_request("项目评审群今天聊了什么？", received_at) == GroupHistoryRequest({
        "group_name": "项目评审群", "start_date": "2026-12-07", "end_date": "2026-12-07",
    }, summarize=True)
    assert group_history_request("帮我查看项目评审群最近3天的历史消息", received_at) == GroupHistoryRequest({
        "group_name": "项目评审群", "start_date": "2026-12-05", "end_date": "2026-12-07",
    }, summarize=False)
    assert group_history_request("总结项目评审群里关于压测的讨论", received_at) is None
    assert group_history_request("查看项目评审群关于压测的消息", received_at) is None
    with pytest.raises(ValueError):
        group_history_request("查看项目评审群最近15天的消息", received_at)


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


@pytest.mark.parametrize("exclude_self", [False, True])
@pytest.mark.parametrize("conflicting", [False, True])
def test_c08_search_messages_paginates_dedups_filters_sender_and_handles_empty(monkeypatch, conflicting, exclude_self):
    start_utc = datetime(2026, 12, 1, 0, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)
    end_utc = datetime(2026, 12, 9, 0, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)
    get_mock = Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}}))
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": True,
                "nextCursor": "cursor-page-2",
                "conversationMessagesList": [{
                    "openConversationId": "cid-proj",
                    "title": "项目群",
                    "singleChat": False,
                    "messages": [
                        {
                            "openMessageId": "msg-2",
                            "openConversationId": "cid-proj",
                            "createTime": "2026-12-08 11:00:00",
                            "sender": "张三",
                            "content": "算力方案 V2 已更新",
                        },
                        {
                            "openMessageId": "msg-other-sender",
                            "openConversationId": "cid-proj",
                            "createTime": "2026-12-08 10:00:00",
                            "sender": "李四",
                            "content": "算力方案收到",
                        },
                    ],
                }],
            },
        }, req_id=2),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": False,
                "nextCursor": "",
                "conversationMessagesList": [{
                    "openConversationId": "cid-proj",
                    "title": "项目群",
                    "singleChat": False,
                    "messages": [
                        {
                            "openMessageId": "msg-2",  # duplicate across pages
                            "openConversationId": "cid-proj",
                            "createTime": "2026-12-08 11:00:00",
                            "sender": "张三",
                            "content": "冲突版本" if conflicting else "算力方案 V2 已更新",
                        },
                        {
                            "openMessageId": "msg-1",
                            "openConversationId": "cid-proj",
                            "createTime": "2026-12-05 09:30:00",
                            "sender": "张三(研发)",
                            "content": "初版算力方案",
                        },
                    ],
                }],
            },
        }, req_id=3),
    ])
    monkeypatch.setattr("requests.get", get_mock)
    monkeypatch.setattr("requests.post", post_mock)

    res = search_messages_by_keyword_mcp(
        principal=ACTOR_A,
        settings=_settings(),
        access_token="tok-a",
        keyword="算力方案",
        start_utc=start_utc,
        end_utc=end_utc,
        grant_is_current=lambda: True,
        sender_name="张三",
        exclude_message=("cid-proj", "msg-2") if exclude_self else None,
    )
    assert res.status == ("partial" if conflicting and not exclude_self else "ok")
    assert [h.open_message_id for h in res.hits] == (["msg-1"] if conflicting or exclude_self else ["msg-2", "msg-1"])
    assert tuple(message for _, message in res.conflicting_keys) == (("msg-2",) if conflicting and not exclude_self else ())
    assert res.hits[0].conversation_title == "项目群"
    # Verify exact upstream MCP arguments
    p1_args = post_mock.call_args_list[1].kwargs["json"]["params"]["arguments"]
    p2_args = post_mock.call_args_list[2].kwargs["json"]["params"]["arguments"]
    assert p1_args["keyword"] == "算力方案" and p1_args["cursor"] == "" and "openConversationId" not in p1_args
    assert p2_args["cursor"] == "cursor-page-2"

    # Empty response (conversationMessagesList omitted, hasMore=False) -> clean no_match
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"hasMore": False, "nextCursor": "opaque"}}, req_id=2),
    ]))
    empty = search_messages_by_keyword_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        keyword="不存在词", start_utc=start_utc, end_utc=end_utc, grant_is_current=lambda: True,
    )
    assert empty.status == "no_match" and empty.hits == ()


def test_c08_search_messages_fails_closed_on_cross_group_leak_revocation_and_disabled(monkeypatch):
    start_utc = datetime(2026, 12, 1, 0, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)
    end_utc = datetime(2026, 12, 9, 0, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)

    # Disabled makes zero network calls
    get_mock, post_mock = Mock(), Mock()
    monkeypatch.setattr("requests.get", get_mock)
    monkeypatch.setattr("requests.post", post_mock)
    assert search_messages_by_keyword_mcp(
        principal=ACTOR_A, settings=_settings(group_messages_enabled=False), access_token="tok-a",
        keyword="部署", start_utc=start_utc, end_utc=end_utc, grant_is_current=lambda: True,
    ).status == "denied"
    get_mock.assert_not_called()
    post_mock.assert_not_called()

    # Cross-conversation leak when scoped to cid-alpha -> fails closed with zero hits
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": False,
                "conversationMessagesList": [{
                    "openConversationId": "cid-other",
                    "title": "其他秘密群",
                    "singleChat": False,
                    "messages": [{
                        "openMessageId": "m-leak",
                        "openConversationId": "cid-other",
                        "createTime": "2026-12-08 10:00:00",
                        "sender": "外部",
                        "content": "绝不应泄露",
                    }],
                }],
            },
        }, req_id=2),
    ]))
    leaked = search_messages_by_keyword_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        keyword="部署", start_utc=start_utc, end_utc=end_utc,
        grant_is_current=lambda: True, resolved_group_id="cid-alpha",
    )
    assert leaked.status == "unavailable" and leaked.hits == ()

    # Revocation mid-pagination drops collected hits and returns denied
    checks = iter([True, True, True, True, True, False])
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "hasMore": True,
                "nextCursor": "c2",
                "conversationMessagesList": [{
                    "openConversationId": "cid-alpha",
                    "title": "测试群",
                    "singleChat": False,
                    "messages": [{
                        "openMessageId": "m-1",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 10:00:00",
                        "sender": "张三",
                        "content": "部署完成",
                    }],
                }],
            },
        }, req_id=2),
    ]))
    revoked = search_messages_by_keyword_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        keyword="部署", start_utc=start_utc, end_utc=end_utc,
        grant_is_current=lambda: next(checks), resolved_group_id="cid-alpha",
    )
    assert revoked.status == "denied" and revoked.hits == ()


def test_c08_message_search_tool_parser_and_formatting():
    today = date(2026, 12, 8)
    # Minimal keyword-only call works cleanly
    p_min = MESSAGE_SEARCH.parse_arguments({"keyword": " 算力方案 "})
    assert (p_min.tool_id, p_min.message_keyword, p_min.group_query, p_min.message_sender, p_min.start_date, p_min.end_date) == (
        MESSAGE_SEARCH_TOOL, "算力方案", None, None, None, None,
    )
    # Reject empty keyword, > MAX_SEARCH_DAYS, inverted dates, unknown keys
    too_wide = (today - timedelta(days=MAX_SEARCH_DAYS)).isoformat()
    for bad in (
        {"keyword": ""},
        {"keyword": "部署", "start_date": "2026-12-08", "end_date": "2026-12-07"},
        {"keyword": "部署", "start_date": too_wide, "end_date": today.isoformat()},
        {"keyword": "部署", "extra": "x"},
    ):
        with pytest.raises(ValueError):
            MESSAGE_SEARCH.parse_arguments(bad)

    # Global hits include conversation title prefix; single-chat labelled cleanly
    hits = tuple(
        MessageSearchHit(
            open_message_id=f"m-{i}",
            open_conversation_id="cid-1",
            conversation_title="项目评审群" if i % 2 == 0 else "李四",
            single_chat=(i % 2 == 1),
            occurred_at=datetime(2026, 12, 8, 10, i, tzinfo=SHANGHAI).astimezone(timezone.utc),
            sender="张三",
            snippet=f"部署说明{i}",
        )
        for i in range(MAX_DISPLAYED_HITS + 2)
    )
    text = format_message_search_reply(
        MessageSearchOutcome("ok", keyword="部署", hits=hits, date_range=(date(2026, 12, 1), today)),
        authorized=True, today=today,
    )
    assert "命中 14 条" in text and "[项目评审群]" in text and "[单聊·李四]" in text
    assert f"仅展示最新的 {MAX_DISPLAYED_HITS} 条" in text
    assert "〔1〕2026-12-08 10:00:00 [项目评审群] 张三：部署说明0" in text
    assert "cid-1" not in text and "m-0" not in text

    dissent = replace(hits[-1], sender="赵五", snippet="异议：需要补充验证")
    review = MessageSearchOutcome(
        "partial", keyword="部署", group_name="项目评审群", date_range=(today, today),
        hits=(*hits[:-1], dissent), summary_kind="review",
    )
    summary = format_message_search_reply(review, authorized=True, today=today)
    assert "原文标注的异议\n• 〔1〕2026-12-08 10:13:00 赵五：异议：需要补充验证" in summary
    assert "本次检索的消息中未找到原文标注的评审结论" in summary
    assert "本次展示 5/14 条" in summary
    assert "赵五" not in format_message_search_reply(review, authorized=False, today=today)

    # Revoked formatting never leaks snippets
    revoked_text = format_message_search_reply(
        MessageSearchOutcome("ok", keyword="部署", hits=hits[:1], date_range=(today, today)),
        authorized=False, today=today,
    )
    assert "个人授权" in revoked_text and "部署说明0" not in revoked_text
    assert "没有找到包含「不存在」的消息" in format_message_search_reply(
        MessageSearchOutcome("no_match", keyword="不存在", group_name="测试群", date_range=(today, today)),
        authorized=True, today=today,
    )


@pytest.mark.parametrize(("row_conversation", "single_chat", "resolved_group"), [
    ("different-conversation", False, None),
    ("group", True, "group"),
    ("group", "false", None),
])
def test_message_search_rejects_inconsistent_source_metadata(row_conversation, single_chat, resolved_group):
    from eureka.integrations.dingtalk.dws_messages import _parse_keyword_search_page

    payload = {
        "hasMore": False,
        "conversationMessagesList": [{
            "openConversationId": "group", "title": "测试评审群", "singleChat": single_chat,
            "messages": [{
                "openMessageId": "message", "openConversationId": row_conversation,
                "createTime": "2026-12-08 10:00:00", "content": "不应错误归属的原文",
            }],
        }],
    }
    status, hits, _, _ = _parse_keyword_search_page(
        [payload], resolved_group_id=resolved_group,
        start_utc=datetime(2026, 12, 8, tzinfo=timezone.utc), end_utc=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    assert status == "unavailable" and not hits


@pytest.mark.parametrize(("question", "enabled", "expected"), [
    ("今天有什么芯片新闻", True, None),
    ("查一下 vGPU 相关文档", False, None),
    ("查一下 vGPU 相关文档", True, "search_workspace_documents"),
    ("昨天谁在项目群分享过 vGPU 文档", True, MESSAGE_SEARCH.name),
])
def test_requested_source_limits_model_tools(monkeypatch, question, enabled, expected):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    dispatch = Mock(return_value=_resp({"choices": [{"finish_reason": "stop", "message": {"content": ""}}]}))
    monkeypatch.setattr("requests.post", dispatch)
    planner.plan_tool(question, group_messages_enabled=True, document_search_enabled=enabled)
    if expected is None:
        dispatch.assert_not_called()
    else:
        tools = dispatch.call_args.kwargs["json"]["tools"]
        assert [tool["function"]["name"] for tool in tools] == [expected]


@pytest.mark.parametrize("period,days", [("最近三天", 3), ("近3天", 3), ("最近两天", 2), ("最近十四天", 14), ("最近", 14)])
def test_group_history_recent_periods(period, days):
    from eureka.tasks.group_history_summary import group_history_request

    received = datetime(2026, 12, 14, 16, 1, tzinfo=timezone.utc)
    for question in (f"机器人测试群{period}聊了什么？", f"总结一下机器人测试群{period}的讨论"):
        request = group_history_request(question, received)
        assert request.summarize
        assert request.arguments == {
            "group_name": "机器人测试群", "start_date": f"2026-12-{16 - days:02}", "end_date": "2026-12-15",
        }
    with pytest.raises(ValueError):
        group_history_request("总结一下机器人测试群最近十五天的讨论", received)


def test_explicit_group_topic_scope_and_compound_exclusions():
    from eureka.tasks.group_history_summary import explicit_group_search

    received = datetime(2026, 12, 15, tzinfo=timezone.utc)
    assert explicit_group_search("帮我搜索机器人测试群里最近三天关于「Eureka」的消息", received) == {
        "group_name": "机器人测试群", "keyword": "Eureka", "start_date": "2026-12-13", "end_date": "2026-12-15",
    }
    for question in ("搜索关于 Eureka 的消息", "把项目群关于部署的消息转为待办", "搜索项目群关于部署的消息并总结"):
        assert explicit_group_search(question, received) is None
