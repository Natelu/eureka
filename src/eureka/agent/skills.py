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
    "docs": "Keep folder and keyword separate. Use a verified document reference for follow-up reads. "
            "When summarize is available and the user asks to summarize a document, call read_my_doc_content "
            "with summarize=true (and focus if a specific angle is requested) instead of summarizing from memory.",
    "contacts": "Directory details are limited to authorized fields and a verified person reference. "
                "Search/resolve the colleague first when there is no unique reference. "
                "Do not infer reporting relationships from job titles or department names.",
    "write_progress": "Only check progress for an explicit inquiry about a submitted write.",
}


def turn_guidance(domains, *, planning=False, discovery=False):
    """Only repository-owned guidance can contribute to a model request."""
    parts = [body for key, body in SKILL_REGISTRY.items() if key in domains]
    if discovery:
        parts.append("Use tool_search for missing reads (including inbox, groups, contacts, docs), "
                     "explicit progress inquiries or requested changes. Call the loaded tool next. "
                     "Loading is not approval or completion.")
    if planning or discovery:
        parts.append("Check every clause. When a read accepts remaining, list all later requested outcomes, "
                     'e.g. remaining=["todos_undone"] for calendar followed by unfinished todos. '
                     "Use [] only for a standalone lookup.")
    if planning:
        parts.append(
            "When a tool is necessary, choose the simplest admitted business tool; plan_task is optional for complex dependencies. "
            "If planning, include all outcomes in order, including reads already performed. "
            "Read objectives need only kind. Only calendar accepts start_date and end_date as a pair. "
            "Use requires only for prerequisite reads. For creation include audience, exact targets, "
            "quantity and one due_times entry per todo (null only if undated). For calendar add_attendees/remove_attendees "
            "declare exact named targets. Resolve referenced "
            "deadlines from the source message's Beijing timestamp. Never expand scope."
        )
    return " ".join(parts)
