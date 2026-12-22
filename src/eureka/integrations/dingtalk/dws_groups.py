"""Resolve visible internal groups over the employee-scoped DWS IM search tool."""
from collections.abc import Callable
from dataclasses import dataclass, field
import re

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import DwsMcpClient, DwsMcpSettings, SERVER_IM
from eureka.workplace.entities import Candidate, Page, Resolution, resolve_entities
from eureka.workplace.query import QuerySpec

MCP_TOOL_SEARCH_GROUPS = "search_groups"
GROUP_PAGE_SIZE = 20
GROUP_PAGE_BUDGET = 3
MAX_GROUP_NAME = 100
_KEYWORD_BOUNDARY = re.compile(r"\s+|(?<=[A-Za-z0-9])(?=[^\x00-\x7f])|(?<=[^\x00-\x7f])(?=[A-Za-z0-9])")


@dataclass
class DwsGroupMcpSource:
    principal: Principal
    settings: DwsMcpSettings
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    deadline: float | None = field(default=None, repr=False)
    _verified: bool = field(default=False, init=False, repr=False)
    _visible_refs: set[str] = field(default_factory=set, init=False, repr=False)

    def resolve(self, query: QuerySpec) -> Resolution:
        result = resolve_entities(self, self.principal, query, page_budget=GROUP_PAGE_BUDGET)
        if result.status != "no_match":
            return result
        # DWS may return no candidates for a keyword that omits whitespace in the title.
        # Discover candidates by a shorter term, then match the original full name locally.
        parts = _KEYWORD_BOUNDARY.split(query.name)
        if len(parts) == 1:
            return result
        return resolve_entities(
            self, self.principal, query, page_budget=GROUP_PAGE_BUDGET, search_name=max(parts, key=len),
        )

    def search(self, actor: Principal, query: QuerySpec, cursor: str | None) -> Page:
        allowed = self.settings.allows_group_search(actor) or self.settings.allows_group_messages(actor)
        if actor != self.principal or not allowed or not self.grant_is_current():
            return Page(status="denied")
        if query.kind != "group" or query.dates is not None:
            return Page(status="unavailable")

        client = (DwsMcpClient(self.settings, deadline=self.deadline) if self.deadline is not None
                  else DwsMcpClient(self.settings))
        if not self._verified:
            admission = client.check_cli_admission(self.access_token)
            if admission != "allowed":
                return Page(status="denied" if admission == "denied" else "unavailable")
            if not self.grant_is_current():
                return Page(status="denied")
            identity = client.verify_self_identity(actor, self.access_token)
            if identity != "verified":
                return Page(status="denied" if identity == "denied" else "unavailable")
            self._verified = True
        if not self.grant_is_current():
            return Page(status="denied")

        status, payloads = client.call_tool(
            SERVER_IM, MCP_TOOL_SEARCH_GROUPS,
            {"keyword": query.name, "limit": GROUP_PAGE_SIZE, "cursor": cursor or "0", "groupType": "INTERNAL"},
            self.access_token, request_id=2,
        )
        if not self.grant_is_current():
            return Page(status="denied")
        if status != "ok":
            return Page(status="denied" if status == "denied" else "unavailable")

        page = _group_page(actor, payloads, cursor)
        self._visible_refs.update(item.ref for item in page.candidates)
        return page

    def visible(self, actor: Principal, candidate: Candidate) -> bool:
        return actor == self.principal and candidate.ref in self._visible_refs and self.grant_is_current()


def _group_page(actor: Principal, payloads, cursor: str | None) -> Page:
    pages = [part for part in (payloads or ()) if isinstance(part.get("groups"), list)]
    if len(pages) != 1:
        return Page(status="unavailable")
    page = pages[0]
    groups = page["groups"]
    if len(groups) > GROUP_PAGE_SIZE:
        return Page(status="unavailable")

    candidates = []
    scope_unverified = False
    for row in groups:
        if not isinstance(row, dict):
            return Page(status="unavailable")
        corp_id = row.get("corpId")
        if not isinstance(corp_id, str) or not corp_id.strip():
            scope_unverified = True
            continue
        if corp_id != actor.tenant:
            continue
        group_id, title = row.get("openConversationId"), row.get("title")
        if (not isinstance(group_id, str) or not group_id or len(group_id) > 256
                or any(ch.isspace() or not ch.isprintable() for ch in group_id)
                or not isinstance(title, str)):
            return Page(status="unavailable")
        title = " ".join("".join(ch if ch.isprintable() else " " for ch in title).split())
        if not title or len(title) > MAX_GROUP_NAME:
            return Page(status="unavailable")
        count = row.get("memberCount")
        hint = f"{count} 人" if type(count) is int and 0 < count <= 1_000_000 else ""
        candidates.append(Candidate(actor.tenant, actor.installation, "group", group_id, title, hint))

    has_more = page.get("hasMore")
    if has_more is False:
        # The DWS CLI observed a false end signal on a full page.
        return Page(tuple(candidates), complete=len(groups) < GROUP_PAGE_SIZE and not scope_unverified)

    next_cursor = page.get("nextCursor")
    if type(next_cursor) is int and next_cursor > 0:
        next_cursor = str(next_cursor)
    if (not isinstance(next_cursor, str) or not next_cursor.strip()
            or len(next_cursor) > 512 or not next_cursor.isprintable() or next_cursor in {"0", cursor}):
        next_cursor = None
    # An unproven tenant on any page caps this request at partial, even if following pages would look complete.
    return Page(tuple(candidates), None if scope_unverified else next_cursor)
