from base64 import b64encode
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
from eureka.apps.card_callback import CardCallbackSettings, card_callback_router
from eureka.identity.authorization import Principal
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.tasks.delivery import deliver_one
from eureka.tasks.group_interaction import (
    CONTINUE_ACTION, accept_group_card, process_group_interaction, take_group_delivery,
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
    assert _process(conn) == task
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
    assert _process(conn, public_groups={GROUP}) == task
    sender = Mock()
    sender.send_confirmation_card.return_value = ("ACCEPTED", "card-receipt")
    sender.send_group_interaction.return_value = ("ACCEPTED", "notice-receipt")
    while deliver_one(conn, "T", "I", sender, group_cipher=CIPHER,
                      card_callback=SimpleNamespace(callback_url="https://test.invalid/card")):
        pass
    # Group meetings reserve the only card for final calendar confirmation; private handoff is plain text.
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
    assert "明天给【请填写参会人姓名】拉个会，下午3点，交流会" in response[0]
    assert take_group_delivery(conn, "T", "I", private_task, "group", GROUP,
                               "group_interaction_v1", CIPHER, None, {GROUP}) is None
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)


def test_group_card_keeps_first_contact_fallback_and_does_not_double_queue(conn):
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
    _process(conn)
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


def test_old_meeting_handoff_keeps_private_clarification(conn):
    from eureka.tasks.group_intent import GroupRequest

    task = _send(conn, "old-meeting", "明天给群里所有人拉个会，下午3点，交流会")
    _process(conn)
    principal = Principal("T", "I", "A")
    old = GroupRequest("private", GROUP, question="明天给群里所有人拉个会，下午3点，交流会")
    old_payload = json.dumps({"request": old.encode(), "token": "x" * 43})
    sealed = CIPHER.seal_group_payload(principal, task, "handoff", old_payload)
    conn.execute("UPDATE eureka_secrets.group_interaction_payloads SET ciphertext=%s WHERE task_id=%s",
                 (sealed, task))
    private = _send(conn, "private-resume", f"继续处理 {task}", private=True)
    assert _process(conn) == private
    reply = take_group_delivery(conn, "T", "I", private, "private", "A", "group_interaction_v1",
                                CIPHER, None, ())
    assert "明确参会人姓名" in reply[0]
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)


@pytest.mark.parametrize("question", ["总结本群今天的讨论", "搜索本群今天「上线」"])
def test_fixed_group_result_public_policy_and_sensitive_fallback(conn, monkeypatch, question):
    reader = Mock(return_value=GroupMaterial("partial", (GroupEvidence("周五上线"),)))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    summarizer = Mock()
    summarizer.summarize.return_value = (SummaryPoint("结论", "周五上线", (1,)),)
    task = _send(conn, "public", question)
    assert _process(conn, public_groups={GROUP}, summarizer=summarizer) == task
    assert reader.call_args.args[4].group == GROUP
    response = take_group_delivery(conn, "T", "I", task, "group", GROUP, "group_interaction_v1", CIPHER, None, {GROUP})
    assert "周五上线" in response[0] and "部分" in response[0]
    removed = take_group_delivery(conn, "T", "I", task, "group", GROUP, "group_interaction_v1", CIPHER, None, set())
    assert "周五上线" not in removed[0]
    reader.return_value = GroupMaterial("ok", (GroupEvidence("工资是测试隐私字段"),))
    task = _send(conn, "sensitive", question)
    assert _process(conn, public_groups={GROUP}, summarizer=summarizer) == task
    assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s ORDER BY template", (task,)).fetchall() == [
        ("group_handoff_v1",), ("group_private_notice_v1",),
    ]


def test_unapproved_group_summary_resumes_privately(conn, monkeypatch):
    reader = Mock(return_value=GroupMaterial("ok", (GroupEvidence("周五上线"),)))
    monkeypatch.setattr("eureka.tasks.group_interaction.read_group_interaction", reader)
    task = _send(conn, "quoted", "总结这条消息", text_extra={"isReplyMsg": True, "repliedMsg": {
        "msgId": "message-A", "content": {"text": "周五上线"},
    }})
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
