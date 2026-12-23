"""PostgreSQL integration tests for E-004 refresh rotation and direct DWS MCP isolation."""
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

from model_http import lookup_planner
from eureka.tools.todo_tools import TODO_LIST
from eureka.apps.grant_runtime import grant_runtime
from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import (
    Principal, begin_authorization, complete_authorization, discard_expired_personal_grants, process_revocation,
    refresh_personal_grant, revoke,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.dws_mcp import (
    COVERAGE_PERSONAL_ORG_DELEGATED,
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DEFAULT_TODO_MCP_URL,
    DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.model_query import process_model_query
from eureka.tools.gateway import (
    read_todo_dws_mcp_pilot,
    read_todo_pilot,
    resolve_active_delegated_token,
    search_org_contacts_dws_mcp_pilot,
)

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_dws"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri)
            cfg = Config("alembic.ini")
            command.upgrade(cfg, "head")
            # Exercise 0032 downgrade/upgrade round-trip explicitly.
            command.downgrade(cfg, "0031_batch_selections")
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


def _cipher(byte=b"k"):
    return CredentialCipher(b64encode(byte * 32).decode())


def _oauth(dsn, cipher):
    return OAuthSettings(
        StreamBinding("T", "I", "bot"), REDIRECT, "app-id", "app-secret", dsn, cipher,
    )


def _grant_employee(conn, principal: Principal, cipher: CredentialCipher, *,
                    access: str, refresh: str | None = None,
                    expires_at: datetime | None = None, event_key: str | None = None):
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation,
        event_key or f"auth-{principal.actor}-{uuid4().hex[:8]}",
        principal.actor, "private",
    ))
    state = begin_authorization(conn, principal, task_id, REDIRECT)
    ref = uuid4()
    exp = expires_at or (datetime.now(timezone.utc) + timedelta(hours=2))
    sealed_access = cipher.seal(principal, ref, access)
    sealed_refresh = cipher.seal_refresh(principal, ref, refresh) if refresh is not None else None
    complete_authorization(
        conn, principal, state, REDIRECT, ref, exp,
        sealed_token=sealed_access, sealed_refresh=sealed_refresh,
    )
    return ref


def _mock_http(payload, *, status=200):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=status,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(side_effect=lambda **_: iter([text.encode("utf-8")])),
        json=lambda: payload,
        close=Mock(),
    )


def _mcp_reply(req_id, inner_payload):
    return _mock_http({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(inner_payload, ensure_ascii=False)}],
        },
    })


