"""Unit tests for the direct DingTalk DWS MCP client and Todo adapter."""
import json
from unittest.mock import Mock

import pytest
import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    COVERAGE_PERSONAL_ORG_DELEGATED,
    DEFAULT_ADMISSION_URL,
    DEFAULT_CALENDAR_MCP_URL,
    DEFAULT_CONTACT_MCP_URL,
    DEFAULT_DOC_MCP_URL,
    DEFAULT_TODO_MCP_URL,
    DwsMcpClient,
    DwsMcpSettings,
    DwsTodoMcpSource,
    IM_MCP_URL,
    IM_MESSAGES_MCP_URL,
    MAX_RESPONSE_BYTES,
    SERVER_CALENDAR,
    SERVER_CONTACT,
    SERVER_DOC,
    SERVER_IM,
    SERVER_IM_MESSAGES,
    SERVER_TODO,
)
from eureka.integrations.dingtalk.inbound import StreamBinding

ACTOR_A = Principal("T", "I", "A")
ACTOR_B = Principal("T", "I", "B")


def _resp(payload, *, status=200, sse=False, raw_text=None):
    headers = {"content-type": "text/event-stream" if sse else "application/json"}
    if raw_text is not None:
        text = raw_text
    elif sse:
        text = f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
    else:
        text = json.dumps(payload, ensure_ascii=False)
    encoded = text.encode("utf-8")
    return Mock(
        status_code=status,
        headers=headers,
        text=text,
        iter_content=Mock(return_value=iter([encoded])),
        json=Mock(side_effect=ValueError if sse else (lambda: payload)),
        close=Mock(),
    )


def _settings(**overrides):
    base = dict(
        binding=StreamBinding("T", "I", "bot"),
        actors=frozenset({"A"}),
    )
    base.update(overrides)
    return DwsMcpSettings(**base)


def _contact_profile_resp(corp_id="T", staff_id="A", *, sse=False, extra_rows=()):
    rows = [{"orgEmployeeModel": {"corpId": corp_id, "orgUserId": staff_id}}, *extra_rows]
    return _resp({
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps({"success": True, "result": rows})}],
        },
    }, sse=sse)


def _todo_page_resp(cards, *, req_id=2, has_more=False, sse=False):
    return _resp({
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": False,
            "content": [{"type": "text", "text": json.dumps({
                "success": True,
                "result": {"hasMore": has_more, "todoCards": cards},
            })}],
        },
    }, sse=sse)


def test_dws_mcp_settings_validation_and_extensibility(monkeypatch):
    s = _settings(
        actors=frozenset({"A", "B"}),
        extra_servers=(("chat", "https://mcp-gw.dingtalk.com/server/chat123"),),
    )
    assert s.allows(ACTOR_A) is True
    assert s.allows(ACTOR_B) is True
    assert s.allows(Principal("T", "I", "C")) is False
    assert s.allows(Principal("OTHER", "I", "A")) is False
    assert s.allows(Principal("T", "OTHER", "A")) is False
    assert s.server_url(SERVER_CONTACT) == DEFAULT_CONTACT_MCP_URL
    assert s.server_url(SERVER_TODO) == DEFAULT_TODO_MCP_URL
    assert s.server_url(SERVER_CALENDAR) == DEFAULT_CALENDAR_MCP_URL
    assert s.server_url(SERVER_IM) is None
    assert s.server_url(SERVER_IM_MESSAGES) is None
    assert s.server_url(SERVER_DOC) is None
    assert s.allows_group_messages(ACTOR_A) is False
    assert s.allows_doc_search(ACTOR_A) is False
    assert s.server_url("chat") == "https://mcp-gw.dingtalk.com/server/chat123"
    assert s.server_url("unknown") is None

    s_msg = _settings(actors=frozenset({"A"}), group_messages_enabled=True, doc_search_enabled=True)
    assert s_msg.allows_group_messages(ACTOR_A) is True
    assert s_msg.allows_group_messages(ACTOR_B) is False
    assert s_msg.allows_doc_search(ACTOR_A) is True
    assert s_msg.allows_doc_search(ACTOR_B) is False
    assert s_msg.server_url(SERVER_IM) == IM_MCP_URL
    assert s_msg.server_url(SERVER_IM_MESSAGES) == IM_MESSAGES_MCP_URL
    assert s_msg.server_url(SERVER_DOC) == DEFAULT_DOC_MCP_URL

    for bad in (
        {"actors": frozenset()},
        {"actors": frozenset({" "})},
        {"admission_url": "http://mcp.dingtalk.com/cli/cliAuthEnabled"},
        {"admission_url": "https://evil.example/cli/cliAuthEnabled"},
        {"contact_url": "https://mcp-gw.dingtalk.com/server/x?key=secret"},
        {"todo_url": "https://user:pass@mcp-gw.dingtalk.com/server/x"},
        {"calendar_url": "https://attacker.invalid/server/cal"},
        {"extra_servers": (("todo", "https://mcp-gw.dingtalk.com/server/dup"),)},
        {"extra_servers": (("calendar", "https://mcp-gw.dingtalk.com/server/dup"),)},
        {"extra_servers": (("chat", "https://attacker.invalid/server/x"),)},
    ):
        with pytest.raises(ValueError):
            _settings(**bad)

    # from_env disabled by default
    monkeypatch.delenv("EUREKA_DWS_MCP_ENABLED", raising=False)
    assert DwsMcpSettings.from_env() is None

    monkeypatch.setenv("EUREKA_DWS_MCP_ENABLED", "1")
    monkeypatch.setenv("DINGTALK_TENANT_ID", "T")
    monkeypatch.setenv("DINGTALK_INSTALLATION_ID", "I")
    monkeypatch.setenv("DINGTALK_ROBOT_CODE", "bot")
    monkeypatch.setenv("EUREKA_DWS_MCP_ACTORS", '["A","B"]')
    monkeypatch.setenv("EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED", "1")
    monkeypatch.setenv("EUREKA_DWS_MCP_DOC_SEARCH_ENABLED", "1")
    monkeypatch.delenv("EUREKA_DWS_MCP_ACTOR", raising=False)
    loaded = DwsMcpSettings.from_env()
    assert loaded is not None
    assert loaded.allows(Principal("T", "I", "new-employee"))
    assert not loaded.allows(Principal("T", "other", "new-employee"))
    assert not loaded.allows(Principal("other", "I", "new-employee"))
    assert not loaded.allows(Principal("T", "I", ""))
    assert loaded.group_messages_enabled is True
    assert loaded.doc_search_enabled is True


