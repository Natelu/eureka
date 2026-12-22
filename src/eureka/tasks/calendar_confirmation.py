"""Prepare and consume an explicitly enabled private calendar confirmation."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_freebusy import CONFLICT_NOTE_PREFIX, POSSIBLE_CONFLICT_NOTE_PREFIX
from eureka.integrations.dingtalk.calendar_write import (
    ADD_ATTENDEES_TOOL, CALENDAR_TOOLS, DELETE_TOOL, PARTICIPANT_TOOLS, PROVIDER, UPDATE_TOOL, _request_body,
)
from eureka.tasks.calendar_request import COMMAND
from eureka.tasks.confirmation_card import ConfirmationCardSpec, store_confirmation_card_message
from eureka.tasks.leases import _require_owner
from eureka.tasks.private_confirmation import accept_confirmation
from eureka.tasks.write_operations import offer_write

CONFIRM_COMMAND = "/confirm-calendar"
TEMPLATE = "calendar_confirmation_v1"


def prepare_calendar_confirmation(conn, lease, source, plan, credential_ref, cipher, *, preview_context=None):
    """Persist the private confirmation and its outbox intent in the task transaction."""
    actor, _, kind, command = _require_owner(conn, lease)
    if (kind != "private" or command != COMMAND
            or source.principal != Principal(lease.tenant, lease.installation, actor)
            or source.grant_is_current() is not True):
        raise PermissionError("calendar confirmation requires the original private task")
    body = _request_body(source, plan)
    ctx = preview_context if isinstance(preview_context, dict) else {}
    meeting_guard = plan.arguments.get("meeting_guard")

    if plan.tool in PARTICIPANT_TOOLS:
        verb = "添加" if plan.tool == ADD_ATTENDEES_TOOL else "移除"
        guard = plan.arguments["participant_guard"]
        labels = [f"{a['name']}（{a['hint']}）" if a.get("hint") else a["name"] for a in plan.arguments["attendees"]]
        details = ["日历：本人主日历", f"{verb}参会人：{'、'.join(labels)}",
                   f"其他参会人数：{guard['before_count']} → {guard['after_count']}"]
        if ctx.get("original_time_text"):
            details.insert(1, f"会议时间：{ctx['original_time_text']}")
        if ctx.get("original_location"):
            details.append(f"地点：{ctx['original_location']}")
        offer = offer_write(conn, lease, plan, credential_ref, cipher)
        spec = ConfirmationCardSpec(
            task_command=COMMAND, tool=plan.tool, provider=PROVIDER,
            title=f"请确认{verb}参会人", subject=plan.arguments["summary"],
            details=tuple(details),
            notice=f"仅{verb}上述人员，保留其他参会人及原会议内容。钉钉可能通知相关人员。请在 5 分钟内确认。",
            confirm_command=CONFIRM_COMMAND,
        )
        store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)
        return

    if plan.tool == DELETE_TOOL:
        title = ctx.get("original_summary") or "未命名日程"
        if any(not character.isprintable() for character in title):
            raise ValueError("calendar title must be one printable line")
        offer = offer_write(conn, lease, plan, credential_ref, cipher)
        details = ["日历：本人主日历"]
        if ctx.get("original_time_text"):
            details.append(f"原时间：{ctx['original_time_text']}")
        if ctx.get("original_location"):
            details.append(f"地点：{ctx['original_location']}")
        if meeting_guard:
            details.append(f"其他参会人：{meeting_guard['count']} 人")
        spec = ConfirmationCardSpec(
            task_command=COMMAND,
            tool=DELETE_TOOL,
            provider=PROVIDER,
            title="请确认取消日程",
            subject=title,
            details=tuple(details),
            notice=("将取消该会议，钉钉会向参会人发送取消通知。请在 5 分钟内确认。" if meeting_guard
                    else "将从本人主日历取消该单人日程。请在 5 分钟内确认。"),
            confirm_command=CONFIRM_COMMAND,
        )
        store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)
        return

    title = plan.arguments["summary"]
    if any(not character.isprintable() for character in title):
        raise ValueError("calendar title must be one printable line")
    offer = offer_write(conn, lease, plan, credential_ref, cipher)
    is_update = plan.tool == UPDATE_TOOL
    details = ["日历：本人主日历"]
    freebusy_note = ctx.get("freebusy_note")
    plan_attendees = plan.arguments.get("attendees") or []
    attention = None
    if freebusy_note:
        if freebusy_note.startswith(CONFLICT_NOTE_PREFIX):
            attention = "⚠️ 有参会人存在时间冲突" if plan_attendees else "⚠️ 本人在该时段存在时间冲突"
        elif freebusy_note.startswith(POSSIBLE_CONFLICT_NOTE_PREFIX):
            attention = "⚠️ 有参会人可能存在时间冲突" if plan_attendees else "⚠️ 本人在该时段可能存在时间冲突"
        details.insert(0, f"忙闲核验：{freebusy_note}")
    if is_update:
        orig_summary = ctx.get("original_summary")
        if orig_summary and orig_summary != title:
            details.append(f"原标题：{orig_summary}")
            details.append(f"新标题：{title}")
        if ctx.get("original_time_text"):
            details.append(f"原时间：{ctx['original_time_text']}")
    time_prefix = "新" if is_update else ""
    if body["isAllDay"]:
        start_day = date.fromisoformat(body["start"]["date"])
        last_inclusive = date.fromisoformat(body["end"]["date"]) - timedelta(days=1)
        span = start_day.isoformat() if start_day == last_inclusive else f"{start_day.isoformat()} 至 {last_inclusive.isoformat()}"
        details.append(f"{time_prefix}时间：全天（{span}）")
    else:
        details.extend((
            f"{time_prefix}开始：{body['start']['dateTime']}",
            f"{time_prefix}结束：{body['end']['dateTime']}",
            f"时区：{body['start']['timeZone']}",
        ))
    if "location" in body:
        details.append(f"{time_prefix}地点：{body['location']['displayName']}")
    if "description" in body:
        details.append(f"{time_prefix}描述：{body['description']}")
    if "reminders" in body:
        minutes = body["reminders"][0]["minutes"]
        details.append("提醒：开始时提醒（钉钉提醒）" if minutes == 0 else f"提醒：提前 {minutes} 分钟（钉钉提醒）")
    if "onlineMeetingInfo" in body:
        details.append("视频会议：钉钉视频会议")
    if plan_attendees:
        labels = [
            f"{a['name']}（{a['hint']}）" if a.get("hint") else a["name"]
            for a in plan_attendees
        ]
        details.append("参会人：" + "、".join(labels))
    if is_update:
        card_title = "请确认修改日程"
        if meeting_guard:
            details.append(f"其他参会人：{meeting_guard['count']} 人")
            card_notice = "会议将在原日程上改期，保留原参会人。请在 5 分钟内确认。"
        else:
            card_notice = "仅修改本人主日历上的该单人日程。请在 5 分钟内确认。"
    elif plan_attendees:
        card_title = "请确认创建会议日程"
        card_notice = "确认后将在钉钉日历创建会议，并添加上述参会人。请在 5 分钟内确认。"
    else:
        card_title = "请确认创建日程"
        card_notice = "不会邀请其他人。请在 5 分钟内确认。"
    reschedule_draft = None
    if attention and not is_update and not body["isAllDay"]:
        start_raw = body["start"]["dateTime"]
        end_raw = body["end"]["dateTime"]
        start_dt = datetime.fromisoformat(start_raw) if isinstance(start_raw, str) else start_raw
        end_dt = datetime.fromisoformat(end_raw) if isinstance(end_raw, str) else end_raw
        tz_name = body["start"]["timeZone"]
        duration_minutes = max(15, int((end_dt - start_dt).total_seconds() // 60))
        reschedule_draft = {
            "summary": title,
            "date": start_dt.astimezone(ZoneInfo(tz_name)).date().isoformat(),
            "duration_minutes": duration_minutes,
            "time_zone": tz_name,
            "online_meeting": bool(plan.arguments.get("online_meeting")),
            "attendees": [
                {"name": a["name"], **({"hint": a["hint"]} if a.get("hint") else {})}
                for a in plan_attendees
            ],
        }
        for opt in ("location", "description", "reminder_minutes"):
            if plan.arguments.get(opt) is not None:
                reschedule_draft[opt] = plan.arguments[opt]
    spec = ConfirmationCardSpec(
        task_command=COMMAND,
        tool=plan.tool,
        provider=PROVIDER,
        title=card_title,
        subject=title,
        details=tuple(details),
        notice=card_notice,
        confirm_command=CONFIRM_COMMAND,
        attention=attention,
        reschedule_draft=reschedule_draft,
    )
    store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)


def accept_calendar_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(conn, principal, conversation, command, cipher,
                               verb=CONFIRM_COMMAND, task_command=COMMAND, tool=CALENDAR_TOOLS, provider=PROVIDER)
