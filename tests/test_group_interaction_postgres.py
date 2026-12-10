from base64 import b64encode
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock
import json

from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
import psycopg
import pytest

from eureka.agent.group_summary import SummaryPoint
from eureka.agent.planner import PlanningFailed
from eureka.apps.card_callback import CardCallbackSettings, card_callback_router
from eureka.identity.authorization import Principal
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.tasks.delivery import deliver_one
from eureka.tasks.group_intent import GroupRequest, GroupRouteDecision, GroupSearchSlots
from eureka.tasks.group_interaction import (
    CONTINUE_ACTION, ROUTER_BUSY, accept_group_card, parse_public_groups,
    process_group_interaction, take_group_delivery,
)
from eureka.tools.gateway_group_interaction import GroupEvidence, GroupMaterial

BINDING = StreamBinding("T", "I", "bot")
CIPHER = CredentialCipher(b64encode(b"q" * 32).decode())
GROUP = "fixture-group"


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_group_interaction"), cleanup_mode="stop")
    try:
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", server.get_uri())
            cfg = Config(str(Path("alembic.ini").resolve()))
            command.upgrade(cfg, "head")
            yield server.get_uri()
            command.downgrade(cfg, "0035_group_read_reply")
            command.upgrade(cfg, "head")
    finally:
        server.cleanup()


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute("TRUNCATE installations CASCADE")
        connection.execute("INSERT INTO installations VALUES ('T','I',true), ('T','other',true)")
        yield connection


def _send(conn, event_key, content, *, actor="A", private=False, mention=True,
          text_extra=None, binding=BINDING):
    data = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId=event_key,
                senderId=f"s-{actor}", chatbotUserId="robot", senderStaffId=actor,
                conversationId=f"dm-{actor}" if private else GROUP,
                conversationType="1" if private else "2", msgtype="text", isInAtList=mention,
                text={"content": content, **(text_extra or {})})
    return accept_callback(conn, binding, BOT_TOPIC, data, authorization_enabled=True, profile_enabled=True,
                           model_cipher=CIPHER, private_members={"A", "B"}, group_interaction_enabled=True)


def _planner(decision: GroupRouteDecision):
    mock = Mock()
    mock.route_group_request.return_value = decision
    return mock


def _process(conn, **kwargs):
    return process_group_interaction(conn, "T", "I", CIPHER, kwargs.pop("summarizer", Mock()), **kwargs)


def test_group_handoff_is_private_atomic_and_bound(conn, monkeypatch):
    reader = Mock(side_effect=AssertionError("no read before private resume"))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    question = "我明天有什么日程"
    assert _send(conn, "ordinary", question, mention=False) is None
    assert _send(conn, "disallowed", question, actor="C") is None
    task = _send(conn, "group-question", question)
    assert _send(conn, "group-question", question) == task
    planner = _planner(GroupRouteDecision("handoff_private", handoff_scope="personal"))
    assert _process(conn, planner=planner) == task
    assert conn.execute("""
        SELECT conversation_kind,destination_ref,template FROM reply_outbox WHERE task_id=%s ORDER BY template
    """, (task,)).fetchall() == [
        ("private", "A", "group_handoff_v1"), ("group", GROUP, "group_private_notice_v1"),
    ]
    sender = Mock()
    sender.send_group_interaction.return_value = ("ACCEPTED", "synthetic-receipt")
    assert deliver_one(conn, "T", "I", sender, group_cipher=CIPHER)
    assert deliver_one(conn, "T", "I", sender, group_cipher=CIPHER)
    assert {(call.args[0], call.args[1]) for call in sender.send_group_interaction.call_args_list} == {
        ("group", GROUP), ("private", "A"),
    }
    assert all(question not in call.args[2] for call in sender.send_group_interaction.call_args_list)
    command_text = f"继续处理 {task}"
    _send(conn, "wrong-person", command_text, actor="B", private=True)
    _send(conn, "wrong-install", command_text, private=True, binding=StreamBinding("T", "other", "bot"))
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)
    continued = _send(conn, "private-resume", command_text, private=True)
    assert _send(conn, "private-resume", command_text, private=True) == continued
    with conn.transaction():
        assert CIPHER.take_question(conn, Principal("T", "I", "A"), continued) == question
    _send(conn, "private-replay", command_text, private=True)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (1,)


