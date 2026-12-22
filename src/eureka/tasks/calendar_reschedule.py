"""Conflict-reschedule workflow: compute all-free slots and rebuild proposals cleanly."""
from dataclasses import replace
from datetime import date, datetime, timedelta
import json
from zoneinfo import ZoneInfo

from eureka.agent.loop_memory import LoopMemory
from eureka.agent.planner import PastMeetingTimeError
from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
from eureka.tasks.calendar_read_reply import PRIVATE_NOTICE
from eureka.tasks.calendar_request import serialize_calendar_request
from eureka.tasks.confirmation_card import RESCHEDULE_EVENT_PREFIX, RESCHEDULE_PAYLOAD_PREFIX
from eureka.tasks.pending_question import PendingQuestion
from eureka.tools.ask_user_question import UserQuestions
from eureka.tools.calendar_tools import CALENDAR_PROPOSE_TOOL, _parse_calendar_datetime
from eureka.tools.gateway_meeting import query_reschedule_free_slots
from eureka.tools.proposals import ToolProposal


def is_reschedule_event(event_key: str | None) -> bool:
    return isinstance(event_key, str) and event_key.startswith(RESCHEDULE_EVENT_PREFIX)


def _format_goal_text(draft: dict) -> str:
    parts = [f"创建日程「{draft['summary']}」", f"时长 {draft['duration_minutes']} 分钟"]
    if draft.get("online_meeting"):
        parts.append("钉钉视频会议")
    if draft.get("location"):
        parts.append(f"地点：{draft['location']}")
    if draft.get("description"):
        parts.append(f"说明：{draft['description']}")
    if draft.get("reminder_minutes") is not None:
        parts.append(f"提前 {draft['reminder_minutes']} 分钟提醒")
    attendees = draft.get("attendees") or []
    names = [a["name"] for a in attendees if isinstance(a, dict) and a.get("name")]
    if names:
        parts.append("参会人：" + "、".join(names))
    return "，".join(parts)


def build_reschedule_question(
    conn, lease, execution, question: str, *, oauth, dws_mcp, caps,
) -> tuple[OfficeNoticeOutcome, None]:
    """Handle a trusted `reschedule:<op_id>` click by computing conflict-free slots and opening a form card."""
    if not question.startswith(RESCHEDULE_PAYLOAD_PREFIX) or not caps.calendar_write_enabled:
        return OfficeNoticeOutcome(
            "该换时间请求已失效，请重新描述会议时间和标题。", execution.credential_ref,
            ok=False, template=PRIVATE_NOTICE,
        ), None
    try:
        draft = json.loads(question.removeprefix(RESCHEDULE_PAYLOAD_PREFIX))
        summary = str(draft["summary"]).strip()
        target_date = date.fromisoformat(str(draft["date"]))
        duration_minutes = int(draft["duration_minutes"])
        tz_name = str(draft.get("time_zone") or "Asia/Shanghai")
        attendees = draft.get("attendees") or []
        if not summary or not 15 <= duration_minutes <= 480 or not isinstance(attendees, list):
            raise ValueError("invalid reschedule draft")
    except (ValueError, KeyError, TypeError):
        return OfficeNoticeOutcome(
            "无法解析原日程草稿，请重新发送会议时间与主题。", execution.credential_ref,
            ok=False, template=PRIVATE_NOTICE,
        ), None

    attendee_entries = [
        {"name": a["name"].strip(), **({"hint": a["hint"].strip()} if isinstance(a.get("hint"), str) and a["hint"].strip() else {})}
        for a in attendees
        if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()
    ]
    attendee_names = tuple(a["name"] for a in attendee_entries)
    attendee_hints = {a["name"]: a["hint"] for a in attendee_entries if a.get("hint")}
    solo = not attendee_names
    slots, resolved_staff, verified = query_reschedule_free_slots(
        conn, oauth, execution.principal,
        target_date=target_date,
        duration_minutes=duration_minutes,
        now_local=execution.received_at,
        attendee_names=attendee_names,
        attendee_hints=attendee_hints,
        dws_mcp=dws_mcp,
        time_zone=tz_name,
        max_slots=5,
    )
    option_labels = [slot.label(time_zone=tz_name, solo=solo) for slot in slots]
    candidate_refs = [f"T{i}" for i in range(1, len(slots) + 1)]

    known = [
        {"label": "主题", "value": summary},
        {"label": "时长", "value": f"{duration_minutes} 分钟"},
    ]
    if draft.get("online_meeting"):
        known.append({"label": "会议形式", "value": "钉钉视频会议"})
    if attendee_names:
        known.append({"label": "参会人", "value": "、".join(attendee_names)})

    question_label = (
        "空闲时段（勾选一项）" if option_labels
        else "近两天工作时段均已排满，请直接输入其他时间"
    )
    asked = UserQuestions(
        known=known,
        questions=[{
            "question": question_label,
            "parameter": "reschedule_time",
            "multi_select": False,
            "options": option_labels,
            "candidate_refs": candidate_refs,
        }],
    )
    memory = LoopMemory.restore(None, caps)
    for item in resolved_staff:
        ref = memory.next_ref("C")
        memory.contacts[ref] = [item["staff_id"], item["name"], item.get("hint", "")]
        memory.selected_people.append(ref)
    memory.facts["reschedule_draft"] = {
        "summary": summary,
        "duration_minutes": duration_minutes,
        "time_zone": tz_name,
        "online_meeting": bool(draft.get("online_meeting")),
        "attendees": attendee_entries,
        **{k: draft[k] for k in ("location", "description", "reminder_minutes") if draft.get(k) is not None},
        "slots": [{"start": s.start.isoformat(timespec="seconds"), "end": s.end.isoformat(timespec="seconds")} for s in slots],
    }

    goal_text = _format_goal_text(draft)
    pending = replace(
        PendingQuestion.start(goal_text, execution.received_at, lease.task_id, asked, business_tool="agent"),
        loop_state=memory.snapshot(),
    )
    if option_labels:
        fallback_lines = [
            f"已为「{summary}」筛选出以下空闲时段（已自动排除忙碌时间）：",
            *[f"{chr(65 + i)}. {label}" for i, label in enumerate(option_labels)],
            "回复选项字母（如 A），或直接回复新的日期和时间（如「后天上午10点」）；回复「取消」结束。",
        ]
    else:
        status_note = "近两天工作时段（09:00–19:00）均已有安排" if verified else "暂未查到可用空闲时段"
        fallback_lines = [
            f"「{summary}」{status_note}。",
            "请直接回复你希望改到的日期和时间（如「后天上午10点」），回复「取消」结束。",
        ]
    return OfficeNoticeOutcome(
        "\n".join(fallback_lines),
        execution.credential_ref,
        ok=True,
        template=PRIVATE_NOTICE,
        pending_question=pending,
    ), None


