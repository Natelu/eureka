#!/usr/bin/env python3
"""Render an isolated Kubernetes migration smoke Job. Apply it on an approved test context."""
import argparse
import json
import re
from pathlib import Path

POSTGRES_START = """
set -eu
initdb -D /database/data -U postgres --auth-host=trust --auth-local=trust
pg_ctl -D /database/data -l /database/postgres.log -o "-h 127.0.0.1 -k /database" -w start
trap 'pg_ctl -D /database/data -m fast -w stop' EXIT
while [ ! -e /test/done ]; do sleep 1; done
"""

SMOKE = """
import base64
import json
import os
import socket
import time
from datetime import datetime, timedelta, timezone
from threading import Thread
from unittest.mock import Mock, patch
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import urlopen

import psycopg
import requests
import uvicorn
from alembic import command
from alembic.config import Config
from fastapi import FastAPI

from eureka.agent.planner import ChatPlanner, FUNCTION
from eureka.apps.bot import InboxHandler
from eureka.apps.document_pilot import DocumentPilot
from eureka.apps.write_pilot import WritePilot
from eureka.apps.grant_runtime import main as grant_runtime
from eureka.apps.oauth_callback import CALLBACK_PATH, OAuthSettings, oauth_router
from eureka.apps.register_installation import main as register_installation
from eureka.identity.authorization import Principal, issue_next_authorization, process_revocation
from eureka.identity.installations import is_active_installation
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.integrations.dingtalk.calendar_write import calendar_write_plan
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.integrations.dingtalk.todo import (
    COMMAND as TODO_COMMAND, OwnTodoSource, personal_todo_plan, submit_personal_todo,
)
from eureka.tasks.calendar_confirmation import prepare_calendar_confirmation
from eureka.tasks.calendar_jobs import COMMAND, process_calendar_write
from eureka.tasks.delivery import deliver_one, verify_one
from eureka.tasks.document_jobs import process_document_search
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.leases import claim, finish_with_reply
from eureka.tasks.model_query import process_model_query
from eureka.tasks.profile_check import process_profile_check
from eureka.tasks.todo_jobs import process_todo_write
from eureka.tasks.write_operations import confirm_write, discard_expired_write_plans, offer_write
from eureka.tools.gateway import run_calendar_pilot, run_todo_pilot
from eureka.workplace.context import assemble_private_context
from eureka.workplace.entities import Candidate, Page, resolve_entities
from eureka.workplace.query import parse_query
from eureka.workplace.retrieval import Evidence, Page as RetrievalPage, SearchRequest, SearchScope, retrieve

dsn = "postgresql://postgres@127.0.0.1/postgres"
os.environ["DATABASE_URL"] = dsn
for _ in range(45):
    try:
        with psycopg.connect(dsn, connect_timeout=1):
            break
    except psycopg.OperationalError:
        time.sleep(1)
else:
    raise SystemExit("Isolated PostgreSQL did not become ready")

config = Config("alembic.ini")
command.upgrade(config, "head")
command.downgrade(config, "0007_grant_secrets")
command.upgrade(config, "head")
print("Migration upgrade, downgrade and re-upgrade passed on the isolated database")

binding = StreamBinding("test-org", "test-install", "test-bot")
actor = Principal(binding.tenant_id, binding.installation_id, "employee-a")
os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"] = actor.scope[:2]
with psycopg.connect(dsn, autocommit=True) as conn:
    assert not is_active_installation(conn, *actor.scope[:2])
    register_installation()
    register_installation()
    assert is_active_installation(conn, *actor.scope[:2])
    print("Explicit installation registration and rerun passed on the isolated database")
    conn.execute("CREATE ROLE eureka_smoke_runtime LOGIN")
os.environ["EUREKA_DATABASE_RUNTIME_ROLE"] = "eureka_smoke_runtime"
grant_runtime()
grant_runtime()

runtime_dsn = "postgresql://eureka_smoke_runtime@127.0.0.1/postgres"
with psycopg.connect(runtime_dsn, autocommit=True) as conn:
    try:
        conn.execute("UPDATE installations SET active=false")
    except psycopg.errors.InsufficientPrivilege:
        pass
    else:
        raise AssertionError("Runtime role was able to deactivate the installation")
    print("Independent runtime login could not modify installation state")
    event = {
        "senderCorpId": binding.tenant_id, "chatbotCorpId": binding.tenant_id,
        "robotCode": binding.robot_code, "conversationType": "1", "senderId": "test-sender",
        "chatbotUserId": "test-robot", "senderStaffId": actor.actor, "msgId": "test-event",
        "conversationId": "test-conversation", "msgtype": "text", "text": {"content": "/authorize"},
    }
    task_id = accept_callback(conn, binding, BOT_TOPIC, event, authorization_enabled=True)
    assert task_id == accept_callback(conn, binding, BOT_TOPIC, event, authorization_enabled=True)
    cipher = CredentialCipher(base64.b64encode(os.urandom(32)).decode())
    redirect = "https://synthetic.invalid" + CALLBACK_PATH
    assert issue_next_authorization(conn, actor.tenant, actor.installation, redirect, cipher.seal_state)
    state = cipher.read_pending_state(conn, actor, task_id, redirect)
    app = FastAPI()
    oauth = OAuthSettings(binding, redirect, "synthetic-app", "fixture", runtime_dsn, cipher)
    app.include_router(oauth_router(oauth))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        endpoint = f"http://127.0.0.1:{listener.getsockname()[1]}" + CALLBACK_PATH
        server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            url = endpoint + "?" + urlencode({"state": state, "authCode": "fixture-code"})
            with patch("requests.post", return_value=Mock(status_code=429)):
                try:
                    urlopen(url, timeout=5).close()
                except HTTPError as failure:
                    with failure:
                        assert failure.code == 503 and failure.headers["cache-control"] == "no-store"
                else:
                    raise AssertionError("Provider throttling did not return HTTP 503")
            assert conn.execute("SELECT count(*) FROM personal_grants").fetchone() == (0,)
            def ok(body):
                return Mock(status_code=200, json=lambda: body)
            url = endpoint + "?" + urlencode({"state": state, "authCode": "fresh-fixture-code"})
            with patch("requests.post", side_effect=(
                ok({"corpId": actor.tenant, "expireIn": 300, "accessToken": "synthetic-token"}),
                ok({"accessToken": "synthetic-app-token"}),
                ok({"errcode": 0, "result": {"userid": actor.actor, "contact_type": 0}}),
            )), patch("requests.get", return_value=ok({"unionId": "synthetic-union"})):
                with urlopen(url, timeout=5) as completed:
                    assert completed.status == 200 and completed.headers["cache-control"] == "no-store"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            assert not thread.is_alive()
    print("OAuth callback HTTP: throttling, no partial grant, and bound grant success passed")
    assert conn.execute("SELECT status FROM tasks").fetchone() == ("SUCCEEDED",)
    assert cipher.read_active(conn, actor) == "synthetic-token"
    event["msgId"] = "test-profile"
    event["text"] = {"content": "/whoami"}
    profile_task = accept_callback(conn, binding, BOT_TOPIC, event,
                                   authorization_enabled=True, profile_enabled=True)
    response = Mock(status_code=200, json=Mock(return_value={"unionId": "synthetic-user"}))
    with patch("requests.get", return_value=response) as request:
        assert process_profile_check(conn, *actor.scope[:2], cipher) == profile_task
        assert request.call_count == 1
        assert request.call_args.kwargs["headers"] == {"x-acs-dingtalk-access-token": "synthetic-token"}
    assert conn.execute("SELECT result_code FROM self_profile_checks").fetchone() == ("OK",)
    assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (profile_task,)).fetchone() == (
        "profile_ok_v1",
    )
    prompt_cipher = CredentialCipher(base64.b64encode(os.urandom(32)).decode())
    event["msgId"] = "test-model-profile"
    event["text"] = {"content": "/ask synthetic directory question"}
    model_task = accept_callback(conn, binding, BOT_TOPIC, event, authorization_enabled=True,
                                 profile_enabled=True, model_cipher=prompt_cipher)
    completion = {"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [
        {"type": "function", "function": {"name": FUNCTION, "arguments": "{}"}},
    ]}}]}
    planner = ChatPlanner("https://synthetic.invalid/v1/chat/completions", "synthetic-model", "synthetic-key")
    with patch("requests.post", return_value=Mock(status_code=200, json=lambda: completion)) as model_request:
        with patch("requests.get", return_value=response) as directory_request:
            assert process_model_query(conn, *actor.scope[:2], cipher, planner, prompt_cipher) == model_task
            assert model_request.call_count == directory_request.call_count == 1
    assert conn.execute("SELECT result_code FROM self_profile_checks WHERE task_id=%s", (model_task,)).fetchone() == (
        "OK",
    )
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)
    proposal = dict(event, msgId="test-write-confirmation", text={"content":
        "/propose-calendar 2026-11-28T09:00:00+08:00 2026-11-28T10:00:00+08:00 Asia/Shanghai Synthetic event"})
    calendar_cipher = CredentialCipher(base64.b64encode(os.urandom(32)).decode())
    pilot = WritePilot(actor.actor, calendar_cipher)
    handler = InboxHandler(binding, runtime_dsn, authorization_enabled=True, calendar_pilot=pilot)
    assert handler.persist(BOT_TOPIC, dict(proposal, senderStaffId="employee-b")) is None
    write_task = handler.persist(BOT_TOPIC, proposal)
    assert write_task is not None
    assert handler.persist(BOT_TOPIC, proposal) == write_task
    start = datetime(2026, 11, 28, 1, tzinfo=timezone.utc)
    with patch("requests.post", side_effect=(
        Mock(status_code=200, json=lambda: {"accessToken": "fixture-app-token"}),
        Mock(status_code=200, json=lambda: {"errcode": 0, "result": {"userid": actor.actor, "contact_type": 0}}),
    )), patch("requests.get", side_effect=(
        Mock(status_code=200, json=lambda: {"unionId": "fixture-user"}),
        Mock(status_code=200, json=lambda: {"response": {"calendars": [{"id": "fixture-calendar", "type": "primary"}]}}),
    )):
        assert run_calendar_pilot(conn, oauth, pilot) == write_task
    assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_requests").fetchone() == (0,)
    source = OwnCalendarSource(actor, "fixture-user", "fixture-calendar", "synthetic-token", lambda: True)
    assert source.calendar_user_id == "fixture-user" and source.primary_calendar_id == "fixture-calendar"
    print("Private proposal replay created one task and resolved the delegated main calendar with simulated HTTP")
    plan = calendar_write_plan(source, summary="Synthetic event", start=start, end=start + timedelta(hours=1),
                               time_zone="Asia/Shanghai")
    credential_ref, _ = cipher.active_credential(conn, actor)
    sender = RobotReplies("fixture-app", "fixture-secret", "fixture-bot")
    with patch("requests.post", side_effect=(
        Mock(status_code=200, json=lambda: {"accessToken": "fixture-app-token"}),
        Mock(status_code=200, json=lambda: {"processQueryKey": "fixture-preview-receipt"}),
    )) as post:
        while deliver_one(conn, *actor.scope[:2], sender, calendar_confirmation_cipher=calendar_cipher,
                          calendar_pilot_actor=pilot.actor):
            pass
    assert post.call_count == 2
    assert post.call_args.args[0].endswith("/v1.0/robot/oToMessages/batchSend")
    sent = post.call_args.kwargs["json"]
    assert sent["userIds"] == [actor.actor]
    preview = json.loads(sent["msgParam"])["content"]
    assert "Synthetic event" in preview and "2026-11-28T09:00:00+08:00" in preview
    assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_confirmation_messages").fetchone() == (0,)
    confirmation, = [line for line in preview.splitlines() if line.startswith("/confirm-calendar ")]
    approval = dict(event, msgId="fixture-approval", text={"content": confirmation})
    assert handler.persist(BOT_TOPIC, approval) == write_task
    assert handler.persist(BOT_TOPIC, approval) is None
    print("Private calendar confirmation used the outbox and consumed the matching input once")
    with conn.transaction():
        original = claim(conn, *actor.scope[:2], command=COMMAND)
        assert original.task_id == write_task
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (write_task,))
    fixture_id = "fixture-created-event"
    details = {"id": fixture_id, "summary": "Synthetic event", "isAllDay": False, "attendees": [],
               "start": {"dateTime": "2026-11-28T09:00:00+08:00", "timeZone": "Asia/Shanghai"},
               "end": {"dateTime": "2026-11-28T10:00:00+08:00", "timeZone": "Asia/Shanghai"}}
    def resolve(subject, recovered):
        assert subject == actor and recovered == plan
        return source
    with patch("requests.post", return_value=Mock(status_code=200, json=lambda: {"id": fixture_id})) as post, \
            patch("requests.get", side_effect=(Mock(status_code=503), Mock(status_code=200, json=lambda: details))) as get:
        assert process_calendar_write(conn, *actor.scope[:2], calendar_cipher, resolve) == write_task
        conn.execute("UPDATE jobs SET available_at=clock_timestamp() WHERE task_id=%s", (write_task,))
        assert process_calendar_write(conn, *actor.scope[:2], calendar_cipher, resolve) == write_task
        post.assert_called_once()
        assert get.call_count == 2
    print("Calendar worker recovered the plan and retried readback without submitting a second write")
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (write_task,)).fetchone() == ("SUCCEEDED",)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.write_plans").fetchone() == (0,)
    assert conn.execute('''
        SELECT template,destination_ref,conversation_kind,delivery_status FROM reply_outbox
        WHERE task_id=%s ORDER BY template
    ''', (write_task,)).fetchall() == [
        ("calendar_confirmation_v1", actor.actor, "private", "ACCEPTED"),
        ("calendar_verified_v1", actor.actor, "private", "PENDING"),
    ]
    with patch.object(sender, "send_calendar_verified", return_value=("ACCEPTED", "fixture-result-receipt")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender)
        send.assert_called_once_with(actor.actor)
    with patch.object(sender, "read_confirmed", side_effect=lambda kind, user, receipt:
                      (kind, user, receipt) == ("private", actor.actor, "fixture-result-receipt")):
        assert verify_one(conn, *actor.scope[:2], sender)
        assert verify_one(conn, *actor.scope[:2], sender)
    assert conn.execute('''
        SELECT template, delivery_status FROM reply_outbox WHERE task_id=%s ORDER BY template
    ''', (write_task,)).fetchall() == [
        ("calendar_confirmation_v1", "ACCEPTED"),
        ("calendar_verified_v1", "DELIVERED"),
    ]
    print("Verified calendar result and confirmation kept separate private delivery receipts")
    expired_task = receive(conn, InboundEvent(*actor.scope[:2], "test-expired-proposal", actor.actor,
                                             "test-conversation", "private", COMMAND))
    with conn.transaction():
        lease = claim(conn, *actor.scope[:2], command=COMMAND)
        assert lease.task_id == expired_task
        prepare_calendar_confirmation(conn, lease, source, plan, credential_ref, calendar_cipher)
    conn.execute("UPDATE write_operations SET expires_at=clock_timestamp() WHERE task_id=%s", (expired_task,))
    discard_expired_write_plans(conn, *actor.scope[:2])
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (expired_task,)).fetchone() == ("EXPIRED",)
    assert conn.execute("SELECT status FROM write_operations WHERE task_id=%s", (expired_task,)).fetchone() == (
        "EXPIRED",
    )
    assert conn.execute("SELECT count(*) FROM eureka_secrets.write_plans").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM eureka_secrets.calendar_confirmation_messages").fetchone() == (0,)
    with patch.object(sender, "send_calendar_confirmation") as send:
        assert deliver_one(conn, *actor.scope[:2], sender, calendar_confirmation_cipher=calendar_cipher)
        send.assert_not_called()
    print("Expired calendar proposal closed and its private payload was purged before delivery")
    timeout_task = receive(conn, InboundEvent(*actor.scope[:2], "test-write-timeout", actor.actor,
                                             "test-conversation", "private", COMMAND))
    with conn.transaction():
        lease = claim(conn, *actor.scope[:2], command=COMMAND)
        assert lease.task_id == timeout_task
        offer = offer_write(conn, lease, plan, credential_ref, calendar_cipher)
        assert confirm_write(conn, actor, "test-conversation", plan, offer)
    with patch("requests.post", side_effect=requests.Timeout) as post, patch("requests.get") as get:
        assert process_calendar_write(conn, *actor.scope[:2], calendar_cipher, resolve) == timeout_task
        assert process_calendar_write(conn, *actor.scope[:2], calendar_cipher, resolve) is None
        post.assert_called_once()
        get.assert_not_called()
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (timeout_task,)).fetchone() == ("UNKNOWN",)
    with patch.object(sender, "send_calendar_outcome",
                      return_value=("ACCEPTED", "fixture-unknown-receipt")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender)
        send.assert_called_once_with(actor.actor, "calendar_unknown_v1")
    print("Calendar submission timeout queued one private uncertain outcome without resubmitting")
    todo_cipher = CredentialCipher(base64.b64encode(os.urandom(32)).decode())
    todo_pilot = WritePilot(actor.actor, todo_cipher)
    todo_handler = InboxHandler(binding, runtime_dsn, authorization_enabled=True, todo_pilot=todo_pilot)
    todo_event = dict(event, msgId="test-todo-write", text={"content": "/propose-todo Synthetic personal todo"})
    assert todo_handler.persist(BOT_TOPIC, dict(todo_event, senderStaffId="employee-b")) is None
    todo_task = todo_handler.persist(BOT_TOPIC, todo_event)
    assert todo_handler.persist(BOT_TOPIC, todo_event) == todo_task
    with patch("requests.post", side_effect=(
        Mock(status_code=200, json=lambda: {"accessToken": "synthetic-app-token"}),
        Mock(status_code=200, json=lambda: {"errcode": 0, "result": {"userid": actor.actor, "contact_type": 0}}),
    )), patch("requests.get", return_value=Mock(status_code=200, json=lambda: {"unionId": "fixture-union"})):
        assert run_todo_pilot(conn, oauth, todo_pilot) == todo_task
    with patch.object(sender, "send_todo_confirmation",
                      return_value=("ACCEPTED", "fixture-todo-confirmation")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender, todo_confirmation_cipher=todo_cipher,
                           todo_pilot_actor=actor.actor)
        recipient, preview = send.call_args.args
        assert recipient == actor.actor and "Synthetic personal todo" in preview
    todo_confirmation, = [line for line in preview.splitlines() if line.startswith("/confirm-todo ")]
    approval = dict(todo_event, msgId="test-todo-approval", text={"content": todo_confirmation})
    assert todo_handler.persist(BOT_TOPIC, dict(approval, conversationId="different")) is None
    assert todo_handler.persist(BOT_TOPIC, approval) == todo_task
    assert todo_handler.persist(BOT_TOPIC, approval) is None
    print("Personal todo entered through the private handler, gateway and one-time confirmation")
    own_todo = OwnTodoSource(actor, "fixture-union", "synthetic-token", lambda: True, credential_ref)
    todo_plan = personal_todo_plan(own_todo, "Synthetic personal todo")
    with conn.transaction():
        lease = claim(conn, *actor.scope[:2], command=TODO_COMMAND)
        assert lease.task_id == todo_task
    todo_detail = {"id": "fixture-new-todo", "subject": "Synthetic personal todo", "creatorId": "fixture-union",
                   "executorIds": ["fixture-union"], "participantIds": [], "done": False}
    with patch("requests.post", return_value=Mock(status_code=200, json=lambda: {"taskId": "fixture-new-todo"})) as post:
        operation = submit_personal_todo(conn, lease, own_todo, todo_plan, admitted=True)
        assert operation is not None
        assert submit_personal_todo(conn, lease, own_todo, todo_plan, admitted=True) is None
        post.assert_called_once()
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (todo_task,))
    with patch("requests.get", side_effect=(Mock(status_code=503),
                                           Mock(status_code=200, json=lambda: todo_detail))) as get, \
            patch("requests.post") as post:
        def resume_todo():
            return process_todo_write(conn, *actor.scope[:2], todo_cipher,
                                      lambda subject: own_todo if subject == actor else None,
                                      admitted=True, pilot_actor=actor.actor)
        assert resume_todo() == todo_task
        assert resume_todo() is None
        conn.execute("UPDATE jobs SET available_at=clock_timestamp() WHERE task_id=%s", (todo_task,))
        assert resume_todo() == todo_task
        assert get.call_count == 2
        post.assert_not_called()
    with patch.object(sender, "send_todo_verified", return_value=("ACCEPTED", "fixture-todo-reply")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender)
        send.assert_called_once_with(actor.actor)
    print("Personal todo kept one dispatch, resumed read-only retry and queued one private verified reply")
    todo_unknown = receive(conn, InboundEvent(*actor.scope[:2], "test-todo-timeout", actor.actor,
                                             "test-conversation", "private", TODO_COMMAND))
    with conn.transaction():
        lease = claim(conn, *actor.scope[:2], command=TODO_COMMAND)
        assert lease.task_id == todo_unknown
        offer = offer_write(conn, lease, todo_plan, credential_ref, todo_cipher)
        assert confirm_write(conn, actor, "test-conversation", todo_plan, offer)
    with patch("requests.post", side_effect=requests.Timeout) as post, patch("requests.get") as get:
        assert resume_todo() == todo_unknown
        assert resume_todo() is None
        post.assert_called_once()
        get.assert_not_called()
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (todo_unknown,)).fetchone() == ("UNKNOWN",)
    with patch.object(sender, "send_todo_outcome", return_value=("ACCEPTED", "fixture-todo-uncertain")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender)
        send.assert_called_once_with(actor.actor, "todo_unknown_v1")
    print("Personal todo timeout queued one uncertain private outcome")
    doc_cipher = CredentialCipher(base64.b64encode(os.urandom(32)).decode())
    doc_pilot = DocumentPilot(actor.actor, "fixture-doc-scope", doc_cipher)
    doc_handler = InboxHandler(binding, runtime_dsn, authorization_enabled=True, document_pilot=doc_pilot)
    doc_event = dict(event, msgId="test-doc-search", text={"content": "/find-doc synthetic query"})
    doc_task = doc_handler.persist(BOT_TOPIC, doc_event)
    assert doc_task is not None and doc_handler.persist(BOT_TOPIC, doc_event) == doc_task
    with patch("requests.post", side_effect=(
        Mock(status_code=200, json=lambda: {"accessToken": "fixture-app-token"}),
        Mock(status_code=200, json=lambda: {"errcode": 0, "result": {"userid": actor.actor, "contact_type": 0}}),
    )), patch("requests.get", side_effect=(
        Mock(status_code=200, json=lambda: {"unionId": "fixture-union"}),
        Mock(status_code=200, json=lambda: {"hasMore": False, "docs": [{
            "nodeBO": {"nodeId": "fixture-doc-node", "originName": "Synthetic document"},
            "workspaceBO": {"workspaceId": doc_pilot.workspace},
        }]}),
        Mock(status_code=200, json=lambda: {"node": {
            "nodeId": "fixture-doc-node", "workspaceId": doc_pilot.workspace, "permissionRole": "READER",
        }}),
    )):
        assert process_document_search(conn, oauth, doc_pilot) == doc_task
    with patch("eureka.tools.gateway.resolve_employee_union_id", return_value="fixture-union"), patch(
        "requests.get", return_value=Mock(status_code=200, json=lambda: {"node": {
            "nodeId": "fixture-doc-node", "workspaceId": doc_pilot.workspace, "permissionRole": "READER",
        }}),
    ), patch.object(sender, "send_document_reply",
                      return_value=("ACCEPTED", "fixture-doc-receipt")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender, document_pilot=doc_pilot, oauth=oauth)
        recipient, preview = send.call_args.args
        assert recipient == actor.actor and "Synthetic document" in preview
    assert conn.execute("SELECT count(*) FROM eureka_secrets.document_payloads").fetchone() == (0,)
    print("Private document query used the delegated gateway and one encrypted outbox reply")
    revoke_event = dict(event, msgId="test-revoke", text={"content": "/revoke"})
    revoke_task = doc_handler.persist(BOT_TOPIC, revoke_event)
    assert revoke_task is not None and doc_handler.persist(BOT_TOPIC, revoke_event) == revoke_task
    assert process_revocation(conn, *actor.scope[:2]) == revoke_task
    assert process_revocation(conn, *actor.scope[:2]) is None
    with patch.object(sender, "send_revocation", return_value=("ACCEPTED", "fixture-revoke-receipt")) as send:
        assert deliver_one(conn, *actor.scope[:2], sender)
        send.assert_called_once_with(actor.actor)
    try:
        cipher.read_active(conn, actor)
    except PermissionError:
        pass
    else:
        raise AssertionError("Revoked credential remained readable")
    event["msgId"] = "test-revoked-model-profile"
    event["text"] = {"content": "/ask synthetic directory question"}
    denied_task = accept_callback(conn, binding, BOT_TOPIC, event, authorization_enabled=True,
                                  profile_enabled=True, model_cipher=prompt_cipher)
    with patch("requests.post") as model_request, patch("requests.get") as directory_request:
        assert process_model_query(conn, *actor.scope[:2], cipher, planner, prompt_cipher) == denied_task
        model_request.assert_not_called()
        directory_request.assert_not_called()
    assert conn.execute("SELECT result_code FROM self_profile_checks WHERE task_id=%s", (denied_task,)).fetchone() == (
        "CredentialRevoked",
    )
    assert conn.execute("SELECT count(*) FROM eureka_secrets.model_questions").fetchone() == (0,)
print("Synthetic Stream replay, authorization, and credential revocation passed")
print("Self-profile gateway and private outbox passed with simulated DingTalk HTTP")
print("Model tool selection passed with separate simulated model and DingTalk responses")
print("Revoked grant blocked model and DingTalk calls before dispatch")

with psycopg.connect(dsn, user="eureka_smoke_runtime", autocommit=True) as conn:
    event["msgId"] = "test-help"
    event["text"] = {"content": "/help"}
    help_task = accept_callback(conn, binding, BOT_TOPIC, event)
    with conn.transaction():
        first = claim(conn, *actor.scope[:2], command="help")
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (help_task,))
    with conn.transaction():
        current = claim(conn, *actor.scope[:2], command="help")
    assert current.task_id == first.task_id == help_task and current.token != first.token
    try:
        with conn.transaction():
            finish_with_reply(conn, first, template="help_v1")
    except PermissionError:
        pass
    else:
        raise AssertionError("Expired worker completed a reclaimed job")
    with conn.transaction():
        finish_with_reply(conn, current, template="help_v1")
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (help_task,)).fetchone() == (1,)
print("Expired lease recovery and stale-worker fencing passed")

todo = OwnTodoSource(actor, "fixture-union", "fixture-user-token", lambda: True)
todo_body = {"id": "fixture-task", "subject": "Synthetic todo", "creatorId": "fixture-union",
             "executorIds": ["fixture-union"], "participantIds": [], "done": False}
with patch("requests.get", return_value=Mock(status_code=200, json=lambda: todo_body)) as get:
    assert todo.read_back(Principal(*actor.scope[:2], "employee-b"), "fixture-task", "Synthetic todo").status == "denied"
    get.assert_not_called()
    assert todo.read_back(actor, "fixture-task", "Synthetic todo").status == "ok"
    assert get.call_args.args[0].endswith("/v1.0/todo/users/fixture-union/tasks/fixture-task")
    todo_body["participantIds"] = ["employee-b"]
    assert todo.read_back(actor, "fixture-task", "Synthetic todo").status == "mismatch"
print("Candidate personal todo detail checked receipt, owner and caller against simulated HTTP")

query = parse_query({
    "kind": "group", "name": "synthetic team", "timezone": "America/New_York",
    "from_date": "2026-03-08", "until_date": "2026-03-09",
})
assert query.dates.end_utc - query.dates.start_utc == timedelta(hours=23)

class Groups:
    def search(self, actor, query, cursor):
        candidate = Candidate(actor.tenant, actor.installation, query.kind, "visible", query.name)
        hidden = Candidate(actor.tenant, actor.installation, query.kind, "hidden", query.name)
        return Page((candidate, hidden), complete=True)

    def visible(self, actor, candidate):
        return candidate.ref == "visible"

resolution = resolve_entities(Groups(), actor, query)
assert resolution.status == "resolved" and [item.ref for item in resolution.candidates] == ["visible"]
print("Calendar timezone and authorized entity resolution passed")

calendar = OwnCalendarSource(actor, "fixture-user", "fixture-calendar", "fixture-token", lambda: True)
scheduled = {"id": "fixture-event", "summary": "Synthetic event", "isAllDay": False,
             "start": {"dateTime": "2026-03-08T10:00:00-04:00"},
             "end": {"dateTime": "2026-03-08T11:00:00-04:00"}}
with patch("requests.get", return_value=Mock(status_code=200, json=lambda: {"events": [scheduled]})) as http:
    result = calendar.list_events(actor, query.dates)
    assert result.status == "ok" and result.events[0].start.hour == 14
    assert calendar.list_events(Principal(actor.tenant, actor.installation, "employee-b"), query.dates).status == "denied"
    http.assert_called_once()
print("Own calendar UTC conversion and actor fencing passed with simulated HTTP")

scope = SearchScope(actor.tenant, actor.installation, "document", "synthetic-workspace")
request = SearchRequest(scope, keyword="synthetic")
item = Evidence(scope, "visible-doc")
source = Mock()
source.authorized.return_value = True
source.visible.side_effect = lambda principal, item: item.resource_ref == "visible-doc"
source.search.side_effect = (RetrievalPage((item,), "next"), RetrievalPage(status="unavailable"))
result = retrieve(source, actor, request)
assert result.status == "partial" and result.items == (item,)
source.authorized.side_effect = (True, False)
source.search.side_effect = (RetrievalPage((item,), complete=True),)
result = retrieve(source, actor, request)
assert result.status == "denied" and not result.items
print("Scoped retrieval coverage and grant recheck passed with synthetic data")

source.reset_mock()
context = assemble_private_context(source, actor, request, conversation="group")
assert context.action == "private_required" and not source.mock_calls
source.authorized.side_effect = None
source.search.side_effect = (RetrievalPage((item,), complete=True),)
context = assemble_private_context(source, actor, request, conversation="private")
assert context.retrieval_status == "ok" and context.citations([1])[0].evidence == item
try:
    context.citations([2])
except ValueError:
    pass
else:
    raise AssertionError("Context accepted an unknown citation")
print("Private context and citation bounds passed with synthetic data")

document = {
    "nodeBO": {"nodeId": "synthetic-node", "originName": "Synthetic result"},
    "workspaceBO": {"workspaceId": scope.container_ref},
}
doc_source = WorkspaceDocumentSource(actor, scope, "fixture-operator", "fixture-doc-token",
                                    lambda: True, lambda candidate: candidate.resource_ref == "synthetic-node")
response = Mock(status_code=200, json=lambda: {"docs": [document], "hasMore": False})
with patch("requests.get", return_value=response) as http:
    result = retrieve(doc_source, actor, request)
    assert result.status == "ok" and [item.resource_ref for item in result.items] == ["synthetic-node"]
    assert http.call_args.args[0] == "https://api.dingtalk.com/v1.0/doc/docs"
    assert http.call_args.kwargs["params"]["workspaceId"] == scope.container_ref
    document["workspaceBO"]["workspaceId"] = "another-workspace"
    result = retrieve(doc_source, actor, request)
    assert result.status == "unavailable" and not result.items
print("Document OpenAPI response scope and delegated lookup passed with simulated HTTP")
"""

