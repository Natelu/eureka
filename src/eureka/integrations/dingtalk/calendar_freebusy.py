"""C12 DingTalk calendar freebusy query (DWS Calendar MCP) and staffId-to-unionId mapping."""
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, SERVER_CALENDAR,
)
from eureka.integrations.dingtalk.reply import ORIGIN

USER_GET_URL = "https://oapi.dingtalk.com/topapi/v2/user/get"
MCP_TOOL_QUERY_BUSY = "query_busy_status"
MAX_FREEBUSY_USERS = 20
CONFLICT_NOTE_PREFIX = "存在冲突："
POSSIBLE_CONFLICT_NOTE_PREFIX = "可能冲突："


@dataclass(frozen=True)
class BusyInterval:
    start: datetime
    end: datetime
    status: str = "BUSY"
    is_all_day: bool = False


@dataclass(frozen=True)
class AttendeeFreebusy:
    staff_id: str
    name: str
    status: str  # "free", "busy", "possible", "unknown"
    busy_intervals: tuple[BusyInterval, ...] = ()


def _status_label(status: str) -> str:
    return "待定" if status == "TENTATIVE" else "忙碌"


def _format_busy_slots(slots: tuple[BusyInterval, ...], zone: ZoneInfo) -> str:
    if not slots:
        return "时段冲突"
    shown = slots[:2]
    labels = [_status_label(slot.status) for slot in shown]
    windows: list[str] = []
    for slot in shown:
        if slot.is_all_day:
            windows.append("全天")
            continue
        s_loc = slot.start.astimezone(zone)
        e_loc = slot.end.astimezone(zone)
        if s_loc.date() == e_loc.date():
            windows.append(f"{s_loc.strftime('%H:%M')}-{e_loc.strftime('%H:%M')}")
        else:
            windows.append(f"{s_loc.strftime('%m-%d %H:%M')}-{e_loc.strftime('%m-%d %H:%M')}")
    if len(set(labels)) == 1:
        return f"{'、'.join(windows)} {labels[0]}"
    return "、".join(f"{win} {lbl}" for win, lbl in zip(windows, labels))


@dataclass(frozen=True)
class FreebusyResult:
    status: str  # "ok", "permission_denied", "unavailable"
    attendees: tuple[AttendeeFreebusy, ...] = ()

    def summary_line(self, *, time_zone: str = "Asia/Shanghai") -> str:
        """Render a concise, honest Chinese freebusy summary for the confirmation card."""
        if self.status == "permission_denied":
            return "未能查询参会人忙闲（未开通忙闲查询权限），请注意自行确认参会人时间"
        if self.status != "ok" or not self.attendees:
            return "忙闲查询服务暂不可用，未能核验参会人忙闲，请注意自行确认"

        zone = ZoneInfo(time_zone)
        busy_parts: list[str] = []
        possible_parts: list[str] = []
        unknown_names: list[str] = []
        free_count = 0
        for item in self.attendees:
            if item.status == "free":
                free_count += 1
            elif item.status == "busy":
                detail = _format_busy_slots(item.busy_intervals, zone)
                busy_parts.append(f"{item.name}（{detail}）")
            elif item.status == "possible":
                possible_parts.append(item.name)
            else:
                unknown_names.append(item.name)

        if free_count == len(self.attendees):
            if len(self.attendees) == 1 and self.attendees[0].name == "本人":
                return "已查忙闲：本人在该时段空闲"
            return "已查忙闲：所有参会人在该时段均空闲"
        segments: list[str] = []
        if busy_parts:
            segments.append(CONFLICT_NOTE_PREFIX + _bounded_list(busy_parts, 130))
        if possible_parts:
            segments.append(POSSIBLE_CONFLICT_NOTE_PREFIX + _bounded_list(possible_parts, 54) + "（与原会议时间重叠）")
        if unknown_names:
            segments.append("未查到忙闲：" + _bounded_list(unknown_names, 60))
        if free_count:
            segments.append(f"另有 {free_count} 人空闲")
        return "。".join(segments)


def _bounded_list(items, max_chars):
    rendered = "、".join(items)
    if len(rendered) <= max_chars:
        return rendered
    for count in range(len(items) - 1, 0, -1):
        summary = f"{'、'.join(items[:count])}，另有 {len(items) - count} 人"
        if len(summary) <= max_chars:
            return summary
    suffix = f"…共 {len(items)} 人"
    return items[0][:max_chars - len(suffix)] + suffix


def with_reschedule_overlap(result, start, end, original_start, original_end):
    """A busy interval within the old slot can be caused by the meeting being moved."""
    def overlaps_only_old_slot(item):
        return item.status == "busy" and bool(item.busy_intervals) and all(
            original_start <= max(slot.start, start) and min(slot.end, end) <= original_end
            for slot in item.busy_intervals
        )

    return replace(result, attendees=tuple(
        replace(item, status="possible") if overlaps_only_old_slot(item) else item for item in result.attendees
    ))


