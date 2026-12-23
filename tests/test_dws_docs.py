"""Unit tests for C09 document search and C10 document Markdown reading over DWS Doc MCP."""
from contextlib import nullcontext
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from requests.structures import CaseInsensitiveDict

from eureka.agent.planner import ChatPlanner, PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_docs import (
    MAX_DOC_CONTENT_CHARS,
    MAX_SEARCHABLE_TEXT_CHARS,
    DocKeywordMatch,
    DwsDocItem,
    _download_file_bytes,
    extract_doc_keyword_matches,
    list_doc_nodes_dws_mcp,
    list_doc_permissions_dws_mcp,
    list_doc_versions_dws_mcp,
    list_recent_docs_dws_mcp,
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
from eureka.tasks.model_read_outcomes import doc_read_outcome
from eureka.tools import gateway_documents
from eureka.tools.doc_tools import DOC_READ, DOC_SEARCH
from eureka.tools.gateway_documents import (
    DOC_READ_TOOL,
    DOC_SEARCH_TOOL,
    DocReadOutcome,
    DocSearchOutcome,
)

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
        iter_content=Mock(side_effect=lambda **_: iter([text.encode("utf-8")])),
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


@pytest.fixture
def read_title(monkeypatch):
    conn = SimpleNamespace(transaction=nullcontext)
    current = Mock(return_value=True)
    oauth = SimpleNamespace(cipher=SimpleNamespace(credential_is_current=current))
    lease = SimpleNamespace(tenant="T", installation="I")
    monkeypatch.setattr(gateway_documents, "profile_subject", lambda *_: "A")
    monkeypatch.setattr(gateway_documents, "resolve_active_delegated_token", lambda *_: ("grant-A", "token-A"))
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))
    post = Mock()
    monkeypatch.setattr("requests.post", post)

    def read(query, responses, *, node_id=None, content_keyword=None):
        post.side_effect = [_profile_resp(), *responses]
        return gateway_documents.read_my_doc_by_query(
            conn, oauth, lease, query, node_id=node_id, content_keyword=content_keyword,
            dws_mcp=_settings(), credential_ref="grant-A",
        )

    return read, post, current


def _title_row(node_id, name, extension="adoc"):
    return {"nodeId": node_id, "name": name, "extension": extension}


def _title_page(request_id, *rows, cursor=None):
    return _mcp_resp(request_id, {
        "success": True, "documents": rows, "hasMore": cursor is not None, "nextPageToken": cursor,
    })


def test_c10_title_read_follows_cursor_past_weak_matches(read_title):
    read, post, _ = read_title
    exact = _title_row("node-3", "北辰 方案")
    outcome = read("【北辰方案】", [
        _title_page(2, _title_row("node-1", "北辰方案附录"), _title_row("node-2", "每周例会"), cursor="next"),
        _title_page(3, exact),
        _mcp_resp(3, {"success": True, "nodeId": "node-3", "markdown": "目标正文"}),
    ])
    args = [call.kwargs["json"]["params"] for call in post.call_args_list]
    assert [call["name"] for call in args] == [
        "get_current_user_profile", "search_documents", "search_documents", "get_document_content",
    ]
    assert args[1]["arguments"] == {"pageSize": 30, "keyword": "北辰方案"}
    assert args[2]["arguments"]["pageToken"] == "next"
    assert outcome.status == "ok" and outcome.doc.node_id == "node-3"
    assert outcome.content == "目标正文"


@pytest.mark.parametrize(("query", "rows", "reason", "expected"), [
    ("北辰方案", [
        ("node-1", "北辰方案", "adoc"), ("node-2", "每周例会", "adoc"), ("node-3", "北辰 方案", "adoc"),
    ], "multiple_titles", ("node-1", "node-3")),
    ("北辰方案", [
        ("node-1", "北辰方案补充材料", "adoc"), ("node-2", "北辰方案附录", "adoc"),
        ("node-3", "每周例会", "adoc"),
    ], "title_contains", ("node-2", "node-1")),
    ("北辰方案 v1.2", [
        ("node-1", "北辰方案 v12", "adoc"), ("node-2", "每周例会", "adoc"),
    ], "title_fuzzy", ("node-1",)),
    ("北辰方案", [("node-1", "每周例会", "adoc")], "body_only_fallback", ("node-1",)),
])
def test_c10_title_read_disambiguates_only_the_best_matching_layer(read_title, query, rows, reason, expected):
    read, post, _ = read_title
    page = _title_page(2, *(_title_row(*row) for row in rows))
    outcome = read(query, [page])
    assert outcome.status == "clarify" and outcome.clarify_reason == reason
    assert tuple(item.node_id for item in outcome.candidates) == expected
    assert post.call_count == 2  # Identity check and one search. Zero metadata/content calls.
    reply = format_doc_read_reply(outcome, authorized=True)
    assert "目标文档的链接" in reply
    assert "每周例会" not in reply or reason == "body_only_fallback"


