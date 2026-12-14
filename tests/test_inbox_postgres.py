from model_http import streamed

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
            env.setenv("DATABASE_URL", uri)
            command.upgrade(Config("alembic.ini"), "head")
            yield uri
            # Exercise schema-only downgrade after discarding this temporary fixture's test data.
            with psycopg.connect(uri) as conn:
                conn.execute("TRUNCATE installations CASCADE")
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


def test_concurrent_installation_registration_has_one_active_binding(conn, database):
    from eureka.identity.installations import register_installation

    barrier = Barrier(2)

    def register():
        with psycopg.connect(database) as session:
            barrier.wait(timeout=5)
            register_installation(session, "new-tenant", "new-install")

    with ThreadPoolExecutor(2) as pool:
        for job in [pool.submit(register) for _ in range(2)]:
            job.result(timeout=10)
    rows = conn.execute("""
        SELECT active FROM installations WHERE tenant_id=%s AND installation_id=%s
    """, ("new-tenant", "new-install")).fetchall()
    assert rows == [(True,)]


@pytest.mark.parametrize("tenant,installation", [("", "new"), ("T", " off"), ("T", "new\0")])
def test_installation_registration_rejects_invalid_binding(conn, tenant, installation):
    from eureka.identity.installations import register_installation

    with pytest.raises(ValueError):
        register_installation(conn, tenant, installation)
    assert conn.execute("SELECT count(*) FROM installations").fetchone() == (2,)


def test_runtime_role_can_send_and_read_back_help_but_cannot_change_installation(conn, database):
    from unittest.mock import Mock

    from eureka.apps.grant_runtime import grant_runtime
    from eureka.tasks.delivery import deliver_one, verify_one
    from eureka.tasks.help_reply import process_help

    conn.execute("CREATE ROLE fixture_app_runtime LOGIN")
    grant_runtime(conn, "fixture_app_runtime")
    grant_runtime(conn, "fixture_app_runtime")
    with psycopg.connect(database, user="fixture_app_runtime", autocommit=True) as runtime:
        task = receive(runtime, replace(EVENT, conversation_kind="private", command="help"))
        assert process_help(runtime, "T", "I") == task
        sender = Mock()
        sender.send_help.return_value = ("ACCEPTED", "fixture-receipt")
        sender.read_confirmed.return_value = True
        assert deliver_one(runtime, "T", "I", sender)
        assert verify_one(runtime, "T", "I", sender)
        sender.send_help.assert_called_once_with("private", "A")
        sender.read_confirmed.assert_called_once_with("private", "A", "fixture-receipt")
        assert runtime.execute("SELECT delivery_status FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (
            "DELIVERED",
        )
        denied = (
            "UPDATE installations SET active=false",
            "UPDATE installations SET installation_id='changed'",
            "INSERT INTO installations (tenant_id,installation_id) VALUES ('T','extra')",
            "DELETE FROM installations",
            "CREATE TABLE public.fixture_unauthorized (id int)",
            "SELECT version_num FROM alembic_version",
        )
        for statement in denied:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                runtime.execute(statement)
        with pytest.raises(psycopg.errors.CheckViolation):
            runtime.execute("UPDATE installations SET lock_marker=true")


@pytest.mark.parametrize("role", ["postgres", "fixture_runtime_with_active_write", "fixture_missing_runtime"])
def test_grant_runtime_refuses_incompatible_roles(conn, role):
    from eureka.apps.grant_runtime import grant_runtime

    if role == "fixture_runtime_with_active_write":
        conn.execute("CREATE ROLE fixture_runtime_with_active_write LOGIN")
        conn.execute("GRANT UPDATE (active) ON installations TO fixture_runtime_with_active_write")
    with pytest.raises(PermissionError):
        grant_runtime(conn, role)


def test_registration_entry_point_and_oauth_readiness_share_the_same_binding(conn, database, monkeypatch, capsys):
    from types import SimpleNamespace

    from fastapi.testclient import TestClient

    from eureka.apps import api, register_installation
    from eureka.integrations.dingtalk.inbound import StreamBinding

    binding = StreamBinding("T", "new", "test-robot")
    monkeypatch.setattr(api, "oauth_settings", SimpleNamespace(dsn=database, binding=binding))
    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("DINGTALK_TENANT_ID", binding.tenant_id)
    monkeypatch.setenv("DINGTALK_INSTALLATION_ID", binding.installation_id)
    with TestClient(api.app) as client:
        assert client.get("/health/ready").status_code == 503
        register_installation.main()
        register_installation.main()
        assert capsys.readouterr().out.splitlines() == ["Installation is active"] * 2
        assert client.get("/health/ready").json() == {"status": "ready"}
        conn.execute("UPDATE installations SET active=false WHERE installation_id='new'")
        with pytest.raises(SystemExit, match="^Installation is inactive$"):
            register_installation.main()
        assert client.get("/health/ready").status_code == 503
    assert conn.execute("SELECT active FROM installations WHERE installation_id='new'").fetchall() == [(False,)]


@pytest.mark.parametrize("installation", ["unregistered", "off"])
def test_runtime_refuses_unregistered_or_inactive_installation(conn, database, monkeypatch, installation):
    from unittest.mock import Mock

    from eureka.apps import bot, worker

    monkeypatch.setenv("DATABASE_URL", database)
    monkeypatch.setenv("DINGTALK_TENANT_ID", "T")
    monkeypatch.setenv("DINGTALK_INSTALLATION_ID", installation)
    monkeypatch.setenv("DINGTALK_ROBOT_CODE", "fixture")
    monkeypatch.setenv("DINGTALK_CLIENT_ID", "fixture")
    monkeypatch.setenv("DINGTALK_CLIENT_SECRET", "fixture")
    monkeypatch.setenv("EUREKA_OAUTH_ENABLED", "0")
    stream = Mock()
    process = Mock()
    monkeypatch.setattr(bot, "DingTalkStreamClient", stream)
    monkeypatch.setattr(worker, "process_help", process)
    with pytest.raises(SystemExit, match="Stream installation is unregistered or inactive"):
        bot.main()
    with pytest.raises(SystemExit, match="Worker installation is unregistered or inactive"):
        worker.main()
    stream.assert_not_called()
    process.assert_not_called()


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
    attributed = dict(group, text={"content": " /help\r\n由 AI 代发"})
    assert accept_callback(conn, binding, BOT_TOPIC, dict(attributed, isInAtList=False)) is None
    assert accept_callback(conn, binding, BOT_TOPIC, dict(attributed, isInAtList=True)) != task
    ordinary = dict(message, msgId="ordinary", text={"content": "今天有什么安排"})
    fallback = accept_callback(conn, binding, BOT_TOPIC, ordinary)
    assert fallback is not None
    assert accept_callback(conn, binding, BOT_TOPIC, ordinary) == fallback
    assert accept_callback(conn, binding, BOT_TOPIC, ordinary, private_members={"B"}) is None
    assert accept_callback(conn, binding, BOT_TOPIC, dict(message, senderId="robot")) is None
    for key in ("senderCorpId", "chatbotCorpId", "robotCode"):
        with pytest.raises(PermissionError):
            accept_callback(conn, binding, BOT_TOPIC, dict(message, **{key: "other"}))
    for key, invalid in (("senderStaffId", None), ("msgId", ""), ("text", {"content": "/other"}),
                         ("conversationType", "unknown")):
        with pytest.raises(ValueError):
            accept_callback(conn, binding, BOT_TOPIC, dict(message, **{key: invalid}))
    with pytest.raises(ValueError):
        accept_callback(conn, binding, BOT_TOPIC,
                        dict(message, conversationType="2", isInAtList=True))
    assert counts(conn) == (3, 3, 3)
    assert conn.execute("SELECT conversation_kind, command FROM event_inbox ORDER BY 1").fetchall() == [
        ("group", "help"), ("private", "help"), ("private", "help")]


def test_unsupported_stream_messages_queue_help(conn):
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.help_reply import process_help

    binding = StreamBinding("T", "I", "bot")
    private = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId="private-image",
                   senderId="sender", chatbotUserId="robot", senderStaffId="A", conversationId="dm",
                   conversationType="1", msgtype="picture")
    group = dict(private, msgId="group-image", conversationId="group", conversationType="2")
    assert accept_callback(conn, binding, BOT_TOPIC, private, private_members={"B"}) is None
    assert accept_callback(conn, binding, BOT_TOPIC, group) is None
    for message in (private, dict(group, isInAtList=True)):
        task = accept_callback(conn, binding, BOT_TOPIC, message)
        assert task is not None
        assert accept_callback(conn, binding, BOT_TOPIC, message) == task
        assert process_help(conn, "T", "I") == task
    assert conn.execute("""
        SELECT conversation_kind, destination_ref, template FROM reply_outbox ORDER BY conversation_kind
    """).fetchall() == [("group", "group", "help_v1"), ("private", "A", "help_v1")]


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


def test_sdk_ack_after_commit(conn, database, caplog):
    import asyncio
    import logging
    from unittest.mock import Mock
    from dingtalk_stream.frames import CallbackMessage, Headers

    from eureka.apps.bot import InboxHandler
    from eureka.agent.telemetry import RuntimeJsonFormatter
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding
    from eureka.tasks.delivery import deliver_one, verify_one
    from eureka.tasks.help_reply import process_help

    handler = InboxHandler(StreamBinding("T", "I", "bot"), database)
    callback = CallbackMessage()
    callback.headers = Headers()
    callback.headers.topic = BOT_TOPIC
    callback.headers.message_id = "delivery-1"
    callback.data = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId="sdk-msg",
                         senderId="sender", chatbotUserId="robot", senderStaffId="A", conversationId="dm",
                         conversationType="1", msgtype="text", text={"content": "/help\n由 AI 代发"},
                         sessionWebhook="https://secret.invalid/session")
    caplog.set_level(logging.INFO, logger="eureka.apps.bot")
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
    assert [record.getMessage() for record in caplog.records if record.name == "eureka.apps.bot"] == [
        "stream callback outcome=db_unavailable",
        "stream callback outcome=accepted",
        "stream callback outcome=rejected",
    ]
    caplog.set_level(logging.INFO, logger="eureka.tasks.delivery")
    task = process_help(conn, "T", "I")
    sender = Mock()
    sender.send_help.return_value = ("ACCEPTED", "synthetic-receipt")
    sender.read_confirmed.return_value = True
    assert deliver_one(conn, "T", "I", sender)
    assert verify_one(conn, "T", "I", sender)
    records = [record for record in caplog.records if getattr(record, "agent_event", {}).get("task_id") == str(task)]
    assert [record.agent_event["event"] for record in records] == [
        "stream_ingress", "reply_send_finished", "reply_receipt_checked",
    ]
    assert all(record.agent_event["trace_id"] == str(task) for record in records)
    output = "\n".join(RuntimeJsonFormatter().format(record) for record in records)
    for private in ("synthetic-receipt", "/help", "secret.invalid", "sdk-msg"):
        assert private not in output


def test_delivery_concurrent_workers_and_crash(conn, database, caplog):
    import logging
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

    crash_task = receive(conn, replace(event, event_key="another"))
    process_help(conn, "T", "I")
    sender.send_help.side_effect = RuntimeError("simulated process loss")
    with pytest.raises(RuntimeError):
        deliver_one(conn, "T", "I", sender)
    conn.execute("UPDATE reply_outbox SET started_at=now()-interval '3 minutes' WHERE delivery_status='SENDING'")
    receive(conn, replace(event, event_key="independent", actor_ref="B"))
    process_help(conn, "T", "I")
    sender.send_help.side_effect = None
    with psycopg.connect(database, autocommit=True) as slow, slow.transaction():
        slow.execute("SELECT task_id FROM reply_outbox WHERE task_id=%s FOR UPDATE", (crash_task,))
        with psycopg.connect(database, autocommit=True, options="-c statement_timeout=2000") as other:
            assert deliver_one(other, "T", "I", sender)
        sender.send_help.assert_called_with("private", "B")
        assert conn.execute("SELECT delivery_status FROM reply_outbox WHERE task_id=%s", (crash_task,)).fetchone() == (
            "SENDING",
        )
    caplog.set_level(logging.INFO, logger="eureka.tasks.delivery")
    assert not deliver_one(conn, "T", "I", sender)
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE delivery_status='UNKNOWN'").fetchone() == (1,)
    assert sender.send_help.call_count == 3
    assert caplog.records[-1].agent_event == {
        "event": "reply_send_expired", "task_id": str(crash_task), "trace_id": str(crash_task),
        "template": "help_v1", "outcome": "UNKNOWN",
    }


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


def test_oauth_http_callback_commits_encrypted_grant_and_requeues(conn, database, monkeypatch):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone

    from fastapi import FastAPI
    import asyncio
    import httpx

    from eureka.apps.oauth_callback import CALLBACK_PATH, OAuthSettings, oauth_router
    from eureka.identity.authorization import Principal, begin_authorization, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, VerifiedGrant

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    uri = "https://test.invalid" + CALLBACK_PATH
    principal = Principal("T", "I", "A")
    task = receive(conn, EVENT)
    state = begin_authorization(conn, principal, task, uri)
    token = "synthetic-oauth-access-token"
    settings = OAuthSettings(StreamBinding("T", "I", "bot"), uri, "app", "fixture", database, cipher)
    with pytest.raises(ValueError, match="invalid OAuth callback configuration"):
        replace(settings, redirect_uri="https://test.invalid/prefix" + CALLBACK_PATH)
    app = FastAPI()
    app.include_router(oauth_router(settings))
    def get(path, *, params):
        async def request():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="https://test.invalid") as client:
                return await client.get(path, params=params)
        return asyncio.run(request())

    assert get(CALLBACK_PATH, params={"state": state, "error": "denied"}).status_code == 400
    assert get(CALLBACK_PATH, params={"state": state, "authCode": ["a", "b"]}).status_code == 400

    expires_at = datetime.now(timezone.utc) + timedelta(hours=1)
    calls = []

    def redeem(expected, client_id, client_secret, code):
        calls.append((expected, code))
        assert expected == principal
        return VerifiedGrant(expected, expires_at, token)

    monkeypatch.setattr("eureka.integrations.dingtalk.oauth.redeem_code", redeem)
    params = {"state": state, "authCode": "synthetic-code"}
    with monkeypatch.context() as temp:
        def offline(*args):
            raise AuthorizationUnavailable("synthetic private details")
        temp.setattr("eureka.integrations.dingtalk.oauth.redeem_code", offline)
        response = get(CALLBACK_PATH, params=params)
        assert response.status_code == 503 and "private" not in response.text
        assert response.headers["cache-control"] == "no-store"
        assert conn.execute("SELECT count(*) FROM oauth_states").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM personal_grants").fetchone() == (0,)
    # Fail the final job insert to prove state, binding and ciphertext are committed together.
    conn.execute("ALTER TABLE jobs ADD CONSTRAINT reject_oauth_job CHECK (false)")
    try:
        response = get(CALLBACK_PATH, params=params)
        assert response.status_code == 503
        assert conn.execute("SELECT count(*) FROM oauth_states").fetchone() == (1,)
        assert conn.execute("SELECT count(*) FROM personal_grants").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.delegated_tokens").fetchone() == (0,)
    finally:
        conn.execute("ALTER TABLE jobs DROP CONSTRAINT reject_oauth_job")
    response = get(CALLBACK_PATH, params=params)
    assert response.status_code == 200
    assert get(CALLBACK_PATH, params=params).status_code == 400
    assert response.headers["cache-control"] == "no-store" and token not in response.text
    assert calls == [(principal, "synthetic-code")] * 2
    assert conn.execute("SELECT task_id FROM jobs").fetchone() == (task,)
    sealed, = conn.execute("SELECT sealed_token FROM eureka_secrets.delegated_tokens").fetchone()
    assert token.encode() not in sealed
    assert cipher.read_active(conn, principal) == token
    with pytest.raises(PermissionError):
        cipher.read_active(conn, replace(principal, actor="B"))
    with pytest.raises(PermissionError):
        CredentialCipher(b64encode(b"a" * 32).decode()).read_active(conn, principal)
    revoke(conn, principal)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.delegated_tokens").fetchone() == (0,)
    with pytest.raises(PermissionError):
        cipher.read_active(conn, principal)


def test_renewed_oauth_grant_removes_old_ciphertext(conn):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization
    from eureka.identity.vault import CredentialCipher

    principal = Principal("T", "I", "A")
    uri = "https://test.invalid/callback"
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    for event_key, token in [("first", "synthetic-one"), ("second", "synthetic-two")]:
        task = receive(conn, replace(EVENT, event_key=event_key))
        nonce = begin_authorization(conn, principal, task, uri)
        ref = uuid4()
        complete_authorization(conn, principal, nonce, uri, ref, expiry,
                               sealed_token=cipher.seal(principal, ref, token))
    assert conn.execute("SELECT credential_ref FROM eureka_secrets.delegated_tokens").fetchall() == [(ref,)]
    assert cipher.read_active(conn, principal) == "synthetic-two"
    conn.execute("UPDATE personal_grants SET expires_at=clock_timestamp()")
    with pytest.raises(PermissionError):
        cipher.read_active(conn, principal)


def test_oauth_readiness_requires_migrated_database(conn, database, monkeypatch):
    from types import SimpleNamespace

    from eureka.apps import api
    from eureka.integrations.dingtalk.inbound import StreamBinding

    monkeypatch.setattr(api, "oauth_settings", SimpleNamespace(dsn=database, binding=StreamBinding("T", "I", "bot")))
    assert api.ready() == {"status": "ready"}
    conn.execute("ALTER TABLE eureka_secrets.delegated_tokens RENAME TO unavailable")
    try:
        assert api.ready().status_code == 503
        assert api.live() == {"status": "live"}
    finally:
        conn.execute("ALTER TABLE eureka_secrets.unavailable RENAME TO delegated_tokens")

    conn.execute("ALTER TABLE personal_grants RENAME COLUMN idle_expires_at TO unavailable")
    try:
        assert api.ready().status_code == 503
        assert api.live() == {"status": "live"}
    finally:
        conn.execute("ALTER TABLE personal_grants RENAME COLUMN unavailable TO idle_expires_at")


@pytest.mark.parametrize("invalidated", [None, "revoked", "expired"])
@pytest.mark.parametrize("calendar_read_actor", [None, "A", "B", frozenset({"A", "B"}), frozenset({"B", "C"})])
def test_private_stream_authorization_invitation(conn, invalidated, calendar_read_actor):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from functools import partial
    from types import SimpleNamespace
    from unittest.mock import Mock
    from urllib.parse import parse_qs, urlsplit
    from uuid import uuid4

    from eureka.identity.authorization import (
        Principal, complete_authorization, issue_next_authorization, pending_principal, revoke,
    )
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.integrations.dingtalk.oauth import send_invitation
    from eureka.tasks.delivery import deliver_one

    binding = StreamBinding("T", "I", "bot")
    data = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId="authorize",
                conversationId="private", msgtype="text", text={"content": "/authorize"})
    with pytest.raises(ValueError):
        accept_callback(conn, binding, BOT_TOPIC, data)
    assert accept_callback(conn, binding, BOT_TOPIC,
                           dict(data, conversationType="2", isInAtList=True),
                           authorization_enabled=True) is None
    task = accept_callback(conn, binding, BOT_TOPIC, data, authorization_enabled=True)
    assert accept_callback(conn, binding, BOT_TOPIC, data, authorization_enabled=True) == task
    principal = Principal("T", "I", "A")
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    uri = "https://test.invalid/callback"
    settings = SimpleNamespace(cipher=cipher, client_id="fixture", redirect_uri=uri)
    assert issue_next_authorization(conn, "T", "I", uri, cipher.seal_state)
    assert not issue_next_authorization(conn, "T", "I", uri, cipher.seal_state)
    assert counts(conn) == (1, 1, 0)
    assert conn.execute("SELECT status FROM tasks").fetchone() == ("WAITING_AUTH",)

    if invalidated == "revoked":
        revoke(conn, principal)
    elif invalidated == "expired":
        conn.execute("UPDATE oauth_states SET expires_at = now()")
        assert not issue_next_authorization(conn, "T", "I", uri, cipher.seal_state)
    sender = Mock()
    sender.send_authorization.return_value = ("ACCEPTED", "synthetic-receipt")
    invite = partial(send_invitation, settings=settings, sender=sender, calendar_read_actor=calendar_read_actor)
    assert deliver_one(conn, "T", "I", sender, invite=invite)
    assert not deliver_one(conn, "T", "I", sender, invite=invite)
    sender.send_help.assert_not_called()
    if invalidated:
        sender.send_authorization.assert_not_called()
        assert conn.execute("SELECT count(*) FROM eureka_secrets.oauth_reply_states").fetchone() == (0,)
        assert conn.execute("SELECT delivery_status FROM reply_outbox").fetchone() == ("FAILED",)
        expected = "CANCELLED" if invalidated == "revoked" else "EXPIRED"
        assert conn.execute("SELECT status FROM tasks").fetchone() == (expected,)
        return

    sender.send_authorization.assert_called_once()
    recipient, url = sender.send_authorization.call_args.args
    assert recipient == "A"
    parsed = urlsplit(url)
    assert (parsed.scheme, parsed.hostname, parsed.path) == ("https", "login.dingtalk.com", "/oauth2/auth")
    query = parse_qs(parsed.query)
    assert query["redirect_uri"] == [uri]
    expected_scope = "openid corpid"
    if calendar_read_actor in ("A", frozenset({"A", "B"})):
        expected_scope += " Calendar.Calendar.Read Calendar.Event.Read"
    assert query["scope"] == [expected_scope] and query["corpId"] == ["T"]
    state, = query["state"]
    assert pending_principal(conn, "T", "I", state, uri) == principal
    sealed, = conn.execute("SELECT sealed_state FROM eureka_secrets.oauth_reply_states").fetchone()
    assert state.encode() not in sealed
    ref = uuid4()
    token = "synthetic-delegated"
    assert complete_authorization(
        conn, principal, state, uri, ref, datetime.now(timezone.utc) + timedelta(hours=1),
        sealed_token=cipher.seal(principal, ref, token),
    ) == task
    assert conn.execute("SELECT status FROM tasks").fetchone() == ("SUCCEEDED",)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.oauth_reply_states").fetchone() == (0,)
    assert cipher.read_active(conn, principal) == token
    assert counts(conn) == (1, 1, 0)


def test_job_lease_fences_stale_workers_after_expiry(conn, database):
    from eureka.tasks.leases import claim, finish_with_reply, renew

    task = receive(conn, replace(EVENT, conversation_kind="private", command="help"))
    with psycopg.connect(database, autocommit=True) as old, psycopg.connect(database, autocommit=True) as new:
        with old.transaction():
            first = claim(old, "T", "I", command="help")
            assert first.task_id == task
            with new.transaction():
                assert claim(new, "T", "I", command="help") is None
        with new.transaction():
            assert claim(new, "T", "I", command="help") is None
        with old.transaction():
            renew(old, first, seconds=90)
        assert conn.execute("SELECT lease_until>clock_timestamp()+interval '60 seconds' FROM jobs").fetchone() == (
            True,
        )
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
        with old.transaction(), pytest.raises(PermissionError):
            finish_with_reply(old, first, template="help_v1")
        with new.transaction():
            second = claim(new, "T", "I", command="help")
            assert second.task_id == task and second.token != first.token
        with old.transaction(), pytest.raises(PermissionError):
            renew(old, first)
        with old.transaction(), pytest.raises(PermissionError):
            finish_with_reply(old, first, template="help_v1")
        with new.transaction():
            # Reply authority comes from the stored event, not this local object.
            finish_with_reply(new, replace(second, actor="tampered"), template="help_v1")
        with old.transaction(), pytest.raises(PermissionError):
            finish_with_reply(old, first, template="help_v1")

    assert counts(conn) == (1, 1, 0)
    assert conn.execute("SELECT status FROM tasks").fetchone() == ("SUCCEEDED",)
    assert conn.execute("SELECT destination_ref, delivery_status FROM reply_outbox").fetchall() == [("A", "PENDING")]


def test_revoked_installation_blocks_job_completion(conn):
    from eureka.tasks.leases import claim, finish_with_reply

    receive(conn, replace(EVENT, conversation_kind="group", command="help"))
    with conn.transaction():
        lease = claim(conn, "T", "I", command="help")
    conn.execute("UPDATE installations SET active=false")
    with conn.transaction(), pytest.raises(PermissionError):
        finish_with_reply(conn, lease, template="help_v1")
    assert conn.execute("SELECT count(*) FROM reply_outbox").fetchone() == (0,)


@pytest.mark.parametrize(("outcome", "expected", "status"), [
    ("ok", "profile_ok_v1", "SUCCEEDED"),
    ("revoked", "profile_denied_v1", "FAILED"),
    ("wrong_user_only", "profile_denied_v1", "FAILED"),
    ("403", "profile_denied_v1", "FAILED"),
    ("429", "profile_unavailable_v1", "FAILED"),
])
def test_delegated_self_profile_chain(conn, database, monkeypatch, outcome, expected, status):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.profile_check import process_profile_check

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    authorized_user = "B" if outcome == "wrong_user_only" else "A"
    principal = Principal("T", "I", authorized_user)
    auth_task = receive(conn, replace(EVENT, event_key="grant", actor_ref=authorized_user))
    uri = "https://test.invalid/callback"
    nonce = begin_authorization(conn, principal, auth_task, uri)
    ref = uuid4()
    complete_authorization(conn, principal, nonce, uri, ref,
                           datetime.now(timezone.utc) + timedelta(minutes=5),
                           sealed_token=cipher.seal(principal, ref, "fixture-token"))

    binding = StreamBinding("T", "I", "bot")
    data = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId="check",
                conversationId="private", msgtype="text", text={"content": "/whoami"})
    with pytest.raises(ValueError):
        accept_callback(conn, binding, BOT_TOPIC, data, authorization_enabled=True)
    assert accept_callback(conn, binding, BOT_TOPIC,
                           dict(data, conversationType="2", isInAtList=True),
                           authorization_enabled=True, profile_enabled=True) is None
    task = accept_callback(conn, binding, BOT_TOPIC, data, authorization_enabled=True, profile_enabled=True)

    def get(*args, **kwargs):
        assert args == ("https://api.dingtalk.com/v1.0/contact/users/me",)
        assert kwargs["headers"] == {"x-acs-dingtalk-access-token": "fixture-token"}
        assert kwargs["allow_redirects"] is False
        if outcome == "revoked":
            with psycopg.connect(database) as external:
                revoke(external, principal)
        code = int(outcome) if outcome.isdigit() else 200
        return Mock(status_code=code, json=Mock(return_value={"unionId": "fixture-user", "mobile": "fixture-mobile"}))

    request = Mock(side_effect=get)
    monkeypatch.setattr("requests.get", request)
    assert process_profile_check(conn, "T", "wrong", cipher) is None
    assert process_profile_check(conn, "T", "I", cipher) == task
    assert process_profile_check(conn, "T", "I", cipher) is None
    assert request.call_count == (0 if outcome == "wrong_user_only" else 1)
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == (status,)
    assert conn.execute("SELECT template, destination_ref FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (
        expected, "A",
    )
    result_code = {
        "ok": "OK", "revoked": "CredentialRevoked", "wrong_user_only": "CredentialRevoked",
        "403": "PermissionDenied", "429": "RateLimited",
    }[outcome]
    assert conn.execute("SELECT result_code FROM self_profile_checks WHERE task_id=%s", (task,)).fetchone() == (
        result_code,
    )
    sender = Mock()
    sender.send_profile_result.return_value = ("ACCEPTED", "receipt")
    assert deliver_one(conn, "T", "I", sender, profile_enabled=True)
    sender.send_profile_result.assert_called_once_with("A", expected)