def test_refresh_rotation_and_revocation_race(conn, database, monkeypatch):
    cipher = _cipher()
    oauth = _oauth(database, cipher)
    # A provider token can expire while the local personal grant is still active.
    ref = _grant_employee(
        conn, ACTOR_A, cipher,
        access="expired-access-a", refresh="refresh-a-1",
    )
    idle_deadline = conn.execute("""
        UPDATE personal_grants SET expires_at=clock_timestamp()-interval '1 minute',
            idle_expires_at=clock_timestamp()+interval '30 minutes'
        WHERE credential_ref=%s RETURNING idle_expires_at
    """, (ref,)).fetchone()[0]

    def fake_post(url, **kwargs):
        if url.endswith("/v1.0/oauth2/userAccessToken"):
            assert kwargs["json"]["grantType"] == "refresh_token"
            assert kwargs["json"]["refreshToken"] == "refresh-a-1"
            return _mock_http({
                "corpId": "T", "expireIn": 7200,
                "accessToken": "rotated-access-a", "refreshToken": "refresh-a-2",
            })
        if url.endswith("/v1.0/oauth2/accessToken"):
            return _mock_http({"accessToken": "app-token"})
        if url.endswith("/topapi/user/getbyunionid"):
            return _mock_http({"errcode": 0, "result": {"userid": "A", "contact_type": 0}})
        raise AssertionError(f"unexpected POST {url}")

    post = Mock(side_effect=fake_post)
    get = Mock(return_value=_mock_http({"unionId": "u-A"}))
    monkeypatch.setattr("requests.post", post)
    monkeypatch.setattr("requests.get", get)

    with pytest.raises(PermissionError, match="replaced"):
        resolve_active_delegated_token(conn, oauth, ACTOR_A, expected_ref=uuid4())
    stale_ref = uuid4()
    dws = DwsMcpSettings(oauth.binding, frozenset({"A"}))
    assert read_todo_dws_mcp_pilot(conn, oauth, dws, ACTOR_A, expected_ref=stale_ref).status == "denied"
    assert read_todo_pilot(conn, oauth, ACTOR_A, pilot_actor="A", expected_ref=stale_ref).status == "denied"
    contacts = search_org_contacts_dws_mcp_pilot(conn, oauth, dws, ACTOR_A, "合成同事", expected_ref=stale_ref)
    assert contacts.resolution.status == "denied"
    post.assert_not_called()
    get.assert_not_called()

    got_ref, got_token = resolve_active_delegated_token(conn, oauth, ACTOR_A, expected_ref=ref)
    assert got_ref == ref and got_token == "rotated-access-a"

    # Stored secrets rotated in place under the same credential_ref.
    stored_ref, stored_exp, stored_access, stored_refresh = cipher.read_delegated_grant(conn, ACTOR_A)
    assert stored_ref == ref
    assert stored_access == "rotated-access-a"
    assert stored_refresh == "refresh-a-2"
    assert stored_exp > datetime.now(timezone.utc) + timedelta(hours=1)
    assert conn.execute("SELECT idle_expires_at FROM personal_grants WHERE credential_ref=%s", (ref,)).fetchone() == (
        idle_deadline,
    )

    # Revocation wins: refresh_personal_grant never resurrects a revoked grant.
    revoke(conn, ACTOR_A)
    assert refresh_personal_grant(
        conn, ACTOR_A, ref, datetime.now(timezone.utc) + timedelta(hours=2),
        sealed_token=cipher.seal(ACTOR_A, ref, "resurrected"),
        sealed_refresh=cipher.seal_refresh(ACTOR_A, ref, "resurrected-r"),
    ) is False
    with pytest.raises(PermissionError):
        cipher.read_delegated_grant(conn, ACTOR_A)


def test_new_user_action_extends_active_grant_once(conn):
    cipher = _cipher()
    ref = _grant_employee(conn, ACTOR_A, cipher, access="a", refresh="refresh-a")
    old_deadline = conn.execute("""
        UPDATE personal_grants SET idle_expires_at=clock_timestamp()+interval '1 minute'
        WHERE credential_ref=%s RETURNING idle_expires_at
    """, (ref,)).fetchone()[0]
    receive(conn, InboundEvent("T", "I", "help", "A", "private", "private", "help"))
    assert conn.execute("SELECT idle_expires_at FROM personal_grants").fetchone() == (old_deadline,)

    event = InboundEvent("T", "I", "office-query", "A", "private", "private", "model_query")
    task = receive(conn, event, question="today's schedule", cipher=cipher)
    deadline = conn.execute("SELECT idle_expires_at FROM personal_grants").fetchone()[0]
    assert deadline > old_deadline + timedelta(hours=1)
    assert receive(conn, event, question="today's schedule", cipher=cipher) == task
    assert conn.execute("SELECT idle_expires_at FROM personal_grants").fetchone() == (deadline,)


def test_office_query_cannot_reopen_idle_grant(conn, database, monkeypatch):
    cipher = _cipher()
    oauth = _oauth(database, cipher)
    ref = _grant_employee(conn, ACTOR_A, cipher, access="a", refresh="refresh-a")
    ref_b = _grant_employee(conn, ACTOR_B, cipher, access="b", refresh="refresh-b")
    deadline = conn.execute("""
        UPDATE personal_grants SET idle_expires_at=clock_timestamp()-interval '1 day'
        WHERE credential_ref=%s RETURNING idle_expires_at
    """, (ref,)).fetchone()[0]
    request = Mock(side_effect=AssertionError("idle grant must never contact DingTalk"))
    monkeypatch.setattr("eureka.tools.gateway_delegated.refresh_user_token", request)
    planner = Mock()
    event = InboundEvent("T", "I", "next-day-query", "A", "private", "private", "model_query")
    task = receive(conn, event, question="today's schedule", cipher=cipher)
    assert process_model_query(conn, "T", "I", cipher, planner, cipher, oauth=oauth) == task
    assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (task,)).fetchone() == ("FAILED",)
    assert conn.execute("SELECT template FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (
        "profile_denied_v1",
    )
    assert conn.execute("SELECT idle_expires_at FROM personal_grants WHERE credential_ref=%s", (ref,)).fetchone() == (
        deadline,
    )
    assert not cipher.credential_is_current(conn, ACTOR_A, ref)
    assert refresh_personal_grant(
        conn, ACTOR_A, ref, datetime.now(timezone.utc) + timedelta(hours=2),
        sealed_token=cipher.seal(ACTOR_A, ref, "late-refresh"),
    ) is False
    request.assert_not_called()
    assert planner.mock_calls == []

    discard_expired_personal_grants(conn, "T", "I")
    assert conn.execute("SELECT credential_ref FROM personal_grants").fetchall() == [(ref_b,)]
    assert conn.execute("SELECT credential_ref FROM eureka_secrets.delegated_tokens").fetchall() == [(ref_b,)]
    new_ref = _grant_employee(conn, ACTOR_A, cipher, access="reauthorized-a", refresh="new-refresh-a")
    assert new_ref != ref and cipher.credential_is_current(conn, ACTOR_A, new_ref)


