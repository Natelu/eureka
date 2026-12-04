"""Unit tests for the official DingTalk OAuth 2.1 Todo MCP adapter."""
from base64 import b64encode
import json
from unittest.mock import Mock

import pytest

from eureka.identity.authorization import Principal
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.integrations.dingtalk.oauth import AuthorizationRejected, AuthorizationUnavailable
from eureka.integrations.dingtalk.todo_mcp import (
    TodoMcpSettings,
    TodoMcpSource,
    exchange_todo_mcp_code,
    refresh_todo_mcp_token,
)

ACTOR = Principal("T", "I", "A")
RESOURCE = "https://mcp-gw.dingtalk.com/oauth/server/todo"


def _mcp_json(payload, *, status=200, session_id=None, sse=False):
    headers = {"content-type": "text/event-stream" if sse else "application/json"}
    if session_id:
        headers["mcp-session-id"] = session_id
    if sse:
        text = f"event: message\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
        return Mock(status_code=status, headers=headers, text=text, json=Mock(side_effect=ValueError))
    return Mock(status_code=status, headers=headers, text=json.dumps(payload), json=lambda: payload)


def _settings(**overrides):
    cipher = CredentialCipher(b64encode(b"m" * 32).decode())
    base = dict(
        binding=StreamBinding("T", "I", "bot"),
        actor="A",
        client_id="mcp-client-1",
        client_secret="mcp-secret-1",
        redirect_uri="https://test.invalid/alpha/callbacks/mcp-todo/oauth",
        dsn="postgresql://user@localhost/db",
        cipher=cipher,
        callback_path="/alpha/callbacks/mcp-todo/oauth",
    )
    base.update(overrides)
    return TodoMcpSettings(**base)


def test_todo_mcp_settings_validation():
    s = _settings()
    assert s.callback_path == "/alpha/callbacks/mcp-todo/oauth"
    assert "mcp-secret-1" not in repr(s)

    for bad in (
        {"callback_path": "/callbacks/other"},
        {"redirect_uri": "http://test.invalid/alpha/callbacks/mcp-todo/oauth"},
        {"redirect_uri": "https://test.invalid/callbacks/mcp-todo/oauth"},
        {"resource": "http://mcp-gw.dingtalk.com/oauth/server/todo"},
        {"actor": " "},
    ):
        with pytest.raises(ValueError):
            _settings(**bad)


def test_todo_mcp_source_parses_real_shape_paginates_and_handles_sse(monkeypatch):
    init_ok = _mcp_json({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "dingtalk-mcp-todo"}}},
                        session_id="sess-1", sse=True)
    notif_ok = Mock(status_code=202, headers={}, text="")
    card1 = {"taskId": "t1", "subject": "测试", "finalStatusStage": 0, "dueTime": 1796203800000, "priority": 20}
    card2 = {"taskId": "t2", "subject": "已完成项", "finalStatusStage": 2, "dueTime": 0, "priority": 30}
    page1 = _mcp_json({
        "jsonrpc": "2.0", "id": 2,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps({
            "result": {"size": 20, "page": 1, "hasMore": True, "todoCards": [card1]},
        })}]},
    }, sse=True)
    page2 = _mcp_json({
        "jsonrpc": "2.0", "id": 3,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps({
            "result": {"size": 20, "page": 2, "hasMore": False, "todoCards": [card1, card2]},
        })}]},
    })
    post = Mock(side_effect=[init_ok, notif_ok, page1, page2])
    monkeypatch.setattr("requests.post", post)

    source = TodoMcpSource(ACTOR, RESOURCE, "mcp-token-secret", lambda: True)
    res = source.list_personal_todos(ACTOR, is_done=None)
    assert res.status == "ok" and res.coverage == "personal_org" and len(res.items) == 2
    assert res.items[0].subject == "测试" and res.items[0].done is False and res.items[0].due_time == 1796203800000
    assert res.items[1].subject == "已完成项" and res.items[1].done is True and res.items[1].due_time is None and res.items[1].priority == 30
    assert "测试" not in repr(res) and "mcp-token-secret" not in repr(source)
    # Verify Mcp-Session-Id header and pageNum/pageSize strings were sent.
    call_page1 = post.call_args_list[2].kwargs
    assert call_page1["headers"]["Mcp-Session-Id"] == "sess-1"
    assert call_page1["json"]["params"]["name"] == "get_user_todos_in_current_org"
    assert call_page1["json"]["params"]["arguments"] == {
        "pageNum": "1", "pageSize": "20", "roleTypes": ["executor", "creator"],
    }


