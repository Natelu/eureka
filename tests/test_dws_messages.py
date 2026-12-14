"""Unit tests for C07 historical group message retrieval, planning, and formatting."""
from dataclasses import asdict, replace
from datetime import date, datetime, time, timedelta, timezone
import json
import re
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DwsMcpSettings,
    IM_MCP_URL,
    IM_MESSAGES_MCP_URL,
)
from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource,
    MAX_MESSAGE_HISTORY_DAYS,
    MAX_MGET_MESSAGE_IDS,
    MAX_SEARCH_DAYS,
    MESSAGE_PAGE_BUDGET,
    MESSAGE_PAGE_SIZE,
    MessageSearchHit,
    UnreadConversation,
    fetch_messages_by_ids_mcp,
    list_group_history_hits_mcp,
    list_thread_replies_mcp,
    list_unread_chats_mcp,
    query_message_hits_mcp,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.group_messages_reply import (
    MAX_DISPLAYED_HITS,
    MAX_DISPLAYED_MESSAGES,
    format_group_messages_reply,
    format_message_search_reply,
    format_unread_chats_reply,
)
from eureka.tools.gateway_messages import (
    GROUP_MESSAGES_TOOL,
    MESSAGE_SEARCH_TOOL,
    MY_MENTIONS_TOOL,
    UNREAD_CHATS_TOOL,
    GroupMessagesOutcome,
    MessageSearchOutcome,
    UnreadChatsOutcome,
)
from eureka.tools.group_tools import (
    GROUP_MESSAGES,
    MESSAGE_SEARCH,
    MY_MENTIONS,
    UNREAD_CHATS,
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


@pytest.mark.parametrize("mode", ["history", "sender_scan", "scoped_search", "global_search", "thread"])
def test_eureka_interactions_are_removed_without_stopping_pagination(monkeypatch, mode):
    def row(ref, content, **fields):
        return {
            "openMessageId": ref, "openConversationId": "cid-alpha", "createTime": "2026-12-08 09:00:00",
            "content": content, **fields,
        }

    controls = [
        row("command", {"text": "请 @EurekaLocal 查发布进度"}, sender="测试成员"),
        row("structured-mention", "查发布进度", atUsers=[{"dingtalkId": "bot-user"}]),
        row("own-by-id", "找到三条发布消息", sender="改名后的机器人",
            sendType="robot", senderOpenDingTalkId="bot-user"),
        row("own-by-code", "已生成总结", sender="另一个显示名", sendType="robot", robotCode="bot"),
        row("legacy-own", "以下是上次的总结", sender="Eureka", sendType="robot"),
    ]
    evidence = [
        row("business", "新版本发布完成", sender="测试成员"),
        row("alert", "发布健康检查通过", sender="发布机器人", sendType="robot", senderId="another-bot"),
        row("same-name", "生产告警已恢复", sender="EurekaLocal", sendType="robot", senderId="third-bot"),
        row("name-in-text", "EurekaLocal 发布版本已升级", sender="测试成员"),
    ]
    request = _request()
    newer_cursor = int(datetime(2026, 12, 8, 9, 0, tzinfo=SHANGHAI).timestamp() * 1000)
    keyword_search = mode in ("scoped_search", "global_search")

    def payload(rows, has_more, cursor):
        result = {"hasMore": has_more, "nextCursor": cursor}
        if keyword_search:
            result["conversationMessagesList"] = [{
                "openConversationId": "cid-alpha", "singleChat": False, "messages": rows,
            }]
        else:
            result["messages"] = rows
        return {"success": True, "result": result}

    post = Mock(side_effect=[
        _profile_resp(), _mcp_resp(payload(controls, True, "page-2" if keyword_search else newer_cursor), req_id=2),
        _mcp_resp(payload(evidence, False, None), req_id=3),
    ])
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", post)
    common = dict(principal=ACTOR_A, settings=_settings(), access_token="tok-a", grant_is_current=lambda: True,
                  bot_user_ref="bot-user")
    dates = dict(start_utc=request.dates.start_utc, end_utc=request.dates.end_utc)
    if mode == "history":
        result = retrieve(DwsGroupMessagesMcpSource(**common, resolved_group_id="cid-alpha"), ACTOR_A, request)
        message_ids = [item.resource_ref for item in result.items]
    elif mode == "sender_scan":
        result = list_group_history_hits_mcp(**common, **dates, resolved_group_id="cid-alpha")
        message_ids = [item.open_message_id for item in result.hits]
    elif mode == "thread":
        result = list_thread_replies_mcp(**common, conversation_id="cid-alpha", thread_id="thread-1")
        message_ids = [item.open_message_id for item in result.replies]
    else:
        result = query_message_hits_mcp(
            **common, **dates, keyword="发布", resolved_group_id="cid-alpha" if mode == "scoped_search" else None,
        )
        message_ids = [item.open_message_id for item in result.hits]
    assert result.status == "ok"
    assert set(message_ids) == {item["openMessageId"] for item in evidence}
    assert post.call_count == 3


@pytest.mark.parametrize("keyword", ["测试", None], ids=["keyword", "mentions"])
def test_exclude_entire_eureka_dm_but_only_bot_interactions_in_groups(monkeypatch, keyword):
    def row(ref, text, **metadata):
        return {"openMessageId": ref, "createTime": "2026-12-08 09:00:00", "content": text, **metadata}

    def chat(cid, title, *rows, private=True):
        return {"openConversationId": cid, "singleChat": private, "title": title, "messages": list(rows)}

    def page(chats, cursor=""):
        return {"success": True, "result": {
            "hasMore": bool(cursor), "nextCursor": cursor, "conversationMessagesList": chats,
        }}

    first = page([
        chat("current", "改过名字", row("question", "检索关于测试的消息")),
        chat("alias", "EurekaLocal", row("older", "总结测试群今天的讨论")),
        chat("alias2", " eUrEkA ", row("oldest", "查看测试群")),
        chat("other-bot-session", "旧助手", row("unpaired", "检索测试进展")),
    ], "next")
    second = page([
        chat("other-bot-session", "旧助手", row("later", "测试结果", senderId="bot-user")),
        chat("peer", "同事", row("peer-note", "请测试 @EurekaLocal 的提醒功能")),
        chat("similar", "EurekaLocal 项目组", row("peer-work", "测试完成")),
        chat("group", "EurekaLocal",
             row("command", "@EurekaLocal 查测试进展"),
             row("structured", "查测试进展", atUsers=[{"dingtalkId": "bot-user"}]),
             row("reply", "找到测试结果", robotCode="bot"),
             row("business", "测试已通过"),
             row("alert", "测试完成", sendType="robot", senderId="ci-bot", sender="持续集成"),
             private=False),
    ])
    post = Mock(side_effect=[_profile_resp(), _mcp_resp(first, req_id=2), _mcp_resp(second, req_id=3)])
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", post)
    dates = _request().dates

    def search(pages):
        return query_message_hits_mcp(
            principal=ACTOR_A, settings=_settings(), access_token="tok-a", grant_is_current=lambda: True,
            keyword=keyword, start_utc=dates.start_utc, end_utc=dates.end_utc,
            bot_user_ref="bot-user", bot_conversation_id="current", page_budget=pages,
        )

    result = search(2)
    assert result.status == "ok"
    assert {hit.open_message_id for hit in result.hits} == {"peer-note", "peer-work", "business", "alert"}
    assert post.call_count == 3
    post.side_effect = [_profile_resp(), _mcp_resp(page(first["result"]["conversationMessagesList"][:3]), req_id=2)]
    empty = search(1)
    assert empty.status == "no_match" and not empty.hits


@pytest.mark.parametrize("initial, expected", [("ok", "no_match"), ("partial", "partial")])
def test_resume_drops_legacy_eureka_questions_before_counting_hits(initial, expected):
    from eureka.tasks.agent_message_search import _decode_search

    # Old checkpoints stored the employee's messages even when no bot reply matched.
    saved = asdict(MessageSearchOutcome(initial, keyword="测试"))
    saved["hits"] = [
        {"open_message_id": f"question-{cid}", "open_conversation_id": cid,
         "conversation_title": title, "single_chat": True, "sender": "员工",
         "occurred_at": "2026-12-08T09:00:00+08:00", "snippet": "搜索测试消息"}
        for cid, title in [("current", "新名称"), ("history", "EurekaLocal")]
    ]
    result = _decode_search(saved, bot_conversation_id="current")
    assert result.status == expected and not result.hits


def test_history_scan_stops_after_thirty_messages_and_reports_partial(monkeypatch):
    request = _request()
    cursor = int(datetime(2026, 12, 8, 10, 0, tzinfo=SHANGHAI).timestamp() * 1000)

    def page(first, count, next_cursor):
        return {"success": True, "result": {"hasMore": True, "nextCursor": next_cursor, "messages": [
            {"openMessageId": f"m-{idx}", "openConversationId": "cid-alpha",
             "createTime": "2026-12-08 09:00:00", "sender": "小林",
             "content": "验收消息" * 80 + " qa@example.test"}
            for idx in range(first, first + count)
        ]}}

    post = Mock(side_effect=[_profile_resp(), _mcp_resp(page(0, 20, cursor), req_id=2),
                             _mcp_resp(page(20, 10, cursor - 60000), req_id=3)])
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", post)
    result = list_group_history_hits_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a", resolved_group_id="cid-alpha",
        start_utc=request.dates.start_utc, end_utc=request.dates.end_utc,
        grant_is_current=lambda: True, sender_name="小林", message_budget=30,
        focus_pattern=re.compile(r"qa@example\.test"),
    )
    assert result.status == "partial" and len(result.hits) == 30
    assert all("qa@example.test" in hit.snippet for hit in result.hits)
    assert [call.kwargs["json"]["params"]["arguments"]["limit"] for call in post.call_args_list[1:]] == [20, 10]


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
    assert is_group_lookup_request("帮我找测试评审群") is False
    assert is_group_lookup_request("找群：测试评审群") is True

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


