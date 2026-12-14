"""Direct DingTalk DWS MCP HTTP client reusing E-004 per-user delegated OAuth tokens."""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
import json
import os
from time import monotonic
from urllib.parse import urlsplit
from uuid import UUID

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.todo import MAX_LIST_PAGES, TodoItem, TodoListResult, TodoPageResults
from eureka.integrations.dingtalk.todo_mcp import MCP_TOOL_LIST_ORG, _parse_mcp_todo_card

# Verified routes from dingtalk-workspace-cli v1.0.71 (overridable via env/ConfigMap).
DEFAULT_ADMISSION_URL = "https://mcp.dingtalk.com/cli/cliAuthEnabled"
DEFAULT_CONTACT_MCP_URL = (
    "https://mcp-gw.dingtalk.com/server/"
    "db4b26cb38ea6a8739ad55d1997fa1da608cd36b33a6cf0f77884f70c49382fe"
)
DEFAULT_TODO_MCP_URL = (
    "https://mcp-gw.dingtalk.com/server/"
    "0f51140eddcd913106c5821a4d0cd577b2d1a0b6cb452dd0e51ab41facf3a83c"
)
DEFAULT_CALENDAR_MCP_URL = (
    "https://mcp-gw.dingtalk.com/server/"
    "3cb83d4ac411227c44c1abde4e4bfbae0ea2c172b83a78a33ffc3821d0d1be47"
)

SERVER_CONTACT = "contact"
SERVER_TODO = "todo"
SERVER_CALENDAR = "calendar"
SERVER_IM = "im"
SERVER_IM_MESSAGES = "im_messages"
SERVER_DOC = "doc"
DEFAULT_DOC_MCP_URL = "https://mcp-gw.dingtalk.com/server/doc"
SERVER_DOCUMENT = "workspace_document"
IM_MCP_URL = (
    "https://mcp-gw.dingtalk.com/server/"
    "450eede6b54d83e030140e66ec77c98a2e89a0869ef4db481f8217a98a42f821"
)
IM_MESSAGES_MCP_URL = (
    "https://mcp-gw.dingtalk.com/server/"
    "0a1609437385696b77fc4771c3ddaf5656b487f809966c0cc8d4755e7b1d3b74"
)
MCP_TOOL_SELF_PROFILE = "get_current_user_profile"
COVERAGE_PERSONAL_ORG_DELEGATED = "personal_org_delegated"
MAX_RESPONSE_BYTES = 512 * 1024

DENIED_ERROR_CODES = frozenset({
    "CHANNEL_REQUIRED",
    "ENTERPRISE_NOT_AUTHORIZED",
    "NO_AUTH",
    "ACCESS_DENIED",
    "PERMISSION_DENIED",
    "access_denied",
    "invalid_grant",
    "invalid_client",
    "unauthorized_client",
    "expired_token",
})


def _validate_dingtalk_https_url(value: str, label: str) -> None:
    if not isinstance(value, str) or not value.strip() or any(ch.isspace() for ch in value):
        raise ValueError(f"invalid {label}")
    parts = urlsplit(value)
    host = (parts.hostname or "").lower()
    if (parts.scheme != "https" or not host
            or not (host == "dingtalk.com" or host.endswith(".dingtalk.com"))
            or parts.username is not None or parts.password is not None
            or parts.query or parts.fragment):
        raise ValueError(f"invalid {label}: must be an https *.dingtalk.com URL")


def _parse_admitted_actors(raw_actors: str | None, single_actor: str | None) -> frozenset[str]:
    actors: set[str] = set()
    if raw_actors is not None and raw_actors.strip():
        try:
            parsed = json.loads(raw_actors)
        except ValueError:
            raise ValueError("EUREKA_DWS_MCP_ACTORS must be a JSON list of staff IDs") from None
        if not isinstance(parsed, list) or not all(
            isinstance(a, str) and a.strip() and not any(c.isspace() for c in a)
            for a in parsed
        ):
            raise ValueError("EUREKA_DWS_MCP_ACTORS must be a JSON list of staff IDs")
        actors.update(parsed)
    if single_actor is not None and single_actor.strip():
        if any(c.isspace() for c in single_actor):
            raise ValueError("invalid EUREKA_DWS_MCP_ACTOR")
        actors.add(single_actor)
    if not actors:
        raise ValueError("at least one admitted DWS MCP actor is required")
    return frozenset(actors)