def test_todo_mcp_source_enforces_identity_revocation_and_error_classes(monkeypatch):
    source = TodoMcpSource(ACTOR, RESOURCE, "mcp-token", lambda: True)

    # Wrong actor never calls network.
    noop = Mock()
    monkeypatch.setattr("requests.post", noop)
    assert source.list_personal_todos(Principal("T", "I", "B"), is_done=False).status == "denied"
    noop.assert_not_called()

    # Empty list -> no_match.
    init_ok = _mcp_json({"jsonrpc": "2.0", "id": 1, "result": {}})
    notif_ok = Mock(status_code=202, headers={}, text="")
    empty_page = _mcp_json({
        "jsonrpc": "2.0", "id": 2,
        "result": {"isError": False, "content": [{"type": "text", "text": json.dumps({
            "result": {"size": 20, "page": 1, "hasMore": False, "todoCards": []},
        })}]},
    })
    monkeypatch.setattr("requests.post", Mock(side_effect=[init_ok, notif_ok, empty_page]))
    empty = source.list_personal_todos(ACTOR, is_done=False)
    assert empty.status == "no_match" and empty.coverage == "personal_org"

    # HTTP 401 -> denied.
    monkeypatch.setattr("requests.post", Mock(return_value=_mcp_json({}, status=401)))
    assert source.list_personal_todos(ACTOR, is_done=False).status == "denied"

    # MCP tool isError=True -> unavailable.
    err_page = _mcp_json({"jsonrpc": "2.0", "id": 2, "result": {"isError": True, "content": [{"type": "text", "text": "err"}]}})
    monkeypatch.setattr("requests.post", Mock(side_effect=[init_ok, notif_ok, err_page]))
    assert source.list_personal_todos(ACTOR, is_done=False).status == "unavailable"

    # Revoked mid-flight discards response.
    revoking = TodoMcpSource(ACTOR, RESOURCE, "mcp-token", Mock(side_effect=[True, True, False]))
    monkeypatch.setattr("requests.post", Mock(side_effect=[init_ok, notif_ok, empty_page]))
    assert revoking.list_personal_todos(ACTOR, is_done=False).status == "denied"


def test_todo_mcp_code_exchange_and_refresh_validate_responses(monkeypatch):
    settings = _settings()
    tok_ok = Mock(status_code=200, json=lambda: {
        "access_token": "acc-1", "refresh_token": "ref-1", "expires_in": 6900, "token_type": "Bearer",
    })
    init_ok = _mcp_json({"jsonrpc": "2.0", "id": 1, "result": {"serverInfo": {"name": "dingtalk-mcp-todo"}}})
    notif_ok = Mock(status_code=202, headers={}, text="")
    monkeypatch.setattr("requests.post", Mock(side_effect=[tok_ok, init_ok, notif_ok]))
    token = exchange_todo_mcp_code(settings, "auth-code-1", "pkce-verifier-1")
    assert token.access_token == "acc-1" and token.refresh_token == "ref-1" and token.expires_at is not None

    # Rejected by MCP initialize -> AuthorizationRejected.
    monkeypatch.setattr("requests.post", Mock(side_effect=[tok_ok, _mcp_json({}, status=401)]))
    with pytest.raises(AuthorizationRejected):
        exchange_todo_mcp_code(settings, "auth-code-1", "pkce-verifier-1")

    # 503 on token endpoint -> AuthorizationUnavailable.
    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=503)))
    with pytest.raises(AuthorizationUnavailable):
        refresh_todo_mcp_token(settings, "ref-1")
