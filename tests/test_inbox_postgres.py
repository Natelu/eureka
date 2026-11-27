from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from eureka.tasks.inbox import InboundEvent, receive


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri.replace("postgresql://", "postgresql+psycopg://", 1))
            command.upgrade(Config("alembic.ini"), "head")
            yield uri
            command.downgrade(Config("alembic.ini"), "base")
    finally:
        server.cleanup()


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute("TRUNCATE installations CASCADE")
        connection.execute("INSERT INTO installations VALUES ('T', 'I', true), ('T', 'off', false)")
        yield connection


EVENT = InboundEvent("T", "I", "event", "A", "private")


def counts(conn):
    return conn.execute("""SELECT (SELECT count(*) FROM event_inbox),
                           (SELECT count(*) FROM tasks), (SELECT count(*) FROM jobs)""").fetchone()


def test_concurrent_replay(conn, database):
    barrier = Barrier(2)

    def deliver():
        with psycopg.connect(database, autocommit=True) as session:
            barrier.wait(timeout=5)
            return receive(session, EVENT)

    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(deliver) for _ in range(2)]
        assert tasks[0].result() == tasks[1].result()
    assert counts(conn) == (1, 1, 1)


def test_rollback_on_job_failure(conn):
    conn.execute("ALTER TABLE jobs ADD CONSTRAINT reject_jobs CHECK (false)")
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            receive(conn, EVENT)
        assert counts(conn) == (0, 0, 0)
    finally:
        conn.execute("ALTER TABLE jobs DROP CONSTRAINT reject_jobs")
    receive(conn, EVENT)
    assert counts(conn) == (1, 1, 1)


def test_deny_cross_tenant_and_disabled(conn):
    for event in (replace(EVENT, tenant_id="other"), replace(EVENT, installation_id="off")):
        with pytest.raises(PermissionError):
            receive(conn, event)
    assert counts(conn) == (0, 0, 0)


def test_actor_or_conversation_collision(conn):
    receive(conn, EVENT)
    for event in (replace(EVENT, actor_ref="B"), replace(EVENT, conversation_ref="group")):
        with pytest.raises(ValueError):
            receive(conn, event)
    assert counts(conn) == (1, 1, 1)


def test_stream_callback_contract(conn):
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback

    binding = StreamBinding("T", "I", "bot")
    message = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId="private-msg",
                   senderId="sender", chatbotUserId="robot", senderStaffId="A", conversationId="dm",
                   conversationType="1", msgtype="text", text={"content": "/help"})
    task = accept_callback(conn, binding, BOT_TOPIC, message)
    assert task == accept_callback(conn, binding, BOT_TOPIC, message)
    group = dict(message, conversationType="2", conversationId="group", msgId="group-msg")
    for mention in (False, "true", None):
        assert accept_callback(conn, binding, BOT_TOPIC, dict(group, isInAtList=mention)) is None
    assert accept_callback(conn, binding, BOT_TOPIC, dict(group, isInAtList=True)) != task
    assert accept_callback(conn, binding, BOT_TOPIC, dict(message, senderId="robot")) is None
    for key in ("senderCorpId", "chatbotCorpId", "robotCode"):
        with pytest.raises(PermissionError):
            accept_callback(conn, binding, BOT_TOPIC, dict(message, **{key: "other"}))
    for key, invalid in (("senderStaffId", None), ("msgId", ""), ("text", {"content": "other"}),
                         ("conversationType", "unknown")):
        with pytest.raises(ValueError):
            accept_callback(conn, binding, BOT_TOPIC, dict(message, **{key: invalid}))
    with pytest.raises(ValueError):
        accept_callback(conn, binding, BOT_TOPIC,
                        dict(message, conversationType="2", isInAtList=True))
    assert counts(conn) == (2, 2, 2)
    assert conn.execute("SELECT conversation_kind, command FROM event_inbox ORDER BY 1").fetchall() == [
        ("group", "help"), ("private", "help")]


