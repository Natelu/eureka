"""Retrieve scoped evidence from an adapter admitted by the Tool Gateway."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal, Protocol

from eureka.identity.authorization import Principal
from eureka.workplace.query import DateRange

Kind = Literal["message", "document"]
SearchStatus = Literal["ok", "no_match", "denied", "unavailable", "unsupported", "partial"]


@dataclass(frozen=True)
class SearchScope:
    tenant: str
    installation: str
    kind: Kind
    container_ref: str


@dataclass(frozen=True)
class SearchRequest:
    scope: SearchScope
    dates: DateRange | None = None
    keyword: str = field(default="", repr=False)


@dataclass(frozen=True)
class Evidence:
    scope: SearchScope
    resource_ref: str
    occurred_at: datetime | None = None
    title: str = field(default="", repr=False)
    snippet: str = field(default="", repr=False)


@dataclass(frozen=True)
class Page:
    items: tuple[Evidence, ...] = ()
    cursor: str | None = field(default=None, repr=False)
    complete: bool = False
    status: Literal["ok", "denied", "unavailable", "unsupported"] = "ok"


@dataclass(frozen=True)
class SearchResult:
    status: SearchStatus
    items: tuple[Evidence, ...] = field(default=(), repr=False)


class RetrievalSource(Protocol):
    """Translate provider failures and attest current delegated scope and item visibility."""

    def authorized(self, actor: Principal, scope: SearchScope) -> bool | None: ...

    def search(self, actor: Principal, request: SearchRequest, cursor: str | None) -> Page: ...

    def visible(self, actor: Principal, item: Evidence) -> bool | None: ...


def retrieve(source: RetrievalSource, actor: Principal, request: SearchRequest, *, page_budget=3,
             visibility_budget=None):
    """Use server-resolved scope, bound provider paging, and verify before releasing evidence."""
    if type(page_budget) is not int or not 1 <= page_budget <= 10:
        raise ValueError("expected a page budget between 1 and 10")
    if visibility_budget is not None and (type(visibility_budget) is not int or visibility_budget < 1):
        raise ValueError("expected a positive visibility budget")
    scope, dates = request.scope, request.dates
    if (not all(isinstance(value, str) and value.strip() for value in actor.scope)
            or (scope.tenant, scope.installation) != actor.scope[:2]):
        return SearchResult("denied")
    if scope.kind not in ("message", "document") or not scope.container_ref.strip():
        raise ValueError("expected a resolved conversation or workspace")
    if dates is not None and (
        dates.start_utc.utcoffset() != timedelta(0)
        or dates.end_utc.utcoffset() != timedelta(0)
        or dates.start_utc >= dates.end_utc
    ):
        raise ValueError("expected an increasing UTC interval")
    if scope.kind == "message" and dates is None:
        raise ValueError("message retrieval requires a time interval")
    if scope.kind == "document" and not request.keyword.strip():
        raise ValueError("document search requires a keyword")

    authorized = source.authorized(actor, scope)
    if authorized is not True:
        return SearchResult("denied" if authorized is False else "unavailable")

    cursor = None
    visited = set()
    candidates = {}
    complete = False
    for _ in range(page_budget):
        page = source.search(actor, request, cursor)
        if page.status == "denied":
            return SearchResult("denied")
        if page.status != "ok":
            if not candidates:
                return SearchResult("unsupported" if page.status == "unsupported" else "unavailable")
            break
        for item in page.items:
            if item.scope != scope or not item.resource_ref.strip():
                return SearchResult("unavailable")
            if item.resource_ref in candidates and candidates[item.resource_ref] != item:
                return SearchResult("unavailable")
            candidates[item.resource_ref] = item
        if page.complete and page.cursor is None:
            complete = True
            break
        if not page.cursor or page.cursor in visited:
            break
        visited.add(page.cursor)
        cursor = page.cursor

    visible = []
    checked = 0
    for item in candidates.values():
        if dates is not None:
            if item.occurred_at is None or item.occurred_at.utcoffset() is None:
                complete = False
                continue
            if not dates.start_utc <= item.occurred_at < dates.end_utc:
                continue
        if checked == visibility_budget:
            complete = False
            break
        allowed = source.visible(actor, item)
        checked += 1
        if allowed is True:
            visible.append(item)
        elif allowed is not False:
            complete = False

    authorized = source.authorized(actor, scope)
    if authorized is not True:
        return SearchResult("denied" if authorized is False else "unavailable")
    if not complete:
        return SearchResult("partial", tuple(visible))
    return SearchResult("ok" if visible else "no_match", tuple(visible))
