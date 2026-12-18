"""Continue a meeting request after the employee supplies the start time."""
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta
import json
import logging
import re

from eureka.agent.planner import CALENDAR_ZONE
from eureka.agent.telemetry import log_fields
from eureka.tasks.calendar_read_reply import TEMPLATE
from eureka.tasks.leases import _require_owner
from eureka.tools.calendar_tools import is_meeting_creation_request

_DATE = r"(?:今天|明天|后天|[0-9]{4}-[0-9]{2}-[0-9]{2})"
_PART = r"(?:上午|早上|中午|下午|晚上|凌晨)"
_NUMBER = r"(?:[0-9]{1,2}|十[一二三四五六七八九]?|[二三]十[一二三四五六七八九]?|[零一二两三四五六七八九])"
_TIME = (
    rf"(?P<hour>{_NUMBER})\s*(?:[:：]\s*(?P<minute>[0-9]{{2}})|"
    r"[点时](?:\s*(?P<suffix>半(?!\s*小时)|一刻|三刻)|\s*(?P<explicit_minutes>[0-9]{1,2})\s*分?)?)"
)
_TIMED = re.compile(rf"{_TIME}|全天")
_LEADING_DATE = re.compile(rf"^{_DATE}\s*{_PART}?\s*")
_DURATION = rf"(?:半小时|[0-9]{{1,3}}\s*分钟|{_NUMBER}\s*(?:个\s*)?(?:半\s*小时|小时(?:\s*半)?))"
_FOLLOWUP = re.compile(
    rf"(?:(?:开始时间|时间|定在|安排在)\s*[为是：:]?\s*)?(?P<day>{_DATE})?\s*"
    rf"(?P<part>{_PART})?\s*{_TIME}"
    rf"(?:\s*[，,、]?\s*(?:时长\s*)?(?P<duration>{_DURATION}))?[。！!]?$"
)
_DATE_REPLY = re.compile(rf"(?:(?:日期|定在|安排在)\s*[为是：:]?\s*)?(?P<day>{_DATE})[。！!]?")
_DURATION_REPLY = re.compile(rf"(?:(?:时长|开|预计)\s*[为是：:]?\s*)?(?P<duration>{_DURATION})[。！!]?")
_HOURS = re.compile(rf"(?P<hours>{_NUMBER})\s*(?:个\s*)?(?:(?P<before>半)\s*小时|小时(?P<after>\s*半)?)")
_DATE_EXPRESSION = re.compile(_DATE)
_DAYPART = re.compile(_PART)
_MULTIPLE = re.compile(r"(?:多|[两二三四五六七八九十2-9])(?:场|个|次)(?:会议|日程|会)")
_DIGITS = {char: n for n, char in enumerate("零一二三四五六七八九")}
_DIGITS["两"] = 2
_OFFSETS = {"今天": 0, "明天": 1, "后天": 2}
_PM = {"下午", "晚上"}
_AM = {"凌晨", "早上", "上午"}
PROMPT = "这场会议几点开始？请回复具体日期和时间，例如「明天下午 2 点」。"
DATE_PROMPT = "开始时间已记下。这场会议是哪一天？可以只回复「明天」或具体日期。"
CLOCK_PROMPT = "日期已记下。这场会议几点开始？可以只回复「下午 2 点」。"
_STATE_PREFIX = "eureka-meeting-time-v2\n"
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PendingMeeting:
    question: str = field(repr=False)
    received_at: datetime
    day: date | None = None
    clock: tuple[int, int] | None = None
    duration_minutes: int | None = None

    @property
    def expires_at(self):
        return self.received_at + timedelta(minutes=5)


def missing_meeting_time(question):
    if any(word in question for word in ("小时后", "分钟后", "刻钟后", "明早", "明晚")):
        return False
    request = _LEADING_DATE.sub("", question.strip(), count=1)
    return (is_meeting_creation_request(request) and not _MULTIPLE.search(request)
            and not _TIMED.search(question))


def meeting_time_reply(question):
    text = question.strip()
    return _FOLLOWUP.fullmatch(text) or _DATE_REPLY.fullmatch(text) or _DURATION_REPLY.fullmatch(text)


def meeting_clock_reply(reply):
    return reply.re is _FOLLOWUP


