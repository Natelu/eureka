"""Match a typed proposal against the next unresolved, server-held goal before checkpointing."""

from dataclasses import asdict
from hashlib import sha256
import json

from eureka.integrations.dingtalk.todo import _validate_due_time, parse_todo_request
from eureka.tools.ask_user_question import ASK
from eureka.tools.calendar_tools import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL, CALENDAR_UPDATE_TOOL,
)
from eureka.tools.domain_tools import ENABLE_TOOLS_TOOL
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, CONTACT_SEARCH_TOOL, CONTACT_DETAIL_TOOL, DOC_READ_TOOL, DOC_SEARCH_TOOL,
    GROUP_DETAIL_TOOL, GROUP_MESSAGES_TOOL, GROUP_SEARCH_TOOL, MESSAGE_SEARCH_TOOL, MY_MENTIONS_TOOL,
    TODO_LIST_TOOL, UNREAD_CHATS_TOOL,
)
from eureka.tools.todo_tools import TODO_MANAGE_TOOL, TODO_PROPOSE_TOOL
from eureka.tools.video_meetings import VIDEO_JOIN_ID, VIDEO_LIST_ID
from eureka.workplace.query import name_key


READ_KINDS = {
    CALENDAR_TODAY_TOOL: "calendar", CALENDAR_RANGE_TOOL: "calendar",
    VIDEO_LIST_ID: "calendar", VIDEO_JOIN_ID: "calendar",
    TODO_LIST_TOOL: "todos",
    CONTACT_SEARCH_TOOL: "contacts", CONTACT_DETAIL_TOOL: "contact_details",
    GROUP_SEARCH_TOOL: "groups", GROUP_DETAIL_TOOL: "group_detail",
    GROUP_MESSAGES_TOOL: "messages", MESSAGE_SEARCH_TOOL: "messages", MY_MENTIONS_TOOL: "mentions",
    UNREAD_CHATS_TOOL: "unread", DOC_SEARCH_TOOL: "document_search", DOC_READ_TOOL: "document",
}


def read_identity(action, today):
    """Canonicalize equivalent calendar calls without collapsing distinct ranges or todo filters."""
    if action.tool_id in {CALENDAR_TODAY_TOOL, CALENDAR_RANGE_TOOL}:
        start, end = (today, today) if action.tool_id == CALENDAR_TODAY_TOOL else (action.start_date, action.end_date)
        scope = "calendar_today" if start == end == today else "calendar"
        data = ["calendar", start, end]
    elif action.tool_id == VIDEO_LIST_ID:
        scope = "calendar"
        data = ["video_meetings", action.start_date, action.end_date]
    elif action.tool_id == VIDEO_JOIN_ID:
        scope = "calendar"
        data = ["video_meeting_join", action.video_meeting_position, action.context_ref]
    elif action.tool_id == TODO_LIST_TOOL:
        scope = {True: "todos_done", False: "todos_undone", None: "todos_all"}[action.todo_is_done]
        data = [scope, action.todo_due_after, action.todo_due_before]
        if (action.todo_due, action.todo_priority) != ("any", "any"):
            data.extend((action.todo_due, action.todo_priority))
        if action.todo_display_limit is not None or action.todo_titles_only:
            data.extend((action.todo_display_limit, action.todo_titles_only))
    else:
        scope = None
        data = asdict(action)
        # Disclosure metadata is not part of the business operation or legacy cache key.
        data.pop("remaining_outcomes")
        data.pop("presentation")
        if action.tool_id != CONTACT_DETAIL_TOOL:
            data.pop("contact_detail_fields")
        if action.tool_id != DOC_READ_TOOL:
            data.pop("doc_summarize")
            data.pop("doc_summary_focus")
        data.pop("discovered_tool")
        data.pop("todo_display_limit")
        data.pop("todo_titles_only")
    return sha256(json.dumps(data, sort_keys=True, default=str).encode()).hexdigest(), scope


def _effect(proposal):
    tool = proposal.tool_id
    if tool in READ_KINDS:
        return READ_KINDS[tool], "read"
    if tool == TODO_MANAGE_TOOL:
        return "todo_write", proposal.todo_manage["action"]
    if tool == TODO_PROPOSE_TOOL:
        return "todo_write", "create"
    if tool in (CALENDAR_PROPOSE_TOOL, CALENDAR_BATCH_CREATE_TOOL):
        return "calendar_write", "create"
    if tool in (CALENDAR_UPDATE_TOOL, CALENDAR_CANCEL_TOOL):
        return "calendar_write", proposal.calendar_modify["action"]
    return "other", "other"


def _audience(proposal):
    names = proposal.todo_executor_names or proposal.calendar_attendee_names
    if proposal.calendar_attendee_group_name:
        return "group", (proposal.calendar_attendee_group_name,)
    if proposal.calendar_invite_source_group or proposal.todo_assign_source_group:
        return "group", ()
    if names:
        return ("named_self" if proposal.todo_include_self else "named"), names
    return "self", ()


