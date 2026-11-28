"""Build bounded, attributable context for the requesting employee's private chat."""
from dataclasses import dataclass, field
from typing import Literal

from eureka.identity.authorization import Principal
from eureka.workplace.query import name_key
from eureka.workplace.retrieval import Evidence, RetrievalSource, SearchRequest, SearchStatus, retrieve

MAX_SOURCES = 5
MAX_TITLE_CHARS = 160
MAX_SNIPPET_CHARS = 480


@dataclass(frozen=True)
class ContextSource:
    number: int
    evidence: Evidence = field(repr=False)
    text_truncated: bool = False


@dataclass(frozen=True)
class PrivateContext:
    action: Literal["search_completed", "private_required", "denied"]
    retrieval_status: SearchStatus | None = None
    sources: tuple[ContextSource, ...] = field(default=(), repr=False)
    omitted_sources: int = 0

    def citations(self, numbers: tuple[int, ...] | list[int]) -> tuple[ContextSource, ...]:
        """Resolve response-local citation numbers exclusively against this context."""
        if not isinstance(numbers, (tuple, list)) or any(
            type(number) is not int or not 1 <= number <= len(self.sources) for number in numbers
        ):
            raise ValueError("unknown source citation")
        return tuple(self.sources[number - 1] for number in dict.fromkeys(numbers))


def assemble_private_context(
    source: RetrievalSource, actor: Principal, request: SearchRequest, *, conversation: Literal["private", "group"]
) -> PrivateContext:
    """The conversation type comes from the trusted inbound event."""
    if conversation == "group":
        return PrivateContext("private_required")
    if conversation != "private":
        return PrivateContext("denied")

    result = retrieve(source, actor, request)
    keyword = name_key(request.keyword)
    ranked = sorted(result.items, key=lambda item: _relevance(item, keyword), reverse=True)
    selected = tuple(_bound_source(number, item) for number, item in enumerate(ranked[:MAX_SOURCES], start=1))
    return PrivateContext("search_completed", result.status, selected, len(ranked) - len(selected))


def _relevance(item: Evidence, keyword: str) -> int:
    if not keyword:
        return 0
    title = name_key(item.title)
    if keyword == title:
        return 3
    if keyword in title:
        return 2
    return int(keyword in name_key(item.snippet))


def _bound_source(number: int, item: Evidence) -> ContextSource:
    title, snippet = item.title[:MAX_TITLE_CHARS], item.snippet[:MAX_SNIPPET_CHARS]
    bounded = Evidence(item.scope, item.resource_ref, item.occurred_at, title, snippet)
    return ContextSource(number, bounded, title != item.title or snippet != item.snippet)
