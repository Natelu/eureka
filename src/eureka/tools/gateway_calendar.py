"""Calendar read, modification matching, batch card building, and write dispatch."""
from datetime import date, datetime, time, timedelta, timezone
from time import monotonic
from zoneinfo import ZoneInfo

from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult, _event
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.calendar_freebusy import (
    CONFLICT_NOTE_PREFIX, POSSIBLE_CONFLICT_NOTE_PREFIX,
    AttendeeFreebusy, FreebusyResult, MAX_FREEBUSY_USERS, query_freebusy_dws_mcp, resolve_staff_union_ids, with_reschedule_overlap,
)
from eureka.integrations.dingtalk.calendar_write import (
    _attendee_ids, _is_organizer, calendar_meeting_guard, calendar_participant_guard, fetch_calendar_event_detail,
)
from eureka.integrations.dingtalk.dws_contacts import DwsContactMcpSource, resolve_contact_search
from eureka.integrations.dingtalk.oauth import resolve_attendee_staff_ids
from eureka.tasks.batch_selection import (
    BatchOption, BatchSelectionSpec, MAX_BATCH_ITEMS, build_form_card_update, process_calendar_batch,
)
from eureka.tasks.calendar_jobs import process_calendar_write
from eureka.tasks.calendar_request import MAX_ATTENDEES, parse_calendar_request, serialize_calendar_request
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_contacts import resolve_named_staff
from eureka.tools.participant_selection import participant_clarification
from eureka.tools.gateway_delegated import gateway_dep
from eureka.workplace.query import DateRange

CALENDAR_TODAY_TOOL = "workplace.calendar.today"
CALENDAR_RANGE_TOOL = "workplace.calendar.list_events"
MAX_CALENDAR_DAYS = 14
RESCHEDULE_BUSY_PREVIEW_SECONDS = 35


def read_today_calendar(conn, oauth, lease, *, pilot_actor, day=None, expected_ref=None):
    """Use the private task's actor and a server-defined day for the calendar tool."""
    if day is None:
        day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return read_calendar_range(conn, oauth, lease, day, day, pilot_actor=pilot_actor, expected_ref=expected_ref)


def read_calendar_range(conn, oauth, lease, start_date, end_date, *, pilot_actor, expected_ref=None):
    """Use the private task's actor and a bounded Asia/Shanghai inclusive date range."""
    if (type(start_date) is not date or type(end_date) is not date
            or start_date > end_date or (end_date - start_date).days >= MAX_CALENDAR_DAYS):
        raise ValueError("expected a bounded calendar date range")
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    zone = ZoneInfo("Asia/Shanghai")
    start = datetime.combine(start_date, time.min, zone)
    end = datetime.combine(end_date + timedelta(days=1), time.min, zone)
    dates = DateRange(start.astimezone(timezone.utc), end.astimezone(timezone.utc), zone.key)
    pilot_fn = gateway_dep("read_calendar_pilot", read_calendar_pilot)
    return pilot_fn(conn, oauth, principal, dates, pilot_actor=pilot_actor, expected_ref=expected_ref)