def test_group_meeting_card_asks_for_named_attendees_without_dispatching_write(conn, monkeypatch):
    reader = Mock(side_effect=AssertionError("group attendees must be clarified before accessing data"))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    question = "明天给群里所有人拉个会，下午3点，交流会"
    task = _send(conn, "group-meeting", question)
    planner = _planner(GroupRouteDecision("group_meeting", calendar_request=None))
    assert _process(conn, public_groups={GROUP}, planner=planner) == task
    sender = Mock()
    sender.send_confirmation_card.return_value = ("ACCEPTED", "card-receipt")
    sender.send_group_interaction.return_value = ("ACCEPTED", "notice-receipt")
    while deliver_one(conn, "T", "I", sender, group_cipher=CIPHER,
                      card_callback=SimpleNamespace(callback_url="https://test.invalid/card")):
        pass
    sender.send_confirmation_card.assert_not_called()
    private_handoffs = [
        call.args[2] for call in sender.send_group_interaction.call_args_list
        if call.args[:2] == ("private", "A")
    ]
    assert len(private_handoffs) == 1 and f"继续处理 {task}" in private_handoffs[0]
    private_task = _send(conn, "private-resume-meeting", f"继续处理 {task}", private=True)
    assert _process(conn, public_groups={GROUP}) == private_task
    response = take_group_delivery(conn, "T", "I", private_task, "private", "A",
                                   "group_interaction_v1", CIPHER, None, {GROUP})
    assert "明确参会人姓名" in response[0]
    assert take_group_delivery(conn, "T", "I", private_task, "group", GROUP,
                               "group_interaction_v1", CIPHER, None, {GROUP}) is None
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)


def test_group_card_keeps_first_contact_fallback_and_does_not_double_queue(conn):
    # Layer 1 SENSITIVE ("我的待办") hands off immediately even without LLM planner
    task = _send(conn, "group-card", "查我的待办")
    _process(conn)
    sender = Mock()
    sender.send_confirmation_card.return_value = ("ACCEPTED", "card-receipt")
    sender.send_group_interaction.return_value = ("ACCEPTED", "notice-receipt")
    while not sender.send_confirmation_card.called:
        assert deliver_one(conn, "T", "I", sender, group_cipher=CIPHER,
                           card_callback=SimpleNamespace(callback_url="https://test.invalid/card"))
    token = sender.send_confirmation_card.call_args.kwargs["callback_url"].rsplit("/", 1)[-1]
    assert accept_group_card(conn, BINDING, task, "A", token, CIPHER) == "private_message_required"
    with pytest.raises(PermissionError):
        accept_group_card(conn, BINDING, task, "B", token, CIPHER)
    _send(conn, "first-dm", "/help", private=True)
    with pytest.raises(PermissionError):
        accept_group_card(conn, BINDING, task, "A", "x" * 43, CIPHER)
    assert accept_group_card(conn, BINDING, task, "A", token, CIPHER) == "queued"
    assert accept_group_card(conn, BINDING, task, "A", token, CIPHER) == "already_queued"
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (1,)


@pytest.mark.parametrize(("expire", "state", "text"), [
    (False, "queued", "已接续"),
    (True, "unavailable", "已过期"),
])
def test_group_card_callback_refreshes_original_card(conn, database, expire, state, text):
    task = _send(conn, "request", "我明天的日程")
    planner = _planner(GroupRouteDecision("handoff_private", handoff_scope="personal"))
    _process(conn, planner=planner)
    sender = Mock()
    sender.send_confirmation_card.return_value = ("ACCEPTED", "card-receipt")
    sender.send_group_interaction.return_value = ("ACCEPTED", "notice-receipt")
    while not sender.send_confirmation_card.called:
        assert deliver_one(conn, "T", "I", sender, group_cipher=CIPHER,
                           card_callback=SimpleNamespace(callback_url="https://test.invalid/card"))
    token = sender.send_confirmation_card.call_args.kwargs["callback_url"].rsplit("/", 1)[-1]
    _send(conn, "private-help", "/help", private=True)
    if expire:
        conn.execute("DELETE FROM eureka_secrets.group_interaction_payloads WHERE task_id=%s", (task,))
    settings = CardCallbackSettings(BINDING, "https://test.invalid/callbacks/dingtalk/card",
                                    "/callbacks/dingtalk/card", "test-id", "test-key", database, CIPHER)
    updater = Mock()
    updater.update_confirmation_card.return_value = "ACCEPTED"
    app = FastAPI()
    app.include_router(card_callback_router(settings, card_updater=updater, group_cipher=CIPHER))
    client = TestClient(app)
    params = {"corpId": "T", "userId": "A", "outTrackId": str(task),
              "content": {"cardPrivateData": {"actionIds": [CONTINUE_ACTION]}}}
    url = f"/callbacks/dingtalk/card/{token}"
    assert client.post(url, json={**params, "userId": "B"}).status_code == 403
    updater.update_confirmation_card.assert_not_called()
    assert client.post(url, json=params).json() == {"status": state}
    assert updater.update_confirmation_card.call_args.kwargs["card_biz_id"] == str(task)
    updated = updater.update_confirmation_card.call_args.kwargs["card_data"]
    assert len(updated["contents"]) == 1 and text in updated["contents"][0]["text"]
    assert client.post(url, json=params).json() == {"status": "unavailable" if expire else "already_queued"}
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0 if expire else 1,)


