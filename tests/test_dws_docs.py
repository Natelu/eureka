"""Unit tests for C09 document search and C10 document Markdown reading over DWS Doc MCP."""
from datetime import datetime, timezone
import json
from unittest.mock import Mock

import pytest

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_docs import (
    DwsDocItem,
    read_doc_content_dws_mcp,
    search_docs_dws_mcp,
)
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_DOC_MCP_URL,
    DwsMcpSettings,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tasks.doc_read_reply import (
    MAX_CARD_DOC_EXCERPT_CHARS,
    format_doc_read_reply,
    format_doc_search_reply,
)
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH
from eureka.tools.gateway_documents import (
    DOC_READ_TOOL,
    DOC_SEARCH_TOOL,
    DocReadOutcome,
    DocSearchOutcome,
)
from eureka.tools.group_tools import direct_lookup_kind

ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


def _settings(*, doc_search_enabled=True, actors=frozenset({"A"})):
    return DwsMcpSettings(
        binding=StreamBinding("T", "I", "bot"),
        actors=actors,
        doc_search_enabled=doc_search_enabled,
    )


def _resp(payload, *, status=200):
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
    return _resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}]},
    })


def _profile_resp(corp="T", actor="A"):
    return _mcp_resp(1, {"success": True, "result": [{"orgEmployeeModel": {"corpId": corp, "orgUserId": actor}}]})


def _admission_ok():
    return _resp({"success": True, "result": {"cliAuthEnabled": True}})


def test_c09_search_docs_paginates_dedups_validates_urls_and_handles_revocation(monkeypatch):
    s = _settings()
    row1 = {
        "nodeId": "node-1",
        "name": "北辰[方案]说明",
        "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-1",
        "extension": "adoc",
        "nodeType": "file",
        "updateTime": 1796697600000,
    }
    row2 = {
        "nodeId": "node-2",
        "name": "测试多维表",
        "docUrl": "https://evil.example/phish",  # Unsafe URL must be dropped
        "extension": "able",
        "nodeType": "file",
        "createTime": 1796611200000,
    }
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))
    post_mock = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [row1], "hasMore": True, "nextPageToken": "tok-2"}),
        _mcp_resp(3, {"success": True, "documents": [row1, row2], "hasMore": False}),
    ])
    monkeypatch.setattr("requests.post", post_mock)

    res = search_docs_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        grant_is_current=lambda: True, keyword="北辰", extensions=("adoc",),
    )
    assert res.status == "ok" and len(res.items) == 2
    assert res.items[0].node_id == "node-1" and res.items[0].is_readable_markdown is True
    assert res.items[0].doc_url == "https://alidocs.dingtalk.com/i/nodes/node-1"
    assert res.items[1].node_id == "node-2" and res.items[1].is_readable_markdown is False
    assert res.items[1].doc_url == ""  # non-dingtalk.com stripped
    assert post_mock.call_args_list[1].args[0] == DEFAULT_DOC_MCP_URL
    first_args = post_mock.call_args_list[1].kwargs["json"]["params"]["arguments"]
    assert first_args == {"pageSize": 10, "keyword": "北辰", "extensions": ["adoc"]}
    second_args = post_mock.call_args_list[2].kwargs["json"]["params"]["arguments"]
    assert second_args["pageToken"] == "tok-2"

    # Empty search -> no_match
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [], "hasMore": False}),
    ]))
    empty = search_docs_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        grant_is_current=lambda: True, keyword="不存在的文档",
    )
    assert empty.status == "no_match" and empty.items == ()

    # Stagnant cursor (repeats tok-2) -> partial without looping
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [row1], "hasMore": True, "nextPageToken": "tok-2"}),
        _mcp_resp(3, {"success": True, "documents": [row2], "hasMore": True, "nextPageToken": "tok-2"}),
    ]))
    partial = search_docs_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A", grant_is_current=lambda: True,
    )
    assert partial.status == "partial" and len(partial.items) == 2

    # Unadmitted actor or disabled switch -> denied with ZERO network calls
    noop_get, noop_post = Mock(), Mock()
    monkeypatch.setattr("requests.get", noop_get)
    monkeypatch.setattr("requests.post", noop_post)
    assert search_docs_dws_mcp(
        principal=ACTOR_B, settings=s, access_token="tok-B", grant_is_current=lambda: True,
    ).status == "denied"
    assert search_docs_dws_mcp(
        principal=ACTOR_A, settings=_settings(doc_search_enabled=False),
        access_token="tok-A", grant_is_current=lambda: True,
    ).status == "denied"
    noop_get.assert_not_called()
    noop_post.assert_not_called()

    # Revocation mid-pagination aborts immediately
    checks = iter([True, True, True, True, False])
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))
    rev_post = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [row1], "hasMore": True, "nextPageToken": "tok-2"}),
    ])
    monkeypatch.setattr("requests.post", rev_post)
    assert search_docs_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A", grant_is_current=lambda: next(checks),
    ).status == "denied"
    assert rev_post.call_count == 2