def next_objective(facts):
    plan = facts.get("goal_plan")
    if not plan:
        return None
    items = goal_items(facts.get("goal_evidence", {}), facts["objectives"], facts.get("read_scopes"))
    return next(((key, plan[key]) for key, item in items.items()
                 if item["step"] is None and key in plan), None)


def prerequisite(kind, expected):
    return (kind in expected.get("requires", ())
            and not (kind == "calendar" and expected["kind"] in ("calendar", "calendar_today"))
            and not (kind == "todos" and expected["kind"].startswith("todos")))


def pending_outcomes(facts):
    """Direct calls can declare unfinished results without specifying an execution plan."""
    items = goal_items(facts.get("goal_evidence", {}), facts.get("objectives", ()), facts.get("read_scopes"))
    return tuple(item["kind"] for item in items.values() if item["step"] is None)


def goal_conflict(proposal, facts, today):
    """Return only a safe mismatch report. The original goal remains in its own data channel."""
    if proposal is None or proposal.tool_id in (ASK, ENABLE_TOOLS_TOOL):
        return None
    if not facts.get("goal_plan"):
        if facts.get("objectives") and proposal.tool_id in READ_KINDS:
            kind = READ_KINDS[proposal.tool_id]
            if kind in ("calendar", "todos"):
                pending = pending_outcomes(facts)
                scopes = [k for k in pending if k.startswith(kind + "_")]
                if scopes and kind not in pending and read_identity(proposal, today)[1] not in scopes:
                    return {"reason": "wrong_todo_filter" if kind == "todos" else "wrong_calendar_scope",
                            "hint": "Match the remaining requested scope.", "expected": scopes}
        return None
    current = next_objective(facts)
    if not current:
        return {"goal": "complete", "reason": "already_satisfied", "hint": "Review the completed goal IDs."}
    key, expected = current
    kind, action = _effect(proposal)
    wanted = expected["kind"]

    def mismatch(reason):
        return {"goal": key, "reason": reason, "actual": {"kind": kind, "action": action},
                "expected": {k: v for k, v in expected.items() if k not in ("targets", "due_times")},
                "hint": "Choose a tool for this goal or its declared prerequisite. Preserve all requested recipients."}

    # Only explicit read prerequisites are allowed out of order. They can never authorize writes.
    if action == "read" and prerequisite(kind, expected):
        return None
    if wanted == "calendar_today":
        if kind != "calendar" or (proposal.tool_id != CALENDAR_TODAY_TOOL and
                                  not (proposal.start_date == proposal.end_date == today)):
            return mismatch("wrong_calendar_scope")
    elif wanted in ("todos_all", "todos_undone", "todos_done"):
        status = {"todos_all": None, "todos_undone": False, "todos_done": True}[wanted]
        if kind != "todos" or proposal.todo_is_done is not status:
            return mismatch("wrong_todo_filter")
    elif kind != wanted:
        return mismatch("wrong_tool")
    if action != expected["action"]:
        return mismatch("wrong_action")
    if kind == "calendar" and "start_date" in expected:
        start, end = ((today, today) if proposal.tool_id == CALENDAR_TODAY_TOOL
                      else (proposal.start_date, proposal.end_date))
        if (str(start), str(end)) != (expected["start_date"], expected["end_date"]):
            return mismatch("wrong_date_range")
    if action in {"add_attendees", "remove_attendees"}:
        if {name_key(n) for n in proposal.calendar_attendee_names} != {
            name_key(n) for n in expected.get("targets", ())
        }:
            return mismatch("wrong_recipients")
    if action == "create":
        audience, names = _audience(proposal)
        if expected["audience"] != audience:
            return mismatch("wrong_audience")
        if {name_key(n) for n in names} != {name_key(n) for n in expected.get("targets", ())}:
            return mismatch("wrong_recipients")
        count = len(proposal.todo_batch_create or proposal.calendar_batch_create or ()) or 1
        if count != expected["quantity"]:
            return mismatch("wrong_quantity")
        if "due_times" in expected:
            planned = [_validate_due_time(v) if v is not None else None for v in expected["due_times"]]
            if proposal.previous_message is not None:
                actual = [proposal.previous_message_due_time]
            else:
                actual = [parse_todo_request(req).get("due_time")
                          for req in proposal.todo_batch_create or (proposal.todo_subject,)]
            if planned != actual:
                return {**mismatch("wrong_due_time"),
                        "hint": "Match each due_time to goal_plan.due_times in order. Use the source message date."}
    return None


def goal_items(evidence, objectives=(), scopes=None):
    """Assign stable objective IDs independently of model phrasing or the current turn."""
    # A prerequisite (e.g. checking availability before a write) cannot satisfy a later read.
    available = {s: kind for s, kind in evidence.items() if (scopes or {}).get(s) != "prerequisite"}
    items = {}
    for pos, kind in enumerate(objectives, 1):
        step = next((s for s, actual in available.items()
                     if kind in (actual, (scopes or {}).get(s))), None)
        items[f"O{pos}"] = {"kind": kind, "step": step}
        if step is not None:
            del available[step]
    for step, kind in available.items():
        if step.startswith("-") or not objectives:
            key = "W" + step[1:] if step.startswith("-") else "R" + step
            items[key] = {"kind": kind, "step": step}
    return items
