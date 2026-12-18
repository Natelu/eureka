"""Prefer an actionable, verified choice over prose; never authorize a write."""
from dataclasses import replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import re

from eureka.tools.calendar_tools import CALENDAR_MEETING_PROPOSE
from eureka.tools.ask_user_question import ask_user_question
from eureka.tasks.calendar_request import parse_calendar_request
from eureka.workplace.query import name_key


# Only this complete, explicit single-meeting form may bypass further model planning.
# Everything else uses the normal planner, then the verified-choice repair below.
_EXPLICIT_MEETING = re.compile(
    r"\s*(?:请\s*)?在\s*(?:(?P<year>[0-9]{4})\s*年\s*)?"
    r"(?P<month>[0-9]{1,2})\s*月\s*(?P<day>[0-9]{1,2})\s*[日号]\s*"
    r"北京时间\s*(?P<period>上午|下午|晚上)?\s*(?P<hour>[0-9]{1,2})"
    r"(?:\s*[:：]\s*(?P<minute>[0-9]{2})|\s*点(?:\s*(?P<cn_minute>[0-9]{1,2})\s*分)?)"
    r"\s*(?:和|与)\s*(?P<person>[^\r\n，,；;。]{2,40}?)\s*开\s*"
    r"(?P<duration>[0-9]{1,3})\s*分钟\s*(?:的)?\s*(?:会|会议)\s*[，,]\s*"
    r"标题\s*(?:叫|为|是)\s*「(?P<title>[^\r\n「」]{1,80})」\s*[。！!]?\s*"
)
_PERSON_FIELDS = frozenset({
    "attendee", "attendees", "attendee_names", "executor", "executors", "executor_names",
    "person", "people", "contact", "contacts", "contact_name", "sender", "sender_name",
    "selected_people",
})
_PERSON_CHOICE = re.compile(
    r"(?:哪(?:一)?位|哪(?:一)?(?:个|名)(?:同事|员工|人员|人)|哪个部门|请(?:选择|确认)要(?:邀请|查询)谁)"
)


def explicit_meeting_choice(goal, contact_query, now):
    """Return validated calendar arguments only when the user specified every field."""
    if not isinstance(goal, str) or len(goal) > 240:
        return None
    match = _EXPLICIT_MEETING.fullmatch(goal)
    if not match or (contact_query and match["person"].strip() != contact_query.strip()):
        return None
    try:
        hour = int(match["hour"])
        period = match["period"]
        if period:
            if not 1 <= hour <= 12 or (period in ("上午", "晚上") and hour == 12):
                return None
            if period in ("下午", "晚上") and hour < 12:
                hour += 12
        elif match["minute"] is None and hour <= 12:
            return None
        start = now.replace(
            year=int(match["year"] or now.year), month=int(match["month"]), day=int(match["day"]),
            hour=hour, minute=int(match["minute"] or match["cn_minute"] or 0), second=0, microsecond=0,
        )
        duration = int(match["duration"])
        if start <= now or duration < 1:
            return None
        return CALENDAR_MEETING_PROPOSE.parse_arguments({
            "summary": match["title"], "is_all_day": False,
            "start_at": start.isoformat(), "end_at": (start + timedelta(minutes=duration)).isoformat(),
            "attendee_names": [match["person"].strip()],
        })
    except (ValueError, OverflowError):
        return None


def selected_meeting_proposal(pending, reply, memory, received_at):
    """Resume a fully specified single meeting using the original, authenticated input.

    No model-generated known fields are used. The most recent user answer may
    explicitly restate the whole request; do not replay past details over a
    newer partial edit. Bind the parsed name to exactly one verified selection.
    """
    if pending.quote or pending.source_group or pending.interruption or not pending.asked:
        return None
    choices = pending.asked.selection(reply) or []
    if len(choices) != 1 or not choices[0]["ref"] or not choices[0]["ref"].startswith("C"):
        return None
    key = choices[0]["ref"]
    if key not in memory.selected_people or key not in memory.contacts:
        return None
    # The clicked contact comes from the original ACL-checked directory result.
    person_ref, person_name, _ = memory.contacts[key]
    if memory.contact_bindings().get(person_name) != [person_ref]:
        return None
    if pending.history:
        turn = pending.history[-1]
        text, asked_at = turn.get("answer"), turn.get("answered_at")
    else:
        text, asked_at = pending.goal, pending.requested_at
    try:
        at = datetime.fromisoformat(asked_at)
        if at.utcoffset() is None:
            return None
        draft = explicit_meeting_choice(text, None, at.astimezone(ZoneInfo("Asia/Shanghai")))
        if (not draft or name_key(draft.calendar_attendee_names[0]) != name_key(person_name)
                or parse_calendar_request(draft.calendar_request)["start"] <= received_at):
            return None
    except (TypeError, ValueError):
        return None
    return replace(draft, calendar_attendee_names=(person_name,))


def prefer_verified_choice(proposal, contact_choices):
    """Send one native choice first. Other missing details still belong to the original goal."""
    asked = proposal.user_questions
    if not asked:
        return proposal
    for item in asked.questions:
        refs = item["candidate_refs"]
        if (2 <= len(refs) <= 8
                and all(r[:1] in {"C", "D", "G"} and r[1:].isascii() and r[1:].isdigit() for r in refs)):
            if len(asked.questions) == 1:
                return proposal
            return replace(proposal, user_questions=replace(asked, questions=[item]))
        if (contact_choices and not refs and not item["options"]
                and ((item["parameter"] or "").casefold() in _PERSON_FIELDS
                     or item["parameter"] is None and _PERSON_CHOICE.search(item["question"]))):
            converted = ask_user_question(candidates=contact_choices).parse_arguments({
                "questions": [{"question": "通讯录中有多位匹配的同事，请选择要继续的对象。",
                               "candidate_refs": list(contact_choices)}],
            })
            return replace(converted, user_questions=replace(converted.user_questions, known=asked.known))
    return proposal