def test_legacy_grant_defaults_to_expired_even_with_valid_access(conn):
    cipher = _cipher()
    ref = uuid4()
    conn.execute("""
        INSERT INTO personal_grants (tenant_id, installation_id, actor_ref, credential_ref, expires_at)
        VALUES ('T','I','A',%s,clock_timestamp()+interval '2 hours')
    """, (ref,))
    conn.execute("""
        INSERT INTO eureka_secrets.delegated_tokens (credential_ref, sealed_token, sealed_refresh_token)
        VALUES (%s,%s,%s)
    """, (ref, cipher.seal(ACTOR_A, ref, "legacy"), cipher.seal_refresh(ACTOR_A, ref, "legacy-refresh")))

    with pytest.raises(PermissionError):
        cipher.read_delegated_grant(conn, ACTOR_A)
    with pytest.raises(PermissionError):
        cipher.active_credential(conn, ACTOR_A)


def test_ab_employee_isolation_cross_token_rejection_and_selective_revoke(conn, database, monkeypatch):
    cipher = _cipher()
    oauth = _oauth(database, cipher)
    dws_mcp = DwsMcpSettings(oauth.binding)

    ref_a = _grant_employee(conn, ACTOR_A, cipher, access="tok-A", refresh="ref-A")
    ref_b = _grant_employee(conn, ACTOR_B, cipher, access="tok-B", refresh="ref-B")

    token_owner = {"tok-A": "A", "tok-B": "B"}
    todos_by_owner = {
        "A": [{"taskId": "a1", "subject": "A的个人待办", "finalStatusStage": 0}],
        "B": [{"taskId": "b1", "subject": "B的个人待办", "finalStatusStage": 0}],
    }
    calls = []

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        tok = kwargs["headers"]["x-user-access-token"]
        calls.append(("admission", tok))
        return _mock_http({"success": True, "result": {"cliAuthEnabled": tok in token_owner}})

    def fake_post(url, **kwargs):
        tok = kwargs["headers"]["x-user-access-token"]
        body = kwargs["json"]
        name = body["params"]["name"]
        calls.append((name, tok))
        owner = token_owner[tok]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_reply(body["id"], {
                "success": True,
                "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": owner}}],
            })
        if url == DEFAULT_TODO_MCP_URL:
            return _mcp_reply(body["id"], {
                "success": True,
                "result": {"hasMore": False, "todoCards": todos_by_owner[owner]},
            })
        raise AssertionError(f"unexpected POST {url}")

    monkeypatch.setattr("requests.get", fake_get)
    monkeypatch.setattr("requests.post", fake_post)

    # Alternate A / B queries in the same process.
    res_a1 = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, ACTOR_A, is_done=False)
    res_b1 = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, ACTOR_B, is_done=False)
    assert res_a1.status == "ok" and res_a1.coverage == COVERAGE_PERSONAL_ORG_DELEGATED
    assert [i.ref for i in res_a1.items] == ["a1"]
    assert res_b1.status == "ok" and [i.ref for i in res_b1.items] == ["b1"]

    # Simulate swapped identity response (A's token claims to belong to B) -> denied before TODO call.
    calls.clear()
    token_owner["tok-A"] = "B"
    res_cross = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, ACTOR_A, is_done=False)
    assert res_cross.status == "denied"
    assert not any(name == "get_user_todos_in_current_org" for name, _ in calls)
    token_owner["tok-A"] = "A"

    # Real private /revoke for A only removes A; B keeps working untouched.
    receive(conn, InboundEvent("T", "I", "revoke-a-1", "A", "conv-a", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None

    calls.clear()
    res_a_after = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, ACTOR_A, is_done=False)
    assert res_a_after.status == "denied"
    assert calls == []  # Zero outbound requests for revoked A

    res_b_after = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, ACTOR_B, is_done=False)
    assert res_b_after.status == "ok" and [i.ref for i in res_b_after.items] == ["b1"]
    assert cipher.credential_is_current(conn, ACTOR_B, ref_b) is True
    assert cipher.credential_is_current(conn, ACTOR_A, ref_a) is False


