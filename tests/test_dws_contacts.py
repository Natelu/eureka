"""Unit tests for C05 DWS Contact MCP search, disambiguation, and model tool parsing."""
from model_http import streamed

import json
from unittest.mock import Mock

import pytest
import requests

from eureka.agent.planner import CONTACT_SEARCH_FUNCTION, ChatPlanner, PlanningFailed, parse_tool_proposal
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_contacts import (
    COVERAGE_CONTACT_ORG_DELEGATED,
    DwsContactMcpSource,
    MAX_CONTACT_CANDIDATES,
    MCP_TOOL_SEARCH_USER,
    MCP_TOOL_USER_INFO,
    resolve_contact_search,
)
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL,
    DEFAULT_CONTACT_MCP_URL,
    DwsMcpSettings,
    MCP_TOOL_SELF_PROFILE,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.tools.gateway import CONTACT_SEARCH_TOOL

ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


def _resp(payload, *, status=200, sse=False):
    headers = {"content-type": "text/event-stream" if sse else "application/json"}
    text = (
        f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        if sse else json.dumps(payload, ensure_ascii=False)
    )
    encoded = text.encode("utf-8")
    return Mock(
        status_code=status,
        headers=headers,
        text=text,
        iter_content=Mock(return_value=iter([encoded])),
        json=Mock(side_effect=ValueError if sse else (lambda: payload)),
        close=Mock(),
    )


def _settings(actors=frozenset({"A"})):
    return DwsMcpSettings(binding=StreamBinding("T", "I", "bot"), actors=actors)


def _mcp_result(inner: dict, *, req_id: int, sse: bool = False):
    return _resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps(inner, ensure_ascii=False)}],
        },
    }, sse=sse)


def _profile_ok(corp_id="T", staff_id="A"):
    return _mcp_result({"success": True, "result": [{"orgEmployeeModel": {"corpId": corp_id, "orgUserId": staff_id}}]}, req_id=1)


def _admission_ok():
    return _resp({"success": True, "result": {"cliAuthEnabled": True}})


def test_contact_search_unique_exact_match_omits_pii(monkeypatch):
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    post = Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": ["staff-101"]}, req_id=2),
        _mcp_result({
            "success": True,
            "result": [{
                "isAdmin": False,
                "orgEmployeeModel": {
                    "orgUserId": "staff-101",
                    "orgUserName": "李明",
                    "orgTitle": "架构师",
                    "orgUserMobile": "13800138000",
                    "orgEmail": "liming@example.invalid",
                    "jobNumber": "EMP-999",
                    "depts": [{"deptId": 10, "deptName": "研发一部"}],
                },
            }],
        }, req_id=3),
    ])
    monkeypatch.setattr(requests, "post", post)

    source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True)
    result = resolve_contact_search(source, ACTOR_A, "李明")

    assert result.status == "resolved"
    assert result.coverage == COVERAGE_CONTACT_ORG_DELEGATED
    assert len(result.candidates) == 1
    cand = result.candidates[0]
    assert cand.ref == "staff-101"
    assert cand.label == "李明"
    assert cand.hint == "研发一部 · 架构师"
    # Verify PII is never leaked into hint/label
    for secret in ("13800138000", "liming@example.invalid", "EMP-999"):
        assert secret not in cand.hint
        assert secret not in cand.label

    assert post.call_args_list[0].args[0] == DEFAULT_CONTACT_MCP_URL
    assert post.call_args_list[0].kwargs["json"]["params"]["name"] == MCP_TOOL_SELF_PROFILE
    assert post.call_args_list[1].kwargs["json"]["params"] == {
        "name": MCP_TOOL_SEARCH_USER, "arguments": {"keyWord": "李明"},
    }
    assert post.call_args_list[2].kwargs["json"]["params"] == {
        "name": MCP_TOOL_USER_INFO, "arguments": {"user_id_list": ["staff-101"]},
    }


def test_contact_search_same_name_different_departments_returns_clarify(monkeypatch):
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    monkeypatch.setattr(requests, "post", Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": ["staff-1", "staff-2"]}, req_id=2),
        _mcp_result({
            "success": True,
            "result": [
                {"orgEmployeeModel": {"orgUserId": "staff-1", "orgUserName": "李明", "depts": [{"deptName": "研发一部"}]}},
                {"orgEmployeeModel": {"orgUserId": "staff-2", "orgUserName": "李明", "depts": [{"deptName": "运营部"}]}},
            ],
        }, req_id=3),
    ]))

    source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True)
    result = resolve_contact_search(source, ACTOR_A, "李明")

    assert result.status == "clarify"
    assert [(c.ref, c.label, c.hint) for c in result.candidates] == [
        ("staff-1", "李明", "研发一部"),
        ("staff-2", "李明", "运营部"),
    ]