@dataclass(frozen=True)
class DwsMcpSettings:
    binding: object
    actors: frozenset[str]
    admission_url: str = DEFAULT_ADMISSION_URL
    contact_url: str = DEFAULT_CONTACT_MCP_URL
    todo_url: str = DEFAULT_TODO_MCP_URL
    calendar_url: str = DEFAULT_CALENDAR_MCP_URL
    doc_url: str = DEFAULT_DOC_MCP_URL
    extra_servers: tuple[tuple[str, str], ...] = ()
    group_search_enabled: bool = False
    group_messages_enabled: bool = False
    doc_search_enabled: bool = False
    document_url: str | None = field(default=None, repr=False)
    group_summary_model_enabled: bool = False
    composed_read_enabled: bool = False
    evidence_comparison_enabled: bool = False
    composed_group_ref: str | None = field(default=None, repr=False)

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_DWS_MCP_ENABLED") != "1":
            return None
        from eureka.integrations.dingtalk.inbound import StreamBinding

        actors = _parse_admitted_actors(
            os.getenv("EUREKA_DWS_MCP_ACTORS"),
            os.getenv("EUREKA_DWS_MCP_ACTOR"),
        )
        composed = os.getenv("EUREKA_COMPOSED_READ_ENABLED") == "1"
        group_ref = os.getenv("EUREKA_COMPOSED_GROUP_REF")
        if composed and (not group_ref or not group_ref.isprintable() or any(c.isspace() for c in group_ref)):
            raise ValueError("composed reads require an approved group reference")
        return cls(
            binding=StreamBinding(
                os.environ["DINGTALK_TENANT_ID"],
                os.environ["DINGTALK_INSTALLATION_ID"],
                os.environ["DINGTALK_ROBOT_CODE"],
            ),
            actors=actors,
            admission_url=os.getenv("EUREKA_DWS_MCP_ADMISSION_URL") or DEFAULT_ADMISSION_URL,
            contact_url=os.getenv("EUREKA_DWS_MCP_CONTACT_URL") or DEFAULT_CONTACT_MCP_URL,
            todo_url=os.getenv("EUREKA_DWS_MCP_TODO_URL") or DEFAULT_TODO_MCP_URL,
            calendar_url=os.getenv("EUREKA_DWS_MCP_CALENDAR_URL") or DEFAULT_CALENDAR_MCP_URL,
            doc_url=os.getenv("EUREKA_DWS_MCP_DOC_URL") or DEFAULT_DOC_MCP_URL,
            group_search_enabled=os.getenv("EUREKA_DWS_MCP_GROUP_SEARCH_ENABLED") == "1",
            group_messages_enabled=os.getenv("EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED") == "1",
            doc_search_enabled=os.getenv("EUREKA_DWS_MCP_DOC_SEARCH_ENABLED") == "1",
            document_url=os.getenv("EUREKA_DWS_MCP_DOCUMENT_URL") or None,
            group_summary_model_enabled=os.getenv("EUREKA_GROUP_SUMMARY_MODEL_ENABLED") == "1",
            composed_read_enabled=composed,
            composed_group_ref=group_ref,
            evidence_comparison_enabled=os.getenv("EUREKA_EVIDENCE_COMPARISON_ENABLED") == "1",
        )

    def __post_init__(self):
        if not isinstance(self.actors, frozenset) or not self.actors or not all(
            isinstance(a, str) and a.strip() and not any(c.isspace() for c in a)
            for a in self.actors
        ):
            raise ValueError("invalid DWS MCP actors allowlist")
        _validate_dingtalk_https_url(self.admission_url, "DWS MCP admission_url")
        _validate_dingtalk_https_url(self.contact_url, "DWS MCP contact_url")
        _validate_dingtalk_https_url(self.todo_url, "DWS MCP todo_url")
        _validate_dingtalk_https_url(self.calendar_url, "DWS MCP calendar_url")
        _validate_dingtalk_https_url(self.doc_url, "DWS MCP doc_url")
        if self.document_url is not None:
            _validate_dingtalk_https_url(self.document_url, "DWS MCP document_url")
            route = urlsplit(self.document_url)
            if route.netloc != "mcp-gw.dingtalk.com" or not route.path.startswith("/server/"):
                raise ValueError("document_url must be an approved DingTalk MCP gateway route")
        seen = {SERVER_CONTACT, SERVER_TODO, SERVER_CALENDAR, SERVER_IM, SERVER_IM_MESSAGES, SERVER_DOCUMENT}
        for name, url in self.extra_servers:
            if not isinstance(name, str) or not name.strip() or name in seen:
                raise ValueError("invalid DWS MCP extra server name")
            _validate_dingtalk_https_url(url, f"DWS MCP server {name}")
            seen.add(name)

    def allows(self, principal: Principal) -> bool:
        return (
            principal.tenant == self.binding.tenant_id
            and principal.installation == self.binding.installation_id
            and principal.actor in self.actors
        )

    def server_url(self, server_key: str) -> str | None:
        if server_key == SERVER_CONTACT:
            return self.contact_url
        if server_key == SERVER_TODO:
            return self.todo_url
        if server_key == SERVER_CALENDAR:
            return self.calendar_url
        if server_key == SERVER_IM:
            return IM_MCP_URL if (self.group_search_enabled or self.group_messages_enabled) else None
        if server_key == SERVER_IM_MESSAGES:
            return IM_MESSAGES_MCP_URL if self.group_messages_enabled else None
        if server_key == SERVER_DOCUMENT:
            return self.document_url
        if server_key == SERVER_DOC:
            return self.doc_url if self.doc_search_enabled else None
        for name, url in self.extra_servers:
            if name == server_key:
                return url
        return None

    def allows_group_search(self, principal: Principal) -> bool:
        return self.group_search_enabled and self.allows(principal)

    def allows_group_messages(self, principal: Principal) -> bool:
        return self.group_messages_enabled and self.allows(principal)

    def allows_doc_search(self, principal: Principal) -> bool:
        return self.doc_search_enabled and self.allows(principal)