SECURITY = {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
            "capabilities": {"drop": ["ALL"]}}

BACKUP_POSTGRES = """
while [ ! -e /test/done ]; do
    if [ -e /test/restore-request ] && [ ! -e /test/restore-done ]; then
        pg_dump -U postgres -h 127.0.0.1 -Fc -f /database/fixture.dump postgres
        createdb -U postgres -h 127.0.0.1 eureka_restore_fixture
        pg_restore -U postgres -h 127.0.0.1 --exit-on-error --no-owner --no-privileges \
            -d eureka_restore_fixture /database/fixture.dump
        psql -U postgres -h 127.0.0.1 -v ON_ERROR_STOP=1 -d eureka_restore_fixture \
            -c 'UPDATE installations SET active=false'
        touch /test/restore-done
    fi
    sleep 1
done
"""

BACKUP_CHECK = """
from pathlib import Path
from eureka.apps.grant_runtime import grant_runtime as grant_restored_runtime

with psycopg.connect(runtime_dsn, autocommit=True) as source:
    pending = receive(source, InboundEvent(*actor.scope[:2], "restore-pending-help", actor.actor,
                                          "test-conversation", "private", "help"))
Path("/test/restore-request").touch()
for _ in range(30):
    if Path("/test/restore-done").exists():
        break
    time.sleep(1)
else:
    raise AssertionError("Isolated restore did not complete")

restored_owner = "postgresql://postgres@127.0.0.1/eureka_restore_fixture"
restored_runtime = "postgresql://eureka_smoke_runtime@127.0.0.1/eureka_restore_fixture"
with psycopg.connect(dsn) as source, psycopg.connect(restored_owner) as restored:
    assert source.execute("SELECT version_num FROM alembic_version").fetchone() == restored.execute(
        "SELECT version_num FROM alembic_version").fetchone()
    assert restored.execute("SELECT count(*) FROM write_operations WHERE status='UNKNOWN'").fetchone()[0] >= 1
    assert restored.execute("SELECT count(*) FROM write_operations WHERE status='VERIFIED'").fetchone()[0] >= 1
    assert restored.execute("SELECT count(*) FROM reply_outbox WHERE template='todo_unknown_v1'").fetchone() == (1,)
    assert is_active_installation(source, *actor.scope[:2])
    grant_restored_runtime(restored, "eureka_smoke_runtime")
with psycopg.connect(restored_runtime) as restored:
    assert not is_active_installation(restored, *actor.scope[:2])
    assert restored.execute("SELECT status FROM tasks WHERE task_id=%s", (pending,)).fetchone() == ("QUEUED",)
    assert claim(restored, *actor.scope[:2], command="help") is None
    assert restored.execute(
        "SELECT has_column_privilege(current_user,'installations','active','UPDATE')"
    ).fetchone() == (False,)
print("Isolated PostgreSQL archive restored ledger and outbox; inactive installation fenced pending work")
"""