def test_tool_gateway_rejects_bad_shape_and_mismatched_lease(conn, monkeypatch):
    from unittest.mock import Mock

    from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE
    from eureka.tasks.leases import claim
    from eureka.tools.gateway import SELF_PROFILE_TOOL, invoke

    receive(conn, replace(EVENT, conversation_kind="private", command="help"))
    with conn.transaction():
        lease = claim(conn, "T", "I", command="help")
    request = Mock()
    cipher = Mock()
    monkeypatch.setattr("requests.get", request)
    cases = [
        ("/v1.0/contact/users/me", {}, 1, {SELF_PROFILE_SCOPE}, "Unsupported"),
        (SELF_PROFILE_TOOL, {}, True, {SELF_PROFILE_SCOPE}, "Unsupported"),
        (SELF_PROFILE_TOOL, {}, 1, set(), "Unsupported"),
        (SELF_PROFILE_TOOL, {"actor": "B", "url": "https://fixture.invalid"}, 1,
         {SELF_PROFILE_SCOPE}, "InvalidArgument"),
    ]
    for tool, args, version, scopes, expected in cases:
        assert invoke(conn, lease, tool, args, version=version,
                      admitted_scopes=scopes, cipher=cipher).check.status == expected
    with pytest.raises(PermissionError):
        invoke(conn, lease, SELF_PROFILE_TOOL, {}, version=1,
               admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
    request.assert_not_called()
    cipher.active_credential.assert_not_called()


@pytest.mark.parametrize(("outcome", "expected_calls", "code"), [
    ("valid", 1, "OK"),
    ("no_tool", 0, "Unsupported"),
    ("identity_injection", 0, "Transient"),
    ("duplicate_tool_arguments", 0, "Transient"),
    ("unregistered_tool", 0, "Transient"),
    ("parallel_tools", 0, "Transient"),
    ("expired", 0, "InvalidArgument"),
    ("insufficient_request_time", 0, "Transient"),
    ("expired_after_model", 0, "Transient"),
    ("dispatched_before_restart", 0, "InvalidArgument"),
    ("expired_grant", 0, "CredentialRevoked"),
    ("revoked_before_dispatch", 0, "CredentialRevoked"),
    ("revoked_during_dispatch", 0, "CredentialRevoked"),
    ("calendar", 0, None),
    ("calendar_previous_day", 0, None),
    ("calendar_ai_card", 0, None),
    ("calendar_ai_card_crash", 0, None),
    ("calendar_range", 0, None),
    ("calendar_meeting_disabled", 0, None),
    ("calendar_checkpoint_restart", 0, None),
    ("calendar_observation_restart", 0, None),
    ("calendar_read_interrupted", 0, None),
    ("calendar_pause_read", 0, None),
    ("calendar_revoked_before_delivery", 0, None),
    ("timeout", 0, "Transient"),
])
def test_model_tool_path_keeps_identity_outside_the_model(conn, monkeypatch, outcome, expected_calls, code):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from uuid import uuid4

    import requests

    from eureka.agent.planner import FUNCTION, ChatPlanner
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.model_query import process_model_query

    vault = CredentialCipher(b64encode(bytes(32)).decode())
    prompt_vault = CredentialCipher(b64encode(b"q" * 32).decode())
    principal = Principal("T", "I", "A")
    auth_task = receive(conn, replace(EVENT, event_key="grant"))
    redirect = "https://test.invalid/oauth"
    nonce = begin_authorization(conn, principal, auth_task, redirect)
    ref = uuid4()
    complete_authorization(conn, principal, nonce, redirect, ref,
                           datetime.now(timezone.utc) + timedelta(minutes=5),
                           sealed_token=vault.seal(principal, ref, "fixture-dingtalk-token"))
    question = "synthetic directory permission question"
    message = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                   senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId="ask",
                   conversationId="private", msgtype="text", text={"content": "/ask " + question})
    binding = StreamBinding("T", "I", "bot")
    with pytest.raises(ValueError):
        accept_callback(conn, binding, BOT_TOPIC, message, authorization_enabled=True, profile_enabled=True)
    flags = dict(authorization_enabled=True, profile_enabled=True, model_cipher=prompt_vault)
    assert accept_callback(conn, binding, BOT_TOPIC,
                           dict(message, conversationType="2", isInAtList=True), **flags) is None
    if outcome == "no_tool" or outcome.startswith("calendar"):
        message["text"] = {"content": question}
    if outcome == "calendar_meeting_disabled":
        message["text"] = {"content": "帮我安排一个 下午 3 点与测试同事的会议 讨论测试主题"}
    task = accept_callback(conn, binding, BOT_TOPIC, message, **flags)
    assert accept_callback(conn, binding, BOT_TOPIC, message, **flags) == task
    ciphertext, = conn.execute("SELECT ciphertext FROM eureka_secrets.model_questions").fetchone()
    assert question.encode() not in ciphertext
    with pytest.raises(PermissionError), conn.transaction():
        vault.take_question(conn, principal, task)
    if outcome == "calendar_previous_day":
        conn.execute("""
            UPDATE event_inbox SET received_at='2026-12-08 23:59:00+08' WHERE event_key='ask'
        """)
    if outcome == "expired":
        conn.execute("UPDATE eureka_secrets.model_questions SET expires_at=clock_timestamp()")
    if outcome == "dispatched_before_restart":
        with conn.transaction():
            assert prompt_vault.take_question(conn, principal, task) == question
    if outcome == "insufficient_request_time":
        conn.execute("UPDATE eureka_secrets.model_questions SET expires_at=clock_timestamp()+interval '10 seconds'")
    if outcome == "expired_grant":
        conn.execute("UPDATE personal_grants SET expires_at=clock_timestamp()")
    if outcome == "revoked_before_dispatch":
        revoke(conn, principal)

    call = {"type": "function", "function": {"name": FUNCTION, "arguments": "{}"}}
    range_query = outcome in {"calendar_range", "calendar_observation_restart"}
    if range_query:
        call["function"]["name"] = "list_my_calendar_events"
        call["function"]["arguments"] = '{"start_date":"2026-12-02","end_date":"2026-12-04"}'
    elif outcome.startswith("calendar"):
        call["function"]["name"] = "list_my_calendar_today"
    if outcome == "identity_injection":
        call["function"]["arguments"] = '{"actor":"B","url":"https://fixture.invalid/"}'
    elif outcome == "duplicate_tool_arguments":
        call["function"]["arguments"] = '{"actor":"B","actor":"A"}'
    elif outcome == "unregistered_tool":
        call["function"]["name"] = "write_calendar"
    calls = [call, call] if outcome == "parallel_tools" else [call]
    candidate = {"finish_reason": "tool_calls", "message": {"tool_calls": calls}}
    if outcome == "no_tool":
        candidate = {"finish_reason": "stop", "message": {"content": "untrusted model text"}}
    model_http = Mock(return_value=streamed(Mock(status_code=200, json=Mock(return_value={"choices": [candidate]}))))
    if outcome == "timeout":
        model_http.side_effect = requests.Timeout("do not disclose fixture key or URL")
    if outcome == "revoked_during_dispatch":
        def revoke_during_request(*args, **kwargs):
            revoke(conn, principal)
            return model_http.return_value

        model_http.side_effect = revoke_during_request
    if outcome == "expired_after_model":
        def expire_during_request(*_args, **_kwargs):
            conn.execute("UPDATE eureka_secrets.model_questions SET expires_at=clock_timestamp()")
            return model_http.return_value

        model_http.side_effect = expire_during_request
    office_http = Mock(return_value=Mock(status_code=200, json=Mock(return_value={"unionId": "synthetic"})))
    monkeypatch.setattr("requests.post", model_http)
    monkeypatch.setattr("requests.get", office_http)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-model-token")
    if outcome.startswith("calendar"):
        from datetime import date as cal_date
        from types import SimpleNamespace
        from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
        from eureka.tasks.delivery import deliver_one

        if outcome == "calendar_meeting_disabled":
            oauth = SimpleNamespace(cipher=vault)
            assert process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                       oauth=oauth, calendar_actor="A") == task
            model_http.assert_not_called()
            office_http.assert_not_called()
            assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
            sender = Mock()
            sender.send_calendar_read_result.return_value = ("ACCEPTED", "fixture-receipt")
            assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor="A")
            sender.send_calendar_read_result.assert_called_once_with(
                "A", "你的试点目前只开通了日程查询，暂时不能预约会议。",
            )
            return

        if range_query:
            event = CalendarEvent(
                "evt-1",
                datetime(2026, 12, 2, 2, 0, tzinfo=timezone.utc),
                datetime(2026, 12, 2, 2, 30, tzinfo=timezone.utc),
                "项目周会",
            )
            events = (event,)
            if outcome == "calendar_observation_restart":
                events += (CalendarEvent("all-day-1", cal_date(2026, 12, 3), cal_date(2026, 12, 4), "全天测试"),)
            read = Mock(return_value=CalendarResult("ok", events))
            monkeypatch.setattr("eureka.tasks.agent_calendar.read_calendar_range", read)
        else:
            read = Mock(return_value=CalendarResult("no_match"))
            monkeypatch.setattr("eureka.tasks.agent_calendar.read_today_calendar", read)
        oauth = SimpleNamespace(cipher=vault)
        if outcome == "calendar_checkpoint_restart":
            with monkeypatch.context() as interrupted:
                interrupted.setattr("eureka.tasks.agent_calendar.checkpoint_observation",
                                    Mock(side_effect=RuntimeError("fixture: worker stopped after selection")))
                with pytest.raises(RuntimeError, match="worker stopped"):
                    process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                        oauth=oauth, calendar_actor="A")
            sealed, = conn.execute(
                "SELECT result_ciphertext FROM eureka_secrets.agent_model_steps WHERE task_id=%s", (task,),
            ).fetchone()
            assert b"list_my_calendar_today" not in sealed
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task,))
        if outcome == "calendar_observation_restart":
            with monkeypatch.context() as interrupted:
                interrupted.setattr("eureka.tasks.model_query.stage_calendar_reply",
                                    Mock(side_effect=RuntimeError("fixture: worker stopped after calendar read")))
                with pytest.raises(RuntimeError, match="worker stopped"):
                    process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                        oauth=oauth, calendar_actor="A")
            sealed, = conn.execute("SELECT observation_ciphertext FROM eureka_secrets.agent_model_steps WHERE task_id=%s",
                                   (task,)).fetchone()
            assert sealed and "项目周会".encode() not in sealed and b"all-day-1" not in sealed
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task,))
        if outcome == "calendar_read_interrupted":
            read.side_effect = RuntimeError("fixture: calendar request outcome lost")
            with pytest.raises(RuntimeError, match="outcome lost"):
                process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                    oauth=oauth, calendar_actor="A")
            assert conn.execute("""
                SELECT observation_started,observation_ciphertext
                FROM eureka_secrets.agent_model_steps WHERE task_id=%s
            """, (task,)).fetchone() == (True, None)
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task,))
        if outcome == "calendar_pause_read":
            def pause_read(*_args, **_kwargs):
                accept_callback(conn, binding, BOT_TOPIC, dict(message, msgId="pause-calendar",
                                text={"content": "/pause-request"}), **flags)
                return read.return_value
            read.side_effect = pause_read
            assert process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                       oauth=oauth, calendar_actor="A") == task
            assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == ("PAUSED",)
            accept_callback(conn, binding, BOT_TOPIC, dict(message, msgId="resume-calendar",
                            text={"content": "/resume-request"}), **flags)
        if outcome == "calendar_ai_card_crash":
            card_sender = Mock()
            card_sender.start_ai_card.return_value = "ACCEPTED"
            card_sender.finish_ai_card.side_effect = SystemExit("fixture card interruption")
            with pytest.raises(SystemExit):
                process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                    oauth=oauth, calendar_actor="A", ai_card_sender=card_sender)
            import json

            sealed, = conn.execute(
                "SELECT ciphertext FROM eureka_secrets.calendar_context WHERE task_id=%s", (task,),
            ).fetchone()
            assert json.loads(vault.open_calendar_context(principal, task, sealed))["refs"] == []
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task,))
            assert process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                       oauth=oauth, calendar_actor="A", ai_card_sender=card_sender) == task
            assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == ("UNKNOWN",)
            card_sender.finish_ai_card.assert_called_once()
            return

        card_sender = None
        if outcome == "calendar_ai_card":
            card_sender = Mock()
            card_sender.start_ai_card.return_value = "ACCEPTED"
            card_sender.finish_ai_card.return_value = "ACCEPTED"
        assert process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                                   oauth=oauth, calendar_actor="A", ai_card_sender=card_sender) == task
        model_http.assert_called_once()
        if card_sender is not None:
            card_sender.finish_ai_card.assert_called_once()
            assert conn.execute("SELECT accepted_read_card FROM tasks WHERE task_id=%s", (task,)).fetchone() == (
                "calendar",
            )
            assert not deliver_one(conn, "T", "I", card_sender, oauth=oauth, calendar_read_actor="A")
            return
        assert conn.execute("SELECT count(*) FROM eureka_secrets.agent_model_steps").fetchone() == (0,)
        read.assert_called_once()
        if outcome == "calendar_previous_day":
            assert read.call_args.kwargs["day"] == cal_date(2026, 12, 8)
            model_prompt = model_http.call_args.kwargs["json"]["messages"][0]["content"]
            assert "2026-12-08T23:59:00+08:00" in model_prompt
        if range_query:
            assert read.call_args.args[3:5] == (cal_date(2026, 12, 2), cal_date(2026, 12, 4))
        sender = Mock()
        sender.send_calendar_read_result.return_value = ("ACCEPTED", "fixture-receipt")
        sender.send_request_cancellation.return_value = ("ACCEPTED", None)
        if outcome == "calendar_pause_read":
            assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor="A")
            assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor="A")
        if outcome == "calendar_revoked_before_delivery":
            revoke(conn, principal)
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor="A")
        if outcome == "calendar_revoked_before_delivery":
            sender.send_calendar_read_result.assert_not_called()
        elif outcome == "calendar_range":
            sender.send_calendar_read_result.assert_called_once_with(
                "A", "2026-12-02 至 2026-12-04 主日历的日程（北京时间）。\n• 12-02 10:00 项目周会",
            )
        elif outcome == "calendar_observation_restart":
            assert sender.send_calendar_read_result.call_args.args[1].endswith(
                "• 12-02 10:00 项目周会\n• 12-03 全天 全天测试",
            )
        elif outcome == "calendar_read_interrupted":
            sender.send_calendar_read_result.assert_called_once_with("A", "暂时无法读取今天的日程，请稍后重试。")
        else:
            date_label = "2026-12-08 " if outcome == "calendar_previous_day" else "今天"
            sender.send_calendar_read_result.assert_called_once_with("A", f"{date_label}主日历没有日程（北京时间）。")
        assert not deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor="A")
        assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_read_replies").fetchone() == (0,)
        return
    assert process_model_query(conn, "T", "I", vault, planner, prompt_vault) == task
    assert process_model_query(conn, "T", "I", vault, planner, prompt_vault) is None
    assert model_http.call_count == (0 if outcome in {
        "expired", "dispatched_before_restart", "expired_grant", "revoked_before_dispatch", "insufficient_request_time",
    } else 1)
    assert office_http.call_count == expected_calls
    if model_http.call_count:
        provider_request = model_http.call_args.kwargs
        assert provider_request["headers"] == {"Authorization": "Bearer fixture-model-token"}
        assert provider_request["json"]["messages"][-1]["content"] == question
        assert "fixture-dingtalk-token" not in str(provider_request)
        assert provider_request["json"]["parallel_tool_calls"] is False
    if expected_calls:
        assert office_http.call_args.kwargs["headers"] == {"x-acs-dingtalk-access-token": "fixture-dingtalk-token"}
    assert conn.execute("SELECT result_code FROM self_profile_checks WHERE task_id=%s", (task,)).fetchone() == (code,)
    assert conn.execute("SELECT destination_ref FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == ("A",)
    if outcome == "no_tool":
        assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == ("help_v1",)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)


@pytest.mark.parametrize("scenario", [
    "calendar_confirmed",
    "calendar_all_day_extras",
    "calendar_extras_readback_mismatch",
    "todo_preview",
    "revoked_during_model",
])
def test_natural_language_write_proposals_reuse_confirmation_and_readback_ledgers(conn, monkeypatch, scenario):
    import json
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.agent.planner import CALENDAR_PROPOSE_FUNCTION, TODO_PROPOSE_FUNCTION, ChatPlanner
    from eureka.apps.write_pilot import WritePilot
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.integrations.dingtalk.todo import OwnTodoSource
    from eureka.tasks.calendar_jobs import process_calendar_write
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query
    from eureka.tasks.todo_jobs import process_todo_write

    vault = CredentialCipher(b64encode(bytes(32)).decode())
    prompt_vault = CredentialCipher(b64encode(b"q" * 32).decode())
    cal_vault = CredentialCipher(b64encode(b"c" * 32).decode())
    todo_vault = CredentialCipher(b64encode(b"t" * 32).decode())
    principal = Principal("T", "I", "A")
    auth_task = receive(conn, replace(EVENT, event_key="grant-nl-write"))
    redirect = "https://test.invalid/callbacks/dingtalk/oauth"
    nonce = begin_authorization(conn, principal, auth_task, redirect)
    ref = uuid4()
    complete_authorization(conn, principal, nonce, redirect, ref,
                           datetime.now(timezone.utc) + timedelta(minutes=5),
                           sealed_token=vault.seal(principal, ref, "fixture-dingtalk-token"))

    binding = StreamBinding("T", "I", "bot")
    if scenario == "todo_preview":
        text = "帮我建个待办：提交周报"
        fn, args = TODO_PROPOSE_FUNCTION, {"subject": "提交周报"}
    elif scenario in ("calendar_all_day_extras", "calendar_extras_readback_mismatch"):
        text = "后天全天建个日程出差北京，地点首都机场，提前30分钟提醒，拉视频会议，备注带电脑"
        fn, args = CALENDAR_PROPOSE_FUNCTION, {
            "summary": "出差北京",
            "is_all_day": True,
            "start_date": "2026-12-03",
            "end_date": "2026-12-03",
            "location": "首都机场",
            "description": "带电脑",
            "reminder_minutes": 30,
            "online_meeting": True,
        }
    else:
        text = "明天上午10点到10点半建个评审会"
        fn, args = CALENDAR_PROPOSE_FUNCTION, {
            "start_at": "2026-12-02T10:00:00+08:00",
            "end_at": "2026-12-02T10:30:00+08:00",
            "summary": "评审会",
        }
    msg = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
               senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId=f"nl-{scenario}",
               conversationId="private", msgtype="text", text={"content": text})
    parent_task = accept_callback(
        conn, binding, BOT_TOPIC, msg,
        authorization_enabled=True, profile_enabled=True, model_cipher=prompt_vault,
    )

    reply_json = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"type": "function", "function": {"name": fn, "arguments": json.dumps(args)}},
    ]}}]}

    def fake_model(*_a, **_kw):
        if scenario == "revoked_during_model":
            revoke(conn, principal)
        return streamed(Mock(status_code=200, json=lambda: reply_json))

    monkeypatch.setattr("requests.post", Mock(side_effect=fake_model))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")
    oauth = SimpleNamespace(cipher=vault)
    cal_pilot = WritePilot("A", cal_vault)
    todo_pilot = WritePilot("A", todo_vault)

    assert process_model_query(
        conn, "T", "I", vault, planner, prompt_vault,
        oauth=oauth, calendar_actor="A", calendar_pilot=cal_pilot, todo_pilot=todo_pilot,
    ) == parent_task
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)

    if scenario == "revoked_during_model":
        assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (0,)
        assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (parent_task,)).fetchone() == ("profile_denied_v1",)
        return

    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (parent_task,)).fetchone() == ("SUCCEEDED",)

    sender = Mock()
    sender.send_calendar_confirmation.return_value = ("ACCEPTED", "cal-confirm-receipt")
    sender.send_todo_confirmation.return_value = ("ACCEPTED", "todo-confirm-receipt")
    sender.send_calendar_verified.return_value = ("ACCEPTED", "cal-verified-receipt")

    if scenario == "todo_preview":
        todo_source = OwnTodoSource(principal, "union-a", "fixture-dingtalk-token", lambda: True, ref)
        child_task = process_todo_write(
            conn, "T", "I", todo_vault, lambda _p, **_: todo_source, admitted=True, pilot_actor="A",
        )
        assert child_task is not None and child_task != parent_task
        assert deliver_one(conn, "T", "I", sender, todo_confirmation_cipher=todo_vault, todo_pilot_actor="A")
        recipient, preview = sender.send_todo_confirmation.call_args.args
        assert recipient == "A" and "提交周报" in preview and "/confirm-todo " in preview
        return

    cal_source = OwnCalendarSource(principal, "union-a", "primary-cal", "fixture-dingtalk-token", lambda: True, ref)
    child_task = process_calendar_write(conn, "T", "I", cal_vault, lambda _p, _pl, **_kw: cal_source, pilot_actor="A")
    assert child_task is not None and child_task != parent_task
    assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cal_vault, calendar_pilot_actor="A")
    recipient, preview = sender.send_calendar_confirmation.call_args.args
    assert recipient == "A"
    if scenario == "calendar_confirmed":
        assert "评审会" in preview
        for absent_label in ("地点：", "描述：", "提醒：", "视频会议："):
            assert absent_label not in preview
    else:
        for expected in (
            "出差北京",
            "时间：全天（2026-12-03）",
            "地点：首都机场",
            "描述：带电脑",
            "提醒：提前 30 分钟（钉钉提醒）",
            "视频会议：钉钉视频会议",
        ):
            assert expected in preview
    confirm_line = [line for line in preview.splitlines() if line.startswith("/confirm-calendar ")][0]

    # Confirm via normal private Stream ingress -> submit once -> readback verify -> deliver final reply.
    confirm_msg = dict(msg, msgId=f"nl-confirm-{scenario}", text={"content": confirm_line})
    assert accept_callback(
        conn, binding, BOT_TOPIC, confirm_msg,
        authorization_enabled=True, profile_enabled=True, model_cipher=prompt_vault,
        calendar_confirmation_cipher=cal_vault, calendar_pilot_actor="A",
    ) == child_task

    if scenario == "calendar_confirmed":
        # DingTalk attaches a default 15m reminder when omitted; readback MUST still pass when unrequested.
        created_payload = {
            "id": "evt-nl-1",
            "summary": "评审会",
            "isAllDay": False,
            "start": {"dateTime": "2026-12-02T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
            "end": {"dateTime": "2026-12-02T10:30:00+08:00", "timeZone": "Asia/Shanghai"},
            "reminders": [{"method": "dingtalk", "minutes": 15}],
            "attendees": [],
        }
    elif scenario == "calendar_all_day_extras":
        created_payload = {
            "id": "evt-nl-2",
            "summary": "出差北京",
            "isAllDay": True,
            "start": {"date": "2026-12-03"},
            "end": {"date": "2026-12-04"},
            "location": {"displayName": "首都机场"},
            "description": "带电脑",
            "reminders": [{"method": "dingtalk", "minutes": 30}],
            "onlineMeetingInfo": {"type": "dingtalk", "conferenceId": "conf-1"},
            "attendees": [],
        }
    else:
        # Provider silently dropped requested location and reminder; readback MUST NOT claim verified.
        created_payload = {
            "id": "evt-nl-3",
            "summary": "出差北京",
            "isAllDay": True,
            "start": {"date": "2026-12-03"},
            "end": {"date": "2026-12-04"},
            "description": "带电脑",
            "reminders": [{"method": "dingtalk", "minutes": 15}],
            "onlineMeetingInfo": {"type": "dingtalk"},
            "attendees": [],
        }
    event_id = created_payload["id"]
    post_http = Mock(return_value=Mock(status_code=200, json=lambda: {"id": event_id}))
    get_http = Mock(return_value=Mock(status_code=200, json=lambda: created_payload))
    monkeypatch.setattr("requests.post", post_http)
    monkeypatch.setattr("requests.get", get_http)

    assert process_calendar_write(conn, "T", "I", cal_vault, lambda _p, _pl: cal_source, pilot_actor="A") == child_task
    post_http.assert_called_once()
    sent_body = post_http.call_args.kwargs["json"]
    if scenario == "calendar_confirmed":
        for absent_key in ("description", "location", "reminders", "onlineMeetingInfo"):
            assert absent_key not in sent_body
    else:
        assert sent_body == {
            "summary": "出差北京",
            "isAllDay": True,
            "start": {"date": "2026-12-03"},
            "end": {"date": "2026-12-04"},
            "location": {"displayName": "首都机场"},
            "description": "带电脑",
            "reminders": [{"method": "dingtalk", "minutes": 30}],
            "onlineMeetingInfo": {"type": "dingtalk"},
        }
    get_http.assert_called_once()
    if scenario == "calendar_extras_readback_mismatch":
        assert conn.execute("SELECT status FROM write_operations WHERE task_id=%s", (child_task,)).fetchone() == ("VERIFYING",)
        sender.send_calendar_verified.assert_not_called()
        return
    assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cal_vault, calendar_pilot_actor="A")
    sender.send_calendar_verified.assert_called_once_with("A")


@pytest.mark.parametrize("scenario", ["todo_rich_confirmed", "todo_rich_mismatch", "todo_list_ok", "todo_list_empty",
                                        "todo_list_restart"])