def test_persisted_group_attendees_handoff_keeps_private_clarification(conn):
    task = _send(conn, "old-meeting", "明天给群里所有人拉个会，下午3点，交流会")
    planner = _planner(GroupRouteDecision("group_meeting", calendar_request=None))
    _process(conn, planner=planner)
    private = _send(conn, "private-resume", f"继续处理 {task}", private=True)
    assert _process(conn) == private
    reply = take_group_delivery(conn, "T", "I", private, "private", "A", "group_interaction_v1",
                                CIPHER, None, ())
    assert "明确参会人姓名" in reply[0]
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)


@pytest.mark.parametrize(("question", "decision"), [
    ("总结本群今天的讨论", GroupRouteDecision("history", start_date=date(2026, 12, 9), end_date=date(2026, 12, 9))),
    ("搜索本群今天「上线」", GroupRouteDecision("search", search_slots=GroupSearchSlots(keywords=("上线",)))),
])
def test_fixed_group_result_public_policy_and_sensitive_fallback(conn, monkeypatch, question, decision):
    reader = Mock(return_value=GroupMaterial("partial", (GroupEvidence("周五上线"),)))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    summarizer = Mock()
    summarizer.summarize.return_value = (SummaryPoint("结论", "周五上线", (1,)),)
    planner = _planner(decision)
    task = _send(conn, "public", question)
    assert _process(conn, public_groups={GROUP}, summarizer=summarizer, planner=planner) == task
    assert reader.call_args.args[4].group == GROUP
    response = take_group_delivery(conn, "T", "I", task, "group", GROUP, "group_interaction_v1", CIPHER, None, {GROUP})
    assert "周五上线" in response[0] and "部分" in response[0]
    removed = take_group_delivery(conn, "T", "I", task, "group", GROUP, "group_interaction_v1", CIPHER, None, set())
    assert "周五上线" not in removed[0]
    reader.return_value = GroupMaterial("ok", (GroupEvidence("工资是测试隐私字段"),))
    task = _send(conn, "sensitive", question)
    assert _process(conn, public_groups={GROUP}, summarizer=summarizer, planner=planner) == task
    assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s ORDER BY template", (task,)).fetchall() == [
        ("group_handoff_v1",), ("group_private_notice_v1",),
    ]


def test_unapproved_group_summary_resumes_privately_even_via_conservative_fallback(conn, monkeypatch):
    reader = Mock(return_value=GroupMaterial("ok", (GroupEvidence("周五上线"),)))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    task = _send(conn, "quoted", "总结这条消息", text_extra={"isReplyMsg": True, "repliedMsg": {
        "msgId": "message-A", "content": {"text": "周五上线"},
    }})
    # Even with planner=None, Layer 3 conservative fallback handles protocol quote + "总结" safely
    assert _process(conn) == task
    reader.assert_not_called()
    private_task = _send(conn, "resume", "继续处理", private=True)
    summarizer = Mock()
    summarizer.summarize.return_value = (SummaryPoint("结论", "周五上线", (1,)),)
    _process(conn, summarizer=summarizer)
    assert reader.call_args.kwargs == {"private": True}
    assert reader.call_args.args[4].group == GROUP
    response = take_group_delivery(conn, "T", "I", private_task, "private", "A", "group_interaction_v1", CIPHER, None, set())
    assert "周五上线 [1]" in response[0] and "出处" in response[0]
    assert take_group_delivery(conn, "T", "I", private_task, "group", GROUP, "group_interaction_v1", CIPHER, None, set()) is None