def render(image, node, postgres_image, *, backup_restore=False, queue_load=False):
    prefix = "eureka-v2-restore" if backup_restore else "eureka-v2-db-smoke"
    postgres = POSTGRES_START
    smoke = SMOKE
    if backup_restore:
        postgres = postgres.replace("while [ ! -e /test/done ]; do sleep 1; done", BACKUP_POSTGRES)
        smoke += BACKUP_CHECK
    if queue_load:
        prefix = "eureka-v2-queue-load"
        smoke += "\n" + Path(__file__).with_name("e014_queue.py").read_text() + """
load_binding = StreamBinding("fixture-load-org", "fixture-load-install", "fixture-load-bot")
with psycopg.connect(dsn) as conn:
    conn.execute("INSERT INTO installations (tenant_id, installation_id, active) VALUES (%s,%s,true)",
                 (load_binding.tenant_id, load_binding.installation_id))
print("Queue load:", json.dumps(run_queue_load(runtime_dsn, load_binding), sort_keys=True))
"""
    return {
        "apiVersion": "batch/v1", "kind": "Job",
        "metadata": {"name": f"{prefix}-{image.rsplit(':', 1)[-1][:12]}"},
        "spec": {
            "backoffLimit": 0, "activeDeadlineSeconds": 150,
            "ttlSecondsAfterFinished": 3600,
            "template": {"spec": {
                "nodeSelector": {"kubernetes.io/hostname": node},
                "restartPolicy": "Never", "automountServiceAccountToken": False,
                "securityContext": {"runAsNonRoot": True, "fsGroup": 70, "seccompProfile": {"type": "RuntimeDefault"}},
                "containers": [
                    {
                        "name": "postgres", "image": postgres_image, "imagePullPolicy": "Never",
                        "command": ["/bin/sh", "-ec", postgres],
                        "securityContext": SECURITY | {"runAsUser": 70},
                        "volumeMounts": [{"name": "postgres-data", "mountPath": "/database"},
                                         {"name": "control", "mountPath": "/test"}],
                    },
                    {
                        "name": "check", "image": image, "imagePullPolicy": "Never",
                        "command": ["/bin/sh", "-ec",
                                    "trap 'touch /test/done' EXIT\n/app/.venv/bin/python - <<'PY'\n" + smoke + "\nPY"],
                        "securityContext": SECURITY | {"runAsUser": 65532},
                        "volumeMounts": [{"name": "control", "mountPath": "/test"}],
                    },
                ],
                "volumes": [{"name": "control", "emptyDir": {}}, {"name": "postgres-data", "emptyDir": {}}],
            }},
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image", required=True, help="Preloaded V2 image pinned by digest")
    parser.add_argument("--node", required=True)
    parser.add_argument("--postgres-image", default="docker.io/library/postgres:16-alpine",
                        help="Preloaded Alpine PostgreSQL image, with postgres UID 70")
    scenarios = parser.add_mutually_exclusive_group()
    scenarios.add_argument("--backup-restore", action="store_true", help="Restore the synthetic database in isolation")
    scenarios.add_argument("--queue-load", action="store_true", help="Measure synthetic inbox and reply concurrency")
    args = parser.parse_args()
    if not re.fullmatch(r"[^@\s]+@sha256:[a-f0-9]{64}", args.image):
        parser.error("--image must be pinned by SHA-256 digest")
    print(json.dumps(render(args.image, args.node, args.postgres_image,
                            backup_restore=args.backup_restore, queue_load=args.queue_load)))


if __name__ == "__main__":
    main()
