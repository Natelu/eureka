"""C12 + C13 meeting attendee resolution (reusing C05), freebusy check, and disambiguation."""
from dataclasses import replace
from datetime import datetime, time, timedelta
import json
from zoneinfo import ZoneInfo

from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.calendar_freebusy import (
    BusyInterval, FreeSlot, FreebusyResult, find_free_slots, query_freebusy_dws_mcp, resolve_staff_union_ids,
)
from eureka.integrations.dingtalk.dws_contacts import DwsContactMcpSource, resolve_contact_search
from eureka.integrations.dingtalk.dws_group_details import resolve_group_member_staff_mcp
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.batch_selection import BatchOption, BatchSelectionSpec, MAX_BATCH_ITEMS
from eureka.tasks.calendar_request import MAX_ATTENDEES, meeting_card_time, parse_calendar_request, serialize_calendar_request
from eureka.tasks.leases import _require_owner, profile_subject
from eureka.tools.gateway_contacts import resolve_named_staff
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.query import parse_query


def _meeting_window(req: dict) -> tuple[datetime, datetime, str]:
    zone_name = req.get("time_zone") or "Asia/Shanghai"
    zone = ZoneInfo(zone_name)
    if req.get("is_all_day"):
        start_dt = datetime.combine(req["start"], time.min, zone)
        end_dt = datetime.combine(req["end"], time.min, zone)
        return start_dt, end_dt, zone.key
    return req["start"], req["end"], zone.key


def _emit_step(on_step, label: str, previous_outcome: str | None = None) -> None:
    if on_step is None:
        return
    try:
        on_step(label, previous_outcome)
    except Exception:
        pass


def _freebusy_step_outcome(fb_result: FreebusyResult) -> str:
    if fb_result.status != "ok" or not fb_result.attendees:
        return "未能核验忙闲"
    busy = sum(1 for item in fb_result.attendees if item.status == "busy")
    unknown = sum(1 for item in fb_result.attendees if item.status == "unknown")
    if busy:
        return f"发现 {busy} 人时段冲突"
    if unknown:
        return f"{unknown} 人未查到忙闲"
    return "所有参会人均空闲"