def test_help_outbox_atomic_replay(conn):
    from eureka.tasks.help_reply import process_help

    event = replace(EVENT, conversation_kind="private", command="help")
    task = receive(conn, event)
    conn.execute("ALTER TABLE reply_outbox ADD CONSTRAINT reject_reply CHECK (false)")
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            process_help(conn, "T", "I")
        assert counts(conn) == (1, 1, 1)
        assert conn.execute("SELECT status FROM tasks").fetchone() == ("QUEUED",)
    finally:
        conn.execute("ALTER TABLE reply_outbox DROP CONSTRAINT reject_reply")
    assert process_help(conn, "wrong", "I") is None
    conn.execute("UPDATE installations SET active=false")
    assert process_help(conn, "T", "I") is None
    conn.execute("UPDATE installations SET active=true")
    assert process_help(conn, "T", "I") == task
    assert receive(conn, event) == task
    assert process_help(conn, "T", "I") is None
    assert counts(conn) == (1, 1, 0)
    assert conn.execute("SELECT destination_ref, delivery_status FROM reply_outbox").fetchall() == [
        ("A", "PENDING")]


def test_sdk_ack_after_commit(conn, database):
    import asyncio
    from dingtalk_stream.frames import CallbackMessage, Headers

    from eureka.apps.bot import InboxHandler
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding

    handler = InboxHandler(StreamBinding("T", "I", "bot"), database)
    callback = CallbackMessage()
    callback.headers = Headers()
    callback.headers.topic = BOT_TOPIC
    callback.headers.message_id = "delivery-1"
    callback.data = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId="sdk-msg",
                         senderId="sender", chatbotUserId="robot", senderStaffId="A", conversationId="dm",
                         conversationType="1", msgtype="text", text={"content": "/help"})
    conn.execute("ALTER TABLE jobs ADD CONSTRAINT fail_job CHECK (false)")
    try:
        assert asyncio.run(handler.raw_process(callback)).code == 500
        assert counts(conn) == (0, 0, 0)
    finally:
        conn.execute("ALTER TABLE jobs DROP CONSTRAINT fail_job")
    ack = asyncio.run(handler.raw_process(callback))
    assert ack.code == 200 and ack.headers.message_id == "delivery-1"
    assert counts(conn) == (1, 1, 1)
    callback.data["senderCorpId"] = "different"
    assert asyncio.run(handler.raw_process(callback)).code == 400


def test_delivery_concurrent_workers_and_crash(conn, database):
    from unittest.mock import Mock
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.help_reply import process_help

    event = replace(EVENT, conversation_kind="private", command="help")
    receive(conn, event)
    process_help(conn, "T", "I")
    sender = Mock()
    sender.send_help.return_value = ("ACCEPTED", "synthetic-receipt")
    barrier = Barrier(2)

    def deliver():
        with psycopg.connect(database) as session:
            barrier.wait(timeout=5)
            return deliver_one(session, "T", "I", sender)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(deliver) for _ in range(2)]
        assert sorted(f.result() for f in futures) == [False, True]
    sender.send_help.assert_called_once_with("private", "A")
    assert conn.execute("SELECT delivery_status, process_query_key FROM reply_outbox").fetchone() == (
        "ACCEPTED", "synthetic-receipt")

    receive(conn, replace(event, event_key="another"))
    process_help(conn, "T", "I")
    sender.send_help.side_effect = RuntimeError("simulated process loss")
    with pytest.raises(RuntimeError):
        deliver_one(conn, "T", "I", sender)
    conn.execute("UPDATE reply_outbox SET started_at=now()-interval '3 minutes' WHERE delivery_status='SENDING'")
    assert not deliver_one(conn, "T", "I", sender)
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE delivery_status='UNKNOWN'").fetchone() == (1,)
    assert sender.send_help.call_count == 2


@pytest.mark.parametrize("read", [True, False])
def test_bounded_receipt_verification(conn, read):
    from unittest.mock import Mock
    from eureka.tasks.delivery import deliver_one, verify_one
    from eureka.tasks.help_reply import process_help

    receive(conn, replace(EVENT, conversation_kind="private", command="help"))
    process_help(conn, "T", "I")
    sender = Mock()
    sender.send_help.return_value = ("ACCEPTED", "synthetic-key")
    sender.read_confirmed.return_value = read
    deliver_one(conn, "T", "I", sender)
    assert not verify_one(conn, "other", "I", sender)
    assert verify_one(conn, "T", "I", sender)
    assert not verify_one(conn, "T", "I", sender)
    for _ in range(3):
        conn.execute("UPDATE reply_outbox SET next_verification_at=now()")
        verify_one(conn, "T", "I", sender)
    assert conn.execute("SELECT delivery_status, verification_count FROM reply_outbox").fetchone() == (
        ("DELIVERED", 1) if read else ("ACCEPTED", 3))
    sender.send_help.assert_called_once()
    sender.read_confirmed.assert_called_with("private", "A", "synthetic-key")