def test_c10_title_read_preserves_explicit_suffix_and_detects_cross_page_duplicates(read_title):
    read, post, _ = read_title
    exact = _title_row("node-2", "Project V1.2", "ppt")
    # Complete single-page search resolves directly to unsupported_type with zero second page
    outcome = read("《Ｐｒｏｊｅｃｔ Ｖ１．２．ＰＰＴ》", [
        _title_page(2, _title_row("node-1", "Project V1.2", "adoc"), exact),
    ])
    assert post.call_args.kwargs["json"]["params"]["arguments"]["keyword"] == "Project V1.2"
    assert outcome.status == "unsupported_type" and outcome.doc.node_id == "node-2"
    assert post.call_count == 2

    # Cross-page duplicate exact title is NOT missed when page 1 has only 1 exact match and hasMore=True
    post.reset_mock()
    dup = read("北辰方案", [
        _title_page(2, _title_row("node-1", "北辰方案"), cursor="p2"),
        _title_page(3, _title_row("node-2", "北辰 方案")),
    ])
    assert dup.status == "clarify" and dup.clarify_reason == "multiple_titles"
    assert tuple(c.node_id for c in dup.candidates) == ("node-1", "node-2")
    assert post.call_count == 3

    # When page 1 ALREADY has >=2 exact matches, stop_when halts immediately without page 2
    post.reset_mock()
    early = read("北辰方案", [
        _title_page(2, _title_row("node-1", "北辰方案"), _title_row("node-2", "北辰 方案"), cursor="not-needed"),
    ])
    assert early.status == "clarify" and early.clarify_reason == "multiple_titles"
    assert post.call_count == 2


def test_c10_unique_title_contains_direct_read_and_incomplete_guard(read_title):
    read, post, _ = read_title

    # Unique title_contains on complete search (including separators like '-' or '_v2') reads directly
    for name in ("北辰方案_v2", "北辰-方案"):
        post.reset_mock()
        outcome = read("北辰方案", [
            _title_page(2, _title_row("node-1", name), _title_row("node-2", "每周例会")),
            _mcp_resp(3, {"success": True, "nodeId": "node-1", "markdown": f"{name}正文"}),
        ])
        assert outcome.status == "ok" and outcome.doc.node_id == "node-1" and f"{name}正文" in outcome.content
        assert post.call_count == 3  # profile + search + content (0 duplicate profile/info)

    # Same single title_contains when search is incomplete -> stays clarify (never blindly guesses)
    post.reset_mock()
    incomplete = read("北辰方案", [
        _title_page(2, _title_row("node-1", "北辰方案_v2"), cursor="p2"),
        _title_page(3, cursor="p3"),
    ])
    assert incomplete.status == "clarify" and incomplete.clarify_reason == "title_contains"
    assert incomplete.search_incomplete is True and post.call_count == 3


def test_c10_zero_hit_fallback_denoised_keyword_and_recent_docs(read_title):
    read, post, _ = read_title

    # 1. Noisy query ("2026北辰方案终版") gets 0 hits -> retries with denoised "北辰方案" -> clarify (never auto-opens)
    fb = read("2026北辰方案终版", [
        _title_page(2),
        _title_page(2, _title_row("node-1", "北辰方案")),
    ])
    assert fb.status == "clarify" and fb.clarify_reason == "title_contains"
    assert tuple(c.node_id for c in fb.candidates) == ("node-1",)
    assert post.call_args_list[2].kwargs["json"]["params"]["arguments"]["keyword"] == "北辰方案"
    assert post.call_count == 3

    # 2. Typo query gets 0 hits -> checks recent visited docs -> surfaces fuzzy title match as clarify
    post.reset_mock()
    rec = read("北辰芳案", [
        _title_page(2),
        _mcp_resp(2, {"success": True, "hasMore": False, "recentItems": [
            {"nodeId": "n-recent", "name": "北辰方案", "extension": "adoc", "nodeType": "file"},
            {"nodeId": "n-other", "name": "每周例会", "extension": "adoc", "nodeType": "file"},
        ]}),
    ])
    assert rec.status == "clarify" and rec.clarify_reason == "title_fuzzy"
    assert tuple(c.node_id for c in rec.candidates) == ("n-recent",)
    assert post.call_args_list[2].kwargs["json"]["params"]["name"] == "get_recent_list"

    # 3. Unrelated recent docs are NEVER surfaced as body_only_fallback -> honest no_match
    post.reset_mock()
    miss = read("火星殖民计划", [
        _title_page(2),
        _mcp_resp(2, {"success": True, "hasMore": False, "recentItems": [
            {"nodeId": "n-other", "name": "每周例会", "extension": "adoc", "nodeType": "file"},
        ]}),
    ])
    assert miss.status == "no_match"