def test_natural_language_todo_read_and_optional_fields_create(conn, database, monkeypatch, scenario):
    import json
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.agent.planner import TODO_LIST_FUNCTION, TODO_PROPOSE_FUNCTION, ChatPlanner
    from eureka.apps.write_pilot import WritePilot
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.integrations.dingtalk.todo import OwnTodoSource
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query
    from eureka.tasks.todo_jobs import process_todo_write

    vault = CredentialCipher(b64encode(bytes(32)).decode())
    prompt_vault = CredentialCipher(b64encode(b"q" * 32).decode())
    todo_vault = CredentialCipher(b64encode(b"t" * 32).decode())
    principal = Principal("T", "I", "A")
    auth_task = receive(conn, replace(EVENT, event_key="grant-nl-todo"))
    redirect = "https://test.invalid/callbacks/dingtalk/oauth"
    nonce = begin_authorization(conn, principal, auth_task, redirect)
    ref = uuid4()
    complete_authorization(conn, principal, nonce, redirect, ref,
                           datetime.now(timezone.utc) + timedelta(minutes=5),
                           sealed_token=vault.seal(principal, ref, "fixture-dingtalk-token"))

    binding = StreamBinding("T", "I", "bot")
    oauth = SimpleNamespace(
        binding=SimpleNamespace(tenant_id="T", installation_id="I"),
        cipher=vault, client_id="app", client_secret="secret",
    )
    todo_pilot = WritePilot("A", todo_vault)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")

    if scenario.startswith("todo_list_"):
        text = "我有什么未完成的待办？"
        msg = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                   senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId=f"nl-{scenario}",
                   conversationId="private", msgtype="text", text={"content": text})
        task_id = accept_callback(
            conn, binding, BOT_TOPIC, msg,
            authorization_enabled=True, profile_enabled=True, model_cipher=prompt_vault,
        )
        model_reply = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
            {"type": "function", "function": {"name": TODO_LIST_FUNCTION, "arguments": json.dumps({"status": "undone"})}},
        ]}}]}
        cards = ([{"taskId": "org-t1", "subject": "审批报销单", "isDone": False, "dueTime": 1796288400000, "priority": 30}]
                 if scenario != "todo_list_empty" else [])
        monkeypatch.setattr("eureka.tools.gateway.resolve_employee_union_id", Mock(return_value="union-a"))
        post = Mock(side_effect=[
            streamed(Mock(status_code=200, json=lambda: model_reply)),
            Mock(status_code=200, json=lambda: {"todoCards": cards, "totalCount": len(cards)}),
        ])
        monkeypatch.setattr("requests.post", post)

        def run(connection):
            return process_model_query(connection, "T", "I", vault, planner, prompt_vault,
                                       oauth=oauth, todo_pilot=todo_pilot)

        if scenario == "todo_list_restart":
            with monkeypatch.context() as interrupted:
                interrupted.setattr("eureka.tasks.model_query.stage_todo_reply",
                                    Mock(side_effect=RuntimeError("synthetic worker interruption")))
                with pytest.raises(RuntimeError, match="synthetic worker interruption"):
                    run(conn)
            sealed, = conn.execute("SELECT observation_ciphertext FROM eureka_secrets.agent_model_steps WHERE task_id=%s",
                                   (task_id,)).fetchone()
            assert sealed and "审批报销单".encode() not in sealed and b"org-t1" not in sealed
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task_id,))
            with psycopg.connect(database, autocommit=True) as resumed:
                assert run(resumed) == task_id
        else:
            assert run(conn) == task_id
        assert post.call_count == 2
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task_id,)).fetchone() == ("SUCCEEDED",)

        sender = Mock()
        sender.send_todo_read_result.return_value = ("ACCEPTED", "todo-read-receipt")
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, todo_pilot_actor="A")
        recipient, reply_text = sender.send_todo_read_result.call_args.args
        assert recipient == "A"
        assert "不含客户端手建的纯个人待办" in reply_text
        if scenario != "todo_list_empty":
            assert "审批报销单" in reply_text and "紧急" in reply_text
        else:
            assert "未查到你的未完成企业待办" in reply_text
        assert conn.execute("SELECT count(*) FROM eureka_secrets.todo_read_replies").fetchone() == (0,)
        return

    # Rich personal todo create with optional fields + real DingTalk readback shape.
    text = "帮我建个紧急待办：提交周报，明天下午5点前截止，备注补充测试数据"
    msg = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
               senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId=f"nl-{scenario}",
               conversationId="private", msgtype="text", text={"content": text})
    parent_task = accept_callback(
        conn, binding, BOT_TOPIC, msg,
        authorization_enabled=True, profile_enabled=True, model_cipher=prompt_vault,
    )
    due_iso = "2026-12-03T17:00:00+08:00"
    due_ms = int(datetime.fromisoformat(due_iso).astimezone(timezone.utc).timestamp() * 1000)
    model_reply = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function",
        "function": {
            "name": TODO_PROPOSE_FUNCTION,
            "arguments": json.dumps({
                "subject": "提交周报", "description": "补充测试数据", "due_time": due_iso, "priority": 30,
            }),
        },
    }]}}]}
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(Mock(status_code=200, json=lambda: model_reply))))
    assert process_model_query(
        conn, "T", "I", vault, planner, prompt_vault, oauth=oauth, todo_pilot=todo_pilot,
    ) == parent_task

    todo_source = OwnTodoSource(principal, "union-a", "fixture-dingtalk-token", lambda: True, ref)
    child_task = process_todo_write(conn, "T", "I", todo_vault, lambda _p, **_: todo_source, admitted=True, pilot_actor="A")
    assert child_task is not None and child_task != parent_task

    sender = Mock()
    sender.send_todo_confirmation.return_value = ("ACCEPTED", "todo-confirm-receipt")
    sender.send_todo_verified.return_value = ("ACCEPTED", "todo-verified-receipt")
    assert deliver_one(conn, "T", "I", sender, todo_confirmation_cipher=todo_vault, todo_pilot_actor="A")
    recipient, preview = sender.send_todo_confirmation.call_args.args
    assert recipient == "A"
    for expected in ("提交周报", "截止时间：2026-12-03 17:00（北京时间）", "优先级：紧急", "描述：补充测试数据"):
        assert expected in preview
    confirm_line = [line for line in preview.splitlines() if line.startswith("/confirm-todo ")][0]

    confirm_msg = dict(msg, msgId=f"nl-confirm-{scenario}", text={"content": confirm_line})
    assert accept_callback(
        conn, binding, BOT_TOPIC, confirm_msg,
        authorization_enabled=True, profile_enabled=True, model_cipher=prompt_vault,
        todo_confirmation_cipher=todo_vault, todo_pilot_actor="A",
    ) == child_task

    # Match real DingTalk response shape (participantIds=[union_id], tenantType="user", tenantId=union_id).
    readback_body = {
        "id": "todo-nl-1", "subject": "提交周报", "creatorId": "union-a",
        "executorIds": ["union-a"], "participantIds": ["union-a"],
        "tenantType": "user", "tenantId": "union-a", "done": False,
        "description": "补充测试数据", "dueTime": due_ms,
        "priority": 30 if scenario == "todo_rich_confirmed" else 20,
    }
    post_http = Mock(return_value=Mock(status_code=200, json=lambda: {"taskId": "todo-nl-1"}))
    get_http = Mock(return_value=Mock(status_code=200, json=lambda: readback_body))
    monkeypatch.setattr("requests.post", post_http)
    monkeypatch.setattr("requests.get", get_http)

    assert process_todo_write(conn, "T", "I", todo_vault, lambda _p, **_: todo_source, admitted=True, pilot_actor="A") == child_task
    assert post_http.call_args.kwargs["json"] == {
        "subject": "提交周报", "executorIds": ["union-a"], "participantIds": [],
        "description": "补充测试数据", "dueTime": due_ms, "priority": 30,
    }
    get_http.assert_called_once()
    if scenario == "todo_rich_mismatch":
        assert conn.execute("SELECT status FROM write_operations WHERE task_id=%s", (child_task,)).fetchone() == ("VERIFYING",)
        sender.send_todo_verified.assert_not_called()
        return
    assert deliver_one(conn, "T", "I", sender, todo_confirmation_cipher=todo_vault, todo_pilot_actor="A")
    sender.send_todo_verified.assert_called_once_with("A")


@pytest.mark.parametrize("grant_change", [None, "before_resume", "before_delivery", "expired_before_delivery", "before_card"])
def test_todo_mcp_oauth_pkce_query_refresh_and_revoke(conn, database, monkeypatch, grant_change):
    import json
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import Mock
    from urllib.parse import parse_qs, urlsplit
    from uuid import uuid4

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from eureka.agent.planner import TODO_LIST_FUNCTION, ChatPlanner
    from eureka.apps.mcp_oauth_callback import todo_mcp_oauth_router
    from eureka.identity.authorization import (
        Principal, begin_authorization, complete_authorization, revoke,
    )
    from eureka.identity.mcp_authorization import (
        PROVIDER_TODO_MCP, issue_next_mcp_authorization,
    )
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.integrations.dingtalk.todo_mcp import TodoMcpSettings, send_todo_mcp_invitation
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query

    vault = CredentialCipher(b64encode(bytes(32)).decode())
    prompt_vault = CredentialCipher(b64encode(b"q" * 32).decode())
    mcp_vault = CredentialCipher(b64encode(b"m" * 32).decode())
    principal = Principal("T", "I", "A")
    binding = StreamBinding("T", "I", "bot")

    # Baseline DingTalk OAuth grant for A.
    auth_task = receive(conn, replace(EVENT, event_key="grant-mcp-base"))
    dt_redirect = "https://test.invalid/callbacks/dingtalk/oauth"
    nonce = begin_authorization(conn, principal, auth_task, dt_redirect)
    ref = uuid4()
    complete_authorization(conn, principal, nonce, dt_redirect, ref,
                           datetime.now(timezone.utc) + timedelta(minutes=30),
                           sealed_token=vault.seal(principal, ref, "fixture-dingtalk-token"))

    mcp_settings = TodoMcpSettings(
        binding=binding, actor="A", client_id="mcp-cid", client_secret="mcp-csec",
        redirect_uri="https://test.invalid/alpha/callbacks/mcp-todo/oauth",
        dsn=database, cipher=mcp_vault, callback_path="/alpha/callbacks/mcp-todo/oauth",
    )
    oauth = SimpleNamespace(binding=binding, cipher=vault, client_id="app", client_secret="secret")
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")

    # 1. Non-admitted actor B and group chat cannot initiate /authorize-todo.
    for bad_msg in (
        dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
             senderId="s-b", chatbotUserId="robot", senderStaffId="B", msgId="mcp-b",
             conversationId="priv-b", msgtype="text", text={"content": "/authorize-todo"}),
        dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="2",
             isInAtList=True, senderId="s-a", chatbotUserId="robot", senderStaffId="A", msgId="mcp-grp",
             conversationId="grp-1", msgtype="text", text={"content": "/authorize-todo"}),
    ):
        assert accept_callback(conn, binding, BOT_TOPIC, bad_msg,
                               authorization_enabled=True, todo_mcp_actor="A") is None

    # 2. Before /authorize-todo, asking for todos prompts the user cleanly to authorize Todo MCP.
    ask_before = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                      senderId="s-a", chatbotUserId="robot", senderStaffId="A", msgId="mcp-ask-before",
                      conversationId="private", msgtype="text", text={"content": "我有什么待办？"})
    t_before = accept_callback(conn, binding, BOT_TOPIC, ask_before,
                               authorization_enabled=True, profile_enabled=True,
                               model_cipher=prompt_vault, todo_mcp_actor="A")
    model_reply = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"type": "function", "function": {"name": TODO_LIST_FUNCTION, "arguments": json.dumps({"status": "undone"})}},
    ]}}]}
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(Mock(status_code=200, json=lambda: model_reply))))
    assert process_model_query(conn, "T", "I", vault, planner, prompt_vault,
                               oauth=oauth, todo_mcp=mcp_settings) == t_before
    sender = Mock()
    sender.send_todo_read_result.return_value = ("ACCEPTED", "r-before")
    sender.send_todo_mcp_authorization.return_value = ("ACCEPTED", "r-invite")
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, todo_mcp_actor="A")
    assert "/authorize-todo" in sender.send_todo_read_result.call_args.args[1]

    # 3. /authorize-todo issues PKCE S256 invite and FastAPI callback completes once (replay rejected).
    auth_cmd = dict(ask_before, msgId="mcp-auth-1", text={"content": "/authorize-todo"})
    mcp_task = accept_callback(conn, binding, BOT_TOPIC, auth_cmd,
                               authorization_enabled=True, todo_mcp_actor="A")
    assert issue_next_mcp_authorization(
        conn, "T", "I", provider=PROVIDER_TODO_MCP,
        redirect_uri=mcp_settings.redirect_uri, cipher=mcp_vault,
    ) == mcp_task
    assert deliver_one(
        conn, "T", "I", sender,
        todo_mcp_invite=lambda c, p, tid: send_todo_mcp_invitation(c, p, tid, settings=mcp_settings, sender=sender),
    )
    invite_url = sender.send_todo_mcp_authorization.call_args.args[1]
    qs = parse_qs(urlsplit(invite_url).query)
    assert qs["code_challenge_method"] == ["S256"] and qs["resource"] == [mcp_settings.resource]
    state = qs["state"][0]

    tok_ok = Mock(status_code=200, json=lambda: {
        "access_token": "mcp-acc-1", "refresh_token": "mcp-ref-1", "expires_in": 6900, "token_type": "Bearer",
    })
    init_ok = Mock(status_code=200, headers={"content-type": "application/json", "mcp-session-id": "s1"},
                   text="{}", json=lambda: {"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "todo"}}})
    notif_ok = Mock(status_code=202, headers={}, text="")
    monkeypatch.setattr("requests.post", Mock(side_effect=[tok_ok, init_ok, notif_ok]))

    app = FastAPI()
    app.include_router(todo_mcp_oauth_router(mcp_settings))
    client = TestClient(app)
    cb = client.get("/alpha/callbacks/mcp-todo/oauth", params={"code": "code-1", "state": state})
    assert cb.status_code == 200 and "待办授权已完成" in cb.text
    # Replay must be rejected (400).
    assert client.get("/alpha/callbacks/mcp-todo/oauth", params={"code": "code-1", "state": state}).status_code == 400

    # 4. Query personal todos via MCP (with token near expiry -> exercises refresh_token rotation!).
    with conn.transaction():
        conn.execute(
            "UPDATE public.mcp_grants SET expires_at=clock_timestamp()+interval '1 minute' "
            "WHERE tenant_id='T' AND installation_id='I' AND actor_ref='A' AND provider='todo_mcp'"
        )
    ask_ok = dict(ask_before, msgId="mcp-ask-ok", text={"content": "我有什么未完成的待办？"})
    t_ok = accept_callback(conn, binding, BOT_TOPIC, ask_ok,
                           authorization_enabled=True, profile_enabled=True,
                           model_cipher=prompt_vault, todo_mcp_actor="A")
    ref_ok = Mock(status_code=200, json=lambda: {
        "access_token": "mcp-acc-2", "refresh_token": "mcp-ref-2", "expires_in": 6900, "token_type": "Bearer",
    })
    cards_page = Mock(status_code=200, headers={"content-type": "application/json"}, text="", json=lambda: {
        "jsonrpc": "2.0", "id": 2,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps({
            "result": {"size": 20, "page": 1, "hasMore": False, "todoCards": [
                {"taskId": "p1", "subject": "手建个人待办", "finalStatusStage": 0, "dueTime": 1796203800000, "priority": 20},
                {"taskId": "p2", "subject": "测试待办1", "finalStatusStage": 0, "dueTime": 0, "priority": 30},
            ]},
        })}]},
    })
    query_requests = Mock(side_effect=[
        streamed(Mock(status_code=200, json=lambda: model_reply)),
        ref_ok, init_ok, notif_ok, cards_page,
    ])
    monkeypatch.setattr("requests.post", query_requests)
    sender.start_ai_card.return_value = "ACCEPTED"
    sender.finish_ai_card.return_value = "ACCEPTED"

    def run(connection):
        return process_model_query(connection, "T", "I", vault, planner, prompt_vault,
                                   oauth=oauth, todo_mcp=mcp_settings,
                                   ai_card_sender=sender if grant_change == "before_card" else None)

    def remove_mcp_grant():
        conn.execute("DELETE FROM public.mcp_grants WHERE tenant_id='T' AND installation_id='I' AND actor_ref='A' "
                     "AND provider='todo_mcp'")
        assert vault.credential_is_current(conn, principal, ref)

    if grant_change == "before_resume":
        with monkeypatch.context() as interrupted:
            interrupted.setattr("eureka.tasks.model_query.stage_todo_reply",
                                Mock(side_effect=RuntimeError("synthetic worker interruption")))
            with pytest.raises(RuntimeError, match="synthetic worker interruption"):
                run(conn)
        remove_mcp_grant()
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (t_ok,))
        with psycopg.connect(database, autocommit=True) as resumed:
            assert run(resumed) == t_ok
    elif grant_change == "before_card":
        from eureka.tasks.model_query import execute_todo_read

        def lookup_then_remove_grant(*args, **kwargs):
            outcome = execute_todo_read(*args, **kwargs)
            remove_mcp_grant()
            return outcome

        monkeypatch.setattr("eureka.tasks.model_query.execute_todo_read", lookup_then_remove_grant)
        assert run(conn) == t_ok
    else:
        assert run(conn) == t_ok
        assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (t_ok,)).fetchone() == (
            "todo_read_mcp_v1",
        )
        if grant_change == "before_delivery":
            remove_mcp_grant()
        elif grant_change == "expired_before_delivery":
            conn.execute("UPDATE public.mcp_grants SET expires_at=clock_timestamp() "
                         "WHERE tenant_id='T' AND installation_id='I' AND actor_ref='A' AND provider='todo_mcp'")
    assert query_requests.call_count == 5
    sender.send_todo_read_result.reset_mock()
    delivered = deliver_one(conn, "T", "I", sender, oauth=oauth, todo_mcp_actor="A")
    if grant_change == "before_card":
        assert not delivered
        sender.finish_ai_card.assert_called_once()
        final = sender.finish_ai_card.call_args.kwargs
        assert final["failed"] and "请稍后重试" in final["content"] and "手建个人待办" not in final["content"]
        sender.send_todo_read_result.assert_not_called()
    else:
        assert delivered
        if grant_change in {"before_delivery", "expired_before_delivery"}:
            sender.send_todo_read_result.assert_not_called()
        else:
            reply_text = sender.send_todo_read_result.call_args.args[1]
            if grant_change == "before_resume":
                assert "请稍后重试" in reply_text and "手建个人待办" not in reply_text
            else:
                assert reply_text.startswith("你在本组织的未完成待办：")
                assert "手建个人待办" in reply_text and "测试待办1" in reply_text and "优先级：紧急" in reply_text

    # 5. /revoke wipes both DingTalk OAuth and MCP grants/tokens cleanly.
    revoke(conn, principal)
    assert conn.execute("SELECT count(*) FROM public.mcp_grants").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.mcp_tokens").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM public.mcp_oauth_states").fetchone() == (0,)


def _stage_write(conn, plan=None, *, command="help", prepare=None):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from uuid import uuid4

    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization
    from eureka.identity.vault import CredentialCipher
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import WritePlan, offer_write

    actor = Principal("T", "I", "A")
    auth_task = receive(conn, replace(EVENT, event_key="write-auth", conversation_kind="private", command="authorize"))
    redirect = "https://test.invalid/callback"
    state = begin_authorization(conn, actor, auth_task, redirect)
    ref = uuid4()
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    complete_authorization(conn, actor, state, redirect, ref,
                           datetime.now(timezone.utc) + timedelta(minutes=5),
                           sealed_token=cipher.seal(actor, ref, "fixture-write-token"))
    task = receive(conn, replace(EVENT, event_key="write-task", conversation_kind="private", command=command))
    plan = plan or WritePlan("calendar.create", "fixture", "calendar-a", {"title": "synthetic"})
    with conn.transaction():
        lease = claim(conn, "T", "I", command=command)
        assert lease.task_id == task
        offer = (prepare or offer_write)(conn, lease, plan, ref, cipher)
    return actor, plan, offer


def test_write_confirmation_is_bound_and_dispatch_is_not_repeated(conn, database):
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import confirm_write, reserve_write

    actor, plan, offer = _stage_write(conn)
    with conn.transaction():
        for subject, conversation, attempted, challenge in (
            (replace(actor, actor="B"), "private", plan, offer),
            (actor, "other", plan, offer),
            (actor, "private", replace(plan, resource="other"), offer),
            (actor, "private", replace(plan, arguments={"title": "changed"}), offer),
            (actor, "private", plan, replace(offer, nonce="x" * 43)),
        ):
            assert not confirm_write(conn, subject, conversation, attempted, challenge)

    barrier = Barrier(2)

    def confirm():
        with psycopg.connect(database, autocommit=True) as worker:
            barrier.wait(timeout=5)
            with worker.transaction():
                return confirm_write(worker, actor, "private", plan, offer)

    with ThreadPoolExecutor(2) as pool:
        retries = [pool.submit(confirm) for _ in range(2)]
        assert sorted(job.result(timeout=10) for job in retries) == [False, True]
    with conn.transaction():
        original = claim(conn, "T", "I", command="help")
    assert reserve_write(conn, original, plan) == offer.operation_id
    assert reserve_write(conn, original, plan) is None
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
    with conn.transaction():
        replacement = claim(conn, "T", "I", command="help")
    with pytest.raises(PermissionError):
        reserve_write(conn, original, plan)
    assert reserve_write(conn, replacement, plan) is None
    assert conn.execute("SELECT status FROM write_operations").fetchone() == ("UNKNOWN",)


@pytest.mark.parametrize("invalidate", ["expiry", "revocation"])
def test_write_dispatch_rechecks_confirmed_authorization(conn, invalidate):
    from eureka.identity.authorization import revoke
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import confirm_write, reserve_write

    actor, plan, offer = _stage_write(conn)
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
        lease = claim(conn, "T", "I", command="help")
    if invalidate == "expiry":
        conn.execute("UPDATE write_operations SET expires_at=clock_timestamp()")
    else:
        revoke(conn, actor)
    assert reserve_write(conn, lease, plan) is None
    assert conn.execute("SELECT dispatch_lease FROM write_operations").fetchone() == (None,)


def test_expiry_sweep_skips_locked_offer_then_closes_only_unconfirmed_task(conn, database):
    from base64 import b64encode

    from eureka.identity.vault import CredentialCipher
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import confirm_write, discard_expired_write_plans, offer_write

    actor, plan, offer = _stage_write(conn)
    second = receive(conn, replace(EVENT, event_key="pending-expiry", conversation_kind="private", command="help"))
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    with conn.transaction():
        credential_ref, _ = cipher.active_credential(conn, actor)
        lease = claim(conn, "T", "I", command="help")
        assert lease.task_id == second
        pending = offer_write(conn, lease, plan, credential_ref, cipher)
        assert confirm_write(conn, actor, "private", plan, offer)
    conn.execute("UPDATE write_operations SET expires_at=clock_timestamp()")
    with psycopg.connect(database, autocommit=True) as sweeper:
        sweeper.execute("SET statement_timeout='3s'")
        with conn.transaction():
            conn.execute("SELECT 1 FROM write_operations WHERE operation_id=%s FOR UPDATE", (pending.operation_id,))
            discard_expired_write_plans(sweeper, "T", "I")
            assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (second,)).fetchone() == (
                "WAITING_CONFIRMATION",
            )
            assert not confirm_write(conn, actor, "private", plan, pending)
        discard_expired_write_plans(sweeper, "T", "I")
        discard_expired_write_plans(sweeper, "T", "I")
    assert conn.execute("""
        SELECT w.status,t.status FROM write_operations w JOIN tasks t USING (tenant_id,installation_id,task_id)
        WHERE w.operation_id=%s
    """, (pending.operation_id,)).fetchone() == ("EXPIRED", "EXPIRED")
    assert conn.execute("SELECT operation_id FROM eureka_secrets.write_plans").fetchall() == [(offer.operation_id,)]
    assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s",
                        (offer.operation_id,)).fetchone() == ("CONFIRMED",)
    assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (second,)).fetchone() == (0,)


def test_confirmation_rechecks_deadline_at_state_update(conn, monkeypatch):
    from eureka.tasks import write_operations

    actor, plan, offer = _stage_write(conn)
    def grant_checked(session, principal, ref):
        assert principal == actor
        session.execute("UPDATE write_operations SET expires_at=clock_timestamp() WHERE operation_id=%s",
                        (offer.operation_id,))
        return True
    monkeypatch.setattr(write_operations, "_grant_current", grant_checked)
    with conn.transaction():
        assert not write_operations.confirm_write(conn, actor, "private", plan, offer)
    assert conn.execute("SELECT status FROM write_operations").fetchone() == ("WAITING",)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (0,)


@pytest.mark.parametrize("scenario", ["matching", "revoked", "timeout"])
def test_write_receipt_needs_independent_readback(conn, scenario):
    from eureka.identity.authorization import revoke
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import (
        WriteReadback, confirm_write, record_write_readback, record_write_receipt,
        reserve_write, write_receipt_for_readback,
    )

    actor, plan, offer = _stage_write(conn)
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
        lease = claim(conn, "T", "I", command="help")
    assert reserve_write(conn, lease, plan) == offer.operation_id
    receipt = None if scenario == "timeout" else "fixture-event"
    with conn.transaction():
        assert record_write_receipt(conn, lease, offer.operation_id, receipt)
        assert not record_write_receipt(conn, lease, offer.operation_id, "duplicate")
    expected = "UNKNOWN" if receipt is None else "VERIFYING"
    assert conn.execute("SELECT status FROM write_operations").fetchone() == (expected,)
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
    with conn.transaction():
        replacement = claim(conn, "T", "I", command="help")
    assert reserve_write(conn, replacement, plan) is None
    if scenario == "revoked":
        revoke(conn, actor)
    with conn.transaction():
        with pytest.raises(PermissionError), conn.transaction():
            record_write_readback(conn, lease, plan, offer.operation_id, WriteReadback("fixture-event", plan))
        expected_ref = receipt if scenario == "matching" else None
        assert write_receipt_for_readback(conn, replacement, plan, offer.operation_id) == expected_ref
        assert not record_write_readback(conn, replacement, plan, offer.operation_id, WriteReadback("other", plan))
        changed = replace(plan, arguments={"title": "different"})
        assert not record_write_readback(conn, replacement, plan, offer.operation_id, WriteReadback("fixture-event", changed))
        assert record_write_readback(conn, replacement, plan, offer.operation_id,
                                     WriteReadback("fixture-event", plan)) is (scenario == "matching")
    status, when = conn.execute("SELECT status, verified_at FROM write_operations").fetchone()
    assert status == ("VERIFIED" if scenario == "matching" else expected)
    assert (when is not None) is (scenario == "matching")


@pytest.mark.parametrize("scenario", ["accepted", "outbox_failure", "timeout", "wrong_actor", "revoked"])
def test_calendar_write_uses_confirmed_resource_and_separate_readback(conn, monkeypatch, scenario):
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    import requests

    from eureka.identity.authorization import Principal, revoke
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan, submit_calendar_write, verify_calendar_write
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import confirm_write

    subject = Principal("T", "I", "A")
    source = OwnCalendarSource(subject, "fixture-user", "fixture-calendar", "fixture-token", lambda: True)
    start = datetime(2026, 11, 28, 1, tzinfo=timezone.utc)
    plan = calendar_write_plan(source, summary="synthetic event", start=start, end=start + timedelta(hours=1),
                               time_zone="Asia/Shanghai")
    actor, _, offer = _stage_write(conn, plan)
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
        lease = claim(conn, "T", "I", command="help")
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"id": "fixture-event"}))
    if scenario == "timeout":
        post.side_effect = requests.Timeout
    monkeypatch.setattr(requests, "post", post)
    get = Mock()
    monkeypatch.setattr(requests, "get", get)
    if scenario == "wrong_actor":
        source = replace(source, principal=replace(subject, actor="B"))
        assert submit_calendar_write(conn, lease, source, plan) is None
        post.assert_not_called()
        get.assert_not_called()
        return

    assert submit_calendar_write(conn, lease, source, plan) == offer.operation_id
    assert submit_calendar_write(conn, lease, source, plan) is None
    post.assert_called_once()
    expected_url = "https://api.dingtalk.com/v1.0/calendar/users/fixture-user/calendars/fixture-calendar/events"
    assert post.call_args.args == (expected_url,)
    kwargs = post.call_args.kwargs
    assert kwargs["allow_redirects"] is False
    assert kwargs["headers"] == {"x-acs-dingtalk-access-token": "fixture-token"}
    assert kwargs["json"] == {
        "summary": "synthetic event", "isAllDay": False,
        "start": {"dateTime": "2026-11-28T09:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": "2026-11-28T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
    }
    if scenario == "revoked":
        revoke(conn, actor)
    if scenario not in ("accepted", "outbox_failure"):
        assert not verify_calendar_write(conn, lease, source, plan, offer.operation_id)
        get.assert_not_called()
        assert conn.execute("SELECT status FROM write_operations").fetchone() == (
            "UNKNOWN" if scenario == "timeout" else "VERIFYING",
        )
        assert conn.execute("SELECT count(*) FROM reply_outbox").fetchone() == (0,)
        return

    details = kwargs["json"] | {"id": "fixture-event", "attendees": []}
    for changes in (
        {"summary": "changed"}, {"attendees": [{"self": False}]},
        {"attendees": [{"self": True, "id": "other-user"}]}, {"id": "other"},
    ):
        get.return_value = Mock(status_code=200, json=lambda: details | changes)
        assert not verify_calendar_write(conn, lease, source, plan, offer.operation_id)
    assert conn.execute("SELECT status FROM write_operations").fetchone() == ("VERIFYING",)
    get.return_value = Mock(status_code=200, json=lambda: details)
    if scenario == "outbox_failure":
        conn.execute("ALTER TABLE reply_outbox ADD CONSTRAINT reject_test_reply CHECK (false)")
        try:
            with pytest.raises(psycopg.errors.CheckViolation):
                verify_calendar_write(conn, lease, source, plan, offer.operation_id)
            assert conn.execute("SELECT status FROM write_operations").fetchone() == ("VERIFYING",)
            assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (lease.task_id,)).fetchone() == ("RUNNING",)
            assert conn.execute("SELECT count(*) FROM reply_outbox").fetchone() == (0,)
        finally:
            conn.execute("ALTER TABLE reply_outbox DROP CONSTRAINT reject_test_reply")
    assert verify_calendar_write(conn, lease, source, plan, offer.operation_id)
    assert get.call_args.args == (expected_url + "/fixture-event",)
    assert conn.execute("SELECT status FROM write_operations").fetchone() == ("VERIFIED",)
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (lease.task_id,)).fetchone() == ("SUCCEEDED",)
    assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (lease.task_id,)).fetchone() == (0,)
    assert conn.execute("SELECT template, destination_ref, conversation_kind FROM reply_outbox").fetchall() == [
        ("calendar_verified_v1", "A", "private"),
    ]
    sender = Mock()
    sender.send_calendar_verified.return_value = ("ACCEPTED", "reply-receipt")
    assert deliver_one(conn, "T", "I", sender)
    assert not deliver_one(conn, "T", "I", sender)
    sender.send_calendar_verified.assert_called_once_with("A")


