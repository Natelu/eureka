"""Static delegated tool dispatch with trusted task routing."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import (
    PROVIDER_TODO_MCP, mcp_grant_is_current, read_active_mcp_grant, update_refreshed_mcp_grant,
)
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.calendar_write import fetch_calendar_event_detail
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.oauth import (
    AuthorizationRejected, AuthorizationUnavailable, resolve_employee_union_id,
)
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck, check_self_profile
from eureka.integrations.dingtalk.todo import OwnTodoSource, TodoListResult
from eureka.integrations.dingtalk.todo_mcp import TodoMcpSource, refresh_todo_mcp_token
from eureka.tasks.batch_selection import (
    BatchOption, BatchSelectionSpec, MAX_BATCH_ITEMS, process_calendar_batch,
)
from eureka.tasks.calendar_jobs import process_calendar_write
from eureka.tasks.calendar_request import parse_calendar_request, serialize_calendar_request
from eureka.tasks.leases import profile_subject
from eureka.tasks.todo_jobs import process_todo_write
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import SearchRequest, SearchResult, SearchScope, retrieve

CALENDAR_TODAY_TOOL = "workplace.calendar.today"
CALENDAR_RANGE_TOOL = "workplace.calendar.list_events"
TODO_LIST_TOOL = "workplace.todo.list_tasks"
SELF_PROFILE_TOOL = "workplace.people.self_profile"
MAX_CALENDAR_DAYS = 14


@dataclass(frozen=True)
class ReadResult:
    check: ProfileCheck
    credential_ref: UUID | None = field(default=None, repr=False)


def invoke(conn, lease, tool_id, arguments, *, version, admitted_scopes, cipher):
    if (tool_id != SELF_PROFILE_TOOL or type(version) is not int or version != 1
            or SELF_PROFILE_SCOPE not in admitted_scopes):
        return ReadResult(ProfileCheck("Unsupported"))
    if not isinstance(arguments, dict) or arguments:
        return ReadResult(ProfileCheck("InvalidArgument"))

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
        try:
            credential_ref, token = cipher.active_credential(conn, principal)
        except PermissionError:
            return ReadResult(ProfileCheck("CredentialRevoked"))
    return ReadResult(check_self_profile(token), credential_ref)


def read_today_calendar(conn, oauth, lease, *, pilot_actor):
    """Use the private task's actor and a server-defined day for the calendar tool."""
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return read_calendar_range(conn, oauth, lease, day, day, pilot_actor=pilot_actor)


def read_calendar_range(conn, oauth, lease, start_date, end_date, *, pilot_actor):
    """Use the private task's actor and a bounded Asia/Shanghai inclusive date range."""
    if (type(start_date) is not date or type(end_date) is not date
            or start_date > end_date or (end_date - start_date).days >= MAX_CALENDAR_DAYS):
        raise ValueError("expected a bounded calendar date range")
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    zone = ZoneInfo("Asia/Shanghai")
    start = datetime.combine(start_date, time.min, zone)
    end = datetime.combine(end_date + timedelta(days=1), time.min, zone)
    dates = DateRange(start.astimezone(timezone.utc), end.astimezone(timezone.utc), zone.key)
    return read_calendar_pilot(conn, oauth, principal, dates, pilot_actor=pilot_actor)


def read_calendar_pilot(conn, oauth, principal, dates, *, pilot_actor):
    """Read the approved employee's main calendar using their delegated credential."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if not pilot_actor or principal != expected:
        return CalendarResult("denied")
    source = resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                                  admitted=True)
    if source is None:
        return CalendarResult("unavailable")
    return source.list_events(principal, dates)


def run_calendar_pilot(conn, oauth, pilot):
    """Run only the fixed calendar workflow with the configured installation and employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal, _plan):
        return resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                                    admitted=principal == Principal(tenant, installation, pilot.actor))

    return process_calendar_write(conn, tenant, installation, pilot.cipher, resolve, pilot_actor=pilot.actor)