def test_model_query_dws_mcp_todo_end_to_end_and_runtime_role(conn, database, monkeypatch):
    cipher = _cipher()
    question_cipher = _cipher(b"q")
    oauth = _oauth(database, cipher)
    dws_mcp = DwsMcpSettings(oauth.binding, frozenset({"A"}))
    _grant_employee(conn, ACTOR_A, cipher, access="tok-A", refresh="ref-A")

    # Verify grant_runtime grants UPDATE on delegated_tokens for a least-privilege runtime role.
    role_name = f"rt_dws_{uuid4().hex[:8]}"
    conn.execute(f"CREATE ROLE {role_name} LOGIN PASSWORD 'fixture_pass'")
    try:
        grant_runtime(conn, role_name)
        can_update = conn.execute(
            "SELECT has_table_privilege(%s, 'eureka_secrets.delegated_tokens', 'UPDATE')",
            (role_name,),
        ).fetchone()
        assert can_update == (True,)
    finally:
        conn.execute(f"REASSIGN OWNED BY {role_name} TO CURRENT_USER")
        conn.execute(f"DROP OWNED BY {role_name}")
        conn.execute(f"DROP ROLE {role_name}")

    # End-to-end private model query -> DWS MCP todo -> private outbox reply.
    receive(
        conn, InboundEvent("T", "I", "ask-todo-1", "A", "conv-a", "private", "model_query"),
        question="我今天有什么未完成待办？", cipher=question_cipher,
    )
    planner = lookup_planner(TODO_LIST, {"status": "undone"}, "todos")
    select = Mock(wraps=planner._request_selection)
    monkeypatch.setattr(planner, "_request_selection", select)
    monkeypatch.setattr("requests.get", Mock(return_value=_mock_http(
        {"success": True, "result": {"cliAuthEnabled": True}},
    )))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _mcp_reply(1, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]}),
        _mcp_reply(2, {"success": True, "result": {"hasMore": False, "todoCards": [
            {"taskId": "t1", "subject": "提交周报", "finalStatusStage": 0, "priority": 20},
        ]}}),
    ]))

    task_id = process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws_mcp,
    )
    assert task_id is not None
    assert TODO_LIST.name in {tool.name for tool in select.call_args_list[0].args[2]}

    sent_messages = []
    sender = SimpleNamespace(
        send_todo_read_result=lambda dest, msg: (sent_messages.append((dest, msg)) or ("ACCEPTED", "rk-1")),
    )
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws_mcp.actors) is True
    assert len(sent_messages) == 1
    assert sent_messages[0][0] == "A"
    assert "你在本组织的未完成待办" in sent_messages[0][1]
    assert "提交周报" in sent_messages[0][1]

    # When CLI admission denies access, reply guides user to /authorize (not /authorize-todo).
    receive(
        conn, InboundEvent("T", "I", "ask-todo-2", "A", "conv-a", "private", "model_query"),
        question="查一下我的待办", cipher=question_cipher,
    )
    monkeypatch.setattr("requests.get", Mock(return_value=_mock_http(
        {"success": True, "result": {"cliAuthEnabled": False}},
    )))
    task_id_2 = process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws_mcp,
    )
    assert task_id_2 is not None
    sent_messages.clear()
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, dws_mcp_actors=dws_mcp.actors) is True
    assert "/authorize" in sent_messages[0][1]
    assert "/authorize-todo" not in sent_messages[0][1]
