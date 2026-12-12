"""Delegated document search and pre-send visibility recheck."""
from dataclasses import dataclass, field
from time import monotonic

from psycopg.pq import TransactionStatus

from eureka.identity.admission import actor_admitted
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.dws_mcp import DwsMcpClient, SERVER_DOCUMENT
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, resolve_employee_union_id
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.retrieval import SearchRequest, SearchResult, SearchScope, retrieve


@dataclass(frozen=True)
class DocumentContent:
    status: str
    markdown: str = field(default="", repr=False)


def read_document_content(conn, oauth, principal, item, *, pilot, dws_mcp, expected_ref, deadline):
    scope = SearchScope(*principal.scope[:2], "document", pilot.workspace)
    if (item.scope != scope or expected_ref is None or not actor_admitted(principal.actor, pilot.actor)
            or principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or (getattr(pilot, "allowed_nodes", None) is not None and item.resource_ref not in pilot.allowed_nodes)
            or dws_mcp is None or not dws_mcp.allows(principal) or not dws_mcp.document_url):
        return DocumentContent("denied")
    if monotonic() >= deadline:
        return DocumentContent("unavailable")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return DocumentContent("denied")
    except AuthorizationUnavailable:
        return DocumentContent("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    if not recheck_document_reply(conn, oauth, principal, scope, ref, (item,)):
        return DocumentContent("unavailable" if current() else "denied")
    client = DwsMcpClient(dws_mcp, deadline=deadline)
    admission = client.check_cli_admission(token)
    if admission == "denied" or not current():
        return DocumentContent("denied")
    if admission != "allowed":
        return DocumentContent("unavailable")
    identity = client.verify_self_identity(principal, token)
    if identity == "denied" or not current():
        return DocumentContent("denied")
    if identity != "verified":
        return DocumentContent("unavailable")
    status, payloads = client.call_tool(
        SERVER_DOCUMENT, "get_document_content", {"nodeId": item.resource_ref, "format": "markdown"},
        token, request_id=2,
    )
    if not current() or status == "denied":
        return DocumentContent("denied")
    if status != "ok" or not payloads:
        return DocumentContent("unavailable")
    bodies = [payload for payload in payloads if "markdown" in payload]
    if len(bodies) != 1:
        return DocumentContent("unavailable")
    body, = bodies
    if not isinstance(body["markdown"], str) or any(
        payload.get("nodeId", item.resource_ref) != item.resource_ref
        or payload.get("workspaceId", scope.container_ref) != scope.container_ref
        for payload in payloads
    ):
        return DocumentContent("unavailable")
    incomplete = any(payload.get("hasMore") is True or payload.get("complete") is False for payload in payloads)
    status = "partial" if incomplete else "ok"
    return DocumentContent(status, body["markdown"])


def search_document_pilot(conn, oauth, principal, keyword, *, admitted, pilot_actor, workspace,
                          expected_ref, allowed_nodes=None):
    """Search a workspace selected by trusted pilot configuration using only the employee's grant."""
    if (admitted is not True or expected_ref is None
            or principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return SearchResult("denied")
    if (not isinstance(workspace, str) or not workspace.strip() or workspace.strip() != workspace
            or not isinstance(keyword, str) or not keyword.strip()
            or not keyword.isprintable() or len(keyword.encode()) > 256):
        raise ValueError("invalid document pilot scope or keyword")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("document pilot requires its own transactions")
    resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if ref != expected_ref:
            return SearchResult("denied")
        operator = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return SearchResult("denied")
    except AuthorizationUnavailable:
        return SearchResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    scope = SearchScope(*principal.scope[:2], "document", workspace)
    source = WorkspaceDocumentSource(principal, scope, operator, token, current, allowed_nodes=allowed_nodes)
    return retrieve(source, principal, SearchRequest(scope, keyword=keyword.strip()), page_budget=1, visibility_budget=4)


def recheck_document_reply(conn, oauth, principal, scope, expected_ref, items):
    """Verify node visibility again using the original employee's current grant."""
    if oauth is None or expected_ref is None or not 1 <= len(items) <= 4:
        return ()
    resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if ref != expected_ref:
            return ()
        operator = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
    except (PermissionError, AuthorizationUnavailable):
        return ()

    def current():
        return oauth.cipher.credential_is_current(conn, principal, ref)

    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    visible = tuple(item for item in items if source.visible(principal, item) is True)
    return visible if current() else ()