def build_confirmed_meeting_request(
    conn, oauth, principal: Principal, base_request_json: str, resolved_staff: list[dict],
    *, dws_mcp=None, on_step=None, previous_outcome: str | None = None,
) -> tuple[str, str]:
    """Map resolved staff entries to unionIds, run C12 freebusy, and build canonical calendar_request JSON.

    Returns ("proposal", serialized_request_json) or ("notice", error_message).
    """
    try:
        req = parse_calendar_request(base_request_json)
    except ValueError:
        return "notice", "会议日程参数无效，请重新描述会议时间和标题。"

    resolve_cal = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_cal(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret, admitted=True)
    if source is None:
        return "notice", "未能绑定本人主日历或个人授权已失效，请检查授权后重试。"

    staff_ids = [item["staff_id"] for item in resolved_staff if isinstance(item.get("staff_id"), str)]
    _emit_step(on_step, f"核验参会人身份（{len(staff_ids)} 人）", previous_outcome)
    union_map_fn = gateway_dep("resolve_staff_union_ids", resolve_staff_union_ids)
    union_map = union_map_fn(oauth.client_id, oauth.client_secret, staff_ids)
    if union_map is None:
        return "notice", "暂时无法解析参会人的钉钉身份标识，未创建日程，请稍后重试。"

    attendees: list[dict] = []
    attendee_staff_pairs: list[tuple[str, str]] = []
    seen_uids: set[str] = set()
    for item in resolved_staff:
        staff_id = item["staff_id"]
        uid = union_map.get(staff_id)
        if not uid or uid == source.calendar_user_id or uid in seen_uids:
            continue
        seen_uids.add(uid)
        entry = {"union_id": uid, "name": item["name"]}
        if item.get("hint"):
            entry["hint"] = item["hint"]
        attendees.append(entry)
        attendee_staff_pairs.append((staff_id, item["name"]))
        if len(attendees) >= MAX_ATTENDEES:
            break

    if not attendees:
        return "notice", "未能匹配到除本人以外的其他参会人，如需创建本人单人日程请直接说明，无需指定参会人。"

    shown_names = ["本人", *(a["name"] for a in attendees[:3])]
    suffix = f" 等 {len(attendees) + 1} 人" if len(attendees) > 3 else ""
    _emit_step(on_step, f"查询参会人忙闲（{'、'.join(shown_names)}{suffix}）", f"已核验 {len(attendees)} 人")
    start_dt, end_dt, tz_name = _meeting_window(req)
    if dws_mcp is not None and dws_mcp.allows(principal):
        fb_mcp_fn = gateway_dep("query_freebusy_dws_mcp", query_freebusy_dws_mcp)
        fb_result = fb_mcp_fn(
            principal=principal,
            settings=dws_mcp,
            access_token=source.access_token,
            targets=[(principal.actor, "本人"), *attendee_staff_pairs],
            start=start_dt,
            end=end_dt,
            grant_is_current=source.grant_is_current,
            time_zone=tz_name,
        )
    else:
        fb_result = FreebusyResult("permission_denied")
    freebusy_note = fb_result.summary_line(time_zone=tz_name)
    _emit_step(on_step, "生成会议确认卡片", _freebusy_step_outcome(fb_result))

    payload: dict = {"summary": req["summary"], "is_all_day": bool(req.get("is_all_day", False))}
    if payload["is_all_day"]:
        payload["start_date"] = req["start"].isoformat()
        payload["end_date"] = req["end"].isoformat()
    else:
        payload["start"] = req["start"].isoformat()
        payload["end"] = req["end"].isoformat()
        payload["time_zone"] = tz_name
    for opt in ("description", "location", "reminder_minutes", "online_meeting"):
        if opt in req:
            payload[opt] = req[opt]
    payload["attendees"] = attendees
    payload["freebusy_note"] = freebusy_note

    try:
        serialized = serialize_calendar_request(payload)
    except ValueError:
        return "notice", "会议邀请参数校验失败，请重新核对时间和参会人。"
    return "proposal", serialized


def resolve_solo_calendar_proposal(
    conn, oauth, lease, base_request_json: str,
    *, pilot_actor, dws_mcp, expected_ref,
) -> str:
    """Best-effort freebusy conflict check on the requester's own schedule for single-person events."""
    if oauth is None or dws_mcp is None:
        return base_request_json
    try:
        req = parse_calendar_request(base_request_json)
    except ValueError:
        return base_request_json
    if req.get("freebusy_note") or req.get("action", "create") != "create":
        return base_request_json
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        actor = subject_fn(conn, lease)
    if not actor or not actor_admitted(actor, pilot_actor):
        return base_request_json
    principal = Principal(lease.tenant, lease.installation, actor)
    if not dws_mcp.allows(principal):
        return base_request_json
    resolve_cal = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_cal(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret, admitted=True)
    if source is None or (expected_ref is not None and source.credential_ref != expected_ref):
        return base_request_json
    start_dt, end_dt, tz_name = _meeting_window(req)
    fb_mcp_fn = gateway_dep("query_freebusy_dws_mcp", query_freebusy_dws_mcp)
    fb_result = fb_mcp_fn(
        principal=principal,
        settings=dws_mcp,
        access_token=source.access_token,
        targets=[(principal.actor, "本人")],
        start=start_dt,
        end=end_dt,
        grant_is_current=source.grant_is_current,
        time_zone=tz_name,
    )
    if fb_result.status != "ok":
        return base_request_json
    payload: dict = {"summary": req["summary"], "is_all_day": bool(req.get("is_all_day", False))}
    if payload["is_all_day"]:
        payload["start_date"] = req["start"].isoformat()
        payload["end_date"] = req["end"].isoformat()
    else:
        payload["start"] = req["start"].isoformat()
        payload["end"] = req["end"].isoformat()
        payload["time_zone"] = tz_name
    for opt in ("description", "location", "reminder_minutes", "online_meeting"):
        if opt in req:
            payload[opt] = req[opt]
    payload["freebusy_note"] = fb_result.summary_line(time_zone=tz_name)
    try:
        return serialize_calendar_request(payload)
    except ValueError:
        return base_request_json