def _error_code(obj: dict) -> str | None:
    for key in ("errorCode", "code", "error"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    return None


def _unwrap_objects(data: dict):
    yield data
    for key in ("result", "data"):
        child = data.get(key)
        if isinstance(child, dict):
            yield from _unwrap_objects(child)


def _decode_bounded_response(response, *, deadline=None) -> dict | None:
    if deadline is not None and monotonic() >= deadline:
        return None
    headers = getattr(response, "headers", None)
    headers = headers if isinstance(headers, Mapping) else {}
    content_type = ""
    for k, v in headers.items():
        if isinstance(k, str) and k.lower() == "content-type" and isinstance(v, str):
            content_type = v.lower()
            break

    raw_bytes: bytes | None = None
    if hasattr(response, "iter_content") and callable(response.iter_content):
        try:
            iterator = response.iter_content(chunk_size=16384)
            # Some test mocks return a non-bytes Mock from iter_content; fall back cleanly.
            buf = bytearray()
            valid_stream = True
            for chunk in iterator:
                if deadline is not None and monotonic() >= deadline:
                    return None
                if not isinstance(chunk, (bytes, bytearray)):
                    valid_stream = False
                    break
                if len(buf) + len(chunk) > MAX_RESPONSE_BYTES:
                    return None
                buf.extend(chunk)
            if valid_stream:
                raw_bytes = bytes(buf)
        except requests.RequestException:
            return None
        except TypeError:
            raw_bytes = None

    if deadline is not None and monotonic() >= deadline:
        return None
    if raw_bytes is not None:
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            return None
    else:
        text_attr = getattr(response, "text", None)
        if isinstance(text_attr, str):
            if len(text_attr.encode("utf-8")) > MAX_RESPONSE_BYTES:
                return None
            text = text_attr
        else:
            try:
                parsed = response.json()
                return parsed if isinstance(parsed, dict) else None
            except ValueError:
                return None

    if "text/event-stream" in content_type:
        last = None
        for line in text.splitlines():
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
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else None
    except ValueError:
        return None


class DwsMcpClient:
    """Stateless HTTP JSON-RPC client for admitted DingTalk DWS MCP endpoints."""

    def __init__(self, settings: DwsMcpSettings, *, deadline=None):
        self.settings = settings
        self.deadline = deadline

    def _timeout(self, read_seconds):
        if self.deadline is None:
            return 3, read_seconds
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            return None
        return min(3, remaining / 2), min(read_seconds, remaining / 2)

    def check_cli_admission(self, access_token: str) -> str:
        """Return 'allowed', 'denied', or 'unavailable' from DingTalk's org CLI admission gate."""
        if not isinstance(access_token, str) or not access_token.strip():
            return "denied"
        timeout = self._timeout(10)
        if timeout is None:
            return "unavailable"
        try:
            response = requests.get(
                self.settings.admission_url,
                headers={"x-user-access-token": access_token},
                allow_redirects=False,
                timeout=timeout,
                stream=True,
            )
        except requests.RequestException:
            return "unavailable"
        try:
            if response.status_code in (401, 403):
                return "denied"
            if response.status_code != 200:
                return "unavailable"
            body = _decode_bounded_response(response, deadline=self.deadline)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        if not isinstance(body, dict):
            return "unavailable"
        code = _error_code(body)
        if code in DENIED_ERROR_CODES:
            return "denied"
        result = body.get("result")
        if body.get("success") is True and isinstance(result, dict):
            enabled = result.get("cliAuthEnabled")
            if enabled is True:
                return "allowed"
            if enabled is False:
                return "denied"
        if body.get("success") is False:
            return "denied" if code in DENIED_ERROR_CODES else "unavailable"
        return "unavailable"

    def call_tool(self, server_key: str, tool_name: str, arguments: dict, access_token: str,
                  *, request_id: int = 1) -> tuple[str, list[dict] | None]:
        """Invoke a statically registered MCP tool over JSON-RPC 2.0 with bounded parsing."""
        endpoint = self.settings.server_url(server_key)
        if endpoint is None or not isinstance(tool_name, str) or not tool_name.strip():
            return "denied", None
        if not isinstance(arguments, dict) or not isinstance(access_token, str) or not access_token.strip():
            return "denied", None
        timeout = self._timeout(15)
        if timeout is None:
            return "unavailable", None
        try:
            response = requests.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "x-user-access-token": access_token,
                    "Accept": "application/json, text/event-stream",
                    "Content-Type": "application/json",
                },
                json={
                    "jsonrpc": "2.0",
                    "id": request_id,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": arguments},
                },
                allow_redirects=False,
                timeout=timeout,
                stream=True,
            )
        except requests.RequestException:
            return "unavailable", None
        try:
            if response.status_code in (401, 403):
                return "denied", None
            if response.status_code != 200:
                return "unavailable", None
            envelope = _decode_bounded_response(response, deadline=self.deadline)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
        if not isinstance(envelope, dict):
            return "unavailable", None
        if envelope.get("error") is not None:
            err = envelope["error"]
            if isinstance(err, dict) and _error_code(err) in DENIED_ERROR_CODES:
                return "denied", None
            return "unavailable", None
        result = envelope.get("result")
        if envelope.get("jsonrpc") != "2.0" or envelope.get("id") != request_id or not isinstance(result, dict):
            return "unavailable", None

        blocks = result.get("content")
        if isinstance(blocks, list):
            for block in blocks:
                if not isinstance(block, dict) or block.get("type") != "text":
                    continue
                text = block.get("text")
                if not isinstance(text, str):
                    continue
                try:
                    payload = json.loads(text)
                except ValueError:
                    continue
                if isinstance(payload, dict):
                    if result.get("isError") is True or payload.get("success") is False:
                        return ("denied" if _error_code(payload) in DENIED_ERROR_CODES else "unavailable"), None
                    return "ok", list(_unwrap_objects(payload))

        structured = result.get("structuredContent")
        if isinstance(structured, dict):
            if result.get("isError") is True or structured.get("success") is False:
                return ("denied" if _error_code(structured) in DENIED_ERROR_CODES else "unavailable"), None
            return "ok", list(_unwrap_objects(structured))
        return "unavailable", None

    def verify_self_identity(self, expected: Principal, access_token: str) -> str:
        """Verify via CONTACT MCP that this token belongs strictly to expected (tenant, actor)."""
        status, payloads = self.call_tool(
            SERVER_CONTACT, MCP_TOOL_SELF_PROFILE, {}, access_token, request_id=1,
        )
        if status != "ok" or not payloads:
            return status if status in ("denied", "unavailable") else "unavailable"
        rows = [
            row
            for payload in payloads
            if isinstance(payload.get("result"), list)
            for row in payload["result"]
        ]
        models = [row.get("orgEmployeeModel") for row in rows if isinstance(row, dict)]
        matches = [
            model for model in models
            if isinstance(model, dict) and model.get("corpId") == expected.tenant
        ]
        if len(matches) != 1:
            return "denied"
        model = matches[0]
        staff = (
            model.get("orgUserId")
            or model.get("staffId")
            or model.get("userId")
            or model.get("userid")
        )
        if not isinstance(staff, str) or staff != expected.actor:
            return "denied"
        return "verified"


