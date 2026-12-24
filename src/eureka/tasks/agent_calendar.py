"""Execute calendar tool proposals through the delegated Gateway."""
from dataclasses import dataclass, field
from datetime import date, datetime
import logging
from time import monotonic
from uuid import UUID

from eureka.agent.budget import MAX_AGENT_STEPS
from eureka.agent.planner import CALENDAR_ZONE
from eureka.agent.telemetry import log_fields
from eureka.integrations.dingtalk.calendar import CalendarEvent, CalendarResult
from eureka.integrations.dingtalk.profile import ProfileCheck
from eureka.tasks.agent_model_steps import checkpoint_observation
from eureka.tasks.agent_outcomes import BatchHandoff, OfficeNoticeOutcome, WriteHandoff
from eureka.tasks.model_read_outcomes import video_join_outcome
from eureka.tools.calendar_tools import (
    CALENDAR_BATCH_CREATE_TOOL, CALENDAR_CANCEL_TOOL, CALENDAR_PROPOSE_TOOL, CALENDAR_UPDATE_TOOL,
)
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL, CALENDAR_TODAY_TOOL, ReadResult, build_calendar_batch_create_spec,
    read_calendar_range, read_today_calendar, resolve_calendar_modification, resolve_meeting_proposal,
)
from eureka.tools.gateway_calendar import read_video_meeting_join_info
from eureka.tools.video_meetings import VIDEO_JOIN_ID, VIDEO_LIST_ID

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
    presentation: str | None = None


def _log(lease, tool_id, started, outcome, step_no=1):
    logger.info("calendar_tool_finished", extra=log_fields(
        "agent_tool_result", tool_id=tool_id, step_id=step_no, tool_call_id=f"{lease.task_id}:{step_no}",
        outcome=outcome, elapsed_ms=int((monotonic() - started) * 1000),
    ))


def _read_calendar(conn, lease, execution, proposal, *, oauth, reader, stream, question_cipher,
                   step_no=1, step_limit=MAX_AGENT_STEPS):
    today_only = proposal.tool_id == CALENDAR_TODAY_TOOL
    video_only = proposal.tool_id == VIDEO_LIST_ID
    if today_only:
        day = execution.received_at.astimezone(CALENDAR_ZONE).date()
        start, end = day, day
    else:
        start, end = proposal.start_date, proposal.end_date
    ref = execution.credential_ref
    if reader is None:
        return CalendarReadOutcome(CalendarResult("denied", video_only=video_only), ref, None if today_only else (start, end)), None
    span = "今天" if today_only else start.isoformat()
    if start != end:
        span += f" 至 {end.isoformat()}"
    stream.start_step(f"查询本人{'视频会议' if video_only else '主日历'}（{span}）")
    dates = [start.isoformat(), end.isoformat()]

    def observe():
        started = monotonic()
        from eureka.ops import detail
        detail.record(detail.for_job(lease), "arguments", "calendar_range",
                      {"start": start, "end": end, "video_only": video_only}, step=step_no)
        if today_only:
            result = read_today_calendar(conn, oauth, lease, pilot_actor=reader, day=start, expected_ref=ref)
        else:
            result = read_calendar_range(conn, oauth, lease, start, end, pilot_actor=reader, expected_ref=ref)
        if video_only and result.status in {"ok", "partial"}:
            video_events = tuple(ev for ev in result.events if ev.video_meeting)
            status = result.status if (result.status == "partial" or video_events) else "no_match"
            result = CalendarResult(status, video_events, video_only=True)
        elif video_only:
            result = CalendarResult(result.status, result.events, video_only=True)
        _log(lease, proposal.tool_id, started, result.status, step_no)
        return result

    def encode(result):
        return {
            "kind": "calendar_read", "dates": dates, "status": result.status,
            "video_only": result.video_only,
            "events": [
                [item.ref, item.start.isoformat(), item.end.isoformat(), item.summary[:100],
                 not isinstance(item.start, datetime), item.video_meeting] for item in result.events
            ],
        }

    def decode(saved):
        if saved.get("kind") != "calendar_read" or saved.get("dates") != dates:
            return CalendarResult("unavailable", video_only=video_only)
        events = []
        for row in saved["events"]:
            event_id, start_text, end_text, title, all_day = row[:5]
            is_video = bool(row[5]) if len(row) > 5 else False
            parse_time = date.fromisoformat if all_day else datetime.fromisoformat
            events.append(CalendarEvent(event_id, parse_time(start_text), parse_time(end_text), title, video_meeting=is_video))
        return CalendarResult(saved["status"], tuple(events), video_only=bool(saved.get("video_only", video_only)))

    if execution.checkpoint is None:
        result = observe()
    else:
        result = checkpoint_observation(
            conn, lease, execution.principal, question_cipher, ref, step_no,
            observe, encode=encode, decode=decode, failed=CalendarResult, step_limit=step_limit,
        )
    return CalendarReadOutcome(result, ref, (start, end)), stream


def execute_video_join(conn, lease, execution, event_ref, *, oauth, reader, stream, step_no=1):
    ref = execution.credential_ref
    if reader is None or not event_ref:
        return video_join_outcome({"status": "denied" if reader is None else "unavailable"}, ref), stream
    stream.start_step("核验视频会议入会信息")
    started = monotonic()
    detail = read_video_meeting_join_info(conn, oauth, lease, event_ref, pilot_actor=reader, expected_ref=ref)
    _log(lease, VIDEO_JOIN_ID, started, detail.get("status", "unavailable"), step_no)
    return video_join_outcome(detail, ref), stream


def _write_result(kind, content, ref, pilot):
    if kind == "proposal":
        return WriteHandoff("calendar", content, ref, pilot)
    if kind == "batch":
        return BatchHandoff(content, ref, pilot)
    if kind == "clarify_participants":
        return OfficeNoticeOutcome(content.asked.render(), ref, ok=False)
    return OfficeNoticeOutcome(content, ref, ok=kind == "notice")


def execute_calendar_tool(conn, lease, execution, proposal, *, oauth, reader, pilot,
                          meeting_invites, form_card_enabled, dws_mcp, context, stream, question_cipher,
                          step_no=1, step_limit=MAX_AGENT_STEPS):
    tool = proposal.tool_id
    if tool in CALENDAR_READ_TOOL_IDS:
        return _read_calendar(conn, lease, execution, proposal, oauth=oauth, reader=reader, stream=stream,
                              question_cipher=question_cipher, step_no=step_no, step_limit=step_limit)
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
        participant_update = modification.get("action") in {"add_attendees", "remove_attendees"}
        if participant_update and not meeting_invites:
            return denied, None
        if context is not None:
            start_day, end_day = context["dates"]
            modification = {**modification, "target_start_date": start_day, "target_end_date": end_day,
                            "context_refs": context["refs"], "select_one": True}
            modification.pop("target_summary", None)
            modification.pop("target_start_time", None)
        kind, content = resolve_calendar_modification(
            conn, oauth, lease, modification,
            pilot_actor=pilot.actor, form_card_enabled=form_card_enabled, dws_mcp=dws_mcp, expected_ref=ref,
            attendee_names=proposal.calendar_attendee_names if participant_update else (),
        )
    _log(lease, tool, started, kind)
    return _write_result(kind, content, ref, pilot), None
