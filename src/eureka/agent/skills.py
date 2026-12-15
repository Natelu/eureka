"""Load repository-owned prompt guidance for supported office tasks."""

from functools import lru_cache
from importlib.resources import files


@lru_cache(maxsize=1)
def group_review_guidance() -> str:
    resource = files("eureka.agent").joinpath("skills", "group-message-review", "SKILL.md")
    return resource.read_text(encoding="utf-8").strip()
