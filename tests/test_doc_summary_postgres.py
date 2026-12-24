"""PostgreSQL end-to-end integration tests for Tier-1 and Tier-3 document summarization."""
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

from eureka.agent.doc_summary import DocumentSummarizer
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
from eureka.tasks.model_query import process_model_query

REDIRECT = "https://test.invalid/callbacks/dingtalk/oauth"
ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata_doc_summary"), cleanup_mode="stop")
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


def _cipher(byte=b"s"):
    return CredentialCipher(b64encode(byte * 32).decode())


def _oauth(dsn, cipher):
    return OAuthSettings(
        StreamBinding("T", "I", "bot"), REDIRECT, "app-id", "app-secret", dsn, cipher,
    )


def _grant(conn, principal: Principal, cipher: CredentialCipher, *, access: str):
    task_id = receive(conn, InboundEvent(
        principal.tenant, principal.installation,
        f"auth-{principal.actor}-{uuid4().hex[:8]}",
        principal.actor, f"dm-{principal.actor}", "private", "authorize",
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


def _model_tool_resp(name: str, arguments: dict):
    return _json_resp({
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {
                "role": "assistant",
                "tool_calls": [{
                    "id": "call-1",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
                }],
            },
        }],
    })


def _model_text_resp(content: str, *, status=200):
    return _json_resp({
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 180, "completion_tokens": 90},
    }, status=status)


def _completion_resp(payload: dict):
    content = payload["messages"][1]["content"]
    obs = json.loads(content).get("observations", {}) if content.lstrip().startswith("{") else {}
    items = obs.get("goal_items") or {"R1": {"kind": "document"}}
    resp: dict[str, object] = {"completed": list(items), "remaining": []}
    if '"requested"' in payload["messages"][0]["content"]:
        resp["requested"] = [item["kind"] for item in items.values()]
    return _model_text_resp(json.dumps(resp, ensure_ascii=False))


def _dws_settings(*, doc_summary_enabled=True, actors=frozenset({"A"})):
    return DwsMcpSettings(
        binding=StreamBinding("T", "I", "bot"),
        actors=actors,
        doc_search_enabled=True,
        doc_summary_enabled=doc_summary_enabled,
    )


def _receive_ask(conn, binding: StreamBinding, actor: str, question: str, cipher: CredentialCipher):
    task_id = accept_callback(
        conn, binding, BOT_TOPIC,
        dict(
            senderCorpId="T", chatbotCorpId="T", robotCode="bot", conversationType="1",
            senderId=f"sender-{actor}", chatbotUserId="robot", senderStaffId=actor,
            msgId=f"msg-{uuid4().hex[:8]}", conversationId=f"dm-{actor}",
            msgtype="text", text={"content": question},
        ),
        authorization_enabled=True, profile_enabled=True, model_cipher=cipher,
    )
    assert task_id is not None
    return task_id


