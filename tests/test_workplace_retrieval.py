from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, call

import pytest

from eureka.identity.authorization import Principal
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import Evidence, Page, RetrievalSource, SearchRequest, SearchScope, retrieve

ACTOR = Principal("org", "dev", "employee-a")
DOCUMENTS = SearchScope("org", "dev", "document", "workspace")
DOCUMENT_QUERY = SearchRequest(DOCUMENTS, keyword="synthetic")
MESSAGE_SCOPE = SearchScope("org", "dev", "message", "conversation")
START = datetime(2026, 11, 1, tzinfo=timezone.utc)
END = START + timedelta(days=1)
MESSAGE_QUERY = SearchRequest(MESSAGE_SCOPE, DateRange(START, END, "UTC"))


def adapter(*pages):
    source = Mock(spec=RetrievalSource)
    source.authorized.return_value = True
    source.visible.return_value = True
    source.search.side_effect = pages
    return source


def test_each_page_and_item_check_use_the_same_employee_and_resolved_scope():
    a_item = Evidence(DOCUMENTS, "doc-a", title="a private synthetic document")
    b_item = Evidence(DOCUMENTS, "doc-b", title="b private synthetic document")
    pages = (Page((a_item,), "p2"), Page((a_item, b_item), complete=True))
    employee_b = replace(ACTOR, actor="employee-b")
    for employee, expected in ((ACTOR, a_item), (employee_b, b_item)):
        source = adapter(*pages)
        source.visible.side_effect = lambda actor, item: actor == employee and item == expected
        result = retrieve(source, employee, DOCUMENT_QUERY)
        assert result.status == "ok" and result.items == (expected,)
        assert source.search.call_args_list == [call(employee, DOCUMENT_QUERY, None),
                                                call(employee, DOCUMENT_QUERY, "p2")]
        assert source.authorized.call_args_list == [call(employee, DOCUMENTS), call(employee, DOCUMENTS)]
        assert source.visible.call_args_list == [call(employee, a_item), call(employee, b_item)]


@pytest.mark.parametrize("grant, status", [(False, "denied"), (None, "unavailable")])
def test_workspace_grant_is_required_before_search(grant, status):
    source = adapter()
    source.authorized.return_value = grant
    assert retrieve(source, ACTOR, DOCUMENT_QUERY).status == status
    source.search.assert_not_called()


def test_other_installation_cannot_be_requested():
    source = adapter()
    request = replace(DOCUMENT_QUERY, scope=replace(DOCUMENTS, installation="other"))
    assert retrieve(source, ACTOR, request).status == "denied"
    source.authorized.assert_not_called()


@pytest.mark.parametrize("scope", [replace(DOCUMENTS, container_ref="elsewhere"),
                                    replace(DOCUMENTS, tenant="other")])
def test_mixed_scope_page_discards_every_candidate(scope):
    source = adapter(Page((Evidence(DOCUMENTS, "a"), Evidence(scope, "b")), complete=True))
    result = retrieve(source, ACTOR, DOCUMENT_QUERY)
    assert result.status == "unavailable" and result.items == ()
    source.visible.assert_not_called()


def test_revocation_during_retrieval_discards_evidence():
    source = adapter(Page((Evidence(DOCUMENTS, "doc"),), complete=True))
    source.authorized.side_effect = (True, False)
    result = retrieve(source, ACTOR, DOCUMENT_QUERY)
    assert result.status == "denied" and not result.items


@pytest.mark.parametrize("page, status", [
    (Page(complete=True), "no_match"),
    (Page(), "partial"),
    (Page(status="denied"), "denied"),
    (Page(status="unavailable"), "unavailable"),
    (Page(status="unsupported"), "unsupported"),
])
def test_empty_success_differs_from_denial_unsupported_and_incomplete(page, status):
    result = retrieve(adapter(page), ACTOR, DOCUMENT_QUERY)
    assert result.status == status and result.items == ()


def test_only_verified_visibility_is_released_and_uncertainty_reduces_coverage():
    candidates = tuple(Evidence(DOCUMENTS, ref) for ref in ("yes", "no", "unknown"))
    source = adapter(Page(candidates, complete=True))
    source.visible.side_effect = (True, False, None)
    result = retrieve(source, ACTOR, DOCUMENT_QUERY)
    assert result.status == "partial" and result.items == candidates[:1]


@pytest.mark.parametrize("continuation", [Page(cursor="repeat"), Page(status="unavailable"), None])
def test_repeat_budget_and_late_failure_return_visible_evidence_with_partial_coverage(continuation):
    item = Evidence(DOCUMENTS, "doc")
    first = Page((item,), "repeat")
    source = adapter(first) if continuation is None else adapter(first, continuation)
    result = retrieve(source, ACTOR, DOCUMENT_QUERY, page_budget=1 if continuation is None else 3)
    assert result.status == "partial" and result.items == (item,)


def test_later_denial_discards_earlier_evidence():
    source = adapter(Page((Evidence(DOCUMENTS, "doc"),), "next"), Page(status="denied"))
    result = retrieve(source, ACTOR, DOCUMENT_QUERY)
    assert result.status == "denied" and result.items == ()


def test_message_time_window_is_half_open_and_missing_time_reduces_coverage():
    candidates = tuple(Evidence(MESSAGE_SCOPE, str(index), instant)
                       for index, instant in enumerate((START - timedelta(seconds=1), START, END, None)))
    source = adapter(Page(candidates, complete=True))
    result = retrieve(source, ACTOR, MESSAGE_QUERY)
    assert result.status == "partial" and result.items == candidates[1:2]
    source.visible.assert_called_once_with(ACTOR, candidates[1])


def test_conflicting_duplicates_are_rejected():
    item = Evidence(DOCUMENTS, "doc", title="first")
    source = adapter(Page((item, replace(item, title="second")), complete=True))
    assert retrieve(source, ACTOR, DOCUMENT_QUERY).status == "unavailable"
    source.visible.assert_not_called()


@pytest.mark.parametrize("query", [replace(MESSAGE_QUERY, dates=None),
                                    replace(MESSAGE_QUERY, dates=DateRange(END, START, "UTC")),
                                    replace(DOCUMENT_QUERY, keyword=" ")])
def test_invalid_queries_are_rejected_before_any_provider_use(query):
    source = adapter()
    with pytest.raises(ValueError):
        retrieve(source, ACTOR, query)
    source.authorized.assert_not_called()