def test_calendar_outbox_requires_private_destination_and_verified_ledger(conn):
    from unittest.mock import Mock

    from eureka.tasks.delivery import deliver_one

    task = receive(conn, EVENT)
    insert = """
        INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref, conversation_kind, template)
        VALUES ('T', 'I', %s, 'A', %s, 'calendar_verified_v1')
    """
    with pytest.raises(psycopg.errors.CheckViolation):
        conn.execute(insert, (task, "group"))
    conn.execute(insert, (task, "private"))
    sender = Mock()
    assert deliver_one(conn, "T", "I", sender)
    sender.send_calendar_verified.assert_not_called()
    assert conn.execute("SELECT delivery_status FROM reply_outbox").fetchone() == ("FAILED",)


@pytest.mark.parametrize("scenario", ["reclaim", "accepted", "dispatched", "revoked", "expired"])
def test_replacement_worker_reads_only_recoverable_encrypted_write_plans(conn, database, scenario):
    from base64 import b64encode

    from eureka.identity.authorization import revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import (
        confirm_write, discard_expired_write_plans, load_write_plan, record_write_receipt, reserve_write,
    )

    actor, plan, offer = _stage_write(conn)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.write_plans").fetchone()
    assert b"synthetic" not in sealed
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
        original = claim(conn, "T", "I", command="help")
    if scenario in ("accepted", "dispatched"):
        assert reserve_write(conn, original, plan) == offer.operation_id
    if scenario == "accepted":
        with conn.transaction():
            assert record_write_receipt(conn, original, offer.operation_id, "fixture-event")
        conn.execute("UPDATE write_operations SET expires_at=clock_timestamp()")
    if scenario == "revoked":
        revoke(conn, actor)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.write_plans").fetchone() == (0,)
    if scenario == "expired":
        conn.execute("UPDATE eureka_secrets.write_plans SET expires_at=clock_timestamp()")
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
    with psycopg.connect(database, autocommit=True) as session:
        with session.transaction():
            lease = claim(session, "T", "I", command="help")
            with pytest.raises(PermissionError), session.transaction():
                load_write_plan(session, original, cipher)
            if scenario in ("reclaim", "accepted"):
                wrong_key = CredentialCipher(b64encode(b"X" * 32).decode())
                with pytest.raises(PermissionError), session.transaction():
                    load_write_plan(session, lease, wrong_key)
                assert load_write_plan(session, lease, cipher) == (offer.operation_id, plan)
            else:
                assert load_write_plan(session, lease, cipher) is None
        if scenario == "accepted":
            assert reserve_write(session, lease, plan) is None
    if scenario == "dispatched":
        assert conn.execute("SELECT status FROM write_operations").fetchone() == ("UNKNOWN",)
    if scenario == "expired":
        discard_expired_write_plans(conn, "T", "I")
        assert conn.execute("SELECT count(*) FROM eureka_secrets.write_plans").fetchone() == (0,)


@pytest.mark.parametrize("scenario", [
    "success", "readback_retry", "readback_exhausted", "submit_timeout", "crash", "denied", "wrong_key",
])
def test_calendar_job_resumes_without_duplicate_writes(conn, monkeypatch, scenario):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    import requests

    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
    from eureka.tasks.calendar_jobs import COMMAND, process_calendar_write
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import confirm_write, reserve_write

    subject = Principal("T", "I", "A")
    source = OwnCalendarSource(subject, "fixture-user", "fixture-calendar", "fixture-token", lambda: True)
    start = datetime(2026, 11, 28, tzinfo=timezone.utc)
    plan = calendar_write_plan(source, summary="synthetic", start=start, end=start + timedelta(hours=1), time_zone="UTC")
    actor, _, offer = _stage_write(conn, plan, command=COMMAND)
    cipher = CredentialCipher(b64encode(b"X" * 32 if scenario == "wrong_key" else bytes(32)).decode())
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
    if scenario == "crash":
        with conn.transaction():
            original = claim(conn, "T", "I", command=COMMAND)
        assert reserve_write(conn, original, plan) == offer.operation_id
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"id": "fixture-event"}))
    if scenario == "submit_timeout":
        post.side_effect = requests.Timeout
    details = {"id": "fixture-event", "summary": "synthetic", "isAllDay": False, "attendees": [],
               "start": {"dateTime": plan.arguments["start"], "timeZone": "UTC"},
               "end": {"dateTime": plan.arguments["end"], "timeZone": "UTC"}}
    valid = Mock(status_code=200, json=lambda: details)
    unavailable = Mock(status_code=503)
    get = Mock(return_value=unavailable if scenario == "readback_exhausted" else valid)
    if scenario == "readback_retry":
        get.side_effect = [unavailable, valid]
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    resolver = Mock(return_value=None if scenario == "denied" else source)
    task_id = process_calendar_write(conn, "T", "I", cipher, resolver)
    assert task_id is not None
    for _ in range(3):
        conn.execute("UPDATE jobs SET available_at=clock_timestamp() WHERE task_id=%s", (task_id,))
        process_calendar_write(conn, "T", "I", cipher, resolver)
    if scenario in ("success", "readback_retry"):
        expected = "SUCCEEDED"
    elif scenario in ("denied", "wrong_key"):
        expected = "FAILED"
    else:
        expected = "UNKNOWN"
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task_id,)).fetchone() == (expected,)
    assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (task_id,)).fetchone() == (0,)
    template = "calendar_verified_v1" if expected == "SUCCEEDED" else f"calendar_{expected.lower()}_v1"
    assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (task_id,)).fetchone() == (template,)
    assert post.call_count == int(scenario not in ("crash", "denied", "wrong_key"))
    assert get.call_count == {"success": 1, "readback_retry": 2, "readback_exhausted": 3}.get(scenario, 0)
    if expected != "SUCCEEDED":
        sender = Mock()
        sender.send_calendar_outcome.return_value = ("ACCEPTED", "fixture-outcome")
        if scenario == "crash":
            conn.execute("UPDATE reply_outbox SET destination_ref='B'")
            assert deliver_one(conn, "T", "I", sender)
            assert sender.mock_calls == []
        else:
            assert deliver_one(conn, "T", "I", sender)
            sender.send_calendar_outcome.assert_called_once_with("A", template)
        assert not deliver_one(conn, "T", "I", sender)


@pytest.mark.parametrize("scenario", ["verified", "unadmitted", "staff_mismatch", "ambiguous", "revoked", "forbidden",
                                      "stale_grant"])
def test_personal_calendar_binding_uses_the_current_delegated_identity(conn, monkeypatch, scenario):
    from base64 import b64encode
    from unittest.mock import Mock
    from uuid import uuid4

    import requests

    from eureka.identity.authorization import revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar

    actor, _, _ = _stage_write(conn)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())

    def ok(body):
        return Mock(status_code=200, json=lambda: body)

    calendars = [{"type": "subscribed", "id": "fixture-subscription"},
                 {"type": "primary", "id": "fixture-primary"}]
    if scenario == "ambiguous":
        calendars.append({"type": "primary", "id": "another-primary"})

    def read(url, **kwargs):
        if url.endswith("/contact/users/me"):
            return ok({"unionId": "fixture-union"})
        assert url == "https://api.dingtalk.com/v1.0/calendar/users/fixture-union/calendars"
        assert kwargs["headers"] == {"x-acs-dingtalk-access-token": "fixture-write-token"}
        assert kwargs["allow_redirects"] is False
        if scenario == "revoked":
            revoke(conn, actor)
        if scenario == "forbidden":
            return Mock(status_code=403)
        return ok({"response": {"calendars": calendars}})

    get = Mock(side_effect=read)
    post = Mock(side_effect=[
        ok({"accessToken": "fixture-application-token"}),
        ok({"errcode": 0, "result": {"userid": "B" if scenario == "staff_mismatch" else actor.actor,
                                     "contact_type": 0}}),
    ])
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    expected_ref, = conn.execute("SELECT credential_ref FROM personal_grants").fetchone()
    if scenario == "stale_grant":
        expected_ref = uuid4()
    source = resolve_own_calendar(conn, actor, cipher, "fixture-app", "fixture-secret",
                                  admitted=scenario != "unadmitted", expected_ref=expected_ref)
    if scenario == "verified":
        assert source.principal == actor
        assert source.calendar_user_id == "fixture-union"
        assert source.primary_calendar_id == "fixture-primary"
        assert source.grant_is_current() is True
        revoke(conn, actor)
        assert source.grant_is_current() is False
    else:
        assert source is None
    assert get.call_count == {"unadmitted": 0, "stale_grant": 0, "staff_mismatch": 1}.get(scenario, 2)
    assert post.call_count == (0 if scenario in {"unadmitted", "stale_grant"} else 2)


@pytest.mark.parametrize("expired", [False, True])
def test_calendar_confirmation_displays_exact_plan_and_only_consumes_matching_private_reply(conn, expired):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from functools import partial
    from unittest.mock import Mock

    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.calendar_confirmation import prepare_calendar_confirmation
    from eureka.tasks.calendar_jobs import COMMAND
    from eureka.tasks.delivery import deliver_one, verify_one

    actor = Principal("T", "I", "A")
    start = datetime(2026, 11, 28, 1, tzinfo=timezone.utc)
    source = OwnCalendarSource(actor, "fixture-user", "fixture-calendar", "fixture-grant", lambda: True)
    plan = calendar_write_plan(source, summary="synthetic", time_zone="Asia/Shanghai",
                               start=start, end=start + timedelta(hours=1))
    def prepare(session, lease, plan, ref, cipher):
        return prepare_calendar_confirmation(session, lease, source, plan, ref, cipher)
    _stage_write(conn, plan, command=COMMAND, prepare=prepare)
    sealed = conn.execute("SELECT ciphertext FROM eureka_secrets.calendar_confirmation_messages").fetchone()[0]
    sender = Mock()
    sender.send_calendar_confirmation.return_value = ("ACCEPTED", "preview-fixture")
    sender.read_confirmed.return_value = True
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    assert not deliver_one(conn, "T", "I", sender)
    assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cipher)
    assert not deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cipher)
    sender.send_calendar_confirmation.assert_called_once()
    recipient, preview = sender.send_calendar_confirmation.call_args.args
    assert recipient == "A"
    assert verify_one(conn, "T", "I", sender)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_confirmation_messages").fetchone() == (0,)
    assert "本人主日历" in preview and "synthetic" in preview and "Asia/Shanghai" in preview
    assert "2026-11-28T09:00:00+08:00" in preview and "2026-11-28T10:00:00+08:00" in preview
    command, = [line for line in preview.splitlines() if line.startswith("/confirm-calendar ")]
    nonce = command.split()[-1]
    assert nonce.encode() not in sealed
    assert nonce.encode() not in conn.execute("SELECT ciphertext FROM eureka_secrets.write_plans").fetchone()[0]

    binding = StreamBinding("T", "I", "bot")
    event = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                 senderId="sender", chatbotUserId="bot-user", senderStaffId="A", msgId="confirmation-event",
                 conversationId="private", msgtype="text", text={"content": command})
    with pytest.raises(ValueError, match="unhandled command"):
        accept_callback(conn, binding, BOT_TOPIC, event)
    accept = partial(accept_callback, conn, binding, BOT_TOPIC, calendar_confirmation_cipher=cipher)
    assert accept(dict(event, senderStaffId="B")) is None
    assert accept(dict(event, conversationId="other")) is None
    assert accept(dict(event, conversationType="2", isInAtList=True)) is None
    assert accept(dict(event, text={"content": command[:-43] + "x" * 43})) is None
    assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
    if expired:
        conn.execute("UPDATE write_operations SET expires_at=clock_timestamp()")
    assert (accept(event) is not None) is not expired
    assert accept(event) is None
    assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (int(not expired),)
    assert conn.execute("SELECT count(*) FROM event_inbox WHERE event_key='confirmation-event'").fetchone() == (0,)


@pytest.mark.parametrize("invalidate", ["expired", "revoked", "recipient"])
def test_calendar_confirmation_outbox_refuses_invalid_destination_or_authorization(conn, invalidate):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock

    from eureka.identity.authorization import Principal, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
    from eureka.tasks.calendar_confirmation import prepare_calendar_confirmation
    from eureka.tasks.calendar_jobs import COMMAND
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.write_operations import discard_expired_write_plans

    actor = Principal("T", "I", "A")
    start = datetime(2026, 11, 28, 1, tzinfo=timezone.utc)
    source = OwnCalendarSource(actor, "fixture-user", "fixture-calendar", "fixture-grant", lambda: True)
    plan = calendar_write_plan(source, summary="synthetic", time_zone="UTC",
                               start=start, end=start + timedelta(hours=1))
    def prepare(session, lease, plan, ref, cipher):
        prepare_calendar_confirmation(session, lease, source, plan, ref, cipher)
    _stage_write(conn, plan, command=COMMAND, prepare=prepare)
    if invalidate == "expired":
        conn.execute("UPDATE write_operations SET expires_at=clock_timestamp()")
        discard_expired_write_plans(conn, "T", "I")
    elif invalidate == "revoked":
        revoke(conn, actor)
    else:
        conn.execute("UPDATE reply_outbox SET destination_ref='B'")
    sender = Mock()
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    assert deliver_one(conn, "T", "I", sender, calendar_confirmation_cipher=cipher)
    assert sender.mock_calls == []
    assert conn.execute("SELECT delivery_status FROM reply_outbox").fetchone() == ("FAILED",)
    if invalidate != "recipient":
        assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_confirmation_messages").fetchone() == (0,)


@pytest.mark.parametrize("scenario", ["other_actor", "group", "wrong_offset", "revoked", "expired", "valid"])
def test_pilot_proposal_only_creates_private_confirmation_with_current_grant(conn, scenario):
    from base64 import b64encode
    from unittest.mock import Mock

    from eureka.identity.authorization import revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.calendar_jobs import process_calendar_write

    actor, _, _ = _stage_write(conn)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    credential_ref, _ = cipher.active_credential(conn, actor)
    binding = StreamBinding("T", "I", "bot")
    command = "/propose-calendar 2026-11-28T09:00:00+08:00 2026-11-28T10:00:00+08:00 Asia/Shanghai fixture"
    if scenario == "wrong_offset":
        command = command.replace("+08:00", "+07:00")
    event = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                 senderId="sender", chatbotUserId="bot-user", senderStaffId="A", msgId="proposal",
                 conversationId="private", msgtype="text", text={"content": command})
    if scenario == "other_actor":
        event["senderStaffId"] = "B"
    if scenario == "group":
        event.update(conversationType="2", isInAtList=True)
    options = dict(calendar_confirmation_cipher=cipher, calendar_pilot_actor=actor.actor)
    if scenario == "wrong_offset":
        with pytest.raises(ValueError, match="invalid calendar request"):
            accept_callback(conn, binding, BOT_TOPIC, event, **options)
    else:
        task = accept_callback(conn, binding, BOT_TOPIC, event, **options)
        if scenario in ("other_actor", "group"):
            assert task is None
        else:
            assert accept_callback(conn, binding, BOT_TOPIC, event, **options) == task
            sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.calendar_requests").fetchone()
            assert b"fixture" not in sealed
            if scenario == "revoked":
                revoke(conn, actor)
            if scenario == "expired":
                conn.execute("UPDATE eureka_secrets.calendar_requests SET expires_at=clock_timestamp()")
            source = OwnCalendarSource(actor, "fixture-user", "fixture-calendar", "fixture-token",
                                       lambda: True, credential_ref)
            resolve = Mock(return_value=source)
            assert process_calendar_write(conn, "T", "I", cipher, resolve, pilot_actor="B") is None
            resolve.assert_not_called()
            assert process_calendar_write(conn, "T", "I", cipher, resolve, pilot_actor="A") == task
            if scenario == "valid":
                resolve.assert_called_once_with(actor, None)
                assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (
                    "calendar_confirmation_v1",
                )
                assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == (
                    "WAITING_CONFIRMATION",
                )
                assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (0,)
                return
            resolve.assert_not_called()
            assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == (
                "EXPIRED" if scenario == "expired" else "FAILED",
            )
            if scenario == "revoked":
                assert conn.execute("SELECT template FROM reply_outbox").fetchall() == [("calendar_failed_v1",)]
                assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (1,)
                return
    assert conn.execute("SELECT count(*) FROM reply_outbox").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM write_operations").fetchone() == (1,)


@pytest.mark.parametrize("scenario", ["verified", "timeout", "readback_mismatch", "revoked", "not_admitted"])
def test_personal_todo_reuses_confirmed_write_ledger(conn, monkeypatch, scenario):
    from dataclasses import replace
    from unittest.mock import Mock

    import requests

    from eureka.identity.authorization import Principal, revoke
    from eureka.integrations.dingtalk.todo import (
        COMMAND, OwnTodoSource, personal_todo_plan, submit_personal_todo, verify_personal_todo,
    )
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim
    from eureka.tasks.write_operations import confirm_write

    principal = Principal("T", "I", "A")
    source = OwnTodoSource(principal, "fixture-user", "fixture-write-token", lambda: True)
    plan = personal_todo_plan(source, "synthetic todo")
    actor, _, offer = _stage_write(conn, plan, command=COMMAND)
    credential_ref, = conn.execute("SELECT credential_ref FROM personal_grants").fetchone()
    source = replace(source, credential_ref=credential_ref)
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"taskId": "fixture-task"}))
    if scenario == "timeout":
        post.side_effect = requests.Timeout
    detail = {"id": "fixture-task", "subject": "synthetic todo", "creatorId": "fixture-user",
              "executorIds": ["fixture-user"], "participantIds": [], "done": False}
    if scenario == "readback_mismatch":
        detail["subject"] = "different todo"
    get = Mock(return_value=Mock(status_code=200, json=lambda: detail))
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
        assert not confirm_write(conn, actor, "private", plan, offer)
        lease = claim(conn, "T", "I", command=COMMAND)
    assert submit_personal_todo(conn, lease, replace(source, principal=Principal("T", "I", "B")),
                                plan, admitted=True) is None
    assert submit_personal_todo(conn, lease, source, replace(plan, arguments={"subject": "incomplete"}),
                                admitted=True) is None
    if scenario == "revoked":
        revoke(conn, actor)
    operation = submit_personal_todo(conn, lease, source, plan, admitted=scenario != "not_admitted")
    if scenario in ("revoked", "not_admitted"):
        assert operation is None
        post.assert_not_called()
        get.assert_not_called()
        return
    assert operation == offer.operation_id
    assert submit_personal_todo(conn, lease, source, plan, admitted=True) is None
    post.assert_called_once_with(
        "https://api.dingtalk.com/v1.0/todo/users/me/personalTasks",
        json={"subject": "synthetic todo", "executorIds": ["fixture-user"], "participantIds": []},
        headers={"x-acs-dingtalk-access-token": "fixture-write-token"}, timeout=(3, 8), allow_redirects=False,
    )
    if scenario == "verified":
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (lease.task_id,))
        with conn.transaction():
            lease = claim(conn, "T", "I", command=COMMAND)
        assert verify_personal_todo(conn, lease, source, plan, operation, admitted=True)
        assert conn.execute("SELECT status FROM write_operations").fetchone() == ("VERIFIED",)
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (lease.task_id,)).fetchone() == ("SUCCEEDED",)
        sender = Mock()
        sender.send_todo_verified.return_value = ("ACCEPTED", "fixture-receipt")
        assert deliver_one(conn, "T", "I", sender)
        sender.send_todo_verified.assert_called_once_with("A")
        get.assert_called_once()
    else:
        for _ in range(4):
            assert not verify_personal_todo(conn, lease, source, plan, operation, admitted=True)
        assert conn.execute("SELECT status,readback_attempts FROM write_operations").fetchone() == (
            ("UNKNOWN", 0) if scenario == "timeout" else ("VERIFYING", 3)
        )
        assert get.call_count == (0 if scenario == "timeout" else 3)
        assert conn.execute("SELECT count(*) FROM reply_outbox").fetchone() == (0,)
    post.assert_called_once()


@pytest.mark.parametrize("scenario,card_update", [
    ("recovered", None), ("exhausted", None), ("timeout", None), ("no_binding", None), ("lost_worker", None),
    ("recovered", "ACCEPTED"), ("exhausted", "ACCEPTED"), ("no_binding", "ACCEPTED"),
    ("recovered", "FAILED"), ("recovered", "UNKNOWN"), ("recovered", "EXPIRED_GRANT"),
])
def test_todo_worker_requeues_only_readback_and_reports_terminal_outcome(conn, monkeypatch, scenario, card_update):
    from base64 import b64encode
    from dataclasses import replace
    from types import SimpleNamespace
    from unittest.mock import Mock

    import requests

    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.integrations.dingtalk.reply import TODO_OUTCOME_REPLIES, TODO_VERIFIED_REPLY
    from eureka.integrations.dingtalk.todo import COMMAND, OwnTodoSource, personal_todo_plan
    from eureka.tasks.confirmation_card import (
        ConfirmationCardSpec, ConfirmationMessage, ParsedCardCallback, handle_card_click,
        register_confirmation_card,
    )
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim
    from eureka.tasks.todo_jobs import process_todo_write
    from eureka.tasks.write_operations import confirm_write, reserve_write

    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture-user", "fixture-write-token", lambda: True)
    plan = personal_todo_plan(source, "synthetic todo")
    _, _, offer = _stage_write(conn, plan, command=COMMAND)
    credential_ref, = conn.execute("SELECT credential_ref FROM personal_grants").fetchone()
    source = replace(source, credential_ref=credential_ref)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    card_settings = None
    if card_update is None:
        with conn.transaction():
            assert confirm_write(conn, actor, "private", plan, offer)
    else:
        card_settings = SimpleNamespace(cipher=cipher)
        spec = ConfirmationCardSpec(
            task_command=COMMAND, tool=plan.tool, provider=plan.provider, title="请确认创建个人待办",
            subject="synthetic todo", details=(), notice="请确认。", confirm_command="/confirm-todo",
        )
        message = ConfirmationMessage(spec, offer.operation_id, offer.nonce)
        token = register_confirmation_card(conn, actor, offer.operation_id, "private", plan.digest(), message, cipher)
        clicked = handle_card_click(
            conn, StreamBinding("T", "I", "bot"), token, ParsedCardCallback("T", offer.operation_id, "A", "confirm"),
            cipher,
        )
        assert clicked.status == "confirmed"
    if scenario == "lost_worker":
        with conn.transaction():
            abandoned = claim(conn, "T", "I", command=COMMAND)
        assert reserve_write(conn, abandoned, plan) == offer.operation_id
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
    failure = Mock(status_code=503)
    detail = {"id": "fixture-task", "subject": "synthetic todo", "creatorId": "fixture-user",
              "executorIds": ["fixture-user"], "participantIds": [], "done": False}
    ok = Mock(status_code=200, json=lambda: detail)
    get = Mock(return_value=failure)
    if scenario == "recovered":
        get.side_effect = [failure, ok]
    post = Mock(return_value=Mock(status_code=200, json=lambda: {"taskId": "fixture-task"}))
    if scenario == "timeout":
        post.side_effect = requests.Timeout
    monkeypatch.setattr(requests, "post", post)
    monkeypatch.setattr(requests, "get", get)
    resolve = Mock(return_value=None if scenario == "no_binding" else source)
    assert process_todo_write(conn, "T", "I", cipher, resolve, admitted=False, pilot_actor="A") is None
    assert process_todo_write(conn, "T", "I", cipher, resolve, admitted=True, pilot_actor="B") is None
    resolve.assert_not_called()
    task = process_todo_write(conn, "T", "I", cipher, resolve, admitted=True, pilot_actor="A")
    assert task is not None
    if scenario in ("recovered", "exhausted"):
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == ("QUEUED",)
        assert conn.execute("SELECT available_at>clock_timestamp(),lease_token FROM jobs").fetchone() == (True, None)
        assert process_todo_write(conn, "T", "I", cipher, resolve, admitted=True, pilot_actor="A") is None
    for _ in range(3):
        conn.execute("UPDATE jobs SET available_at=clock_timestamp()")
        process_todo_write(conn, "T", "I", cipher, resolve, admitted=True, pilot_actor="A")
    expected = {"recovered": "SUCCEEDED", "no_binding": "FAILED"}.get(scenario, "UNKNOWN")
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == (expected,)
    assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
    assert post.call_count == int(scenario not in ("lost_worker", "no_binding"))
    assert get.call_count == {"recovered": 2, "exhausted": 3}.get(scenario, 0)
    template = "todo_verified_v1" if expected == "SUCCEEDED" else f"todo_{expected.lower()}_v1"
    assert conn.execute("SELECT template,destination_ref FROM reply_outbox").fetchall() == [(template, "A")]
    sender = Mock()
    sender.update_confirmation_card.return_value = card_update
    sender.send_todo_verified.return_value = ("ACCEPTED", "fixture-todo-outcome")
    sender.send_todo_outcome.return_value = ("ACCEPTED", "fixture-todo-outcome")
    if scenario == "lost_worker":
        conn.execute("UPDATE reply_outbox SET destination_ref='B'")
        assert deliver_one(conn, "T", "I", sender)
        assert sender.mock_calls == []
        return

    if card_update == "EXPIRED_GRANT":
        conn.execute("UPDATE personal_grants SET expires_at=clock_timestamp() WHERE actor_ref='A'")
        assert deliver_one(conn, "T", "I", sender, card_callback=card_settings)
        sender.update_confirmation_card.assert_not_called()
        sender.send_todo_verified.assert_called_once_with("A")
        return

    assert deliver_one(conn, "T", "I", sender, card_callback=card_settings)
    assert not deliver_one(conn, "T", "I", sender, card_callback=card_settings)
    if card_settings is None:
        sender.update_confirmation_card.assert_not_called()
    else:
        sender.update_confirmation_card.assert_called_once()
        update = sender.update_confirmation_card.call_args.kwargs
        assert update["card_biz_id"] == str(offer.operation_id)
        contents = update["card_data"]["contents"]
        expected_text = TODO_VERIFIED_REPLY if expected == "SUCCEEDED" else TODO_OUTCOME_REPLIES[template]
        assert expected_text in contents[0]["text"]
        assert len(contents) == 1

    if card_update in ("ACCEPTED", "UNKNOWN"):
        sender.send_todo_outcome.assert_not_called()
        sender.send_todo_verified.assert_not_called()
        delivery_result = (card_update, None)
    else:
        if expected == "SUCCEEDED":
            sender.send_todo_verified.assert_called_once_with("A")
        else:
            sender.send_todo_outcome.assert_called_once_with("A", template)
        delivery_result = ("ACCEPTED", "fixture-todo-outcome")
    assert conn.execute("SELECT delivery_status, process_query_key FROM reply_outbox").fetchone() == delivery_result


