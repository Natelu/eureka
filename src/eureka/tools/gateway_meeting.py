"""C12 + C13 meeting attendee resolution (reusing C05), freebusy check, and disambiguation."""
from datetime import datetime, time, timedelta
from dataclasses import replace
import json
from zoneinfo import ZoneInfo

from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.calendar_freebusy import (
    FreebusyResult, query_freebusy_dws_mcp, resolve_staff_union_ids,
)
from eureka.integrations.dingtalk.dws_contacts import DwsContactMcpSource, resolve_contact_search
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.batch_selection import BatchOption, BatchSelectionSpec, MAX_BATCH_ITEMS
from eureka.tasks.calendar_request import MAX_ATTENDEES, parse_calendar_request, serialize_calendar_request
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token


def _meeting_window(req: dict) -> tuple[datetime, datetime, str]:
    zone_name = req.get("time_zone") or "Asia/Shanghai"
    zone = ZoneInfo(zone_name)
    if req.get("is_all_day"):
        start_dt = datetime.combine(req["start"], time.min, zone)
        end_dt = datetime.combine(req["end"], time.min, zone)
        return start_dt, end_dt, zone.key
    return req["start"], req["end"], zone.key


def _format_request_summary(req: dict) -> str:
    zone = ZoneInfo(req.get("time_zone") or "Asia/Shanghai")
    if req.get("is_all_day"):
        span = req["start"].isoformat()
        return f"全天（{span}）{req['summary']}"
    s_loc = req["start"].astimezone(zone)
    e_loc = req["end"].astimezone(zone)
    if s_loc.date() == e_loc.date():
        return f"{s_loc.strftime('%m-%d %H:%M')}-{e_loc.strftime('%H:%M')} {req['summary']}"
    return f"{s_loc.strftime('%m-%d %H:%M')} 至 {e_loc.strftime('%m-%d %H:%M')} {req['summary']}"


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


