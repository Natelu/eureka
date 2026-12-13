"""Load repository-owned prompt guidance for supported office tasks."""

import re
from functools import lru_cache
from importlib.resources import files


def requested_search_source(question: str) -> str | None:
    """Recognize explicit, standalone retrieval requests. Leave compound actions to the planner."""
    text = question.strip().rstrip("？?！!。")
    if not re.search(r"文档|知识库资料|新闻|头条|资讯", text):
        return None
    if re.search(r"创建|安排|预约|提醒|待办|转发|改期|取消|总结|对比|然后|并且", text):
        return None
    if re.search(r"(?:群|聊天|会话).{0,16}(?:分享|发过|发的|发了|提到|讨论|消息|说过)", text):
        return "messages"
    if re.search(r"(?:查|找|搜|有哪些|有什么|看看).*?(?:文档|知识库资料)(?:吗|呢)?$", text):
        return "documents"
    if re.search(r"(?:有哪些|有什么|看看|查|搜|找|最新|今天).*?(?:新闻|头条|资讯)(?:吗|呢)?$", text):
        return "news"
    return None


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