def test_todo_private_confirmation_is_scoped_to_employee_conversation_and_command(conn, database):
    from base64 import b64encode
    from types import SimpleNamespace
    from unittest.mock import Mock, patch

    from eureka.apps.bot import InboxHandler
    from eureka.apps.write_pilot import WritePilot
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding
    from eureka.tasks.delivery import deliver_one
    from eureka.tools.gateway import run_todo_pilot

    actor, _, _ = _stage_write(conn)
    oauth_cipher = CredentialCipher(b64encode(bytes(32)).decode())
    todo_cipher = CredentialCipher(b64encode(b"T" * 32).decode())
    pilot = WritePilot(actor.actor, todo_cipher)
    binding = StreamBinding("T", "I", "bot")
    oauth = SimpleNamespace(binding=binding, cipher=oauth_cipher, client_id="app", client_secret="synthetic")
    handler = InboxHandler(binding, database, authorization_enabled=True, todo_pilot=pilot, calendar_pilot=pilot)
    event = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                 senderId="sender", chatbotUserId="bot-user", senderStaffId="A", msgId="todo-proposal",
                 conversationId="private", msgtype="text", text={"content": "/propose-todo synthetic marker"})
    assert handler.persist(BOT_TOPIC, dict(event, conversationType="2", isInAtList=True)) is None
    task = handler.persist(BOT_TOPIC, event)
    assert handler.persist(BOT_TOPIC, event) == task
    sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.todo_requests").fetchone()
    assert b"synthetic marker" not in sealed
    with patch("eureka.tools.gateway.resolve_employee_union_id", return_value="fixture-user") as resolve:
        assert run_todo_pilot(conn, oauth, pilot) == task
        resolve.assert_called_once_with(actor, "app", "synthetic", "fixture-write-token")
    assert conn.execute("SELECT count(*) FROM eureka_secrets.todo_requests").fetchone() == (0,)
    sender = Mock()
    sender.send_todo_confirmation.return_value = ("ACCEPTED", "fixture-receipt")
    assert not deliver_one(conn, "T", "I", sender, todo_confirmation_cipher=todo_cipher, todo_pilot_actor="B")
    assert deliver_one(conn, "T", "I", sender, todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A")
    recipient, preview = sender.send_todo_confirmation.call_args.args
    assert recipient == "A" and "synthetic marker" in preview
    command, = [line for line in preview.splitlines() if line.startswith("/confirm-todo ")]
    confirmation = dict(event, msgId="todo-approval", text={"content": command})
    assert handler.persist(BOT_TOPIC, dict(confirmation, senderStaffId="B")) is None
    assert handler.persist(BOT_TOPIC, dict(confirmation, conversationId="other")) is None
    assert handler.persist(BOT_TOPIC, dict(confirmation, text={"content": command.replace(
        "/confirm-todo ", "/confirm-calendar ", 1,
    )})) is None
    assert handler.persist(BOT_TOPIC, confirmation) == task
    assert handler.persist(BOT_TOPIC, confirmation) is None
    assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (task,)).fetchone() == (1,)


def _todo_worker_at_fault(database, checkpoint, signals, actor, credential_ref):
    import signal
    from base64 import b64encode
    from unittest.mock import Mock, patch

    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.todo import OwnTodoSource
    from eureka.tasks.todo_jobs import process_todo_write

    def provider_post(*args, **kwargs):
        signals.send("post")
        if checkpoint == "post":
            signal.pause()
        return Mock(status_code=200, json=lambda: {"taskId": "fixture-fault-task"})

    def provider_get(*args, **kwargs):
        signals.send("get")
        signal.pause()
        raise AssertionError("fault worker should have been terminated during readback")

    source = OwnTodoSource(actor, "fixture-user", "fixture-write-token", lambda: True, credential_ref)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    with psycopg.connect(database, autocommit=True) as session, patch("requests.post", provider_post), \
            patch("requests.get", provider_get):
        process_todo_write(session, *actor.scope[:2], cipher, lambda _: source,
                           admitted=True, pilot_actor=actor.actor)


@pytest.mark.parametrize("checkpoint", ["post", "get"])
def test_killed_todo_worker_never_dispatches_a_second_create(conn, database, checkpoint):
    import multiprocessing
    import os
    import signal
    from base64 import b64encode
    from unittest.mock import Mock, patch

    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.todo import COMMAND, OwnTodoSource, personal_todo_plan
    from eureka.tasks.todo_jobs import process_todo_write
    from eureka.tasks.write_operations import confirm_write

    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture-user", "fixture-write-token", lambda: True)
    plan = personal_todo_plan(source, "synthetic fault case")
    _, _, offer = _stage_write(conn, plan, command=COMMAND)
    credential_ref, = conn.execute("SELECT credential_ref FROM personal_grants").fetchone()
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)

    spawn = multiprocessing.get_context("spawn")
    reader, writer = spawn.Pipe(duplex=False)
    worker = spawn.Process(target=_todo_worker_at_fault, args=(database, checkpoint, writer, actor, credential_ref))
    worker.start()
    writer.close()
    try:
        for operation in (("post",) if checkpoint == "post" else ("post", "get")):
            assert reader.poll(10), f"worker did not reach {operation}"
            assert reader.recv() == operation
        assert conn.execute("SELECT status, readback_attempts FROM write_operations").fetchone() == (
            ("DISPATCHED", 0) if checkpoint == "post" else ("VERIFYING", 1)
        )
    finally:
        if worker.is_alive():
            worker.kill()
        worker.join(timeout=5)
        reader.close()
    if os.name == "nt":
        assert worker.exitcode == -signal.SIGTERM  # multiprocessing uses TerminateProcess
    else:
        assert worker.exitcode == -signal.SIGKILL

    # Advance only the fixture lease, so PostgreSQL issues a new lease to the next worker.
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp()")
    fixture = {"id": "fixture-fault-task", "subject": "synthetic fault case", "creatorId": "fixture-user",
               "executorIds": ["fixture-user"], "participantIds": [], "done": False}
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    source = replace(source, credential_ref=credential_ref)
    with psycopg.connect(database, autocommit=True) as replacement, patch("requests.post") as post, \
            patch("requests.get", return_value=Mock(status_code=200, json=lambda: fixture)) as get:
        task = process_todo_write(replacement, *actor.scope[:2], cipher, lambda _: source,
                                  admitted=True, pilot_actor=actor.actor)
        assert task is not None
        assert process_todo_write(replacement, *actor.scope[:2], cipher, lambda _: source,
                                  admitted=True, pilot_actor=actor.actor) is None
        post.assert_not_called()
        assert get.call_count == int(checkpoint == "get")
    outcome = ("UNKNOWN", "todo_unknown_v1") if checkpoint == "post" else ("SUCCEEDED", "todo_verified_v1")
    assert conn.execute("""
        SELECT t.status,o.template FROM tasks t JOIN reply_outbox o USING (tenant_id,installation_id,task_id)
        WHERE t.task_id=%s
    """, (task,)).fetchall() == [outcome]


def test_postgres_backup_restore_preserves_ledger_and_quarantines_pending_work(conn, database, tmp_path):
    import subprocess
    from base64 import b64encode
    from pathlib import Path

    import pgserver
    import sys
    from psycopg import sql
    from psycopg.conninfo import make_conninfo

    from eureka.apps.grant_runtime import grant_runtime
    from eureka.identity.installations import is_active_installation
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.todo import COMMAND
    from eureka.tasks.leases import claim, finish_with_reply
    from eureka.tasks.write_operations import confirm_write, offer_write, record_write_receipt, reserve_write

    actor, plan, offer = _stage_write(conn, command=COMMAND)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    credential_ref, = conn.execute("SELECT credential_ref FROM personal_grants").fetchone()
    with conn.transaction():
        assert confirm_write(conn, actor, "private", plan, offer)
        lease = claim(conn, "T", "I", command=COMMAND)
    assert reserve_write(conn, lease, plan) == offer.operation_id
    with conn.transaction():
        assert record_write_receipt(conn, lease, offer.operation_id, None)
        finish_with_reply(conn, lease, status="UNKNOWN", template="todo_unknown_v1")
    pending = receive(conn, replace(EVENT, event_key="restored-confirmed", conversation_kind="private", command=COMMAND))
    with conn.transaction():
        queued = claim(conn, "T", "I", command=COMMAND)
        proposal = offer_write(conn, queued, plan, credential_ref, cipher)
        assert confirm_write(conn, actor, "private", plan, proposal)

    bin_dir = next(Path(pgserver.__file__).parent.rglob("pg_dump.exe" if sys.platform == "win32" else "pg_dump")).parent
    archive = tmp_path / "synthetic-eureka.dump"
    subprocess.run([bin_dir / "pg_dump", "--dbname", database, "--format=custom", "--file", archive],
                   check=True, capture_output=True, timeout=20)
    clone = "eureka_restore_fixture"
    role = "eureka_restore_fixture_runtime"
    clone_dsn = make_conninfo(database, dbname=clone)
    conn.execute(sql.SQL("CREATE ROLE {} LOGIN").format(sql.Identifier(role)))
    conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(clone)))
    try:
        subprocess.run([bin_dir / "pg_restore", "--dbname", clone_dsn, "--no-owner", "--no-privileges",
                        "--exit-on-error", archive], check=True, capture_output=True, timeout=20)
        with psycopg.connect(clone_dsn, autocommit=True) as restored:
            assert restored.execute("SELECT version_num FROM alembic_version").fetchone() == conn.execute(
                "SELECT version_num FROM alembic_version"
            ).fetchone()
            assert restored.execute("SELECT status FROM write_operations WHERE operation_id=%s",
                                    (offer.operation_id,)).fetchone() == ("UNKNOWN",)
            assert restored.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (lease.task_id,)).fetchone() == (
                "todo_unknown_v1",
            )
            assert restored.execute("SELECT status FROM tasks WHERE task_id=%s", (pending,)).fetchone() == ("QUEUED",)
            # A snapshot can predate real provider effects. Keep restored workers fenced until reconciliation.
            restored.execute("UPDATE installations SET active=false")
            grant_runtime(restored, role)
        with psycopg.connect(make_conninfo(clone_dsn, user=role)) as runtime:
            assert not is_active_installation(runtime, "T", "I")
            assert claim(runtime, "T", "I", command=COMMAND) is None
            with pytest.raises(psycopg.errors.InsufficientPrivilege), runtime.transaction():
                runtime.execute("UPDATE installations SET active=true")
        assert is_active_installation(conn, "T", "I")
    finally:
        conn.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(clone)))
        conn.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


@pytest.mark.parametrize("scenario", ["not_admitted", "other_actor", "revoked", "stale_grant", "cross_workspace", "bounded"])
def test_document_gateway_binds_delegated_employee_scope_and_provider_budget(conn, monkeypatch, scenario):
    from base64 import b64encode
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.identity.authorization import Principal, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tools.gateway import search_document_pilot

    actor, _, _ = _stage_write(conn)
    expected_ref, = conn.execute("SELECT credential_ref FROM personal_grants").fetchone()
    if scenario == "stale_grant":
        expected_ref = uuid4()
    if scenario == "revoked":
        revoke(conn, actor)
    who = Principal("T", "I", "B") if scenario == "other_actor" else actor
    oauth = SimpleNamespace(binding=StreamBinding("T", "I", "bot"), client_id="synthetic-app",
                            client_secret="synthetic-secret", cipher=CredentialCipher(b64encode(bytes(32)).decode()))
    resolve = Mock(return_value="synthetic-union")
    monkeypatch.setattr("eureka.tools.gateway.resolve_employee_union_id", resolve)
    found_workspace = "other-workspace" if scenario == "cross_workspace" else "fixture-workspace"

    def provider_get(url, *, params, headers, allow_redirects, timeout):
        assert headers == {"x-acs-dingtalk-access-token": "fixture-write-token"}
        assert timeout == (3, 8) and allow_redirects is False
        if url.endswith("/v1.0/doc/docs"):
            assert params == {"keyword": "pilot fixture", "maxResults": 20,
                              "operatorId": "synthetic-union", "workspaceId": "fixture-workspace"}
            return Mock(status_code=200, json=lambda: {
                "docs": [{"nodeBO": {"nodeId": f"fixture-{i}", "originName": f"Synthetic document {i}"},
                          "workspaceBO": {"workspaceId": found_workspace}} for i in range(5)],
                "hasMore": False,
            })
        assert params == {"operatorId": "synthetic-union", "withPermissionRole": "true"}
        node_id = url.rsplit("/", 1)[-1]
        return Mock(status_code=200, json=lambda: {
            "node": {"nodeId": node_id, "workspaceId": "fixture-workspace", "permissionRole": "READER"},
        })

    get = Mock(side_effect=provider_get)
    monkeypatch.setattr("requests.get", get)
    result = search_document_pilot(conn, oauth, who, "pilot fixture", admitted=scenario != "not_admitted",
                                   pilot_actor=frozenset({"A", "C"}), workspace="fixture-workspace",
                                   expected_ref=expected_ref)
    if scenario in ("not_admitted", "other_actor", "revoked", "stale_grant"):
        assert result.status == "denied" and result.items == ()
        resolve.assert_not_called()
        get.assert_not_called()
    elif scenario == "cross_workspace":
        assert result.status == "unavailable" and result.items == ()
        get.assert_called_once()
    else:
        resolve.assert_called_once_with(actor, "synthetic-app", "synthetic-secret", "fixture-write-token")
        assert result.status == "partial"
        assert [item.resource_ref for item in result.items] == [f"fixture-{i}" for i in range(4)]
        assert get.call_count == 5


@pytest.mark.parametrize(("scenario", "model_route"), [
    (scenario, model_route)
    for scenario in ("ok", "second_employee", "acl_changed", "revoked", "different_workspace", "wrong_destination",
                     "no_grant")
    for model_route in (False, True)
] + [("restart", True), ("restart_acl_changed", True), ("unknown_search", True)])
def test_document_pilot_uses_private_encrypted_outbox_and_fences_delivery(conn, database, monkeypatch, scenario, model_route):
    from base64 import b64encode
    from dataclasses import replace
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.agent.planner import ChatPlanner
    from eureka.apps.bot import InboxHandler
    from eureka.apps.document_pilot import DocumentPilot
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.document_jobs import process_document_search
    from eureka.tasks.model_query import process_model_query
    from eureka.workplace.retrieval import Evidence, SearchResult, SearchScope

    actor, _, _ = _stage_write(conn)
    oauth_cipher = CredentialCipher(b64encode(bytes(32)).decode())
    roster = frozenset({"A", "B"}) if scenario in {"second_employee", "wrong_destination"} else "A"
    pilot = DocumentPilot(roster, "fixture-workspace", CredentialCipher(b64encode(b"P" * 32).decode()))
    if scenario == "second_employee":
        actor = Principal("T", "I", "B")
        auth_task = receive(conn, InboundEvent("T", "I", "doc-grant-b", "B", "private", "private", "authorize"))
        redirect = "https://test.invalid/callback"
        state = begin_authorization(conn, actor, auth_task, redirect)
        ref = uuid4()
        complete_authorization(conn, actor, state, redirect, ref, datetime.now(timezone.utc) + timedelta(minutes=10),
                               sealed_token=oauth_cipher.seal(actor, ref, "fixture-doc-b"))
    binding = StreamBinding("T", "I", "bot")
    oauth = SimpleNamespace(binding=binding, cipher=oauth_cipher, client_id="fixture", client_secret="fixture")
    handler = InboxHandler(binding, database, authorization_enabled=True, document_pilot=pilot,
                           profile_enabled=model_route, model_cipher=pilot.cipher if model_route else None)
    callback = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                    senderId="sender", chatbotUserId="bot-user", senderStaffId=actor.actor, msgId="doc-query",
                    conversationId="private", msgtype="text", text={"content": "/find-doc synthetic keyword"})
    if not model_route:
        assert handler.persist(BOT_TOPIC, dict(callback, senderStaffId="C")) is None
    else:
        callback["text"]["content"] = "帮我找知识库里关于 synthetic keyword 的文档"
    if model_route:
        with pytest.raises(ValueError, match="unhandled command"):
            handler.persist(BOT_TOPIC, dict(callback, conversationType="2", isInAtList=True))
    else:
        assert handler.persist(BOT_TOPIC, dict(callback, conversationType="2", isInAtList=True)) is None
    task = handler.persist(BOT_TOPIC, callback)
    assert handler.persist(BOT_TOPIC, callback) == task
    if not model_route:
        row = conn.execute("SELECT reply,ciphertext FROM eureka_secrets.document_payloads").fetchone()
        assert row[0] is False and b"synthetic keyword" not in row[1]
    if scenario == "no_grant":
        revoke(conn, actor)
    item = Evidence(SearchScope("T", "I", "document", pilot.workspace), "node-a", title="Synthetic document")
    query = Mock(return_value=SearchResult("partial", (item,)))
    monkeypatch.setattr("eureka.tasks.document_jobs.search_document_pilot", query)
    if model_route:
        monkeypatch.setattr("eureka.tasks.document_content.search_document_pilot", query)

        def select(_url, *, json, **_kwargs):
            assert "search_workspace_documents" in {tool["function"]["name"] for tool in json["tools"]}
            return streamed(Mock(status_code=200, json=lambda: {"choices": [{
                "finish_reason": "tool_calls", "message": {"tool_calls": [{
                    "type": "function", "function": {"name": "search_workspace_documents",
                                                     "arguments": '{"keyword":"synthetic keyword"}'},
                }]},
            }]}))

        model = Mock(side_effect=select)
        monkeypatch.setattr("requests.post", model)
        planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture")

        def run(worker):
            return process_model_query(worker, "T", "I", oauth_cipher, planner, pilot.cipher,
                                       oauth=oauth, document_pilot=pilot)

        if scenario in {"restart", "restart_acl_changed", "unknown_search"}:
            error = RuntimeError("synthetic worker interruption")
            with monkeypatch.context() as interrupted:
                if scenario == "unknown_search":
                    interrupted.setattr(query, "side_effect", error)
                else:
                    interrupted.setattr("eureka.tasks.model_query.stage_document_reply", Mock(side_effect=error))
                with pytest.raises(RuntimeError, match="synthetic worker interruption"):
                    run(conn)
            started, sealed = conn.execute("""
                SELECT observation_started, observation_ciphertext
                FROM eureka_secrets.agent_model_steps WHERE task_id=%s
            """, (task,)).fetchone()
            assert started
            if scenario == "unknown_search":
                assert sealed is None
            else:
                assert sealed and b"Synthetic document" not in sealed and b"node-a" not in sealed
            query.side_effect = AssertionError("worker must not repeat a dispatched document search")
            conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task,))
            with psycopg.connect(database, autocommit=True) as resumed:
                assert run(resumed) == task
        else:
            assert run(conn) == task
        if scenario == "no_grant":
            query.assert_not_called()
            assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (
                "profile_denied_v1",
            )
            return
        model.assert_called_once()
    else:
        assert process_document_search(conn, oauth, pilot) == task
    if scenario == "no_grant":
        query.assert_not_called()
    else:
        query.assert_called_once_with(conn, oauth, actor, "synthetic keyword", admitted=True,
                                      pilot_actor=roster, workspace="fixture-workspace",
                                      expected_ref=conn.execute(
                                          "SELECT credential_ref FROM personal_grants WHERE actor_ref=%s", (actor.actor,),
                                      ).fetchone()[0])
    row = conn.execute("SELECT reply,ciphertext FROM eureka_secrets.document_payloads").fetchone()
    assert row[0] is True and b"Synthetic document" not in row[1]
    if scenario == "revoked":
        revoke(conn, actor)
    if scenario == "different_workspace":
        pilot = replace(pilot, workspace="other")
    if scenario == "wrong_destination":
        conn.execute("UPDATE reply_outbox SET destination_ref='B'")
    node = {"nodeId": "node-a", "workspaceId": pilot.workspace,
            "permissionRole": "NONE" if scenario in {"acl_changed", "restart_acl_changed"} else "READER"}
    monkeypatch.setattr("eureka.tools.gateway.resolve_employee_union_id", Mock(return_value="fixture-union"))
    http = Mock(return_value=Mock(status_code=200, json=lambda: {"node": node}))
    monkeypatch.setattr("requests.get", http)
    sender = Mock()
    sender.send_document_reply.return_value = ("ACCEPTED", "fixture-receipt")
    assert not deliver_one(conn, "T", "I", sender)
    assert deliver_one(conn, "T", "I", sender, document_pilot=pilot, oauth=oauth)
    assert not deliver_one(conn, "T", "I", sender, document_pilot=pilot)
    if scenario in {"ok", "second_employee", "acl_changed", "no_grant", "restart", "restart_acl_changed",
                    "unknown_search"}:
        sender.send_document_reply.assert_called_once()
        recipient, message = sender.send_document_reply.call_args.args
        assert recipient == actor.actor
        assert ("Synthetic document" in message) == (scenario in {"ok", "second_employee", "restart"})
        assert ("部分结果" in message) == (scenario in {"ok", "second_employee", "restart"})
        if scenario == "second_employee":
            assert http.call_args.kwargs["headers"]["x-acs-dingtalk-access-token"] == "fixture-doc-b"
        assert ("暂时无法完成" in message) == (scenario in {"acl_changed", "restart_acl_changed", "unknown_search"})
        assert ("缺少有效的个人授权" in message) == (scenario == "no_grant")
        if scenario == "unknown_search":
            http.assert_not_called()
    else:
        sender.send_document_reply.assert_not_called()


@pytest.mark.parametrize("case", [
    "accepted", "late", "other_chat", "moved_workspace", "acl_changed",
    "content", "content_wrong_node", "content_acl_changed", "content_unconfigured",
    "named_unique", "named_ambiguous", "named_partial", "named_restart", "model_search_then_summary",
])
def test_document_ordinal_uses_delivered_order_and_rechecks_selected_node(conn, database, monkeypatch, case):
    from base64 import b64encode
    from types import SimpleNamespace
    from unittest.mock import Mock

    from eureka.agent.planner import ChatPlanner
    from eureka.apps.document_pilot import DocumentPilot
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.dws_mcp import DEFAULT_ADMISSION_URL, DEFAULT_CONTACT_MCP_URL, DwsMcpSettings
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.document_jobs import process_document_search
    from eureka.tasks import model_query as profile_check
    from eureka.workplace.retrieval import Evidence, SearchResult, SearchScope

    actor, _, _ = _stage_write(conn)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    pilot = DocumentPilot("A", "fixture-workspace", cipher)
    oauth = SimpleNamespace(binding=StreamBinding("T", "I", "bot"), cipher=cipher,
                            client_id="fixture", client_secret="fixture")
    scope = SearchScope("T", "I", "document", pilot.workspace)
    search = Mock(return_value=SearchResult("ok", (
        Evidence(scope, "denied-node", title="Denied doc"),
        Evidence(scope, "visible-node", title="Visible doc"),
        Evidence(scope, "extra-node", title="Extra doc"),
    )))
    monkeypatch.setattr("eureka.tasks.document_jobs.search_document_pilot", search)
    monkeypatch.setattr("eureka.tools.gateway.resolve_employee_union_id", Mock(return_value="fixture-union"))
    document_url = "https://mcp-gw.dingtalk.com/server/fixture-doc"
    model_search = case == "model_search_then_summary"
    named_case = case.startswith("named")
    content_case = case.startswith("content") or named_case or model_search
    named_items = (Evidence(scope, "visible-node", title="Visible doc"),)
    if case == "named_ambiguous":
        named_items += (Evidence(scope, "extra-node", title="Extra doc"),)
    named_search = Mock(return_value=SearchResult("partial" if case == "named_partial" else "ok", named_items))
    monkeypatch.setattr("eureka.tasks.document_content.search_document_pilot", search if model_search else named_search)
    settings = DwsMcpSettings(oauth.binding, frozenset({"A"}),
                              document_url=document_url if content_case and case != "content_unconfigured" else None)
    content_calls = []
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture")

    def dws_post(url, *, json, **kwargs):
        from json import dumps

        if model_search and url == "https://model.invalid/v1/chat/completions":
            proposal = {"type": "function", "function": {
                "name": "search_workspace_documents", "arguments": '{"keyword":"synthetic"}',
            }}
            return streamed(Mock(status_code=200, json=lambda: {"choices": [{
                "finish_reason": "tool_calls", "message": {"tool_calls": [proposal]},
            }]}))
        assert kwargs["headers"]["x-user-access-token"] == "fixture-write-token"
        args = json["params"]
        if url == DEFAULT_CONTACT_MCP_URL:
            assert args["name"] == "get_current_user_profile"
            data = {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]}
        else:
            assert url == document_url
            assert args == {"name": "get_document_content", "arguments": {"nodeId": "visible-node", "format": "markdown"}}
            content_calls.append(args)
            data = {
                "nodeId": "unexpected-node" if case == "content_wrong_node" else "visible-node",
                "markdown": "# 测试计划\n确认周三发布。\n\n```\n不显示的示例\n```\nhttps://example.invalid/tracker",
            }
        envelope = {"jsonrpc": "2.0", "id": json["id"], "result": {
            "content": [{"type": "text", "text": dumps(data)}],
        }}
        return streamed(Mock(status_code=200, json=lambda: envelope))

    dws_http = Mock(side_effect=dws_post)
    monkeypatch.setattr("requests.post", dws_http)
    lookups = []
    denied = {"denied-node"}

    def read_node(url, **_kwargs):
        if url == DEFAULT_ADMISSION_URL:
            return streamed(Mock(status_code=200, json=lambda: {"success": True, "result": {"cliAuthEnabled": True}}))
        ref = url.rsplit("/", 1)[1]
        lookups.append(ref)
        node = {"nodeId": ref, "workspaceId": "fixture-workspace",
                "permissionRole": "NONE" if ref in denied else "READER"}
        return Mock(status_code=200, json=lambda: {"node": node})

    monkeypatch.setattr("requests.get", read_node)
    if model_search:
        initial = receive(
            conn, InboundEvent("T", "I", "initial-doc", actor.actor, "private", "private", "model_query"),
            question="帮我找 synthetic 文档", cipher=cipher,
        )
        assert profile_check.process_model_query(conn, "T", "I", cipher, planner, cipher, oauth=oauth,
                                                 document_pilot=pilot, dws_mcp=settings) == initial
    else:
        initial = receive(
            conn, InboundEvent("T", "I", "initial-doc", actor.actor, "private", "private", "document_search"),
            document_query="synthetic", document_workspace=pilot.workspace, cipher=pilot.cipher,
        )
        assert process_document_search(conn, oauth, pilot) == initial
    sender = Mock()
    sender.send_document_reply.return_value = ("ACCEPTED", None)
    if case != "late":
        assert deliver_one(conn, "T", "I", sender, document_pilot=pilot, oauth=oauth)
        assert "〔1〕Visible doc" in sender.send_document_reply.call_args.args[1]
        assert "〔2〕Extra doc" in sender.send_document_reply.call_args.args[1]
        if model_search:
            assert "总结第一份" in sender.send_document_reply.call_args.args[1]
        sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.document_context WHERE task_id=%s",
                               (initial,)).fetchone()
        assert b"visible-node" not in sealed and b"Visible doc" not in sealed

    target_chat = "other" if case == "other_chat" else "private"
    question = "总结第一份" if content_case else "第一份"
    if named_case:
        question = "总结《Visible doc》"
    selection = receive(
        conn, InboundEvent("T", "I", "select-doc", actor.actor, target_chat, "private", "model_query"),
        question=question, cipher=cipher,
    )
    if case == "late":
        assert deliver_one(conn, "T", "I", sender, document_pilot=pilot, oauth=oauth)
    if case == "moved_workspace":
        pilot = replace(pilot, workspace="reconfigured-workspace")
    if case == "acl_changed":
        denied.add("visible-node")
    lookups.clear()
    def run(worker):
        return profile_check.process_model_query(worker, "T", "I", cipher, planner, cipher,
                                                 oauth=oauth, document_pilot=pilot, dws_mcp=settings)

    if case == "named_restart":
        with monkeypatch.context() as interrupted:
            interrupted.setattr(profile_check, "stage_document_reply", Mock(side_effect=RuntimeError("synthetic restart")))
            with pytest.raises(RuntimeError, match="synthetic restart"):
                run(conn)
        steps = conn.execute("""
            SELECT step_no, observation_ciphertext IS NOT NULL FROM eureka_secrets.agent_model_steps
            WHERE task_id=%s ORDER BY step_no
        """, (selection,)).fetchall()
        assert steps == [(1, True), (2, True)]
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (selection,))
    with psycopg.connect(database, autocommit=True) as replacement:
        assert run(replacement) == selection
    if case == "content_acl_changed":
        denied.add("visible-node")
    if case == "content":
        sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.document_payloads WHERE task_id=%s",
                               (selection,)).fetchone()
        assert "确认周三发布".encode() not in sealed
    assert deliver_one(conn, "T", "I", sender, document_pilot=pilot, oauth=oauth)
    message = sender.send_document_reply.call_args.args[1]
    assert ("Visible doc" in message) == (case in {"accepted", "content"} or named_case or model_search)
    assert ("Extra doc" in message) == (case == "named_ambiguous")
    assert "Denied doc" not in message
    if case in {"accepted", "acl_changed"}:
        assert lookups == ["visible-node"]
    elif named_case:
        read_body = case in {"named_unique", "named_restart"}
        assert ("文档要点（原文摘录）" in message) == read_body
        assert ("请按编号选择文档" in message) == (case == "named_ambiguous")
        assert ("部分结果" in message) == (case == "named_partial")
        assert len(content_calls) == int(read_body)
        assert len(lookups) == (2 if case == "named_ambiguous" or read_body else 1)
        named_search.assert_called_once()
    elif content_case:
        assert ("文档要点（原文摘录）" in message) == (case == "content" or model_search)
        assert ("确认周三发布" in message) == (case == "content" or model_search)
        assert "example.invalid" not in message and "不显示的示例" not in message
        expected_reads = {"content": 2, "content_acl_changed": 2, "content_wrong_node": 1,
                          "content_unconfigured": 0, "model_search_then_summary": 2}
        assert lookups == ["visible-node"] * expected_reads[case]
        assert len(content_calls) == int(case != "content_unconfigured")
        if model_search:
            assert sum(call.args[0] == "https://model.invalid/v1/chat/completions" for call in dws_http.call_args_list) == 1
    else:
        assert lookups == [] and "请在此单聊重新搜索" in message
    if not content_case:
        dws_http.assert_not_called()
    search.assert_called_once()


