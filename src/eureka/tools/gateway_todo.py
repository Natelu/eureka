"""Todo list read routing, modification matching, batch card building, and write dispatch."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from psycopg.pq import TransactionStatus

from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import (
    PROVIDER_TODO_MCP, mcp_grant_is_current, read_active_mcp_grant, update_refreshed_mcp_grant,
)
from eureka.integrations.dingtalk.calendar_freebusy import resolve_staff_union_ids
from eureka.integrations.dingtalk.dws_contacts import DwsContactMcpSource, resolve_contact_search
from eureka.integrations.dingtalk.dws_group_details import resolve_group_member_staff_mcp
from eureka.integrations.dingtalk.dws_mcp import (
    COVERAGE_PERSONAL_ORG_DELEGATED, DwsTodoMcpSource,
)
from eureka.integrations.dingtalk.dws_todo_write import (
    DwsTodoWriteSource, check_todo_mutable,
)
from eureka.integrations.dingtalk.oauth import (
    AuthorizationRejected, AuthorizationUnavailable, resolve_employee_union_id,
)
from eureka.integrations.dingtalk.todo import (
    MAX_TODO_EXECUTORS, PRIORITY_LABELS, OwnTodoSource, TodoListResult,
    format_due_time_beijing, parse_todo_request, serialize_todo_request,
)
from eureka.integrations.dingtalk.todo_mcp import TodoMcpSource, refresh_todo_mcp_token
from eureka.tasks.batch_selection import BatchOption, BatchSelectionSpec, MAX_BATCH_ITEMS
from eureka.tasks.leases import profile_subject
from eureka.tasks.todo_jobs import process_todo_write
from eureka.tools.gateway_contacts import resolve_named_staff
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token

TODO_LIST_TOOL = "workplace.todo.list_tasks"
BEIJING = ZoneInfo("Asia/Shanghai")


def resolve_todo_assignment(conn, oauth, lease, request: str, *, pilot_actor: str, dws_mcp,
                            executor_names: tuple[str, ...], include_self: bool,
                            conversation_id: str | None = None, expected_ref=None, selected_staff=None) -> tuple[str, str]:
    """Resolve the complete roster before handing off one shared todo for private confirmation."""
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if oauth is None or dws_mcp is None or not actor_admitted(principal.actor, pilot_actor) or not dws_mcp.allows(principal):
        return "error", "当前账号缺少指派待办所需的授权。"
    if conversation_id is not None and not dws_mcp.allows_group_messages(principal):
        return "error", "当前账号无法读取原群成员，请检查授权后重试。"
    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return "error", "个人授权已失效，请先发送 /authorize 后重试。"
    except AuthorizationUnavailable:
        return "error", "钉钉授权服务暂时不可用，请稍后重试。"

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    if conversation_id is not None:
        roster = gateway_dep("resolve_group_member_staff_mcp", resolve_group_member_staff_mcp)(
            principal=principal, settings=dws_mcp, access_token=access_token,
            conversation_id=conversation_id, grant_is_current=current,
            max_attendees=MAX_TODO_EXECUTORS - 1,
        )
        if roster.status == "membership_unverified":
            return "notice", "当前无法确认你是原群成员，无法给全群指派待办。"
        if roster.status == "too_many_members":
            return "notice", f"原群人数超过单条待办的 {MAX_TODO_EXECUTORS} 人限制，请明确指定执行人。"
        if roster.status == "denied":
            return "error", "读取群成员缺少有效个人授权，请发送 /authorize 后重试。"
        if roster.status not in ("ok", "no_other_members"):
            return "notice", "无法核实完整群成员名单，请检查群成员或明确指定执行人。"
        staff = list(roster.resolved_staff)
        include_self = True
    else:
        source = DwsContactMcpSource(principal, dws_mcp, access_token, current, ref)
        matches = resolve_named_staff(source, principal, executor_names, lookup=resolve_contact_search, selected_staff=selected_staff)
        if matches.error == "denied":
            return "error", "查询执行人缺少有效个人授权，请发送 /authorize 后重试。"
        if matches.error:
            return "error", "暂时无法查询组织通讯录，请稍后重试。"
        if matches.missing:
            return "notice", f"通讯录中未找到执行人：{'、'.join(matches.missing)}。请核对姓名后重试。"
        if matches.ambiguous:
            names = "、".join(name for name, _ in matches.ambiguous)
            return "notice", f"无法唯一匹配执行人：{names}。请补充完整姓名或部门后重试。"
        staff = matches.staff

    if include_self and all(person["staff_id"] != principal.actor for person in staff):
        staff.append({"staff_id": principal.actor, "name": "本人"})
    if not 1 <= len(staff) <= MAX_TODO_EXECUTORS:
        return "notice", f"请明确指定 1 至 {MAX_TODO_EXECUTORS} 位待办执行人。"
    if not current():
        return "error", "个人授权已失效，请先发送 /authorize 后重试。"
    staff_ids = [person["staff_id"] for person in staff]
    union_ids = gateway_dep("resolve_staff_union_ids", resolve_staff_union_ids)(
        oauth.client_id, oauth.client_secret, staff_ids,
    )
    if not union_ids or any(not union_ids.get(staff_id) for staff_id in staff_ids):
        return "error", "暂时无法核实全部执行人的钉钉身份，请稍后重试。"
    if not current():
        return "error", "个人授权已失效，请先发送 /authorize 后重试。"
    try:
        payload = parse_todo_request(request)
        payload["executors"] = [
            {"union_id": union_ids[person["staff_id"]], "name": person["name"]} for person in staff
        ]
        return "proposal", serialize_todo_request(payload)
    except ValueError:
        return "notice", "待办或执行人名单校验失败，请核对后重试。"


def filter_todos_by_due_date(result: TodoListResult, *, due_after=None, due_before=None) -> TodoListResult:
    """Filter bounded todo items by inclusive Beijing due date without hiding partial coverage."""
    if (due_after is None and due_before is None) or result.status not in {"ok", "partial"}:
        return result
    if due_after is not None and due_before is not None and due_after > due_before:
        raise ValueError("invalid todo due date range")
    filtered = []
    for item in result.items:
        if item.due_time is None:
            continue
        due_date = datetime.fromtimestamp(item.due_time / 1000, tz=timezone.utc).astimezone(BEIJING).date()
        if due_after is not None and due_date < due_after:
            continue
        if due_before is not None and due_date > due_before:
            continue
        filtered.append(item)
    items = tuple(filtered)
    if result.status == "partial":
        return replace(result, items=items)
    return replace(result, status="ok" if items else "no_match", items=items)


def read_todo_list(conn, oauth, lease, *, is_done=False, pilot_actor=None, todo_mcp=None, dws_mcp=None,
                   expected_ref=None, due_after=None, due_before=None):
    """Use the private task's actor to read bounded todo items (DWS MCP > OAuth 2.1 MCP > OpenAPI org)."""
    if is_done is not None and type(is_done) is not bool:
        raise ValueError("expected a valid todo status filter")
    if due_after is not None and due_before is not None and due_after > due_before:
        raise ValueError("invalid todo due date range")
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if dws_mcp is not None and oauth is not None and dws_mcp.allows(principal):
        result = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, principal, is_done=is_done, expected_ref=expected_ref)
    elif todo_mcp is not None:
        result = read_todo_mcp_pilot(conn, todo_mcp, principal, is_done=is_done)
    else:
        result = read_todo_pilot(conn, oauth, principal, is_done=is_done, pilot_actor=pilot_actor,
                                 expected_ref=expected_ref)
    if is_done is not None and result.status in {"ok", "partial"}:
        filtered = tuple(item for item in result.items if item.done is is_done)
        if len(filtered) != len(result.items):
            result = replace(result, status="partial", items=filtered)
    return filter_todos_by_due_date(result, due_after=due_after, due_before=due_before)