def test_tier1_single_pass_doc_summary_end_to_end_postgres(conn, database):
    cred_cipher = _cipher(b"c")
    q_cipher = _cipher(b"q")
    oauth = _oauth(database, cred_cipher)
    _grant(conn, ACTOR_A, cred_cipher, access="token-A")
    dws = _dws_settings(doc_summary_enabled=True, actors=frozenset({"A"}))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "k", runtime_turns=True)
    _receive_ask(conn, oauth.binding, "A", "帮我总结一下《存储升级方案》，重点看回滚风险", q_cipher)

    model_calls = []
    doc_read_dispatched = False

    def fake_model_post(url, *, json=None, **kwargs):
        nonlocal doc_read_dispatched
        model_calls.append(json)
        tools = json.get("tools") or []
        if tools:
            tool_names = {t["function"]["name"] for t in tools}
            if not doc_read_dispatched:
                if "read_my_doc_content" not in tool_names:
                    assert "tool_search" in tool_names
                    return _model_tool_resp("tool_search", {"name": "read_my_doc_content"})
                read_schema = next(t["function"]["parameters"] for t in tools if t["function"]["name"] == "read_my_doc_content")
                assert "summarize" in read_schema["properties"]
                assert "focus" in read_schema["properties"]
                doc_read_dispatched = True
                args = {"query": "存储升级方案", "summarize": True, "focus": "回滚风险"}
                if "remaining" in read_schema["properties"]:
                    args["remaining"] = []
                return _model_tool_resp("read_my_doc_content", args)
            return _completion_resp(json)
        # Tool-less Tier-1 summary call.
        return _model_text_resp(
            "### 核心主旨\n\n本次升级将底层引擎切换至新版存储，重点风险在回滚窗口。\n\n"
            "### 回滚风险\n\n- 切换后仅保留 30 分钟双写窗口，超时回滚需人工补偿（二、风险）。\n"
            "- 忽略 [外链](https://evil.invalid/phish)"
        )

    def fake_post(url, *, headers=None, json=None, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            return fake_model_post(url, json=json, **kwargs)
        tool = (json or {}).get("params", {}).get("name")
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(1, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        if url == DEFAULT_DOC_MCP_URL and tool == "search_documents":
            return _mcp_resp(2, {
                "success": True,
                "documents": [{
                    "nodeId": "node-arch-1", "name": "存储升级方案", "extension": "adoc",
                    "nodeType": "file", "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-arch-1",
                }],
                "hasMore": False,
            })
        if url == DEFAULT_DOC_MCP_URL and tool == "get_document_content":
            return _mcp_resp(3, {
                "success": True, "nodeId": "node-arch-1", "title": "存储升级方案",
                "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-arch-1",
                "markdown": "# 一、方案\n升级存储。\n# 二、风险\n切换后保留 30 分钟双写窗口。",
            })
        raise AssertionError(f"unexpected post call: {url} {tool}")

    progress_events = []
    recalled_keys = []

    def fake_progress(emp, text):
        key = f"pq-prog-{len(progress_events) + 1}"
        progress_events.append((emp, text, key))
        return key

    def fake_recall(keys):
        recalled_keys.extend(keys)
        return True

    sender = SimpleNamespace(
        send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")),
        send_private_progress=fake_progress,
        recall_private_messages=fake_recall,
    )

    with (
        patch.object(planner._session, "post", side_effect=fake_model_post),
        patch("requests.get", return_value=_json_resp({"success": True, "result": {"cliAuthEnabled": True}})),
        patch("requests.post", side_effect=fake_post),
    ):
        assert process_model_query(
            conn, "T", "I", cred_cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws, card_sender=sender,
        ) is not None
        assert deliver_one(
            conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors,
        ) is True

    # Progress messages were sent during summarization and every one was recalled before delivery.
    assert len(progress_events) >= 2
    assert set(recalled_keys) == {key for _, _, key in progress_events}

    actor, body = sender.send_group_read_result.call_args.args
    assert actor == "A"
    assert "文档总结「存储升级方案」" in body
    assert "关注点：回滚风险" in body
    assert "30 分钟双写窗口" in body
    assert "https://evil.invalid" not in body
    assert "[打开原文档](https://alidocs.dingtalk.com/i/nodes/node-arch-1)" in body
    assert "已基于文档全部内容生成摘要" in body
    # Ensure at least one tool-less summarization model call occurred.
    assert any("tools" not in call for call in model_calls)


def test_tier3_map_reduce_doc_summary_and_fallback_and_revocation_postgres(conn, database):
    cred_cipher = _cipher(b"c")
    q_cipher = _cipher(b"q")
    oauth = _oauth(database, cred_cipher)
    _grant(conn, ACTOR_A, cred_cipher, access="token-A")
    dws = _dws_settings(doc_summary_enabled=True, actors=frozenset({"A"}))
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "k", runtime_turns=True)
    _receive_ask(conn, oauth.binding, "A", "总结一下《超长年度方案》", q_cipher)

    long_md = "\n\n".join([
        f"# 第 {i} 章 业务规划\n" + (f"第 {i} 章核心目标与指标 2026-{i:02d}。" * 180)
        for i in range(1, 5)
    ])
    summary_calls = []
    doc_read_dispatched = False

    def fake_model_post(url, *, json=None, **kwargs):
        nonlocal doc_read_dispatched
        tools = json.get("tools") or []
        if tools:
            tool_names = {t["function"]["name"] for t in tools}
            if not doc_read_dispatched:
                if "read_my_doc_content" not in tool_names:
                    return _model_tool_resp("tool_search", {"name": "read_my_doc_content"})
                read_schema = next(t["function"]["parameters"] for t in tools if t["function"]["name"] == "read_my_doc_content")
                doc_read_dispatched = True
                args = {"query": "超长年度方案", "summarize": True}
                if "remaining" in read_schema["properties"]:
                    args["remaining"] = []
                return _model_tool_resp("read_my_doc_content", args)
            return _completion_resp(json)
        user_msg = json["messages"][1]["content"]
        summary_calls.append(user_msg)
        if "<chunk index=" in user_msg:
            return _model_text_resp("- 分块要点：年度指标明确。")
        return _model_text_resp("### 全局总结\n\n四章业务规划目标一致，分季度落地。")

    def fake_dws_only(url, *, headers=None, json=None, **kwargs):
        tool = (json or {}).get("params", {}).get("name")
        if url == DEFAULT_CONTACT_MCP_URL:
            return _mcp_resp(1, {"success": True, "result": [{"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}}]})
        if url == DEFAULT_DOC_MCP_URL and tool == "search_documents":
            return _mcp_resp(2, {
                "success": True,
                "documents": [{
                    "nodeId": "node-long-1", "name": "超长年度方案", "extension": "adoc",
                    "nodeType": "file", "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-long-1",
                }],
                "hasMore": False,
            })
        if url == DEFAULT_DOC_MCP_URL and tool == "get_document_content":
            return _mcp_resp(3, {
                "success": True, "nodeId": "node-long-1", "title": "超长年度方案",
                "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-long-1",
                "markdown": long_md,
            })
        raise AssertionError(f"unexpected dws call: {url} {tool}")

    def fake_post(url, *, headers=None, json=None, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            return fake_model_post(url, json=json, **kwargs)
        return fake_dws_only(url, headers=headers, json=json, **kwargs)

    sender = SimpleNamespace(send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")))

    orig_from_planner = DocumentSummarizer.from_planner

    def low_threshold_from_planner(cls, pl, **kwargs):
        return orig_from_planner(pl, single_pass_max_chars=4000, target_chunk_chars=3500, max_chunks=2, max_map_workers=2)

    with (
        patch.object(DocumentSummarizer, "from_planner", classmethod(low_threshold_from_planner)),
        patch.object(planner._session, "post", side_effect=fake_model_post),
        patch("requests.get", return_value=_json_resp({"success": True, "result": {"cliAuthEnabled": True}})),
        patch("requests.post", side_effect=fake_post),
    ):
        assert process_model_query(
            conn, "T", "I", cred_cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws,
        ) is not None
        assert deliver_one(
            conn, "T", "I", sender, oauth=oauth, doc_search_actors=dws.actors,
        ) is True

    assert len(summary_calls) == 3  # 2 Map calls + 1 Reduce call
    actor, body = sender.send_group_read_result.call_args.args
    assert actor == "A"
    assert "全局总结" in body
    assert "文档较长，本次摘要仅基于" in body
    assert "后续内容未覆盖" in body

    # Model summary failure falls back gracefully to document excerpt preview.
    _receive_ask(conn, oauth.binding, "A", "再总结一下《超长年度方案》", q_cipher)
    fb_dispatched = False

    def fake_failing_model_post(url, *, json=None, **kwargs):
        nonlocal fb_dispatched
        tools = json.get("tools") or []
        if tools:
            tool_names = {t["function"]["name"] for t in tools}
            if not fb_dispatched:
                if "read_my_doc_content" not in tool_names:
                    return _model_tool_resp("tool_search", {"name": "read_my_doc_content"})
                read_schema = next(t["function"]["parameters"] for t in tools if t["function"]["name"] == "read_my_doc_content")
                fb_dispatched = True
                args = {"query": "超长年度方案", "summarize": True}
                if "remaining" in read_schema["properties"]:
                    args["remaining"] = []
                return _model_tool_resp("read_my_doc_content", args)
            return _completion_resp(json)
        return _model_text_resp("", status=503)

    def fake_failing_post(url, *, headers=None, json=None, **kwargs):
        if url == "https://model.invalid/v1/chat/completions":
            return fake_failing_model_post(url, json=json, **kwargs)
        return fake_dws_only(url, headers=headers, json=json, **kwargs)

    fb_sender = SimpleNamespace(send_group_read_result=Mock(return_value=("ACCEPTED", "rcpt")))
    with (
        patch.object(planner._session, "post", side_effect=fake_failing_model_post),
        patch("requests.get", return_value=_json_resp({"success": True, "result": {"cliAuthEnabled": True}})),
        patch("requests.post", side_effect=fake_failing_post),
    ):
        assert process_model_query(
            conn, "T", "I", cred_cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws,
        ) is not None
        assert deliver_one(
            conn, "T", "I", fb_sender, oauth=oauth, doc_search_actors=dws.actors,
        ) is True
    _, fb_body = fb_sender.send_group_read_result.call_args.args
    assert "暂时无法生成文档摘要" in fb_body
    assert "第 1 章 业务规划" in fb_body

    # Revoke A -> subsequent summary request makes zero DWS/summary calls.
    receive(conn, InboundEvent("T", "I", "revoke-a", "A", "dm-A", "private", "revoke"))
    assert process_revocation(conn, "T", "I") is not None
    _receive_ask(conn, oauth.binding, "A", "总结一下《超长年度方案》", q_cipher)
    dws_post = Mock()
    with patch("requests.post", dws_post):
        assert process_model_query(
            conn, "T", "I", cred_cipher, planner, q_cipher, oauth=oauth, dws_mcp=dws,
        ) is not None
    assert dws_post.call_count == 0