@pytest.mark.parametrize("conflicting", [False, True])
def test_c08_search_messages_paginates_dedups_filters_sender_and_handles_empty(monkeypatch, conflicting):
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

    res = query_message_hits_mcp(
        principal=ACTOR_A,
        settings=_settings(),
        access_token="tok-a",
        keyword="算力方案",
        start_utc=start_utc,
        end_utc=end_utc,
        grant_is_current=lambda: True,
        sender_name="张三",
    )
    assert res.status == ("partial" if conflicting else "ok")
    assert [h.open_message_id for h in res.hits] == (["msg-1"] if conflicting else ["msg-2", "msg-1"])
    assert tuple(message for _, message in res.conflicting_keys) == (("msg-2",) if conflicting else ())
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
    empty = query_message_hits_mcp(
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
    assert query_message_hits_mcp(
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
    leaked = query_message_hits_mcp(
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
    revoked = query_message_hits_mcp(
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


def test_mentions_tool_is_gated_and_cannot_accept_an_identity_or_keyword(monkeypatch):
    from eureka.tools.group_tools import CHAT_INBOX

    reply = {
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": CHAT_INBOX.name, "arguments": '{"kind":"mentions"}'},
        }]}}],
    }
    post = Mock(side_effect=lambda *a, **kw: _resp(reply))
    monkeypatch.setattr("requests.post", post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    with pytest.raises(PlanningFailed):
        planner.plan_tool("谁@了我")
    for bad in ({"user_id": "B"}, {"keyword": "@我"}, {"sender_name": "李明"},
                {"start_date": "2026-12-08", "end_date": "2026-12-07"}):
        with pytest.raises(ValueError):
            MY_MENTIONS.parse_arguments(bad)
    for bad in ({"kind": "mentions", "exclude_muted": True}, {"kind": "unread", "group_name": "测试群"},
                {"kind": "other"}):
        with pytest.raises(ValueError):
            CHAT_INBOX.parse_arguments(bad)

    proposal = planner.plan_tool("谁@了我", group_messages_enabled=True)
    assert proposal.tool_id == MY_MENTIONS_TOOL
    assert proposal.message_keyword is None and proposal.start_date is None
    tools = {schema["function"]["name"]: schema["function"] for schema in post.call_args.kwargs["json"]["tools"]}
    assert set(tools[CHAT_INBOX.name]["parameters"]["properties"]) == {
        "kind", "group_name", "start_date", "end_date", "count", "exclude_muted",
    }
    assert MESSAGE_SEARCH.name in tools and GROUP_MESSAGES.name not in tools
    assert MY_MENTIONS.name not in tools and UNREAD_CHATS.name not in tools


@pytest.mark.parametrize("failure", [None, "wrong_user", "wrong_conversation", "revoked", "stalled", "empty"])
def test_mentions_dws_contract_pagination_and_authorization(monkeypatch, failure):
    start = datetime(2026, 12, 8, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    access_token = "personal-a"
    active = True
    message_calls = []

    def provider_post(url, *, headers, json, **kwargs):
        nonlocal active
        assert headers["x-user-access-token"] == access_token
        if url == DEFAULT_CONTACT_MCP_URL:
            return _profile_resp(staff_id="B" if failure == "wrong_user" else "A")
        assert url == IM_MESSAGES_MCP_URL
        assert json["params"]["name"] == "search_at_me_message"
        args = json["params"]["arguments"]
        message_calls.append(args)
        assert args == {
            "startTime": int(start.timestamp() * 1000), "endTime": int(end.timestamp() * 1000),
            "limit": MESSAGE_PAGE_SIZE, "openConversationId": "cid-alpha",
            "cursor": "0" if len(message_calls) == 1 else "431",
        }
        if failure == "empty":
            return _mcp_resp({"success": True, "result": {"hasMore": False}}, req_id=json["id"])
        first = len(message_calls) == 1
        if failure == "revoked" and not first:
            active = False
        row = {"openMessageId": "m-one", "createTime": "2026-12-08T12:00:00Z",
               "sender": "甲", "content": "请核对验收"}
        conversations = [{
            "openConversationId": "other-group" if failure == "wrong_conversation" and not first else "cid-alpha",
            "title": "测试群", "messages": [row] if first else [row, {**row, "openMessageId": "m-two"}],
        }]
        return _mcp_resp({"success": True, "result": {
            "hasMore": first or failure == "stalled", "nextCursor": 431,
            "conversationMessagesList": conversations,
        }}, req_id=json["id"])

    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", provider_post)
    result = query_message_hits_mcp(
        principal=ACTOR_A, settings=_settings(), access_token=access_token, keyword=None,
        start_utc=start, end_utc=end, grant_is_current=lambda: active, resolved_group_id="cid-alpha",
    )
    expected = {None: "ok", "wrong_user": "denied", "wrong_conversation": "unavailable",
                "revoked": "denied", "stalled": "partial", "empty": "no_match"}
    assert result.status == expected[failure]
    assert len(message_calls) == {"wrong_user": 0, "empty": 1}.get(failure, 2)
    if failure in (None, "stalled"):
        assert [hit.open_message_id for hit in result.hits] == ["m-one", "m-two"]
    else:
        assert result.hits == ()
    text = format_message_search_reply(
        MessageSearchOutcome(result.status, keyword=None, hits=result.hits),
        authorized=result.status in {"ok", "partial", "no_match"},
    )
    assert "@ 你的消息" in text
    assert ("请核对验收" in text) is (failure in (None, "stalled"))
    if failure == "stalled":
        assert "部分搜索结果" in text


def test_c16_unread_chats_contract_honesty_filtering_and_revocation(monkeypatch):
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "conversations": [
                    {
                        "openConversationId": "cid-1",
                        "title": "项目评审群",
                        "singleChat": False,
                        "unreadPoint": 1,  # red-dot flag, MUST NOT fabricate "1 条未读"
                        "notificationOff": 0,
                        "lastMsgCreateAt": 1796712000000,
                    },
                    {
                        "openConversationId": "cid-2",
                        "title": "产品通知群",
                        "singleChat": False,
                        "unreadCount": 5,
                        "notificationOff": 1,
                        "lastMsgCreateAt": 1796710000000,
                    },
                    {
                        "openConversationId": "cid-1",  # duplicate deduped
                        "title": "项目评审群",
                        "singleChat": False,
                    },
                ],
            },
        }, req_id=2),
    ])
    monkeypatch.setattr("requests.post", post_mock)

    res = list_unread_chats_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a", grant_is_current=lambda: True,
    )
    assert res.status == "ok" and len(res.conversations) == 2
    assert res.conversations[0].open_conversation_id == "cid-1"
    assert res.conversations[0].unread_count is None and res.conversations[0].muted is False
    assert res.conversations[1].open_conversation_id == "cid-2"
    assert res.conversations[1].unread_count == 5 and res.conversations[1].muted is True
    assert post_mock.call_args_list[1].kwargs["json"]["params"]["name"] == "unread_message_conversation_list"
    assert post_mock.call_args_list[1].kwargs["json"]["params"]["arguments"] == {}

    # exclude_muted passes excludeMuted=True and defensively filters muted entries
    post_muted = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "conversations": [
                    {"openConversationId": "cid-1", "title": "项目评审群", "singleChat": False, "notificationOff": 0},
                    {"openConversationId": "cid-2", "title": "静音群", "singleChat": False, "notificationOff": 1},
                ],
            },
        }, req_id=2),
    ])
    monkeypatch.setattr("requests.post", post_muted)
    filtered = list_unread_chats_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        grant_is_current=lambda: True, count=10, exclude_muted=True,
    )
    assert filtered.status == "ok" and [c.title for c in filtered.conversations] == ["项目评审群"]
    assert post_muted.call_args_list[1].kwargs["json"]["params"]["arguments"] == {"count": 10, "excludeMuted": True}

    # Empty list -> no_match
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"conversations": []}}, req_id=2),
    ]))
    assert list_unread_chats_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a", grant_is_current=lambda: True,
    ).status == "no_match"

    # Malformed row missing openConversationId -> fails closed as unavailable
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"conversations": [{"title": "坏数据"}]}}, req_id=2),
    ]))
    bad = list_unread_chats_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a", grant_is_current=lambda: True,
    )
    assert bad.status == "unavailable" and bad.conversations == ()

    # Disabled makes zero network calls; revoked mid-call returns denied
    noop_get, noop_post = Mock(), Mock()
    monkeypatch.setattr("requests.get", noop_get)
    monkeypatch.setattr("requests.post", noop_post)
    assert list_unread_chats_mcp(
        principal=ACTOR_A, settings=_settings(group_messages_enabled=False),
        access_token="tok-a", grant_is_current=lambda: True,
    ).status == "denied"
    noop_get.assert_not_called()
    noop_post.assert_not_called()

    checks = iter([True, True, True, False])
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"conversations": [{"openConversationId": "cid-1", "title": "机密群"}]}}, req_id=2),
    ]))
    rev = list_unread_chats_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a", grant_is_current=lambda: next(checks),
    )
    assert rev.status == "denied" and rev.conversations == ()


