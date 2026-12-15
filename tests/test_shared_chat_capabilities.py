"""Unit tests for P0+P1 shared private/group context, reply policy, and GroupMessageService."""
from datetime import date, datetime, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from eureka.agent.group_summary import SummaryPoint
from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_messages import MessageSearchHit, MessageSearchResult
from eureka.tasks.group_intent import GroupRequest, GroupSearchSlots
from eureka.tasks.quoted_write import QuotedWrite
from eureka.tasks.reply_policy import (
    ALL_PUBLIC_GROUPS,
    evaluate_reply_audience,
    group_allows_public_reply,
    parse_public_groups,
)
from eureka.tasks.request_context import RequestContext
from eureka.tools import group_message_service as svc
from eureka.tools.group_message_service import (
    GroupMessageEvidence,
    GroupMessageService,
    extract_evidence,
    filter_scoped_group_hits,
    is_trigger_message,
    read_group_history_core,
    resolve_visible_group,
    search_group_slots_core,
    summarize_evidence,
)
from eureka.workplace.entities import Candidate, Resolution
from eureka.workplace.retrieval import Evidence, SearchResult, SearchScope

SHANGHAI = ZoneInfo("Asia/Shanghai")


def _lease(kind="private", *, actor="user-A", conversation="dm-A", bot_user_ref="bot-1"):
    return SimpleNamespace(
        tenant="T",
        installation="I",
        task_id=uuid4(),
        actor=actor,
        conversation=conversation,
        kind=kind,
        bot_user_ref=bot_user_ref,
    )


def test_request_context_private_and_group_trusted_construction_and_redaction():
    principal = Principal("T", "I", "user-A")
    now = datetime(2026, 12, 15, 10, 0, tzinfo=SHANGHAI)
    quote = QuotedWrite("calendar", "绝密会议内容", now, source_group="cid-group-1")

    dm_ctx = RequestContext.from_private(
        _lease("private", conversation="dm-A"), principal, "帮我安排会议",
        received_at=now, quoted_write=quote,
    )
    assert dm_ctx.is_private and not dm_ctx.is_group
    assert dm_ctx.tenant_id == "T" and dm_ctx.installation_id == "I" and dm_ctx.user_id == "user-A"
    assert dm_ctx.source_group_id == "cid-group-1" and dm_ctx.has_bound_group
    assert dm_ctx.bot_dm_conversation_id == "dm-A"
    assert "帮我安排会议" not in repr(dm_ctx)
    assert "绝密会议内容" not in repr(dm_ctx)

    grp_req = GroupRequest(
        "history", "cid-group-1", question="总结昨天的讨论",
        quote="引用原文", message_id="msg-q1",
        trigger_message_id="trig-1", trigger_open_message_id="open-trig-1",
    )
    grp_ctx = RequestContext.from_group(
        _lease("group", conversation="cid-group-1"), principal, grp_req, received_at=now,
    )
    assert grp_ctx.is_group and not grp_ctx.is_private
    assert grp_ctx.source_group_id == "cid-group-1"
    assert grp_ctx.bot_dm_conversation_id is None
    assert grp_ctx.trigger_message_id == "trig-1"
    assert grp_ctx.trigger_open_message_id == "open-trig-1"
    assert "总结昨天的讨论" not in repr(grp_ctx)
    assert "引用原文" not in repr(grp_ctx)


def test_request_context_fail_closed_on_actor_or_group_mismatch():
    principal = Principal("T", "I", "user-A")
    with pytest.raises(PermissionError):
        RequestContext.from_private(_lease("private", actor="user-B"), principal, "hi")
    with pytest.raises(PermissionError):
        RequestContext.from_private(_lease("group", conversation="cid-1"), principal, "hi")
    with pytest.raises(PermissionError):
        RequestContext.from_group(
            _lease("group", conversation="cid-1"),
            principal,
            GroupRequest("history", "cid-OTHER", question="hi"),
        )
    with pytest.raises(PermissionError):
        RequestContext(principal, "cid-1", "group", "hi", source_group_id="cid-2")
    with pytest.raises(ValueError):
        RequestContext(principal, "", "private", "hi")