def test_c10_read_doc_content_adoc_truncation_unsupported_type_and_mismatch(monkeypatch):
    s = _settings()
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))

    # 1. Valid adoc -> reads Markdown and respects max_chars truncation
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "nodeId": "node-1", "name": "北辰方案",
            "extension": "adoc", "nodeType": "file",
            "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-1",
        }),
        _mcp_resp(3, {
            "success": True, "nodeId": "node-1", "title": "北辰方案",
            "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-1",
            "markdown": "# 标题\n" + ("正文内容" * 50),
        }),
    ]))
    ok = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="node-1", grant_is_current=lambda: True, max_chars=40,
    )
    assert ok.status == "ok" and ok.truncated is True and len(ok.content) <= 40
    assert ok.title == "北辰方案" and ok.doc_url == "https://alidocs.dingtalk.com/i/nodes/node-1"

    # 2. Non-adoc (able) -> returns unsupported_type BEFORE calling get_document_content
    able_post = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "nodeId": "node-able", "name": "排期多维表",
            "extension": "able", "nodeType": "file",
            "docUrl": "https://alidocs.dingtalk.com/i/nodes/node-able",
        }),
    ])
    monkeypatch.setattr("requests.post", able_post)
    unsupported = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="node-able", grant_is_current=lambda: True,
    )
    assert unsupported.status == "unsupported_type" and unsupported.extension == "able"
    assert able_post.call_count == 2  # Never called get_document_content

    # 3. Folder -> unsupported_type
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "nodeId": "node-dir", "name": "项目资料夹",
            "extension": "", "nodeType": "folder",
        }),
    ]))
    folder = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="node-dir", grant_is_current=lambda: True,
    )
    assert folder.status == "unsupported_type"

    # 4. Upstream returns mismatched nodeId in body -> unavailable (fail-closed)
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "node-1", "name": "A", "extension": "adoc", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "nodeId": "node-OTHER", "title": "Other", "markdown": "secret"}),
    ]))
    mismatch = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="node-1", grant_is_current=lambda: True,
    )
    assert mismatch.status == "unavailable" and mismatch.content == ""