def test_grant_binding_revocation_and_replay(conn):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization, revoke

    a, b = Principal("T", "I", "A"), Principal("T", "I", "B")
    uri = "https://test.invalid/callback"
    task = receive(conn, EVENT)
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    ref = uuid4()
    with pytest.raises(PermissionError):
        begin_authorization(conn, b, task, uri)
    old = begin_authorization(conn, a, task, uri)
    state = begin_authorization(conn, a, task, uri)
    for actor, nonce, callback, end in (
            (a, old, uri, expiry), (b, state, uri, expiry), (a, state, uri + "/other", expiry),
            (a, state, uri, expiry - timedelta(days=1))):
        with pytest.raises(PermissionError):
            complete_authorization(conn, actor, nonce, callback, ref, end)
    assert counts(conn) == (1, 1, 0)
    assert complete_authorization(conn, a, state, uri, ref, expiry) == task
    assert counts(conn) == (1, 1, 1)
    with pytest.raises(PermissionError):
        complete_authorization(conn, a, state, uri, ref, expiry)
    second = receive(conn, replace(EVENT, event_key="second"))
    pending = begin_authorization(conn, a, second, uri)
    revoke(conn, b)
    assert conn.execute("SELECT credential_ref FROM personal_grants").fetchone() == (ref,)
    revoke(conn, a)
    assert conn.execute("SELECT count(*) FROM personal_grants").fetchone() == (0,)
    with pytest.raises(PermissionError):
        complete_authorization(conn, a, pending, uri, ref, expiry)


def test_concurrent_grant_completion_and_expired_state(conn, database):
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization

    actor = Principal("T", "I", "A")
    task = receive(conn, EVENT)
    uri = "https://test.invalid/callback"
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    nonce = begin_authorization(conn, actor, task, uri)
    conn.execute("UPDATE oauth_states SET expires_at=now()")
    with pytest.raises(PermissionError):
        complete_authorization(conn, actor, nonce, uri, uuid4(), expiry)
    nonce = begin_authorization(conn, actor, task, uri)
    conn.execute("INSERT INTO installations VALUES ('T','other',true)")
    with pytest.raises(PermissionError):
        complete_authorization(conn, replace(actor, installation="other"), nonce, uri, uuid4(), expiry)
    barrier = Barrier(2)

    def submit():
        with psycopg.connect(database) as session:
            barrier.wait(timeout=5)
            try:
                return complete_authorization(session, actor, nonce, uri, uuid4(), expiry)
            except PermissionError:
                return None

    with ThreadPoolExecutor(2) as pool:
        results = [pool.submit(submit) for _ in range(2)]
        assert {r.result() for r in results} == {task, None}
    assert counts(conn) == (1, 1, 1)


def test_redeem_callback_requires_pending_bound_state(conn):
    from unittest.mock import patch

    from eureka.identity.authorization import Principal, begin_authorization, revoke
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.integrations.dingtalk.oauth import redeem_callback

    principal = Principal("T", "I", "A")
    binding = StreamBinding("T", "I", "bot")
    uri = "https://test.invalid/callback"
    state = begin_authorization(conn, principal, receive(conn, EVENT), uri)

    with patch("eureka.integrations.dingtalk.oauth.redeem_code") as redeem:
        for target, redirect in ((replace(binding, tenant_id="other"), uri),
                                 (replace(binding, installation_id="off"), uri),
                                 (binding, uri + "/other")):
            with pytest.raises(PermissionError):
                redeem_callback(conn, target, redirect, state, "code", "client", "fixture")
        redeem.assert_not_called()
        redeem_callback(conn, binding, uri, state, "code", "client", "fixture")
        redeem.assert_called_once_with(principal, "client", "fixture", "code")
        revoke(conn, principal)
        with pytest.raises(PermissionError):
            redeem_callback(conn, binding, uri, state, "code", "client", "fixture")
        assert redeem.call_count == 1
