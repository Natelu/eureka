"""PostgreSQL integration tests for C05/C06 and encrypted private lookup replies."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

from alembic import command
from alembic.config import Config
import psycopg
import pytest

from model_http import lookup_planner, single_read_review
from eureka.agent.planner import ChatPlanner
from eureka.apps.grant_runtime import grant_runtime
from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import (
    Principal, begin_authorization, complete_authorization, process_revocation,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DwsMcpSettings,
    IM_MCP_URL,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.integrations.dingtalk.dws_contacts import ContactSearchResult
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.model_query import process_model_query
from eureka.tools.group_tools import GROUP_SEARCH
from eureka.tools.profile_tools import CONTACT_SEARCH
from eureka.workplace.entities import Candidate, Resolution

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_contacts"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri)
            cfg = Config("alembic.ini")
            command.upgrade(cfg, "head")
            # Exercise 0033 downgrade/upgrade round-trip explicitly.
            command.downgrade(cfg, "0032_delegated_refresh_tokens")
            command.upgrade(cfg, "head")
            yield uri
            with psycopg.connect(uri) as conn:
                conn.execute("TRUNCATE installations CASCADE")
            command.downgrade(cfg, "base")
    finally:
        server.cleanup()


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute("TRUNCATE installations CASCADE")
        connection.execute("INSERT INTO installations VALUES ('T', 'I', true)")
        yield connection


def _cipher(byte=b"c"):
    return CredentialCipher(b64encode(byte * 32).decode())


def _oauth(dsn, cipher):
    return OAuthSettings(
        StreamBinding("T", "I", "bot"), REDIRECT, "app-id", "app-secret", dsn, cipher,
    )


def _grant_employee(conn, principal: Principal, cipher: CredentialCipher, *,
                    access: str, refresh: str | None = None,
                    expires_at: datetime | None = None):
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation,
        f"auth-{principal.actor}-{uuid4().hex[:8]}",
        principal.actor, "dm-" + principal.actor, "private", "authorize",
    ))
    state = begin_authorization(conn, principal, task_id, REDIRECT)
    ref = uuid4()
    exp = expires_at or (datetime.now(timezone.utc) + timedelta(hours=2))
    complete_authorization(
        conn, principal, state, REDIRECT, ref, exp,
        sealed_token=cipher.seal(principal, ref, access),
        sealed_refresh=cipher.seal_refresh(principal, ref, refresh) if refresh else None,
    )
    return ref


def _json_resp(payload, *, status=200):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=status,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(side_effect=lambda **_: iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def _mcp_resp(req_id, inner):
    return _json_resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}]},
    })


def test_contact_search_end_to_end_disambiguation_ab_isolation_and_revoke(conn, database, monkeypatch):
    import requests

    cipher = _cipher(b"1")
    q_cipher = _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A", "B"}))

    _grant_employee(conn, ACTOR_A, cipher, access="tok-a", refresh="ref-a")
    _grant_employee(conn, ACTOR_B, cipher, access="tok-b", refresh="ref-b")

    # Verify runtime role receives SELECT/INSERT/DELETE on contact_read_replies
    role_name = f"eureka_c05_rt_{uuid4().hex[:6]}"
    conn.execute(f"CREATE ROLE {role_name} LOGIN PASSWORD 'pw'")
    try:
        grant_runtime(conn, role_name)
        priv = conn.execute("""
            SELECT has_table_privilege(%s, 'eureka_secrets.contact_read_replies', 'SELECT, INSERT, DELETE'),
                   has_table_privilege(%s, 'eureka_secrets.contact_read_replies', 'UPDATE')
        """, (role_name, role_name)).fetchone()
        assert priv == (True, False)
    finally:
        conn.execute(f"REASSIGN OWNED BY {role_name} TO current_user")
        conn.execute(f"DROP OWNED BY {role_name}")
        conn.execute(f"DROP ROLE {role_name}")

    # Mock DWS MCP: A sees two 李明 (研发一部 / 运营部), B only sees 运营部的李明 (研发一部 hidden from B)
    def fake_get(url, *, headers=None, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        if headers.get("x-user-access-token") in {"tok-a", "tok-b"}:
            return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})
        return _json_resp({"success": False}, status=401)

    def fake_post(url, *, headers=None, json=None, **kwargs):
        assert url == DEFAULT_CONTACT_MCP_URL
        tok = headers.get("x-user-access-token")
        req_id = json["id"]
        tool = json["params"]["name"]
        if tool == "get_current_user_profile":
            staff = "A" if tok == "tok-a" else "B"
            return _mcp_resp(req_id, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": staff}}]})
        if tool == "search_user_by_key_word":
            return _mcp_resp(req_id, {"userId": ["emp-1", "emp-2"]})
        if tool == "get_user_info_by_user_ids":
            if tok == "tok-a":
                return _mcp_resp(req_id, {"success": True, "result": [
                    {"orgEmployeeModel": {"orgUserId": "emp-1", "orgUserName": "李明", "depts": [{"deptName": "研发一部"}]}},
                    {"orgEmployeeModel": {"orgUserId": "emp-2", "orgUserName": "李明", "depts": [{"deptName": "运营部"}]}},
                ]})
            # For B, emp-1 is hidden (stub object) and only emp-2 is visible
            return _mcp_resp(req_id, {"success": True, "result": [
                {"orgEmployeeModel": {"positions": None, "depts": None}},
                {"orgEmployeeModel": {"orgUserId": "emp-2", "orgUserName": "李明", "depts": [{"deptName": "运营部"}]}},
            ]})
        raise AssertionError(f"unexpected tool {tool}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)

    planner = lookup_planner(CONTACT_SEARCH, {"name": "李明"}, "contacts")

    delivered: list[tuple[str, str]] = []
    sender = SimpleNamespace(
        send_contact_read_result=lambda emp, msg: (delivered.append((emp, msg)) or ("ACCEPTED", f"rcpt-{emp}")),
        send_revocation=lambda emp: ("ACCEPTED", f"rev-{emp}"),
    )

    # 1. Actor A asks -> clarify with two departments
    task_a = receive(conn, InboundEvent("T", "I", "msg-a-1", "A", "dm-A", "private", "model_query"),
                     question="帮我找李明", cipher=q_cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws) == task_a
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors) is True
    assert len(delivered) == 1
    assert delivered[0][0] == "A"
    assert "多位" in delivered[0][1]
    assert "研发一部" in delivered[0][1]
    assert "运营部" in delivered[0][1]

    # 2. Actor B asks -> resolved with ONLY 运营部 (emp-1 hidden from B)
    task_b = receive(conn, InboundEvent("T", "I", "msg-b-1", "B", "dm-B", "private", "model_query"),
                     question="帮我找李明", cipher=q_cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws) == task_b
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors) is True
    assert len(delivered) == 2
    assert delivered[1][0] == "B"
    assert "唯一匹配" in delivered[1][1]
    assert "运营部" in delivered[1][1]
    assert "研发一部" not in delivered[1][1]

    # 3. Revoke A after staging reply -> clears contact_read_replies and blocks delivery
    task_a2 = receive(conn, InboundEvent("T", "I", "msg-a-2", "A", "dm-A", "private", "model_query"),
                      question="帮我找李明", cipher=q_cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws) == task_a2
    assert conn.execute("SELECT count(*) FROM eureka_secrets.contact_read_replies WHERE task_id=%s", (task_a2,)).fetchone()[0] == 1

    receive(conn, InboundEvent("T", "I", "rev-a-1", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    assert conn.execute("SELECT count(*) FROM eureka_secrets.contact_read_replies WHERE task_id=%s", (task_a2,)).fetchone()[0] == 0

    # Deliver pending outbox rows: contact_read_v1 for revoked A must NOT send any contact content
    before_count = len(delivered)
    while deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors):
        pass
    assert len(delivered) == before_count


def test_group_search_private_delivery_isolated_by_org_employee_and_revocation(conn, database, monkeypatch):
    import requests

    cipher = _cipher(b"1")
    question_cipher = _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A", "B"}), group_search_enabled=True)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    search_tokens = []
    delivered = []

    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            if review := single_read_review(json, {"groups"}):
                return _json_resp(review)
            assert GROUP_SEARCH.name in {tool["function"]["name"] for tool in json["tools"]}
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "function": {"name": GROUP_SEARCH.name, "arguments": '{"name":"测试评审"}'},
            }]}}]})
        token = headers["x-user-access-token"]
        if url == DEFAULT_CONTACT_MCP_URL:
            assert json["params"]["name"] == "get_current_user_profile"
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {
                "corpId": "T", "orgUserId": token.removeprefix("token-"),
            }}]})
        assert url == IM_MCP_URL
        assert json["params"]["name"] == "search_groups"
        assert json["params"]["arguments"]["groupType"] == "INTERNAL"
        search_tokens.append(token)
        rows = [
            {"corpId": "T", "openConversationId": "cid-shared", "title": "测试评审群", "memberCount": 3},
            {"corpId": "foreign", "openConversationId": "cid-foreign", "title": "测试评审外部群"},
        ]
        if token == "token-A":
            rows.append({"corpId": "T", "openConversationId": "cid-only-a", "title": "测试评审群", "memberCount": 8})
        return _mcp_resp(json["id"], {"result": {"groups": rows, "hasMore": False}})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    sender = SimpleNamespace(
        send_group_read_result=lambda actor, message: (delivered.append((actor, message)) or ("ACCEPTED", "receipt")),
        send_revocation=lambda actor: ("ACCEPTED", "revoke-receipt"),
    )

    def enqueue(actor, message_id):
        task_id = receive(conn, InboundEvent("T", "I", message_id, actor, "dm-" + actor, "private", "model_query"),
                          question="帮我找测试评审群", cipher=question_cipher)
        assert process_model_query(conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws) == task_id
        return task_id

    for actor in ("A", "B"):
        enqueue(actor, "search-" + actor)
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, group_search_actors=dws.actors)

    assert search_tokens == ["token-A", "token-B"]
    assert [actor for actor, _ in delivered] == ["A", "B"]
    assert "8 人" in delivered[0][1] and "8 人" not in delivered[1][1]
    assert all("3 人" in message and "外部群" not in message and "cid-" not in message for _, message in delivered)

    enqueue("B", "queued-before-disable")
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, group_messages_actors=dws.actors)
    assert len(delivered) == 2

    # Before group_kind, either branch could enqueue a group_read_v1 reply.
    # Only the union of all possible data permissions is sufficient for those rows.
    for suffix, messages, documents in [
        ("one-capability", False, False), ("both-group-capabilities", True, False),
        ("all-capabilities", True, True),
    ]:
        task = enqueue("B", "legacy-" + suffix)
        legacy_body = cipher.seal_contact_reply(ACTOR_B, task, "旧版群回复")
        conn.execute("UPDATE eureka_secrets.contact_read_replies SET group_kind=NULL, ciphertext=%s WHERE task_id=%s",
                     (legacy_body, task))
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, group_search_actors=dws.actors,
                           group_messages_actors=dws.actors if messages else (),
                           doc_search_actors=dws.actors if documents else ())
        assert len(delivered) == (3 if messages and documents else 2)
    assert delivered.pop() == ("B", "旧版群回复")

    revoked_task = enqueue("A", "revoked-search")
    assert conn.execute("SELECT count(*) FROM eureka_secrets.contact_read_replies WHERE task_id=%s",
                        (revoked_task,)).fetchone()[0] == 1
    receive(conn, InboundEvent("T", "I", "revoke-A", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    while deliver_one(conn, "T", "I", sender, oauth=oauth, group_search_actors=dws.actors):
        pass
    assert len(delivered) == 2


def test_direct_group_lookup_when_disabled_replies_without_contact_or_model_call(conn, database):
    pytest.skip("obsolete legacy disabled-group fast path removed by unified Agent Loop refactor (d1483be)")
    cipher = _cipher(b"1")
    question_cipher = _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}), group_search_enabled=False)
    planner = Mock(spec=ChatPlanner)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    task_id = receive(conn, InboundEvent("T", "I", "disabled-group", "A", "dm-A", "private", "model_query"),
                      question="找群：示例测试团队", cipher=question_cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws) == task_id
    planner.plan_tool.assert_not_called()
    sender = Mock()
    sender.send_group_read_result.return_value = "ACCEPTED", "receipt"
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors)
    sender.send_group_read_result.assert_called_once_with("A", "当前账号暂未开通找群功能。你可以发送 /help 查看可用功能。")
    sender.send_contact_read_result.assert_not_called()


@pytest.mark.parametrize(("tool", "kind", "name", "query", "gateway", "stage", "send"), [
    (CONTACT_SEARCH, "person", "李明", "帮我找李明", "search_org_contacts", "stage_contact_reply",
     "send_contact_read_result"),
    (GROUP_SEARCH, "group", "测试评审群", "帮我找测试评审群", "search_visible_groups", "stage_group_reply",
     "send_group_read_result"),
])
@pytest.mark.parametrize("scenario", ["saved", "interrupted", "grant_changed"])
def test_directory_checkpoint_worker_takeover(conn, database, monkeypatch, tool, kind, name, query, gateway,
                                             stage, send, scenario):
    import requests

    cipher, question_cipher = _cipher(b"1"), _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}), group_search_enabled=True)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    task = receive(conn, InboundEvent("T", "I", "lookup", "A", "dm-A", "private", "model_query"),
                   question=query, cipher=question_cipher)
    initial = _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
        "type": "function", "function": {"name": tool.name, "arguments": json.dumps({"name": name})},
    }]}}]})

    def choose(*args, json, **kwargs):
        review = single_read_review(json, {"contacts" if kind == "person" else "groups"})
        return _json_resp(review) if review else initial

    model = Mock(side_effect=choose)
    monkeypatch.setattr(requests, "post", model)

    hint = "合成部门或人数提示"
    result = Resolution("resolved", (Candidate("T", "I", kind, "private-candidate", name, hint),))
    lookup = Mock(return_value=ContactSearchResult(result) if kind == "person" else result)
    monkeypatch.setattr(f"eureka.tasks.agent_directory.{gateway}", lookup)

    def run(connection):
        return process_model_query(connection, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws)

    error = RuntimeError("synthetic worker interruption")
    with monkeypatch.context() as interrupted:
        if scenario == "interrupted":
            lookup.side_effect = error
        else:
            interrupted.setattr(f"eureka.tasks.model_query.{stage}", Mock(side_effect=error))
        with pytest.raises(RuntimeError, match="synthetic worker interruption"):
            run(conn)

    started, sealed = conn.execute("""
        SELECT observation_started, observation_ciphertext FROM eureka_secrets.agent_model_steps WHERE task_id=%s AND step_no=1
    """, (task,)).fetchone()
    assert started
    if scenario == "interrupted":
        assert sealed is None
    else:
        assert sealed and hint.encode() not in sealed and b"private-candidate" not in sealed

    if scenario == "grant_changed":
        _grant_employee(conn, ACTOR_A, cipher, access="new-token-A")
    lookup.side_effect = AssertionError("directory lookup must not be replayed")
    conn.execute("UPDATE jobs SET lease_until=clock_timestamp() WHERE task_id=%s", (task,))
    with psycopg.connect(database, autocommit=True) as resumed:
        assert run(resumed) == task
    assert model.call_count == (1 if scenario == "interrupted" else 2)
    lookup.assert_called_once()

    status, = conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone()
    assert status == ("SUCCEEDED" if scenario == "saved" else "FAILED")
    sender = Mock()
    send_result = getattr(sender, send)
    send_result.return_value = "ACCEPTED", "receipt"
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws.actors, group_search_actors=dws.actors)
    if scenario == "grant_changed":
        send_result.assert_not_called()
    else:
        send_result.assert_called_once()
        actor, reply = send_result.call_args.args
        assert actor == "A" and "private-candidate" not in reply
        if scenario == "saved":
            assert name in reply and hint in reply
        else:
            assert "请稍后重试" in reply and hint not in reply
