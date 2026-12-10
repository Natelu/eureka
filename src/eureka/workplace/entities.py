"""Resolve searchable entities only after binding them to the requesting employee."""
from dataclasses import dataclass, replace
from typing import Literal, Protocol

from eureka.identity.authorization import Principal
from eureka.workplace.query import QuerySpec, name_key


@dataclass(frozen=True)
class Candidate:
    tenant: str
    installation: str
    kind: Literal["person", "group"]
    ref: str
    label: str
    hint: str = ""


@dataclass(frozen=True)
class Page:
    candidates: tuple[Candidate, ...] = ()
    cursor: str | None = None
    complete: bool = False
    status: Literal["ok", "denied", "unavailable"] = "ok"


@dataclass(frozen=True)
class Resolution:
    status: Literal["resolved", "clarify", "no_match", "partial", "denied", "unavailable"]
    candidates: tuple[Candidate, ...] = ()


class EntitySource(Protocol):
    def search(self, actor: Principal, query: QuerySpec, cursor: str | None) -> Page: ...

    def visible(self, actor: Principal, candidate: Candidate) -> bool | None: ...


def resolve_entities(
    source: EntitySource, actor: Principal, query: QuerySpec, *, page_budget=3, search_name: str | None = None,
):
    """Never resolve a fuzzy match or a unique candidate from an incomplete search."""
    if type(page_budget) is not int or page_budget < 1:
        raise ValueError("a positive page budget is required")
    if not all(isinstance(value, str) and value.strip() for value in actor.scope):
        return Resolution("denied")

    unique = {}
    unknown_visibility = False
    complete = False
    cursor = None
    visited = set()
    source_query = query if search_name is None else replace(query, name=search_name)
    for _ in range(page_budget):
        page = source.search(actor, source_query, cursor)
        if page.status == "denied":
            return Resolution("denied")
        if page.status != "ok":
            if not unique:
                return Resolution("unavailable")
            break
        for candidate in page.candidates:
            if (candidate.tenant, candidate.installation, candidate.kind) != (*actor.scope[:2], query.kind):
                return Resolution("unavailable")
            if not candidate.ref or not name_key(candidate.label):
                return Resolution("unavailable")
            previous = unique.get(candidate.ref)
            if previous is not None and previous != candidate:
                return Resolution("unavailable")
            unique[candidate.ref] = candidate
        if page.complete and page.cursor is None:
            complete = True
            break
        if page.cursor is None or page.cursor in visited:
            break
        visited.add(page.cursor)
        cursor = page.cursor

    needle = name_key(query.name)
    if query.kind == "group":
        needle = needle.replace(" ", "")
    exact = []
    similar = []
    for candidate in unique.values():
        # ACL is checked after all search pages arrive, immediately before returning candidates.
        visible = source.visible(actor, candidate)
        if visible is not True:
            unknown_visibility |= visible is not False
            continue
        label = name_key(candidate.label)
        if query.kind == "group":
            label = label.replace(" ", "")
        if label == needle:
            exact.append(candidate)
        elif needle in label:
            similar.append(candidate)

    if not complete or unknown_visibility:
        return Resolution("partial", (*exact, *similar))
    if len(exact) == 1:
        return Resolution("resolved", tuple(exact))
    if exact or similar:
        return Resolution("clarify", (*exact, *similar))
    return Resolution("no_match")