def _hour(text):
    if text.isascii():
        return int(text)
    if "十" in text:
        tens, ones = text.split("十")
        return 10 * (_DIGITS[tens] if tens else 1) + _DIGITS.get(ones, 0)
    return _DIGITS[text]


def _day(value, reference):
    if value in _OFFSETS:
        return reference.date() + timedelta(days=_OFFSETS[value])
    return date.fromisoformat(value)


def _resolve_clock(reply, question):
    hour = _hour(reply["hour"])
    part = reply["part"]
    if part is None and reply["minute"] is None:
        parts = set(_DAYPART.findall(question))
        part = next(iter(parts)) if len(parts) == 1 else None
    if part and not 1 <= hour <= 12:
        raise ValueError("ambiguous meeting hour")
    if ((part == "中午" and hour not in {11, 12, 1})
            or (part in {"早上", "上午", "晚上"} and hour == 12)):
        raise ValueError("ambiguous meeting hour")
    if (part in _PM and hour < 12) or (part == "中午" and hour == 1):
        hour += 12
    elif part in _AM and hour == 12:
        hour = 0
    elif part is None and reply["minute"] is None and 1 <= hour <= 12:
        raise ValueError("meeting time needs AM or PM")
    minute = int(reply["minute"] or reply["explicit_minutes"] or
                 {"半": 30, "一刻": 15, "三刻": 45}.get(reply["suffix"], 0))
    if not 0 <= hour <= 23 or not 0 <= minute <= 59:
        raise ValueError("invalid meeting clock time")
    return hour, minute


def _duration_minutes(duration):
    if duration == "半小时":
        return 30
    match = _HOURS.fullmatch(duration)
    if match is not None:
        extra = 30 if match["before"] or match["after"] else 0
        minutes = _hour(match["hours"]) * 60 + extra
    else:
        minutes = int(duration.removesuffix("分钟"))
    if not 1 <= minutes <= 720:
        raise ValueError("invalid meeting duration")
    return minutes


def resolve_meeting_time(reply, pending, received_at):
    """Resolve any supplied date, clock time or duration, retaining unfinished details."""
    current = received_at.astimezone(CALENDAR_ZONE)
    parts = reply.groupdict()
    day = _day(parts["day"], current) if parts.get("day") else pending.day
    clock = _resolve_clock(reply, pending.question) if meeting_clock_reply(reply) else pending.clock
    duration = _duration_minutes(parts["duration"]) if parts.get("duration") else pending.duration_minutes
    return _finish_time(pending, day, clock, duration, current)


def apply_time_fields(pending, changes, received_at):
    current = received_at.astimezone(CALENDAR_ZONE)
    day = date.fromisoformat(changes["date"]) if "date" in changes else pending.day
    clock = tuple(map(int, changes["clock"].split(":"))) if "clock" in changes else pending.clock
    return _finish_time(pending, day, clock, changes.get("duration_minutes", pending.duration_minutes), current)


def _finish_time(pending, day, clock, duration, current):
    if day is None:
        original = pending.received_at.astimezone(CALENDAR_ZONE)
        days = {_day(value, original) for value in _DATE_EXPRESSION.findall(pending.question)}
        if len(days) == 1:
            day, = days
    if day is not None and day < current.date():
        raise ValueError("meeting date is already past")
    if day is None or clock is None:
        return replace(pending, day=day, clock=clock, duration_minutes=duration)
    start = datetime(day.year, day.month, day.day, *clock, tzinfo=CALENDAR_ZONE)
    if start <= current:
        raise ValueError("meeting time is already past")
    return start, (start + timedelta(minutes=duration)) if duration is not None else None


def store_meeting_clarification(conn, lease, principal, credential_ref, cipher, pending):
    actor, _, kind, command = _require_owner(conn, lease)
    if actor != principal.actor or kind != "private" or command != "model_query":
        raise PermissionError("meeting clarification requires the original private requester")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    payload = pending.question
    if (pending.day, pending.clock, pending.duration_minutes) != (None, None, None):
        payload = _STATE_PREFIX + json.dumps({
            "question": pending.question,
            "day": pending.day.isoformat() if pending.day is not None else None,
            "clock": pending.clock,
            "duration_minutes": pending.duration_minutes,
        })
    sealed = cipher.seal_meeting_clarification(principal, lease.task_id, payload)
    conn.execute("""
        INSERT INTO eureka_secrets.meeting_clarifications
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, expires_at)
        SELECT %s,%s,%s,%s,%s,%s WHERE %s > clock_timestamp()
    """, (*lease.key, credential_ref, sealed, pending.expires_at, pending.expires_at))


