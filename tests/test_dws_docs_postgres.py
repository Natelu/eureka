"""PostgreSQL integration tests for C09 document search and C10 document Markdown reading."""
from base64 import b64encode
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from alembic import command
from alembic.config import Config
import psycopg
import pytest
from model_http import single_read_review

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
from eureka.integrations.dingtalk.inbound import BOT_TOPIC, StreamBinding, accept_callback
from eureka.tasks.delivery import deliver_one
from eureka.tasks.inbox import InboundEvent, receive
from eureka.tasks.leases import claim
from eureka.tasks.model_query import process_model_query
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH
from eureka.tools.gateway_documents import (
    list_my_doc_nodes,
    list_my_doc_permissions,
    list_my_doc_versions,
    read_my_doc,
)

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


@pytest.mark.parametrize("enabled", [True, False])
def test_find_doc_uses_only_the_admitted_doc_endpoint(conn, database, monkeypatch, enabled):
    import requests

    cipher, question_cipher = _cipher(b"1"), _cipher(b"2")
    oauth = _oauth(database, cipher)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    endpoint = "https://mcp-gw.dingtalk.com/server/fixture-doc"
    env = {
        "DINGTALK_TENANT_ID": "T", "DINGTALK_INSTALLATION_ID": "I", "DINGTALK_ROBOT_CODE": "bot",
        "EUREKA_DWS_MCP_ENABLED": "1", "EUREKA_DWS_MCP_DOC_SEARCH_ENABLED": str(int(enabled)),
        "EUREKA_DWS_MCP_DOC_URL": endpoint, "EUREKA_COMPOSED_READ_ENABLED": "0",
    }
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    dws = DwsMcpSettings.from_env()
    requests_seen = []

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        assert headers["x-user-access-token"] == "token-A"
        requests_seen.append(url)
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {
                "corpId": "T", "orgUserId": "A",
            }}]})
        assert url == endpoint and json["params"]["name"] == "search_documents"
        assert json["params"]["arguments"]["keyword"] == "北辰方案"
        return _mcp_resp(json["id"], {"success": True, "documents": [{
            "nodeId": "n-beichen", "name": "北辰方案",
            "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-beichen",
            "extension": "adoc", "nodeType": "file",
        }], "hasMore": False})

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    task_id = accept_callback(
        conn, oauth.binding, BOT_TOPIC,
        dict(senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
             senderId="sender", chatbotUserId="robot", senderStaffId="A", msgId="find-doc",
             conversationId="dm-A", msgtype="text", text={"content": "/find-doc 北辰方案"}),
        authorization_enabled=True, profile_enabled=True, model_cipher=question_cipher,
    )
    assert task_id
    ai_cards = _FakeAICardSender()
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key", runtime_turns=True)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == task_id
    if enabled:
        assert endpoint in requests_seen
        assert "已搜索文档" in ai_cards.updates[-1][1] and "北辰方案" in ai_cards.updates[-1][1]
    else:
        assert requests_seen == []
        sender = Mock()
        sender.send_calendar_read_result.return_value = ("ACCEPTED", None)
        assert deliver_one(conn, "T", "I", sender, oauth=oauth)
        assert "当前环境未启用文档搜索" in sender.send_calendar_read_result.call_args.args[1]


@pytest.mark.parametrize("final_update", ["ACCEPTED", "FAILED"])
def test_partial_doc_search_delivers_visible_matches(conn, database, monkeypatch, final_update):
    import requests

    cipher, questions = _cipher(), _cipher(b"q")
    oauth = _oauth(database, cipher)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    dws = DwsMcpSettings(oauth.binding, frozenset({"A"}), doc_search_enabled=True)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key", runtime_turns=True)
    cards = _FakeAICardSender()
    if final_update == "FAILED":
        cards.finish_ai_card = Mock(return_value="FAILED")
    pages = []

    def post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            assert not pages, "a standalone partial search should deliver results without another model call"
            names = {tool["function"]["name"] for tool in json["tools"]}
            name, arguments = (
                (DOC_SEARCH.name, '{"keyword":"周报","remaining":[]}') if DOC_SEARCH.name in names else
                ("tool_search", f'{{"name":"{DOC_SEARCH.name}"}}')
            )
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function", "function": {"name": name, "arguments": arguments},
            }]}}]})
        assert headers["x-user-access-token"] == "token-A"
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        assert url == DEFAULT_DOC_MCP_URL and json["params"]["name"] == "search_documents"
        page = len(pages)
        pages.append(page)
        return _mcp_resp(json["id"], {
            "success": True, "hasMore": True, "nextPageToken": f"page-{page + 1}",
            "documents": [{"nodeId": f"n-{i}", "name": f"项目周报 {i}", "extension": "adoc"}
                          for i in range(page * 10, (page + 1) * 10)],
        })

    monkeypatch.setattr(requests, "get", lambda *a, **k: _json_resp({"success": True, "result": {"cliAuthEnabled": True}}))
    monkeypatch.setattr(requests, "post", post)
    task = receive(conn, InboundEvent("T", "I", "partial-docs", "A", "dm-A", "private", "model_query"),
                   question="找下周报相关的文档", cipher=questions)
    assert process_model_query(conn, "T", "I", cipher, planner, questions, oauth=oauth,
                               dws_mcp=dws, ai_card_sender=cards) == task
    assert pages == [0, 1, 2]
    if final_update == "FAILED":
        cards.finish_ai_card.assert_called_once()
        sender = SimpleNamespace(send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")))
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)
        actor, text = sender.send_group_read_result.call_args.args
        assert actor == "A"
    else:
        text = cards.updates[-1][1]
        assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (0,)
    assert "项目周报 0" in text and "部分搜索结果" in text
    assert "任务中断" not in text