def test_c10_direct_node_id_bypass_and_doc_selection_card_spec(read_title):
    read, post, _ = read_title

    # Direct node_id skips search_documents completely and re-verifies via get_document_info
    outcome = read("北辰方案", [
        _mcp_resp(2, {"success": True, "nodeId": "node-dup-2", "name": "北辰方案", "extension": "adoc", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "nodeId": "node-dup-2", "markdown": "第二份同名文档正文"}),
    ], node_id="node-dup-2")
    args = [call.kwargs["json"]["params"]["name"] for call in post.call_args_list]
    assert args == ["get_current_user_profile", "get_document_info", "get_document_content"]
    assert outcome.status == "ok" and outcome.doc.node_id == "node-dup-2"
    assert "第二份同名文档正文" in outcome.content

    # build_doc_selection_spec deduplicates identical labels and round-trips node_id + content_keyword
    dup1 = DwsDocItem(node_id="n-1", name="北辰方案", extension="adoc", node_type="file")
    dup2 = DwsDocItem(node_id="n-2", name="北辰方案", extension="adoc", node_type="file")
    clarify = DocReadOutcome(
        "clarify", "北辰方案", candidates=(dup1, dup2),
        content_keyword="回滚", clarify_reason="multiple_titles",
    )
    spec = gateway_documents.build_doc_selection_spec(clarify)
    assert spec.kind == "doc_read" and "回滚" in spec.title
    assert [opt.index for opt in spec.items] == ["opt_1", "opt_2"]
    assert [opt.label for opt in spec.items] == ["北辰方案（在线文档） #1", "北辰方案（在线文档） #2"]
    parsed = gateway_documents.parse_doc_selection_payload(spec.items[1].request_json)
    assert parsed == {"node_id": "n-2", "query": "北辰方案", "name": "北辰方案", "content_keyword": "回滚"}


@pytest.mark.parametrize("with_candidate", [False, True])
def test_c10_title_read_reports_incomplete_search_at_its_page_budget(read_title, with_candidate):
    read, post, current = read_title
    rows = [_title_row("node-1", "每周例会")] if with_candidate else []
    outcome = read("北辰方案", [
        _title_page(2, *rows, cursor="next"),
        _title_page(3, cursor="not-needed"),
    ])
    assert post.call_count == 3  # The second page is reached even if the first page is empty.
    assert outcome.status == ("clarify" if with_candidate else "partial")
    result = doc_read_outcome(outcome, "grant-A")
    assert result.is_authorized(None, ACTOR_A, SimpleNamespace(credential_is_current=current))
    expected = "部分搜索结果" if with_candidate else "搜索范围未查完"
    assert expected in result.render(True)[1]
    assert "每周例会" not in result.render(False)[1]


def test_c10_title_read_discards_candidates_when_revoked_during_second_page(read_title):
    read, post, current = read_title
    current.side_effect = lambda *_: post.call_count < 3
    outcome = read("北辰方案", [
        _title_page(2, _title_row("node-1", "北辰方案附录"), cursor="next"),
        _title_page(3, _title_row("node-2", "北辰方案")),
    ])
    assert outcome.status == "denied" and outcome.candidates == () and outcome.doc is None
    assert post.call_count == 3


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

    # Recent edited / visited headers and in-doc keyword match formatting
    s_edited = format_doc_search_reply(
        DocSearchOutcome("ok", "", items=(item_adoc,), recent_mode="edited"), authorized=True,
    )
    assert "最近编辑过" in s_edited
    s_edited_empty = format_doc_search_reply(
        DocSearchOutcome("no_match", "", recent_mode="edited"), authorized=True,
    )
    assert "暂未查到你最近编辑过" in s_edited_empty

    r_kw = format_doc_read_reply(
        DocReadOutcome(
            "ok", "周报", doc=item_adoc, content="正文",
            content_keyword="回滚", keyword_matches=(DocKeywordMatch("…演练回滚步骤如下…"),),
        ),
        authorized=True,
    )
    assert "关键词「回滚」 · 展示 1 条匹配片段\n\n【第 1 处】\n\n“…演练回滚步骤如下…”" in r_kw
    assert "────────────" not in r_kw
    r_kw_miss = format_doc_read_reply(
        DocReadOutcome("ok", "周报", doc=item_adoc, content="正文", content_keyword="不存在", keyword_matches=()),
        authorized=True,
    )
    assert "未找到包含「不存在」的片段" in r_kw_miss


def test_keyword_preview_keeps_three_short_readable_excerpts():
    long_text = "甲" * 80 + "验收" + "乙" * 80
    match, = extract_doc_keyword_matches(long_text, "验收")
    assert match.snippet == "…" + "甲" * 40 + "验收" + "乙" * 40 + "…"

    source = "确认验收范围。然后核对附件。\n\n项目组负责签字。"
    first, = extract_doc_keyword_matches(source, "验收")
    result = DocReadOutcome(
        "ok", "测试文档", content=source, content_keyword="验收",
        keyword_matches=(first, DocKeywordMatch("第二个片段", 2), DocKeywordMatch("第三个片段", 3),
                         DocKeywordMatch("第四个片段", 4)),
    )
    reply = format_doc_read_reply(result, authorized=True)
    assert "展示 3 条匹配片段" in reply and "另有匹配片段未展示" in reply
    assert "【第 1 处】\n\n“确认验收范围。然后核对附件。 项目组负责签字。”" in reply
    assert reply.count("\n\n────────────\n\n") == 2
    assert "【第 3 处 · PDF 第 3 页】" in reply and "第四个片段" not in reply


