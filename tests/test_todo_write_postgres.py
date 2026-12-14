"""PostgreSQL integration tests for full todo write lifecycle (single card & multi-select batch)."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
from unittest.mock import Mock
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import psycopg
import pytest
from model_http import streamed

from eureka.agent.planner import ChatPlanner, TODO_MANAGE_FUNCTION, TODO_PROPOSE_FUNCTION
from eureka.apps.card_callback import CardCallbackSettings
from eureka.apps.oauth_callback import OAuthSettings
from eureka.apps.write_pilot import WritePilot
from eureka.identity.authorization import (
    Principal, begin_authorization, complete_authorization, process_revocation,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL, DEFAULT_CONTACT_MCP_URL, DEFAULT_TODO_MCP_URL, DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.batch_selection import (
    ParsedFormCallback, handle_batch_form_callback,
)
from eureka.tasks.confirmation_card import (
    ACTION_CONFIRM, ParsedCardCallback, handle_card_click,
)
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.model_query import process_model_query
from eureka.tools.gateway import run_calendar_batch_pilot, run_todo_pilot

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
CARD_URL = "https://test.invalid/callbacks/dingtalk/card"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_todo_write"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri)
            cfg = Config("alembic.ini")
            command.upgrade(cfg, "head")
            command.downgrade(cfg, "0035_group_read_reply")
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


def _cipher(byte: bytes):
    return CredentialCipher(b64encode(byte * 32).decode())


def _grant(conn, principal: Principal, cipher: CredentialCipher, *, access: str):
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation,
        f"auth-{principal.actor}-{uuid4().hex[:8]}",
        principal.actor, "dm-" + principal.actor, "private", "authorize",
    ))
    state = begin_authorization(conn, principal, task_id, REDIRECT)
    ref = uuid4()
    exp = datetime.now(timezone.utc) + timedelta(hours=2)
    complete_authorization(
        conn, principal, state, REDIRECT, ref, exp,
        sealed_token=cipher.seal(principal, ref, access),
    )
    return ref


def _enqueue_ask(conn, principal: Principal, q_cipher: CredentialCipher, text: str):
    return receive(
        conn,
        InboundEvent(
            principal.tenant, principal.installation,
            f"ask-{principal.actor}-{uuid4().hex[:8]}",
            principal.actor, "dm-" + principal.actor, "private", "model_query",
        ),
        question=text,
        cipher=q_cipher,
    )


def _mcp_resp(payload: dict, *, req_id: int):
    env = {
        "jsonrpc": "2.0", "id": req_id,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}]},
    }
    raw = json.dumps(env, ensure_ascii=False)
    r = Mock(status_code=200, headers={"content-type": "application/json"}, text=raw)
    r.iter_content = Mock(return_value=iter([raw.encode("utf-8")]))
    r.json = Mock(return_value=env)
    return r


def _admission_ok():
    raw = json.dumps({"success": True, "result": {"cliAuthEnabled": True}})
    r = Mock(status_code=200, headers={"content-type": "application/json"}, text=raw)
    r.iter_content = Mock(return_value=iter([raw.encode("utf-8")]))
    return r


def test_single_todo_complete_confirm_card_execute_readback_and_in_place_update(conn, monkeypatch):
    binding = StreamBinding("T", "I", "bot")
    oauth_cipher, q_cipher, todo_cipher = _cipher(b"o"), _cipher(b"q"), _cipher(b"t")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", conn.info.dsn, oauth_cipher)
    card_cb = CardCallbackSettings(binding, CARD_URL, "/callbacks/dingtalk/card", "app-id", "app-sec", conn.info.dsn, oauth_cipher)
    todo_pilot = WritePilot("A", todo_cipher)
    dws_mcp = DwsMcpSettings(binding, frozenset({"A"}))
    planner = ChatPlanner("https://model.example.test/v1/chat/completions", "test-model", "k")

    _grant(conn, ACTOR_A, oauth_cipher, access="tok-a")
    _enqueue_ask(conn, ACTOR_A, q_cipher, "把提交周报标记完成")

    state = {"done": False, "writes": 0}

    def fake_get(url, **kwargs):
        if url == DEFAULT_ADMISSION_URL:
            return _admission_ok()
        raise AssertionError(f"unexpected GET {url}")

    def fake_post(url, **kwargs):
        if url == "https://model.example.test/v1/chat/completions":
            return streamed(Mock(status_code=200, json=lambda: {
                "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                    "type": "function",
                    "function": {
                        "name": TODO_MANAGE_FUNCTION,
                        "arguments": json.dumps({"action": "complete", "target_keyword": "提交周报"}),
                    },
                }]}}],
            }))
        body = kwargs["json"]
        rid = body["id"]
        name = body["params"]["name"]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp({"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "userId": "A"}}]}, req_id=rid)
        if url == DEFAULT_TODO_MCP_URL:
            if name == "get_user_todos_in_current_org":
                return _mcp_resp({
                    "success": True,
                    "result": {
                        "hasMore": False,
                        "todoCards": [{"taskId": "501", "subject": "提交周报", "finalStatusStage": 1, "priority": 30}],
                    },
                }, req_id=rid)
            if name == "get_todo_detail":
                return _mcp_resp({
                    "success": True,
                    "result": {"todoDetailModel": {
                        "taskId": "501", "subject": "提交周报", "isDone": state["done"],
                        "priority": 30, "bizTag": "teambition", "tenantType": "user", "executorIds": ["u1"],
                    }},
                }, req_id=rid)
            if name == "update_todo_done_status":
                assert body["params"]["arguments"] == {"taskId": "501", "isDone": "true"}
                state["writes"] += 1
                state["done"] = True
                return _mcp_resp({"success": True, "result": True}, req_id=rid)
        raise AssertionError(f"unexpected POST {url} {body}")

    monkeypatch.setattr("requests.get", fake_get)
    monkeypatch.setattr("requests.post", fake_post)

    # 1. Model query resolves unique match and hands off to todo_write
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, todo_pilot=todo_pilot, dws_mcp=dws_mcp, form_card_enabled=True,
    ) is not None
    # 2. todo worker stages StandardCard confirmation
    assert run_todo_pilot(conn, oauth, todo_pilot, dws_mcp=dws_mcp) is not None

    sent_cards = []
    updated_cards = []
    sender = Mock()
    sender.send_confirmation_card.side_effect = lambda dest, **kw: (sent_cards.append((dest, kw)), ("ACCEPTED", "pq-card"))[1]
    sender.update_confirmation_card.side_effect = lambda **kw: (updated_cards.append(kw), "ACCEPTED")[1]

    assert deliver_one(
        conn, "T", "I", sender,
        todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
        oauth=oauth, card_callback=card_cb, form_card_enabled=True,
    ) is True
    assert len(sent_cards) == 1
    card_biz_id = sent_cards[0][1]["card_biz_id"]
    token = sent_cards[0][1]["callback_url"].rsplit("/", 1)[-1]

    # 3. Cross-actor click by B is rejected
    with pytest.raises(PermissionError):
        handle_card_click(
            conn, binding, token,
            ParsedCardCallback(corp_id="T", operation_id=UUID(card_biz_id), user_id="B", action=ACTION_CONFIRM),
            oauth_cipher,
        )

    # 4. Actor A confirms; duplicate click is idempotent and does not re-queue
    out1 = handle_card_click(
        conn, binding, token,
        ParsedCardCallback(corp_id="T", operation_id=UUID(card_biz_id), user_id="A", action=ACTION_CONFIRM),
        oauth_cipher,
    )
    assert out1.status == "confirmed"
    out2 = handle_card_click(
        conn, binding, token,
        ParsedCardCallback(corp_id="T", operation_id=UUID(card_biz_id), user_id="A", action=ACTION_CONFIRM),
        oauth_cipher,
    )
    assert out2.status == "already_confirmed"

    # 5. Worker executes once and verifies via get_todo_detail
    assert run_todo_pilot(conn, oauth, todo_pilot, dws_mcp=dws_mcp) is not None
    assert state["writes"] == 1 and state["done"] is True

    # 6. Terminal delivery refreshes the same StandardCard with completion label
    assert deliver_one(
        conn, "T", "I", sender,
        todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
        oauth=oauth, card_callback=card_cb, form_card_enabled=True,
    ) is True
    assert len(updated_cards) == 1
    card_blob = json.dumps(updated_cards[0]["card_data"], ensure_ascii=False)
    assert "待办已标记完成，并通过钉钉待办详情回查确认。" in card_blob


def test_todo_batch_create_and_crash_and_revocation_without_calendar_pilot(conn, monkeypatch):
    """Verify todo batch form card runs independently when calendar_pilot is disabled, plus crash/revoke safety."""
    binding = StreamBinding("T", "I", "bot")
    oauth_cipher, q_cipher, todo_cipher = _cipher(b"o"), _cipher(b"q"), _cipher(b"t")
    oauth = OAuthSettings(binding, REDIRECT, "app-id", "app-sec", conn.info.dsn, oauth_cipher)
    todo_pilot = WritePilot("A", todo_cipher)
    dws_mcp = DwsMcpSettings(binding, frozenset({"A"}))
    planner = ChatPlanner("https://model.example.test/v1/chat/completions", "test-model", "k")

    _grant(conn, ACTOR_A, oauth_cipher, access="tok-a")
    _enqueue_ask(conn, ACTOR_A, q_cipher, "帮我建两个待办：整理复盘、准备压测")

    created_titles = []

    def fake_post(url, **kwargs):
        if url == "https://model.example.test/v1/chat/completions":
            return streamed(Mock(status_code=200, json=lambda: {
                "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                    "type": "function",
                    "function": {
                        "name": TODO_PROPOSE_FUNCTION,
                        "arguments": json.dumps({"items": [{"subject": "整理复盘"}, {"subject": "准备压测"}]}),
                    },
                }]}}],
            }))
        if url.endswith("/v1.0/todo/users/me/personalTasks"):
            subj = kwargs["json"]["subject"]
            created_titles.append(subj)
            return Mock(status_code=200, json=lambda: {"taskId": f"created-{len(created_titles)}"})
        raise AssertionError(f"unexpected POST {url}")

    def fake_get(url, **kwargs):
        if "/v1.0/todo/users/union-a/tasks/created-" in url:
            idx = int(url.rsplit("-", 1)[-1]) - 1
            return Mock(status_code=200, json=lambda: {
                "id": f"created-{idx + 1}", "subject": created_titles[idx],
                "creatorId": "union-a", "executorIds": ["union-a"], "participantIds": [], "done": False,
            })
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr("requests.post", fake_post)
    monkeypatch.setattr("requests.get", fake_get)
    monkeypatch.setattr("eureka.tools.gateway.resolve_employee_union_id", lambda *_a, **_kw: "union-a")

    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=None, todo_pilot=todo_pilot, dws_mcp=dws_mcp, form_card_enabled=True,
    ) is not None

    sent_forms = []
    updated_forms = []
    sender = Mock()
    sender.send_form_card.side_effect = lambda dest, **kw: (sent_forms.append((dest, kw)), ("ACCEPTED", "pq-form"))[1]
    sender.update_form_card.side_effect = lambda **kw: (updated_forms.append(kw), "ACCEPTED")[1]

    # Deliver form card with calendar_confirmation_cipher=None (todo-only deployment)
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=None, calendar_pilot_actor=None,
        todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
        oauth=oauth, form_card_enabled=True,
    ) is True
    assert len(sent_forms) == 1
    batch_id = sent_forms[0][1]["out_track_id"]

    # Wrong domain/actor callback rejected
    with pytest.raises(PermissionError):
        handle_batch_form_callback(
            conn, binding, ParsedFormCallback("T", uuid4(), "B", False, ("opt_1",)),
            None, todo_cipher=todo_cipher, todo_actor="A",
        )

    # Actor A selects both items
    cb = handle_batch_form_callback(
        conn, binding, ParsedFormCallback("T", UUID(batch_id), "A", False, ("opt_1", "opt_2")),
        None, todo_cipher=todo_cipher, todo_actor="A",
    )
    assert cb.status == "confirmed"

    # Execute batch with calendar_pilot=None, todo_pilot=todo_pilot
    assert run_calendar_batch_pilot(
        conn, oauth, None, todo_pilot=todo_pilot, dws_mcp=dws_mcp, sender=sender,
    ) is not None
    assert created_titles == ["整理复盘", "准备压测"]

    # Terminal delivery refreshes form card with todo summary
    assert deliver_one(
        conn, "T", "I", sender,
        calendar_confirmation_cipher=None, calendar_pilot_actor=None,
        todo_confirmation_cipher=todo_cipher, todo_pilot_actor="A",
        oauth=oauth, form_card_enabled=True,
    ) is True
    assert any("批量创建待办完成（2/2 已回查确认）" in u["card_param_map"]["question_desc"] for u in updated_forms)

    # Crash recovery on RUNNING todo batch never replays writes and advises checking DingTalk Todo
    _enqueue_ask(conn, ACTOR_A, q_cipher, "再建两个待办")
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=None, todo_pilot=todo_pilot, dws_mcp=dws_mcp, form_card_enabled=True,
    ) is not None
    row = conn.execute("SELECT batch_id, task_id FROM batch_selections WHERE status='WAITING'").fetchone()
    assert row is not None
    crash_batch_id, crash_task_id = row
    handle_batch_form_callback(
        conn, binding, ParsedFormCallback("T", crash_batch_id, "A", False, ("opt_1",)),
        None, todo_cipher=todo_cipher, todo_actor="A",
    )
    conn.execute("UPDATE batch_selections SET status='RUNNING' WHERE batch_id=%s", (crash_batch_id,))
    before_writes = len(created_titles)
    assert run_calendar_batch_pilot(
        conn, oauth, None, todo_pilot=todo_pilot, dws_mcp=dws_mcp, sender=sender,
    ) == crash_task_id
    assert len(created_titles) == before_writes
    task_status, = conn.execute("SELECT status FROM tasks WHERE task_id=%s", (crash_task_id,)).fetchone()
    assert task_status == "UNKNOWN"

    # Revocation before execution blocks any external call
    _enqueue_ask(conn, ACTOR_A, q_cipher, "撤权前建待办")
    assert process_model_query(
        conn, "T", "I", oauth_cipher, planner, q_cipher,
        oauth=oauth, calendar_pilot=None, todo_pilot=todo_pilot, dws_mcp=dws_mcp, form_card_enabled=True,
    ) is not None
    rev_batch_id, rev_task_id = conn.execute("SELECT batch_id, task_id FROM batch_selections WHERE status='WAITING'").fetchone()
    handle_batch_form_callback(
        conn, binding, ParsedFormCallback("T", rev_batch_id, "A", False, ("opt_1",)),
        None, todo_cipher=todo_cipher, todo_actor="A",
    )
    receive(conn, InboundEvent("T", "I", "revoke-a", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    assert run_calendar_batch_pilot(
        conn, oauth, None, todo_pilot=todo_pilot, dws_mcp=dws_mcp, sender=sender,
    ) == rev_task_id
    assert len(created_titles) == before_writes
    rev_status, = conn.execute("SELECT status FROM tasks WHERE task_id=%s", (rev_task_id,)).fetchone()
    assert rev_status == "FAILED"