def read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, principal, *, is_done=False, expected_ref=None):
    """Read personal + org todos via DWS MCP reusing the employee's E-004 delegated grant."""
    cov = COVERAGE_PERSONAL_ORG_DELEGATED
    if not dws_mcp.allows(principal):
        return TodoListResult("denied", coverage=cov)
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("DWS MCP pilot requires its own transactions")
    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return TodoListResult("denied", coverage=cov)
    except AuthorizationUnavailable:
        return TodoListResult("unavailable", coverage=cov)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsTodoMcpSource(principal, dws_mcp, access_token, current, ref)
    return source.list_personal_todos(principal, is_done=is_done)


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
    result = source.list_personal_todos(principal, is_done=is_done)
    return replace(result, mcp_credential_ref=grant.credential_ref)


def read_todo_pilot(conn, oauth, principal, *, is_done=False, pilot_actor, expected_ref=None):
    """Read the admitted employee's org todo list using their active delegated credential."""
    if (principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return TodoListResult("denied")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo read pilot requires its own transactions")
    resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if expected_ref is not None and ref != expected_ref:
            return TodoListResult("denied")
        union_id = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return TodoListResult("denied")
    except AuthorizationUnavailable:
        return TodoListResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = OwnTodoSource(principal, union_id, token, current, ref)
    return source.list_org_tasks(principal, is_done=is_done)


def _active_token(conn, oauth, principal):
    if callable(getattr(oauth.cipher, "read_delegated_grant", None)):
        return resolve_active_delegated_token(conn, oauth, principal)
    return oauth.cipher.active_credential(conn, principal)


def make_todo_open_resolver(conn, oauth, pilot_actor: str):
    """Build a resolver returning OwnTodoSource for the admitted todo pilot actor."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal, *, expected_ref=None):
        if (principal.scope[:2] != (tenant, installation)
                or not actor_admitted(principal.actor, pilot_actor)):
            return None
        resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
        try:
            ref, token = oauth.cipher.active_credential(conn, principal)
            if expected_ref is not None and ref != expected_ref:
                return None
            union_id = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
        except (PermissionError, AuthorizationUnavailable):
            return None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        return OwnTodoSource(principal, union_id, token, current, ref) if current() else None

    return resolve


def make_todo_dws_resolver(conn, oauth, dws_mcp, pilot_actor: str, *, expected_ref=None):
    """Build a resolver returning DwsTodoWriteSource for the admitted actor when DWS MCP is active."""
    if dws_mcp is None:
        return None
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal):
        if principal.scope[:2] != (tenant, installation) or not actor_admitted(principal.actor, pilot_actor) or not dws_mcp.allows(principal):
            return None
        try:
            ref, token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
        except (PermissionError, AuthorizationUnavailable):
            return None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        return DwsTodoWriteSource(principal, dws_mcp, token, current, ref) if current() else None

    return resolve


def build_todo_batch_create_spec(requests: tuple[str, ...]) -> BatchSelectionSpec:
    """Build a native multi-select form card spec for batch-creating 2..10 personal todos."""
    options: list[BatchOption] = []
    for idx, raw in enumerate(requests[:MAX_BATCH_ITEMS], start=1):
        req = parse_todo_request(raw)
        title = "".join(c if c.isprintable() else " " for c in req["subject"])[:60].strip() or "未命名待办"
        extras = []
        if req.get("due_time") is not None:
            extras.append(f"截止 {format_due_time_beijing(req['due_time'])}")
        if req.get("priority") is not None:
            extras.append(PRIORITY_LABELS[req["priority"]])
        suffix = f"（{' / '.join(extras)}）" if extras else ""
        options.append(BatchOption(index=f"opt_{idx}", label=f"{title}{suffix}", request_json=raw))
    return BatchSelectionSpec(
        kind="todo_create",
        title=f"批量创建个人待办（共 {len(options)} 项）",
        description="请勾选要创建的个人待办，点击下方「确定」执行：",
        field_label="请选择要创建的待办",
        items=tuple(options),
        default_all=False,
    )


def _clean_todo_title(title: str) -> str:
    return "".join(c if c.isprintable() else " " for c in title)[:60].strip() or "未命名待办"


def _format_todo_option_label(action: str, detail, draft: dict) -> str:
    title = _clean_todo_title(detail.subject)
    extras: list[str] = []
    if action == "update":
        if draft["subject"] != detail.subject:
            title = f"{title} → {_clean_todo_title(draft['subject'])}"
        if draft.get("due_time") is not None:
            extras.append(f"新截止 {format_due_time_beijing(draft['due_time'])}")
        elif detail.due_time is not None:
            extras.append(f"截止 {format_due_time_beijing(detail.due_time)}")
        if draft.get("priority") is not None:
            extras.append(f"新优先级 {PRIORITY_LABELS[draft['priority']]}")
    else:
        if detail.due_time is not None:
            extras.append(f"截止 {format_due_time_beijing(detail.due_time)}")
        if detail.priority is not None:
            extras.append(PRIORITY_LABELS[detail.priority])
        if action in ("complete", "reopen") and detail.executor_count > 1:
            extras.append(f"{detail.executor_count}人协作·仅改本人")
    suffix = f"（{' / '.join(extras)}）" if extras else ""
    return f"{title}{suffix}"


def _todo_batch_kind_and_copy(action: str, count: int, *, truncated: bool) -> tuple[str, str, str, str]:
    trunc_note = f"（仅展示前 {count} 条匹配项）" if truncated else ""
    if action == "complete":
        return (
            "todo_complete",
            f"标记待办完成（共 {count} 项）",
            f"请勾选要标记为已完成的待办{trunc_note}，点击下方「确定」执行：",
            "请选择要完成的待办",
        )
    if action == "reopen":
        return (
            "todo_complete",
            f"重新打开待办（共 {count} 项）",
            f"请勾选要重新标为未完成的待办{trunc_note}，点击下方「确定」执行：",
            "请选择要重新打开的待办",
        )
    if action == "update":
        return (
            "todo_update",
            f"批量修改待办（共 {count} 项）",
            f"请勾选要按上述变更修改的待办{trunc_note}，点击下方「确定」执行：",
            "请选择要修改的待办",
        )
    return (
        "todo_delete",
        f"批量删除待办（共 {count} 项）",
        f"删除后不可恢复。请勾选要删除的个人待办{trunc_note}，点击下方「确定」执行：",
        "请选择要删除的待办",
    )


def resolve_todo_modification(conn, oauth, lease, spec: dict, *, pilot_actor: str,
                              dws_mcp, form_card_enabled: bool = False, expected_ref=None):
    """Look up matching todos, run safety guards via get_todo_detail, and route to card or batch."""
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    expected = (oauth.binding.tenant_id, oauth.binding.installation_id)
    if (not actor_admitted(principal.actor, pilot_actor) or principal.scope[:2] != expected
            or dws_mcp is None or not dws_mcp.allows(principal)):
        return "error", "当前账号未获得待办管理试点权限。"

    action = spec.get("action")
    status_filter = spec.get("target_status")
    if status_filter == "undone":
        is_done = False
    elif status_filter == "done":
        is_done = True
    elif status_filter == "all":
        is_done = None
    else:
        is_done = True if action == "reopen" else False

    read_fn = gateway_dep("read_todo_dws_mcp_pilot", read_todo_dws_mcp_pilot)
    listed = read_fn(conn, oauth, dws_mcp, principal, is_done=is_done, expected_ref=expected_ref)
    if listed.status == "denied":
        return "error", "个人待办读取缺少有效授权，请先检查权限或发送 /authorize。"
    if listed.status == "unavailable":
        return "error", "暂时无法查询你的钉钉待办，请稍后重试。"
    if listed.status == "no_match" or not listed.items:
        label = "已完成" if is_done is True else ("未完成" if is_done is False else "")
        return "notice", f"当前未找到你在本组织的{label}待办，无需操作。"

    candidates = list(listed.items)
    if "context_ref" in spec:
        candidates = [item for item in candidates if item.ref == spec["context_ref"]]
        if listed.status != "ok" or len(candidates) != 1:
            return "notice", "无法核实之前选择的待办，请重新查询。"
    target_priority = spec.get("target_priority")
    if target_priority is not None:
        candidates = [item for item in candidates if item.priority == target_priority]

    due_after = date.fromisoformat(spec["target_due_after"]) if spec.get("target_due_after") else None
    due_before = date.fromisoformat(spec["target_due_before"]) if spec.get("target_due_before") else None
    if due_after is not None or due_before is not None:
        filtered = []
        for item in candidates:
            if item.due_time is None:
                continue
            item_day = datetime.fromtimestamp(item.due_time / 1000, tz=timezone.utc).astimezone(BEIJING).date()
            if due_after is not None and item_day < due_after:
                continue
            if due_before is not None and item_day > due_before:
                continue
            filtered.append(item)
        candidates = filtered

    keyword = spec.get("target_keyword")
    if keyword:
        kw_lower = keyword.strip().lower()
        exact = [item for item in candidates if item.subject.strip().lower() == kw_lower]
        if len(exact) == 1:
            candidates = exact
        else:
            candidates = [item for item in candidates if kw_lower in item.subject.lower()]

    if not candidates:
        hint = f"含「{keyword}」的" if keyword else "符合条件的"
        return "notice", f"未找到{hint}待办，请确认标题或先发送「我有什么待办」核对。"

    truncated = len(candidates) > MAX_BATCH_ITEMS or listed.status == "partial"
    inspect_items = candidates[:MAX_BATCH_ITEMS]

    make_dws = gateway_dep("make_todo_dws_resolver", make_todo_dws_resolver)
    resolve_dws = make_dws(conn, oauth, dws_mcp, pilot_actor, expected_ref=expected_ref)
    dws_source = resolve_dws(principal) if resolve_dws is not None else None
    if dws_source is None:
        return "error", "个人授权已失效或暂不可用，请先发送 /authorize 后重试。"

    # Run CLI admission + self-identity preflight once for this lookup batch.
    st, preflight_client = dws_source._preflight(principal)
    if st != "ok" or preflight_client is None:
        return "error", ("个人待办访问被拒绝，请检查权限或发送 /authorize。"
                         if st == "denied" else "暂时无法核验钉钉待办详情，请稍后重试。")

    options: list[BatchOption] = []
    blocked_reasons: list[str] = []
    for item in inspect_items:
        detail_res = dws_source.get_detail(principal, item.ref, _preflight_client=preflight_client)
        if detail_res.status == "denied":
            return "error", "个人授权已失效，未能完成待办核验。请重新发送 /authorize。"
        if detail_res.status != "ok" or detail_res.detail is None:
            blocked_reasons.append("部分待办详情暂不可核验，已跳过。")
            continue
        detail = detail_res.detail
        ok, reason = check_todo_mutable(detail, action)
        if not ok:
            if reason and reason not in blocked_reasons:
                blocked_reasons.append(reason)
            continue
        draft: dict = {
            "action": action,
            "task_id": detail.task_id,
            "original_subject": detail.subject,
        }
        if detail.due_time is not None:
            draft["original_due_time"] = detail.due_time
        if detail.priority is not None:
            draft["original_priority"] = detail.priority
        if detail.executor_count > 1:
            draft["executor_count"] = detail.executor_count
        if action == "update":
            new_subject = spec.get("new_subject") or detail.subject
            draft["subject"] = new_subject
            if spec.get("new_due_time") is not None and spec["new_due_time"] != detail.due_time:
                draft["due_time"] = spec["new_due_time"]
            if spec.get("new_priority") is not None and spec["new_priority"] != detail.priority:
                draft["priority"] = spec["new_priority"]
            if (draft["subject"] == detail.subject
                    and "due_time" not in draft
                    and "priority" not in draft):
                msg = "待办当前字段已经与目标值一致，无需修改。"
                if msg not in blocked_reasons:
                    blocked_reasons.append(msg)
                continue
        try:
            serialized = serialize_todo_request(draft)
        except ValueError:
            continue
        label = _format_todo_option_label(action, detail, draft)
        options.append(BatchOption(index=f"opt_{len(options) + 1}", label=label, request_json=serialized))

    if not options:
        if blocked_reasons:
            return "notice", "未能生成待办操作确认：" + "；".join(blocked_reasons[:2])
        return "notice", "未找到可操作的个人待办。"

    if len(options) == 1:
        return "proposal", options[0].request_json

    if not form_card_enabled:
        lines = [f"匹配到 {len(options)} 条可操作待办，请指定更精确的标题后再试："]
        lines.extend(f"• {opt.label}" for opt in options)
        return "notice", "\n".join(lines)

    kind, title, desc, field_label = _todo_batch_kind_and_copy(action, len(options), truncated=truncated)
    return "batch", BatchSelectionSpec(
        kind=kind,
        title=title,
        description=desc,
        field_label=field_label,
        items=tuple(options),
        default_all=False,
    )


def run_todo_pilot(conn, oauth, pilot, *, dws_mcp=None):
    """Resolve verified OpenAPI / DWS MCP delegated bindings for the sole admitted employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id
    resolve_open = make_todo_open_resolver(conn, oauth, pilot.actor)
    resolve_dws = make_todo_dws_resolver(conn, oauth, dws_mcp, pilot.actor)
    return process_todo_write(
        conn, tenant, installation, pilot.cipher, resolve_open,
        admitted=True, pilot_actor=pilot.actor, resolve_dws_source=resolve_dws,
    )