def read_calendar_pilot(conn, oauth, principal, dates, *, pilot_actor, expected_ref=None):
    """Read the approved employee's main calendar using their delegated credential."""
    if (principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return CalendarResult("denied")
    resolve_fn = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_fn(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                        admitted=True, expected_ref=expected_ref)
    if source is None:
        return CalendarResult("unavailable")
    return source.list_events(principal, dates)


def read_own_calendar_detail(conn, oauth, lease, event_ref, *, pilot_actor, expected_ref):
    """Return only the permitted detail fields for an exact, verified primary-calendar event."""
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if (oauth is None or not expected_ref
            or principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return {"status": "denied"}
    resolve_fn = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_fn(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                        admitted=True, expected_ref=expected_ref)
    if source is None or source.credential_ref != expected_ref:
        return {"status": "unavailable"}
    fetch = gateway_dep("fetch_calendar_event_detail", fetch_calendar_event_detail)
    try:
        body = fetch(source, event_ref)
        if (not isinstance(body, dict) or body.get("id") != event_ref
                or str(body.get("status", "")).strip().casefold() in {"cancelled", "canceled"}):
            return {"status": "unavailable"}
        event = _event(body)
    except (ValueError, KeyError, TypeError, OverflowError):
        return {"status": "unavailable"}

    def clean(value):
        return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:100] if isinstance(value, str) else ""

    location, attendees = body.get("location"), body.get("attendees")
    names = [clean(row.get("displayName")) for row in attendees[:10]
             if isinstance(row, dict)] if isinstance(attendees, list) else []
    return {"status": "ok", "title": clean(event.summary),
            "time": _format_event_window(event, ZoneInfo("Asia/Shanghai")),
            "location": clean(location.get("displayName") if isinstance(location, dict) else location),
            "names": [name for name in names if name]}


def read_video_meeting_join_info(conn, oauth, lease, event_ref, *, pilot_actor, expected_ref):
    """Return verified DingTalk conference ID and join URL for an exact primary-calendar event."""
    from eureka.tools.video_meetings import join_information

    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if (oauth is None or not expected_ref
            or principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return {"status": "denied"}
    resolve_fn = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_fn(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                        admitted=True, expected_ref=expected_ref)
    if source is None or source.credential_ref != expected_ref:
        return {"status": "unavailable"}
    fetch = gateway_dep("fetch_calendar_event_detail", fetch_calendar_event_detail)
    try:
        body = fetch(source, event_ref)
        if (not isinstance(body, dict) or body.get("id") != event_ref
                or str(body.get("status", "")).strip().casefold() in {"cancelled", "canceled"}):
            return {"status": "unavailable"}
        event = _event(body)
    except (ValueError, KeyError, TypeError, OverflowError):
        return {"status": "unavailable"}

    def clean(value):
        return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:100] if isinstance(value, str) else ""

    return {
        "status": "ok",
        "title": clean(event.summary),
        "time": _format_event_window(event, ZoneInfo("Asia/Shanghai")),
        "join": join_information(body),
    }


def run_calendar_pilot(conn, oauth, pilot):
    """Run only the fixed calendar workflow with the configured installation and employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal, _plan, *, expected_ref=None):
        resolve_fn = gateway_dep("resolve_own_calendar", resolve_own_calendar)
        return resolve_fn(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                          admitted=(principal.scope[:2] == (tenant, installation)
                                    and actor_admitted(principal.actor, pilot.actor)),
                          **({"expected_ref": expected_ref} if expected_ref is not None else {}))

    return process_calendar_write(conn, tenant, installation, pilot.cipher, resolve, pilot_actor=pilot.actor,
                                  session_cipher=oauth.cipher)


MAX_DOC_CARD_SELECTIONS = 3


def run_calendar_batch_pilot(conn, oauth, pilot=None, *, todo_pilot=None, dws_mcp=None,
                             doc_cipher=None, doc_summarizer=None, sender=None):
    """Run one confirmed batch selection job (calendar, meeting attendees, todos, or doc_read)."""
    from eureka.tasks.doc_read_reply import format_doc_read_reply
    from eureka.tools.gateway_documents import parse_doc_selection_payload, read_my_doc_by_query
    from eureka.tools.gateway_meeting import build_confirmed_meeting_request
    from eureka.tools.gateway_todo import make_todo_dws_resolver, make_todo_open_resolver

    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    resolve_calendar = None
    handoff_meeting = None
    if pilot is not None:
        def resolve_calendar(principal, _plan):
            resolve_fn = gateway_dep("resolve_own_calendar", resolve_own_calendar)
            return resolve_fn(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                              admitted=principal.scope[:2] == (tenant, installation) and actor_admitted(principal.actor, pilot.actor))

        def handoff_meeting(db_conn, principal, base_request_json, combined_staff, *, on_step=None):
            if principal.scope[:2] != (tenant, installation) or not actor_admitted(principal.actor, pilot.actor):
                return "notice", "当前员工未获得会议邀请试点授权。"
            return build_confirmed_meeting_request(
                db_conn, oauth, principal, base_request_json, combined_staff,
                dws_mcp=dws_mcp, on_step=on_step,
            )

    resolve_todo_open = make_todo_open_resolver(conn, oauth, todo_pilot.actor) if todo_pilot is not None else None
    resolve_todo_dws = make_todo_dws_resolver(conn, oauth, dws_mcp, todo_pilot.actor) if todo_pilot is not None else None

    resolve_doc_read = None
    doc_actors = dws_mcp.actors if (dws_mcp is not None and dws_mcp.doc_search_enabled) else None
    if doc_cipher is not None and dws_mcp is not None and dws_mcp.doc_search_enabled:
        def resolve_doc_read(db_conn, lease, principal, credential_ref, selected_items, *, on_step=None):
            if not dws_mcp.allows_doc_search(principal):
                msg = "读取文档正文需要有效的个人授权，请检查权限或发送 /authorize。"
                return msg, msg, "FAILED"
            chosen = selected_items[:MAX_DOC_CARD_SELECTIONS]
            sections: list[str] = []
            titles: list[str] = []
            any_ok = False
            any_summarized = False
            for idx, item in enumerate(chosen, start=1):
                try:
                    spec_data = parse_doc_selection_payload(item.request_json)
                except ValueError:
                    sections.append(f"无法读取「{item.label}」：文档参数无效。")
                    continue
                want_summary = (
                    bool(spec_data.get("summarize"))
                    and not spec_data["content_keyword"]
                    and dws_mcp.allows_doc_summary(principal)
                    and doc_summarizer is not None
                )
                if on_step is not None and len(chosen) > 1:
                    verb = "总结" if want_summary else "读取"
                    on_step(f"{verb}第 {idx}/{len(chosen)} 篇文档：{spec_data['name']}")
                card_progress = None
                if (want_summary and sender is not None
                        and callable(getattr(sender, "send_private_progress", None))
                        and callable(getattr(sender, "recall_private_messages", None))):
                    from eureka.agent.doc_summary import DocSummaryProgressTracker
                    card_progress = DocSummaryProgressTracker(sender, principal.actor)
                try:
                    outcome = read_my_doc_by_query(
                        db_conn, oauth, lease, spec_data["query"],
                        node_id=spec_data["node_id"],
                        content_keyword=spec_data["content_keyword"] or None,
                        summarize=want_summary,
                        summary_focus=spec_data.get("summary_focus") or None,
                        summarizer=doc_summarizer if want_summary else None,
                        on_progress=(
                            (lambda msg: card_progress.update(
                                msg, force=any(t in msg for t in ("正在读取", "已读取", "综合生成", "整理并发送")),
                            ))
                            if card_progress is not None else None
                        ),
                        dws_mcp=dws_mcp, credential_ref=credential_ref,
                    )
                finally:
                    if card_progress is not None:
                        card_progress.recall_all()
                authorized = outcome.status not in ("denied", "unavailable")
                if authorized:
                    any_ok = True
                if want_summary and getattr(outcome, "summary", None) is not None:
                    any_summarized = True
                sections.append(format_doc_read_reply(outcome, authorized=authorized))
                titles.append(outcome.doc.name if outcome.doc is not None else spec_data["name"])
            if len(selected_items) > MAX_DOC_CARD_SELECTIONS:
                sections.append(f"（单次最多同时读取 {MAX_DOC_CARD_SELECTIONS} 篇文档，已按勾选顺序读取前 {MAX_DOC_CARD_SELECTIONS} 篇。）")
            body = "\n\n────────────\n\n".join(sections) if sections else "未能读取所选文档，请稍后重试。"
            if len(titles) == 1:
                result_noun = "总结" if any_summarized else "正文"
                card_summary = f"已选定「{titles[0]}」，{result_noun}已发送至下方。" if any_ok else f"未能读取「{titles[0]}」，详情见下方提示。"
            else:
                card_summary = (
                    f"已选定 {len(chosen)} 篇文档，结果已发送至下方。"
                    if any_ok else "所选文档未能读取，详情见下方提示。"
                )
            return card_summary, body, ("SUCCEEDED" if any_ok else "FAILED")

    on_batch_progress = None
    if sender is not None and callable(getattr(sender, "update_form_card", None)):
        def on_batch_progress(batch_id, description: str, button_text: str):
            try:
                sender.update_form_card(
                    out_track_id=str(batch_id),
                    card_param_map=build_form_card_update(
                        card_status="submitted",
                        description=description,
                        button_text=button_text,
                    ),
                )
            except Exception:
                pass

    return process_calendar_batch(
        conn, tenant, installation,
        pilot.cipher if pilot is not None else None,
        resolve_calendar,
        pilot_actor=pilot.actor if pilot is not None else None,
        resolve_meeting_handoff=handoff_meeting,
        on_batch_progress=on_batch_progress,
        todo_cipher=todo_pilot.cipher if todo_pilot is not None else None,
        todo_pilot_actor=todo_pilot.actor if todo_pilot is not None else None,
        resolve_todo_open_source=resolve_todo_open,
        resolve_todo_dws_source=resolve_todo_dws,
        doc_cipher=doc_cipher if doc_actors else None,
        doc_actors=doc_actors,
        resolve_doc_read=resolve_doc_read,
    )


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


def _reschedule_busy_note(source, oauth, dws_mcp, staff_cache, deadline, match, detail, payload):
    if dws_mcp is None or not dws_mcp.allows(source.principal):
        return FreebusyResult("permission_denied").summary_line()
    if monotonic() >= deadline:
        return FreebusyResult("unavailable").summary_line()

    guests = {}
    for row in detail["attendees"]:
        if row.get("self") is True or row["id"] == source.calendar_user_id:
            continue
        name = row.get("displayName")
        if isinstance(name, str):
            name = " ".join("".join(ch if ch.isprintable() else " " for ch in name).split())[:60]
        else:
            name = ""
        guests.setdefault(row["id"], name or f"参会人 {len(guests) + 1}")

    preview_guests = list(guests.items())[:MAX_FREEBUSY_USERS]
    unmapped = [uid for uid, _ in preview_guests if uid not in staff_cache]
    if unmapped:
        resolved = resolve_attendee_staff_ids(oauth.client_id, oauth.client_secret, unmapped,
                                             grant_is_current=source.grant_is_current, deadline=deadline)
        staff_cache.update({uid: resolved.get(uid) for uid in unmapped})

    targets = []
    unknown = []
    seen = {source.principal.actor}
    for uid, name in preview_guests:
        staff_id = staff_cache[uid]
        if not staff_id or staff_id in seen:
            unknown.append(AttendeeFreebusy(uid, name, "unknown"))
            continue
        targets.append((staff_id, name))
        seen.add(staff_id)
    if len(guests) > MAX_FREEBUSY_USERS:
        unknown.append(AttendeeFreebusy("", f"另有 {len(guests) - MAX_FREEBUSY_USERS} 位参会人", "unknown"))
    if not targets:
        return FreebusyResult("ok", tuple(unknown)).summary_line()
    if monotonic() >= deadline:
        return FreebusyResult("unavailable").summary_line()

    start, end = (datetime.fromisoformat(payload[key]) for key in ("start", "end"))
    query = gateway_dep("query_freebusy_dws_mcp", query_freebusy_dws_mcp)
    result = query(principal=source.principal, settings=dws_mcp, access_token=source.access_token,
                   targets=targets, start=start, end=end, grant_is_current=source.grant_is_current,
                   time_zone=payload["time_zone"])
    result = with_reschedule_overlap(result, start, end, match.start, match.end)
    result = FreebusyResult(result.status, result.attendees + tuple(unknown))
    if result.status == "ok" and result.attendees and all(item.status == "free" for item in result.attendees):
        return "已查忙闲：其他参会人在新时段均有空"
    return result.summary_line(time_zone=payload["time_zone"])


def _build_modification_payload(source, match, detail: dict | None, spec: dict, zone: ZoneInfo,
                                *, single_day: bool = False, check_freebusy=None) -> tuple[str, str, bool] | None:
    """Build the validated draft, card label and meeting marker for one editable event."""
    if detail is None or detail.get("status") == "cancelled" or detail.get("recurrence") or detail.get("seriesMasterId"):
        return None
    organizer = detail.get("organizer")
    if isinstance(organizer, dict) and (organizer.get("self") is False or (
        "id" in organizer and organizer["id"] != source.calendar_user_id
    )):
        return None
    attendees = detail.get("attendees")
    if not isinstance(attendees, list):
        return None
    meeting_guard = None
    if any(not isinstance(a, dict) or a.get("self") is not True for a in attendees):
        meeting_guard = calendar_meeting_guard(source, detail)
        if meeting_guard is None or _event(detail) != match:
            return None
        if spec["action"] == "update" and (
            not isinstance(match.start, datetime)
            or not ({"offset_minutes", "new_start_at", "new_online_meeting", "new_location", "new_description"} & spec.keys())
            or {"new_summary", "new_is_all_day"} & spec.keys()
        ):
            return None

    orig_summary = "".join(c if c.isprintable() else " " for c in match.summary)[:120].strip() or "未命名日程"
    orig_time_text = _format_event_window(match, zone)
    compact_time = _format_compact_window(match, zone, single_day=single_day)
    meeting_label = f"（另有 {meeting_guard['count']} 位参会人）" if meeting_guard else ""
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
        if meeting_guard:
            payload["meeting_guard"] = meeting_guard
        return serialize_calendar_request(payload), f"{compact_time} {orig_summary[:50]}{meeting_label}", bool(meeting_guard)

    payload: dict = {
        "action": "update",
        "event_id": match.ref,
        "original_summary": orig_summary,
        "original_time_text": orig_time_text,
        "summary": spec.get("new_summary") or orig_summary,
    }
    if meeting_guard:
        payload["meeting_guard"] = meeting_guard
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
    if spec.get("new_online_meeting") is True:
        payload["online_meeting"] = True
        change_notes.append("钉钉视频会议")

    suffix = f" → {' '.join(change_notes)}" if change_notes else ""
    label = f"{compact_time} {orig_summary[:24]}{meeting_label}{suffix}"
    if meeting_guard and check_freebusy is not None:
        note = check_freebusy(match, detail, payload)
        payload["freebusy_note"] = note
        brief = note if len(note) <= 95 else f"{note[:94]}…"
        if note.startswith("已查忙闲："):
            brief = "其他参会人有空"
        if note.startswith((CONFLICT_NOTE_PREFIX, POSSIBLE_CONFLICT_NOTE_PREFIX)):
            label = f"⚠️ {label}｜{brief}"
        else:
            label = f"{label}｜{brief}"
    return serialize_calendar_request(payload), label, bool(meeting_guard)


def _resolve_participant_change(source, oauth, match, detail, spec, attendee_names, selected_staff, dws_mcp, zone):
    action = spec["action"]
    if not _is_organizer(source, detail) or detail.get("recurrence") or detail.get("seriesMasterId"):
        return "notice", "仅可修改由本人组织且非重复的日程。"
    ids = _attendee_ids(source, detail)
    if ids is None or _event(detail) != match or source.grant_is_current() is not True:
        return "notice", "会议详情不完整或已变化，请重新查询。"
    # Participant changes use the current employee's visible directory and never
    # trust names/raw IDs from the model or substitute stale selected contacts.
    if not dws_mcp or not dws_mcp.allows(source.principal):
        return "denied", "参会人身份核验缺少通讯录授权。"
    if not attendee_names:
        return "notice", "请明确需要添加或移除的参会人姓名。"
    contact_source = DwsContactMcpSource(
        source.principal, dws_mcp, source.access_token, source.grant_is_current, source.credential_ref,
    )
    matches = resolve_named_staff(contact_source, source.principal, attendee_names,
                                  lookup=resolve_contact_search, selected_staff=selected_staff)
    if matches.error:
        return "notice", "未能核验参会人身份，请检查个人授权或稍后重试。"
    if matches.ambiguous and not (matches.missing or matches.partial):
        clarification = participant_clarification(spec, match, matches)
        if clarification is not None:
            return "clarify_participants", clarification
    if matches.missing or matches.ambiguous or matches.partial:
        lines = ["未唯一核验所有参会人，未生成确认卡。请补充准确姓名或部门："]
        for name, candidates in matches.ambiguous:
            labels = [f"{c.label}（{c.hint or '未显示部门信息'}）" for c in candidates[:5]]
            lines.append(f"{name}：" + "、".join(labels))
        if matches.missing:
            lines.append("未找到：" + "、".join(matches.missing))
        return "notice", "\n".join(lines)
    if not matches.staff or len(matches.staff) > MAX_ATTENDEES or source.grant_is_current() is not True:
        return "notice", "未能核验参会人名单，请重新发起。"
    staff = matches.staff
    mapper = gateway_dep("resolve_staff_union_ids", resolve_staff_union_ids)
    mapped = mapper(oauth.client_id, oauth.client_secret, [item["staff_id"] for item in staff])
    if not mapped or source.grant_is_current() is not True or any(not mapped.get(item["staff_id"]) for item in staff):
        return "notice", "暂时无法核验所有参会人的钉钉身份，未生成确认卡。"
    attendees = [
        {"union_id": mapped[item["staff_id"]], "name": item["name"],
         **({"hint": item["hint"]} if item.get("hint") else {})}
        for item in staff
    ]
    if len({a["union_id"] for a in attendees}) != len(attendees):
        return "notice", "参会人身份存在重复，无法可靠核验。"
    if source.calendar_user_id in {a["union_id"] for a in attendees}:
        return "notice", "不能添加或移除会议组织者本人。"
    incorrect = [a["name"] for a in attendees
                 if (a["union_id"] in ids) == (action == "add_attendees")]
    if incorrect:
        note = "已经是参会人" if action == "add_attendees" else "不在参会名单中"
        return "notice", "、".join(incorrect) + f"：{note}。未进行本次更改。"
    guard = calendar_participant_guard(source, detail, action, attendees)
    if guard is None:
        return "notice", "仅可修改由本人组织、参会人完整且非重复的日程。"
    summary = " ".join(match.summary.split())[:120] or "未命名日程"
    payload = {
        "action": action, "event_id": match.ref, "summary": summary, "original_summary": summary,
        "original_time_text": _format_event_window(match, zone), "attendees": attendees,
        "participant_guard": guard,
    }
    if isinstance(match.start, datetime) and isinstance(match.end, datetime):
        payload.update(is_all_day=False, start=match.start.astimezone(zone).isoformat(timespec="seconds"),
                       end=match.end.astimezone(zone).isoformat(timespec="seconds"), time_zone=zone.key)
    else:
        payload.update(is_all_day=True, start_date=match.start.isoformat(), end_date=match.end.isoformat())
    location = detail.get("location")
    if isinstance(location, dict) and isinstance(location.get("displayName"), str):
        name = " ".join(location["displayName"].split())[:120]
        if name:
            payload["original_location"] = name
    try:
        return "proposal", serialize_calendar_request(payload)
    except ValueError:
        return "notice", "会议或参会人参数无法校验，未生成确认卡。"


def resolve_calendar_modification(conn, oauth, lease, spec: dict, *, pilot_actor, form_card_enabled=False,
                                  dws_mcp=None, expected_ref=None, attendee_names=(), selected_staff=None):
    """Locate editable event(s) on the requester's main calendar and build a single or batch confirmation draft."""
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if (principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return "denied", "当前未启用日程修改/取消试点，或缺少有效个人授权。"
    resolve_fn = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_fn(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret, admitted=True,
                        **({"expected_ref": expected_ref} if expected_ref is not None else {}))
    if source is None or (expected_ref is not None and source.credential_ref != expected_ref):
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

    participant_action = spec.get("action") in ("add_attendees", "remove_attendees")
    if (spec.get("select_one") or participant_action) and result.status == "partial":
        return "notice", "日程查询结果不完整，无法可靠地确定修改对象，请缩小日期范围后重试。"

    query = (spec.get("target_summary") or "").strip()
    generic_terms = frozenset({"会议", "日程", "安排", "活动", "约会", "那个会", "这个会", "所有日程", "全部日程", "所有会议", "全部会议", "event", "meeting"})
    allowed_refs = spec.get("context_refs")
    candidates = [ev for ev in result.events if allowed_refs is None or ev.ref in allowed_refs]
    if allowed_refs is not None and {ev.ref for ev in candidates} != set(allowed_refs):
        return "notice", "刚才查询的日程已变更，请重新查询后再修改。"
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

    detail_fn = gateway_dep("fetch_calendar_event_detail", fetch_calendar_event_detail)
    deadline = monotonic() + RESCHEDULE_BUSY_PREVIEW_SECONDS
    staff_cache = {}

    def check_freebusy(match, detail, payload):
        return _reschedule_busy_note(source, oauth, dws_mcp, staff_cache, deadline, match, detail, payload)

    if len(matches) > 1:
        if not form_card_enabled or participant_action:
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
        unavailable_details = 0
        has_meetings = False
        single_day = start_day == end_day
        for ev in matches[:MAX_BATCH_ITEMS]:
            detail = detail_fn(source, ev.ref)
            built = _build_modification_payload(source, ev, detail, spec, zone, single_day=single_day,
                                                check_freebusy=check_freebusy)
            if built is None:
                skipped += 1
                if detail is None:
                    unavailable_details += 1
                continue
            req_json, label, is_meeting = built
            has_meetings |= is_meeting
            options.append(BatchOption(index=f"opt_{len(options) + 1}", label=label, request_json=req_json))
        if not options:
            examined = f"检查了前 {MAX_BATCH_ITEMS} 条日程" if len(matches) > MAX_BATCH_ITEMS else "检查了匹配的日程"
            if unavailable_details == skipped:
                return "notice", f"在 {span_label} {examined}，暂时无法核实这些日程的详情，请稍后重试。"
            return "notice", (f"在 {span_label} {examined}，其中没有可执行本次操作的日程。多人会议须由本人组织、"
                              "核实参会人且为非重复日程，支持改期或取消。")
        if spec.get("select_one"):
            return "batch", BatchSelectionSpec(
                kind="calendar_target",
                title="请选择要修改的一场会议",
                description="请只勾选一项。选定后将收到包含修改详情的确认卡片。",
                field_label="会议",
                items=tuple(options),
            )
        if len(options) == 1:
            return "proposal", options[0].request_json
        action_verb = "取消" if spec["action"] == "delete" else "修改"
        kind = "calendar_delete" if spec["action"] == "delete" else "calendar_update"
        notes = []
        if skipped:
            notes.append(f"已自动跳过 {skipped} 条无法核验或不适用于本次操作的日程")
        if len(matches) > MAX_BATCH_ITEMS:
            notes.append(f"仅展示前 {MAX_BATCH_ITEMS} 条")
        if has_meetings:
            notes.append("钉钉会向所选会议的参会人发送取消通知" if spec["action"] == "delete"
                         else "所选会议将在原日程上改期并保留参会人")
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
    detail = detail_fn(source, match.ref)
    if detail is None or detail.get("status") == "cancelled":
        return "notice", f"未能核实日程「{match.summary}」的最新详情（可能已被取消），请刷新日历后重试。"
    if participant_action:
        try:
            return _resolve_participant_change(source, oauth, match, detail, spec, attendee_names, selected_staff, dws_mcp, zone)
        except (ValueError, TypeError, KeyError, OverflowError):
            return "notice", "会议详情无法可靠核验，未生成确认卡。"
    built = _build_modification_payload(source, match, detail, spec, zone, check_freebusy=check_freebusy)
    if built is None:
        if not isinstance(match.start, datetime) and "offset_minutes" in spec:
            return "notice", f"日程「{match.summary}」为全天日程，请直接指定新日期。"
        return "notice", (f"日程「{match.summary}」无法执行本次操作。多人会议须由本人组织、"
                          "核实其他参与人且为非重复日程，支持改期或取消。")
    return "proposal", built[0]