@pytest.mark.parametrize("scan_truncated", [False, True])
def test_keyword_scan_coverage_is_independent_of_returned_preview(read_title, scan_truncated):
    read, _, _ = read_title
    url = "https://alidocs.dingtalk.com/i/nodes/node-long"
    prefix = MAX_SEARCHABLE_TEXT_CHARS if scan_truncated else MAX_DOC_CONTENT_CHARS
    outcome = read(url, [
        _mcp_resp(2, {"success": True, "nodeId": "node-long", "extension": "adoc"}),
        _mcp_resp(3, {"success": True, "nodeId": "node-long", "markdown": "甲" * prefix + "验收"}),
    ], content_keyword="验收")
    assert outcome.status == "ok"
    assert outcome.truncated and len(outcome.content) == MAX_DOC_CONTENT_CHARS
    assert outcome.search_truncated is scan_truncated
    reply = format_doc_read_reply(outcome, authorized=True)
    if scan_truncated:
        assert outcome.keyword_matches == ()
        assert "已扫描的正文范围内未找到" in reply
    else:
        assert len(outcome.keyword_matches) == 1
        assert "展示 1 条匹配片段" in reply and "扫描范围" not in reply


def test_c10_url_direct_read_scoped_jsonml_outline_section_and_keyword_extract(monkeypatch):
    s = _settings()
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))
    doc_url = "https://alidocs.dingtalk.com/i/nodes/node-url-1"

    # 1. Direct URL read -> resolves canonical nodeId via get_document_info & reads outline via format="jsonml"
    outline_jsonml = json.dumps([
        "fragment", {"source": "outline"},
        ["h1", {"id": "blk-1"}, "一、系统架构"],
        ["h2", {"id": "blk-2"}, "1.1 回滚方案"],
    ], ensure_ascii=False)
    post_outline = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "nodeId": "node-url-1", "name": "北辰设计",
            "docUrl": doc_url, "extension": "adoc", "nodeType": "file",
        }),
        _mcp_resp(3, {
            "success": True, "nodeId": "node-url-1", "title": "北辰设计",
            "docUrl": doc_url, "jsonml": outline_jsonml,
        }),
    ])
    monkeypatch.setattr("requests.post", post_outline)
    out = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id=doc_url, grant_is_current=lambda: True, scope="outline", max_depth=3,
    )
    assert out.status == "ok" and out.node_id == "node-url-1" and out.scope == "outline"
    assert len(out.outline) == 2
    assert (out.outline[0].block_id, out.outline[0].level, out.outline[0].text) == ("blk-1", 1, "一、系统架构")
    assert (out.outline[1].block_id, out.outline[1].level, out.outline[1].text) == ("blk-2", 2, "1.1 回滚方案")
    assert "blockId=blk-2" in out.content
    assert post_outline.call_args_list[2].kwargs["json"]["params"]["arguments"] == {
        "nodeId": "node-url-1", "format": "jsonml", "scope": "outline", "maxDepth": 3,
    }

    # 2. Section read by blockId via format="jsonml" renders Markdown cleanly
    section_jsonml = json.dumps([
        "fragment", {},
        ["h2", {"id": "blk-2"}, "1.1 回滚方案"],
        ["p", {}, "执行 helm rollback alpha-eureka-v2 即可快速恢复。"],
        ["ul", {}, ["li", {}, "无需数据库降级"], ["li", {}, "验证探针返回 200"]],
        ["table", {},
         ["thead", ["tr", ["th", "指标"], ["th", "状态"]]],
         ["tbody", ["tr", ["td", "A|B"], ["td", ["strong", "完成"]]]],
         ["tfoot", ["tr", ["td", "合计"], ["td", "1"]]]],
        ["p", "分隔段落"],
        ["table", ["tr", ["td", "无表头"], ["td", "保留首行"]]],
    ], ensure_ascii=False)
    post_sec = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "node-url-1", "name": "北辰设计", "docUrl": doc_url, "extension": "adoc", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "nodeId": "node-url-1", "title": "北辰设计", "docUrl": doc_url, "jsonml": section_jsonml}),
    ])
    monkeypatch.setattr("requests.post", post_sec)
    sec = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="node-url-1", grant_is_current=lambda: True, scope="section", start_block_id="blk-2",
    )
    assert sec.status == "ok" and "## 1.1 回滚方案" in sec.content and "- 无需数据库降级" in sec.content
    assert "| 指标 | 状态 |\n| --- | --- |\n| A\\|B | 完成 |\n| 合计 | 1 |" in sec.content
    assert "分隔段落\n\n|  |  |\n| --- | --- |\n| 无表头 | 保留首行 |" in sec.content
    assert post_sec.call_args_list[2].kwargs["json"]["params"]["arguments"]["startBlockId"] == "blk-2"

    # section without start_block_id rejected without network
    assert read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="node-url-1", grant_is_current=lambda: True, scope="section",
    ).status == "unavailable"

    # 3. Deterministic keyword extraction (supports OR terms and bounds context)
    md = "开头段落。这里提到灰度发布与回滚策略，确保 5 分钟内恢复。末尾段落提到验收标准。"
    hits = extract_doc_keyword_matches(md, "回滚|验收", context_chars=15)
    assert len(hits) == 2 and "回滚" in hits[0].snippet and "验收" in hits[1].snippet
    assert all(hit.page_number is None for hit in hits)

    # 4. Tool parser accepts URL & optional keyword / recent_mode, and planner exposes ONLY 2 doc tools (+0 bloat)
    r_url = DOC_READ.parse_arguments({"query": doc_url, "keyword": "《回滚》"})
    assert r_url.doc_query == doc_url and r_url.doc_content_keyword == "回滚"
    s_rec = DOC_SEARCH.parse_arguments({"recent_mode": "edited"})
    assert s_rec.doc_query is None and s_rec.doc_recent_mode == "edited"
    with pytest.raises(ValueError):
        DOC_SEARCH.parse_arguments({"recent_mode": "deleted"})

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")
    advertised: list[set[str]] = []
    monkeypatch.setattr("requests.post", lambda url, *, json, **kw: (
        advertised.append({t["function"]["name"] for t in json["tools"]})
        or _resp({"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]})
    ))
    planner.plan_tool("看看我的文档", doc_search_enabled=True)
    doc_tools = {n for n in advertised[-1] if "doc" in n}
    assert doc_tools == {DOC_SEARCH.name, DOC_READ.name}


def test_doc_recent_nodes_versions_and_permissions_internal_channels(monkeypatch):
    s = _settings()
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))

    # 1. get_recent_list (edited mode, ISO string timestamp)
    post_rec = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "hasMore": False,
            "recentItems": [{
                "nodeId": "n-rec-1", "name": "我改过的周报",
                "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-rec-1",
                "extension": "adoc", "nodeType": "file",
                "accessTime": "2026-12-08T14:20:00+08:00",
            }],
        }),
    ])
    monkeypatch.setattr("requests.post", post_rec)
    rec = list_recent_docs_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        grant_is_current=lambda: True, operate_mode="edited",
    )
    assert rec.status == "ok" and len(rec.items) == 1 and rec.items[0].updated_at is not None
    assert post_rec.call_args_list[1].kwargs["json"]["params"] == {
        "name": "get_recent_list", "arguments": {"maxResults": 15, "operateTypes": [1]},
    }

    # 2. list_nodes (folder children + hasChildren)
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "hasMore": False,
            "nodes": [{
                "nodeId": "n-child-1", "name": "子目录",
                "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-child-1",
                "extension": "", "nodeType": "folder", "hasChildren": True, "workspaceId": "ws-1",
            }],
        }),
    ]))
    nodes = list_doc_nodes_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        grant_is_current=lambda: True, folder_id="f-1",
    )
    assert nodes.status == "ok" and len(nodes.items) == 1 and nodes.items[0].has_children is True

    # 3. list_doc_versions
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "hasMore": False,
            "versions": [{"version": 3, "type": "manual", "userId": "u1", "createTime": "2026-12-08T10:00:00+08:00"}],
        }),
    ]))
    vers = list_doc_versions_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-rec-1", grant_is_current=lambda: True,
    )
    assert vers.status == "ok" and len(vers.versions) == 1 and vers.versions[0].version == 3

    # 4. list_permission (respects role_filter, hides member names from repr)
    post_perm = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {
            "success": True, "hasMore": False, "truncated": False, "totalCount": 1,
            "permissions": [{"id": "u1", "name": "张三", "type": "USER", "role": "EDITOR", "outer": False}],
        }),
    ])
    monkeypatch.setattr("requests.post", post_perm)
    perms = list_doc_permissions_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-rec-1", grant_is_current=lambda: True, role_filter=("editor",),
    )
    assert perms.status == "ok" and len(perms.permissions) == 1 and perms.permissions[0].role == "EDITOR"
    assert "张三" not in repr(perms)
    assert post_perm.call_args_list[1].kwargs["json"]["params"]["arguments"]["filterRoleIds"] == ["EDITOR"]