def test_c16_unread_chats_tool_parser_planner_gating_and_reply_formatting(monkeypatch):
    # direct_lookup_kind never hijacks unread group queries as pure group-name lookup
    for q in ("帮我找一下未读群聊", "查一下未读消息的群", "我有哪些未读会话"):
        assert direct_lookup_kind(q) is None

    # Argument parser validation
    p0 = UNREAD_CHATS.parse_arguments({})
    assert (p0.tool_id, p0.unread_count, p0.unread_exclude_muted) == (UNREAD_CHATS_TOOL, None, False)
    p1 = UNREAD_CHATS.parse_arguments({"count": 10, "exclude_muted": True})
    assert (p1.tool_id, p1.unread_count, p1.unread_exclude_muted) == (UNREAD_CHATS_TOOL, 10, True)
    for bad in ({"count": 0}, {"count": True}, {"count": 51}, {"exclude_muted": "yes"}, {"extra": 1}):
        with pytest.raises(ValueError):
            UNREAD_CHATS.parse_arguments(bad)

    # Planner gating via unified check_my_chat_inbox
    from eureka.tools.group_tools import CHAT_INBOX

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    seen_tools: list[set[str]] = []

    def fake_post(url, *, json, **kwargs):
        seen_tools.append({t["function"]["name"] for t in json["tools"]})
        return _resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": CHAT_INBOX.name, "arguments": '{"kind":"unread","exclude_muted":true}'},
        }]}}]})

    monkeypatch.setattr("requests.post", fake_post)
    prop = planner.plan_tool("排除免打扰，我有哪些未读会话？", group_messages_enabled=True)
    assert prop is not None and prop.tool_id == UNREAD_CHATS_TOOL and prop.unread_exclude_muted is True
    assert CHAT_INBOX.name in seen_tools[-1] and UNREAD_CHATS.name not in seen_tools[-1]

    with pytest.raises(PlanningFailed):
        planner.plan_tool("我有哪些未读会话？", group_messages_enabled=False)
    assert CHAT_INBOX.name not in seen_tools[-1]

    # Reply formatting: honest unread count, no cid leak, zero leak when unauthorized
    c1 = UnreadConversation("cid-secret-1", "研发讨论群", single_chat=False, unread_count=None, muted=False,
                            last_message_at=datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc))
    c2 = UnreadConversation("cid-secret-2", "李明", single_chat=True, unread_count=3, muted=True)
    ok_text = format_unread_chats_reply(UnreadChatsOutcome("ok", (c1, c2)), authorized=True, today=date(2026, 12, 8))
    assert "[群聊] 研发讨论群" in ok_text and "条未读" not in ok_text.splitlines()[1]
    assert "[单聊] 李明（3 条未读 · 免打扰）" in ok_text
    assert "cid-secret" not in ok_text and "不会将消息标记为已读" in ok_text

    denied_text = format_unread_chats_reply(UnreadChatsOutcome("ok", (c1,)), authorized=False)
    assert "研发讨论群" not in denied_text and "cid-secret" not in denied_text and "/authorize" in denied_text

    empty_muted = format_unread_chats_reply(UnreadChatsOutcome("no_match", exclude_muted=True), authorized=True)
    assert "已排除免打扰" in empty_muted