@dataclass(frozen=True)
class DwsTodoMcpSource:
    """Read-only personal+org todo source backed by DWS MCP using the employee's E-004 token."""

    principal: Principal
    settings: DwsMcpSettings
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)

    def list_personal_todos(self, actor: Principal, *, is_done: bool | None = False) -> TodoListResult:
        cov = COVERAGE_PERSONAL_ORG_DELEGATED
        if (actor != self.principal
                or not self.settings.allows(actor)
                or self.grant_is_current() is not True):
            return TodoListResult("denied", coverage=cov)
        if is_done not in (None, True, False) or not isinstance(self.access_token, str) or not self.access_token.strip():
            return TodoListResult("unavailable", coverage=cov)

        client = DwsMcpClient(self.settings)
        admission = client.check_cli_admission(self.access_token)
        if admission != "allowed":
            return TodoListResult("denied" if admission == "denied" else "unavailable", coverage=cov)
        if self.grant_is_current() is not True:
            return TodoListResult("denied", coverage=cov)

        identity = client.verify_self_identity(actor, self.access_token)
        if identity != "verified":
            return TodoListResult("denied" if identity == "denied" else "unavailable", coverage=cov)

        items = TodoPageResults()
        for page in range(1, MAX_LIST_PAGES + 1):
            if self.grant_is_current() is not True:
                return TodoListResult("denied", coverage=cov)
            arguments: dict = {
                "pageNum": str(page),
                "pageSize": "20",
                "roleTypes": ["executor", "creator"],
            }
            if is_done is not None:
                arguments["todoStatus"] = "true" if is_done else "false"
            call_status, payloads = client.call_tool(
                SERVER_TODO, MCP_TOOL_LIST_ORG, arguments, self.access_token, request_id=page + 1,
            )
            if call_status != "ok" or not payloads:
                return TodoListResult("denied" if call_status == "denied" else "unavailable", coverage=cov)
            if self.grant_is_current() is not True:
                return TodoListResult("denied", coverage=cov)

            todo_page = next(
                (obj for obj in payloads if isinstance(obj.get("todoCards"), list) or "hasMore" in obj),
                None,
            )
            if todo_page is None:
                return TodoListResult("unavailable", coverage=cov)
            cards = todo_page.get("todoCards")
            if cards is None:
                cards = []
            if not isinstance(cards, list):
                return TodoListResult("unavailable", coverage=cov)
            has_more = todo_page.get("hasMore")
            if has_more is not None and type(has_more) is not bool:
                return TodoListResult("unavailable", coverage=cov)

            for card in cards:
                item = _parse_mcp_todo_card(card)
                if item is None:
                    return TodoListResult("unavailable", coverage=cov)
                items.add(item)
            if has_more is not True:
                return items.result(complete=True, coverage=cov)
        return items.result(complete=False, coverage=cov)
