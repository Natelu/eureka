"""Load repository-owned prompt guidance for supported office tasks."""

from functools import lru_cache
from importlib.resources import files


def is_review_request(question: str) -> bool:
    return "评审" in question and any(term in question for term in ("不同意见", "异议", "反对"))


def group_summary_kind(question: str) -> str | None:
    if "群" not in question:
        return None
    if is_review_request(question):
        return "review"
    if any(term in question for term in ("总结", "梳理", "概括")) and any(
        term in question for term in ("消息", "讨论", "关于", "聊了")
    ):
        return "discussion"
    return None


@lru_cache(maxsize=1)
def group_review_guidance() -> str:
    resource = files("eureka.agent").joinpath("skills", "group-message-review", "SKILL.md")
    return resource.read_text(encoding="utf-8").strip()