def test_internal_mget_messages_contract_order_missing_cross_conv_and_revocation(monkeypatch):
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    long_body = "详细结论：" + ("甲" * 450)
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({
            "success": True,
            "result": {
                "messages": [
                    {
                        "openMessageId": "m-unexpected",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 10:00:00",
                        "sender": "旁人",
                        "content": "绝不应混入结果",
                    },
                    {
                        "openMessageId": "m-2",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 10:05:00",
                        "sender": "李四",
                        "content": "同意，周四上线",
                        "quotedMessage": {
                            "openMessageId": "m-1",
                            "sender": "张三",
                            "content": "是否定在周四？",
                        },
                    },
                    {
                        "openMessageId": "m-1",
                        "openConversationId": "cid-alpha",
                        "createTime": "2026-12-08 10:01:00",
                        "sender": "张三",
                        "content": long_body,
                        "openConvThreadId": "tid-42",
                    },
                ],
            },
        }, req_id=2),
    ])
    monkeypatch.setattr("requests.post", post_mock)

    res = fetch_messages_by_ids_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        message_ids=["m-1", "m-2", "m-1", "m-missing"],
        grant_is_current=lambda: True, expected_conversation_id="cid-alpha",
    )
    assert res.status == "ok"
    assert [m.open_message_id for m in res.messages] == ["m-1", "m-2"]
    assert res.missing_ids == ("m-missing",)
    assert res.messages[0].content == long_body and res.messages[0].thread_id == "tid-42"
    assert (res.messages[1].quoted_message_id, res.messages[1].quoted_sender) == ("m-1", "张三")
    assert "详细结论" not in repr(res) and "详细结论" not in repr(res.messages[0])
    assert post_mock.call_args_list[1].args[0] == IM_MCP_URL
    assert post_mock.call_args_list[1].kwargs["json"]["params"] == {
        "name": "list_messages_by_ids",
        "arguments": {"openMsgIds": ["m-1", "m-2", "m-missing"]},
    }

    # Cross-conversation mismatch fails closed and drops all messages
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"messages": [{
            "openMessageId": "m-1", "openConversationId": "cid-OTHER",
            "createTime": "2026-12-08 10:01:00", "sender": "张三", "content": "泄露内容",
        }]}}, req_id=2),
    ]))
    leaked = fetch_messages_by_ids_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        message_ids=["m-1"], grant_is_current=lambda: True, expected_conversation_id="cid-alpha",
    )
    assert leaked.status == "unavailable" and leaked.messages == ()

    # Bounds (>50 IDs) and disabled switch make ZERO network calls
    noop_get, noop_post = Mock(), Mock()
    monkeypatch.setattr("requests.get", noop_get)
    monkeypatch.setattr("requests.post", noop_post)
    assert fetch_messages_by_ids_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        message_ids=[f"m-{i}" for i in range(MAX_MGET_MESSAGE_IDS + 1)],
        grant_is_current=lambda: True,
    ).status == "unavailable"
    assert fetch_messages_by_ids_mcp(
        principal=ACTOR_A, settings=_settings(group_messages_enabled=False), access_token="tok-a",
        message_ids=["m-1"], grant_is_current=lambda: True,
    ).status == "denied"
    noop_get.assert_not_called()
    noop_post.assert_not_called()

    # Revocation after fetch drops result
    checks = iter([True, True, True, False])
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"messages": [{
            "openMessageId": "m-1", "openConversationId": "cid-alpha",
            "createTime": "2026-12-08 10:01:00", "sender": "张三", "content": "机密",
        }]}}, req_id=2),
    ]))
    rev = fetch_messages_by_ids_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        message_ids=["m-1"], grant_is_current=lambda: next(checks),
    )
    assert rev.status == "denied" and rev.messages == ()