def query_reschedule_free_slots(
    conn, oauth, principal: Principal,
    *, target_date, duration_minutes: int, now_local: datetime,
    attendee_staff: list[tuple[str, str]] = (),
    attendee_names: tuple[str, ...] = (),
    attendee_hints: dict[str, str] | None = None,
    dws_mcp=None, time_zone: str = "Asia/Shanghai", max_slots: int = 5,
) -> tuple[list[FreeSlot], list[dict], bool]:
    """Query DWS freebusy over target_date (and next day if needed) and return conflict-free slots.

    Returns (free_slots, resolved_staff_dicts, freebusy_verified).
    """
    if oauth is None or dws_mcp is None or not dws_mcp.allows(principal):
        return [], [], False
    resolve_cal = gateway_dep("resolve_own_calendar", resolve_own_calendar)
    source = resolve_cal(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret, admitted=True)
    if source is None:
        return [], [], False

    targets: list[tuple[str, str]] = [(principal.actor, "本人")]
    resolved_staff: list[dict] = []
    hints = attendee_hints or {}
    if attendee_staff:
        for sid, name in attendee_staff:
            if sid and sid != principal.actor:
                targets.append((sid, name))
                resolved_staff.append({"staff_id": sid, "name": name})
    elif attendee_names:
        contact_source = DwsContactMcpSource(principal, dws_mcp, source.access_token, source.grant_is_current)
        for name in attendee_names:
            try:
                query = parse_query({"kind": "person", "name": name})
                res = resolve_contact_search(contact_source, query)
            except Exception:
                continue
            matched = None
            if res.resolution.status == "unique" and res.resolution.candidates:
                matched = res.resolution.candidates[0]
            elif res.resolution.candidates and name in hints:
                narrowed = [c for c in res.resolution.candidates if c.hint == hints[name]]
                if len(narrowed) == 1:
                    matched = narrowed[0]
            if matched is not None and matched.ref and matched.ref != principal.actor:
                targets.append((matched.ref, matched.label))
                entry = {"staff_id": matched.ref, "name": matched.label}
                if matched.hint:
                    entry["hint"] = matched.hint
                resolved_staff.append(entry)

    zone = ZoneInfo(time_zone)
    fb_mcp_fn = gateway_dep("query_freebusy_dws_mcp", query_freebusy_dws_mcp)
    collected: list[FreeSlot] = []
    verified = False
    for day_offset in (0, 1):
        day = target_date + timedelta(days=day_offset)
        win_start = datetime.combine(day, time(9, 0), zone)
        win_end = datetime.combine(day, time(19, 0), zone)
        fb = fb_mcp_fn(
            principal=principal,
            settings=dws_mcp,
            access_token=source.access_token,
            targets=targets,
            start=win_start,
            end=win_end,
            grant_is_current=source.grant_is_current,
            time_zone=time_zone,
        )
        if fb.status != "ok":
            continue
        verified = True
        all_busy: list[BusyInterval] = []
        for item in fb.attendees:
            all_busy.extend(item.busy_intervals)
        slots = find_free_slots(
            all_busy, target_date=day, duration_minutes=duration_minutes,
            now_local=now_local, time_zone=time_zone, max_slots=max_slots - len(collected),
        )
        collected.extend(slots)
        if len(collected) >= 3 or len(collected) >= max_slots:
            break
    return collected[:max_slots], resolved_staff, verified


