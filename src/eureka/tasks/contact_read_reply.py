"""Stage and consume a short-lived organization contact search reply for the original private task."""
from eureka.tasks.ai_card_stream import escape_card_markdown, numbered, result_count
from eureka.tasks.leases import finish_with_reply
from eureka.tasks.reply_content import encode_reply_content, decode_reply_content
from eureka.workplace.entities import Candidate

TEMPLATE = "contact_read_v1"
GROUP_DIRECTORY = "directory"
GROUP_MESSAGES = "messages"
GROUP_DOCUMENTS = "documents"
COMPOSED_GROUP_DOCUMENTS = "group_documents"
COMPOSED_DOCUMENT_DIRECTORY = "document_directory"
MAX_DISPLAYED_CANDIDATES = 10


def _sanitize(text: str, *, max_len: int) -> str:
    return " ".join("".join(ch if ch.isprintable() else " " for ch in text).split())[:max_len]


def _format_candidate_line(candidate: Candidate) -> str:
    label = _sanitize(candidate.label, max_len=60) or "未命名成员"
    hint = _sanitize(candidate.hint, max_len=100)
    if hint:
        return f"{label}（{hint}）"
    return f"{label}（未显示部门信息）"


def format_contact_reply(result, *, authorized: bool, query_name: str) -> str:
    safe_query = _sanitize(query_name, max_len=60) or "该同事"
    if authorized:
        if result.status == "resolved" and len(result.candidates) == 1:
            lines = [
                "在本组织通讯录中找到唯一匹配同事（共 1 位）：",
                numbered(1, _format_candidate_line(result.candidates[0])),
            ]
        elif result.status == "clarify":
            count = result_count(len(result.candidates), "位")
            lines = [f"在本组织通讯录中找到多位与「{safe_query}」相关的同事（{count}），请按部门确认："]
            for i, candidate in enumerate(result.candidates[:MAX_DISPLAYED_CANDIDATES], 1):
                lines.append(numbered(i, _format_candidate_line(candidate)))
            if len(result.candidates) > MAX_DISPLAYED_CANDIDATES:
                lines.append(f"仅展示前 {MAX_DISPLAYED_CANDIDATES} 位，请补充完整姓名或部门缩小范围。")
            else:
                lines.append("如需精确定位，请补充完整姓名或部门信息。")
        elif result.status == "partial":
            if result.candidates:
                count = result_count(len(result.candidates), "位", partial=True)
                lines = [f"在本组织通讯录中找到以下与「{safe_query}」相关的同事（{count}）："]
                for i, candidate in enumerate(result.candidates[:MAX_DISPLAYED_CANDIDATES], 1):
                    lines.append(numbered(i, _format_candidate_line(candidate)))
                if len(result.candidates) > MAX_DISPLAYED_CANDIDATES:
                    lines.append(f"仅展示前 {MAX_DISPLAYED_CANDIDATES} 位。")
                lines.append("请补充更精确的姓名或部门缩小范围。")
            else:
                lines = [f"「{safe_query}」的通讯录查询结果不完整，请补充更精确的姓名或部门重试。"]
        else:
            lines = [f"在当前可见的本组织通讯录中未找到与「{safe_query}」匹配的同事。"]
    elif result.status == "denied":
        lines = ["通讯录查找缺少有效授权，请检查权限或发送 /authorize。"]
    else:
        lines = ["暂时无法查询本组织通讯录，请稍后重试。"]
    return "\n".join(lines)


def stage_contact_reply(conn, lease, principal, result, credential_ref, cipher, *, query_name: str):
    authorized = result.status in {"resolved", "clarify", "no_match", "partial"} and cipher.credential_is_current(
        conn, principal, credential_ref,
    )
    message = format_contact_reply(result, authorized=authorized, query_name=query_name)
    stage_lookup_reply(conn, lease, principal, message, credential_ref if authorized else None,
                       cipher, template=TEMPLATE)