def _make_minimal_docx(paragraphs: list[str], *, table_rows: list[list[str]] | None = None) -> bytes:
    import io
    import zipfile

    parts = [f"<w:p><w:r><w:t>{p}</w:t></w:r></w:p>" for p in paragraphs]
    if table_rows:
        rows_xml = "".join(
            "<w:tr>" + "".join(f"<w:tc><w:p><w:r><w:t>{cell}</w:t></w:r></w:p></w:tc>" for cell in row) + "</w:tr>"
            for row in table_rows
        )
        parts.insert(1, f"<w:tbl>{rows_xml}</w:tbl>")
    body = "".join(parts)
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        f"<w:body>{body}</w:body></w:document>"
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml.encode("utf-8"))
    return buf.getvalue()


def _make_minimal_pdf(*page_texts: str) -> bytes:
    import io
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    for text in page_texts:
        page = writer.add_blank_page(width=400, height=400)
        if not text:
            continue
        font = DictionaryObject({
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        })
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)}),
        })
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 40 350 Td ({text}) Tj ET".encode("latin-1"))
        page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _bin_resp(data: bytes, *, status=200, content_length: int | None = None):
    headers = {}
    if content_length is not None:
        headers["content-length"] = str(content_length)
    return Mock(
        status_code=status,
        headers=headers,
        iter_content=Mock(return_value=iter([data])),
        close=Mock(),
    )


@pytest.mark.parametrize(("length", "stream_started"), [("100", False), ("invalid", True)])
def test_c10_download_checks_response_header_and_stream_budget(monkeypatch, length, stream_started):
    response = Mock(status_code=200, headers=CaseInsensitiveDict({"Content-Length": length}))
    response.iter_content.return_value = iter([b"abc", b"def"])
    monkeypatch.setattr("requests.get", Mock(return_value=response))
    assert _download_file_bytes("https://download.dingtalk.com/temp/file", max_bytes=5) == ("file_too_large", b"")
    assert response.iter_content.called is stream_started
    response.close.assert_called_once()