def resolve_meeting_proposal(
    conn, oauth, lease, base_request_json: str, attendee_names: tuple[str, ...],
    *, pilot_actor, dws_mcp, expected_ref, form_card_enabled: bool = False, selected_staff=None, previous=None,
) -> tuple[str, object]:
    """Resolve meeting attendee names via C05, returning ('proposal'|'batch'|'notice', payload).

    - Unique matches -> immediately check C12 freebusy and return ('proposal', calendar_request_json).
    - Ambiguous / homonym matches -> build reusable 'meeting_attendees' BatchSelectionSpec so the user picks.
    - Missing / denied / unavailable -> return clear ('notice', message) with zero writes.
    """
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if (oauth is None or dws_mcp is None or not pilot_actor or not actor_admitted(principal.actor, pilot_actor)
            or not dws_mcp.allows(principal)):
        return "error", "创建带参会人的会议日程缺少所需权限，请检查个人授权后重试。"

    try:
        req = parse_calendar_request(base_request_json)
    except ValueError:
        return "notice", "会议日程参数无效，请重新描述会议时间和标题。"

    if previous is not None and not attendee_names:
        return _replace_attendee_options(previous, base_request_json, req)

    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return "error", "个人授权已失效，请先发送 /authorize 完成授权后再试。"
    except AuthorizationUnavailable:
        return "error", "钉钉授权服务暂时不可用，请稍后重试。"

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsContactMcpSource(principal, dws_mcp, access_token, current, ref)
    matches = resolve_named_staff(source, principal, attendee_names, lookup=resolve_contact_search, selected_staff=selected_staff)
    if matches.error == "denied":
        return "error", "通讯录查找缺少有效授权，请检查权限或发送 /authorize。"
    if matches.error == "unavailable":
        return "error", "暂时无法查询本组织通讯录来确认参会人，请稍后重试。"
    fixed_attendees = matches.staff
    seen_fixed = {person["staff_id"] for person in fixed_attendees}
    ambiguous_groups, missing_names, partial_names = matches.ambiguous, matches.missing, matches.partial

    if missing_names:
        joined = "、".join(missing_names)
        return "notice", f"在当前可见的本组织通讯录中未找到以下参会人：{joined}。请核对姓名后重新发起。"

    if previous is not None:
        return _replace_attendee_options(
            previous, base_request_json, req, fixed_attendees, ambiguous_groups, partial_names,
        )

    if ambiguous_groups:
        # Build reusable multi-select form card options for user disambiguation.
        options: list[BatchOption] = []
        seen_opt_staff: set[str] = set()
        for query_name, candidates in ambiguous_groups:
            for cand in candidates:
                if cand.ref in seen_opt_staff or cand.ref in seen_fixed:
                    continue
                seen_opt_staff.add(cand.ref)
                label = f"{cand.label}（{cand.hint}）" if cand.hint else f"{cand.label}（未显示部门信息）"
                option_payload = json.dumps({
                    "meeting_request": base_request_json,
                    "fixed_attendees": fixed_attendees,
                    "candidate": {"staff_id": cand.ref, "name": cand.label, "hint": cand.hint},
                }, ensure_ascii=False, separators=(",", ":"))
                options.append(BatchOption(
                    index=f"opt_{len(options) + 1}",
                    label=label,
                    request_json=option_payload,
                ))
                if len(options) >= MAX_BATCH_ITEMS:
                    break
            if len(options) >= MAX_BATCH_ITEMS:
                break

        if not options:
            return "notice", "未能定位到可选择的参会人候选，请补充更精确的姓名或部门后重试。"

        desc_parts = [meeting_card_time(req)]
        if partial_names:
            desc_parts.append("以下仅展示部分候选。")
        desc_parts.append("勾选后点「确定」，下一步再确认创建。")
        if fixed_attendees:
            fixed_names = "、".join(
                f"{a['name']}（{a['hint']}）" if a.get("hint") else a["name"] for a in fixed_attendees
            )
            desc_parts.append(f"已唯一确认：{fixed_names}")
        desc_parts.append("想改时间直接说，例如「提前半小时」。")
        spec = BatchSelectionSpec(
            kind="meeting_attendees",
            title=f"请选择参会人：{req['summary'][:30]}",
            description="\n".join(desc_parts),
            field_label="请勾选要邀请的参会人",
            items=tuple(options),
            default_all=False,
        )
        if not form_card_enabled:
            return "notice", spec.to_fallback_text() + "\n请补充部门或完整姓名后重新发起。"
        return "batch", spec

    # All attendees uniquely resolved -> map to unionIds, check C12 freebusy, hand off to confirmation card.
    return build_confirmed_meeting_request(
        conn, oauth, principal, base_request_json, fixed_attendees,
        dws_mcp=dws_mcp,
    )