def test_contact_search_filters_inaccessible_stub_and_handles_empty(monkeypatch):
    # Matches observed DingTalk behavior for inaccessible/hidden employee IDs (stub with null fields).
    monkeypatch.setattr(requests, "get", Mock(side_effect=lambda *_args, **_kwargs: _admission_ok()))
    monkeypatch.setattr(requests, "post", Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": ["hidden-1", "visible-1"]}, req_id=2),
        _mcp_result({
            "success": True,
            "result": [
                {"orgEmployeeModel": {"positions": None, "depts": None, "orgId": None, "labels": None}},
                {"orgEmployeeModel": {"orgUserId": "visible-1", "orgUserName": "李明", "depts": [{"deptName": "产品部"}]}},
            ],
        }, req_id=3),
    ]))
    source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True)
    result = resolve_contact_search(source, ACTOR_A, "李明")
    assert result.status == "resolved"
    assert [(c.ref, c.hint) for c in result.candidates] == [("visible-1", "产品部")]

    # All hidden -> no_match
    monkeypatch.setattr(requests, "post", Mock(side_effect=[
        _profile_ok("T", "B"),
        _mcp_result({"userId": ["hidden-1"]}, req_id=2),
        _mcp_result({
            "success": True,
            "result": [{"orgEmployeeModel": {"positions": None, "depts": None}}],
        }, req_id=3),
    ]))
    source_b = DwsContactMcpSource(ACTOR_B, _settings(frozenset({"A", "B"})), "tok-b", lambda: True)
    res_b = resolve_contact_search(source_b, ACTOR_B, "李明")
    assert res_b.status == "no_match"
    assert res_b.candidates == ()


def test_contact_search_empty_list_skips_detail_call(monkeypatch):
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    post = Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": []}, req_id=2),
    ])
    monkeypatch.setattr(requests, "post", post)

    source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True)
    result = resolve_contact_search(source, ACTOR_A, "不存在的同事")
    assert result.status == "no_match"
    assert post.call_count == 2  # profile + search only; no detail call


def test_contact_search_truncation_returns_partial_never_resolved(monkeypatch):
    many_ids = [f"u-{i}" for i in range(MAX_CONTACT_CANDIDATES + 3)]
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    post = Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": many_ids}, req_id=2),
        _mcp_result({
            "success": True,
            "result": [
                {"orgEmployeeModel": {"orgUserId": "u-0", "orgUserName": "李明", "depts": [{"deptName": "研发部"}]}},
            ],
        }, req_id=3),
    ])
    monkeypatch.setattr(requests, "post", post)

    source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True)
    result = resolve_contact_search(source, ACTOR_A, "李明")
    assert result.status == "partial"
    assert len(post.call_args_list[2].kwargs["json"]["params"]["arguments"]["user_id_list"]) == MAX_CONTACT_CANDIDATES


def test_contact_search_denies_revocation_wrong_corp_and_unadmitted_actor(monkeypatch):
    # 1. Unadmitted actor makes zero network calls
    get_mock = Mock()
    post_mock = Mock()
    monkeypatch.setattr(requests, "get", get_mock)
    monkeypatch.setattr(requests, "post", post_mock)
    source = DwsContactMcpSource(ACTOR_B, _settings(frozenset({"A"})), "tok-b", lambda: True)
    assert resolve_contact_search(source, ACTOR_B, "李明").status == "denied"
    assert get_mock.call_count == 0
    assert post_mock.call_count == 0

    # 2. Mid-flight revocation after search call returns denied without calling detail
    checks = iter([True, True, True, False])
    monkeypatch.setattr(requests, "get", Mock(side_effect=lambda *_args, **_kwargs: _admission_ok()))
    post_rev = Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": ["staff-1"]}, req_id=2),
    ])
    monkeypatch.setattr(requests, "post", post_rev)
    revoking_source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: next(checks, False))
    assert resolve_contact_search(revoking_source, ACTOR_A, "李明").status == "denied"
    assert post_rev.call_count == 2

    # 3. Cross-tenant corpId in detail payload returns denied
    monkeypatch.setattr(requests, "post", Mock(side_effect=[
        _profile_ok("T", "A"),
        _mcp_result({"userId": ["staff-1"]}, req_id=2),
        _mcp_result({
            "success": True,
            "result": [{"orgEmployeeModel": {"corpId": "OTHER", "orgUserId": "staff-1", "orgUserName": "李明"}}],
        }, req_id=3),
    ]))
    source_cross = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True)
    assert resolve_contact_search(source_cross, ACTOR_A, "李明").status == "denied"


