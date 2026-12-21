"""Official DingTalk OAuth 2.1 Todo MCP adapter (read-only personal todo list)."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
import os
import re
from urllib.parse import quote, urlencode, urlsplit
from uuid import UUID

import requests

from eureka.identity.admission import INSTALLATION, FeatureScope, actor_admitted, valid_employee
from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import PROVIDER_TODO_MCP, read_pending_mcp_invitation
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.oauth import AuthorizationRejected, AuthorizationUnavailable
from eureka.integrations.dingtalk.todo import (
    ALLOWED_PRIORITIES, MAX_DUE_TIME_MS, MAX_LIST_PAGES, MIN_DUE_TIME_MS,
    TodoItem, TodoListResult, TodoPageResults, _identifier,
)

DEFAULT_RESOURCE = "https://mcp-gw.dingtalk.com/oauth/server/todo"
DEFAULT_AUTHORIZE_URL = "https://mcp-gw2.dingtalk.com/oauth/authorize"
DEFAULT_TOKEN_URL = "https://mcp-gw2.dingtalk.com/oauth/token"
CALLBACK_PATH = "/callbacks/mcp-todo/oauth"
CALLBACK_PATH_PATTERN = re.compile(r"^(?:/[a-z0-9][a-z0-9-]{0,31})?/callbacks/mcp-todo/oauth$")
MCP_PROTOCOL_VERSION = "2025-03-26"
MCP_TOOL_LIST_ORG = "get_user_todos_in_current_org"


def _validate_https_url(value: str, label: str) -> None:
    parts = urlsplit(value)
    if (parts.scheme != "https" or not parts.hostname or parts.username is not None
            or parts.password is not None or parts.query or parts.fragment
            or any(ch.isspace() for ch in value)):
        raise ValueError(f"invalid {label}")


@dataclass(frozen=True)
class TodoMcpSettings:
    binding: object
    actor: FeatureScope | str
    client_id: str
    client_secret: str = field(repr=False)
    redirect_uri: str = field(repr=False)
    dsn: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)
    resource: str = DEFAULT_RESOURCE
    authorize_url: str = DEFAULT_AUTHORIZE_URL
    token_url: str = DEFAULT_TOKEN_URL
    callback_path: str = CALLBACK_PATH

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_TODO_MCP_ENABLED") != "1":
            return None
        from eureka.integrations.dingtalk.inbound import StreamBinding

        return cls(
            binding=StreamBinding(
                os.environ["DINGTALK_TENANT_ID"],
                os.environ["DINGTALK_INSTALLATION_ID"],
                os.environ["DINGTALK_ROBOT_CODE"],
            ),
            actor=INSTALLATION,
            client_id=os.environ["EUREKA_TODO_MCP_CLIENT_ID"],
            client_secret=os.environ["EUREKA_TODO_MCP_CLIENT_SECRET"],
            redirect_uri=os.environ["EUREKA_TODO_MCP_REDIRECT_URI"],
            dsn=os.environ["DATABASE_URL"],
            cipher=CredentialCipher(os.environ["EUREKA_TODO_MCP_CREDENTIAL_KEY"]),
            resource=os.getenv("EUREKA_TODO_MCP_RESOURCE") or DEFAULT_RESOURCE,
            authorize_url=os.getenv("EUREKA_TODO_MCP_AUTHORIZE_URL") or DEFAULT_AUTHORIZE_URL,
            token_url=os.getenv("EUREKA_TODO_MCP_TOKEN_URL") or DEFAULT_TOKEN_URL,
            callback_path=os.getenv("EUREKA_TODO_MCP_CALLBACK_PATH") or CALLBACK_PATH,
        )

    def allows(self, principal):
        return (principal.scope[:2] == (self.binding.tenant_id, self.binding.installation_id)
                and actor_admitted(principal.actor, self.actor))

    def __post_init__(self):
        if self.actor is not INSTALLATION and not valid_employee(self.actor):
            raise ValueError("invalid Todo MCP actor")
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise ValueError("invalid Todo MCP client_id")
        if not isinstance(self.client_secret, str) or not self.client_secret.strip():
            raise ValueError("invalid Todo MCP client_secret")
        if not isinstance(self.callback_path, str) or not CALLBACK_PATH_PATTERN.fullmatch(self.callback_path):
            raise ValueError("invalid Todo MCP callback path")
        _validate_https_url(self.resource, "Todo MCP resource")
        _validate_https_url(self.authorize_url, "Todo MCP authorize_url")
        _validate_https_url(self.token_url, "Todo MCP token_url")
        _validate_https_url(self.redirect_uri, "Todo MCP redirect_uri")
        if urlsplit(self.redirect_uri).path != self.callback_path:
            raise ValueError("Todo MCP redirect_uri path must match callback_path")


@dataclass(frozen=True)
class VerifiedMcpToken:
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)
    expires_at: datetime | None = None


def _parse_mcp_http_response(response) -> dict | None:
    content_type = response.headers.get("content-type", "") if hasattr(response, "headers") else ""
    if "text/event-stream" in content_type:
        last = None
        for line in response.text.splitlines():
            if line.startswith("data:"):
                raw = line[5:].strip()
                if raw:
                    try:
                        parsed = json.loads(raw)
                        if isinstance(parsed, dict):
                            last = parsed
                    except ValueError:
                        pass
        return last
    try:
        parsed = response.json()
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


def _post_token_endpoint(settings: TodoMcpSettings, form_data: dict) -> VerifiedMcpToken:
    issued_at = datetime.now(timezone.utc)
    try:
        response = requests.post(
            settings.token_url, data=form_data,
            timeout=(3, 10), allow_redirects=False,
        )
        if response.status_code == 429 or response.status_code >= 500:
            raise AuthorizationUnavailable("Todo MCP authorization service unavailable")
        if response.status_code != 200:
            raise AuthorizationRejected("Todo MCP token exchange rejected")
        body = response.json()
    except (AuthorizationRejected, AuthorizationUnavailable):
        raise
    except (ValueError, requests.RequestException):
        raise AuthorizationUnavailable("Todo MCP authorization service unavailable") from None
    if not isinstance(body, dict):
        raise AuthorizationUnavailable("Todo MCP token response invalid")
    access = body.get("access_token")
    lifetime = body.get("expires_in")
    if (not isinstance(access, str) or not access.strip()
            or type(lifetime) is not int or not 0 < lifetime <= 86400 * 30):
        raise AuthorizationRejected("Todo MCP token response incomplete")
    refresh = body.get("refresh_token")
    if refresh is not None and (not isinstance(refresh, str) or not refresh.strip()):
        refresh = None
    return VerifiedMcpToken(access, refresh, issued_at + timedelta(seconds=lifetime))


def _initialize_session(resource_url: str, access_token: str) -> tuple[int, str | None]:
    headers = {
        "Authorization": f"Bearer {access_token}",
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }
    response = requests.post(
        resource_url, headers=headers, allow_redirects=False, timeout=(3, 10),
        json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "eureka-v2", "version": "0.1"},
            },
        },
    )
    if response.status_code != 200:
        return response.status_code, None
    body = _parse_mcp_http_response(response)
    if not isinstance(body, dict) or not isinstance(body.get("result"), dict):
        return 502, None
    resp_headers = response.headers if hasattr(response, "headers") else {}
    session_id = resp_headers.get("mcp-session-id") or resp_headers.get("Mcp-Session-Id")
    if session_id:
        headers["Mcp-Session-Id"] = session_id
    # Best-effort MCP initialized notification.
    try:
        requests.post(
            resource_url, headers=headers, allow_redirects=False, timeout=(3, 8),
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
    except requests.RequestException:
        pass
    return 200, session_id


def exchange_todo_mcp_code(settings: TodoMcpSettings, code: str, verifier: str) -> VerifiedMcpToken:
    token = _post_token_endpoint(settings, {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": settings.redirect_uri,
        "client_id": settings.client_id,
        "client_secret": settings.client_secret,
        "code_verifier": verifier,
        "resource": settings.resource,
    })
    try:
        status, _ = _initialize_session(settings.resource, token.access_token)
    except requests.RequestException:
        raise AuthorizationUnavailable("Todo MCP initialize check unavailable") from None
    if status in (401, 403):
        raise AuthorizationRejected("Todo MCP rejected issued token")
    if status != 200:
        raise AuthorizationUnavailable("Todo MCP initialize check failed")
    return token


def refresh_todo_mcp_token(settings: TodoMcpSettings, refresh_token: str) -> VerifiedMcpToken:
    return _post_token_endpoint(settings, {
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": settings.client_id,
        "client_secret": settings.client_secret,
        "resource": settings.resource,
    })


def send_todo_mcp_invitation(conn, principal: Principal, task_id: UUID, *,
                             settings: TodoMcpSettings, sender):
    if not settings.allows(principal):
        raise PermissionError("Todo MCP authorization is restricted to the admitted actor")
    state, challenge = read_pending_mcp_invitation(
        conn, principal, task_id,
        provider=PROVIDER_TODO_MCP, redirect_uri=settings.redirect_uri, cipher=settings.cipher,
    )
    query = urlencode({
        "response_type": "code",
        "client_id": settings.client_id,
        "redirect_uri": settings.redirect_uri,
        "scope": "user",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "resource": settings.resource,
    }, quote_via=quote)
    return sender.send_todo_mcp_authorization(principal.actor, settings.authorize_url + "?" + query)


def _parse_mcp_todo_card(card) -> TodoItem | None:
    if not isinstance(card, dict):
        return None
    ref, subject = card.get("taskId"), card.get("subject")
    if not _identifier(ref) or not isinstance(subject, str) or not subject.strip():
        return None
    stage = card.get("finalStatusStage")
    if type(stage) is int:
        done = stage == 2
    elif type(card.get("isDone")) is bool:
        done = card["isDone"]
    else:
        return None
    raw_due = card.get("dueTime")
    due_time = raw_due if type(raw_due) is int and MIN_DUE_TIME_MS <= raw_due <= MAX_DUE_TIME_MS else None
    raw_priority = card.get("priority")
    priority = raw_priority if type(raw_priority) is int and raw_priority in ALLOWED_PRIORITIES else None
    return TodoItem(ref=ref, subject=subject.strip(), done=done, due_time=due_time, priority=priority)


@dataclass(frozen=True)
class TodoMcpSource:
    principal: Principal
    resource_url: str
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)

    def list_personal_todos(self, actor: Principal, *, is_done: bool | None = False) -> TodoListResult:
        """Read bounded personal + org todos in the current org via the official OAuth Todo MCP."""
        if actor != self.principal or self.grant_is_current() is not True:
            return TodoListResult("denied", coverage="personal_org")
        if is_done not in (None, True, False) or not isinstance(self.access_token, str) or not self.access_token.strip():
            return TodoListResult("unavailable", coverage="personal_org")
        try:
            init_status, session_id = _initialize_session(self.resource_url, self.access_token)
        except requests.RequestException:
            return TodoListResult("unavailable", coverage="personal_org")
        if init_status in (401, 403):
            return TodoListResult("denied", coverage="personal_org")
        if init_status != 200:
            return TodoListResult("unavailable", coverage="personal_org")

        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if session_id:
            headers["Mcp-Session-Id"] = session_id

        items = TodoPageResults()
        for page in range(1, MAX_LIST_PAGES + 1):
            if self.grant_is_current() is not True:
                return TodoListResult("denied", coverage="personal_org")
            arguments: dict = {
                "pageNum": str(page),
                "pageSize": "20",
                "roleTypes": ["executor", "creator"],
            }
            if is_done is not None:
                arguments["todoStatus"] = "true" if is_done else "false"
            try:
                response = requests.post(
                    self.resource_url, headers=headers, allow_redirects=False, timeout=(3, 15),
                    json={
                        "jsonrpc": "2.0", "id": page + 1, "method": "tools/call",
                        "params": {"name": MCP_TOOL_LIST_ORG, "arguments": arguments},
                    },
                )
            except requests.RequestException:
                return TodoListResult("unavailable", coverage="personal_org")
            if response.status_code in (401, 403):
                return TodoListResult("denied", coverage="personal_org")
            if response.status_code != 200:
                return TodoListResult("unavailable", coverage="personal_org")
            if self.grant_is_current() is not True:
                return TodoListResult("denied", coverage="personal_org")

            envelope = _parse_mcp_http_response(response)
            result_obj = envelope.get("result") if isinstance(envelope, dict) else None
            if not isinstance(result_obj, dict) or result_obj.get("isError") is True:
                return TodoListResult("unavailable", coverage="personal_org")
            content = result_obj.get("content")
            if not isinstance(content, list) or not content:
                return TodoListResult("unavailable", coverage="personal_org")
            text_blob = "\n".join(c.get("text", "") for c in content if isinstance(c, dict))
            try:
                payload = json.loads(text_blob)
            except ValueError:
                return TodoListResult("unavailable", coverage="personal_org")
            inner = payload.get("result") if isinstance(payload, dict) and isinstance(payload.get("result"), dict) else payload
            if not isinstance(inner, dict):
                return TodoListResult("unavailable", coverage="personal_org")
            cards = inner.get("todoCards")
            if cards is None:
                cards = []
            if not isinstance(cards, list):
                return TodoListResult("unavailable", coverage="personal_org")
            for card in cards:
                item = _parse_mcp_todo_card(card)
                if item is None:
                    return TodoListResult("unavailable", coverage="personal_org")
                items.add(item)
            has_more = inner.get("hasMore")
            if has_more is not True:
                return items.result(complete=True, coverage="personal_org")
        return items.result(complete=False, coverage="personal_org")