def run_calendar_batch_pilot(conn, oauth, pilot):
    """Run one confirmed calendar batch selection job under the configured pilot."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal, _plan):
        return resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                                    admitted=principal == Principal(tenant, installation, pilot.actor))

    return process_calendar_batch(conn, tenant, installation, pilot.cipher, resolve, pilot_actor=pilot.actor)


def _format_event_window(event, zone: ZoneInfo) -> str:
    if isinstance(event.start, datetime) and isinstance(event.end, datetime):
        s_loc, e_loc = event.start.astimezone(zone), event.end.astimezone(zone)
        if s_loc.date() == e_loc.date():
            return f"{s_loc.strftime('%Y-%m-%d %H:%M')}-{e_loc.strftime('%H:%M')}"
        return f"{s_loc.strftime('%Y-%m-%d %H:%M')} 至 {e_loc.strftime('%Y-%m-%d %H:%M')}"
    last_inclusive = event.end - timedelta(days=1)
    if event.start == last_inclusive:
        return f"全天（{event.start.isoformat()}）"
    return f"全天（{event.start.isoformat()} 至 {last_inclusive.isoformat()}）"


def _format_compact_window(event, zone: ZoneInfo, *, single_day: bool) -> str:
    if isinstance(event.start, datetime) and isinstance(event.end, datetime):
        s_loc, e_loc = event.start.astimezone(zone), event.end.astimezone(zone)
        if s_loc.date() == e_loc.date():
            return f"{s_loc.strftime('%H:%M')}-{e_loc.strftime('%H:%M')}" if single_day else f"{s_loc.strftime('%m-%d %H:%M')}-{e_loc.strftime('%H:%M')}"
        return f"{s_loc.strftime('%m-%d %H:%M')}~{e_loc.strftime('%m-%d %H:%M')}"
    return _format_event_window(event, zone)


def _format_request_window(req: dict, zone: ZoneInfo) -> str:
    if req.get("is_all_day"):
        start_d, end_d = req["start"], req["end"]
        last_inclusive = end_d - timedelta(days=1)
        if start_d == last_inclusive:
            return f"全天（{start_d.isoformat()}）"
        return f"全天（{start_d.isoformat()} 至 {last_inclusive.isoformat()}）"
    s_loc, e_loc = req["start"].astimezone(zone), req["end"].astimezone(zone)
    if s_loc.date() == e_loc.date():
        return f"{s_loc.strftime('%m-%d %H:%M')}-{e_loc.strftime('%H:%M')}"
    return f"{s_loc.strftime('%m-%d %H:%M')} 至 {e_loc.strftime('%m-%d %H:%M')}"


def build_calendar_batch_create_spec(requests: tuple[str, ...]) -> BatchSelectionSpec:
    """Build a native multi-select form card spec for batch-creating 2..10 single-person events."""
    zone = ZoneInfo("Asia/Shanghai")
    options: list[BatchOption] = []
    for idx, raw in enumerate(requests[:MAX_BATCH_ITEMS], start=1):
        req = parse_calendar_request(raw)
        win = _format_request_window(req, zone)
        title = "".join(c if c.isprintable() else " " for c in req["summary"])[:60].strip() or "未命名日程"
        extras = []
        if req.get("location"):
            extras.append(req["location"][:20])
        if req.get("online_meeting"):
            extras.append("线上会议")
        suffix = f"（{' / '.join(extras)}）" if extras else ""
        options.append(BatchOption(index=f"opt_{idx}", label=f"{win} {title}{suffix}", request_json=raw))
    return BatchSelectionSpec(
        kind="calendar_create",
        title=f"批量创建日程（共 {len(options)} 项）",
        description="请勾选要创建的日程，点击下方「确定」执行：",
        field_label="请选择要创建的日程",
        items=tuple(options),
        default_all=False,
    )


def _is_editable_single_event(detail: dict | None, action: str) -> bool:
    if detail is None or detail.get("status") == "cancelled":
        return False
    attendees = detail.get("attendees")
    has_other_attendees = isinstance(attendees, list) and any(
        not isinstance(a, dict) or a.get("self") is not True for a in attendees
    )
    organizer = detail.get("organizer")
    not_organizer = isinstance(organizer, dict) and organizer.get("self") is False
    if has_other_attendees or detail.get("recurrence") or detail.get("seriesMasterId") or (
        action == "update" and not_organizer
    ):
        return False
    return True


def _build_modification_payload(match, detail: dict, spec: dict, zone: ZoneInfo,
                                *, single_day: bool = False) -> tuple[str, str] | None:
    """Build (serialized_request, concise_option_label) for one editable calendar event."""
    orig_summary = "".join(c if c.isprintable() else " " for c in match.summary)[:120].strip() or "未命名日程"
    orig_time_text = _format_event_window(match, zone)
    compact_time = _format_compact_window(match, zone, single_day=single_day)
    loc_obj = detail.get("location")
    orig_location = (
        loc_obj.get("displayName").strip()[:120]
        if isinstance(loc_obj, dict) and isinstance(loc_obj.get("displayName"), str) and loc_obj["displayName"].strip()
        else None
    )

    if spec["action"] == "delete":
        payload = {
            "action": "delete",
            "event_id": match.ref,
            "original_summary": orig_summary,
            "original_time_text": orig_time_text,
        }
        if orig_location:
            payload["original_location"] = orig_location
        return serialize_calendar_request(payload), f"{compact_time} {orig_summary[:50]}"

    payload: dict = {
        "action": "update",
        "event_id": match.ref,
        "original_summary": orig_summary,
        "original_time_text": orig_time_text,
        "summary": spec.get("new_summary") or orig_summary,
    }
    change_notes: list[str] = []
    if spec.get("new_summary"):
        change_notes.append(spec["new_summary"][:20])

    if "offset_minutes" in spec:
        if not (isinstance(match.start, datetime) and isinstance(match.end, datetime)):
            return None
        delta = timedelta(minutes=spec["offset_minutes"])
        new_start = match.start.astimezone(zone) + delta
        new_end = match.end.astimezone(zone) + delta
        payload["is_all_day"] = False
        payload["start"] = new_start.isoformat()
        payload["end"] = new_end.isoformat()
        payload["time_zone"] = zone.key
        new_win = (f"{new_start.strftime('%H:%M')}-{new_end.strftime('%H:%M')}"
                   if new_start.date() == match.start.astimezone(zone).date() and new_start.date() == new_end.date()
                   else f"{new_start.strftime('%m-%d %H:%M')}-{new_end.strftime('%H:%M')}")
        change_notes.append(new_win)
    elif spec.get("new_is_all_day") is True:
        payload["is_all_day"] = True
        payload["start_date"] = spec["new_start_date"]
        payload["end_date"] = spec["new_end_date"]
        change_notes.append("全天")
    elif "new_start_at" in spec:
        new_start = datetime.fromisoformat(spec["new_start_at"]).astimezone(zone)
        if "new_end_at" in spec:
            new_end = datetime.fromisoformat(spec["new_end_at"]).astimezone(zone)
        elif isinstance(match.start, datetime) and isinstance(match.end, datetime):
            new_end = new_start + (match.end - match.start)
        else:
            new_end = new_start + timedelta(minutes=30)
        payload["is_all_day"] = False
        payload["start"] = new_start.isoformat()
        payload["end"] = new_end.isoformat()
        payload["time_zone"] = zone.key
        change_notes.append(f"{new_start.strftime('%H:%M')}-{new_end.strftime('%H:%M')}")
    elif isinstance(match.start, datetime) and isinstance(match.end, datetime):
        orig_zone_name = detail.get("start", {}).get("timeZone") if isinstance(detail.get("start"), dict) else None
        try:
            target_zone = ZoneInfo(orig_zone_name) if isinstance(orig_zone_name, str) and orig_zone_name else zone
        except Exception:
            target_zone = zone
        payload["is_all_day"] = False
        payload["start"] = match.start.astimezone(target_zone).isoformat()
        payload["end"] = match.end.astimezone(target_zone).isoformat()
        payload["time_zone"] = target_zone.key
    else:
        payload["is_all_day"] = True
        payload["start_date"] = match.start.isoformat()
        payload["end_date"] = match.end.isoformat()

    if "new_location" in spec:
        payload["location"] = spec["new_location"]
        change_notes.append(spec["new_location"][:16])
    if "new_description" in spec:
        payload["description"] = spec["new_description"]
        change_notes.append("更新备注")

    suffix = f" → {' '.join(change_notes)}" if change_notes else ""
    return serialize_calendar_request(payload), f"{compact_time} {orig_summary[:24]}{suffix}"


def resolve_calendar_modification(conn, oauth, lease, spec: dict, *, pilot_actor, form_card_enabled=False):
    """Locate editable event(s) on the requester's main calendar and build a single or batch confirmation draft."""
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if not pilot_actor or principal != expected:
        return "denied", "当前未启用日程修改/取消试点，或缺少有效个人授权。"
    source = resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret, admitted=True)
    if source is None:
        return "notice", "暂时无法访问本人主日历，请先检查个人授权或稍后重试。"

    zone = ZoneInfo("Asia/Shanghai")
    start_day = date.fromisoformat(spec["target_start_date"])
    end_day = date.fromisoformat(spec["target_end_date"])
    dates = DateRange(
        datetime.combine(start_day, time.min, zone).astimezone(timezone.utc),
        datetime.combine(end_day + timedelta(days=1), time.min, zone).astimezone(timezone.utc),
        zone.key,
    )
    result = source.list_events(principal, dates)
    if result.status == "denied":
        return "denied", "日程读取缺少有效授权，请先发送 /authorize 重新授权。"
    if result.status == "unavailable":
        return "notice", "暂时无法读取本人主日历，请稍后重试。"

    query = (spec.get("target_summary") or "").strip()
    generic_terms = frozenset({"会议", "日程", "安排", "活动", "约会", "那个会", "这个会", "所有日程", "全部日程", "所有会议", "全部会议", "event", "meeting"})
    candidates = list(result.events)
    if query:
        query_cf = query.casefold()
        exact = [ev for ev in candidates if ev.summary.strip().casefold() == query_cf]
        matches = exact if exact else [ev for ev in candidates if query_cf in ev.summary.strip().casefold()]
        if not matches and query_cf in generic_terms:
            matches = candidates
    else:
        matches = candidates
    target_hm = spec.get("target_start_time")
    if target_hm:
        matches = [
            ev for ev in matches
            if isinstance(ev.start, datetime) and ev.start.astimezone(zone).strftime("%H:%M") == target_hm
        ]

    span_label = start_day.isoformat() if start_day == end_day else f"{start_day.isoformat()} 至 {end_day.isoformat()}"
    if not matches:
        if query and query.casefold() not in generic_terms:
            return "notice", f"在 {span_label} 的本人主日历中未找到匹配「{query}」的日程，请确认日期或标题后重试。"
        return "notice", f"在 {span_label} 的本人主日历中没有找到可操作的日程。"

    if len(matches) > 1:
        if not form_card_enabled:
            header = (f"在 {span_label} 找到多条匹配「{query}」的日程，请补充更具体的标题或开始时间后重试："
                      if query and query.casefold() not in generic_terms
                      else f"在 {span_label} 找到多条日程，请明确要操作的标题或开始时间后重试：")
            lines = [header]
            for ev in matches[:MAX_BATCH_ITEMS]:
                title = "".join(c if c.isprintable() else " " for c in ev.summary)[:100].strip() or "未命名日程"
                lines.append(f"• {_format_event_window(ev, zone)} {title}")
            return "notice", "\n".join(lines)

        options: list[BatchOption] = []
        skipped = 0
        single_day = start_day == end_day
        for ev in matches[:MAX_BATCH_ITEMS]:
            detail = fetch_calendar_event_detail(source, ev.ref)
            if not _is_editable_single_event(detail, spec["action"]):
                skipped += 1
                continue
            built = _build_modification_payload(ev, detail, spec, zone, single_day=single_day)
            if built is None:
                skipped += 1
                continue
            req_json, label = built
            options.append(BatchOption(index=f"opt_{len(options) + 1}", label=label, request_json=req_json))
        if not options:
            return "notice", f"在 {span_label} 找到的日程均包含其他参与人、非本人组织、属于重复日程或不适用于当前调整方式，暂不支持批量操作。"
        if len(options) == 1:
            return "proposal", options[0].request_json
        action_verb = "取消" if spec["action"] == "delete" else "修改"
        kind = "calendar_delete" if spec["action"] == "delete" else "calendar_update"
        notes = []
        if skipped:
            notes.append(f"已自动跳过 {skipped} 条多人/重复/不可调整日程")
        if len(matches) > MAX_BATCH_ITEMS:
            notes.append(f"仅展示前 {MAX_BATCH_ITEMS} 条")
        extra_note = f"（{'；'.join(notes)}）" if notes else ""
        return "batch", BatchSelectionSpec(
            kind=kind,
            title=f"批量{action_verb}日程（{span_label}，共 {len(options)} 项）",
            description=f"请勾选要{action_verb}的日程，点击下方按钮确认执行{extra_note}：",
            field_label=f"请选择要{action_verb}的日程",
            items=tuple(options),
            default_all=False,
        )

    match = matches[0]
    detail = fetch_calendar_event_detail(source, match.ref)
    if detail is None or detail.get("status") == "cancelled":
        return "notice", f"未能核实日程「{match.summary}」的最新详情（可能已被取消），请刷新日历后重试。"
    if not _is_editable_single_event(detail, spec["action"]):
        return "notice", f"日程「{match.summary}」包含其他参与人、非本人组织或属于重复日程，目前仅支持修改或取消本人组织的单人非重复日程。"
    built = _build_modification_payload(match, detail, spec, zone)
    if built is None:
        return "notice", f"日程「{match.summary}」为全天日程，不支持按分钟顺延/提前，请直接指定新日期。"
    return "proposal", built[0]