def test_c10_downloadable_pdf_docx_txt_limits_empty_text_and_linkless_reply(monkeypatch):
    from eureka.integrations.dingtalk.dws_docs import MAX_DOWNLOAD_FILE_BYTES

    s = _settings()
    dl_url = "https://download.dingtalk.com/temp/file-bin"

    # Page positions follow actual PDF pages, even when an intervening page has no text.
    pdf_bytes = _make_minimal_pdf("Feature Engineering Pipeline v2", "", "Feature Engineering Checklist")
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(pdf_bytes)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-pdf", "name": "论文终稿.pdf", "extension": "pdf", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {"x-sig": "ok"}, "fileSize": len(pdf_bytes)}),
    ]))
    pdf_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-pdf", grant_is_current=lambda: True,
    )
    assert pdf_res.status == "ok" and "[第 1 页]" in pdf_res.content and "Feature Engineering Pipeline v2" in pdf_res.content
    matches = extract_doc_keyword_matches(pdf_res.content, "feature engineering", pdf_pages=pdf_res.pdf_pages)
    assert matches == (DocKeywordMatch("Feature Engineering Pipeline v2", 1),
                       DocKeywordMatch("Feature Engineering Checklist", 3))
    assert extract_doc_keyword_matches(pdf_res.content, "第 3 页", pdf_pages=pdf_res.pdf_pages) == ()
    reply = format_doc_read_reply(
        DocReadOutcome("ok", "测试文件.pdf", content=pdf_res.content, content_keyword="feature engineering",
                       keyword_matches=matches),
        authorized=True,
    )
    assert ("【第 1 处 · PDF 第 1 页】\n\n“Feature Engineering Pipeline v2”\n\n────────────\n\n"
            "【第 2 处 · PDF 第 3 页】") in reply

    # 2. Blank / scanned PDF -> honest empty_text
    blank_pdf = _make_minimal_pdf("")
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(blank_pdf)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-scan", "name": "扫描件.pdf", "extension": "pdf", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(blank_pdf)}),
    ]))
    scan_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-scan", grant_is_current=lambda: True,
    )
    assert scan_res.status == "empty_text" and scan_res.content == ""

    # 3. Oversized file (>8 MB reported by fileSize) -> file_too_large BEFORE HTTP download
    get_mock = Mock(return_value=_admission_ok())
    monkeypatch.setattr("requests.get", get_mock)
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-big", "name": "超大.pdf", "extension": "pdf", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": MAX_DOWNLOAD_FILE_BYTES + 1}),
    ]))
    big_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-big", grant_is_current=lambda: True,
    )
    assert big_res.status == "file_too_large" and get_mock.call_count == 1  # only admission GET, zero download GET

    # 4. Word (.docx) in-memory extraction via stdlib zipfile + XML (paragraphs + Markdown table)
    docx_bytes = _make_minimal_docx(
        ["第一章 特征工程", "采用时序窗口统计特征抗概念漂移。"],
        table_rows=[["指标", "目标"], ["准确率", "96%"]],
    )
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(docx_bytes)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-docx", "name": "方案.docx", "extension": "docx", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(docx_bytes)}),
    ]))
    docx_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-docx", grant_is_current=lambda: True,
    )
    assert docx_res.status == "ok" and "采用时序窗口统计特征抗概念漂移" in docx_res.content
    assert "| 指标 | 目标 |\n| 准确率 | 96% |" in docx_res.content

    # 5. Plain UTF-8 Markdown / TXT extraction
    md_bytes = "# 会议纪要\n\n确认周四上线。".encode("utf-8")
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(md_bytes)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-md", "name": "notes.md", "extension": "md", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(md_bytes)}),
    ]))
    md_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-md", grant_is_current=lambda: True,
    )
    assert md_res.status == "ok" and "确认周四上线" in md_res.content

    # 6. UX reply copy: linkless file NEVER says "点击链接"
    linkless_legacy = DwsDocItem(node_id="n-x", name="旧版演示稿", doc_url="", extension="ppt", node_type="file")
    msg_unsup = format_doc_read_reply(DocReadOutcome("unsupported_type", "旧版演示稿", doc=linkless_legacy), authorized=True)
    assert "点击链接" not in msg_unsup and "请在钉钉文档或钉盘中打开查看" in msg_unsup
    assert "PPT（pptx）/ Excel（xlsx）" in msg_unsup
    msg_big = format_doc_read_reply(DocReadOutcome("file_too_large", "超大", doc=linkless_legacy), authorized=True)
    assert "超过 8 MB" in msg_big and "点击链接" not in msg_big
    msg_empty = format_doc_read_reply(DocReadOutcome("empty_text", "扫描件", doc=linkless_legacy), authorized=True)
    assert "扫描版" in msg_empty and "点击链接" not in msg_empty


