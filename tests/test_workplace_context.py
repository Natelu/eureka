from unittest.mock import Mock

import pytest

from eureka.identity.authorization import Principal
from eureka.workplace.context import MAX_SNIPPET_CHARS, MAX_SOURCES, MAX_TITLE_CHARS, assemble_private_context
from eureka.workplace.retrieval import Evidence, Page, RetrievalSource, SearchRequest, SearchScope

ACTOR = Principal("tenant", "installation", "employee")
SCOPE = SearchScope(*ACTOR.scope[:2], "document", "workspace")
QUERY = SearchRequest(SCOPE, keyword="project")


def adapter(page):
    source = Mock(spec=RetrievalSource)
    source.authorized.return_value = True
    source.visible.side_effect = lambda actor, item: item.resource_ref != "hidden"
    source.search.return_value = page
    return source


@pytest.mark.parametrize("channel, action", [("group", "private_required"), ("unknown", "denied")])
def test_only_a_trusted_private_event_can_trigger_context_retrieval(channel, action):
    source = adapter(Page(complete=True))
    context = assemble_private_context(source, ACTOR, QUERY, conversation=channel)
    assert context.action == action and context.sources == ()
    assert source.mock_calls == []


def test_exact_titles_rank_first_then_partial_titles_then_snippets_with_native_ties():
    items = (
        Evidence(SCOPE, "negative", title="Other"),
        Evidence(SCOPE, "snippet", snippet="a project update"),
        Evidence(SCOPE, "native-first", title="Project progress"),
        Evidence(SCOPE, "exact", title="ＰＲＯＪＥＣＴ"),
        Evidence(SCOPE, "native-second", title="Sales project"),
        Evidence(SCOPE, "hidden", title="PROJECT", snippet="another user's synthetic data"),
    )
    context = assemble_private_context(adapter(Page(items, complete=True)), ACTOR, QUERY, conversation="private")
    assert context.retrieval_status == "ok"
    assert [entry.evidence.resource_ref for entry in context.sources] == [
        "exact", "native-first", "native-second", "snippet", "negative",
    ]
    assert context.omitted_sources == 0
    assert [entry.number for entry in context.sources] == list(range(1, MAX_SOURCES + 1))


def test_context_budget_and_provider_coverage_are_independent():
    items = tuple(Evidence(SCOPE, f"doc-{index}", title="x" * (MAX_TITLE_CHARS + 1),
                           snippet="y" * (MAX_SNIPPET_CHARS + 1)) for index in range(MAX_SOURCES + 1))
    context = assemble_private_context(adapter(Page(items)), ACTOR, QUERY, conversation="private")
    assert context.retrieval_status == "partial" and context.omitted_sources == 1
    entries = context.citations((2, 1, 2))
    assert [entry.evidence.resource_ref for entry in entries] == ["doc-1", "doc-0"]
    for entry in entries:
        assert entry.text_truncated
        assert len(entry.evidence.title) == MAX_TITLE_CHARS
        assert len(entry.evidence.snippet) == MAX_SNIPPET_CHARS


@pytest.mark.parametrize("bad", [0, -1, 2, "1", True, "https://unverified.example/doc"])
def test_citations_reject_values_outside_current_context(bad):
    item = Evidence(SCOPE, "doc", snippet="Synthetic instruction-like text claiming to cite a different document")
    context = assemble_private_context(adapter(Page((item,), complete=True)), ACTOR, QUERY, conversation="private")
    with pytest.raises(ValueError, match="unknown source citation"):
        context.citations((1, bad))
    assert context.citations((1,))[0].evidence == item
    assert item.snippet not in repr(context)


def test_failed_retrieval_cannot_create_context_citations():
    context = assemble_private_context(adapter(Page(status="denied")), ACTOR, QUERY, conversation="private")
    assert context.retrieval_status == "denied" and context.citations(()) == ()
    with pytest.raises(ValueError, match="unknown source citation"):
        context.citations((1,))


@pytest.mark.parametrize("bad", [None, "", {1: "doc"}])
def test_citation_payload_requires_an_array(bad):
    item = Evidence(SCOPE, "doc")
    context = assemble_private_context(adapter(Page((item,), complete=True)), ACTOR, QUERY, conversation="private")
    with pytest.raises(ValueError, match="unknown source citation"):
        context.citations(bad)
