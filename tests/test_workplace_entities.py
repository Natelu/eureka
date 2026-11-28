from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest

from eureka.identity.authorization import Principal
from eureka.workplace.entities import Candidate, Page, Resolution, resolve_entities
from eureka.workplace.query import parse_query

A = Principal("tenant", "installation", "requester-a")
B = replace(A, actor="requester-b")


class SearchFixture:
    def __init__(self, pages, visible):
        self.pages = pages
        self.visibility = visible
        self.requests = []

    def search(self, actor, query, cursor):
        self.requests.append((actor, query, cursor))
        return self.pages[cursor]

    def visible(self, actor, candidate):
        return self.visibility.get((actor, candidate.ref))


@pytest.mark.parametrize("kind", ["person", "group"])
def test_duplicate_names_require_choice_across_pages(kind):
    query = parse_query({"kind": kind, "name": "  ＡＩＣＣ  "})
    first = Candidate(*A.scope[:2], kind, "first", "AICC", "合成区别一")
    duplicate = Candidate(*A.scope[:2], kind, "second", "aicc", "合成区别二")
    source = SearchFixture({
        None: Page((first,), cursor="second"),
        "second": Page((first, duplicate), complete=True),
    }, {(A, first.ref): True, (A, duplicate.ref): True, (B, first.ref): False, (B, duplicate.ref): True})
    assert resolve_entities(source, A, query) == Resolution("clarify", (first, duplicate))
    assert resolve_entities(source, B, query) == Resolution("resolved", (duplicate,))
    assert [actor for actor, _, _ in source.requests] == [A, A, B, B]


@pytest.mark.parametrize("wrong", [
    {"tenant": "other", "installation": "installation"},
    {"tenant": "tenant", "installation": "other"},
    {"kind": "person"},
])
def test_wrong_resource_scope_does_not_leak_any_candidate(wrong):
    query = parse_query({"kind": "group", "name": "synthetic group"})
    candidate = Candidate(*A.scope[:2], "group", "first", "synthetic group")
    source = SearchFixture({None: Page((candidate, replace(candidate, **wrong)), complete=True)}, {(A, "first"): True})
    assert resolve_entities(source, A, query) == Resolution("unavailable")


def test_visibility_unknown_results_never_pick_the_only_visible_name():
    query = parse_query({"kind": "person", "name": "测试同名"})
    first = Candidate(*A.scope[:2], "person", "first", "测试同名")
    hidden = replace(first, ref="hidden")
    source = SearchFixture({None: Page((first, hidden), complete=True)}, {(A, first.ref): True})
    assert resolve_entities(source, A, query) == Resolution("partial", (first,))
    assert resolve_entities(source, B, query) == Resolution("partial")
    source.visibility.update({(B, first.ref): False, (B, hidden.ref): False})
    assert resolve_entities(source, B, query) == Resolution("no_match")


def test_no_match_denied_and_partial_coverage_remain_distinct():
    query = parse_query({"kind": "group", "name": "小组"})
    source = SearchFixture({None: Page(status="denied")}, {})
    assert resolve_entities(source, A, query) == Resolution("denied")
    source.pages[None] = Page(complete=True)
    assert resolve_entities(source, A, query) == Resolution("no_match")
    source.pages[None] = Page(complete=False)
    assert resolve_entities(source, A, query) == Resolution("partial")


def test_partial_result_when_page_budget_exhausted_or_cursor_loops():
    query = parse_query({"kind": "person", "name": "测试候选"})
    first = Candidate(*A.scope[:2], "person", "first", "测试候选")
    source = SearchFixture({None: Page((first,), cursor="next"), "next": Page(cursor="next")}, {(A, first.ref): True})
    assert resolve_entities(source, A, query, page_budget=1) == Resolution("partial", (first,))
    assert resolve_entities(source, A, query, page_budget=100) == Resolution("partial", (first,))
    assert len(source.requests) == 3


def test_one_fuzzy_match_still_requires_confirmation():
    query = parse_query({"kind": "group", "name": "测试组"})
    candidate = Candidate(*A.scope[:2], "group", "first", "测试组 2")
    source = SearchFixture({None: Page((candidate,), complete=True)}, {(A, candidate.ref): True})
    assert resolve_entities(source, A, query) == Resolution("clarify", (candidate,))


def test_date_interval_respects_calendar_boundaries_across_dst():
    spec = parse_query({
        "kind": "group", "name": "测试组", "from_date": "2026-03-08", "until_date": "2026-03-09",
    }, default_timezone="America/New_York")
    assert spec.dates.start_utc == datetime(2026, 3, 8, 5, tzinfo=timezone.utc)
    assert spec.dates.end_utc == datetime(2026, 3, 9, 4, tzinfo=timezone.utc)
    assert spec.dates.end_utc - spec.dates.start_utc == timedelta(hours=23)


@pytest.mark.parametrize("args", [
    {"from_date": "2026-11-01"},
    {"from_date": "20261101", "until_date": "2026-11-02"},
    {"from_date": "2026-11-02", "until_date": "2026-11-02"},
    {"from_date": "2026-11-01", "until_date": "2026-11-02", "timezone": "Not/AZone"},
    {"from_date": "2011-12-30", "until_date": "2011-12-31", "timezone": "Pacific/Apia"},
    {"installation": "another"},
    {"actor": "another"},
])
def test_invalid_intervals_and_untrusted_identity_fields(args):
    with pytest.raises(ValueError):
        parse_query({"kind": "group", "name": "测试组", **args}, default_timezone="Asia/Shanghai")