@pytest.mark.parametrize("case", ["allowed", "node_access_removed", "other_chat", "todo_disabled"])
def test_document_todo_uses_delivered_number_and_requires_confirmation(conn, monkeypatch, case):
    from base64 import b64encode
    from types import SimpleNamespace
    from unittest.mock import Mock

    from eureka.agent.planner import ChatPlanner
    from eureka.apps.document_pilot import DocumentPilot
    from eureka.apps.write_pilot import WritePilot
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.integrations.dingtalk.todo import OwnTodoSource
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.document_jobs import process_document_search
    from eureka.tasks.model_query import process_model_query
    from eureka.tasks.todo_jobs import process_todo_write
    from eureka.workplace.retrieval import Evidence, SearchResult, SearchScope

    actor, _, _ = _stage_write(conn)
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    document_pilot = DocumentPilot("A", "fixture-workspace", cipher)
    todo_pilot = WritePilot("A", cipher) if case != "todo_disabled" else None
    oauth = SimpleNamespace(binding=StreamBinding("T", "I", "bot"), cipher=cipher,
                            client_id="fixture", client_secret="fixture")
    scope = SearchScope("T", "I", "document", document_pilot.workspace)
    hits = (Evidence(scope, "filtered-node", title="未显示的文档"),
            Evidence(scope, "target-node", title="压测计划"), Evidence(scope, "other-node", title="其他文档"))
    monkeypatch.setattr("eureka.tasks.document_jobs.search_document_pilot", Mock(return_value=SearchResult("ok", hits)))
    monkeypatch.setattr("eureka.tools.gateway.resolve_employee_union_id", Mock(return_value="union-a"))
    visible_refs = {"target-node", "other-node"}

    def read_node(url, **_kwargs):
        ref = url.rsplit("/", 1)[1]
        return Mock(status_code=200, json=lambda: {"node": {
            "nodeId": ref, "workspaceId": document_pilot.workspace,
            "permissionRole": "READER" if ref in visible_refs else "NONE",
        }})

    http = Mock(side_effect=read_node)
    monkeypatch.setattr("requests.get", http)
    unexpected_post = Mock(side_effect=AssertionError("no model or write call expected before confirmation"))
    monkeypatch.setattr("requests.post", unexpected_post)
    initial = receive(conn, InboundEvent("T", "I", "doc-initial", "A", "private", "private", "document_search"),
                      document_query="压测", document_workspace=document_pilot.workspace, cipher=cipher)
    assert process_document_search(conn, oauth, document_pilot) == initial
    sender = Mock()
    sender.send_document_reply.return_value = "ACCEPTED", None
    sender.send_calendar_read_result.return_value = "ACCEPTED", None
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, document_pilot=document_pilot)
    assert "〔1〕压测计划" in sender.send_document_reply.call_args.args[1]
    http.reset_mock()

    if case == "node_access_removed":
        visible_refs.remove("target-node")
    chat = "other" if case == "other_chat" else "private"
    parent = receive(conn, InboundEvent("T", "I", "doc-todo", "A", chat, "private", "model_query"),
                     question="把第一份文档加入我的待办", cipher=cipher)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture")
    assert process_model_query(conn, "T", "I", cipher, planner, cipher, oauth=oauth, document_pilot=document_pilot,
                               todo_pilot=todo_pilot) == parent
    children = conn.execute("SELECT task_id FROM eureka_secrets.todo_requests").fetchall()
    expected_calls = 1 if case in {"allowed", "node_access_removed"} else 0
    assert http.call_count == expected_calls
    if expected_calls:
        assert http.call_args.args[0].endswith("/target-node")
    if case != "allowed":
        assert children == []
        assert deliver_one(conn, "T", "I", sender, oauth=oauth)
        reply = sender.send_calendar_read_result.call_args.args[1]
        assert "压测计划" not in reply
        assert {"node_access_removed": "未能确认", "other_chat": "重新搜索",
                "todo_disabled": "待办创建权限"}[case] in reply
    else:
        [(child,)] = children
        ref, token = cipher.active_credential(conn, actor)
        source = OwnTodoSource(actor, "union-a", token, lambda: True, ref)
        assert process_todo_write(conn, "T", "I", cipher, lambda *_args, **_kw: source,
                                  admitted=True, pilot_actor="A") == child
        assert conn.execute("SELECT status FROM write_operations WHERE task_id=%s", (child,)).fetchone() == ("WAITING",)
        sender.send_todo_confirmation.return_value = "ACCEPTED", None
        assert deliver_one(conn, "T", "I", sender, todo_confirmation_cipher=cipher, todo_pilot_actor="A")
        preview = str(sender.send_todo_confirmation.call_args)
        assert "跟进文档：压测计划" in preview and "target-node" in preview and "filtered-node" not in preview
    unexpected_post.assert_not_called()


@pytest.mark.parametrize("tamper_destination", [False, True])
def test_private_stream_revokes_only_requester_and_binds_reply(conn, database, monkeypatch, tamper_destination):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.apps.grant_runtime import grant_runtime
    from eureka.identity import authorization
    from eureka.identity.authorization import (
        Principal, begin_authorization, complete_authorization, pending_principal, process_revocation,
    )
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.delivery import deliver_one

    conn.execute("""
        DO $$ BEGIN
            CREATE ROLE fixture_revoke_runtime LOGIN;
        EXCEPTION WHEN duplicate_object THEN NULL;
        END $$
    """)
    grant_runtime(conn, "fixture_revoke_runtime")
    a, b = Principal("T", "I", "A"), Principal("T", "I", "B")
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    uri = "https://test.invalid/callback"
    expiry = datetime.now(timezone.utc) + timedelta(hours=1)
    refs = {}
    for actor in (a, b):
        original = receive(conn, replace(EVENT, event_key=f"auth-{actor.actor}", actor_ref=actor.actor,
                                         conversation_kind="private", command="authorize"))
        state = begin_authorization(conn, actor, original, uri)
        ref = refs[actor.actor] = uuid4()
        complete_authorization(conn, actor, state, uri, ref, expiry,
                               sealed_token=cipher.seal(actor, ref, "fixture-user-grant"))
    pending_task = receive(conn, replace(EVENT, event_key="pending", conversation_kind="private", command="authorize"))
    pending_state = begin_authorization(conn, a, pending_task, uri)
    queued_task = receive(conn, replace(EVENT, event_key="queued", conversation_kind="private", command="authorize"))

    binding = StreamBinding("T", "I", "bot")
    data = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId="revoke",
                conversationId="private", msgtype="text", text={"content": "/revoke"})
    sender = Mock()
    sender.send_revocation.return_value = ("ACCEPTED", "fixture-receipt")
    with psycopg.connect(database, user="fixture_revoke_runtime", autocommit=True) as runtime:
        with pytest.raises(ValueError):
            accept_callback(runtime, binding, BOT_TOPIC, data)
        assert accept_callback(runtime, binding, BOT_TOPIC, dict(data, conversationType="2", isInAtList=True),
                               authorization_enabled=True) is None
        with pytest.raises(psycopg.errors.CheckViolation):
            receive(runtime, replace(EVENT, conversation_kind="group", command="revoke"))
        task = accept_callback(runtime, binding, BOT_TOPIC, data, authorization_enabled=True)
        if not tamper_destination:
            with monkeypatch.context() as patch:
                fail_reply = Mock(side_effect=RuntimeError("outbox unavailable"))
                patch.setattr(authorization, "finish_with_reply", fail_reply)
                with pytest.raises(RuntimeError, match="outbox unavailable"):
                    process_revocation(runtime, "T", "I")
            assert pending_principal(runtime, "T", "I", pending_state, uri) == a
            assert cipher.read_active(runtime, a)
        assert process_revocation(runtime, "T", "I") == task
        assert accept_callback(runtime, binding, BOT_TOPIC, data, authorization_enabled=True) == task
        assert process_revocation(runtime, "T", "I") is None
        if tamper_destination:
            conn.execute("UPDATE reply_outbox SET destination_ref='B' WHERE task_id=%s", (task,))
        assert deliver_one(runtime, "T", "I", sender)
        assert not deliver_one(runtime, "T", "I", sender)
        with pytest.raises(PermissionError):
            pending_principal(runtime, "T", "I", pending_state, uri)
        with pytest.raises(PermissionError):
            complete_authorization(runtime, a, pending_state, uri, uuid4(), expiry)

    assert conn.execute("SELECT actor_ref, credential_ref FROM personal_grants").fetchall() == [("B", refs["B"])]
    assert conn.execute("SELECT credential_ref FROM eureka_secrets.delegated_tokens").fetchall() == [(refs["B"],)]
    for cancelled in (pending_task, queued_task):
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (cancelled,)).fetchone() == ("CANCELLED",)
        assert conn.execute("SELECT 1 FROM jobs WHERE task_id=%s", (cancelled,)).fetchone() is None
    delivery_status = conn.execute("SELECT delivery_status FROM reply_outbox WHERE task_id=%s", (task,)).fetchone()
    if tamper_destination:
        sender.send_revocation.assert_not_called()
        assert delivery_status == ("FAILED",)
    else:
        sender.send_revocation.assert_called_once_with("A")
        assert delivery_status == ("ACCEPTED",)


def test_concurrent_queue_load_with_runtime_role(conn, database):
    from psycopg.conninfo import make_conninfo

    from scripts.e014_queue import EVENTS, REPLAYS, run_queue_load

    from eureka.apps.grant_runtime import grant_runtime
    from eureka.integrations.dingtalk.inbound import StreamBinding

    role = "fixture_load_runtime"
    conn.execute("CREATE ROLE fixture_load_runtime LOGIN")
    grant_runtime(conn, role)
    metrics = run_queue_load(make_conninfo(database, user=role), StreamBinding("T", "I", "fixture-bot"))
    assert metrics["ingress"]["calls"] == EVENTS * REPLAYS
    assert metrics["jobs"]["calls"] == metrics["outbox"]["calls"] == EVENTS
    assert metrics["duplicate_sends"] == metrics["wrong_recipients"] == 0
    assert metrics["unknown"] == EVENTS // 8
    print(metrics)


def test_private_members_gate_keeps_group_rules(conn):
    from eureka.apps.bot import parse_private_members
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback

    callback = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                    senderId="user", chatbotUserId="bot-user", senderStaffId="A", msgId="allowlist-private",
                    conversationId="private", msgtype="text", text={"content": "/help"})
    binding = StreamBinding("T", "I", "bot")
    members = parse_private_members('["A"]')
    with pytest.raises(ValueError):
        parse_private_members('[""]')
    for actor in ("B", None, []):
        assert accept_callback(conn, binding, BOT_TOPIC, dict(callback, senderStaffId=actor),
                               private_members=members) is None
    assert accept_callback(conn, binding, BOT_TOPIC, callback, private_members=frozenset()) is None
    assert accept_callback(conn, binding, BOT_TOPIC, callback, private_members=members) is not None
    group = dict(callback, conversationType="2", isInAtList=True, msgId="allowlist-group", senderStaffId="B")
    assert accept_callback(conn, binding, BOT_TOPIC, group, private_members=members) is not None


def test_interactive_confirmation_card_lifecycle_and_security(conn, database):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from urllib.parse import parse_qs, urlsplit
    from unittest.mock import Mock
    from uuid import UUID, uuid4

    from eureka.apps.card_callback import CardCallbackSettings
    from eureka.apps.grant_runtime import grant_runtime
    from eureka.identity.authorization import Principal, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.integrations.dingtalk.todo import OwnTodoSource
    from eureka.tasks.calendar_confirmation import prepare_calendar_confirmation
    from eureka.tasks.confirmation_card import ParsedCardCallback, handle_card_click
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.inbox import InboundEvent, receive
    from eureka.tasks.leases import claim
    from eureka.tasks.todo_confirmation import prepare_todo_confirmation
    from eureka.tasks.write_operations import WritePlan, discard_expired_write_plans

    role = "fixture_card_runtime"
    conn.execute("CREATE ROLE fixture_card_runtime LOGIN")
    grant_runtime(conn, role)

    card_cipher = CredentialCipher(b64encode(bytes(range(32))).decode())
    cal_cipher = CredentialCipher(b64encode(bytes(range(32, 64))).decode())
    todo_cipher = CredentialCipher(b64encode(bytes(range(64, 96))).decode())
    binding = StreamBinding("T", "I", "bot")
    principal = Principal("T", "I", "A")
    card_settings = CardCallbackSettings(
        binding=binding,
        callback_url="https://example.test/alpha/callbacks/dingtalk/card",
        callback_path="/alpha/callbacks/dingtalk/card",
        client_id="cid", client_secret="sec", dsn=database, cipher=card_cipher,
    )

    ref = uuid4()
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    conn.execute("INSERT INTO personal_grants VALUES ('T','I','A',%s,%s,%s)", (ref, future, future))
    conn.execute("INSERT INTO eureka_secrets.delegated_tokens VALUES (%s,%s)",
                 (ref, card_cipher.seal(principal, ref, "tok-a")))

    def _offer_calendar(runtime, msg_id, summary):
        task_id = receive(runtime, InboundEvent("T", "I", msg_id, "A", "priv-a", "private", "calendar_write"))
        source = OwnCalendarSource(principal, "union-a", "primary-cal", "tok-a", lambda: True, ref)
        plan = calendar_write_plan(
            source, summary=summary,
            start=datetime.fromisoformat("2026-12-04T10:00:00+08:00"),
            end=datetime.fromisoformat("2026-12-04T11:00:00+08:00"),
            time_zone="Asia/Shanghai",
        )
        with runtime.transaction():
            lease = claim(runtime, "T", "I", command="calendar_write")
            prepare_calendar_confirmation(runtime, lease, source, plan, ref, cal_cipher)
        return task_id

    def _offer_todo(runtime, msg_id, subject):
        task_id = receive(runtime, InboundEvent("T", "I", msg_id, "A", "priv-a", "private", "todo_write"))
        source = OwnTodoSource(principal, "union-a", "tok-a", lambda: True, ref)
        with runtime.transaction():
            lease = claim(runtime, "T", "I", command="todo_write")
            prepare_todo_confirmation(runtime, lease, source, {"subject": subject}, todo_cipher)
        return task_id

    with psycopg.connect(database, user=role, autocommit=True) as runtime:
        # 1. Calendar card: send -> reject bad actor/tenant/token -> confirm once -> reject duplicate & cancel
        cal_task = _offer_calendar(runtime, "card-cal-1", "架构评审")
        sender = Mock()
        sender.send_confirmation_card.return_value = ("ACCEPTED", "card-rcpt-1")
        assert deliver_one(
            runtime, "T", "I", sender,
            calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
            card_callback=card_settings,
        )
        sender.send_confirmation_card.assert_called_once()
        kwargs = sender.send_confirmation_card.call_args.kwargs
        op_id = UUID(kwargs["card_biz_id"])
        token = urlsplit(kwargs["callback_url"]).path.rsplit("/", 1)[-1]
        assert not urlsplit(kwargs["callback_url"]).query
        assert kwargs["card_data"]["config"]["enableForward"] is False
        assert "架构评审" in kwargs["card_data"]["contents"][0]["text"]

        with pytest.raises(PermissionError):
            handle_card_click(runtime, binding, "X" * 43, ParsedCardCallback("T", op_id, "A", "confirm"), card_cipher)
        with pytest.raises(PermissionError):
            handle_card_click(runtime, binding, token, ParsedCardCallback("T", op_id, "B", "confirm"), card_cipher)
        with pytest.raises(PermissionError):
            handle_card_click(runtime, binding, token, ParsedCardCallback("OTHER", op_id, "A", "confirm"), card_cipher)
        with pytest.raises(PermissionError):
            handle_card_click(runtime, binding, token, ParsedCardCallback("T", uuid4(), "A", "confirm"), card_cipher)

        confirmed = handle_card_click(runtime, binding, token, ParsedCardCallback("T", op_id, "A", "confirm"), card_cipher)
        assert confirmed.status == "confirmed" and confirmed.task_id == cal_task
        assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s", (op_id,)).fetchone() == ("CONFIRMED",)
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (cal_task,)).fetchone() == ("QUEUED",)
        assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (cal_task,)).fetchone() == (1,)

        dup = handle_card_click(runtime, binding, token, ParsedCardCallback("T", op_id, "A", "confirm"), card_cipher)
        assert dup.status == "already_confirmed"
        cancel_after = handle_card_click(runtime, binding, token, ParsedCardCallback("T", op_id, "A", "cancel"), card_cipher)
        assert cancel_after.status == "already_confirmed"
        assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (cal_task,)).fetchone() == (1,)
        conn.execute("DELETE FROM jobs WHERE task_id=%s", (cal_task,))

        # 2. Todo card: send -> cancel -> purges write_plans & rejects subsequent confirm
        todo_task = _offer_todo(runtime, "card-todo-1", "提交月报")
        sender.reset_mock()
        sender.send_confirmation_card.return_value = ("ACCEPTED", "card-rcpt-2")
        assert deliver_one(
            runtime, "T", "I", sender,
            todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
            card_callback=card_settings,
        )
        todo_kwargs = sender.send_confirmation_card.call_args.kwargs
        todo_op = UUID(todo_kwargs["card_biz_id"])
        todo_token = urlsplit(todo_kwargs["callback_url"]).path.rsplit("/", 1)[-1]

        cancelled = handle_card_click(runtime, binding, todo_token, ParsedCardCallback("T", todo_op, "A", "cancel"), card_cipher)
        assert cancelled.status == "cancelled" and cancelled.task_id == todo_task
        assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s", (todo_op,)).fetchone() == ("CANCELLED",)
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (todo_task,)).fetchone() == ("CANCELLED",)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.write_plans WHERE operation_id=%s", (todo_op,)).fetchone() == (0,)
        assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (todo_task,)).fetchone() == (0,)

        confirm_after_cancel = handle_card_click(
            runtime, binding, todo_token, ParsedCardCallback("T", todo_op, "A", "confirm"), card_cipher,
        )
        assert confirm_after_cancel.status == "already_cancelled"
        assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (todo_task,)).fetchone() == (0,)

        # 3. Expired proposal click closes cleanly without queuing
        exp_task = _offer_todo(runtime, "card-todo-exp", "过期测试")
        sender.reset_mock()
        sender.send_confirmation_card.return_value = ("ACCEPTED", "card-rcpt-3")
        assert deliver_one(
            runtime, "T", "I", sender,
            todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
            card_callback=card_settings,
        )
        exp_op = UUID(sender.send_confirmation_card.call_args.kwargs["card_biz_id"])
        exp_token = urlsplit(sender.send_confirmation_card.call_args.kwargs["callback_url"]).path.rsplit("/", 1)[-1]
        conn.execute("UPDATE write_operations SET expires_at=now()-interval '1 second' WHERE operation_id=%s", (exp_op,))
        expired = handle_card_click(runtime, binding, exp_token, ParsedCardCallback("T", exp_op, "A", "confirm"), card_cipher)
        assert expired.status == "expired"
        assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s", (exp_op,)).fetchone() == ("EXPIRED",)
        assert conn.execute("SELECT count(*) FROM jobs WHERE task_id=%s", (exp_task,)).fetchone() == (0,)

        # 4. Graceful fallback when send_confirmation_card returns FAILED
        _offer_calendar(runtime, "card-cal-fallback", "降级回退日程")
        sender.reset_mock()
        sender.send_confirmation_card.return_value = ("FAILED", None)
        sender.send_calendar_confirmation.return_value = ("ACCEPTED", "fallback-rcpt")
        assert deliver_one(
            runtime, "T", "I", sender,
            calendar_confirmation_cipher=cal_cipher, calendar_pilot_actor="A",
            card_callback=card_settings,
        )
        fb_op = UUID(sender.send_confirmation_card.call_args.kwargs["card_biz_id"])
        sender.send_calendar_confirmation.assert_called_once()
        assert "/confirm-calendar " in sender.send_calendar_confirmation.call_args.args[1]
        assert conn.execute(
            "SELECT count(*) FROM eureka_secrets.confirmation_cards WHERE operation_id=%s", (fb_op,),
        ).fetchone() == (0,)

        # 5. Revoked grant purges confirmation_cards and blocks clicks
        _offer_todo(runtime, "card-todo-revoke", "撤权测试")
        sender.reset_mock()
        sender.send_confirmation_card.return_value = ("ACCEPTED", "card-rcpt-4")
        assert deliver_one(
            runtime, "T", "I", sender,
            todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
            card_callback=card_settings,
        )
        rev_op = UUID(sender.send_confirmation_card.call_args.kwargs["card_biz_id"])
        rev_token = urlsplit(sender.send_confirmation_card.call_args.kwargs["callback_url"]).path.rsplit("/", 1)[-1]
        revoke(runtime, principal)
        with pytest.raises(PermissionError):
            handle_card_click(runtime, binding, rev_token, ParsedCardCallback("T", rev_op, "A", "confirm"), card_cipher)

        # 6. Cleanup removes expired confirmation_cards rows
        conn.execute("UPDATE eureka_secrets.confirmation_cards SET expires_at=now()-interval '1 second'")
        discard_expired_write_plans(runtime, "T", "I")
        assert conn.execute("SELECT count(*) FROM eureka_secrets.confirmation_cards").fetchone() == (0,)


