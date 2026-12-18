"""Execute calendar tool proposals through the delegated Gateway."""
from dataclasses import dataclass, field
from datetime import date, datetime
import logging
from time import monotonic
from uuid import UUID

from eureka.agent.planner import CALENDAR_ZONE
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
from eureka.integrations.dingtalk.profile import ProfileCheck
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.agent_outcomes import BatchHandoff, OfficeNoticeOutcome, WriteHandoff
from eureka.tools.calendar_tools import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL, CALENDAR_UPDATE_TOOL,
)
from eureka.tools.video_meetings import VIDEO_LIST_ID
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, ReadResult, build_calendar_batch_create_spec,
    read_calendar_range, read_today_calendar, resolve_calendar_modification, resolve_meeting_proposal,
)

CALENDAR_READ_TOOL_IDS = {CALENDAR_TODAY_TOOL, CALENDAR_RANGE_TOOL, VIDEO_LIST_ID}
CALENDAR_TOOL_IDS = CALENDAR_READ_TOOL_IDS | {
    CALENDAR_PROPOSE_TOOL,
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_UPDATE_TOOL,
}
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class CalendarReadOutcome:
    result: CalendarResult = field(repr=False)
    credential_ref: UUID = field(repr=False)
    date_range: tuple[date, date] | None


def _log(lease, tool_id, started, outcome):
    logger.info("calendar_tool_finished", extra=log_fields(
        "agent_tool_result", tool_id=tool_id, step_id=1, tool_call_id=f"{lease.task_id}:1",
        outcome=outcome, elapsed_ms=int((monotonic() - started) * 1000),
    ))


def _read_calendar(conn, lease, execution, proposal, *, oauth, reader, stream, question_cipher):
    video_only = proposal.tool_id == VIDEO_LIST_ID
    today_only = proposal.tool_id == CALENDAR_TODAY_TOOL
    if today_only:
        day = execution.received_at.astimezone(CALENDAR_ZONE).date()
        start, end = day, day
    else:
        start, end = proposal.start_date, proposal.end_date
    ref = execution.credential_ref
    def failed(status):
        return CalendarResult(status, video_only=video_only)

    if reader is None:
        return CalendarReadOutcome(failed("denied"), ref, None if today_only else (start, end)), None
    span = "今天" if today_only else start.isoformat()
    if start != end:
        span += f" 至 {end.isoformat()}"
    subject = "本人主日历中的视频会议" if video_only else "本人主日历"
    stream.start_step(f"查询{subject}（{span}）")
    dates = [start.isoformat(), end.isoformat()]

    def observe():
        started = monotonic()
        if today_only:
            result = read_today_calendar(conn, oauth, lease, pilot_actor=reader, day=start, expected_ref=ref)
        else:
            result = read_calendar_range(conn, oauth, lease, start, end, pilot_actor=reader, expected_ref=ref)
        if video_only and result.status in {"ok", "partial", "no_match"}:
            matches = tuple(item for item in result.events if item.video_meeting)
            status = "partial" if result.status == "partial" else "ok" if matches else "no_match"
            result = CalendarResult(status, matches, video_only=True)
        elif video_only:
            result = failed(result.status)
        _log(lease, proposal.tool_id, started, result.status)
        return result

    def encode(result):
        return {
            "kind": "video_list" if video_only else "calendar_read", "dates": dates, "status": result.status,
            "events": [
                [item.ref, item.start.isoformat(), item.end.isoformat(), item.summary[:100],
                 not isinstance(item.start, datetime)] for item in result.events
            ],
        }

    def decode(saved):
        if saved.get("kind") != ("video_list" if video_only else "calendar_read") or saved.get("dates") != dates:
            return failed("unavailable")
        events = []
        for event_id, start_text, end_text, title, all_day in saved["events"]:
            parse_time = date.fromisoformat if all_day else datetime.fromisoformat
            events.append(CalendarEvent(event_id, parse_time(start_text), parse_time(end_text), title, video_only))
        return CalendarResult(saved["status"], tuple(events), video_only=video_only)

    if execution.checkpoint is None:
        result = observe()
    else:
        result = checkpoint_observation(
            conn, lease, execution.principal, question_cipher, ref, 1,
            observe, encode=encode, decode=decode, failed=failed,
        )
    return CalendarReadOutcome(result, ref, (start, end)), stream


def _write_result(kind, content, ref, pilot):
    if kind == "proposal":
        return WriteHandoff("calendar", content, ref, pilot)
    if kind == "batch":
        return BatchHandoff(content, ref, pilot)
    return OfficeNoticeOutcome(content, ref, ok=kind == "notice")


def execute_calendar_tool(conn, lease, execution, proposal, *, oauth, reader, pilot,
                          meeting_invites, form_card_enabled, dws_mcp, context, stream, question_cipher):
    tool = proposal.tool_id
    if tool in CALENDAR_READ_TOOL_IDS:
        return _read_calendar(conn, lease, execution, proposal, oauth=oauth, reader=reader, stream=stream,
                              question_cipher=question_cipher)
    denied = ReadResult(ProfileCheck("PermissionDenied"))
    if pilot is None:
        return denied, None
    started = monotonic()
    ref = execution.credential_ref
    if tool == CALENDAR_PROPOSE_TOOL:
        if not proposal.calendar_request or (proposal.calendar_attendee_names and not meeting_invites):
            return denied, None
        if not proposal.calendar_attendee_names:
            _log(lease, tool, started, "proposal")
            return WriteHandoff("calendar", proposal.calendar_request, ref, pilot), None
        kind, content = resolve_meeting_proposal(
            conn, oauth, lease, proposal.calendar_request, proposal.calendar_attendee_names,
            pilot_actor=pilot.actor, dws_mcp=dws_mcp, expected_ref=ref, form_card_enabled=form_card_enabled,
        )
    elif tool == CALENDAR_BATCH_CREATE_TOOL:
        if not form_card_enabled or not proposal.calendar_batch_create:
            return denied, None
        kind, content = "batch", build_calendar_batch_create_spec(proposal.calendar_batch_create)
    else:
        if not proposal.calendar_modify:
            return denied, None
        modification = proposal.calendar_modify
        if context is not None:
            start_day, end_day = context["dates"]
            modification = {**modification, "target_start_date": start_day, "target_end_date": end_day,
                            "context_refs": context["refs"], "select_one": True}
            modification.pop("target_summary", None)
            modification.pop("target_start_time", None)
        kind, content = resolve_calendar_modification(
            conn, oauth, lease, modification,
            pilot_actor=pilot.actor, form_card_enabled=form_card_enabled, dws_mcp=dws_mcp, expected_ref=ref,
        )
    _log(lease, tool, started, kind)
    return _write_result(kind, content, ref, pilot), None