def resolve_staff_union_ids(client_id: str, client_secret: str, staff_ids: list[str]) -> dict[str, str] | None:
    """Map already-authorized organization staffIds to DingTalk unionIds via topapi/v2/user/get."""
    if not staff_ids:
        return {}
    if not all(isinstance(v, str) and v.strip() for v in (client_id, client_secret)):
        return None
    try:
        token_resp = requests.post(
            ORIGIN + "/v1.0/oauth2/accessToken",
            json={"appKey": client_id, "appSecret": client_secret},
            timeout=(3, 8), allow_redirects=False,
        )
        if token_resp.status_code != 200:
            return None
        app_token = token_resp.json().get("accessToken")
        if not isinstance(app_token, str) or not app_token.strip():
            return None
    except (ValueError, requests.RequestException):
        return None

    mapping: dict[str, str] = {}
    for staff_id in dict.fromkeys(staff_ids):
        if not isinstance(staff_id, str) or not staff_id.strip():
            return None
        try:
            resp = requests.post(
                USER_GET_URL,
                params={"access_token": app_token},
                json={"userid": staff_id},
                timeout=(3, 8), allow_redirects=False,
            )
            if resp.status_code != 200:
                return None
            body = resp.json()
        except (ValueError, requests.RequestException):
            return None
        if not isinstance(body, dict) or body.get("errcode") != 0:
            return None
        result = body.get("result")
        union_id = result.get("unionid") if isinstance(result, dict) else None
        if not isinstance(union_id, str) or not union_id.strip():
            return None
        mapping[staff_id] = union_id.strip()
    return mapping


def _parse_iso_dt(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.utcoffset() is not None else None


def _parse_iso_date(value: object) -> date | None:
    if not isinstance(value, str) or len(value.strip()) != 10:
        return None
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        return None


def _overlaps(slot_start: datetime, slot_end: datetime, win_start: datetime, win_end: datetime) -> bool:
    return slot_start < win_end and slot_end > win_start


def _parse_schedule_rows(
    raw_info: list,
    targets: list[tuple[str, str]],
    start: datetime,
    end: datetime,
    *,
    time_zone: str = "Asia/Shanghai",
) -> FreebusyResult:
    zone = ZoneInfo(time_zone)
    by_uid: dict[str, dict | None] = {}
    for entry in raw_info:
        if isinstance(entry, dict) and isinstance(entry.get("userId"), str) and entry["userId"].strip():
            uid = entry["userId"]
            if uid not in by_uid:
                by_uid[uid] = entry
            elif by_uid[uid] != entry:
                by_uid[uid] = None

    results: list[AttendeeFreebusy] = []
    for uid, name in targets:
        entry = by_uid.get(uid)
        if entry is None or entry.get("error"):
            results.append(AttendeeFreebusy(uid, name, "unknown"))
            continue
        items = entry.get("scheduleItems")
        if not isinstance(items, list):
            results.append(AttendeeFreebusy(uid, name, "unknown"))
            continue
        busy_slots: list[BusyInterval] = []
        malformed = False
        for item in items:
            if not isinstance(item, dict):
                malformed = True
                break
            raw_status = item.get("status")
            if raw_status is None:
                malformed = True
                break
            status = str(raw_status).strip().upper()
            if not status:
                malformed = True
                break
            if status == "FREE":
                continue
            s_obj = item.get("start")
            e_obj = item.get("end")
            if not isinstance(s_obj, dict) or not isinstance(e_obj, dict):
                malformed = True
                break
            s_dt = _parse_iso_dt(s_obj.get("dateTime"))
            e_dt = _parse_iso_dt(e_obj.get("dateTime"))
            is_all_day = False
            if s_dt is None and e_dt is None:
                s_day = _parse_iso_date(s_obj.get("date"))
                e_day = _parse_iso_date(e_obj.get("date"))
                if s_day is None or e_day is None or s_day >= e_day:
                    malformed = True
                    break
                s_dt = datetime.combine(s_day, time.min, zone)
                e_dt = datetime.combine(e_day, time.min, zone)
                is_all_day = True
            if s_dt is None or e_dt is None or s_dt >= e_dt:
                malformed = True
                break
            if _overlaps(s_dt, e_dt, start, end):
                busy_slots.append(BusyInterval(s_dt, e_dt, status, is_all_day=is_all_day))
        if malformed:
            results.append(AttendeeFreebusy(uid, name, "unknown"))
        elif busy_slots:
            results.append(AttendeeFreebusy(uid, name, "busy", tuple(busy_slots)))
        else:
            results.append(AttendeeFreebusy(uid, name, "free"))

    return FreebusyResult("ok", tuple(results))


def query_freebusy_dws_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    targets: list[tuple[str, str]],
    start: datetime,
    end: datetime,
    grant_is_current,
    time_zone: str = "Asia/Shanghai",
) -> FreebusyResult:
    """Query DingTalk calendar freebusy via DWS Calendar MCP `query_busy_status`.

    Expects targets=[(staff_id, display_name), ...] and reuses the E-004 delegated token.
    Never fabricates free status when permission is missing, upstream fails, or an entry has an error.
    """
    if (not settings.allows(principal) or not isinstance(access_token, str) or not access_token.strip()
            or not targets or len(targets) > MAX_FREEBUSY_USERS
            or start.utcoffset() is None or end.utcoffset() is None or start >= end):
        return FreebusyResult("unavailable")
    if grant_is_current() is not True:
        return FreebusyResult("permission_denied")

    client = DwsMcpClient(settings)
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return FreebusyResult("permission_denied" if admission == "denied" else "unavailable")
    if grant_is_current() is not True:
        return FreebusyResult("permission_denied")

    identity = client.verify_self_identity(principal, access_token)
    if identity != "verified":
        return FreebusyResult("permission_denied" if identity == "denied" else "unavailable")
    if grant_is_current() is not True:
        return FreebusyResult("permission_denied")

    staff_ids = [sid for sid, _ in targets]
    arguments = {
        "userIds": staff_ids,
        "startTime": int(start.timestamp() * 1000),
        "endTime": int(end.timestamp() * 1000),
    }
    call_status, payloads = client.call_tool(
        SERVER_CALENDAR, MCP_TOOL_QUERY_BUSY, arguments, access_token, request_id=2,
    )
    if call_status != "ok" or not payloads:
        return FreebusyResult("permission_denied" if call_status == "denied" else "unavailable")
    if grant_is_current() is not True:
        return FreebusyResult("permission_denied")

    raw_rows = next(
        (obj.get("result") for obj in payloads if isinstance(obj.get("result"), list)),
        None,
    )
    if not isinstance(raw_rows, list):
        return FreebusyResult("unavailable")
    return _parse_schedule_rows(raw_rows, targets, start, end, time_zone=time_zone)


