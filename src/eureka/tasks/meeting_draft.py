"""Explicit edits to an already-sent meeting attendee draft, never calendar writes."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
import json
import re

from eureka.agent.planner import PlanningFailed
from eureka.agent.runtime import DecisionContext
from eureka.tasks.agent_outcomes import BatchHandoff, OfficeNoticeOutcome
from eureka.tasks.agent_runtime import require_tool_dispatch
from eureka.tasks.batch_selection import pending_meeting_selections
from eureka.tasks.calendar_read_reply import PRIVATE_NOTICE
from eureka.tasks.calendar_request import parse_calendar_request
from eureka.tools.meeting_edits import NAME, meeting_edit_tool
from eureka.tools.gateway_meeting import resolve_meeting_proposal, revise_meeting_draft_request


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
    r"时长|再加|加上|添[上加]|延长|缩短|move|postpone|reschedule|push back|bring forward", re.I,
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
    )


def handle_meeting_draft_edit(conn, lease, execution, cipher, question, *, caps, pilot, oauth, dws_mcp,
                              planner=None, checkpoint=None):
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
    if not (caps.meeting_invite_enabled and caps.form_card_enabled and pilot is not None):
        return notice("当前无法修改会议选人卡。") if legacy else None

    drafts = pending_meeting_selections(conn, lease, execution, pilot.cipher)
    if not drafts:
        return notice("没有待选人的会议卡；如果已提交选人，请核对最终确认卡。") if legacy else None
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
