"""PostgreSQL integration tests for the controlled Agent Loop (E-005 + E-009)."""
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

from eureka.agent.harness import AgentLoopHarness
from eureka.agent.model_adapter import ChatCompletionsAdapter
from eureka.agent.planner import ChatPlanner
from eureka.agent.policy import AgentLoopSettings
from eureka.apps.oauth_callback import OAuthSettings
from eureka.apps.write_pilot import WritePilot
from eureka.identity.authorization import (
    Principal, begin_authorization, complete_authorization, process_revocation,
)
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DEFAULT_DOC_MCP_URL,
    DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.profile_check import process_model_query

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
MODEL_URL = "https://model.invalid/v1/chat/completions"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_loop"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri)
            cfg = Config("alembic.ini")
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


def _cipher(byte=b"a"):
    return CredentialCipher(b64encode(byte * 32).decode())


def _oauth(dsn, cipher):
    return OAuthSettings(
        StreamBinding("T", "I", "bot"), REDIRECT, "app-id", "app-secret", dsn, cipher,
    )


def _grant_employee(conn, principal: Principal, cipher: CredentialCipher, *, access: str):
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


def _json_resp(payload, *, status=200):
    text = json.dumps(payload, ensure_ascii=False)
    return Mock(
        status_code=status,
        headers={"content-type": "application/json"},
        text=text,
        iter_content=Mock(return_value=iter([text.encode("utf-8")])),
        json=Mock(return_value=payload),
        close=Mock(),
    )


def _mcp_resp(req_id, inner):
    return _json_resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}]},
    })


class _FakeAICardSender:
    def __init__(self):
        self.created: list[tuple[str, str, str, str]] = []
        self.updates: list[tuple[str, str, bool]] = []

    def start_ai_card(self, employee, *, out_track_id, template_id, content_key="msgContent", initial_content=""):
        self.created.append((employee, out_track_id, template_id, initial_content))
        return "ACCEPTED"

    def stream_ai_card(self, *, out_track_id, content_key="msgContent", content="", is_finalize=False, is_error=False):
        self.updates.append((out_track_id, content, is_finalize))
        return "ACCEPTED"

    def finish_ai_card(self, *, out_track_id, content_key="msgContent", content="", failed=False):
        self.updates.append((out_track_id, content, True))
        return "ACCEPTED"