def selected_reschedule_proposal(
    previous: PendingQuestion, reply: str, memory: LoopMemory, *, now: datetime | None = None,
) -> ToolProposal | None:
    """Deterministically build a calendar proposal from a chosen free slot or DATETIME picker value."""
    draft = memory.facts.get("reschedule_draft") if isinstance(memory.facts, dict) else None
    if not isinstance(draft, dict) or not previous.asked:
        return None
    tz_name = draft.get("time_zone") or "Asia/Shanghai"
    start_iso = end_iso = None
    slots = draft.get("slots")
    choices = previous.asked.selection(reply)
    if choices and len(choices) == 1 and isinstance(slots, list):
        ref = choices[0].get("ref")
        if isinstance(ref, str) and ref.startswith("T") and ref[1:].isdigit():
            idx = int(ref[1:]) - 1
            if 0 <= idx < len(slots):
                start_iso = slots[idx]["start"]
                end_iso = slots[idx]["end"]
    if start_iso is None and isinstance(reply, str) and reply.strip():
        try:
            picked_start = _parse_calendar_datetime(reply.strip(), field_name="start_at")
        except ValueError:
            picked_start = None
        if picked_start is not None:
            if now is not None and picked_start <= now.astimezone(ZoneInfo(tz_name)):
                raise PastMeetingTimeError("selected reschedule time is in the past")
            duration = max(15, int(draft.get("duration_minutes") or 30))
            picked_end = picked_start + timedelta(minutes=duration)
            start_iso = picked_start.isoformat(timespec="seconds")
            end_iso = picked_end.isoformat(timespec="seconds")
    if start_iso is None or end_iso is None:
        return None
    payload: dict = {
        "summary": draft["summary"],
        "is_all_day": False,
        "start": start_iso,
        "end": end_iso,
        "time_zone": tz_name,
    }
    if draft.get("online_meeting"):
        payload["online_meeting"] = True
    for opt in ("location", "description", "reminder_minutes"):
        if draft.get(opt) is not None:
            payload[opt] = draft[opt]
    try:
        serialized = serialize_calendar_request(payload)
    except ValueError:
        return None
    attendees = tuple(
        a["name"] for a in (draft.get("attendees") or [])
        if isinstance(a, dict) and isinstance(a.get("name"), str) and a["name"].strip()
    )
    return ToolProposal(
        CALENDAR_PROPOSE_TOOL,
        calendar_request=serialized,
        calendar_attendee_names=attendees,
    )