def test_dws_mcp_admission_and_bounded_body(monkeypatch):
    client = DwsMcpClient(_settings())

    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    assert client.check_cli_admission("tok") == "allowed"

    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": False}})))
    assert client.check_cli_admission("tok") == "denied"

    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": False, "errorCode": "NO_AUTH"})))
    assert client.check_cli_admission("tok") == "denied"

    monkeypatch.setattr("requests.get", Mock(return_value=_resp({}, status=403)))
    assert client.check_cli_admission("tok") == "denied"

    monkeypatch.setattr("requests.get", Mock(return_value=_resp({}, status=503)))
    assert client.check_cli_admission("tok") == "unavailable"

    monkeypatch.setattr("requests.get", Mock(side_effect=requests.Timeout("secret-token")))
    assert client.check_cli_admission("tok") == "unavailable"

    oversized = _resp({}, raw_text="{" + (" " * (MAX_RESPONSE_BYTES + 10)) + "}")
    monkeypatch.setattr("requests.get", Mock(return_value=oversized))
    assert client.check_cli_admission("tok") == "unavailable"


def test_dws_mcp_identity_verification_edge_cases(monkeypatch):
    client = DwsMcpClient(_settings())

    # Exact match with another org row present -> verified
    monkeypatch.setattr("requests.post", Mock(return_value=_contact_profile_resp(
        "T", "A", sse=True, extra_rows=({"orgEmployeeModel": {"corpId": "OTHER", "orgUserId": "X"}},),
    )))
    assert client.verify_self_identity(ACTOR_A, "tok") == "verified"

    # Wrong employee -> denied
    monkeypatch.setattr("requests.post", Mock(return_value=_contact_profile_resp("T", "B")))
    assert client.verify_self_identity(ACTOR_A, "tok") == "denied"

    # Wrong org -> denied
    monkeypatch.setattr("requests.post", Mock(return_value=_contact_profile_resp("OTHER", "A")))
    assert client.verify_self_identity(ACTOR_A, "tok") == "denied"

    # Duplicate org rows (ambiguous) -> denied
    monkeypatch.setattr("requests.post", Mock(return_value=_contact_profile_resp(
        "T", "A", extra_rows=({"orgEmployeeModel": {"corpId": "T", "orgUserId": "A"}},),
    )))
    assert client.verify_self_identity(ACTOR_A, "tok") == "denied"

    # Unknown server rejected without network
    post = Mock()
    monkeypatch.setattr("requests.post", post)
    assert client.call_tool("nonexistent", "any_tool", {}, "tok") == ("denied", None)
    post.assert_not_called()


