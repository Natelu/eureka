"""Load repository-owned prompt guidance for supported office tasks."""

from functools import lru_cache
from importlib.resources import files


@lru_cache(maxsize=1)
def group_review_guidance() -> str:
    resource = files("eureka.agent").joinpath("skills", "group-message-review", "SKILL.md")
    return resource.read_text(encoding="utf-8").strip()


SKILL_REGISTRY = {
    "messages": "Keep explicit search terms, source and date limits. For history or members, "
                "resolve the named group first. Never substitute chat search for public news "
                "or a knowledge-base document lookup.",
    "docs": "Keep folder and keyword separate. Use a verified document reference for follow-up reads.",
    "contacts": "Do not use directory results to read another person's private data.",
    "write_progress": "Only check progress for an explicit inquiry about a submitted write.",
}


def turn_guidance(domains, *, planning=False, require_plan=False):
    """Only repository-owned guidance can contribute to a model request."""
    parts = [body for key, body in SKILL_REGISTRY.items() if key in domains]
    if planning:
        parts.append(
            "Use plan_task before any business action, including a single read. "
            "Only explicit progress checks can call read_write_progress directly."
            if require_plan else
            "Call a read directly for a single lookup. Use plan_task first for writes or multiple steps."
        )
        parts.append(
            "Enumerate ALL requested outcomes in order, including those after a lookup. "
            'For today’s calendar then unfinished todos use exactly '
            '{"objectives":[{"kind":"calendar_today"},{"kind":"todos_undone"}]}. '
            'Simple reads need ONLY kind. Never add quantity, audience, targets or due_times to reads. '
            'Only kind=calendar accepts dates, always provide BOTH start_date and end_date (YYYY-MM-DD) '
            'for explicit ranges, equal for a single day. calendar_today accepts neither. '
            "Use requires for prerequisite reads only, never for a separately requested result "
            "(groups before history or group_detail, contacts for disambiguation). "
            "For creations give action, audience, exact targets and quantity. For todo creation always "
            "include due_times, one per item, null only if undated. For a displayed message plan only "
            "todo_write and resolve deadlines using its Beijing send time. "
            'Example for checking a date and then creating an undated todo: '
            '{"objectives":[{"kind":"calendar","start_date":"YYYY-MM-DD","end_date":"YYYY-MM-DD"},'
            '{"kind":"todo_write","action":"create","audience":"self","due_times":[null]}]}. '
            "Never expand the requested scope."
        )
    return " ".join(parts)