def test_internal_thread_replies_root_resolution_pagination_isolation_and_planner_hidden(monkeypatch):
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    cursor_ms = int(datetime(2026, 12, 8, 10, 5, 0, tzinfo=SHANGHAI).timestamp() * 1000)

    # 1. Resolve from root_message_id via SERVER_IM mget -> paginate 2 pages on SERVER_IM_MESSAGES -> sorted asc
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"messages": [{
            "openMessageId": "m-root", "openConversationId": "cid-alpha",
            "openConvThreadId": "tid-99", "createTime": "2026-12-08 09:50:00",
            "sender": "发起人", "content": "讨论灰度时间",
        }]}}, req_id=2),
        _mcp_resp({"success": True, "result": {
            "hasMore": True, "nextCursor": cursor_ms,
            "replies": [{
                "openMessageId": "r-2", "openConversationId": "cid-alpha",
                "createTime": "2026-12-08 10:10:00", "sender": "李四", "content": "定在周四 20:00",
            }],
        }}, req_id=3),
        _mcp_resp({"success": True, "result": {
            "hasMore": False,
            "replies": [
                {"openMessageId": "r-2", "openConversationId": "cid-alpha",
                 "createTime": "2026-12-08 10:10:00", "sender": "李四", "content": "定在周四 20:00"},
                {"openMessageId": "r-1", "openConversationId": "cid-alpha",
                 "createTime": "2026-12-08 10:02:00", "sender": "张三", "content": "建议周四晚上"},
            ],
        }}, req_id=4),
    ])
    monkeypatch.setattr("requests.post", post_mock)

    res = list_thread_replies_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        grant_is_current=lambda: True, root_message_id="m-root",
    )
    assert res.status == "ok" and res.open_conversation_id == "cid-alpha" and res.thread_id == "tid-99"
    assert res.resolved_from_message_id == "m-root"
    assert [r.open_message_id for r in res.replies] == ["r-1", "r-2"]
    assert "周四 20:00" not in repr(res)
    assert post_mock.call_args_list[1].args[0] == IM_MCP_URL
    assert post_mock.call_args_list[2].args[0] == IM_MESSAGES_MCP_URL
    assert post_mock.call_args_list[2].kwargs["json"]["params"] == {
        "name": "list_topic_replies",
        "arguments": {"openconversationId": "cid-alpha", "topicId": "tid-99", "pageSize": MESSAGE_PAGE_SIZE, "forward": False},
    }
    assert post_mock.call_args_list[3].kwargs["json"]["params"]["arguments"]["startTime"] == "2026-12-08 10:05:00"

    # 2. Root message is NOT a thread -> returns not_thread with ZERO calls to list_topic_replies
    not_thread_post = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"messages": [{
            "openMessageId": "m-plain", "openConversationId": "cid-alpha",
            "createTime": "2026-12-08 09:50:00", "sender": "张三", "content": "普通消息",
        }]}}, req_id=2),
    ])
    monkeypatch.setattr("requests.post", not_thread_post)
    nt = list_thread_replies_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        grant_is_current=lambda: True, root_message_id="m-plain",
    )
    assert nt.status == "not_thread" and not_thread_post.call_count == 2

    # 3. Root conversation mismatch -> denied with ZERO calls to list_topic_replies
    mismatch_post = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {"messages": [{
            "openMessageId": "m-root", "openConversationId": "cid-OTHER",
            "openConvThreadId": "tid-99", "createTime": "2026-12-08 09:50:00",
            "sender": "张三", "content": "跨群话题",
        }]}}, req_id=2),
    ])
    monkeypatch.setattr("requests.post", mismatch_post)
    assert list_thread_replies_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        grant_is_current=lambda: True, conversation_id="cid-alpha", root_message_id="m-root",
    ).status == "denied"
    assert mismatch_post.call_count == 2

    # 4. Cross-conversation leak in reply row -> fails closed as unavailable
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {
            "hasMore": False,
            "replies": [{"openMessageId": "r-leak", "openConversationId": "cid-OTHER",
                         "createTime": "2026-12-08 10:10:00", "sender": "外部", "content": "不应泄露"}],
        }}, req_id=2),
    ]))
    leaked = list_thread_replies_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        grant_is_current=lambda: True, conversation_id="cid-alpha", thread_id="tid-99",
    )
    assert leaked.status == "unavailable" and leaked.replies == ()

    # 5. Stagnant cursor -> honest partial
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp({"success": True, "result": {
            "hasMore": True, "nextCursor": cursor_ms,
            "replies": [{"openMessageId": "r-1", "openConversationId": "cid-alpha",
                         "createTime": "2026-12-08 10:10:00", "sender": "张三", "content": "第一条"}],
        }}, req_id=2),
        _mcp_resp({"success": True, "result": {
            "hasMore": True, "nextCursor": cursor_ms,
            "replies": [{"openMessageId": "r-0", "openConversationId": "cid-alpha",
                         "createTime": "2026-12-08 10:01:00", "sender": "李四", "content": "第二条"}],
        }}, req_id=3),
    ]))
    stalled = list_thread_replies_mcp(
        principal=ACTOR_A, settings=_settings(), access_token="tok-a",
        grant_is_current=lambda: True, conversation_id="cid-alpha", thread_id="tid-99",
    )
    assert stalled.status == "partial" and [r.open_message_id for r in stalled.replies] == ["r-0", "r-1"]

    # 6. Internal channels MUST NOT be exposed as raw model tools in ChatPlanner
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    advertised: list[set[str]] = []

    def capture_tools(url, *, json, **kwargs):
        advertised.append({t["function"]["name"] for t in json["tools"]})
        return _resp({"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})

    monkeypatch.setattr("requests.post", capture_tools)
    planner.plan_tool("看看最近的消息", group_messages_enabled=True, group_search_enabled=True)
    assert advertised and not any("mget" in name or "thread" in name for name in advertised[-1])
@pytest.mark.parametrize(("row_conversation", "single_chat", "resolved_group"), [
    ("different-conversation", False, None),
    ("group", True, "group"),
    ("group", "false", None),
])
def test_message_search_rejects_inconsistent_source_metadata(row_conversation, single_chat, resolved_group):
    from eureka.integrations.dingtalk.dws_messages import _parse_message_search_page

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
    status, hits, _, _ = _parse_message_search_page(
        [payload], resolved_group_id=resolved_group, bot_user_ref=None, robot_code="fixture", focus_pattern=None,
        start_utc=datetime(2026, 12, 8, tzinfo=timezone.utc), end_utc=datetime(2026, 12, 9, tzinfo=timezone.utc),
    )
    assert status == "unavailable" and not hits