def test_dws_todo_source_paginates_deduplicates_and_enforces_revocation(monkeypatch):
    settings = _settings()
    card1 = {"taskId": "t1", "subject": "跟进合同", "finalStatusStage": 0, "dueTime": 1796203800000, "priority": 20}
    card2 = {"taskId": "t2", "subject": "整理纪要", "finalStatusStage": 2, "dueTime": 0, "priority": 30}

    get_mock = Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}}))
    post_mock = Mock(side_effect=[
        _contact_profile_resp("T", "A"),
        _todo_page_resp([card1], req_id=2, has_more=True, sse=True),
        _todo_page_resp([card1, card2], req_id=3, has_more=False),
    ])
    monkeypatch.setattr("requests.get", get_mock)
    monkeypatch.setattr("requests.post", post_mock)

    source = DwsTodoMcpSource(ACTOR_A, settings, "delegated-secret", lambda: True)
    res = source.list_personal_todos(ACTOR_A, is_done=None)
    assert res.status == "ok" and res.coverage == COVERAGE_PERSONAL_ORG_DELEGATED
    assert len(res.items) == 2
    assert res.items[0].subject == "跟进合同" and res.items[0].done is False
    assert res.items[1].subject == "整理纪要" and res.items[1].done is True
    assert "delegated-secret" not in repr(source)
    assert "跟进合同" not in repr(res)
    assert get_mock.call_args.args[0] == DEFAULT_ADMISSION_URL
    assert post_mock.call_args_list[0].args[0] == DEFAULT_CONTACT_MCP_URL
    assert post_mock.call_args_list[1].args[0] == DEFAULT_TODO_MCP_URL
    assert post_mock.call_args_list[1].kwargs["headers"]["x-user-access-token"] == "delegated-secret"
    assert post_mock.call_args_list[1].kwargs["headers"]["Authorization"] == "Bearer delegated-secret"

    # Unadmitted actor makes zero network calls
    noop_get, noop_post = Mock(), Mock()
    monkeypatch.setattr("requests.get", noop_get)
    monkeypatch.setattr("requests.post", noop_post)
    assert source.list_personal_todos(ACTOR_B, is_done=False).status == "denied"
    noop_get.assert_not_called()
    noop_post.assert_not_called()

    # Revocation mid-pagination aborts immediately
    checks = iter([True, True, True, True, False])
    revoking_source = DwsTodoMcpSource(ACTOR_A, settings, "delegated-secret", lambda: next(checks))
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    mid_post = Mock(side_effect=[
        _contact_profile_resp("T", "A"),
        _todo_page_resp([card1], req_id=2, has_more=True),
    ])
    monkeypatch.setattr("requests.post", mid_post)
    assert revoking_source.list_personal_todos(ACTOR_A, is_done=False).status == "denied"
    assert mid_post.call_count == 2

    # Empty page -> no_match
    monkeypatch.setattr("requests.get", Mock(return_value=_resp({"success": True, "result": {"cliAuthEnabled": True}})))
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _contact_profile_resp("T", "A"),
        _todo_page_resp([], req_id=2, has_more=False),
    ]))
    empty = source.list_personal_todos(ACTOR_A, is_done=False)
    assert empty.status == "no_match" and empty.items == () and empty.coverage == COVERAGE_PERSONAL_ORG_DELEGATED


def test_dws_deadline_caps_transport_and_stops_further_calls(monkeypatch):
    clock = Mock(return_value=0.0)
    monkeypatch.setattr("eureka.integrations.dingtalk.dws_mcp.monotonic", clock)

    def chunks(*_args, **_kwargs):
        yield b"{"
        clock.return_value = 2.0
        yield b"}"
        pytest.fail("response past the deadline must not consume another chunk")

    response = Mock(status_code=200, headers={}, iter_content=chunks)
    post = Mock(return_value=response)
    monkeypatch.setattr("requests.post", post)
    get = Mock()
    monkeypatch.setattr("requests.get", get)
    client = DwsMcpClient(_settings(), deadline=2.0)
    assert client.call_tool(SERVER_CONTACT, "fixture", {}, "fixture-token") == ("unavailable", None)
    assert post.call_args.kwargs["timeout"] == (1.0, 1.0)
    response.close.assert_called_once()
    assert client.check_cli_admission("fixture-token") == "unavailable"
    assert client.call_tool(SERVER_CONTACT, "fixture", {}, "fixture-token") == ("unavailable", None)
    post.assert_called_once()
    get.assert_not_called()


def test_dws_transport_failure_does_not_read_the_response_again(monkeypatch):
    response = Mock(status_code=200, headers={}, iter_content=Mock(side_effect=requests.ReadTimeout))
    monkeypatch.setattr("requests.post", Mock(return_value=response))
    client = DwsMcpClient(_settings())
    assert client.call_tool(SERVER_CONTACT, "fixture", {}, "fixture-token") == ("unavailable", None)
    response.json.assert_not_called()
    response.close.assert_called_once()
