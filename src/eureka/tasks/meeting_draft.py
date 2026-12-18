"""Explicit edits to an already-sent meeting attendee draft, never calendar writes."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, time
import json
import re

from eureka.tasks.agent_outcomes import BatchHandoff, OfficeNoticeOutcome
from eureka.tasks.agent_runtime import require_tool_dispatch
from eureka.tasks.batch_selection import pending_meeting_selections
from eureka.tasks.calendar_read_reply import PRIVATE_NOTICE
from eureka.tools.gateway_meeting import resolve_meeting_proposal, revise_meeting_draft_request


PREFIX = re.compile(r"^(?:请|帮我)?(?:把)?(?:会议选人草稿|选人草稿|选人卡|待选人会议)\s*")
SHIFTS = re.compile(r"(顺延|推迟|提前)\s*(\d{1,4})\s*分钟")
DURATION = re.compile(r"(?:会议)?时长(?:改为|改成|设为)\s*(\d{1,3})\s*分钟")
CLOCK = re.compile(r"(?:开始时间|时间)?(?:改为|改成|设为)\s*(?:(\d{4}-\d{2}-\d{2})\s+)?([01]?\d|2[0-3])[:：]([0-5]\d)")
CN_CLOCK = re.compile(r"(?:开始时间|时间)?(?:改为|改成|设为)\s*(上午|下午|晚上)?\s*(\d{1,2})\s*点(?:\s*(\d{1,2})\s*分?)?")
APPEND = re.compile(r"(?:再加上|再加|加上|追加|添加|增加)\s*(?:参会人\s*[:：]?\s*)?(.{1,100})")
NAME = re.compile(r"(?:[\u3400-\u9fff·]{2,16}|[A-Za-z][A-Za-z .'-]{1,39})")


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


def handle_meeting_draft_edit(conn, lease, execution, cipher, question, *, caps, pilot, oauth, dws_mcp):
    ref = execution.credential_ref

    def notice(message):
        return OfficeNoticeOutcome(message, ref, ok=False, template=PRIVATE_NOTICE)

    try:
        edit = parse_draft_edit(question)
    except ValueError:
        return notice("请试「选人草稿顺延30分钟」「选人草稿改为16:00」「选人草稿时长改为45分钟」或「选人草稿加上张三」。")
    if edit is None:
        return None
    if not (caps.meeting_invite_enabled and caps.form_card_enabled and pilot is not None):
        return notice("当前无法修改会议选人草稿，请检查个人授权和选人卡功能。")

    require_tool_dispatch(conn, lease, execution, cipher)
    drafts = pending_meeting_selections(conn, lease, execution, pilot.cipher)
    if not drafts:
        return notice("没有找到本私聊里仍有效的会议选人卡；如已提交选人，请查看最终确认卡。")
    if len(drafts) != 1:
        return notice("有多张尚未提交的会议选人卡，无法安全确定要改哪张。请先处理其他选人卡。")
    version, spec, protected = drafts[0]
    if protected:
        return notice("这张选人卡还关联其他任务步骤，不能单独修改。请在原卡完成选人，或重新发起完整请求。")
    try:
        raw = json.loads(spec.items[0].request_json)["meeting_request"]
        revised = revise_meeting_draft_request(
            raw, now=execution.received_at, date=edit.date, clock=edit.clock,
            shift=edit.shift, duration=edit.duration,
        )
    except (ValueError, KeyError, TypeError, OverflowError):
        return notice("请提供明确且尚未过去的会议时间，原卡未变。")
    status, content = resolve_meeting_proposal(
        conn, oauth, lease, revised, edit.names, expected_ref=ref,
        pilot_actor=pilot.actor, form_card_enabled=True, dws_mcp=dws_mcp, previous=spec,
    )
    if status != "batch":
        return notice(content)
    return BatchHandoff(content, ref, pilot, replaces=version)