def stage_lookup_reply(conn, lease, principal, message, credential_ref, cipher, *, template, group_kind=None):
    sealed = cipher.seal_contact_reply(principal, lease.task_id, encode_reply_content(message), group_kind=group_kind)
    conn.execute("""
        INSERT INTO eureka_secrets.contact_read_replies
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, group_kind)
        VALUES (%s,%s,%s,%s,%s,%s)
    """, (*lease.key, credential_ref, sealed, group_kind))
    finish_with_reply(conn, lease, template=template, status="SUCCEEDED" if credential_ref is not None else "FAILED")


def _take_lookup_payload(conn, principal, task_id):
    return conn.execute("""
        DELETE FROM eureka_secrets.contact_read_replies p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s AND p.task_id=%s
          AND e.command='model_query' AND e.conversation_kind='private' AND p.expires_at>clock_timestamp()
          AND ((t.status='SUCCEEDED' AND p.credential_ref IS NOT NULL)
            OR (t.status='FAILED' AND p.credential_ref IS NULL))
        RETURNING p.credential_ref, p.ciphertext, p.group_kind
    """, (*principal.scope, task_id)).fetchone()


def _open_lookup_payload(conn, principal, task_id, cipher, row):
    ref, ciphertext, group_kind = row
    if ref is not None and not cipher.credential_is_current(conn, principal, ref):
        return None
    return decode_reply_content(cipher.open_contact_reply(principal, task_id, ciphertext, group_kind=group_kind))


def take_contact_reply(conn, principal, task_id, cipher):
    row = _take_lookup_payload(conn, principal, task_id)
    return _open_lookup_payload(conn, principal, task_id, cipher, row) if row is not None and row[2] is None else None


def take_group_reply(conn, principal, task_id, cipher, *, directory_allowed, messages_allowed,
                     documents_allowed=False, contacts_allowed=False):
    row = _take_lookup_payload(conn, principal, task_id)
    if row is None:
        return None
    # Legacy group_read_v1 payloads can contain directory, message or document data.
    # Their ciphertext has no category binding, so require every possible permission.
    allowed = {
        None: directory_allowed and messages_allowed and documents_allowed,
        GROUP_DIRECTORY: directory_allowed,
        GROUP_MESSAGES: messages_allowed,
        GROUP_DOCUMENTS: documents_allowed,
        COMPOSED_GROUP_DOCUMENTS: messages_allowed and documents_allowed,
        COMPOSED_DOCUMENT_DIRECTORY: contacts_allowed and documents_allowed,
    }
    if row[0] is not None and not allowed.get(row[2], False):
        return None
    return _open_lookup_payload(conn, principal, task_id, cipher, row)


_DETAIL_LABELS = {
    "organization": "组织",
    "department": "所属部门",
    "title": "职位",
    "email": "邮箱",
    "mobile": "手机号",
    "direct_manager": "直属主管",
    "department_leader": "部门负责人",
    "director": "总监",
}


def format_contact_detail_reply(result, *, authorized: bool) -> str:
    """Render exclusively in the private reply pipeline, never in an LLM observation."""
    if not authorized:
        if result.status in {"denied", "resolved"}:
            return "暂时无法读取该联系人的详情，请检查授权或重新查找联系人。"
        return "暂时无法读取该联系人的详情，请重新查找联系人后重试。"
    if result.status != "resolved":
        return "暂时无法读取该联系人的详情，请重新查找联系人后重试。"
    lines = [f"「{escape_card_markdown(_sanitize(result.name, max_len=60))}」的通讯录详情："]
    for key, value in result.fields:
        label = _DETAIL_LABELS.get(key)
        if label is None:
            continue
        if value is not None:
            rendered = escape_card_markdown(_sanitize(value, max_len=254))
        elif key in {"department_leader", "director"}:
            rendered = "当前接口暂无可核实的对应组织关系"
        else:
            rendered = "通讯录未提供可见信息"
        lines.append(f"{label}：{rendered}")
    return "\n".join(lines)