def test_reply_policy_enforces_private_group_and_pii_boundaries():
    principal = Principal("T", "I", "user-A")
    dm_ctx = RequestContext.from_private(_lease("private"), principal, "查我的日程")
    grp_ctx = RequestContext.from_group(
        _lease("group", conversation="cid-public"),
        principal,
        GroupRequest("history", "cid-public", question="总结今天讨论"),
    )

    assert evaluate_reply_audience(dm_ctx, contains_personal_data=True, reply_text="13800138000") == "private"
    assert evaluate_reply_audience(grp_ctx, public_groups=frozenset({"cid-public"}), contains_personal_data=True) == "handoff_private"
    assert evaluate_reply_audience(grp_ctx, public_groups=frozenset({"cid-other"}), reply_text="结论：周五上线") == "handoff_private"
    assert evaluate_reply_audience(grp_ctx, public_groups=frozenset({"cid-public"}), reply_text="请联系 13800138000") == "handoff_private"
    assert evaluate_reply_audience(grp_ctx, public_groups=frozenset({"cid-public"}), reply_text="结论：周五上线") == "group"
    assert evaluate_reply_audience(grp_ctx, public_groups=parse_public_groups("*"), reply_text="结论：周五上线") == "group"
    assert group_allows_public_reply("any-cid", frozenset({ALL_PUBLIC_GROUPS}))
    assert not group_allows_public_reply("any-cid", frozenset())


@pytest.mark.parametrize(("res_status", "candidates", "expected_status"), [
    ("denied", (), "denied"),
    ("unavailable", (), "unavailable"),
    ("no_match", (), "group_not_found"),
    ("clarify", (Candidate("T", "I", "group", "c1", "测试群1"), Candidate("T", "I", "group", "c2", "测试群2")), "clarify_group"),
    ("partial", (), "group_not_found"),
    ("partial", (Candidate("T", "I", "group", "c1", "测试群1"),), "group_partial"),
    ("resolved", (Candidate("T", "I", "group", "c1", "测试群"),), "ok"),
])
def test_resolve_visible_group_maps_all_statuses_and_expected_ref(monkeypatch, res_status, candidates, expected_status):
    principal = Principal("T", "I", "user-A")
    fake_source = Mock()
    fake_source.resolve.return_value = Resolution(res_status, candidates)
    monkeypatch.setattr(svc, "DwsGroupMcpSource", Mock(return_value=fake_source))

    result = resolve_visible_group(principal, Mock(), "tok", "测试群", grant_is_current=lambda: True)
    assert result.status == expected_status
    if expected_status == "ok":
        assert result.group_id == "c1" and result.group_name == "测试群"
        mismatch = resolve_visible_group(
            principal, Mock(), "tok", "测试群", grant_is_current=lambda: True, expected_group_ref="c-other",
        )
        assert mismatch.status == "unavailable"


def test_read_group_history_core_skips_c06_when_group_id_is_trusted(monkeypatch):
    principal = Principal("T", "I", "user-A")
    scope = SearchScope("T", "I", "message", "cid-trusted")
    other_scope = SearchScope("T", "I", "message", "cid-other")
    t1 = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)

    c06_ctor = Mock(side_effect=AssertionError("C06 must not be called when group_id is already trusted"))
    monkeypatch.setattr(svc, "DwsGroupMcpSource", c06_ctor)
    monkeypatch.setattr(svc, "DwsGroupMessagesMcpSource", Mock(return_value=Mock()))
    monkeypatch.setattr(
        svc,
        "retrieve",
        Mock(return_value=SearchResult("ok", (
            Evidence(scope, "m-2", t2, "乙", "第二条"),
            Evidence(scope, "m-trig", t2, "甲", "@Eureka 总结一下"),
            Evidence(other_scope, "m-leak", t1, "丙", "异群泄漏"),
            Evidence(scope, "m-1", t1, "甲", "第一条"),
        ))),
    )

    res = read_group_history_core(
        principal,
        Mock(),
        "tok",
        grant_is_current=lambda: True,
        start_utc=t1,
        end_utc=t2,
        group_id="cid-trusted",
        exclude_trigger=lambda mid, text: is_trigger_message(mid, text, question="总结一下", trigger_message_id="m-trig"),
        date_range=(date(2026, 12, 14), date(2026, 12, 14)),
        span_label="昨日",
    )
    c06_ctor.assert_not_called()
    assert res.status == "ok"
    assert res.group_id == "cid-trusted"
    assert [m.resource_ref for m in res.messages] == ["m-1", "m-2"]
    assert res.span_label == "昨日"