def search_document_pilot(conn, oauth, principal, keyword, *, admitted, pilot_actor, workspace):
    """Search a workspace selected by trusted pilot configuration using only the employee's grant."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if admitted is not True or not pilot_actor or principal != expected:
        return SearchResult("denied")
    if (not isinstance(workspace, str) or not workspace.strip() or workspace.strip() != workspace
            or not isinstance(keyword, str) or not keyword.strip()
            or not keyword.isprintable() or len(keyword.encode()) > 256):
        raise ValueError("invalid document pilot scope or keyword")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("document pilot requires its own transactions")
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        operator = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return SearchResult("denied")
    except AuthorizationUnavailable:
        return SearchResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    scope = SearchScope(*principal.scope[:2], "document", workspace)
    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    return retrieve(source, principal, SearchRequest(scope, keyword=keyword.strip()), page_budget=1, visibility_budget=4)



def recheck_document_reply(conn, oauth, principal, scope, expected_ref, items):
    """Verify node visibility again using the original employee's current grant."""
    if oauth is None or expected_ref is None or not 1 <= len(items) <= 4:
        return ()
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if ref != expected_ref:
            return ()
        operator = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
    except (PermissionError, AuthorizationUnavailable):
        return ()

    def current():
        return oauth.cipher.credential_is_current(conn, principal, ref)

    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    visible = tuple(item for item in items if source.visible(principal, item) is True)
    return visible if current() else ()