def test_all_groups_natural_search_and_sensitive_bound_private_and_busy_fallback(conn, monkeypatch):
    captured = []

    def fake_reader(conn_, oauth_, dws_, principal_, request_, *, private, slots=None):
        captured.append((request_.action, request_.group, private, slots))
        return GroupMaterial(
            "ok",
            (GroupEvidence("订了六杯柠檬茶", sender="同事乙"),),
            used_fallback="柠檬" if (slots and slots.fallback_keyword == "柠檬") else "",
            searched_keywords=slots.keywords if slots else (),
            span_label="2026-12-07 至 2026-12-09",
        )

    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", fake_reader)
    all_groups = parse_public_groups(None)

    # 1. All-groups mode handles natural search directly in group via 1 Layer 2 call
    planner = _planner(GroupRouteDecision(
        "search",
        search_slots=GroupSearchSlots(keywords=("柠檬水",), fallback_keyword="柠檬", sort_by="relevance"),
    ))
    t_pub = _send(conn, "natural-group-search", "搜本群关于柠檬水的内容")
    assert _process(conn, public_groups=all_groups, planner=planner) == t_pub
    assert captured[-1][0] == "search" and captured[-1][1] == GROUP and captured[-1][2] is False
    reply = take_group_delivery(conn, "T", "I", t_pub, "group", GROUP, "group_interaction_v1", CIPHER, None, all_groups)
    assert "订了六杯柠檬茶" in reply[0] and "已按「柠檬」扩大搜索" in reply[0]

    # 2. Layer 1 SENSITIVE current-group query goes to DM AND preserves bound GROUP (never unbound model_query!)
    planner.route_group_request.return_value = GroupRouteDecision(
        "search", search_slots=GroupSearchSlots(keywords=("工资",), sort_by="latest"),
    )
    t_sens = _send(conn, "sensitive-group-search", "找本群今天「张三的工资」")
    assert _process(conn, public_groups=all_groups, planner=planner) == t_sens
    # Zero reads in group before DM resume
    assert len(captured) == 1
    priv_task = _send(conn, "resume-sensitive", f"继续处理 {t_sens}", private=True)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)
    assert _process(conn, public_groups=all_groups, planner=planner) == priv_task
    assert captured[-1][0] == "search" and captured[-1][1] == GROUP and captured[-1][2] is True
    dm_reply = take_group_delivery(conn, "T", "I", priv_task, "private", "A", "group_interaction_v1", CIPHER, None, all_groups)
    assert "本群消息检索结果" in dm_reply[0] and "订了六杯柠檬茶" in dm_reply[0]

    # 3. Layer 2 PlanningFailed on non-quote request returns honest busy message with zero reads/writes
    failing_planner = Mock()
    failing_planner.route_group_request.side_effect = PlanningFailed("timeout")
    t_busy = _send(conn, "router-busy", "明天给群里所有人拉个会")
    assert _process(conn, public_groups=all_groups, planner=failing_planner) == t_busy
    assert len(captured) == 2
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
    busy_reply = take_group_delivery(conn, "T", "I", t_busy, "group", GROUP, "group_interaction_v1", CIPHER, None, all_groups)
    assert busy_reply[0] == ROUTER_BUSY


def test_explicit_current_group_search_stays_in_group_when_model_chooses_handoff(conn, monkeypatch):
    reader = Mock(return_value=GroupMaterial("ok", (GroupEvidence("灰度方案已更新"),)))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    planner = _planner(GroupRouteDecision("handoff_private", handoff_scope="current_group"))
    task = _send(conn, "ordinary-group-search", "@EurekaLocal 搜一下本群关于灰度方案的讨论")
    assert _process(conn, planner=planner, public_groups={GROUP}) == task
    planner.route_group_request.assert_called_once_with("搜一下本群关于灰度方案的讨论", has_quote=False)
    assert reader.call_args.args[4].group == GROUP
    assert reader.call_args.args[4].bot_user_ref == "robot"
    assert reader.call_args.kwargs == {"private": False, "slots": GroupSearchSlots(keywords=("灰度方案",))}
    assert conn.execute("SELECT conversation_kind,destination_ref FROM reply_outbox WHERE task_id=%s",
                        (task,)).fetchall() == [("group", GROUP)]


def test_group_read_denial_explains_permission_in_group_without_handoff(conn, monkeypatch):
    reader = Mock(return_value=GroupMaterial("denied"))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    planner = _planner(GroupRouteDecision("search", search_slots=GroupSearchSlots(keywords=("灰度",))))
    task = _send(conn, "read-denied", "搜一下本群关于灰度的消息")
    assert _process(conn, planner=planner, public_groups={GROUP}) == task
    assert conn.execute("SELECT conversation_kind,template FROM reply_outbox WHERE task_id=%s",
                        (task,)).fetchall() == [("group", "group_interaction_v1")]
    reply = take_group_delivery(conn, "T", "I", task, "group", GROUP, "group_interaction_v1", CIPHER, None, {GROUP})
    assert "当前账号无法读取本群消息" in reply[0]


def test_explicit_quote_of_eureka_reply_can_still_be_summarized(conn):
    task = _send(conn, "quote-own-reply", "再精简成 3 条", text_extra={
        "isReplyMsg": True,
        "repliedMsg": {"msgId": "eureka-summary", "conversationId": GROUP,
                       "content": {"text": "这是 @EurekaLocal 上一次生成的测试总结。"}},
    })
    summarizer = Mock()
    summarizer.summarize.return_value = (SummaryPoint("结论", "已生成测试总结", (1,)),)
    assert _process(conn, planner=_planner(GroupRouteDecision("quote")),
                    public_groups={GROUP}, summarizer=summarizer) == task
    assert summarizer.summarize.call_args.args[0][0].content == "这是 @EurekaLocal 上一次生成的测试总结。"
    assert conn.execute("SELECT conversation_kind,template FROM reply_outbox WHERE task_id=%s",
                        (task,)).fetchall() == [("group", "group_interaction_v1")]