@pytest.mark.parametrize("meeting", [False, True])
def test_calendar_update_and_delete_card_end_to_end(conn, database, monkeypatch, meeting):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from urllib.parse import urlsplit
    from unittest.mock import Mock
    from uuid import UUID, uuid4

    from eureka.apps.card_callback import CardCallbackSettings
    from eureka.apps.grant_runtime import grant_runtime
    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_meeting_guard
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.calendar_jobs import process_calendar_write
    from eureka.tasks.calendar_request import serialize_calendar_request
    from eureka.tasks.confirmation_card import ParsedCardCallback, handle_card_click
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.inbox import InboundEvent, receive

    role = f"fixture_calmod_runtime_{int(meeting)}"
    conn.execute(f"CREATE ROLE {role} LOGIN")
    grant_runtime(conn, role)

    card_cipher = CredentialCipher(b64encode(bytes(range(32))).decode())
    cal_cipher = CredentialCipher(b64encode(bytes(range(32, 64))).decode())
    binding = StreamBinding("T", "I", "bot")
    principal = Principal("T", "I", "A")
    card_settings = CardCallbackSettings(
        binding=binding,
        callback_url="https://example.test/alpha/callbacks/dingtalk/card",
        callback_path="/alpha/callbacks/dingtalk/card",
        client_id="cid", client_secret="sec", dsn=database, cipher=card_cipher,
    )
    ref = uuid4()
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    conn.execute("INSERT INTO personal_grants VALUES ('T','I','A',%s,%s,%s)", (ref, future, future))
    conn.execute("INSERT INTO eureka_secrets.delegated_tokens VALUES (%s,%s)",
                 (ref, card_cipher.seal(principal, ref, "tok-a")))
    source = OwnCalendarSource(principal, "union-a", "primary-cal", "tok-a", lambda: True, ref)

    old_event = {
        "id": "evt-upd-1", "summary": "架构评审", "isAllDay": False,
        "start": {"dateTime": "2026-12-04T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": "2026-12-04T11:00:00+08:00", "timeZone": "Asia/Shanghai"},
        "organizer": {"id": "union-a", "self": True},
        "attendees": [{"self": True}, {"id": "union-guest", "self": False}],
    }
    old_delete_event = {**old_event, "id": "evt-del-1", "summary": "测试取消日程"}

    with psycopg.connect(database, user=role, autocommit=True) as runtime:
        # 1. Update flow: propose -> send card -> click confirm -> PUT + GET readback -> in-place verified card
        upd_req = serialize_calendar_request({
            "action": "update",
            "event_id": "evt-upd-1",
            "original_summary": "架构评审",
            "original_time_text": "2026-12-04 10:00-11:00",
            "summary": "架构评审" if meeting else "架构评审V2",
            "is_all_day": False,
            "start": "2026-12-04T15:00:00+08:00",
            "end": "2026-12-04T16:00:00+08:00",
            "time_zone": "Asia/Shanghai",
            **({"meeting_guard": calendar_meeting_guard(source, old_event),
                "freebusy_note": "存在冲突：测试同事（15:00-15:30 忙碌）"} if meeting else {"location": "A会议室"}),
        })
        upd_task = receive(runtime, InboundEvent("T", "I", "cal-upd-1", "A", "priv-a", "private", "calendar_write"),
                           calendar_request=upd_req, cipher=cal_cipher)
        assert process_calendar_write(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A") == upd_task
        sender = Mock()
        sender.send_confirmation_card.return_value = ("ACCEPTED", "card-upd")
        sender.update_confirmation_card.return_value = "ACCEPTED"
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", card_callback=card_settings)
        upd_kwargs = sender.send_confirmation_card.call_args.kwargs
        assert upd_kwargs["card_data"]["header"]["title"]["text"] == "请确认修改日程"
        assert "原时间：2026-12-04 10:00-11:00" in upd_kwargs["card_data"]["contents"][0]["text"]
        if meeting:
            card_text = upd_kwargs["card_data"]["contents"][0]["text"]
            assert card_text.startswith("**⚠️ 有参会人存在时间冲突**")
            assert "测试同事（15:00-15:30 忙碌）" in card_text and "其他参会人：1 人" in card_text
        upd_op = UUID(upd_kwargs["card_biz_id"])
        upd_token = urlsplit(upd_kwargs["callback_url"]).path.rsplit("/", 1)[-1]

        assert handle_card_click(runtime, binding, upd_token, ParsedCardCallback("T", upd_op, "A", "confirm"), card_cipher).status == "confirmed"
        updated_body = {
            "id": "evt-upd-1", "summary": "架构评审" if meeting else "架构评审V2", "isAllDay": False,
            "start": {"dateTime": "2026-12-04T15:00:00+08:00", "timeZone": "Asia/Shanghai"},
            "end": {"dateTime": "2026-12-04T16:00:00+08:00", "timeZone": "Asia/Shanghai"},
            "location": {"displayName": "A会议室"},
            "attendees": [{"self": True}],
        }
        if meeting:
            updated_body.update(organizer=old_event["organizer"], attendees=old_event["attendees"])
        put_mock = Mock(return_value=Mock(status_code=200, json=lambda: updated_body))
        reads = [Mock(status_code=200, json=lambda: updated_body)]
        if meeting:
            reads.insert(0, Mock(status_code=200, json=lambda: old_event))
        get_mock = Mock(side_effect=reads)
        monkeypatch.setattr("eureka.integrations.dingtalk.calendar_write.requests.put", put_mock)
        monkeypatch.setattr("eureka.integrations.dingtalk.calendar_write.requests.get", get_mock)
        assert process_calendar_write(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A") == upd_task
        put_mock.assert_called_once()
        assert get_mock.call_count == len(reads)
        assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s", (upd_op,)).fetchone() == ("VERIFIED",)
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", card_callback=card_settings)
        sender.update_confirmation_card.assert_called_once()
        assert "日程已修改，并通过钉钉日历回查确认。" in sender.update_confirmation_card.call_args.kwargs["card_data"]["contents"][0]["text"]

        # 2. Delete flow: propose -> send card -> click confirm -> DELETE + GET 404 readback -> in-place verified card
        del_req = serialize_calendar_request({
            "action": "delete",
            "event_id": "evt-del-1",
            "original_summary": "测试取消日程",
            "original_time_text": "2026-12-04 10:00-10:30",
            **({"meeting_guard": calendar_meeting_guard(source, old_delete_event)} if meeting else {}),
        })
        del_task = receive(runtime, InboundEvent("T", "I", "cal-del-1", "A", "priv-a", "private", "calendar_write"),
                           calendar_request=del_req, cipher=cal_cipher)
        assert process_calendar_write(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A") == del_task
        sender.reset_mock()
        sender.send_confirmation_card.return_value = ("ACCEPTED", "card-del")
        sender.update_confirmation_card.return_value = "ACCEPTED"
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", card_callback=card_settings)
        del_kwargs = sender.send_confirmation_card.call_args.kwargs
        assert del_kwargs["card_data"]["header"]["title"]["text"] == "请确认取消日程"
        if meeting:
            assert "取消通知" in str(del_kwargs["card_data"])
        del_op = UUID(del_kwargs["card_biz_id"])
        del_token = urlsplit(del_kwargs["callback_url"]).path.rsplit("/", 1)[-1]

        assert handle_card_click(runtime, binding, del_token, ParsedCardCallback("T", del_op, "A", "confirm"), card_cipher).status == "confirmed"
        del_mock = Mock(return_value=Mock(status_code=204))
        reads = [Mock(status_code=404)]
        if meeting:
            reads.insert(0, Mock(status_code=200, json=lambda: old_delete_event))
        get_404 = Mock(side_effect=reads)
        monkeypatch.setattr("eureka.integrations.dingtalk.calendar_write.requests.delete", del_mock)
        monkeypatch.setattr("eureka.integrations.dingtalk.calendar_write.requests.get", get_404)
        assert process_calendar_write(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A") == del_task
        del_mock.assert_called_once()
        assert get_404.call_count == len(reads)
        assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s", (del_op,)).fetchone() == ("VERIFIED",)
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", card_callback=card_settings)
        sender.update_confirmation_card.assert_called_once()
        assert "日程已取消，并通过钉钉日历回查确认。" in sender.update_confirmation_card.call_args.kwargs["card_data"]["contents"][0]["text"]


def test_batch_selection_form_card_end_to_end(conn, database, monkeypatch):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from unittest.mock import Mock
    from uuid import UUID, uuid4

    from eureka.apps.grant_runtime import grant_runtime
    from eureka.identity.authorization import Principal, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import OwnCalendarSource
    from eureka.integrations.dingtalk.calendar_write import calendar_meeting_guard
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.batch_selection import (
        BatchOption, BatchSelectionSpec, ParsedFormCallback,
        discard_expired_batch_selections, handle_batch_form_callback,
        process_calendar_batch, stage_batch_selection,
    )
    from eureka.tasks.calendar_request import serialize_calendar_request
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.inbox import InboundEvent, receive
    from eureka.tasks.leases import claim

    role = "fixture_batch_runtime"
    conn.execute("CREATE ROLE fixture_batch_runtime LOGIN")
    grant_runtime(conn, role)

    cal_cipher = CredentialCipher(b64encode(bytes(range(32, 64))).decode())
    binding = StreamBinding("T", "I", "bot")
    principal = Principal("T", "I", "A")
    ref = uuid4()
    future = datetime.now(timezone.utc) + timedelta(hours=1)
    conn.execute("INSERT INTO personal_grants VALUES ('T','I','A',%s,%s,%s)", (ref, future, future))
    conn.execute("INSERT INTO eureka_secrets.delegated_tokens VALUES (%s,%s)",
                 (ref, cal_cipher.seal(principal, ref, "tok-a")))
    source = OwnCalendarSource(principal, "union-a", "primary-cal", "tok-a", lambda: True, ref)

    def _stage_model_batch(runtime, key_suffix, spec):
        task_id = receive(
            runtime,
            InboundEvent("T", "I", f"batch-q-{key_suffix}", "A", "priv-a", "private", "model_query"),
            question="批量操作明天的日程",
            cipher=cal_cipher,
        )
        with runtime.transaction():
            lease = claim(runtime, "T", "I", command="model_query", actor="A")
            assert lease is not None and lease.task_id == task_id
            assert stage_batch_selection(runtime, lease, principal, ref, spec, cal_cipher)
        return task_id

    with psycopg.connect(database, user=role, autocommit=True) as runtime:
        # 1. Batch cancel: 3 candidates -> deliver form card -> reject wrong user/tenant -> select ["0","2"] -> execute ONLY 0 & 2 -> in-place card result
        meeting_detail = {
            "id": "evt-0", "summary": "评审会", "isAllDay": False,
            "organizer": {"id": source.calendar_user_id, "self": True},
            "start": {"dateTime": "2026-12-04T10:00:00+08:00", "timeZone": "Asia/Shanghai"},
            "end": {"dateTime": "2026-12-04T11:00:00+08:00", "timeZone": "Asia/Shanghai"},
            "attendees": [{"id": source.calendar_user_id, "self": True}, {"id": "union-guest", "self": False}],
        }
        guard = calendar_meeting_guard(source, meeting_detail)
        assert guard is not None
        del_spec = BatchSelectionSpec(
            kind="calendar_delete",
            title="批量取消日程（共 3 项）",
            description="请勾选要取消的日程：",
            field_label="待取消日程",
            items=(
                BatchOption("0", "10:00-11:00 评审会", serialize_calendar_request({
                    "action": "delete", "event_id": "evt-0",
                    "original_summary": "评审会", "original_time_text": "10:00-11:00",
                    "meeting_guard": guard,
                })),
                BatchOption("1", "14:00-15:00 保留会", serialize_calendar_request({
                    "action": "delete", "event_id": "evt-1",
                    "original_summary": "保留会", "original_time_text": "14:00-15:00",
                })),
                BatchOption("2", "16:00-17:00 测试会", serialize_calendar_request({
                    "action": "delete", "event_id": "evt-2",
                    "original_summary": "测试会", "original_time_text": "16:00-17:00",
                })),
            ),
            default_all=False,
        )
        _stage_model_batch(runtime, "del", del_spec)
        sender = Mock()
        sender.send_form_card.return_value = ("ACCEPTED", None)
        sender.update_form_card.return_value = "ACCEPTED"
        sender.send_batch_result_text.return_value = ("ACCEPTED", "res-rcpt-1")
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", form_card_enabled=True)
        sender.send_form_card.assert_called_once()
        del_batch_id = UUID(sender.send_form_card.call_args.kwargs["out_track_id"])

        # Wrong tenant or wrong actor must be rejected
        with pytest.raises(PermissionError):
            handle_batch_form_callback(runtime, binding, ParsedFormCallback("OTHER", del_batch_id, "A", False, ("0",)), cal_cipher)
        with pytest.raises(PermissionError):
            handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", del_batch_id, "B", False, ("0",)), cal_cipher)

        # Valid selection of items 0 and 2 (item 1 NOT selected)
        outcome = handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", del_batch_id, "A", False, ("0", "2")), cal_cipher)
        assert outcome.status == "confirmed"
        # Duplicate submit must not enqueue a second job
        dup = handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", del_batch_id, "A", False, ("0", "2")), cal_cipher)
        assert dup.status == "already_confirmed"

        deleted_urls = []

        def fake_delete(url, **kwargs):
            deleted_urls.append(url)
            return Mock(status_code=204)

        def fake_get(url, **kwargs):
            if url.endswith("/evt-0") and url not in deleted_urls:
                return Mock(status_code=200, json=lambda: meeting_detail)
            return Mock(status_code=404)

        monkeypatch.setattr("eureka.tasks.batch_selection.requests.delete", fake_delete)
        monkeypatch.setattr("eureka.tasks.batch_selection.requests.get", fake_get)
        batch_task = process_calendar_batch(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A")
        assert batch_task is not None
        assert len(deleted_urls) == 2
        assert deleted_urls[0].endswith("/evt-0") and deleted_urls[1].endswith("/evt-2")
        assert not any(u.endswith("/evt-1") for u in deleted_urls)
        assert conn.execute("SELECT status FROM batch_selections WHERE batch_id=%s", (del_batch_id,)).fetchone() == ("DONE",)

        # Deliver final result -> updates card in place without redundant text message
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", form_card_enabled=True)
        sender.update_form_card.assert_called_once()
        upd_params = sender.update_form_card.call_args.kwargs["card_param_map"]
        assert upd_params["card_status"] == "submitted"
        assert "2/2 已回查确认" in upd_params["question_desc"]
        sender.send_batch_result_text.assert_not_called()

        # 2. Batch create: POST + GET readback for both items
        create_spec = BatchSelectionSpec(
            kind="calendar_create",
            title="批量创建日程（共 2 项）",
            description="请勾选要创建的日程：",
            field_label="待创建日程",
            items=(
                BatchOption("opt_1", "12-04 10:00-11:00 新会1",
                            "2026-12-04T10:00:00+08:00 2026-12-04T11:00:00+08:00 Asia/Shanghai 新会1"),
                BatchOption("opt_2", "12-04 14:00-15:00 新会2",
                            "2026-12-04T14:00:00+08:00 2026-12-04T15:00:00+08:00 Asia/Shanghai 新会2"),
            ),
            default_all=False,
        )
        _stage_model_batch(runtime, "create", create_spec)
        sender.reset_mock()
        sender.send_form_card.return_value = ("ACCEPTED", None)
        sender.update_form_card.return_value = "ACCEPTED"
        sender.send_batch_result_text.return_value = ("ACCEPTED", "res-rcpt-2")
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", form_card_enabled=True)
        create_batch_id = UUID(sender.send_form_card.call_args.kwargs["out_track_id"])
        assert handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", create_batch_id, "A", False, ("opt_1", "opt_2")), cal_cipher).status == "confirmed"

        created_bodies = []

        def fake_post(url, **kwargs):
            eid = f"created-{len(created_bodies)}"
            created_bodies.append((eid, kwargs["json"]))
            return Mock(status_code=200, json=lambda: {"id": eid})

        def fake_get(url, **kwargs):
            from eureka.integrations.dingtalk.calendar_write import CALENDAR_DETAIL_ATTENDEE_LIMIT

            for eid, b in created_bodies:
                if url.endswith("/" + eid):
                    assert kwargs["params"] == {"maxAttendees": CALENDAR_DETAIL_ATTENDEE_LIMIT}
                    return Mock(status_code=200, json=lambda b=b, eid=eid: b | {"id": eid, "attendees": [{"self": True}]})
            return Mock(status_code=404)

        monkeypatch.setattr("eureka.tasks.batch_selection.requests.post", fake_post)
        monkeypatch.setattr("eureka.tasks.batch_selection.requests.get", fake_get)
        assert process_calendar_batch(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A") is not None
        assert len(created_bodies) == 2
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", form_card_enabled=True)
        assert "2/2 已回查确认" in sender.update_form_card.call_args.kwargs["card_param_map"]["question_desc"]

        # 3. Cancel via form card cancels cleanly and purges payloads
        _stage_model_batch(runtime, "cancel", del_spec)
        sender.reset_mock()
        sender.send_form_card.return_value = ("ACCEPTED", None)
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", form_card_enabled=True)
        cancel_batch_id = UUID(sender.send_form_card.call_args.kwargs["out_track_id"])
        c_out = handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", cancel_batch_id, "A", True, ()), cal_cipher)
        assert c_out.status == "cancelled"
        assert conn.execute("SELECT status FROM batch_selections WHERE batch_id=%s", (cancel_batch_id,)).fetchone() == ("CANCELLED",)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (cancel_batch_id,)).fetchone() == (0,)

        # 4. Mid-batch crash fencing: RUNNING batch must transition to UNKNOWN without calling provider
        _stage_model_batch(runtime, "crash", del_spec)
        sender.reset_mock()
        sender.send_form_card.return_value = ("ACCEPTED", None)
        assert deliver_one(runtime, "T", "I", sender, calendar_confirmation_cipher=cal_cipher,
                           calendar_pilot_actor="A", form_card_enabled=True)
        crash_batch_id = UUID(sender.send_form_card.call_args.kwargs["out_track_id"])
        assert handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", crash_batch_id, "A", False, ("0",)), cal_cipher).status == "confirmed"
        conn.execute("UPDATE batch_selections SET status='RUNNING' WHERE batch_id=%s", (crash_batch_id,))
        crash_delete = Mock()
        monkeypatch.setattr("eureka.tasks.batch_selection.requests.delete", crash_delete)
        crash_task = process_calendar_batch(runtime, "T", "I", cal_cipher, lambda _p, _pl: source, pilot_actor="A")
        assert crash_task is not None
        crash_delete.assert_not_called()
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (crash_task,)).fetchone() == ("UNKNOWN",)

        # A queued result must not disclose data after grant expiry, even before cleanup.
        from eureka.tasks.batch_selection import take_batch_result

        with runtime.transaction():
            runtime.execute("UPDATE personal_grants SET expires_at=clock_timestamp() WHERE actor_ref='A'")
            assert take_batch_result(runtime, principal, crash_task, cal_cipher) is None
            runtime.execute("UPDATE personal_grants SET expires_at=clock_timestamp()+interval '5 minutes' WHERE actor_ref='A'")

        # 5. Expiry cleanup closes overdue WAITING batches and removes encrypted payloads
        _stage_model_batch(runtime, "expire", del_spec)
        exp_batch_id, = conn.execute(
            "SELECT batch_id FROM batch_selections WHERE status='WAITING' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        conn.execute("UPDATE batch_selections SET expires_at=clock_timestamp()-interval '1 second' WHERE batch_id=%s", (exp_batch_id,))
        discard_expired_batch_selections(runtime, "T", "I")
        assert conn.execute("SELECT status FROM batch_selections WHERE batch_id=%s", (exp_batch_id,)).fetchone() == ("EXPIRED",)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (exp_batch_id,)).fetchone() == (0,)

        # 6. /revoke wipes remaining batch payloads
        _stage_model_batch(runtime, "revoke", del_spec)
        rev_batch_id, = conn.execute(
            "SELECT batch_id FROM batch_selections WHERE status='WAITING' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
        revoke(runtime, principal)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (rev_batch_id,)).fetchone() == (0,)
        assert handle_batch_form_callback(runtime, binding, ParsedFormCallback("T", rev_batch_id, "A", False, ("0",)), cal_cipher).status == "expired"


@pytest.mark.parametrize("delivery", ["text", "text_after_revoke", "ai_card", "ai_card_after_revoke"])
def test_shared_robot_isolates_concurrent_calendar_reads(conn, database, monkeypatch, delivery):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.agent.planner import ChatPlanner
    from eureka.identity.admission import calendar_read_admission
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization, revoke
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query

    binding = StreamBinding("T", "I", "bot")
    vault = CredentialCipher(b64encode(bytes(32)).decode())
    prompt_vault = CredentialCipher(b64encode(b"q" * 32).decode())
    oauth = SimpleNamespace(binding=binding, cipher=vault, client_id="fixture", client_secret="fixture")
    admitted = calendar_read_admission(None, '["A", "B"]')
    ask_tasks = set()
    for actor in ("A", "B"):
        principal = Principal("T", "I", actor)
        auth_task = receive(conn, replace(EVENT, event_key=f"grant-{actor}", actor_ref=actor))
        redirect = "https://test.invalid/oauth"
        nonce = begin_authorization(conn, principal, auth_task, redirect)
        ref = uuid4()
        complete_authorization(conn, principal, nonce, redirect, ref,
                               datetime.now(timezone.utc) + timedelta(minutes=5),
                               sealed_token=vault.seal(principal, ref, f"synthetic-{actor}"))
        message = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                       senderId=f"sender-{actor}", chatbotUserId="robot", senderStaffId=actor,
                       msgId=f"ask-{actor}", conversationId=f"private-{actor}", msgtype="text",
                       text={"content": "我今天有什么日程？"})
        ask_tasks.add(accept_callback(conn, binding, BOT_TOPIC, message, authorization_enabled=True,
                                     profile_enabled=True, model_cipher=prompt_vault, private_members=admitted))

    call = {"type": "function", "function": {"name": "list_my_calendar_today", "arguments": "{}"}}
    candidate = {"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}
    monkeypatch.setattr("requests.post", Mock(return_value=streamed(Mock(
        status_code=200, json=Mock(return_value={"choices": [candidate]}),
    ))))
    both_in_provider = Barrier(2)

    def resolve(connection, principal, cipher, _client_id, _client_secret, *, admitted, expected_ref):
        assert admitted
        ref, token = cipher.active_credential(connection, principal)
        assert ref == expected_ref
        assert token == f"synthetic-{principal.actor}"
        both_in_provider.wait(timeout=10)

        def list_events(requester, _dates):
            assert requester == principal
            if delivery == "ai_card_after_revoke" and requester.actor == "A":
                revoke(connection, requester)
            starts = datetime(2026, 12, 8, 2, tzinfo=timezone.utc)
            event = CalendarEvent("same-resource-id", starts, starts + timedelta(minutes=30),
                                  f"仅属于 {requester.actor} 的会议")
            return CalendarResult("ok", (event,))

        return SimpleNamespace(list_events=list_events)

    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar", resolve)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-token")

    sender = Mock()
    sender.start_ai_card.return_value = "ACCEPTED"
    sender.finish_ai_card.return_value = "ACCEPTED"

    def process():
        with psycopg.connect(database, autocommit=True) as worker_conn:
            return process_model_query(worker_conn, "T", "I", vault, planner, prompt_vault,
                                       oauth=oauth, calendar_actor=admitted,
                                       ai_card_sender=sender if delivery.startswith("ai_card") else None)

    with ThreadPoolExecutor(2) as pool:
        futures = [pool.submit(process) for _ in range(2)]
        assert {future.result(timeout=15) for future in futures} == ask_tasks

    if delivery.startswith("ai_card"):
        started = {
            call.kwargs["out_track_id"]: call.args[0] for call in sender.start_ai_card.call_args_list
        }
        replies = [
            (started[call.kwargs["out_track_id"]], call.kwargs["content"])
            for call in sender.finish_ai_card.call_args_list
        ]
        assert len(started) == 2
        expected_markers = 1 if delivery == "ai_card_after_revoke" else 2
        assert conn.execute("SELECT count(*) FROM tasks WHERE accepted_read_card='calendar'").fetchone() == (
            expected_markers,
        )
        assert not deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor=admitted)
    else:
        if delivery == "text_after_revoke":
            revoke(conn, Principal("T", "I", "A"))
        sender.send_calendar_read_result.return_value = ("ACCEPTED", "fixture-receipt")
        for _ in range(2):
            assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor=admitted)
        replies = [call.args for call in sender.send_calendar_read_result.call_args_list]
    expected = {"B"} if delivery == "text_after_revoke" else {"A", "B"}
    assert len(replies) == len(expected)
    assert {destination for destination, _ in replies} == expected
    for destination, reply in replies:
        if delivery == "ai_card_after_revoke" and destination == "A":
            assert "日程查询未完成" in reply
            assert "仅属于 A 的会议" not in reply
        else:
            assert f"仅属于 {destination} 的会议" in reply
        other = "A" if destination == "B" else "B"
        assert f"仅属于 {other} 的会议" not in reply


def test_single_meeting_selection_survives_worker_replacement_while_colleague_reads(conn, database, monkeypatch):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from urllib.parse import urlsplit
    from unittest.mock import Mock
    from uuid import UUID, uuid4

    from eureka.agent.planner import ChatPlanner
    from eureka.apps.card_callback import CardCallbackSettings
    from eureka.apps.write_pilot import WritePilot
    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult, OwnCalendarSource
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.batch_selection import ParsedFormCallback, handle_batch_form_callback
    from eureka.tasks.confirmation_card import ParsedCardCallback, handle_card_click
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query
    from eureka.tools.gateway import run_calendar_batch_pilot, run_calendar_pilot

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    binding = StreamBinding("T", "I", "bot")
    oauth = SimpleNamespace(binding=binding, cipher=cipher, client_id="fixture", client_secret="fixture")
    pilot = WritePilot("A", cipher)
    card_settings = CardCallbackSettings(
        binding=binding, callback_url="https://test.invalid/callbacks/dingtalk/card", callback_path="/callbacks/dingtalk/card",
        client_id="fixture", client_secret="fixture", dsn=database, cipher=cipher,
    )
    sources = {}
    for actor in ("A", "B"):
        principal = Principal("T", "I", actor)
        ref = uuid4()
        conn.execute("INSERT INTO personal_grants VALUES ('T','I',%s,%s,%s,now()+interval '2 hours')",
                     (actor, ref, datetime.now(timezone.utc) + timedelta(hours=1)))
        conn.execute("INSERT INTO eureka_secrets.delegated_tokens VALUES (%s,%s)",
                     (ref, cipher.seal(principal, ref, f"token-{actor}")))
        sources[actor] = OwnCalendarSource(principal, f"union-{actor}", "main", f"token-{actor}", lambda: True, ref)

    start = datetime.fromisoformat("2026-12-08T10:00:00+08:00")
    events = (
        CalendarEvent("meeting-1", start, start + timedelta(hours=1), "架构评审"),
        CalendarEvent("meeting-2", start + timedelta(hours=3), start + timedelta(hours=4), "架构评审"),
    )
    details = {
        event.ref: {
            "id": event.ref, "summary": event.summary, "isAllDay": False,
            "start": {"dateTime": event.start.isoformat(), "timeZone": "Asia/Shanghai"},
            "end": {"dateTime": event.end.isoformat(), "timeZone": "Asia/Shanghai"},
            "organizer": {"id": "union-A", "self": True},
            "attendees": [{"id": "union-A", "self": True}, {"id": "guest", "self": False}],
        }
        for event in events
    }

    def list_events(source, principal, dates):
        assert source is sources[principal.actor]
        if principal.actor == "B":
            return CalendarResult("ok", (CalendarEvent("meeting-1", start, start + timedelta(hours=1), "B 的独立日程"),))
        assert dates.start_utc.astimezone(start.tzinfo).date() == start.date()
        return CalendarResult("ok", events)

    monkeypatch.setattr(OwnCalendarSource, "list_events", list_events)
    monkeypatch.setattr("eureka.tools.gateway.resolve_own_calendar",
                        lambda session, principal, *args, **kwargs: sources[principal.actor])

    def get_event(url, **kwargs):
        return Mock(status_code=200, json=lambda: details[url.rsplit("/", 1)[1]])

    writes = []

    def put_event(url, *, json, **kwargs):
        ref = url.rsplit("/", 1)[1]
        writes.append(ref)
        assert ref == "meeting-2"
        details[ref] = {**details[ref], **json}
        return Mock(status_code=200, json=lambda: details[ref])

    def model_response(_url, *, json: dict, **kwargs):
        question = json["messages"][-1]["content"]
        if question == "把刚才那场会推迟半小时":
            assert "preceding calendar query" in json["messages"][0]["content"]
            assert "meeting-2" not in json["messages"][0]["content"]
            name = "propose_my_calendar_update"
            arguments = ('{"target_start_date":"2026-12-09","target_end_date":"2026-12-09",'
                         '"target_summary":"无关标题","offset_minutes":30}')
        elif question == "查12月8日的日历":
            name = "list_my_calendar_events"
            arguments = '{"start_date":"2026-12-08","end_date":"2026-12-08"}'
        else:
            name, arguments = "list_my_calendar_today", "{}"
        calls = [{"type": "function", "function": {"name": name, "arguments": arguments}}]
        return streamed(Mock(status_code=200, json=lambda: {"choices": [
            {"finish_reason": "tool_calls", "message": {"tool_calls": calls}},
        ]}))

    monkeypatch.setattr("requests.get", get_event)
    monkeypatch.setattr("requests.put", put_event)
    monkeypatch.setattr("requests.post", model_response)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-token")
    sender = Mock()
    sender.send_form_card.return_value = ("ACCEPTED", None)
    sender.send_confirmation_card.return_value = ("ACCEPTED", "fixture-confirmation")
    sender.send_calendar_read_result.return_value = ("ACCEPTED", "fixture-read")
    sender.update_form_card.return_value = "ACCEPTED"
    sender.update_confirmation_card.return_value = "ACCEPTED"

    def process_query(worker):
        return process_model_query(worker, "T", "I", cipher, planner, cipher, oauth=oauth,
                                   calendar_actor={"A", "B"}, calendar_pilot=pilot, form_card_enabled=True)

    def deliver(worker):
        return deliver_one(worker, "T", "I", sender, oauth=oauth, calendar_read_actor={"A", "B"},
                           calendar_confirmation_cipher=cipher, calendar_pilot_actor="A",
                           form_card_enabled=True, card_callback=card_settings)

    with psycopg.connect(database, autocommit=True) as original_worker:
        a_read = receive(conn, InboundEvent("T", "I", "a-read", "A", "private-a", "private", "model_query"),
                         question="查12月8日的日历", cipher=cipher)
        assert process_query(original_worker) == a_read
        assert deliver(original_worker)
        sealed, = conn.execute("SELECT ciphertext FROM eureka_secrets.calendar_context WHERE task_id=%s",
                               (a_read,)).fetchone()
        assert b"meeting-2" not in sealed

        # Same staff ID in another conversation cannot resolve the reference.
        other_chat = receive(
            conn, InboundEvent("T", "I", "a-other-chat", "A", "private-other", "private", "model_query"),
            question="把刚才那场会推迟半小时", cipher=cipher,
        )
        assert process_query(original_worker) == other_chat
        assert deliver(original_worker)
        assert "找不到可引用" in sender.send_calendar_read_result.call_args.args[1]
        sender.send_form_card.assert_not_called()

        expiry, = conn.execute("SELECT expires_at FROM eureka_secrets.calendar_context WHERE task_id=%s",
                               (a_read,)).fetchone()
        conn.execute("UPDATE eureka_secrets.calendar_context SET expires_at=clock_timestamp() WHERE task_id=%s",
                     (a_read,))
        expired_query = receive(
            conn, InboundEvent("T", "I", "a-expired-context", "A", "private-a", "private", "model_query"),
            question="把刚才那场会推迟半小时", cipher=cipher,
        )
        assert process_query(original_worker) == expired_query
        assert deliver(original_worker)
        assert "找不到可引用" in sender.send_calendar_read_result.call_args.args[1]
        conn.execute("UPDATE eureka_secrets.calendar_context SET expires_at=%s WHERE task_id=%s", (expiry, a_read))

        # A newer result delivered after the follow-up was received must never fall back to the older result.
        latest = receive(conn, InboundEvent("T", "I", "a-latest", "A", "private-a", "private", "model_query"),
                         question="查12月8日的日历", cipher=cipher)
        assert process_query(original_worker) == latest
        early_reference = receive(
            conn, InboundEvent("T", "I", "a-early-reference", "A", "private-a", "private", "model_query"),
            question="把刚才那场会推迟半小时", cipher=cipher,
        )
        assert deliver(original_worker)
        assert process_query(original_worker) == early_reference
        assert deliver(original_worker)
        assert "找不到可引用" in sender.send_calendar_read_result.call_args.args[1]
        sender.send_form_card.assert_not_called()

        # A newly visible event with the same title is outside the displayed result.
        events += (CalendarEvent("other-meeting", start, start + timedelta(hours=1), "架构评审"),)
        a = receive(conn, InboundEvent("T", "I", "a-select", "A", "private-a", "private", "model_query"),
                    question="把刚才那场会推迟半小时", cipher=cipher)
        assert process_query(original_worker) == a
        assert deliver(original_worker)
        batch_id = UUID(sender.send_form_card.call_args.kwargs["out_track_id"])
        assert conn.execute("SELECT status,kind FROM batch_selections WHERE batch_id=%s",
                            (batch_id,)).fetchone() == ("WAITING", "calendar_target")
        assert conn.execute("SELECT count(*) FROM jobs").fetchone() == (0,)
        b = receive(conn, InboundEvent("T", "I", "b-query", "B", "private-b", "private", "model_query"),
                    question="我今天有什么日程？", cipher=cipher)
        assert process_query(original_worker) == b
        assert deliver(original_worker)
        destination, content = sender.send_calendar_read_result.call_args.args
        assert destination == "B" and "B 的独立日程" in content and "架构评审" not in content
        assert conn.execute("SELECT status FROM batch_selections WHERE batch_id=%s",
                            (batch_id,)).fetchone() == ("WAITING",)
        assert writes == []

    with psycopg.connect(database, autocommit=True) as restarted:
        with pytest.raises(PermissionError):
            handle_batch_form_callback(restarted, binding, ParsedFormCallback("T", batch_id, "B", False, ("opt_2",)), cipher)
        invalid = ParsedFormCallback("T", batch_id, "A", False, ("opt_1", "opt_2"))
        assert handle_batch_form_callback(restarted, binding, invalid, cipher).status == "invalid_selection"
        select = ParsedFormCallback("T", batch_id, "A", False, ("opt_2",))
        assert handle_batch_form_callback(restarted, binding, select, cipher).status == "confirmed"
        assert handle_batch_form_callback(restarted, binding, select, cipher).status == "already_confirmed"
        assert run_calendar_batch_pilot(restarted, oauth, pilot) is not None
        assert run_calendar_batch_pilot(restarted, oauth, pilot) is None
        task = run_calendar_pilot(restarted, oauth, pilot)
        assert task is not None and writes == []
        while deliver(restarted):
            pass
        sent = sender.send_confirmation_card.call_args.kwargs
        assert "13:30" in str(sent["card_data"]) and "14:30" in str(sent["card_data"])
        operation = UUID(sent["card_biz_id"])
        token = urlsplit(sent["callback_url"]).path.rsplit("/", 1)[-1]
        click = ParsedCardCallback("T", operation, "A", "confirm")
        assert handle_card_click(restarted, binding, token, click, cipher).status == "confirmed"
        assert handle_card_click(restarted, binding, token, click, cipher).status == "already_confirmed"
        assert run_calendar_pilot(restarted, oauth, pilot) == task
        assert run_calendar_pilot(restarted, oauth, pilot) is None
        assert writes == ["meeting-2"]
        assert conn.execute("SELECT status FROM write_operations WHERE operation_id=%s",
                            (operation,)).fetchone() == ("VERIFIED",)
        assert details["meeting-2"]["start"]["dateTime"] == "2026-12-08T13:30:00+08:00"
        assert deliver(restarted)
        assert "回查确认" in str(sender.update_confirmation_card.call_args.kwargs["card_data"])


def test_e005_three_way_calendar_todo_comparison(conn, monkeypatch, caplog, model_usage):
    from base64 import b64encode
    from datetime import datetime, time, timedelta, timezone
    import json
    from statistics import median
    from time import perf_counter
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.agent.planner import CALENDAR_ZONE, ChatPlanner
    from eureka.identity.authorization import Principal
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.model_query import process_model_query

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    principal = Principal("T", "I", "A")
    credential_ref = uuid4()
    conn.execute("INSERT INTO personal_grants VALUES ('T','I','A',%s,%s,now()+interval '2 hours')",
                 (credential_ref, datetime.now(timezone.utc) + timedelta(hours=1)))
    conn.execute("INSERT INTO eureka_secrets.delegated_tokens VALUES (%s,%s)",
                 (credential_ref, cipher.seal(principal, credential_ref, "synthetic-A")))
    oauth = SimpleNamespace(binding=StreamBinding("T", "I", "bot"), cipher=cipher)
    dws = SimpleNamespace(allows=lambda owner: owner == principal,
                          allows_group_search=lambda _: False, allows_group_messages=lambda _: False,
                          allows_doc_search=lambda _: False)
    day = datetime.now(CALENDAR_ZONE).date()
    eleven = datetime.combine(day, time(11, 30), CALENDAR_ZONE)
    crossing_noon = CalendarEvent("event-A", eleven, eleven + timedelta(hours=1), "跨午间的测试会")
    model_calls, tool_calls = [], []
    initial_usage = {"prompt_tokens": 1200, "completion_tokens": 100}
    followup_usage = {"prompt_tokens": 400, "completion_tokens": 50}

    def request(_url, *, json, **kwargs):
        model_calls.append(json)
        if case == "S02" or "afternoon calendar query is complete" in json["messages"][0]["content"]:
            name, arguments = "list_my_todos", '{"status":"undone"}'
        else:
            name = "list_my_calendar_events"
            arguments = f'{{"start_date":"{day}","end_date":"{day}"}}'
        usage = followup_usage if len(model_calls) > 1 else initial_usage
        return streamed(Mock(status_code=200, json=lambda: {"usage": usage, "choices": [{"finish_reason": "tool_calls", "message": {
            "tool_calls": [{"type": "function", "function": {"name": name, "arguments": arguments}}],
        }}]}))

    def calendar(_, _oauth, lease, start, end, *, pilot_actor, expected_ref):
        assert lease.actor == "A" and start == end == day and pilot_actor == "A"
        assert expected_ref == credential_ref
        tool_calls.append("calendar")
        return {
            "S01": CalendarResult("ok", (crossing_noon,)),
            "F01": CalendarResult("no_match"),
            "F02": CalendarResult("ok", (crossing_noon,)),
            "F03": CalendarResult("partial"),
            "F04": CalendarResult("unavailable"),
        }[case]

    def todos(_, _oauth, lease, *, is_done, **kwargs):
        assert lease.actor == "A" and is_done is False and kwargs["dws_mcp"] is dws
        tool_calls.append("todo")
        return TodoListResult("ok", (TodoItem("todo-A", "未完成的测试待办", False),))

    monkeypatch.setattr("requests.post", request)
    monkeypatch.setattr("eureka.tasks.agent_calendar.read_calendar_range", calendar)
    monkeypatch.setattr("eureka.tasks.agent_todo.read_todo_list", todos)
    monkeypatch.setattr("eureka.tasks.conditional_todo.read_calendar_range", calendar)
    monkeypatch.setattr("eureka.tasks.conditional_todo.read_todo_list", todos)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture")
    measurements = {}
    cases = {
        "S01": "我今天有什么日程？",
        "S02": "列我的未完成待办。",
        **{f"F0{i}": "下午没安排的话，列出我未完成的待办。" for i in range(1, 5)},
    }
    for mode in ("single", "fixed", "loop"):
        measurements[mode] = {}
        for case, question in cases.items():
            times = []
            for repeat in range(3):
                caplog.clear()
                model_calls.clear()
                tool_calls.clear()
                task = receive(conn, InboundEvent("T", "I", f"{mode}-{case}-{repeat}", "A", "dm-A", "private", "model_query"),
                               question=question, cipher=cipher)
                sender = Mock()
                sender.send_calendar_read_result.return_value = ("ACCEPTED", None)
                sender.send_todo_read_result.return_value = ("ACCEPTED", None)
                started = perf_counter()
                assert process_model_query(
                    conn, "T", "I", cipher, planner, cipher, oauth=oauth,
                    calendar_actor="A", dws_mcp=dws, conditional_todo_mode=mode if mode != "single" else None,
                ) == task
                assert deliver_one(conn, "T", "I", sender, oauth=oauth, calendar_read_actor="A", dws_mcp_actors={"A"})
                times.append((perf_counter() - started) * 1000)
                send = sender.send_todo_read_result if case == "S02" else sender.send_calendar_read_result
                destination, reply = send.call_args.args
                assert destination == "A"
                expected = {
                    "S01": "跨午间的测试会",
                    "S02": "未完成的测试待办",
                    "F01": "未完成的测试待办",
                    "F02": "下午已有日程安排",
                    "F03": "无法确认今天下午是否空闲",
                    "F04": "无法确认今天下午是否空闲",
                }[case]
                correct = expected in reply
                assert correct == (mode != "single" or case.startswith("S"))
                if case in {"F02", "F03", "F04"}:
                    assert tool_calls == ["calendar"] and len(model_calls) == 1
                if case == "F01" and mode != "single":
                    assert tool_calls == ["calendar", "todo"]
                    assert len(model_calls) == (2 if mode == "loop" else 1)
                expected_usage = [initial_usage, followup_usage][:len(model_calls)]
                assert model_usage() == expected_usage
            measurements[mode][case] = {
                "correct": correct, "model_calls": len(model_calls), "tool_calls": len(tool_calls),
                "median_worker_outbox_ms": round(median(times), 2), "fixture_token_usage": {key: sum(row[key] for row in model_usage()) for key in initial_usage},
            }
    print(json.dumps(measurements, sort_keys=True))


def test_model_query_quota_isolates_employee_backlogs(conn, database):
    from base64 import b64encode

    from eureka.identity.vault import CredentialCipher
    from eureka.tasks.leases import claim, finish_with_reply

    cipher = CredentialCipher(b64encode(bytes(32)).decode())

    def queue(actor, key, conversation, scope=("T", "I")):
        return receive(conn, InboundEvent(*scope, key, actor, conversation, "private", "model_query"),
                       question="我今天有什么日程？", cipher=cipher)

    independent_scopes = (("T", "J"), ("U", "I"))
    separate_jobs = {}
    for scope in independent_scopes:
        conn.execute("INSERT INTO installations (tenant_id, installation_id, active) VALUES (%s,%s,true)", scope)
        separate_jobs[scope] = queue("A", "a1", "private-a", scope)

    first = queue("A", "a1", "private-a")
    second = queue("A", "a2", "private-a")
    third = queue("A", "a3", "another-private-a")
    other = queue("B", "b1", "private-b")
    with psycopg.connect(database, autocommit=True) as a, psycopg.connect(database, autocommit=True) as b:
        with a.transaction():
            current = claim(a, "T", "I", command="model_query")
            assert current.task_id == first
            # A's admission is still uncommitted. Skip A's backlog and claim B in the same poll.
            with b.transaction():
                lease_b = claim(b, "T", "I", command="model_query")
                assert lease_b.task_id == other
                finish_with_reply(b, lease_b, template="help_v1")
            with b.transaction():
                assert claim(b, "T", "I", command="model_query") is None
                for scope, task_id in separate_jobs.items():
                    independent = claim(b, *scope, command="model_query")
                    assert independent.task_id == task_id
                    finish_with_reply(b, independent, template="help_v1")
        with b.transaction():
            assert claim(b, "T", "I", command="model_query") is None
        conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (first,))
        with b.transaction():
            recovered = claim(b, "T", "I", command="model_query")
            assert recovered.task_id == first and recovered.token != current.token
            finish_with_reply(b, recovered, template="help_v1")
        for expected in (second, third):
            with b.transaction():
                following = claim(b, "T", "I", command="model_query")
                assert following.task_id == expected
                finish_with_reply(b, following, template="help_v1")