def test_c10_downloadable_pptx_xlsx_encrypted_and_zip_bomb(monkeypatch):
    from tests.test_ooxml import _sample_pptx_entries, _sample_xlsx_entries, _zip_bytes
    from eureka.integrations.dingtalk.ooxml import _OLE2_MAGIC

    s = _settings()
    dl_url = "https://download.dingtalk.com/temp/file-ooxml"

    # Readable extension classification
    assert DwsDocItem(node_id="p1", name="汇报.pptx", extension="pptx").is_readable_markdown is True
    assert DwsDocItem(node_id="x1", name="排期.xlsx", extension="xlsx").is_readable_markdown is True
    assert DwsDocItem(node_id="p0", name="旧版.ppt", extension="ppt").is_readable_markdown is False
    assert DwsDocItem(node_id="x0", name="旧版.xls", extension="xls").is_readable_markdown is False

    # 1. PowerPoint (.pptx) in-memory extraction + keyword match
    pptx_entries = _sample_pptx_entries()
    first_slide_path = "ppt/slides/slide2.xml"
    pptx_entries[first_slide_path] = pptx_entries[first_slide_path].replace("Q4 ", "Q4\u200b ", 1)
    pptx_bytes = _zip_bytes(pptx_entries)
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(pptx_bytes)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-pptx", "name": "Q4汇报.pptx", "extension": "pptx", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(pptx_bytes)}),
    ]))
    pptx_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-pptx", grant_is_current=lambda: True,
    )
    assert pptx_res.status == "ok"
    assert "## Slide 1\nQ4 汇报标题" in pptx_res.content
    assert "交付\t98%" in pptx_res.content and "[备注] 强调稳定性指标" in pptx_res.content
    pptx_hits = extract_doc_keyword_matches(
        pptx_res.content, "稳定性指标|第二页正文", office_sections=pptx_res.office_sections,
    )
    assert [hit.slide_number for hit in pptx_hits] == [1, 2]
    assert "强调稳定性指标" in pptx_hits[0].snippet and "第二页正文" not in pptx_hits[0].snippet
    assert "第二页正文" in pptx_hits[1].snippet and "稳定性指标" not in pptx_hits[1].snippet

    # 2. Excel (.xlsx) in-memory extraction (sheet name, date serial, rPh filtered)
    xlsx_bytes = _zip_bytes(_sample_xlsx_entries())
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(xlsx_bytes)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-xlsx", "name": "排期表.xlsx", "extension": "xlsx", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(xlsx_bytes)}),
    ]))
    xlsx_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-xlsx", grant_is_current=lambda: True,
    )
    assert xlsx_res.status == "ok"
    assert "## Sheet: 迭代排期" in xlsx_res.content
    assert "2026-12-10\t解析补齐\tTRUE" in xlsx_res.content
    assert "SHANGXIAN" not in xlsx_res.content
    xlsx_hits = extract_doc_keyword_matches(
        xlsx_res.content, "解析补齐|无高危风险|风险清单", office_sections=xlsx_res.office_sections,
    )
    assert [hit.sheet_name for hit in xlsx_hits] == ["迭代排期", "风险清单"]
    assert xlsx_hits[1].snippet == "无高危风险"

    # 3. Encrypted OOXML (OLE2 magic) -> honest unsupported_type (not unavailable)
    encrypted_xlsx = _OLE2_MAGIC + b"\x00" * 128
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(encrypted_xlsx)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-enc", "name": "加密排期.xlsx", "extension": "xlsx", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(encrypted_xlsx)}),
    ]))
    enc_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-enc", grant_is_current=lambda: True,
    )
    assert enc_res.status == "unsupported_type"

    # 4. Empty workbook -> honest empty_text
    empty_xlsx = _zip_bytes({
        "xl/worksheets/sheet1.xml": '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>',
    })
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(empty_xlsx)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-empty", "name": "空表.xlsx", "extension": "xlsx", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(empty_xlsx)}),
    ]))
    empty_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-empty", grant_is_current=lambda: True,
    )
    assert empty_res.status == "empty_text"

    # 5. Zip Bomb (>8 MB uncompressed XML inside small compressed archive) -> file_too_large
    bomb_xml = (
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
        + ("<!--" + "x" * 1000 + "-->") * 8600
        + "</sheetData></worksheet>"
    )
    bomb_xlsx = _zip_bytes({"xl/worksheets/sheet1.xml": bomb_xml})
    assert len(bomb_xlsx) < 100_000  # tiny compressed size, >8.6 MB uncompressed
    monkeypatch.setattr("requests.get", Mock(side_effect=[_admission_ok(), _bin_resp(bomb_xlsx)]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodeId": "n-bomb", "name": "炸弹.xlsx", "extension": "xlsx", "nodeType": "file"}),
        _mcp_resp(3, {"success": True, "resourceUrl": dl_url, "headers": {}, "fileSize": len(bomb_xlsx)}),
    ]))
    bomb_res = read_doc_content_dws_mcp(
        principal=ACTOR_A, settings=s, access_token="tok-A",
        node_id="n-bomb", grant_is_current=lambda: True,
    )
    assert bomb_res.status == "file_too_large"