def resolve_meeting_proposal(
    conn, oauth, lease, base_request_json: str, attendee_names: tuple[str, ...],
    *, pilot_actor, dws_mcp, expected_ref, form_card_enabled: bool = False, previous=None,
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

    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return "error", "个人授权已失效，请先发送 /authorize 完成授权后再试。"
    except AuthorizationUnavailable:
        return "error", "钉钉授权服务暂时不可用，请稍后重试。"

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    fixed_attendees: list[dict] = []
    seen_fixed: set[str] = set()
    ambiguous_groups: list[tuple[str, tuple]] = []
    missing_names: list[str] = []
    partial_names: list[str] = []

    for raw_name in attendee_names:
        source = DwsContactMcpSource(principal, dws_mcp, access_token, current, ref)
        res = resolve_contact_search(source, principal, raw_name)
        if res.status == "denied":
            return "error", "通讯录查找缺少有效授权，请检查权限或发送 /authorize。"
        if res.status == "unavailable":
            return "error", "暂时无法查询本组织通讯录来确认参会人，请稍后重试。"
        if res.status == "no_match":
            missing_names.append(raw_name)
            continue
        if res.status == "resolved" and len(res.candidates) == 1:
            cand = res.candidates[0]
            if cand.ref not in seen_fixed:
                seen_fixed.add(cand.ref)
                fixed_attendees.append({"staff_id": cand.ref, "name": cand.label, "hint": cand.hint})
            continue
        # clarify or partial -> user must disambiguate explicitly
        if res.status == "partial":
            partial_names.append(raw_name)
        if res.candidates:
            ambiguous_groups.append((raw_name, res.candidates))
        else:
            missing_names.append(raw_name)

    if missing_names:
        joined = "、".join(missing_names)
        return "notice", f"在当前可见的本组织通讯录中未找到以下参会人：{joined}。请核对姓名后重新发起。"

    if previous:
        options = list(previous.items)
        old = [json.loads(item.request_json) for item in options]
        existing = old[0]["fixed_attendees"]
        seen = {a["staff_id"] for a in existing} | {o["candidate"]["staff_id"] for o in old}
        fixed = existing + [a for a in fixed_attendees if a["staff_id"] not in seen]
        seen.update(seen_fixed)
        for _, candidates in ambiguous_groups:
            for candidate in candidates:
                if candidate.ref in seen:
                    continue
                seen.add(candidate.ref)
                old.append({"candidate": {"staff_id": candidate.ref, "name": candidate.label, "hint": candidate.hint}})
                options.append(BatchOption(f"opt_{len(options)+1}", f"{candidate.label}（{candidate.hint or '未显示部门'}）", ""))
        if len(options) > MAX_BATCH_ITEMS or len(fixed) >= MAX_ATTENDEES:
            return "notice", "候选过多，请补充完整姓名。原卡未变。"
        if len(options) == len(previous.items) and len(fixed) == len(existing) and attendee_names:
            return "notice", "新增人员已在候选或名单中，请在原卡上选择。"
        items = tuple(replace(item, request_json=json.dumps(dict(data, meeting_request=base_request_json,
                      fixed_attendees=fixed), ensure_ascii=False)) for item, data in zip(options, old, strict=True))
        desc = f"已更新：{_format_request_summary(req)}\n请重新勾选，旧卡已失效。"
        if fixed:
            desc += " 已加入：" + "、".join(a["name"] for a in fixed)
        if partial_names:
            desc += " 仅展示部分候选。"
        return "batch", replace(previous, items=items, description=desc)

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

        ambiguous_label = "、".join(name for name, _ in ambiguous_groups)
        desc_parts = [f"待建会议：{_format_request_summary(req)}"]
        if fixed_attendees:
            fixed_names = "、".join(
                f"{a['name']}（{a['hint']}）" if a.get("hint") else a["name"] for a in fixed_attendees
            )
            desc_parts.append(f"已唯一确认：{fixed_names}")
        if partial_names:
            desc_parts.append(f"提示：「{'、'.join(partial_names)}」匹配较多，以下仅展示部分候选。")
        desc_parts.append(f"「{ambiguous_label}」存在多位候选，请勾选要邀请的同事，点击「确定」后将查询忙闲并生成最终确认卡片：")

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


def revised_request(raw, changes, now):
    req = parse_calendar_request(raw)
    if req.get("is_all_day"):
        if changes:
            raise ValueError("timed edits only")
        return raw
    start = req["start"].astimezone(ZoneInfo("Asia/Shanghai"))
    duration = req["end"] - start
    if "date" in changes:
        start = datetime.combine(datetime.fromisoformat(changes["date"]).date(), start.timetz())
    if "clock" in changes:
        start = datetime.combine(start.date(), time.fromisoformat(changes["clock"]), start.tzinfo)
    start += timedelta(minutes=changes.get("shift_minutes", 0))
    if "duration_minutes" in changes:
        duration = timedelta(minutes=changes["duration_minutes"])
    if start <= now:
        raise ValueError("past meeting")
    if not changes:
        return raw
    data = json.loads(raw) if raw.startswith("{") else {"summary": req["summary"], "is_all_day": False}
    data.update(start=start.isoformat(), end=(start + duration).isoformat(), time_zone="Asia/Shanghai")
    return serialize_calendar_request(data)


def edit_selection(conn, oauth, lease, execution, spec, proposal, actor, dws):
    raw = json.loads(spec.items[0].request_json)["meeting_request"]
    try:
        updated = revised_request(raw, proposal.calendar_modify, execution.received_at)
    except (ValueError, OverflowError):
        return "notice", "请提供明确且尚未过去的会议时间，原卡未变。"
    return resolve_meeting_proposal(conn, oauth, lease, updated, proposal.calendar_attendee_names,
                                    pilot_actor=actor, dws_mcp=dws, expected_ref=execution.credential_ref,
                                    form_card_enabled=True, previous=spec)
