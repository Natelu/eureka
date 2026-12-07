"""C12 DingTalk calendar freebusy query (DWS Calendar MCP + OpenAPI) and staffId-to-unionId mapping."""
from dataclasses import dataclass
from datetime import date, datetime, time
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, SERVER_CALENDAR,
)
from eureka.integrations.dingtalk.reply import ORIGIN

USER_GET_URL = "https://oapi.dingtalk.com/topapi/v2/user/get"
REQUIRED_FREEBUSY_SCOPE = "Calendar.EventSchedule.Read"
MCP_TOOL_QUERY_BUSY = "query_busy_status"
MAX_FREEBUSY_USERS = 20


@dataclass(frozen=True)
class BusyInterval:
    start: datetime
    end: datetime
    status: str = "BUSY"
    is_all_day: bool = False


@dataclass(frozen=True)
class AttendeeFreebusy:
    union_id: str
    name: str
    status: str  # "free", "busy", "unknown"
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
    required_scope: str | None = None

    def summary_line(self, *, time_zone: str = "Asia/Shanghai") -> str:
        """Render a concise, honest Chinese freebusy summary for the confirmation card."""
        if self.status == "permission_denied":
            scope_hint = f"（缺少 {self.required_scope} 权限）" if self.required_scope else "（未开通忙闲查询权限）"
            return f"未能查询参会人忙闲{scope_hint}，请注意自行确认参会人时间"
        if self.status != "ok" or not self.attendees:
            return "忙闲查询服务暂不可用，未能核验参会人忙闲，请注意自行确认"

        zone = ZoneInfo(time_zone)
        busy_parts: list[str] = []
        unknown_names: list[str] = []
        free_count = 0
        for item in self.attendees:
            if item.status == "free":
                free_count += 1
            elif item.status == "busy":
                detail = _format_busy_slots(item.busy_intervals, zone)
                busy_parts.append(f"{item.name}（{detail}）")
            else:
                unknown_names.append(item.name)

        if not busy_parts and not unknown_names and free_count == len(self.attendees):
            return "已查忙闲：所有参会人在该时段均空闲"
        segments: list[str] = []
        if busy_parts:
            segments.append("存在冲突：" + "，".join(busy_parts))
        if unknown_names:
            segments.append("未查到忙闲：" + "、".join(unknown_names))
        if free_count:
            segments.append(f"其余 {free_count} 人空闲")
        return "；".join(segments)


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
    by_uid: dict[str, dict] = {}
    for entry in raw_info:
        if isinstance(entry, dict) and isinstance(entry.get("userId"), str) and entry["userId"].strip():
            by_uid[entry["userId"]] = entry

    results: list[AttendeeFreebusy] = []
    for uid, name in targets:
        entry = by_uid.get(uid)
        if entry is None or entry.get("error"):
            results.append(AttendeeFreebusy(uid, name, "unknown"))
            continue
        items = entry.get("scheduleItems")
        if items is None:
            items = []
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

    Expects targets=[(staff_id, display_name), ...] and reuses the E-004 delegated token
    without requiring the OpenAPI Calendar.EventSchedule.Read app scope.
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


def query_freebusy(
    *,
    requester_union_id: str,
    access_token: str,
    targets: list[tuple[str, str]],
    start: datetime,
    end: datetime,
    grant_is_current,
    time_zone: str = "Asia/Shanghai",
) -> FreebusyResult:
    """Query DingTalk calendar freebusy via OpenAPI querySchedule for targets=[(union_id, display_name), ...].

    Never fabricates free status when permission is missing, upstream fails, or an entry has an error.
    """
    if (not requester_union_id or not access_token or not targets
            or len(targets) > MAX_FREEBUSY_USERS
            or start.utcoffset() is None or end.utcoffset() is None or start >= end):
        return FreebusyResult("unavailable")
    if grant_is_current() is not True:
        return FreebusyResult("permission_denied")

    path = f"/v1.0/calendar/users/{quote(requester_union_id, safe='')}/querySchedule"
    user_ids = [uid for uid, _ in targets]
    try:
        resp = requests.post(
            ORIGIN + path,
            headers={"x-acs-dingtalk-access-token": access_token, "Content-Type": "application/json"},
            json={
                "userIds": user_ids,
                "startTime": start.isoformat(),
                "endTime": end.isoformat(),
            },
            timeout=(3, 10), allow_redirects=False,
        )
    except requests.RequestException:
        return FreebusyResult("unavailable")

    if grant_is_current() is not True:
        return FreebusyResult("permission_denied")

    try:
        body = resp.json()
    except ValueError:
        body = None

    if resp.status_code in (401, 403):
        required_scope = REQUIRED_FREEBUSY_SCOPE
        if isinstance(body, dict):
            detail = body.get("accessdenieddetail")
            if isinstance(detail, dict) and isinstance(detail.get("requiredScopes"), list) and detail["requiredScopes"]:
                first = detail["requiredScopes"][0]
                if isinstance(first, str) and first.strip():
                    required_scope = first.strip()
        return FreebusyResult("permission_denied", required_scope=required_scope)

    if resp.status_code != 200 or not isinstance(body, dict):
        return FreebusyResult("unavailable")

    raw_info = body.get("scheduleInformation")
    if not isinstance(raw_info, list):
        return FreebusyResult("unavailable")
    return _parse_schedule_rows(raw_info, targets, start, end, time_zone=time_zone)