def test_read_group_history_core_resolves_group_name_for_private_chat(monkeypatch):
    principal = Principal("T", "I", "user-A")
    scope = SearchScope("T", "I", "message", "cid-resolved")
    t1 = datetime(2026, 12, 14, 2, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 14, 3, 0, tzinfo=timezone.utc)

    c06 = Mock()
    c06.resolve.return_value = Resolution("resolved", (Candidate("T", "I", "group", "cid-resolved", "测试群"),))
    monkeypatch.setattr(svc, "DwsGroupMcpSource", Mock(return_value=c06))
    monkeypatch.setattr(svc, "DwsGroupMessagesMcpSource", Mock(return_value=Mock()))
    monkeypatch.setattr(
        svc,
        "retrieve",
        Mock(return_value=SearchResult("ok", (Evidence(scope, "m-1", t1, "甲", "讨论内容"),))),
    )

    res = GroupMessageService.read_history(
        principal, Mock(), "tok",
        grant_is_current=lambda: True, start_utc=t1, end_utc=t2, group_name="测试群",
    )
    assert res.status == "ok" and res.group_id == "cid-resolved" and res.group_name == "测试群"
    assert len(res.messages) == 1


def test_extract_and_summarize_evidence_handles_mixed_types_none_times_and_failures():
    scope = SearchScope("T", "I", "message", "cid-1")
    t1 = datetime(2026, 12, 14, 9, 0, tzinfo=SHANGHAI)
    t2 = datetime(2026, 12, 14, 10, 0, tzinfo=SHANGHAI)
    items = [
        Evidence(scope, "m2", t2, "乙", "第二条"),
        GroupMessageEvidence("无时间A", None, "丙", "m0a"),
        GroupMessageEvidence("无时间B", None, "丁", "m0b"),
        MessageSearchHit("m1", "cid-1", "测试群", False, t1, "甲", "第一条"),
        GroupMessageEvidence("   ", t1, "空", "m-empty"),
    ]
    extracted = extract_evidence(items)
    assert [e.message_id for e in extracted] == ["m0a", "m0b", "m1", "m2"]
    assert len(extract_evidence(items, max_items=2)) == 2

    summarizer = Mock()
    summarizer.summarize.return_value = (
        SummaryPoint("结论", "周五发版", (1,)),
        SummaryPoint("待办", "小林补测试", (2,)),
    )
    text = summarize_evidence(items, summarizer=summarizer, title="测试群总结", span_label="本周", partial=True)
    assert text == "测试群总结（本周，部分消息）\n\n结论\n• 周五发版\n\n待办\n• 小林补测试"

    assert summarize_evidence([], summarizer=summarizer, partial=True) == "本次未在已读取的消息里找到结果，读取范围不完整。"
    assert summarize_evidence([], summarizer=summarizer, partial=False) == "这段时间未找到可用的文字消息。"

    failing = Mock()
    failing.summarize.side_effect = PlanningFailed("timeout")
    assert summarize_evidence(items, summarizer=failing) == "暂时无法生成总结，请稍后重试。"


