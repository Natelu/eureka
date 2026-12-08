"""PostgreSQL integration tests for C09 document search and C10 document Markdown reading."""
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

from eureka.agent.planner import ChatPlanner
from eureka.apps.oauth_callback import OAuthSettings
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
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_docs"), cleanup_mode="stop")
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


def _cipher(byte=b"d"):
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


def test_c09_c10_docs_ai_card_clarify_unsupported_isolation_outbox_and_revocation(
    conn, database, monkeypatch,
):
    import requests

    cipher = _cipher(b"1")
    question_cipher = _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(
        StreamBinding("T", "I", "bot"), frozenset({"A", "B"}),
        doc_search_enabled=True,
    )
    for principal in (ACTOR_A, ACTOR_B):
        _grant_employee(conn, principal, cipher, access=f"token-{principal.actor}")

    content_calls: list[tuple[str, str]] = []
    next_tool_call = {"name": DOC_SEARCH.name, "args": {"keyword": "北辰方案"}}

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            tool_names = {t["function"]["name"] for t in json["tools"]}
            assert DOC_SEARCH.name in tool_names and DOC_READ.name in tool_names
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": next_tool_call["name"],
                    "arguments": __import__("json").dumps(next_tool_call["args"], ensure_ascii=False),
                },
            }]}}]})
        token = headers["x-user-access-token"]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {
                "corpId": "T", "orgUserId": token.removeprefix("token-"),
            }}]})
        if url == DEFAULT_DOC_MCP_URL:
            mcp_name = json["params"]["name"]
            args = json["params"]["arguments"]
            if mcp_name == "search_documents":
                kw = args.get("keyword", "")
                if token == "token-B":
                    # Actor B cannot see Actor A's private docs
                    return _mcp_resp(json["id"], {"success": True, "documents": [], "hasMore": False})
                if kw == "周报":
                    return _mcp_resp(json["id"], {"success": True, "documents": [
                        {
                            "nodeId": "n-w1", "name": "周报-11月",
                            "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-w1",
                            "extension": "adoc", "nodeType": "file", "updateTime": 1796697600000,
                        },
                        {
                            "nodeId": "n-w2", "name": "周报-12月",
                            "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-w2",
                            "extension": "adoc", "nodeType": "file", "updateTime": 1796697600000,
                        },
                    ], "hasMore": False})
                if kw == "排期表":
                    return _mcp_resp(json["id"], {"success": True, "documents": [{
                        "nodeId": "n-able", "name": "排期表",
                        "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-able",
                        "extension": "able", "nodeType": "file",
                    }], "hasMore": False})
                return _mcp_resp(json["id"], {"success": True, "documents": [{
                    "nodeId": "n-beichen", "name": "北辰方案",
                    "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-beichen",
                    "extension": "adoc", "nodeType": "file", "updateTime": 1796697600000,
                }], "hasMore": False})
            if mcp_name == "get_document_info":
                nid = args["nodeId"]
                assert nid == "n-beichen"
                return _mcp_resp(json["id"], {
                    "success": True, "nodeId": nid, "name": "北辰方案",
                    "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-beichen",
                    "extension": "adoc", "nodeType": "file",
                })
            if mcp_name == "get_document_content":
                nid = args["nodeId"]
                content_calls.append((token, nid))
                return _mcp_resp(json["id"], {
                    "success": True, "nodeId": nid, "title": "北辰方案",
                    "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-beichen",
                    "markdown": "# 北辰架构\n\n核心目标：本周四前完成灰度上线。",
                })
        raise AssertionError(f"unexpected URL {url}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    ai_cards = _FakeAICardSender()

    # 1. C09 Search -> single AI card in-place overwrite, ZERO Outbox rows
    t1 = receive(conn, InboundEvent("T", "I", "c09-a1", "A", "dm-A", "private", "model_query"),
                 question="找一下北辰方案文档", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t1
    card1 = ai_cards.updates[-1][1]
    assert "已搜索文档" in card1 and "[北辰方案](https://alidocs.dingtalk.com/i/nodes/n-beichen)" in card1
    assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (t1,)).fetchone()[0] == 0

    # 2. C10 Read -> reads Markdown body via single AI card
    next_tool_call = {"name": DOC_READ.name, "args": {"query": "北辰方案"}}
    t2 = receive(conn, InboundEvent("T", "I", "c10-a1", "A", "dm-A", "private", "model_query"),
                 question="读一下《北辰方案》的内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t2
    card2 = ai_cards.updates[-1][1]
    assert "已读取文档内容" in card2 and "核心目标：本周四前完成灰度上线。" in card2
    assert content_calls == [("token-A", "n-beichen")]

    # 3. C10 Ambiguous docs -> asks user to clarify with ZERO get_document_content calls
    next_tool_call = {"name": DOC_READ.name, "args": {"query": "周报"}}
    t3 = receive(conn, InboundEvent("T", "I", "c10-clarify", "A", "dm-A", "private", "model_query"),
                 question="读一下周报文档", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t3
    card3 = ai_cards.updates[-1][1]
    assert "找到多篇" in card3 and "周报-11月" in card3 and "周报-12月" in card3
    assert len(content_calls) == 1

    # 4. C10 Non-adoc (able) -> honest unsupported_type with ZERO get_document_content calls
    next_tool_call = {"name": DOC_READ.name, "args": {"query": "排期表"}}
    t4 = receive(conn, InboundEvent("T", "I", "c10-able", "A", "dm-A", "private", "model_query"),
                 question="读一下排期表的内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t4
    card4 = ai_cards.updates[-1][1]
    assert "多维表" in card4 and "仅支持读取钉钉在线文档（adoc）" in card4
    assert len(content_calls) == 1

    # 5. Actor B isolation -> sees no_match and NEVER reads Actor A's doc
    next_tool_call = {"name": DOC_READ.name, "args": {"query": "北辰方案"}}
    t5 = receive(conn, InboundEvent("T", "I", "c10-b1", "B", "dm-B", "private", "model_query"),
                 question="读一下北辰方案的内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t5
    card5 = ai_cards.updates[-1][1]
    assert "没有找到" in card5 and "灰度上线" not in card5
    assert len(content_calls) == 1

    # 6. Outbox fallback: requires doc_search_actors AND /revoke wipes staged reply
    delivered: list[tuple[str, str]] = []
    sender = SimpleNamespace(
        send_group_read_result=lambda actor, msg: (delivered.append((actor, msg)) or ("ACCEPTED", "rcpt")),
        send_revocation=lambda actor: ("ACCEPTED", "rev-rcpt"),
    )
    t6 = receive(conn, InboundEvent("T", "I", "c10-outbox1", "A", "dm-A", "private", "model_query"),
                 question="读一下北辰方案的内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == t6
    # Without doc_search_actors -> blocked
    assert deliver_one(conn, "T", "I", sender, oauth=oauth) is True
    assert delivered == []

    # With doc_search_actors -> delivered
    t7 = receive(conn, InboundEvent("T", "I", "c10-outbox2", "A", "dm-A", "private", "model_query"),
                 question="读一下北辰方案的内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == t7
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors) is True
    assert len(delivered) == 1 and "核心目标：本周四前完成灰度上线。" in delivered[0][1]

    # /revoke after staging Outbox -> purges contact_read_replies and blocks delivery
    t8 = receive(conn, InboundEvent("T", "I", "c10-rev", "A", "dm-A", "private", "model_query"),
                 question="读一下北辰方案的内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == t8
    receive(conn, InboundEvent("T", "I", "revoke-A-docs", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    while deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors):
        pass
    assert len(delivered) == 1
