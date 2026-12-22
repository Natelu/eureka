"""Stage and consume a short-lived todo list result for the original private task."""
from uuid import UUID

from eureka.tasks.ai_card_stream import numbered, result_count
from eureka.identity.mcp_authorization import PROVIDER_TODO_MCP, mcp_grant_is_current
from eureka.integrations.dingtalk.todo import PRIORITY_LABELS, format_due_time_beijing
from eureka.tasks.leases import finish_with_reply

TEMPLATE = "todo_read_v1"
MCP_TEMPLATE = "todo_read_mcp_v1"
MAX_TODO_DISPLAY = 15
SCOPE_NOTE = "钉钉开放平台接口仅覆盖企业集成待办，不含客户端手建的纯个人待办"


def _status_label(is_done: bool | None) -> str:
    if is_done is False:
        return "未完成"
    if is_done is True:
        return "已完成"
    return "全部"


def _due_range_label(due_range) -> str:
    if not due_range or due_range == (None, None):
        return ""
    due_after, due_before = due_range
    if due_after is not None and due_before is not None:
        if due_after == due_before:
            return f" {due_after.isoformat()} 截止的"
        return f" {due_after.isoformat()} 至 {due_before.isoformat()} 截止的"
    if due_after is not None:
        return f" {due_after.isoformat()} 及之后截止的"
    return f" {due_before.isoformat()} 及之前截止的"


def format_todo_reply(result, *, authorized: bool, is_done: bool | None = False,
                      due_range=None, filter_label: str = "",
                      display_limit: int = MAX_TODO_DISPLAY, titles_only: bool = False) -> str:
    label = _status_label(is_done) + filter_label
    date_label = _due_range_label(due_range)
    coverage = getattr(result, "coverage", "org_only")
    personal_org = coverage in {"personal_org", "personal_org_delegated"}
    if authorized:
        if result.status == "partial" and not result.items:
            scope = f"你在本组织{date_label}" if date_label and personal_org else ("你在本组织的" if personal_org else f"你的{date_label}企业")
            lines = [f"{scope}{label}待办查询不完整，暂未查到可展示的条目。完整待办请查看钉钉待办。"]
        elif result.status == "no_match":
            if personal_org:
                prefix = f"你在本组织{date_label}" if date_label else "你在本组织的"
                lines = [f"当前未查到{prefix}{label}待办（共 0 项）。"]
            else:
                lines = [f"当前未查到你的{date_label}{label}企业待办（{SCOPE_NOTE}，共 0 项）。"]
        else:
            count = result_count(len(result.items), "项", partial=result.status == "partial")
            if personal_org:
                prefix = f"你在本组织{date_label}" if date_label else "你在本组织的"
                header = f"{prefix}{label}待办（{count}）"
            else:
                header = f"你的{date_label}{label}企业待办（{SCOPE_NOTE}，{count}）"
            lines = [header + ("：" if display_limit else "。")]
            for position, item in enumerate(result.items[:display_limit], 1):
                title = "".join(c if c.isprintable() else " " for c in item.subject)[:100].strip() or "未命名待办"
                if titles_only:
                    lines.append(numbered(position, title))
                    continue
                state = "已完成" if item.done else "未完成"
                extras = []
                if item.due_time is not None:
                    extras.append(f"截止 {format_due_time_beijing(item.due_time)}")
                if item.priority is not None:
                    extras.append(f"优先级：{PRIORITY_LABELS[item.priority]}")
                suffix = f"（{'，'.join(extras)}）" if extras else ""
                lines.append(numbered(position, f"[{state}] {title}{suffix}"))
            if 0 < display_limit < len(result.items):
                lines.append(f"仅展示前 {display_limit} 项，完整待办请查看钉钉待办。")
            elif result.status == "partial":
                lines.append("这里只显示部分结果，完整待办请查看钉钉待办。")
    elif result.status == "denied":
        if coverage == "personal_org":
            lines = ["个人待办读取缺少有效授权，请先发送 /authorize-todo 完成钉钉待办授权。"]
        elif coverage == "personal_org_delegated":
            lines = ["个人待办读取缺少有效授权，请检查权限或发送 /authorize。"]
        else:
            lines = ["待办读取缺少有效授权，请检查权限或发送 /authorize。"]
    else:
        if personal_org:
            lines = ["暂时无法读取你在本组织的待办，请稍后重试。"]
        else:
            lines = ["暂时无法读取你的企业待办，请稍后重试。"]
    return "\n".join(lines)


def todo_result_is_authorized(conn, principal, result, credential_ref, cipher):
    if result.status not in {"ok", "no_match", "partial"} or not cipher.credential_is_current(
        conn, principal, credential_ref,
    ):
        return False
    if result.coverage == "personal_org":
        return result.mcp_credential_ref is not None and mcp_grant_is_current(
            conn, principal, provider=PROVIDER_TODO_MCP, credential_ref=result.mcp_credential_ref,
        )
    return True


def stage_todo_reply(conn, lease, principal, result, credential_ref, cipher, *,
                     is_done: bool | None = False, due_range=None, filter_label: str = "",
                     display_limit: int = MAX_TODO_DISPLAY, titles_only: bool = False):
    authorized = todo_result_is_authorized(conn, principal, result, credential_ref, cipher)
    message = format_todo_reply(result, authorized=authorized, is_done=is_done,
                                due_range=due_range, filter_label=filter_label,
                                display_limit=display_limit, titles_only=titles_only)
    template = TEMPLATE
    if authorized and result.coverage == "personal_org":
        template = MCP_TEMPLATE
        message = f"{result.mcp_credential_ref}\n{message}"
    stage_todo_message(conn, lease, principal, message, credential_ref if authorized else None, cipher, template=template)


def stage_todo_message(conn, lease, principal, message, credential_ref, cipher, *, template=TEMPLATE):
    authorized = credential_ref is not None
    sealed = cipher.seal_todo_reply(principal, lease.task_id, message)
    conn.execute("""
        INSERT INTO eureka_secrets.todo_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref if authorized else None, sealed))
    finish_with_reply(conn, lease, template=template, status="SUCCEEDED" if authorized else "FAILED")


def take_todo_reply(conn, principal, task_id, cipher, *, mcp_bound=False):
    row = conn.execute("""
        DELETE FROM eureka_secrets.todo_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s AND p.task_id=%s
          AND e.command='model_query' AND e.conversation_kind='private' AND p.expires_at>clock_timestamp()
          AND ((t.status='SUCCEEDED' AND p.credential_ref IS NOT NULL)
            OR (t.status='FAILED' AND p.credential_ref IS NULL))
        RETURNING p.credential_ref, p.ciphertext
    """, (*principal.scope, task_id)).fetchone()
    if row is None or (row[0] is not None and not cipher.credential_is_current(conn, principal, row[0])):
        return None
    message = cipher.open_todo_reply(principal, task_id, row[1])
    if not mcp_bound:
        return message
    ref, separator, body = message.partition("\n")
    if not separator or row[0] is None:
        return None
    try:
        mcp_ref = UUID(ref)
    except ValueError:
        return None
    return body if mcp_grant_is_current(conn, principal, provider=PROVIDER_TODO_MCP, credential_ref=mcp_ref) else None