def revise_meeting_draft_request(raw, *, now, date=None, clock=None, shift=None, duration=None):
    """Edit timing on a create-only draft, preserving all other validated request fields."""
    req = parse_calendar_request(raw)
    if req.get("action", "create") != "create" or req.get("attendees"):
        raise ValueError("expected an unconfirmed meeting draft")
    changed = any(item is not None for item in (date, clock, shift, duration))
    start, end, zone_name = _meeting_window(req)
    if not changed:
        if start <= now:
            raise ValueError("past meeting")
        return raw
    if req.get("is_all_day") or (shift is not None and (date is not None or clock is not None)):
        raise ValueError("unsupported draft timing change")
    zone = ZoneInfo(zone_name)
    start = start.astimezone(zone)
    length = end - req["start"]
    start = datetime.combine(date or start.date(), clock or start.time(), zone)
    if shift is not None:
        if not 0 < abs(shift) <= 10080:
            raise ValueError("draft shift out of range")
        start += timedelta(minutes=shift)
    if duration is not None:
        if not 1 <= duration <= 720:
            raise ValueError("draft duration out of range")
        length = timedelta(minutes=duration)
    if start <= now:
        raise ValueError("past meeting")
    data = json.loads(raw) if raw.startswith("{") else {"summary": req["summary"]}
    data.update(start=start.isoformat(), end=(start + length).isoformat(), time_zone=zone_name)
    return serialize_calendar_request(data)


def _replace_attendee_options(previous, raw, req, new_fixed=(), ambiguous=(), partial=()):
    """Retain server-sealed identities; validate new colleagues through the same C05 gateway."""
    entries = [(item, json.loads(item.request_json)) for item in previous.items]
    fixed = list(entries[0][1]["fixed_attendees"])
    seen = {person["staff_id"] for person in fixed}
    seen.update(data["candidate"]["staff_id"] for _, data in entries)
    before = len(fixed), len(entries)
    for person in new_fixed:
        if person["staff_id"] not in seen:
            fixed.append(person)
            seen.add(person["staff_id"])
    for _, candidates in ambiguous:
        for person in candidates:
            if person.ref in seen:
                continue
            seen.add(person.ref)
            entries.append((BatchOption(
                index=f"opt_{len(entries) + 1}",
                label=f"{person.label}（{person.hint or '未显示部门信息'}）",
                request_json="",
            ), {"candidate": {"staff_id": person.ref, "name": person.label, "hint": person.hint}}))
    if len(entries) > MAX_BATCH_ITEMS or len(fixed) >= MAX_ATTENDEES:
        return "notice", "候选或已确认人员过多。请用更精确的姓名重试，原卡未变。"
    if before == (len(fixed), len(entries)) and raw == entries[0][1]["meeting_request"]:
        return "notice", "本次没有变更，原卡仍有效。"
    items = tuple(replace(item, request_json=json.dumps(
        dict(data, meeting_request=raw, fixed_attendees=fixed), ensure_ascii=False, separators=(",", ":"),
    )) for item, data in entries)
    description = meeting_card_time(req) + "\n会议草稿已更新，旧卡已失效。请在本卡重新勾选。"
    if fixed:
        description += "\n已唯一确认：" + "、".join(
            f"{person['name']}（{person['hint']}）" if person.get("hint") else person["name"] for person in fixed
        )
    if partial:
        description += "\n通讯录仅返回部分候选。"
    description += "\n点「确定」后，仍需在最终确认卡上确认创建。"
    return "batch", replace(previous, items=items, description=description, replacement=True)


