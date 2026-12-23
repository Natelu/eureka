"""Explicit edits to an already-sent meeting attendee draft, never calendar writes."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, time
import hashlib
import json
import logging
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from eureka.agent.planner import PlanningFailed
from eureka.agent.runtime import DecisionContext
from eureka.integrations.dingtalk.calendar_write import CREATE_TOOL
from eureka.tasks import memory_clear
from eureka.tasks.agent_outcomes import BatchHandoff, OfficeNoticeOutcome, WriteHandoff
from eureka.tasks.agent_runtime import require_tool_dispatch
from eureka.tasks.batch_selection import pending_meeting_selections
from eureka.tasks.calendar_confirmation import TEMPLATE as CALENDAR_CONFIRMATION_TEMPLATE
from eureka.tasks.calendar_read_reply import PRIVATE_NOTICE
from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tasks.leases import _lock_active_installation, _require_owner
from eureka.tasks.write_operations import WritePlan, _grant_current
from eureka.tools.meeting_edits import NAME, meeting_edit_tool
from eureka.tools.gateway_meeting import (
    resolve_meeting_proposal, resolve_solo_calendar_proposal, revise_meeting_draft_request,
)


PREFIX = re.compile(r"^(?:请|帮我)?(?:把)?(?:会议选人草稿|选人草稿|选人卡|待选人会议)\s*")
SHIFTS = re.compile(r"(顺延|推迟|提前)\s*(\d{1,4})\s*分钟")
DURATION = re.compile(r"(?:会议)?时长(?:改为|改成|设为)\s*(\d{1,3})\s*分钟")
CLOCK = re.compile(r"(?:开始时间|时间)?(?:改为|改成|设为)\s*(?:(\d{4}-\d{2}-\d{2})\s+)?([01]?\d|2[0-3])[:：]([0-5]\d)")
CN_CLOCK = re.compile(r"(?:开始时间|时间)?(?:改为|改成|设为)\s*(上午|下午|晚上)?\s*(\d{1,2})\s*点(?:\s*(\d{1,2})\s*分?)?")
APPEND = re.compile(r"(?:再加上|再加|加上|追加|添加|增加)\s*(?:参会人\s*[:：]?\s*)?(.{1,100})")


@dataclass(frozen=True)
class DraftEdit:
    names: tuple[str, ...] = field(default=(), repr=False)
    date: date | None = None
    clock: time | None = None
    shift: int | None = None
    duration: int | None = None
    summary: str | None = None
    online_meeting: bool | None = None


def parse_draft_edit(question):
    """Reserve only explicit draft requests; a bare time/person must not hijack other goals."""
    prefix = PREFIX.match(question.strip())
    if prefix is None:
        return None
    body = prefix.string[prefix.end():].strip(" \t。！!")
    if match := SHIFTS.fullmatch(body):
        return DraftEdit(shift=(-1 if match[1] == "提前" else 1) * int(match[2]))
    if match := DURATION.fullmatch(body):
        return DraftEdit(duration=int(match[1]))
    if match := CLOCK.fullmatch(body):
        return DraftEdit(date=date.fromisoformat(match[1]) if match[1] else None,
                         clock=time(int(match[2]), int(match[3])))
    if match := CN_CLOCK.fullmatch(body):
        hour = int(match[2])
        if match[1] and not 1 <= hour <= 12:
            raise ValueError("ambiguous hour")
        if match[1] in ("下午", "晚上") and hour < 12:
            hour += 12
        if match[1] == "上午" and hour == 12:
            raise ValueError("ambiguous hour")
        return DraftEdit(clock=time(hour, int(match[3] or 0)))
    if match := APPEND.fullmatch(body):
        names = tuple(dict.fromkeys(name.strip() for name in re.split(r"[、，,]", match[1])))
        if 1 <= len(names) <= 5 and all(NAME.fullmatch(name) for name in names):
            return DraftEdit(names=names)
    raise ValueError("unsupported meeting draft edit")


# Exact arithmetic for common relative phrases; free-form edits use the
# narrow semantic tool below, not a required wake word or command prefix.
_RELATIVE = re.compile(
    r"(?:把)?(?:会议|这场会|日期|时间|开始时间)?\s*"
    r"(提前|提早|提起|顺延|推迟|延后|往后挪|往前挪)\s*"
    r"([0-9]{1,4}|一|二|两|三|半)\s*(个?小时|分钟|天|日|h|min|hr|m)",
    re.I,
)
_EDIT_CUE = re.compile(
    r"提前|提早|顺延|推迟|延后|推后|往[前后]挪|改[到为成]|换[到成]|挪到|改一下|"
    r"时长|再加|加上|添[上加]|延长|缩短|额外邀请|再邀请|邀请|拉上|拉一下|加一下|视频会议|线上会议|标题|主题|"
    r"move|postpone|reschedule|push back|bring forward", re.I,
)
_NOT_A_DRAFT_EDIT = re.compile(
    r"^(?:如果|假如|假设|不要|别|不能|不想|不用|取消|/)|"
    r"是否已经|是不是已经|什么是|怎么操作|怎么修改|查询|查一下|看看|昨天|已创建|已发的日程"
)
DRAFT_NOT_EDIT = object()

def parse_relative_edit(question):
    """Resolve explicit multi-clause offsets, preserving duration and attendees."""
    words = {"一": 1, "二": 2, "两": 2, "三": 3, "半": 0.5}
    text = question.strip().rstrip("。！!").strip()
    text = re.sub(r"^(?:请|麻烦|帮我)(?:把)?\s*", "", text, count=1).removesuffix("吧").strip()
    clauses = re.split(r"[,，、；;]\s*再?|再(?=(?:提前|顺延|推迟|延后))", text)
    total = 0
    if not 1 <= len(clauses) <= 3:
        return None
    for clause in clauses:
        match = _RELATIVE.fullmatch(clause.strip())
        if not match:
            return None
        sign, amount, unit = match.groups()
        number = words[amount] if amount in words else int(amount)
        factor = 1440 if unit in {"天", "日"} else 60 if unit.lower() in {"小时", "个小时", "h", "hr"} else 1
        delta = number * factor
        if (amount == "半" and factor == 1440) or int(delta) != delta:
            return None
        total += (-1 if sign in {"提前", "提早", "提起", "往前挪"} else 1) * int(delta)
    return DraftEdit(shift=total)


def _interpret_edit(planner, checkpoint, question, raw, now):
    req = parse_calendar_request(raw)
    observations = {
        "start": req["start"].isoformat(), "end": req["end"].isoformat(),
        "time_zone": req.get("time_zone", "Asia/Shanghai"),
        "now": now.isoformat(), "meeting_title": req["summary"],
    }
    proposal = planner.select_read_tool(
        DecisionContext(question, observations), [meeting_edit_tool(question)], checkpoint=checkpoint,
        phase="meeting_draft_edit", require_exact_tool=False,
        guidance="This is a scoped draft interpretation, not a write. Only emit a delta for a definite edit "
                 "of the currently open meeting. For relative day and hour changes together return the net "
                 "minute shift. Do not infer changes from questions, quoted text, or unrelated requests.",
    )
    if proposal is None:
        return None
    data = proposal.calendar_modify
    return DraftEdit(
        names=tuple(dict.fromkeys(data.get("append_attendees", ()))),
        date=date.fromisoformat(data["date"]) if "date" in data else None,
        clock=time.fromisoformat(data["clock"]) if "clock" in data else None,
        shift=data.get("shift_minutes"), duration=data.get("duration_minutes"),
        summary=data.get("summary"), online_meeting=data.get("online_meeting"),
    )


def _plan_to_calendar_request(plan_args: dict) -> str | None:
    if plan_args.get("is_all_day") or not plan_args.get("summary"):
        return None
    start, end = plan_args.get("start"), plan_args.get("end")
    tz = plan_args.get("time_zone") or "Asia/Shanghai"
    if not isinstance(start, str) or not isinstance(end, str):
        return None
    try:
        zone = ZoneInfo(tz)
        start_dt = datetime.fromisoformat(start).astimezone(zone)
        end_dt = datetime.fromisoformat(end).astimezone(zone)
    except (ValueError, ZoneInfoNotFoundError, TypeError):
        return None
    payload = {
        "summary": plan_args["summary"],
        "is_all_day": False,
        "start": start_dt.isoformat(timespec="seconds"),
        "end": end_dt.isoformat(timespec="seconds"),
        "time_zone": zone.key,
    }
    for opt in ("description", "location", "reminder_minutes", "online_meeting"):
        if plan_args.get(opt) not in (None, False):
            payload[opt] = plan_args[opt]
    try:
        return serialize_calendar_request(payload)
    except ValueError:
        return None


def _apply_extra_draft_fields(request_json: str, edit: DraftEdit) -> str:
    if edit.summary is None and edit.online_meeting is None:
        return request_json
    req = parse_calendar_request(request_json)
    payload: dict = {
        "summary": edit.summary if edit.summary is not None else req["summary"],
        "is_all_day": bool(req.get("is_all_day", False)),
    }
    if payload["is_all_day"]:
        payload["start_date"] = req["start"].isoformat()
        payload["end_date"] = req["end"].isoformat()
    else:
        payload["start"] = req["start"].isoformat(timespec="seconds")
        payload["end"] = req["end"].isoformat(timespec="seconds")
        payload["time_zone"] = req.get("time_zone") or "Asia/Shanghai"
    for opt in ("description", "location", "reminder_minutes"):
        if req.get(opt) is not None:
            payload[opt] = req[opt]
    online = edit.online_meeting if edit.online_meeting is not None else bool(req.get("online_meeting"))
    if online:
        payload["online_meeting"] = True
    return serialize_calendar_request(payload)


def pending_calendar_confirmation(conn, lease, execution, pilot_cipher):
    """Find at most one active WAITING calendar.create confirmation card in this private chat."""
    principal = execution.principal
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if principal.scope != (*lease.key[:2], actor) or (kind, command) != ("private", "model_query"):
            raise PermissionError("calendar draft edit requires the requester")
        if not _grant_current(conn, principal, execution.credential_ref):
            return None
        rows = conn.execute(f"""
            SELECT w.operation_id, w.task_id, w.plan_hash, p.ciphertext, o.process_query_key
            FROM write_operations w
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN eureka_secrets.write_plans p USING (operation_id)
            JOIN event_inbox origin USING (tenant_id, installation_id, event_key)
            JOIN reply_outbox o ON (o.tenant_id, o.installation_id, o.task_id)
                                 = (w.tenant_id, w.installation_id, w.task_id)
            WHERE (w.tenant_id, w.installation_id, w.actor_ref, w.conversation_ref, w.credential_ref)
                  = (%s, %s, %s, %s, %s)
              AND w.status = 'WAITING' AND t.status = 'WAITING_CONFIRMATION'
              AND w.expires_at > clock_timestamp() AND p.expires_at > clock_timestamp()
              AND {memory_clear.after_latest_clear("origin")}
              AND o.destination_ref = w.actor_ref AND o.template = %s
              AND o.delivery_status IN ('ACCEPTED', 'DELIVERED')
              AND o.accepted_at <= %s
            ORDER BY w.expires_at DESC LIMIT 2
        """, (*principal.scope, conversation, execution.credential_ref,
              CALENDAR_CONFIRMATION_TEMPLATE, execution.received_at)).fetchall()
        if len(rows) != 1:
            return None
        operation_id, task_id, plan_hash, ciphertext, process_query_key = rows[0]
        try:
            plaintext = pilot_cipher.open_write_plan(principal, operation_id, ciphertext)
            if hashlib.sha256(plaintext.encode()).digest() != bytes(plan_hash):
                return None
            plan = WritePlan(*json.loads(plaintext))
        except (PermissionError, ValueError, TypeError):
            return None
        # The tool exists only in the authenticated plan, not in write_operations.
        if plan.tool != CREATE_TOOL or not isinstance(plan.arguments, dict):
            return None
        raw_req = _plan_to_calendar_request(plan.arguments)
        if not raw_req:
            return None
        return {
            "operation_id": operation_id,
            "task_id": task_id,
            "conversation": conversation,
            "raw_request": raw_req,
            "attendees": list(plan.arguments.get("attendees") or []),
            "process_query_key": process_query_key,
        }


def _cancel_superseded_confirmation(conn, principal, conversation, operation_id, task_id) -> bool:
    with conn.transaction():
        if not _lock_active_installation(conn, *principal.scope[:2]):
            return False
        marked = conn.execute("""
            UPDATE write_operations SET status='CANCELLED'
            WHERE operation_id=%s AND tenant_id=%s AND installation_id=%s
              AND actor_ref=%s AND conversation_ref=%s AND status='WAITING'
            RETURNING operation_id
        """, (operation_id, *principal.scope, conversation)).fetchone()
        if marked is None:
            return False
        conn.execute(
            "UPDATE tasks SET status='CANCELLED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
            (*principal.scope[:2], task_id),
        )
        conn.execute("DELETE FROM eureka_secrets.write_plans WHERE operation_id=%s", (operation_id,))
        conn.execute("DELETE FROM eureka_secrets.calendar_confirmation_messages WHERE operation_id=%s", (operation_id,))
        conn.execute("DELETE FROM eureka_secrets.confirmation_cards WHERE operation_id=%s", (operation_id,))
        return True


def handle_meeting_draft_edit(conn, lease, execution, cipher, question, *, caps, pilot, oauth, dws_mcp,
                              planner=None, checkpoint=None, sender=None):
    ref = execution.credential_ref

    def notice(message):
        return OfficeNoticeOutcome(message, ref, ok=False, template=PRIVATE_NOTICE), None

    legacy = bool(PREFIX.match(question.strip()))
    try:
        edit = parse_draft_edit(question) if legacy else parse_relative_edit(question)
    except ValueError:
        return notice("请说要改到什么时间，或告诉我提前、推迟多久。原卡未变。")
    plausible = not legacy and not _NOT_A_DRAFT_EDIT.search(question) and bool(_EDIT_CUE.search(question))
    if edit is None and not plausible:
        return None
    if pilot is None or not caps.calendar_write_enabled:
        return notice("当前无法修改会议草稿。") if legacy else None

    drafts = (
        pending_meeting_selections(conn, lease, execution, pilot.cipher)
        if caps.meeting_invite_enabled and caps.form_card_enabled else ()
    )
    if drafts:
        if len(drafts) != 1:
            return notice("原有选人卡状态冲突，请取消旧卡后再试。本次未改时间。")
        version, spec, protected = drafts[0]
        if protected:
            return notice("这张选人卡还关联其他任务步骤，请在原卡完成选人。本次未改时间。")
        require_tool_dispatch(conn, lease, execution, cipher)
        try:
            raw = json.loads(spec.items[0].request_json)["meeting_request"]
            if edit is None:
                if not checkpoint or not callable(getattr(planner, "select_read_tool", None)):
                    return None
                edit = _interpret_edit(planner, checkpoint, question, raw, execution.received_at)
                if edit is None:
                    return DRAFT_NOT_EDIT
            revised = revise_meeting_draft_request(
                raw, now=execution.received_at, date=edit.date, clock=edit.clock,
                shift=edit.shift, duration=edit.duration,
            )
            revised = _apply_extra_draft_fields(revised, edit)
        except (ValueError, KeyError, TypeError, OverflowError, PlanningFailed):
            return notice("没能确定有效的新时间，原卡未变。请直接说哪天几点，或提前、推迟多久。")
        status, content = resolve_meeting_proposal(
            conn, oauth, lease, revised, edit.names, expected_ref=ref,
            pilot_actor=pilot.actor, form_card_enabled=True, dws_mcp=dws_mcp, previous=spec,
        )
        if status != "batch":
            return notice(content)
        return BatchHandoff(content, ref, pilot, replaces=version,
                            refresh_from=None if legacy else spec.revision), None

    if legacy:
        return notice("没有待选人的会议卡；如果已提交选人，请核对最终确认卡。")

    pending_confirm = pending_calendar_confirmation(conn, lease, execution, pilot.cipher)
    if not pending_confirm:
        return None
    require_tool_dispatch(conn, lease, execution, cipher)
    try:
        raw = pending_confirm["raw_request"]
        if edit is None:
            if not checkpoint or not callable(getattr(planner, "select_read_tool", None)):
                return None
            edit = _interpret_edit(planner, checkpoint, question, raw, execution.received_at)
            if edit is None:
                return DRAFT_NOT_EDIT
        revised = revise_meeting_draft_request(
            raw, now=execution.received_at, date=edit.date, clock=edit.clock,
            shift=edit.shift, duration=edit.duration,
        )
        revised = _apply_extra_draft_fields(revised, edit)
    except (ValueError, KeyError, TypeError, OverflowError, PlanningFailed):
        return notice("没能确定有效的新时间或修改内容，原确认卡未变。")

    existing_names = [a["name"] for a in pending_confirm["attendees"] if isinstance(a, dict) and a.get("name")]
    merged_names = tuple(dict.fromkeys([*existing_names, *edit.names]))
    if merged_names and not caps.meeting_invite_enabled:
        return notice("当前缺少邀请他人参会的权限，原确认卡未变。")

    if merged_names:
        status, content = resolve_meeting_proposal(
            conn, oauth, lease, revised, merged_names, expected_ref=ref,
            pilot_actor=pilot.actor, form_card_enabled=caps.form_card_enabled, dws_mcp=dws_mcp,
        )
        if status not in ("proposal", "batch"):
            return notice(content)
        handoff = (
            WriteHandoff("calendar", content, ref, pilot)
            if status == "proposal" else BatchHandoff(content, ref, pilot)
        )
    else:
        checked = resolve_solo_calendar_proposal(
            conn, oauth, lease, revised,
            pilot_actor=pilot.actor, dws_mcp=dws_mcp, expected_ref=ref,
        )
        handoff = WriteHandoff("calendar", checked, ref, pilot)

    if not _cancel_superseded_confirmation(
        conn, execution.principal, pending_confirm["conversation"],
        pending_confirm["operation_id"], pending_confirm["task_id"],
    ):
        return notice("原确认卡已处理或已失效，请重新发起会议请求。")
    pqk = pending_confirm.get("process_query_key")
    recalled = False
    if pqk and sender is not None and callable(getattr(sender, "recall_private_messages", None)):
        recalled = bool(sender.recall_private_messages([pqk]))
    logging.getLogger(__name__).info(
        "pending_calendar_confirmation_edited recalled=%s attendees=%s",
        recalled, len(merged_names),
    )
    return handoff, None
