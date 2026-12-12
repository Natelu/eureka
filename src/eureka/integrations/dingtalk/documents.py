"""Candidate OpenAPI adapter for delegated search within a single knowledge base."""
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from urllib.parse import quote

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.reply import ORIGIN
from eureka.workplace.retrieval import Evidence, Page, SearchRequest, SearchScope

SEARCH_WORKSPACE_DOCS = "/v1.0/doc/docs"
PAGE_SIZE = 20
READABLE_NODE_ROLES = frozenset({"OWNER", "MANAGER", "EDITOR", "DOWNLOADER", "READER"})


@dataclass(frozen=True)
class WorkspaceDocumentSource:
    """Bind server-resolved operator, workspace and grant before making any request."""

    principal: Principal
    scope: SearchScope
    operator_id: str = field(repr=False)
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool | None] = field(repr=False)
    can_read_document: Callable[[Evidence], bool | None] | None = field(default=None, repr=False)
    allowed_nodes: frozenset[str] | None = field(default=None, repr=False)

    def __post_init__(self):
        if (self.scope.kind != "document"
                or (self.scope.tenant, self.scope.installation) != self.principal.scope[:2]
                or not all(_nonempty(value) for value in (
                    *self.principal.scope, self.scope.container_ref, self.operator_id, self.access_token,
                ))):
            raise ValueError("invalid workspace document authorization")

    def authorized(self, actor: Principal, scope: SearchScope) -> bool | None:
        if (actor, scope) != (self.principal, self.scope):
            return False
        return self.grant_is_current()

    def visible(self, actor: Principal, item: Evidence) -> bool | None:
        allowed = self.authorized(actor, item.scope)
        if allowed is not True:
            return allowed
        if self.allowed_nodes is not None and item.resource_ref not in self.allowed_nodes:
            return False
        if self.can_read_document is not None:
            return self.can_read_document(item)
        return self._read_node_permission(item)

    def _read_node_permission(self, item: Evidence) -> bool | None:
        node_id = item.resource_ref
        if (not _nonempty(node_id) or node_id != node_id.strip() or node_id in (".", "..")
                or len(node_id) > 512 or not node_id.isprintable()):
            return None
        try:
            response = requests.get(
                ORIGIN + "/v2.0/wiki/nodes/" + quote(node_id, safe=""),
                params={"operatorId": self.operator_id, "withPermissionRole": "true"},
                headers={"x-acs-dingtalk-access-token": self.access_token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code not in (200, 403):
                return None
            body = response.json()
        except (requests.RequestException, ValueError):
            return None
        current = self.grant_is_current()
        if current is not True:
            return current
        if not isinstance(body, dict):
            return None
        if response.status_code == 403:
            return False if body.get("code") == "permissionDenied" else None
        node = body.get("node")
        if (not isinstance(node, dict) or node.get("nodeId") != node_id
                or node.get("workspaceId") != self.scope.container_ref):
            return None
        role = node.get("permissionRole")
        if role == "NONE":
            return False
        if isinstance(role, str) and role in READABLE_NODE_ROLES:
            return True
        return None

    def search(self, actor: Principal, request: SearchRequest, cursor: str | None) -> Page:
        allowed = self.authorized(actor, request.scope)
        if allowed is not True:
            return Page(status="denied" if allowed is False else "unavailable")
        if request.dates is not None:
            return Page(status="unsupported")
        if not _nonempty(request.keyword) or (cursor is not None and not _nonempty(cursor)):
            return Page(status="unavailable")
        params = {"keyword": request.keyword, "maxResults": PAGE_SIZE,
                  "operatorId": self.operator_id, "workspaceId": self.scope.container_ref}
        if cursor is not None:
            params["nextToken"] = cursor
        try:
            response = requests.get(
                ORIGIN + SEARCH_WORKSPACE_DOCS, params=params,
                headers={"x-acs-dingtalk-access-token": self.access_token},
                allow_redirects=False, timeout=(3, 8),
            )
            if response.status_code in (401, 403):
                return Page(status="denied")
            if response.status_code == 200:
                page = _document_page(response.json(), request.scope)
                if self.allowed_nodes is None or page.status != "ok":
                    return page
                return replace(page, items=tuple(item for item in page.items if item.resource_ref in self.allowed_nodes))
        except (requests.RequestException, ValueError):
            pass
        return Page(status="unavailable")


def _document_page(body, scope: SearchScope) -> Page:
    if not isinstance(body, dict):
        return Page(status="unavailable")
    documents, has_more, token = body.get("docs"), body.get("hasMore"), body.get("nextToken")
    if not isinstance(documents, list) or type(has_more) is not bool or len(documents) > PAGE_SIZE:
        return Page(status="unavailable")
    if (has_more and not _nonempty(token)) or (not has_more and token not in (None, "")):
        return Page(status="unavailable")

    items = []
    for document in documents:
        item = _document_evidence(document, scope)
        if item is None:
            return Page(status="unavailable")
        items.append(item)
    return Page(tuple(items), cursor=token if has_more else None, complete=not has_more)


def _document_evidence(document, scope: SearchScope) -> Evidence | None:
    if not isinstance(document, dict):
        return None
    node, workspace = document.get("nodeBO"), document.get("workspaceBO")
    if not isinstance(node, dict) or not isinstance(workspace, dict):
        return None
    node_id, title, workspace_id = node.get("nodeId"), node.get("originName"), workspace.get("workspaceId")
    if not all(_nonempty(value) for value in (node_id, title, workspace_id)):
        return None
    return Evidence(replace(scope, container_ref=workspace_id), node_id, title=title)


def _nonempty(value) -> bool:
    return isinstance(value, str) and bool(value.strip())