def test_read_card_preflight_counts_distinct_employees_within_installation(conn):
    from pathlib import Path
    from runpy import run_path
    from uuid import uuid4

    script = Path(__file__).resolve().parents[1] / "scripts" / "e005-preflight.py"
    accepted_read_cards = run_path(str(script))["accepted_read_cards"]
    conn.execute("INSERT INTO installations (tenant_id, installation_id, active) VALUES ('T','J',true)")

    def record(employee, kind, *, installation="I", expired=False, status="SUCCEEDED", dispatched=False):
        task_id = uuid4()
        conn.execute("""
            INSERT INTO event_inbox
                (tenant_id, installation_id, event_key, actor_ref, conversation_ref, conversation_kind, command, received_at)
            VALUES ('T',%s,%s,%s,'private','private','model_query',
                    clock_timestamp() - CASE WHEN %s THEN interval '3 hours' ELSE interval '0' END)
        """, (installation, str(task_id), employee, expired))
        conn.execute("""
            INSERT INTO tasks (
                tenant_id, installation_id, task_id, event_key, status, accepted_read_card, read_card_dispatched
            )
            VALUES ('T',%s,%s,%s,%s,%s,%s)
        """, (installation, task_id, str(task_id), status, kind, dispatched))

    record("A", "calendar")
    record("A", "calendar")
    record("A", "todo")
    record("B", "calendar")
    record("B", "todo", expired=True)
    record("B", "todo", installation="J")
    record("B", "todo", status="FAILED")
    record("C", None)
    record("A", None, status="UNKNOWN", dispatched=True)
    record("A", None, status="UNKNOWN", dispatched=True)
    record("A", None, status="UNKNOWN")
    record("A", None, status="UNKNOWN", dispatched=True, expired=True)
    record("A", None, status="UNKNOWN", dispatched=True, installation="J")
    assert accepted_read_cards(conn, ("T", "I")) == {
        "calendar_card_employees": 2,
        "todo_card_employees": 1,
        "both_card_employees": 1,
        "unknown_final_card_tasks": 2,
    }
    record("B", "todo")
    assert accepted_read_cards(conn, ("T", "I"))["both_card_employees"] == 2


@pytest.mark.parametrize("state", ["queued", "claim_locked", "running", "final_reserved"])
def test_cancel_latest_agent_request_is_atomic_private_and_idempotent(conn, database, state):
    from base64 import b64encode
    from unittest.mock import Mock

    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    binding = StreamBinding("T", "I", "bot")
    callback = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                    senderId="sender", chatbotUserId="robot", senderStaffId="A",
                    conversationId="dm-A", msgtype="text")

    def accept(key, text, **overrides):
        return accept_callback(
            conn, binding, BOT_TOPIC, callback | {"msgId": key, "text": {"content": text}} | overrides,
            authorization_enabled=True, profile_enabled=True, model_cipher=cipher,
        )

    older = accept("older", "查日程")
    latest = accept("latest", "查待办")
    sibling = accept("other-chat", "查文档", conversationId="dm-other")
    colleague = accept("other-actor", "查群", senderStaffId="B")
    assert accept("group-cancel", "/cancel-request", conversationType="2", isInAtList=True) is None
    if state != "queued":
        with psycopg.connect(database, autocommit=True) as worker, worker.transaction():
            worker.execute("UPDATE jobs SET available_at=clock_timestamp() + interval '1 hour' WHERE task_id=%s",
                           (older,))
            assert claim(worker, "T", "I", command="model_query", actor="A").task_id == latest
            if state == "claim_locked":
                receipt = accept("cancel", "/cancel-request")
            if state == "final_reserved":
                worker.execute("UPDATE tasks SET read_card_dispatched=true WHERE task_id=%s", (latest,))
    if state != "claim_locked":
        receipt = accept("cancel", "/cancel-request")
    assert accept("cancel", "/cancel-request") == receipt
    accept("retry-cancel", "撤回上一条请求")
    must_keep_running = state == "final_reserved"
    states = dict(conn.execute("SELECT task_id, status FROM tasks"))
    assert states[older] == states[sibling] == states[colleague] == "QUEUED"
    assert states[latest] == ("RUNNING" if must_keep_running else "CANCELLED")
    assert conn.execute("SELECT EXISTS (SELECT 1 FROM jobs WHERE task_id=%s)", (latest,)).fetchone() == (must_keep_running,)
    assert conn.execute("""
        SELECT EXISTS (SELECT 1 FROM eureka_secrets.model_questions WHERE task_id=%s)
    """, (latest,)).fetchone() == (must_keep_running,)

    sender = Mock()
    sender.send_request_cancellation.return_value = ("ACCEPTED", None)
    assert deliver_one(conn, "T", "I", sender)
    recipient, notice = sender.send_request_cancellation.call_args.args
    assert recipient == "A"
    assert ("无法撤回" if state in {"claim_locked", "final_reserved"} else "已撤回") in notice
    assert deliver_one(conn, "T", "I", sender)
    assert ("已撤回" if state == "claim_locked" else "无法撤回") in sender.send_request_cancellation.call_args.args[1]


@pytest.mark.parametrize("action", ["resume", "expire", "cancel"])
def test_paused_request_stays_in_original_chat_and_retains_its_deadline(conn, action):
    from base64 import b64encode
    from unittest.mock import Mock

    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim
    from eureka.tasks.model_query import discard_expired_questions

    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    binding = StreamBinding("T", "I", "bot")
    callback = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
                    senderId="sender", chatbotUserId="robot", senderStaffId="A",
                    conversationId="dm-A", msgtype="text")

    def accept(key, text, **overrides):
        return accept_callback(
            conn, binding, BOT_TOPIC, callback | {"msgId": key, "text": {"content": text}} | overrides,
            authorization_enabled=True, profile_enabled=True, model_cipher=cipher,
        )

    task = accept("request", "查今天的日程")
    expiry, = conn.execute("SELECT expires_at FROM eureka_secrets.model_questions WHERE task_id=%s", (task,)).fetchone()
    paused = accept("pause", "/pause-request")
    assert accept("pause", "/pause-request") == paused
    with conn.transaction():
        assert claim(conn, "T", "I", command="model_query") is None
    accept("other-chat", "/resume-request", conversationId="dm-other")
    accept("other-employee", "/resume-request", senderStaffId="B")
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == ("PAUSED",)
    sender = Mock()
    sender.send_request_cancellation.return_value = ("ACCEPTED", None)
    for _ in range(3):
        assert deliver_one(conn, "T", "I", sender)
    assert "暂停请求" in sender.send_request_cancellation.call_args_list[0].args[1]
    if action == "expire":
        conn.execute("UPDATE eureka_secrets.model_questions SET expires_at=clock_timestamp() WHERE task_id=%s", (task,))
        discard_expired_questions(conn, "T", "I")
    accept("next-control", "/cancel-request" if action == "cancel" else "/resume-request")
    assert deliver_one(conn, "T", "I", sender)
    message = sender.send_request_cancellation.call_args.args[1]
    assert {"resume": "已恢复", "expire": "没有可恢复", "cancel": "已撤回"}[action] in message
    if action == "resume":
        assert conn.execute("SELECT expires_at FROM eureka_secrets.model_questions WHERE task_id=%s",
                            (task,)).fetchone() == (expiry,)
        with conn.transaction():
            assert claim(conn, "T", "I", command="model_query").task_id == task
    else:
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == (
            "EXPIRED" if action == "expire" else "CANCELLED",
        )
        assert conn.execute("SELECT 1 FROM jobs WHERE task_id=%s", (task,)).fetchone() is None


@pytest.mark.parametrize("ledger_state", ["WAITING", "CONFIRMED", "VERIFIED", "UNKNOWN"])
def test_write_progress_reports_own_private_ledger_state(conn, database, monkeypatch, ledger_state):
    from base64 import b64encode
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from unittest.mock import Mock
    from uuid import uuid4

    from eureka.agent.planner import ChatPlanner
    from eureka.identity.authorization import Principal, begin_authorization, complete_authorization
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import StreamBinding
    from eureka.tasks.delivery import deliver_one
    from eureka.tasks.leases import claim
    from eureka.tasks.model_query import process_model_query
    from eureka.tasks.write_operations import WritePlan, offer_write
    from eureka.tasks.write_progress import write_progress_commands

    actor, other = Principal("T", "I", "A"), Principal("T", "I", "B")
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    question_cipher = CredentialCipher(b64encode(b"q" * 32).decode())
    redirect = "https://test.invalid/callback"
    binding = StreamBinding("T", "I", "bot")
    ref = None
    for principal in (actor, other):
        task = receive(conn, InboundEvent("T", "I", f"status-auth-{principal.actor}", principal.actor,
                                          f"dm-{principal.actor}", "private", "authorize"))
        state = begin_authorization(conn, principal, task, redirect)
        granted = uuid4()
        if principal == actor:
            ref = granted
        complete_authorization(conn, principal, state, redirect, granted,
                               datetime.now(timezone.utc) + timedelta(minutes=5),
                               sealed_token=cipher.seal(principal, granted, f"token-{principal.actor}"))
    oauth = SimpleNamespace(binding=binding, cipher=cipher, client_id="app", client_secret="secret")
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture")

    write_task = receive(conn, InboundEvent("T", "I", "status-op", "A", "dm-A", "private", "todo_write"))
    plan = WritePlan("todo.create", "fixture", "todo-a", {"subject": "测试待办"})
    with conn.transaction():
        lease = claim(conn, "T", "I", command="todo_write")
        offer_write(conn, lease, plan, ref, cipher)
    if ledger_state != "WAITING":
        conn.execute("UPDATE tasks SET status='QUEUED' WHERE task_id=%s", (write_task,))
        dispatch_lease = uuid4() if ledger_state in {"VERIFIED", "UNKNOWN"} else None
        conn.execute(
            "UPDATE write_operations SET status=%s, dispatch_lease=%s, receipt=%s, "
            "verified_at=CASE WHEN %s='VERIFIED' THEN clock_timestamp() END WHERE task_id=%s",
            (ledger_state, dispatch_lease, "receipt" if ledger_state == "VERIFIED" else None,
             ledger_state, write_task),
        )

    status_task = receive(conn, InboundEvent("T", "I", "status-query", "A", "dm-A", "private", "model_query"),
                          question="刚才的待办确认状态", cipher=question_cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, question_cipher, oauth=oauth) == status_task
    sender = Mock()
    sender.send_calendar_read_result.return_value = "ACCEPTED", None
    assert deliver_one(conn, "T", "I", sender, oauth=oauth)
    message = sender.send_calendar_read_result.call_args.args[1]
    expected = {
        "WAITING": "正在等你在原卡片上确认，尚未提交。",
        "CONFIRMED": "已收到确认，正在排队执行。",
        "VERIFIED": "已在钉钉回查确认完成。",
        "UNKNOWN": "暂时无法核实是否完成",
    }[ledger_state]
    assert expected in message and "待办" in message and "todo-a" not in message

    other_query = receive(conn, InboundEvent("T", "I", "status-query-b", "B", "dm-B", "private", "model_query"),
                          question="刚才的待办执行状态", cipher=question_cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, question_cipher, oauth=oauth) == other_query
    sender2 = Mock()
    sender2.send_calendar_read_result.return_value = "ACCEPTED", None
    assert deliver_one(conn, "T", "I", sender2, oauth=oauth)
    assert "最近 24 小时内没有可查询的相关写入记录" in sender2.send_calendar_read_result.call_args.args[1]


def test_write_progress_command_parsing():
    from eureka.tasks.write_progress import write_progress_commands

    assert write_progress_commands("刚才的会议确认状态") == ("calendar_write", "calendar_batch")
    assert write_progress_commands("查一下日程执行进度") == ("calendar_write", "calendar_batch")
    assert write_progress_commands("刚才的待办创建成功了吗") == ("todo_write",)
    assert write_progress_commands("刚才点了确认，执行了吗") == ("calendar_write", "calendar_batch", "todo_write")
    assert write_progress_commands("帮我查今天的日程") == ()


def test_private_query_receipt_only_for_first_accepted_message(conn):
    from base64 import b64encode
    from eureka.identity.vault import CredentialCipher
    from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback

    receipts = []
    binding = StreamBinding("T", "I", "bot")
    options = dict(authorization_enabled=True, profile_enabled=True,
                   model_cipher=CredentialCipher(b64encode(bytes(32)).decode()),
                   private_members={"A"}, on_received=lambda *key: receipts.append(key))
    message = dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", msgId="private-msg",
                   senderId="sender", chatbotUserId="robot", senderStaffId="A", conversationId="dm",
                   conversationType="1", msgtype="text", text={"content": "我今天有什么日程？"})
    task = accept_callback(conn, binding, BOT_TOPIC, message, **options)
    assert task is not None
    assert accept_callback(conn, binding, BOT_TOPIC, message, **options) == task
    assert accept_callback(conn, binding, BOT_TOPIC, dict(message, senderStaffId="B"), **options) is None
    assert receipts == [("dm", "private-msg")]