def test_c09_c10_docs_ai_card_clarify_unsupported_isolation_outbox_and_revocation(
    conn, database, monkeypatch,
):
    import requests

    cipher = _cipher(b"1")
    question_cipher = _cipher(b"2")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(
        StreamBinding("T", "I", "bot"),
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
            codec = __import__("json")
            name = next_tool_call["name"]
            if name not in tool_names:
                catalog = next(t["function"] for t in json["tools"] if t["function"]["name"] == "tool_search")
                assert name in catalog["parameters"]["properties"]["name"]["enum"]
                name, args = "tool_search", {"name": name}
            else:
                obs = codec.loads(json["messages"][1]["content"])["observations"]
                if obs["goal_evidence"]:
                    assert obs["goal_items"]["O1"]["step"] is not None
                    return _json_resp({"choices": [{"finish_reason": "stop", "message": {
                        "content": '{"completed":["O1"],"remaining":[]}',
                    }}]})
                args = dict(next_tool_call["args"], remaining=[])
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": name,
                    "arguments": codec.dumps(args, ensure_ascii=False),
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
            if mcp_name == "get_recent_list":
                return _mcp_resp(json["id"], {"success": True, "recentItems": [], "hasMore": False})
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
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key", runtime_turns=True)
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
    # Group and message access cannot authorize delivery of a private document.
    assert deliver_one(
        conn, "T", "I", sender, oauth=oauth,
        group_search_actors=dws.actors, group_messages_actors=dws.actors,
    ) is True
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


def test_doc_advanced_recent_url_direct_keyword_and_internal_gateway_channels(
    conn, database, monkeypatch,
):
    import requests

    cipher = _cipher(b"5")
    question_cipher = _cipher(b"6")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A", "B"}), doc_search_enabled=True)
    ref_a = _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    ref_b = _grant_employee(conn, ACTOR_B, cipher, access="token-B")

    doc_url = "https://alidocs.dingtalk.com/i/nodes/n-beichen"
    search_calls = 0
    recent_calls: list[tuple[str, dict]] = []
    next_tool_call = {"name": DOC_SEARCH.name, "args": {"recent_mode": "edited"}}

    def fake_get(url, **kwargs):
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        nonlocal search_calls
        if url == "https://model.invalid/v1/chat/completions":
            if review := single_read_review(json, {"document_search", "document"}):
                return _json_resp(review)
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
        assert url == DEFAULT_DOC_MCP_URL
        mcp_name = json["params"]["name"]
        args = json["params"]["arguments"]
        if mcp_name == "search_documents":
            search_calls += 1
            return _mcp_resp(json["id"], {"success": True, "documents": [], "hasMore": False})
        if mcp_name == "get_recent_list":
            recent_calls.append((token, args))
            items = [{
                "nodeId": "n-beichen", "name": "北辰方案", "docUrl": doc_url,
                "extension": "adoc", "nodeType": "file", "accessTime": "2026-12-08T15:00:00+08:00",
            }] if token == "token-A" else []
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "recentItems": items})
        if mcp_name == "get_document_info":
            if token == "token-B":
                return _mcp_resp(json["id"], {"success": False, "errorCode": "NO_AUTH"})
            return _mcp_resp(json["id"], {
                "success": True, "nodeId": "n-beichen", "name": "北辰方案",
                "docUrl": doc_url, "extension": "adoc", "nodeType": "file",
            })
        if mcp_name == "get_document_content":
            if args.get("format") == "jsonml" and args.get("scope") == "outline":
                return _mcp_resp(json["id"], {
                    "success": True, "nodeId": "n-beichen", "title": "北辰方案", "docUrl": doc_url,
                    "jsonml": __import__("json").dumps(["fragment", {}, ["h1", {"id": "b1"}, "回滚策略"]], ensure_ascii=False),
                })
            return _mcp_resp(json["id"], {
                "success": True, "nodeId": "n-beichen", "title": "北辰方案", "docUrl": doc_url,
                "markdown": "# 北辰方案\n\n灰度异常时执行 helm rollback 即可在 3 分钟内回滚。",
            })
        if mcp_name == "list_nodes":
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "nodes": [{
                "nodeId": "n-beichen", "name": "北辰方案", "docUrl": doc_url,
                "extension": "adoc", "nodeType": "file", "hasChildren": False,
            }]})
        if mcp_name == "list_doc_versions":
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "versions": [
                {"version": 2, "type": "manual", "userId": "A", "createTime": "2026-12-08T12:00:00+08:00"},
            ]})
        if mcp_name == "list_permission":
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "truncated": False, "totalCount": 1, "permissions": [
                {"id": "A", "name": "测试甲", "type": "USER", "role": "OWNER", "outer": False},
            ]})
        raise AssertionError(f"unexpected MCP tool {mcp_name}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    ai_cards = _FakeAICardSender()

    # 1. Recent edited docs -> uses get_recent_list (operateTypes=[1]), ZERO search_documents calls
    t1 = receive(conn, InboundEvent("T", "I", "doc-rec-a", "A", "dm-A", "private", "model_query"),
                 question="我最近编辑过哪些文档？", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t1
    assert recent_calls[-1] == ("token-A", {"maxResults": 15, "operateTypes": [1]})
    assert search_calls == 0 and "最近编辑过" in ai_cards.updates[-1][1] and "北辰方案" in ai_cards.updates[-1][1]

    # 2. Direct alidocs URL + in-doc keyword search -> ZERO search_documents calls, returns contextual match
    next_tool_call = {"name": DOC_READ.name, "args": {"query": doc_url, "keyword": "回滚"}}
    t2 = receive(conn, InboundEvent("T", "I", "doc-url-a", "A", "dm-A", "private", "model_query"),
                 question=f"在这个文档里找回滚 {doc_url}", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t2
    assert search_calls == 0
    card2 = ai_cards.updates[-1][1]
    assert "**关键词匹配：回滚**" in card2
    assert "**第 1 处**" in card2 and "helm rollback" in card2

    # 3. Internal Gateway channels (outline, list_nodes, versions, permissions) + A/B isolation & /revoke
    receive(conn, InboundEvent("T", "I", "doc-int-a", "A", "dm-A", "private", "model_query"),
            question="内部通道", cipher=question_cipher)
    with conn.transaction():
        lease_a = claim(conn, "T", "I", command="model_query", seconds=60)
    receive(conn, InboundEvent("T", "I", "doc-int-b", "B", "dm-B", "private", "model_query"),
            question="内部通道", cipher=question_cipher)
    with conn.transaction():
        lease_b = claim(conn, "T", "I", command="model_query", seconds=60)

    out_a = read_my_doc(conn, oauth, lease_a, doc_url, scope="outline", dws_mcp=dws, credential_ref=ref_a)
    assert out_a.status == "ok" and len(out_a.outline) == 1 and out_a.outline[0].block_id == "b1"
    assert list_my_doc_nodes(conn, oauth, lease_a, dws_mcp=dws, credential_ref=ref_a).status == "ok"
    assert list_my_doc_versions(conn, oauth, lease_a, doc_url, dws_mcp=dws, credential_ref=ref_a).versions[0].version == 2
    assert list_my_doc_permissions(conn, oauth, lease_a, doc_url, dws_mcp=dws, credential_ref=ref_a).permissions[0].role == "OWNER"

    # Actor B cannot read Actor A's doc (denied) or use Actor A's credential_ref
    assert read_my_doc(conn, oauth, lease_b, doc_url, dws_mcp=dws, credential_ref=ref_b).status == "denied"
    assert list_my_doc_versions(conn, oauth, lease_b, doc_url, dws_mcp=dws, credential_ref=ref_a).status == "denied"

    # /revoke Actor A -> all internal channels immediately denied
    receive(conn, InboundEvent("T", "I", "revoke-a-doc-adv", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    assert read_my_doc(conn, oauth, lease_a, doc_url, scope="outline", dws_mcp=dws, credential_ref=ref_a).status == "denied"
    assert list_my_doc_nodes(conn, oauth, lease_a, dws_mcp=dws, credential_ref=ref_a).status == "denied"
    assert list_my_doc_versions(conn, oauth, lease_a, doc_url, dws_mcp=dws, credential_ref=ref_a).status == "denied"
    assert list_my_doc_permissions(conn, oauth, lease_a, doc_url, dws_mcp=dws, credential_ref=ref_a).status == "denied"


def test_c10_pdf_keyword_search_end_to_end_and_honest_ai_card_header(conn, database, monkeypatch):
    import io
    import requests
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    font_ref = writer._add_object(font)
    for page_text in (b"Adaptive Drift FeatureEngineering Score 0.96. Verify in staging.",
                      b"FeatureEngineering validation is complete."):
        page = writer.add_blank_page(width=400, height=400)
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font_ref}),
        })
        stream = DecodedStreamObject()
        stream.set_data(b"BT /F1 12 Tf 40 350 Td (" + page_text + b") Tj ET")
        page[NameObject("/Contents")] = writer._add_object(stream)
    pdf_buf = io.BytesIO()
    writer.write(pdf_buf)
    pdf_bytes = pdf_buf.getvalue()

    cipher = _cipher(b"7")
    question_cipher = _cipher(b"8")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}), doc_search_enabled=True)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")

    dl_url = "https://download.dingtalk.com/temp/thesis.pdf"

    def fake_get(url, **kwargs):
        if url == DEFAULT_ADMISSION_URL:
            return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})
        assert url == dl_url
        return Mock(status_code=200, headers={"content-length": str(len(pdf_bytes))},
                    iter_content=Mock(return_value=iter([pdf_bytes])), close=Mock())

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            if review := single_read_review(json, {"document_search", "document"}):
                return _json_resp(review)
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {"name": DOC_READ.name, "arguments": '{"query":"抗概念漂移终稿","keyword":"FeatureEngineering"}'},
            }]}}]})
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        mcp_name = json["params"]["name"]
        if mcp_name == "search_documents":
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "documents": [{
                "nodeId": "n-thesis", "name": "抗概念漂移终稿", "docUrl": "", "extension": "pdf", "nodeType": "file",
            }]})
        if mcp_name == "get_document_info":
            return _mcp_resp(json["id"], {
                "success": True, "nodeId": "n-thesis", "name": "抗概念漂移终稿",
                "docUrl": "", "extension": "pdf", "nodeType": "file",
            })
        if mcp_name == "download_file":
            return _mcp_resp(json["id"], {
                "success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(pdf_bytes),
            })
        raise AssertionError(f"unexpected {mcp_name}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    ai_cards = _FakeAICardSender()

    t1 = receive(conn, InboundEvent("T", "I", "pdf-kw-a", "A", "dm-A", "private", "model_query"),
                 question="在抗概念漂移终稿里找一下FeatureEngineering相关内容", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t1
    card = ai_cards.updates[-1][1]
    assert "已在文档中完成检索" in card and "**关键词匹配：FeatureEngineering**" in card
    expected_card_excerpt = (
        "**第 1 处 · PDF 第 1 页**：Adaptive Drift FeatureEngineering Score 0.96. Verify in staging.\n"
        "- **第 2 处 · PDF 第 2 页**：FeatureEngineering validation is complete."
    )
    expected_excerpt = (
        "【第 1 处 · PDF 第 1 页】\n\n“Adaptive Drift FeatureEngineering Score 0.96. Verify in staging.”\n\n"
        "────────────\n\n【第 2 处 · PDF 第 2 页】\n\n“FeatureEngineering validation is complete.”"
    )
    assert expected_card_excerpt in card
    assert "点击链接" not in card

    fallback = receive(conn, InboundEvent("T", "I", "pdf-kw-fallback", "A", "dm-A", "private", "model_query"),
                       question="在测试文档中找 FeatureEngineering", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == fallback
    sender = SimpleNamespace(send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")))
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors) is True
    actor, text = sender.send_group_read_result.call_args.args
    assert actor == "A" and expected_excerpt in text


def test_c10_pptx_and_xlsx_end_to_end_ai_card_and_outbox(conn, database, monkeypatch):
    import requests
    from tests.test_ooxml import _sample_pptx_entries, _sample_xlsx_entries, _zip_bytes

    pptx_bytes = _zip_bytes(_sample_pptx_entries())
    xlsx_bytes = _zip_bytes(_sample_xlsx_entries())
    cipher = _cipher(b"9")
    question_cipher = _cipher(b"a")
    oauth = _oauth(database, cipher)
    dws = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}), doc_search_enabled=True)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")

    pptx_url = "https://download.dingtalk.com/temp/report.pptx"
    xlsx_url = "https://download.dingtalk.com/temp/schedule.xlsx"
    next_call = {"args": {"query": "Q4汇报"}}

    def fake_get(url, **kwargs):
        if url == DEFAULT_ADMISSION_URL:
            return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})
        data = pptx_bytes if url == pptx_url else xlsx_bytes
        return Mock(status_code=200, headers={"content-length": str(len(data))},
                    iter_content=Mock(return_value=iter([data])), close=Mock())

    def fake_post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            if review := single_read_review(json, {"document_search", "document"}):
                return _json_resp(review)
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {
                    "name": DOC_READ.name,
                    "arguments": __import__("json").dumps(next_call["args"], ensure_ascii=False),
                },
            }]}}]})
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        mcp_name = json["params"]["name"]
        args = json["params"]["arguments"]
        if mcp_name == "search_documents":
            kw = args.get("keyword", "")
            if kw == "Q4汇报":
                return _mcp_resp(json["id"], {"success": True, "hasMore": False, "documents": [{
                    "nodeId": "n-pptx", "name": "Q4汇报.pptx", "docUrl": "", "extension": "pptx", "nodeType": "file",
                }]})
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "documents": [{
                "nodeId": "n-xlsx", "name": "迭代排期.xlsx", "docUrl": "", "extension": "xlsx", "nodeType": "file",
            }]})
        if mcp_name == "get_document_info":
            if args["nodeId"] == "n-pptx":
                return _mcp_resp(json["id"], {
                    "success": True, "nodeId": "n-pptx", "name": "Q4汇报.pptx",
                    "docUrl": "", "extension": "pptx", "nodeType": "file",
                })
            return _mcp_resp(json["id"], {
                "success": True, "nodeId": "n-xlsx", "name": "迭代排期.xlsx",
                "docUrl": "", "extension": "xlsx", "nodeType": "file",
            })
        if mcp_name == "download_file":
            if args["nodeId"] == "n-pptx":
                return _mcp_resp(json["id"], {
                    "success": True, "resourceUrl": pptx_url, "headers": {}, "fileSize": len(pptx_bytes),
                })
            return _mcp_resp(json["id"], {
                "success": True, "resourceUrl": xlsx_url, "headers": {}, "fileSize": len(xlsx_bytes),
            })
        raise AssertionError(f"unexpected {mcp_name}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    ai_cards = _FakeAICardSender()

    # 1. PPTX via AI card
    t1 = receive(conn, InboundEvent("T", "I", "pptx-a", "A", "dm-A", "private", "model_query"),
                 question="读一下Q4汇报", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == t1
    card1 = ai_cards.updates[-1][1]
    assert "已读取文档内容" in card1 and "Q4 汇报标题" in card1 and "交付 98%" in card1

    # 2. PPTX keyword location follows playback order, which differs from the XML names.
    next_call["args"] = {"query": "Q4汇报", "keyword": "第二页正文"}
    pptx_lookup = receive(conn, InboundEvent("T", "I", "pptx-lookup", "A", "dm-A", "private", "model_query"),
                          question="在 Q4 汇报里定位第二页正文", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws, ai_card_sender=ai_cards,
    ) == pptx_lookup
    assert "**第 1 处 · 第 2 张幻灯片**" in ai_cards.updates[-1][1]

    # 3. XLSX keyword location via Outbox fallback
    next_call["args"] = {"query": "迭代排期", "keyword": "2026-12-10"}
    t2 = receive(conn, InboundEvent("T", "I", "xlsx-a", "A", "dm-A", "private", "model_query"),
                 question="在迭代排期里找一下2026-12-10", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher, oauth=oauth, dws_mcp=dws,
    ) == t2
    sender = SimpleNamespace(send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")))
    assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors) is True
    actor, text = sender.send_group_read_result.call_args.args
    assert actor == "A" and "2026-12-10" in text and "解析补齐" in text and "SHANGXIAN" not in text
    assert "【第 1 处 · 工作表「迭代排期」】" in text


def test_c10_doc_clarify_interactive_form_card_end_to_end_and_revocation(conn, database, monkeypatch):
    pytest.skip("obsolete legacy flow removed by unified Agent Loop refactor (d1483be): document batch-selection form-card flow no longer exists")
    import requests
    from eureka.tasks.batch_selection import (
        FORM_CARD_TEMPLATE_ID, FORM_FIELD_NAME, ParsedFormCallback, handle_batch_form_callback,
    )
    from eureka.tools.gateway_calendar import run_calendar_batch_pilot

    cipher = _cipher(b"b")
    question_cipher = _cipher(b"c")
    oauth = _oauth(database, cipher)
    binding = StreamBinding("T", "I", "bot")
    dws = DwsMcpSettings(binding, frozenset({"A"}), doc_search_enabled=True)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")

    search_calls = 0
    info_calls: list[str] = []
    content_calls: list[str] = []

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _json_resp({"success": True, "result": {"cliAuthEnabled": True}})

    def fake_post(url, *, headers, json, **kwargs):
        nonlocal search_calls
        if url == "https://model.invalid/v1/chat/completions":
            if review := single_read_review(json, {"document_search", "document"}):
                return _json_resp(review)
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
                "type": "function",
                "function": {"name": DOC_READ.name, "arguments": '{"query":"北辰方案","keyword":"回滚"}'},
            }]}}]})
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        mcp_name = json["params"]["name"]
        args = json["params"]["arguments"]
        if mcp_name == "search_documents":
            search_calls += 1
            return _mcp_resp(json["id"], {"success": True, "hasMore": False, "documents": [
                {"nodeId": "n-dup-1", "name": "北辰方案", "extension": "adoc", "nodeType": "file"},
                {"nodeId": "n-dup-2", "name": "北辰方案", "extension": "adoc", "nodeType": "file"},
            ]})
        if mcp_name == "get_document_info":
            nid = args["nodeId"]
            info_calls.append(nid)
            return _mcp_resp(json["id"], {
                "success": True, "nodeId": nid, "name": "北辰方案",
                "docUrl": f"https://alidocs.dingtalk.com/i/nodes/{nid}",
                "extension": "adoc", "nodeType": "file",
            })
        if mcp_name == "get_document_content":
            nid = args["nodeId"]
            content_calls.append(nid)
            return _mcp_resp(json["id"], {
                "success": True, "nodeId": nid, "title": "北辰方案",
                "docUrl": f"https://alidocs.dingtalk.com/i/nodes/{nid}",
                "markdown": f"# 北辰方案 ({nid})\n\n第二份目录文档中的回滚演练步骤：执行 helm rollback。",
            })
        raise AssertionError(f"unexpected MCP tool {mcp_name}")

    monkeypatch.setattr(requests, "get", fake_get)
    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    ai_cards = _FakeAICardSender()

    # 1. Ambiguous duplicate-title read with form_card_enabled=True -> finishes AI card & stages doc_read form card
    t1 = receive(conn, InboundEvent("T", "I", "doc-card-1", "A", "dm-A", "private", "model_query"),
                 question="在北辰方案里找回滚", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, form_card_enabled=True, ai_card_sender=ai_cards,
    ) == t1
    assert "请确认目标文档" in ai_cards.updates[-1][1]
    assert "找到多篇标题与「北辰方案」相同的可见文档" in ai_cards.updates[-1][1]
    assert search_calls == 1 and info_calls == [] and content_calls == []

    # 2. Deliver the native form card via Outbox (no calendar/todo pilots needed)
    sent_cards: list[tuple[str, str, str, dict]] = []
    updated_cards: list[tuple[str, dict]] = []
    sent_docs: list[tuple[str, str]] = []
    sender = SimpleNamespace(
        send_form_card=lambda emp, *, out_track_id, template_id, card_param_map: (
            sent_cards.append((emp, out_track_id, template_id, card_param_map)) or ("ACCEPTED", "card-rcpt")
        ),
        update_form_card=lambda *, out_track_id, card_param_map: (
            updated_cards.append((out_track_id, card_param_map)) or "ACCEPTED"
        ),
        send_group_read_result=lambda emp, msg: (sent_docs.append((emp, msg)) or ("ACCEPTED", "doc-rcpt")),
        send_revocation=lambda emp: ("ACCEPTED", "rev-rcpt"),
    )
    assert deliver_one(
        conn, "T", "I", sender, oauth=oauth, form_card_enabled=True,
        doc_search_actors=dws.actors, doc_batch_cipher=question_cipher,
    ) is True
    assert len(sent_cards) == 1
    emp, track_id, tpl_id, card_params = sent_cards[0]
    assert emp == "A" and tpl_id == FORM_CARD_TEMPLATE_ID and "回滚" in card_params["question_title"]
    form_fields = json.loads(card_params["form"])["fields"]
    assert form_fields[0]["name"] == FORM_FIELD_NAME
    assert [opt["value"] for opt in form_fields[0]["options"]] == ["opt_1", "opt_2"]
    assert [opt["text"] for opt in form_fields[0]["options"]] == ["北辰方案（在线文档） #1", "北辰方案（在线文档） #2"]

    from uuid import UUID
    batch_uuid = UUID(track_id)

    # 3. Cross-actor click by Actor B is rejected
    with pytest.raises(PermissionError):
        handle_batch_form_callback(
            conn, binding,
            ParsedFormCallback(corp_id="T", batch_id=batch_uuid, user_id="B", cancelled=False, selected_indices=("opt_2",)),
            None, todo_cipher=None, doc_cipher=question_cipher,
        )

    # 4. Actor A selects opt_2 -> confirmed; duplicate click is idempotent
    cb = handle_batch_form_callback(
        conn, binding,
        ParsedFormCallback(corp_id="T", batch_id=batch_uuid, user_id="A", cancelled=False, selected_indices=("opt_2",)),
        None, todo_cipher=None, doc_cipher=question_cipher,
    )
    assert cb.status == "confirmed" and "正在读取文档内容" in cb.card_params["question_desc"]
    dup_cb = handle_batch_form_callback(
        conn, binding,
        ParsedFormCallback(corp_id="T", batch_id=batch_uuid, user_id="A", cancelled=False, selected_indices=("opt_2",)),
        None, todo_cipher=None, doc_cipher=question_cipher,
    )
    assert dup_cb.status == "already_confirmed" and "文档读取请求" in dup_cb.card_params["question_desc"]

    # 5. Worker runs doc_read batch job -> reads n-dup-2 directly by node_id with ZERO search_documents loop
    assert run_calendar_batch_pilot(
        conn, oauth, None, todo_pilot=None, dws_mcp=dws, doc_cipher=question_cipher, sender=sender,
    ) is not None
    assert search_calls == 1 and info_calls == ["n-dup-2"] and content_calls == ["n-dup-2"]

    # 6. Outbox updates selection card to 已完成 AND sends full keyword-matched document excerpt
    assert deliver_one(
        conn, "T", "I", sender, oauth=oauth, form_card_enabled=True,
        doc_search_actors=dws.actors, doc_batch_cipher=question_cipher,
    ) is True
    assert updated_cards[-1][0] == track_id and updated_cards[-1][1]["form_btn_text"] == "已完成"
    assert len(sent_docs) == 1 and sent_docs[0][0] == "A"
    assert "helm rollback" in sent_docs[0][1] and "n-dup-2" in sent_docs[0][1]

    # 7. Cancel click -> CANCELLED with doc-specific copy and zero extra reads
    t2 = receive(conn, InboundEvent("T", "I", "doc-card-2", "A", "dm-A", "private", "model_query"),
                 question="在北辰方案里找回滚", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, form_card_enabled=True,
    ) == t2
    assert deliver_one(
        conn, "T", "I", sender, oauth=oauth, form_card_enabled=True,
        doc_search_actors=dws.actors, doc_batch_cipher=question_cipher,
    ) is True
    cancel_uuid = UUID(sent_cards[-1][1])
    cancel_cb = handle_batch_form_callback(
        conn, binding,
        ParsedFormCallback(corp_id="T", batch_id=cancel_uuid, user_id="A", cancelled=True, selected_indices=()),
        None, todo_cipher=None, doc_cipher=question_cipher,
    )
    assert cancel_cb.status == "cancelled" and "文档选择" in cancel_cb.card_params["question_desc"]

    # 8. /revoke purges pending selection card payload and rejects callback
    t3 = receive(conn, InboundEvent("T", "I", "doc-card-3", "A", "dm-A", "private", "model_query"),
                 question="在北辰方案里找回滚", cipher=question_cipher)
    assert process_model_query(
        conn, "T", "I", cipher, planner, question_cipher,
        oauth=oauth, dws_mcp=dws, form_card_enabled=True,
    ) == t3
    assert deliver_one(
        conn, "T", "I", sender, oauth=oauth, form_card_enabled=True,
        doc_search_actors=dws.actors, doc_batch_cipher=question_cipher,
    ) is True
    rev_uuid = UUID(sent_cards[-1][1])
    receive(conn, InboundEvent("T", "I", "revoke-A-doc-card", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    rev_cb = handle_batch_form_callback(
        conn, binding,
        ParsedFormCallback(corp_id="T", batch_id=rev_uuid, user_id="A", cancelled=False, selected_indices=("opt_1",)),
        None, todo_cipher=None, doc_cipher=question_cipher,
    )
    assert rev_cb.status in ("expired", "grant_revoked")
    assert len(content_calls) == 1


@pytest.mark.parametrize("missing", ["directory_allowed", "messages_allowed", "documents_allowed", None])
def test_legacy_group_reply_cannot_bypass_document_or_group_permissions(missing):
    from eureka.identity.authorization import Principal
    from eureka.tasks.contact_read_reply import take_group_reply

    principal = Principal("T", "I", "A")
    task, grant = uuid4(), uuid4()
    cipher = CredentialCipher(b64encode(bytes(32)).decode())
    payload = cipher.seal_contact_reply(principal, task, "旧版文档摘要")
    conn = Mock()
    conn.execute.return_value.fetchone.return_value = (grant, payload, None)
    permissions = {name: name != missing for name in ("directory_allowed", "messages_allowed", "documents_allowed")}
    with patch.object(CredentialCipher, "credential_is_current", return_value=True):
        result = take_group_reply(conn, principal, task, cipher, **permissions)
    assert result == ("旧版文档摘要" if missing is None else None)


@pytest.mark.parametrize("final_update", ["ACCEPTED", "FAILED"])
def test_folder_scoped_search_through_agent_loop(conn, database, monkeypatch, final_update):
    import requests
    cipher, questions = _cipher(), _cipher(b"q")
    oauth = _oauth(database, cipher)
    _grant_employee(conn, ACTOR_A, cipher, access="token-A")
    dws = DwsMcpSettings(oauth.binding, frozenset({"A"}), doc_search_enabled=True)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    cards = _FakeAICardSender()
    if final_update == "FAILED":
        cards.finish_ai_card = Mock(return_value="FAILED")
    calls = []

    def post(url, *, headers, json, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            if calls:
                return _json_resp({"choices": [{"finish_reason": "stop", "message": {"tool_calls": []}}]})
            schema = next(t["function"] for t in json["tools"] if t["function"]["name"] == DOC_SEARCH.name)
            assert "folder" in schema["parameters"]["properties"]
            fn = {"name": DOC_SEARCH.name, "arguments": '{"folder":"测试1","keyword":"概念偏移"}'}
            return _json_resp({"choices": [{"finish_reason": "tool_calls", "message": {
                "tool_calls": [{"type": "function", "function": fn}]}}]})
        assert headers["x-user-access-token"] == "token-A"
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(json["id"], {"result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        assert url == DEFAULT_DOC_MCP_URL
        name, args = json["params"]["name"], json["params"]["arguments"]
        calls.append(name)
        if name == "search_documents":
            assert args["keyword"] == "测试1"
            data = {"documents": [{"nodeId": "folder1", "nodeType": "folder", "name": "测试1"},
                                  {"nodeId": "outside", "name": "概念偏移外部文件", "extension": "adoc"}]}
        elif name == "list_nodes":
            assert args["folderId"] == "folder1"
            data = {"nodes": [{"nodeId": "inside", "name": "评审材料", "extension": "adoc", "nodeType": "file"},
                              {"nodeId": "image", "name": "图示", "extension": "png", "nodeType": "file"}]}
        else:
            assert args["nodeId"] == "inside" and name in ("get_document_info", "get_document_content")
            data = {"nodeId": "inside", "name": "评审材料", "extension": "adoc", "nodeType": "file",
                    "markdown": "这份报告提到概念偏移。"}
        return _mcp_resp(json["id"], {"success": True, "hasMore": False, **data})

    monkeypatch.setattr(requests, "get", lambda *a, **k: _json_resp({"success": True, "result": {"cliAuthEnabled": True}}))
    monkeypatch.setattr(requests, "post", post)
    task = receive(conn, InboundEvent("T", "I", "folder", "A", "dm-A", "private", "model_query"),
                   question="在测试1文件夹搜索包含概念偏移的文档", cipher=questions)
    assert process_model_query(conn, "T", "I", cipher, planner, questions, oauth=oauth,
                               dws_mcp=dws, ai_card_sender=cards) == task
    assert calls == ["search_documents", "list_nodes", "get_document_info", "get_document_content"]
    if final_update == "FAILED":
        cards.finish_ai_card.assert_called_once()
        sender = SimpleNamespace(send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")))
        assert deliver_one(conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors)
        actor, text = sender.send_group_read_result.call_args.args
        assert actor == "A"
    else:
        text = cards.updates[-1][1]
        assert conn.execute("SELECT count(*) FROM reply_outbox WHERE task_id=%s", (task,)).fetchone() == (0,)
    assert "评审材料" in text and "外部文件" not in text and "未能完整检查" in text


def test_folder_refuses_ambiguous_names_and_revoked_read(monkeypatch):
    from eureka.integrations.dingtalk.dws_docs import DwsDocItem
    from eureka.tools import gateway_documents as gateway
    a, b = (DwsDocItem(k, "同名", node_type="folder") for k in ("a", "b"))
    listed = Mock(return_value=gateway.DocSearchOutcome("ok", items=(DwsDocItem("n", "文档", extension="adoc"),)))
    monkeypatch.setattr(gateway, "list_my_doc_nodes", listed)
    monkeypatch.setattr(gateway, "search_my_docs", Mock(side_effect=[
        gateway.DocSearchOutcome("ok", items=(a, b)), gateway.DocSearchOutcome("ok", items=(a,))]))
    monkeypatch.setattr(gateway, "read_my_doc_by_query", Mock(return_value=gateway.DocReadOutcome("denied")))
    args = (None, None, None, "同名", "关键词", None)
    assert gateway._search_folder(*args, dws_mcp=None, credential_ref=None).folder_issue == "ambiguous"
    listed.assert_not_called()
    assert gateway._search_folder(*args, dws_mcp=None, credential_ref=None).status == "denied"
    with pytest.raises(ValueError):
        DOC_SEARCH.parse_arguments({"folder": "目录", "recent_mode": "visited"})


def test_doc_failure_stage_is_visible_without_disclosing_query():
    from eureka.tasks.doc_read_reply import format_doc_read_reply
    from eureka.tools.gateway_documents import DocReadOutcome
    outcome = DocReadOutcome("unavailable", "隐藏标题", failure_stage="download")
    body = format_doc_read_reply(outcome, authorized=False)
    assert "下载" in body and "隐藏标题" not in body