def test_search_group_slots_core_filters_and_deduplicates():
    principal = Principal("T", "I", "user-A")
    now = datetime(2026, 12, 14, 10, 0, tzinfo=timezone.utc)
    start = datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)
    hits = (
        MessageSearchHit("m-1", "cid-1", "测试群", False, now, "甲", "验收通过"),
        MessageSearchHit("m-other", "cid-2", "其他群", False, now, "甲", "验收通过"),
        MessageSearchHit("m-dm", "dm-1", "单聊", True, now, "甲", "验收通过"),
    )
    slots = GroupSearchSlots(keywords=("验收", "通过"), sort_by="relevance")
    filtered = filter_scoped_group_hits(hits, group_id="cid-1", slots=slots)
    assert [h.open_message_id for h in filtered] == ["m-1"]

    query_fn = Mock(return_value=MessageSearchResult("ok", hits))
    res = search_group_slots_core(
        principal=principal, settings=Mock(), access_token="tok",
        group_id="cid-1", slots=slots, start_utc=start, end_utc=now,
        grant_is_current=lambda: True, query_hits_fn=query_fn,
    )
    assert res.status == "ok"
    assert [e.message_id for e in res.evidence] == ["m-1"]
    assert query_fn.call_count == 2


def test_dws_message_parser_preserves_same_group_quote_and_drops_cross_group_quote():
    from eureka.integrations.dingtalk.dws_messages import _extract_message_snippet, _is_eureka_interaction

    same_group = {
        "openConversationId": "cid-1",
        "content": "所有人都要参加",
        "quotedMessage": {
            "openConversationId": "cid-1",
            "sender": "熊关越",
            "content": "青柠项目的绩效和薪资核对表今晚发群里",
        },
    }
    assert _extract_message_snippet(same_group, expected_conversation_id="cid-1") == (
        "[回复 熊关越：青柠项目的绩效和薪资核对表今晚发群里] 所有人都要参加"
    )

    cross_group = {
        "openConversationId": "cid-1",
        "content": "所有人都要参加",
        "quotedMessage": {
            "openConversationId": "cid-FOREIGN",
            "sender": "外群人",
            "content": "绝密外群内容",
        },
    }
    assert _extract_message_snippet(cross_group, expected_conversation_id="cid-1") == "所有人都要参加"

    missing_cid_quote = {
        "openConversationId": "cid-1",
        "content": "同意",
        "quotedMessage": {"sender": "某人", "content": "未知来源引用"},
    }
    assert _extract_message_snippet(missing_cid_quote, expected_conversation_id="cid-1") == "同意"

    # atOpenDingTalkIds matching bot_user_ref filters out Eureka invocations
    assert _is_eureka_interaction(
        {"content": "总结下今天的消息", "atOpenDingTalkIds": ["bot-open-id"]},
        bot_user_ref="bot-open-id",
        robot_code="robot",
    ) is True


def test_group_summarizer_prompt_enforces_topic_context_and_actors(monkeypatch):
    import json
    from eureka.agent.group_summary import GroupSummarizer

    captured = {}

    def fake_post(url, **kw):
        captured["json"] = kw["json"]
        return Mock(
            status_code=200,
            json=lambda: {"choices": [{"message": {"content": json.dumps({
                "points": [
                    {"section": "结论", "text": "青柠项目的绩效和薪资核对表今晚发群里，所有人都要参加", "sources": [1]},
                    {"section": "待办", "text": "由熊关越(熊关月)将鉴权流程整理成3条要点发给熊关越", "sources": [2]},
                ],
            }, ensure_ascii=False)}}]},
        )

    summarizer = GroupSummarizer("https://model.invalid/v1/chat/completions", "test-model", "key")
    monkeypatch.setattr(summarizer._session, "post", fake_post)
    points = summarizer.summarize([
        GroupMessageEvidence("[回复 熊关越：青柠项目的绩效和薪资核对表今晚发群里] 所有人都要参加", None, "熊关越", "m-1"),
        GroupMessageEvidence("@熊关越(熊关月) 把这个鉴权流程整理成 3 条要点发我", None, "熊关越", "m-2"),
    ])
    sys_prompt = captured["json"]["messages"][0]["content"]
    assert "[回复" in sys_prompt and "由谁做什么" in sys_prompt and "发给谁" in sys_prompt
    assert len(points) == 2 and "青柠项目" in points[0].text and "熊关越(熊关月)" in points[1].text