def read_todo_list(conn, oauth, lease, *, is_done=False, pilot_actor=None, todo_mcp=None):
    """Use the private task's actor to read bounded todo items (MCP personal+org when enabled, else OpenAPI org)."""
    if is_done not in (None, True, False):
        raise ValueError("expected a valid todo status filter")
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if todo_mcp is not None:
        return read_todo_mcp_pilot(conn, todo_mcp, principal, is_done=is_done)
    return read_todo_pilot(conn, oauth, principal, is_done=is_done, pilot_actor=pilot_actor)


def read_todo_mcp_pilot(conn, todo_mcp, principal, *, is_done=False):
    """Read personal + org todos in the current org via the user's OAuth 2.1 Todo MCP grant."""
    expected = Principal(todo_mcp.binding.tenant_id, todo_mcp.binding.installation_id, todo_mcp.actor)
    if principal != expected:
        return TodoListResult("denied", coverage="personal_org")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo MCP pilot requires its own transactions")
    try:
        grant = read_active_mcp_grant(conn, principal, provider=PROVIDER_TODO_MCP, cipher=todo_mcp.cipher)
    except PermissionError:
        return TodoListResult("denied", coverage="personal_org")
    if grant is None:
        return TodoListResult("denied", coverage="personal_org")

    now = datetime.now(timezone.utc)
    access_token = grant.access_token
    if grant.expires_at is None or grant.expires_at <= now + timedelta(minutes=5):
        if grant.refresh_token:
            try:
                refreshed = refresh_todo_mcp_token(todo_mcp, grant.refresh_token)
                sealed_access = todo_mcp.cipher.seal_mcp_token(
                    principal, grant.credential_ref, refreshed.access_token, kind="access",
                )
                sealed_refresh = (
                    todo_mcp.cipher.seal_mcp_token(
                        principal, grant.credential_ref, refreshed.refresh_token, kind="refresh",
                    )
                    if refreshed.refresh_token is not None else None
                )
                if not update_refreshed_mcp_grant(
                    conn, principal, provider=PROVIDER_TODO_MCP, expected_ref=grant.credential_ref,
                    new_expires_at=refreshed.expires_at, sealed_access=sealed_access,
                    sealed_refresh=sealed_refresh,
                ):
                    return TodoListResult("denied", coverage="personal_org")
                access_token = refreshed.access_token
            except AuthorizationRejected:
                return TodoListResult("denied", coverage="personal_org")
            except AuthorizationUnavailable:
                if grant.expires_at is None or grant.expires_at <= now:
                    return TodoListResult("unavailable", coverage="personal_org")
        elif grant.expires_at is None or grant.expires_at <= now:
            return TodoListResult("denied", coverage="personal_org")

    def current():
        return mcp_grant_is_current(conn, principal, provider=PROVIDER_TODO_MCP, credential_ref=grant.credential_ref)

    source = TodoMcpSource(principal, todo_mcp.resource, access_token, current, grant.credential_ref)
    return source.list_personal_todos(principal, is_done=is_done)


def read_todo_pilot(conn, oauth, principal, *, is_done=False, pilot_actor):
    """Read the admitted employee's org todo list using their active delegated credential."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if not pilot_actor or principal != expected:
        return TodoListResult("denied")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo read pilot requires its own transactions")
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        union_id = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return TodoListResult("denied")
    except AuthorizationUnavailable:
        return TodoListResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = OwnTodoSource(principal, union_id, token, current, ref)
    return source.list_org_tasks(principal, is_done=is_done)


def run_todo_pilot(conn, oauth, pilot):
    """Resolve a verified delegated binding for the sole admitted employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal):
        if principal != Principal(tenant, installation, pilot.actor):
            return None
        try:
            ref, token = oauth.cipher.active_credential(conn, principal)
            union_id = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
        except (PermissionError, AuthorizationUnavailable):
            return None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        return OwnTodoSource(principal, union_id, token, current, ref) if current() else None

    return process_todo_write(conn, tenant, installation, pilot.cipher, resolve, admitted=True, pilot_actor=pilot.actor)
