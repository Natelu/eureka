"""Scope meeting-card interpretation to typed data, never a calendar write."""
from datetime import date, time
import re

from eureka.tools.proposals import ModelTool, ToolProposal

NAME = re.compile(r"(?:[\u3400-\u9fff·]{2,16}|[A-Za-z][A-Za-z .'-]{1,39})")


def meeting_edit_tool(question=None):
    # Their only room for discretion is interpretation. The model cannot
    # choose the card, identity, existing event, or authorize a write.
    def parse(data):
        allowed = {"date", "clock", "shift_minutes", "duration_minutes", "append_attendees", "summary", "online_meeting"}
        if not isinstance(data, dict):
            raise ValueError("invalid meeting draft delta")
        data = {k: v for k, v in data.items() if v is not None}
        if not data or data.keys() - allowed:
            raise ValueError("invalid meeting draft delta")
        if "date" in data and (not isinstance(data["date"], str) or
                               date.fromisoformat(data["date"]).isoformat() != data["date"]):
            raise ValueError("invalid meeting date")
        if "clock" in data and (not isinstance(data["clock"], str) or
                                 time.fromisoformat(data["clock"]).isoformat(timespec="minutes") != data["clock"] or
                                 len(data["clock"]) != 5):
            raise ValueError("invalid local meeting time")
        for key, low, high in (("shift_minutes", -10080, 10080), ("duration_minutes", 1, 720)):
            if key in data and (type(data[key]) is not int or not low <= data[key] <= high):
                raise ValueError("invalid meeting offset or duration")
        if "append_attendees" in data:
            names = data["append_attendees"]
            if not isinstance(names, list) or not 1 <= len(names) <= 5 or any(
                not isinstance(name, str) or not NAME.fullmatch(name) or (question is not None and name not in question) for name in names
            ):
                raise ValueError("unverified added attendee name")
        if "summary" in data:
            summary = data["summary"]
            if (not isinstance(summary, str) or not 1 <= len(summary.strip()) <= 120
                    or not all(ch.isprintable() for ch in summary.strip())):
                raise ValueError("invalid meeting summary")
            data = {**data, "summary": summary.strip()}
        if "online_meeting" in data and type(data["online_meeting"]) is not bool:
            raise ValueError("invalid online_meeting flag")
        return ToolProposal("calendar.edit_active_attendee_card", calendar_modify=data)

    return ModelTool(
        "edit_active_attendee_card", "calendar.edit_active_attendee_card",
        "Interpret a direct request to change the one currently open pending meeting draft or confirmation card. "
        "Output only fields the user asked to change. shift_minutes is signed relative to the visible "
        "start; clock is absolute HH:MM, date is local YYYY-MM-DD, duration_minutes is the new length in minutes, "
        "append_attendees adds explicitly named colleagues, summary changes title, online_meeting toggles DingTalk video. "
        "Use no tool for another task, hypothetical, status check, cancellation, unclear intention or question about an existing calendar event.",
        {"type": "object", "additionalProperties": False, "properties": {
            "date": {"type": "string", "description": "Absolute local YYYY-MM-DD"},
            "clock": {"type": "string", "description": "Absolute local HH:MM"},
            "shift_minutes": {"type": "integer", "minimum": -10080, "maximum": 10080},
            "duration_minutes": {"type": "integer", "minimum": 1, "maximum": 720},
            "append_attendees": {"type": "array", "minItems": 1, "maxItems": 5, "items": {"type": "string"}},
            "summary": {"type": "string", "description": "New concise single-line title if explicitly requested"},
            "online_meeting": {"type": "boolean", "description": "Set true if explicitly changing to a DingTalk video meeting"},
        }}, strict=False, parse_arguments=parse,
    )


MEETING_DRAFT_EDIT = meeting_edit_tool()
