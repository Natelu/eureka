"""Load repository-owned prompt guidance for supported office tasks."""

from functools import lru_cache
from importlib.resources import files


def is_review_request(question: str) -> bool:
    return "评审" in question and any(term in question for term in ("不同意见", "异议", "反对"))


@lru_cache(maxsize=1)
def group_review_guidance() -> str:
    resource = files("eureka.agent").joinpath("skills", "group-message-review", "SKILL.md")
    return resource.read_text(encoding="utf-8").strip()