def test_planner_contact_search_tool_gating_and_parsing(monkeypatch):
    captured = {}

    def fake_post(url, *, headers, allow_redirects, timeout, stream, json):
        captured["body"] = json
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {
                    "tool_calls": [{
                        "type": "function",
                        "function": {"name": CONTACT_SEARCH_FUNCTION, "arguments": '{"name": "李明"}'},
                    }],
                },
            }],
        }))

    monkeypatch.setattr(requests, "post", fake_post)
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "test-model", "key")

    # Enabled: advertises search_org_contacts and parses ToolProposal
    proposal = planner.plan_tool("帮我找李明", contact_search_enabled=True)
    assert proposal is not None
    assert proposal.tool_id == CONTACT_SEARCH_TOOL
    assert proposal.contact_query == "李明"
    tool_names = [t["function"]["name"] for t in captured["body"]["tools"]]
    assert CONTACT_SEARCH_FUNCTION in tool_names

    # Disabled: does NOT advertise search_org_contacts and rejects if model hallucinates it
    with pytest.raises(PlanningFailed):
        planner.plan_tool("帮我找李明", contact_search_enabled=False)
    tool_names_disabled = [t["function"]["name"] for t in captured["body"]["tools"]]
    assert CONTACT_SEARCH_FUNCTION not in tool_names_disabled

    # Rejects empty/multiline/extra arguments
    allowed = {CONTACT_SEARCH_FUNCTION: CONTACT_SEARCH_TOOL}
    for bad_args in ('{"name": "   "}', '{"name": "李明\\n注入"}', '{"name": "李明", "extra": 1}', '{}'):
        with pytest.raises(PlanningFailed):
            parse_tool_proposal({
                "choices": [{
                    "finish_reason": "tool_calls",
                    "message": {"tool_calls": [{"type": "function", "function": {"name": CONTACT_SEARCH_FUNCTION, "arguments": bad_args}}]},
                }],
            }, allowed)


@pytest.mark.parametrize(
    ("first_number", "second_number", "second_corp", "status", "expected_refs"),
    [
        ("EMP-10", "EMP-20", "T", "resolved", ("staff-2",)),
        (None, "EMP-20", "T", "partial", ("staff-2",)),
        ("EMP-20", "EMP-20", "T", "clarify", ("staff-1", "staff-2")),
        ("EMP-10", "EMP-30", "T", "no_match", ()),
        ("EMP-10", "EMP-20", None, "partial", ()),
        ("EMP-10", "EMP-20", "OTHER", "denied", ()),
    ],
)
def test_contact_search_requires_verified_job_number_for_exact_identity(
    monkeypatch, first_number, second_number, second_corp, status, expected_refs,
):
    monkeypatch.setattr(requests, "get", Mock(return_value=_admission_ok()))
    details = [{
        "orgEmployeeModel": {
            "corpId": corp, "orgUserId": f"staff-{index}", "orgUserName": "李明",
            "jobNumber": number, "depts": [{"deptName": f"合成部门{index}"}],
        },
    } for index, (number, corp) in enumerate(((first_number, "T"), (second_number, second_corp)), 1)]
    post = Mock(side_effect=[
        _profile_ok(),
        _mcp_result({"userId": ["staff-1", "staff-2"]}, req_id=2),
        _mcp_result({"result": details}, req_id=3),
    ])
    monkeypatch.setattr(requests, "post", post)
    source = DwsContactMcpSource(ACTOR_A, _settings(), "tok-a", lambda: True, expected_job_number="EMP-20")
    result = resolve_contact_search(source, ACTOR_A, "李明")

    assert result.status == status
    assert tuple(candidate.ref for candidate in result.candidates) == expected_refs
    assert "EMP-20" not in repr(result) and "EMP-20" not in repr(source)
    assert all("EMP-20" not in str(call.kwargs.get("json")) for call in post.call_args_list)