@dataclass(frozen=True)
class FreeSlot:
    start: datetime
    end: datetime

    def label(self, *, time_zone: str = "Asia/Shanghai", solo: bool = False) -> str:
        zone = ZoneInfo(time_zone)
        s = self.start.astimezone(zone)
        e = self.end.astimezone(zone)
        suffix = "本人空闲" if solo else "全员空闲"
        if s.date() == e.date():
            return f"{s:%m-%d %H:%M}–{e:%H:%M}（{suffix}）"
        return f"{s:%m-%d %H:%M}–{e:%m-%d %H:%M}（{suffix}）"


def find_free_slots(
    busy_intervals: list[BusyInterval] | tuple[BusyInterval, ...],
    *,
    target_date: date,
    duration_minutes: int,
    now_local: datetime,
    time_zone: str = "Asia/Shanghai",
    work_start_hour: int = 9,
    work_end_hour: int = 19,
    max_slots: int = 5,
    step_minutes: int = 30,
) -> list[FreeSlot]:
    """Compute non-overlapping future slots on target_date that avoid every busy interval."""
    if duration_minutes <= 0 or max_slots <= 0:
        return []
    zone = ZoneInfo(time_zone)
    duration = timedelta(minutes=duration_minutes)
    step = timedelta(minutes=max(15, step_minutes))
    advance_after_pick = max(step, min(duration, timedelta(minutes=60)))
    day_start = datetime.combine(target_date, time(work_start_hour, 0), zone)
    day_end = datetime.combine(target_date, time(work_end_hour, 0), zone)
    lunch_start = datetime.combine(target_date, time(12, 0), zone)
    lunch_end = datetime.combine(target_date, time(13, 30), zone)
    min_start = now_local.astimezone(zone)

    normalized_busy = [
        (slot.start.astimezone(zone), slot.end.astimezone(zone))
        for slot in busy_intervals
        if slot.start < slot.end
    ]

    def _is_free(start_dt: datetime, end_dt: datetime) -> bool:
        if start_dt <= min_start or end_dt > day_end:
            return False
        return all(end_dt <= b_start or start_dt >= b_end for b_start, b_end in normalized_busy)

    preferred: list[FreeSlot] = []
    lunch_fallback: list[FreeSlot] = []
    cursor = day_start
    while cursor + duration <= day_end and len(preferred) < max_slots:
        candidate_end = cursor + duration
        if _is_free(cursor, candidate_end):
            overlaps_lunch = cursor < lunch_end and candidate_end > lunch_start
            if overlaps_lunch:
                if len(lunch_fallback) < max_slots and (
                    not lunch_fallback or cursor >= lunch_fallback[-1].start + advance_after_pick
                ):
                    lunch_fallback.append(FreeSlot(cursor, candidate_end))
                cursor += step
            else:
                preferred.append(FreeSlot(cursor, candidate_end))
                cursor += advance_after_pick
        else:
            cursor += step

    if len(preferred) < max_slots:
        for slot in lunch_fallback:
            if len(preferred) >= max_slots:
                break
            if all(slot.end <= p.start or slot.start >= p.end for p in preferred):
                preferred.append(slot)
        preferred.sort(key=lambda s: s.start)
    return preferred[:max_slots]
