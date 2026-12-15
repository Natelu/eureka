"""Partial meeting fields, separate from executable calendar proposals."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from eureka.tasks.draft_update import draft_function
from eureka.tasks.calendar_request import MAX_ATTENDEES, MAX_REMINDER_MINUTES
from eureka.tools.calendar_tools import quoted_calendar_tool
from eureka.workplace.query import parse_people_names

FUNCTION = "update_meeting_draft"
ZONE = ZoneInfo("Asia/Shanghai")


def meeting_function(invites, *, continuing):
    props = dict(quoted_calendar_tool(meeting_invite_enabled=invites).parameters["properties"])
    for key in ("start_at", "end_at", "start_date", "end_date"):
        del props[key]
    props.update({
        "day": {"type": "string", "description": "Meeting start date YYYY-MM-DD"},
        "end_day": {"type": "string", "description": "Explicit end date YYYY-MM-DD, inclusive for all-day"},
        "start": {"type": "string", "description": "Local start HH:MM"},
        "end": {"type": "string", "description": "Local end HH:MM"},
        "duration_minutes": {"type": "integer", "minimum": 1, "maximum": 1440},
    })
    return draft_function(FUNCTION, props, continuing=continuing)


def validate(fields, invites):
    props = meeting_function(invites, continuing=True)["function"]["parameters"]["properties"]["changes"]["properties"]
    if fields.keys() - props.keys():
        raise ValueError("unexpected meeting field")
    for key, value in fields.items():
        prop = props[key]
        if "enum" in prop and value not in prop["enum"]:
            raise ValueError("invalid meeting audience")
        if prop["type"] == "string" and (not isinstance(value, str) or not value.strip()
                                         or not value.isprintable() or len(value) > 500):
            raise ValueError("invalid meeting text")
        if prop["type"] == "boolean" and type(value) is not bool:
            raise ValueError("invalid meeting flag")
        if key in ("start", "end") and time.fromisoformat(value).strftime("%H:%M") != value:
            raise ValueError("invalid clock")
        if key in ("day", "end_day") and date.fromisoformat(value).isoformat() != value:
            raise ValueError("invalid date")
        if key == "duration_minutes" and (type(value) is not int or not 1 <= value <= 1440):
            raise ValueError("invalid duration")
        if key == "reminder_minutes" and (type(value) is not int or not 0 <= value <= MAX_REMINDER_MINUTES):
            raise ValueError("invalid reminder")
        if key == "attendee_names" and (not isinstance(value, list) or not parse_people_names(value, max_people=MAX_ATTENDEES)):
            raise ValueError("invalid invitees")
    if len(fields.get("summary", "")) > 120:
        raise ValueError("invalid title")
    if fields.get("attendee_scope") == "organizer_only" and fields.get("attendee_names"):
        raise ValueError("conflicting audience")


@dataclass(frozen=True)
class MeetingDraft:
    fields: dict = field(repr=False)
    source_group: str | None = field(repr=False)

    def update(self, patch, invites):
        values = patch.merge(self.fields)
        changes = patch.changes
        if "attendee_scope" in patch.clear and "attendee_names" not in changes:
            values.pop("attendee_names", None)
        if ("attendee_scope" in changes and changes["attendee_scope"] != self.fields.get("attendee_scope")
                and (self.fields.get("attendee_scope") or changes["attendee_scope"] != "named")):
            if "attendee_names" not in changes:
                values.pop("attendee_names", None)
        if "start" in changes or "end" in changes or "duration_minutes" in changes:
            if "is_all_day" not in changes:
                values.pop("is_all_day", None)
        if "duration_minutes" in changes and "end" not in changes:
            values.pop("end", None)
            values.pop("end_day", None)
        if "end" in changes and "duration_minutes" not in changes:
            values.pop("duration_minutes", None)
        if changes.get("is_all_day"):
            for key in ("start", "end", "duration_minutes"):
                if key not in changes:
                    values.pop(key, None)
        validate(values, invites)
        if values.get("is_all_day") and any(k in values for k in ("start", "end", "duration_minutes")):
            raise ValueError("conflicting meeting times")
        if ("end" in values or "end_day" in values) and "duration_minutes" in values:
            raise ValueError("conflicting meeting duration")
        return MeetingDraft(values, self.source_group)

    def prompt(self):
        f = self.fields
        scope = f.get("attendee_scope")
        people = "、".join(f.get("attendee_names", []))
        audience = {"organizer_only": "仅自己", "named": people,
                    "current_group": "原群所有人" + ("、" + people if people else "")}.get(scope)
        missing = []
        lines = ["会议草案（尚未创建）"]

        def show(label, value):
            lines.append(f"• {label}：{value or '待补充'}")
            if not value:
                missing.append(label)

        show("主题", f.get("summary"))
        show("日期", f.get("day"))
        if "end_day" in f:
            show("结束日期", f["end_day"])
        if f.get("is_all_day"):
            show("时间", "全天")
        else:
            show("开始时间", f.get("start"))
            if "duration_minutes" in f:
                show("时长", f"{f['duration_minutes']} 分钟")
            else:
                show("结束时间或时长", f.get("end"))
        show("参会人", audience)
        if people and not scope:
            show("已提及人员", people)
        for key, label in (("location", "地点"), ("description", "备注")):
            if key in f:
                show(label, f[key])
        if "reminder_minutes" in f:
            show("提醒", f"提前 {f['reminder_minutes']} 分钟")
        if f.get("online_meeting"):
            show("线上会议", "钉钉视频会议")
        if not missing:
            return None
        lines.append("请补充" + "、".join(missing) + "。可分次回复、修改或取消。")
        return "\n".join(lines)

    def proposal(self, invites, now):
        f = self.fields
        args = {k: v for k, v in f.items() if k not in ("day", "end_day", "start", "end", "duration_minutes")}
        day = date.fromisoformat(f["day"])
        end_day = date.fromisoformat(f.get("end_day", f["day"]))
        if f.get("is_all_day"):
            if day < now.astimezone(ZONE).date():
                raise ValueError("past meeting")
            args.update(start_date=day.isoformat(), end_date=end_day.isoformat())
        else:
            start = datetime.combine(day, time.fromisoformat(f["start"]), ZONE)
            end = (start + timedelta(minutes=f["duration_minutes"]) if "duration_minutes" in f
                   else datetime.combine(end_day, time.fromisoformat(f["end"]), ZONE))
            if start <= now or end <= start:
                raise ValueError("invalid meeting interval")
            args.update(start_at=start.isoformat(), end_at=end.isoformat())
        return quoted_calendar_tool(meeting_invite_enabled=invites).parse_arguments(args)