def resolve_group_meeting_proposal(
    conn,
    oauth,
    lease,
    base_request_json: str,
    *,
    group_name: str | None = None,
    conversation_id: str | None = None,
    extra_attendee_names: tuple[str, ...] = (),
    selected_staff=None,
    pilot_actor: str,
    dws_mcp,
    form_card_enabled: bool = False,
    expected_ref=None,
) -> tuple[str, object]:
    """Resolve all members of a visible internal group into a confirmed meeting draft (zero writes)."""
    if (group_name is None) == (conversation_id is None):
        raise ValueError("expected exactly one of group_name or conversation_id")

    if conversation_id is not None:
        with conn.transaction():
            actor, _, kind, command = _require_owner(conn, lease)
        if kind != "private" or command not in ("model_query", "group_interaction"):
            raise PermissionError("group meeting resolution requires the original private task")
        principal = Principal(lease.tenant, lease.installation, actor)
    else:
        subject_fn = gateway_dep("profile_subject", profile_subject)
        with conn.transaction():
            principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if (oauth is None or dws_mcp is None or not pilot_actor or not actor_admitted(principal.actor, pilot_actor)
            or not dws_mcp.allows_group_messages(principal)):
        return "error", "按群成员拉会缺少所需权限，请检查个人授权与群消息能力配置后重试。"

    try:
        req = parse_calendar_request(base_request_json)
    except ValueError:
        return "notice", "会议日程参数无效，请重新描述会议时间和标题。"

    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return "error", "个人授权已失效，请先发送 /authorize 完成授权后再试。"
    except AuthorizationUnavailable:
        return "error", "钉钉授权服务暂时不可用，请稍后重试。"

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    target_cid = conversation_id
    group_label = ""
    if group_name is not None:
        try:
            query = parse_query({"kind": "group", "name": group_name})
        except ValueError:
            return "notice", "群名格式无效，请提供要邀请的内部群名称。"
        group_label = query.name
        group_source = DwsGroupMcpSource(principal, dws_mcp, access_token, current)
        group_res = group_source.resolve(query)
        if not current() or group_res.status == "denied":
            return "error", "查询群聊缺少有效个人授权，请发送 /authorize 后重试。"
        if group_res.status == "unavailable":
            return "error", "暂时无法查询群聊信息，请稍后重试。"
        if group_res.status == "no_match":
            return "notice", f"在你可见的本组织内部群中未找到「{group_label}」，请核对群名后重试。"
        if group_res.status in ("clarify", "partial"):
            if not group_res.candidates:
                return "notice", f"在你可见的本组织内部群中未找到「{group_label}」，请核对群名后重试。"
            names = "、".join(
                f"「{c.label}」" + (f"（{c.hint}）" if c.hint else "")
                for c in group_res.candidates[:6]
            )
            return "notice", f"「{group_label}」匹配到多个群：{names}。请明确完整群名后重新发起拉会。"
        if group_res.status != "resolved" or len(group_res.candidates) != 1:
            return "error", "暂时无法确认目标群聊，请稍后重试。"
        target_cid = group_res.candidates[0].ref
        group_label = group_res.candidates[0].label

    staff_resolver = gateway_dep("resolve_group_member_staff_mcp", resolve_group_member_staff_mcp)
    member_res = staff_resolver(
        principal=principal,
        settings=dws_mcp,
        access_token=access_token,
        conversation_id=target_cid,
        grant_is_current=current,
        max_attendees=MAX_ATTENDEES,
    )
    if not current() or member_res.status == "denied":
        return "error", "读取群成员缺少有效个人授权，请发送 /authorize 后重试。"
    if member_res.status == "unavailable":
        return "error", "暂时无法读取该群的成员列表，请稍后重试。"
    if member_res.status == "membership_unverified":
        return "notice", "当前无法确认你是该群成员，无法发起全群会议。"

    resolved_title = (member_res.info.title if member_res.info is not None else "") or group_label or "该群"
    if member_res.status == "partial":
        return (
            "notice",
            f"群「{resolved_title}」成员列表未完整获取，为避免遗漏成员未生成确认卡，请明确指定要邀请的同事姓名。",
        )
    if member_res.status == "no_other_members":
        return "notice", f"群「{resolved_title}」除你之外没有其他可邀请的成员，如需创建本人单人日程请直接说明。"
    if member_res.status == "too_many_members":
        return (
            "notice",
            f"群「{resolved_title}」除你之外共有 {member_res.total_other_members} 位成员，"
            f"超过单次会议最多邀请 {MAX_ATTENDEES} 人的安全限制，请明确指定要邀请的同事姓名。",
        )
    if member_res.status == "unresolved_members":
        names = "、".join(member_res.unresolved_names[:6])
        more = f" 等 {len(member_res.unresolved_names)} 人" if len(member_res.unresolved_names) > 6 else ""
        return (
            "notice",
            f"群「{resolved_title}」中有成员未能匹配到本组织员工身份（{names}{more}），"
            "未自动拉会，请核对或改为直接指定同事姓名。",
        )

    fixed_attendees = list(member_res.resolved_staff)
    seen_fixed = {item["staff_id"] for item in fixed_attendees}

    if extra_attendee_names:
        source = DwsContactMcpSource(principal, dws_mcp, access_token, current, ref)
        matches = resolve_named_staff(source, principal, extra_attendee_names, lookup=resolve_contact_search, selected_staff=selected_staff)
        if matches.error == "denied":
            return "error", "通讯录查找缺少有效授权，请检查权限或发送 /authorize。"
        if matches.error == "unavailable":
            return "error", "暂时无法查询本组织通讯录来确认额外参会人，请稍后重试。"
        if matches.missing:
            return "notice", f"在当前可见的本组织通讯录中未找到额外参会人：{'、'.join(matches.missing)}。"
        for person in matches.staff:
            staff_id = person["staff_id"]
            if staff_id != principal.actor and staff_id not in seen_fixed:
                seen_fixed.add(staff_id)
                fixed_attendees.append(person)
        if len(fixed_attendees) > MAX_ATTENDEES:
            return (
                "notice",
                f"合并群「{resolved_title}」成员与额外参会人后共 {len(fixed_attendees)} 人，"
                f"超过单次会议最多邀请 {MAX_ATTENDEES} 人的限制。",
            )
        if matches.ambiguous:
            options: list[BatchOption] = []
            seen_opt_staff: set[str] = set()
            for _, candidates in matches.ambiguous:
                for cand in candidates:
                    if cand.ref in seen_opt_staff or cand.ref in seen_fixed or cand.ref == principal.actor:
                        continue
                    seen_opt_staff.add(cand.ref)
                    label = f"{cand.label}（{cand.hint}）" if cand.hint else f"{cand.label}（未显示部门信息）"
                    option_payload = json.dumps({
                        "meeting_request": base_request_json,
                        "fixed_attendees": fixed_attendees,
                        "candidate": {"staff_id": cand.ref, "name": cand.label, "hint": cand.hint},
                    }, ensure_ascii=False, separators=(",", ":"))
                    options.append(BatchOption(
                        index=f"opt_{len(options) + 1}",
                        label=label,
                        request_json=option_payload,
                    ))
                    if len(options) >= MAX_BATCH_ITEMS:
                        break
                if len(options) >= MAX_BATCH_ITEMS:
                    break
            if options:
                desc_parts = [meeting_card_time(req)]
                if matches.partial:
                    desc_parts.append("以下仅展示部分候选。")
                desc_parts.extend((
                    f"已包含群「{resolved_title}」成员等 {len(fixed_attendees)} 人",
                    "勾选后点「确定」，下一步再确认创建。",
                ))
                spec = BatchSelectionSpec(
                    kind="meeting_attendees",
                    title=f"请选择参会人：{req['summary'][:30]}",
                    description="\n".join(desc_parts),
                    field_label="请勾选要邀请的参会人",
                    items=tuple(options),
                    default_all=False,
                )
                if not form_card_enabled:
                    return "notice", spec.to_fallback_text() + "\n请补充部门或完整姓名后重新发起。"
                return "batch", spec

    return build_confirmed_meeting_request(
        conn, oauth, principal, base_request_json, fixed_attendees,
        dws_mcp=dws_mcp,
    )