def test_agent_loop_doc_qa_allowlist_write_handoff_and_outbox_revocation(conn, database, monkeypatch):
    import requests

    cipher = _cipher(b"1")
    question_cipher = _cipher(b"2")
    todo_cipher = _cipher(b"3")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(
        StreamBinding("T", "I", "bot"), frozenset({"A", "B"}),
        doc_search_enabled=True,
    )
    todo_pilot = WritePilot("A", todo_cipher)
    agent_loop = AgentLoopSettings("T", "I", frozenset({"A"}))
    loop_harness = AgentLoopHarness(ChatCompletionsAdapter(MODEL_URL, "deepseek-chat", "key"))
    planner = ChatPlanner(MODEL_URL, "deepseek-chat", "key")

    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    scripted_model: list[dict] = []
    model_payloads: list[dict] = []

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        if url == MODEL_URL:
            model_payloads.append(json)
            return _json_resp(scripted_model.pop(0))
        token = headers["x-user-access-token"]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {
                "corpId": "T", "orgUserId": token.removeprefix("token-"),
            }}]})
        if url == DEFAULT_DOC_MCP_URL:
            mcp_name = json["params"]["name"]
            if mcp_name == "search_documents":
                return _mcp_resp(json["id"], {"success": True, "documents": [{
                    "nodeId": "n-arch", "name": "北辰方案",
                    "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-arch",
                    "extension": "adoc", "nodeType": "file", "updateTime": 1796697600000,
                }], "hasMore": False})
            if mcp_name == "get_document_info":
                return _mcp_resp(json["id"], {
                    "success": True, "nodeId": "n-arch", "name": "北辰方案",
                    "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-arch",
                    "extension": "adoc", "nodeType": "file",
                })
            if mcp_name == "get_document_content":
                return _mcp_resp(json["id"], {
                    "success": True, "nodeId": "n-arch", "title": "北辰方案",
                    "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-arch",
                    "markdown": "# 北辰方案\n\n关键里程碑：周五完成压测并通知测试组。",
                })
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    ai_cards = _FakeAICardSender()

    # 1. Actor A (in agent_loop allowlist): multi-step search -> read -> synthesized AI card answer
    scripted_model.extend([
        {"choices": [{"finish_reason": "tool_calls", "message": {
            "content": "", "reasoning_content": "先搜文档",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "search_my_docs", "arguments": '{"keyword":"北辰方案"}'}}],
        }}]},
        {"choices": [{"finish_reason": "tool_calls", "message": {
            "content": "", "reasoning_content": "再按编号 d1 读取正文",
            "tool_calls": [{"id": "c2", "type": "function",
                            "function": {"name": "read_doc_by_ref", "arguments": '{"doc_ref":"d1"}'}}],
        }}]},
        {"choices": [{"finish_reason": "stop", "message": {
            "content": "根据 [北辰方案](https://alidocs.dingtalk.com/i/nodes/n-arch)，关键里程碑是**周五完成压测并通知测试组**。",
        }}]},
    ])
    t1 = receive(conn, InboundEvent("T", "I", "loop-a1", "A", "dm-A", "private", "model_query"),
                 question="北辰方案的关键里程碑是什么？", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, todo_pilot=todo_pilot,
        ai_card_sender=ai_cards, agent_loop=agent_loop, loop_harness=loop_harness,
    ) == t1
    final_card = ai_cards.updates[-1][1]
    assert "周五完成压测并通知测试组" in final_card
    assert "https://alidocs.dingtalk.com/i/nodes/n-arch" in final_card
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (t1,)).fetchone()[0] == 0
    assert model_payloads[1]["messages"][2]["reasoning_content"] == "先搜文档"

    # 2. Actor B (NOT in agent_loop allowlist): still uses single-step ChatPlanner
    scripted_model.append({"choices": [{"finish_reason": "tool_calls", "message": {
        "tool_calls": [{"type": "function", "function": {"name": "search_my_docs", "arguments": '{"keyword":"北辰方案"}'}}],
    }}]})
    t2 = receive(conn, InboundEvent("T", "I", "legacy-b1", "B", "dm-B", "private", "model_query"),
                 question="找一下北辰方案文档", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
        agent_loop=agent_loop, loop_harness=loop_harness,
    ) == t2
    assert "已搜索文档" in ai_cards.updates[-1][1]

    # 3. Actor A: read doc -> propose_my_todo handoff stages child todo_write task (never executes directly)
    scripted_model.extend([
        {"choices": [{"finish_reason": "tool_calls", "message": {
            "content": "", "reasoning_content": "先读文档内容",
            "tool_calls": [{"id": "w1", "type": "function",
                            "function": {"name": "read_my_doc_content", "arguments": '{"query":"北辰方案"}'}}],
        }}]},
        {"choices": [{"finish_reason": "tool_calls", "message": {
            "content": "", "reasoning_content": "再生成待办草稿",
            "tool_calls": [{"id": "w2", "type": "function",
                            "function": {"name": "propose_my_todo", "arguments": '{"subject":"周五完成压测并通知测试组"}'}}],
        }}]},
    ])
    t3 = receive(conn, InboundEvent("T", "I", "loop-write-a", "A", "dm-A", "private", "model_query"),
                 question="看下北辰方案的里程碑帮我建个待办", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, todo_pilot=todo_pilot,
        ai_card_sender=ai_cards, agent_loop=agent_loop, loop_harness=loop_harness,
    ) == t3
    assert "已生成确认草稿" in ai_cards.updates[-1][1]
    child = conn.execute(
        "SELECT command FROM event_inbox WHERE event_key=%s", (f"model-todo:{t3}",),
    ).fetchone()
    assert child == ("todo_write",)

    # 4. Outbox fallback (no AI card) + /revoke purges staged reply
    delivered: list[tuple[str, str]] = []
    sender = SimpleNamespace(
        send_group_read_result=lambda actor, msg: (delivered.append((actor, msg)) or ("ACCEPTED", "rcpt")),
        send_revocation=lambda actor: ("ACCEPTED", "rev-rcpt"),
    )
    scripted_model.append({"choices": [{"finish_reason": "stop", "message": {"content": "你好，我可以帮你查文档和日程。"}}]})
    t4 = receive(conn, InboundEvent("T", "I", "loop-outbox-ok", "A", "dm-A", "private", "model_query"),
                 question="你能做什么？", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, agent_loop=agent_loop, loop_harness=loop_harness,
    ) == t4
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, agent_loop_actors=agent_loop.actors) is True
    assert len(delivered) == 1 and "查文档和日程" in delivered[0][1]

    scripted_model.append({"choices": [{"finish_reason": "stop", "message": {"content": "不应投递的内容"}}]})
    t5 = receive(conn, InboundEvent("T", "I", "loop-outbox-rev", "A", "dm-A", "private", "model_query"),
                 question="再来一次", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, agent_loop=agent_loop, loop_harness=loop_harness,
    ) == t5
    receive(conn, InboundEvent("T", "I", "revoke-A-loop", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    while deliver_one(conn, "T", "I", sender, oauth=oauth, agent_loop_actors=agent_loop.actors):
        pass
    assert len(delivered) == 1