def read_meeting_clarification(conn, lease, execution, cipher):
    principal = execution.principal
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if actor != principal.actor or kind != "private" or command != "model_query":
            raise PermissionError("meeting clarification requires the original private requester")
        if not cipher.credential_is_current(conn, principal, execution.credential_ref):
            return None
        row = conn.execute("""
            WITH previous AS (
                SELECT t.tenant_id, t.installation_id, t.task_id
                FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE (e.tenant_id,e.installation_id,e.actor_ref)=(%s,%s,%s) AND e.conversation_ref=%s
                  AND e.command='model_query' AND e.conversation_kind='private' AND e.received_at<%s
                ORDER BY e.received_at DESC, t.task_id DESC LIMIT 1
            )
            SELECT c.task_id, c.ciphertext, c.expires_at
            FROM previous p JOIN eureka_secrets.meeting_clarifications c USING (tenant_id, installation_id, task_id)
            JOIN reply_outbox o USING (tenant_id, installation_id, task_id)
            WHERE c.credential_ref=%s AND c.expires_at>%s
              AND o.template=%s AND o.destination_ref=%s AND o.conversation_kind='private'
              AND o.delivery_status IN ('ACCEPTED','DELIVERED') AND o.accepted_at<%s
        """, (*principal.scope, conversation, execution.received_at, execution.credential_ref,
              execution.received_at, TEMPLATE, actor, execution.received_at)).fetchone()
    if row is None:
        return None
    task_id, sealed, expires_at = row
    payload = cipher.open_meeting_clarification(principal, task_id, sealed)
    logger.info("meeting_clarification_loaded", extra=log_fields(
        "meeting_clarification_loaded", source_task_id=str(task_id),
    ))
    received_at = expires_at - timedelta(minutes=5)
    if not payload.startswith(_STATE_PREFIX):
        return PendingMeeting(payload, received_at)
    saved = json.loads(payload.removeprefix(_STATE_PREFIX))
    return PendingMeeting(saved["question"], received_at,
                          date.fromisoformat(saved["day"]) if saved["day"] else None,
                          tuple(saved["clock"]) if saved["clock"] is not None else None, saved["duration_minutes"])


def discard_expired_meeting_clarifications(conn, tenant, installation):
    """Keep an expired prompt only while a timely follow-up may still need it."""
    conn.execute("""
        DELETE FROM eureka_secrets.meeting_clarifications c
        USING tasks original, event_inbox request
        WHERE (c.tenant_id,c.installation_id)=(%s,%s)
          AND (original.tenant_id,original.installation_id,original.task_id)=(c.tenant_id,c.installation_id,c.task_id)
          AND (request.tenant_id,request.installation_id,request.event_key)=
              (original.tenant_id,original.installation_id,original.event_key)
          AND c.expires_at<=clock_timestamp()
          AND NOT EXISTS (
              SELECT 1 FROM reply_outbox sent
              JOIN eureka_secrets.model_questions q USING (tenant_id, installation_id)
              JOIN tasks followup
                ON (followup.tenant_id,followup.installation_id,followup.task_id)=(q.tenant_id,q.installation_id,q.task_id)
              JOIN event_inbox answer
                ON (answer.tenant_id,answer.installation_id,answer.event_key)=
                   (followup.tenant_id,followup.installation_id,followup.event_key)
              WHERE (sent.tenant_id,sent.installation_id,sent.task_id)=(c.tenant_id,c.installation_id,c.task_id)
                AND sent.template=%s AND sent.destination_ref=request.actor_ref AND sent.conversation_kind='private'
                AND sent.delivery_status IN ('ACCEPTED','DELIVERED') AND sent.accepted_at<answer.received_at
                AND answer.actor_ref=request.actor_ref AND answer.conversation_ref=request.conversation_ref
                AND answer.conversation_kind='private' AND answer.command='model_query'
                AND answer.received_at>request.received_at AND answer.received_at<c.expires_at
                AND q.expires_at>clock_timestamp()
          )
    """, (tenant, installation, TEMPLATE))