def test_doc_tools_parsing_and_planner_gating(monkeypatch):
    # Direct lookup classifier never hijacks doc queries as group/person lookups
    for q in ("帮我找一下算力方案文档", "搜一下项目评审群文档", "找文档：周报", "读一下《北辰方案》的内容"):
        assert direct_lookup_kind(q) is None

    # Search args parsing (optional keyword + extensions + quote stripping)
    p1 = DOC_SEARCH.parse_arguments({})
    assert p1.tool_id == DOC_SEARCH_TOOL and p1.doc_query is None and p1.doc_extensions == ()

    p2 = DOC_SEARCH.parse_arguments({"keyword": "《北辰方案》", "extensions": ["ADOC", "pdf", "adoc"]})
    assert p2.doc_query == "北辰方案" and p2.doc_extensions == ("adoc", "pdf")

    with pytest.raises(ValueError):
        DOC_SEARCH.parse_arguments({"keyword": "x" * 65})
    with pytest.raises(ValueError):
        DOC_SEARCH.parse_arguments({"extensions": ["bad/ext"]})
    with pytest.raises(ValueError):
        DOC_SEARCH.parse_arguments({"extra": "nope"})

    # Read args parsing
    r1 = DOC_READ.parse_arguments({"query": "《测试文档》"})
    assert r1.tool_id == DOC_READ_TOOL and r1.doc_query == "测试文档"
    with pytest.raises(ValueError):
        DOC_READ.parse_arguments({})
    with pytest.raises(ValueError):
        DOC_READ.parse_arguments({"query": "   "})

    # Planner only exposes doc tools when doc_search_enabled=True
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    seen_tools: list[set[str]] = []

    def fake_post(url, *, json, **kwargs):
        seen_tools.append({t["function"]["name"] for t in json["tools"]})
        return _resp({"choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [{
            "type": "function",
            "function": {"name": DOC_SEARCH.name, "arguments": '{"keyword":"周报"}'},
        }]}}]})

    monkeypatch.setattr("requests.post", fake_post)
    prop = planner.plan_tool("找一下周报文档", doc_search_enabled=True)
    assert prop is not None and prop.tool_id == DOC_SEARCH_TOOL and prop.doc_query == "周报"
    assert DOC_SEARCH.name in seen_tools[-1] and DOC_READ.name in seen_tools[-1]

    # When doc_search_enabled=False, doc tools are not advertised and hallucinated call is rejected
    with pytest.raises(PlanningFailed):
        planner.plan_tool("找一下周报文档", doc_search_enabled=False)
    assert DOC_SEARCH.name not in seen_tools[-1] and DOC_READ.name not in seen_tools[-1]


def test_doc_reply_formatting_never_leaks_unauthorized_data_and_bounds_excerpts():
    item_adoc = DwsDocItem(
        node_id="n1", name="机密[周报]", doc_url="https://alidocs.dingtalk.com/i/nodes/n1",
        extension="adoc", node_type="file", updated_at=datetime(2026, 12, 8, 2, 0, tzinfo=timezone.utc),
    )
    item_able = DwsDocItem(
        node_id="n2", name="排期表", doc_url="https://alidocs.dingtalk.com/i/nodes/n2",
        extension="able", node_type="file",
    )

    # Unauthorized search & read NEVER leak titles, URLs, or body
    s_denied = format_doc_search_reply(DocSearchOutcome("ok", "周报", items=(item_adoc,)), authorized=False)
    assert "机密" not in s_denied and "alidocs" not in s_denied and "/authorize" in s_denied

    r_denied = format_doc_read_reply(
        DocReadOutcome("ok", "周报", doc=item_adoc, content="敏感正文内容"), authorized=False,
    )
    assert "机密" not in r_denied and "敏感正文" not in r_denied and "/authorize" in r_denied

    # Authorized search formats escaped Markdown links + Beijing date + read hint
    s_ok = format_doc_search_reply(DocSearchOutcome("ok", "周报", items=(item_adoc, item_able)), authorized=True)
    assert "[机密［周报］](https://alidocs.dingtalk.com/i/nodes/n1)（在线文档 · 2026-12-08）" in s_ok
    assert "[排期表](https://alidocs.dingtalk.com/i/nodes/n2)（多维表）" in s_ok
    assert "读一下《文档标题》的内容" in s_ok

    # Authorized read: unsupported_type, clarify, and bounded excerpt
    r_unsup = format_doc_read_reply(DocReadOutcome("unsupported_type", "排期表", doc=item_able), authorized=True)
    assert "多维表" in r_unsup and "仅支持读取钉钉在线文档（adoc）" in r_unsup and "nodes/n2" in r_unsup

    r_clarify = format_doc_read_reply(
        DocReadOutcome("clarify", "周报", candidates=(item_adoc, item_able)), authorized=True,
    )
    assert "多篇" in r_clarify and "机密［周报］" in r_clarify and "排期表" in r_clarify

    long_body = "A" * (MAX_CARD_DOC_EXCERPT_CHARS + 500)
    r_long = format_doc_read_reply(
        DocReadOutcome("ok", "周报", doc=item_adoc, content=long_body, truncated=False), authorized=True,
    )
    assert f"前 {MAX_CARD_DOC_EXCERPT_CHARS} 字" in r_long
    assert "A" * (MAX_CARD_DOC_EXCERPT_CHARS + 1) not in r_long