def test_search_my_docs_relaxes_adoc_filter_and_falls_back_to_recent_pdf(monkeypatch):
    s = _settings()
    conn = SimpleNamespace(transaction=lambda: nullcontext())
    lease = SimpleNamespace(tenant="T", installation="I", task_id="task-doc-search")
    oauth = SimpleNamespace(cipher=SimpleNamespace(credential_is_current=lambda *_: True))
    monkeypatch.setattr(gateway_documents, "profile_subject", lambda *_: "A")
    monkeypatch.setattr(gateway_documents, "resolve_active_delegated_token", lambda *_: ("cred-1", "tok-A"))
    monkeypatch.setattr("requests.get", Mock(return_value=_admission_ok()))

    # 1. Over-narrow extensions=('adoc',) returns 0 hits -> retries without extensions and finds PDF
    post_relax = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [], "hasMore": False}),
        _mcp_resp(2, {"success": True, "documents": [
            {"nodeId": "n-pdf-1", "name": "概念偏移研究.pdf", "extension": "pdf", "nodeType": "file",
             "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-pdf-1"},
        ], "hasMore": False}),
    ])
    monkeypatch.setattr("requests.post", post_relax)
    res_relax = gateway_documents.search_my_docs(
        conn, oauth, lease, "概念偏移", extensions=("adoc",), dws_mcp=s, credential_ref="cred-1",
    )
    assert res_relax.status == "ok" and len(res_relax.items) == 1
    assert res_relax.items[0].node_id == "n-pdf-1" and res_relax.items[0].extension == "pdf"
    assert post_relax.call_args_list[1].kwargs["json"]["params"]["arguments"]["extensions"] == ["adoc"]
    assert "extensions" not in post_relax.call_args_list[2].kwargs["json"]["params"]["arguments"]

    # 2. search_documents returns 0 hits -> falls back to get_recent_list and finds title-matching PDF
    post_recent = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [], "hasMore": False}),
        _mcp_resp(2, {"success": True, "recentItems": [
            {"nodeId": "n-other", "name": "季度周报.adoc", "extension": "adoc", "nodeType": "file"},
            {"nodeId": "n-pdf-2", "name": "概念偏移分析报告.pdf", "extension": "pdf", "nodeType": "file",
             "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-pdf-2"},
        ], "hasMore": False}),
    ])
    monkeypatch.setattr("requests.post", post_recent)
    res_recent = gateway_documents.search_my_docs(
        conn, oauth, lease, "概念偏移", dws_mcp=s, credential_ref="cred-1",
    )
    assert res_recent.status == "ok" and [i.node_id for i in res_recent.items] == ["n-pdf-2"]

    # 3. Explicit non-adoc filter (e.g. 'able') is NOT relaxed and never surfaces a PDF from recent list
    post_strict = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [], "hasMore": False}),
        _mcp_resp(2, {"success": True, "recentItems": [
            {"nodeId": "n-pdf-2", "name": "概念偏移分析报告.pdf", "extension": "pdf", "nodeType": "file"},
        ], "hasMore": False}),
        _mcp_resp(2, {"success": True, "recentItems": [], "hasMore": False}),
    ])
    monkeypatch.setattr("requests.post", post_strict)
    res_strict = gateway_documents.search_my_docs(
        conn, oauth, lease, "概念偏移", extensions=("able",), dws_mcp=s, credential_ref="cred-1",
    )
    assert res_strict.status == "no_match" and res_strict.items == ()

    # 4. Unrelated recent docs are NEVER surfaced on no_match
    post_miss = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [], "hasMore": False}),
        _mcp_resp(2, {"success": True, "recentItems": [
            {"nodeId": "n-other", "name": "季度周报.adoc", "extension": "adoc", "nodeType": "file"},
        ], "hasMore": False}),
        _mcp_resp(2, {"success": True, "recentItems": [], "hasMore": False}),
    ])
    monkeypatch.setattr("requests.post", post_miss)
    res_miss = gateway_documents.search_my_docs(
        conn, oauth, lease, "火星殖民计划", dws_mcp=s, credential_ref="cred-1",
    )
    assert res_miss.status == "no_match" and res_miss.items == ()

    # 5. Team folder (extension='cofolder', nodeType='file') is recognized as a folder in folder-scoped search
    post_cofolder = Mock(side_effect=[
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "documents": [
            {"nodeId": "n-team-1", "name": "测试1", "extension": "cofolder", "nodeType": "file",
             "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-team-1"},
        ], "hasMore": False}),
        _profile_resp("T", "A"),
        _mcp_resp(2, {"success": True, "nodes": [
            {"nodeId": "n-pdf-drift", "name": "抗概念漂移系统.pdf", "extension": "pdf", "nodeType": "file",
             "docUrl": "https://alidocs.dingtalk.com/i/nodes/n-pdf-drift"},
            {"nodeId": "n-csv", "name": "dataset.csv", "extension": "csv", "nodeType": "file"},
        ], "hasMore": False}),
    ])
    monkeypatch.setattr("requests.post", post_cofolder)
    res_folder = gateway_documents.search_my_docs(
        conn, oauth, lease, "概念漂移", folder="测试1", dws_mcp=s, credential_ref="cred-1",
    )
    assert res_folder.status == "partial" and res_folder.unchecked == 1 and res_folder.folder == "测试1"
    assert [i.node_id for i in res_folder.items] == ["n-pdf-drift"]



