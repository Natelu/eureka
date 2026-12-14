"""Execute and stage a private reply for an admitted knowledge base query."""
import json
import re

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.tasks.leases import _require_owner, claim, finish_with_reply
from eureka.tools.gateway import recheck_document_reply, search_document_pilot
from eureka.workplace.retrieval import Evidence, SearchResult, SearchScope

COMMAND = "document_search"
VERB = "/find-doc"
TEMPLATE = "document_reply_v1"
MESSAGES = {
    "ok": "找到了以下钉钉知识库文档。",
    "partial": "以下是已核验的部分结果，查询范围尚未覆盖完整。",
    "no_match": "在本次完整检查的知识库范围内，没有匹配的可见文档。",
    "denied": "本次查询缺少有效的个人授权或知识库权限。请先检查权限或发送 /authorize。",
    "unavailable": "本次查询暂时无法完成，请稍后重试。",
    "reference_missing": "找不到这份文档对应的搜索结果。请在此单聊重新搜索，并按回复中的编号选择。",
    "content_unavailable": "暂时无法读取该文档正文。请在钉钉中打开原文，或稍后再试。",
    "select_document": "请按编号选择文档，例如回复「总结第一份」或「读取第一份正文」。",
    "select_document_partial": "以下是已核验的部分结果。可按编号回复「总结第一份」。",
    "directory_evidence_unverified": "已找到来源文档，暂时无法用其中的身份线索核验部门。",
    "composition_document_denied": "文档部分因权限限制无法查证。上述群消息仅作线索。",
}
_DOCUMENT_ORDINAL = r"第\s*(?P<number>[1-9][0-9]?|[一二三四五六七八九十])\s*份"
_DOCUMENT_REFERENCE = re.compile(
    r"(?:(?:请\s*)?(?:帮我\s*)?(?P<action>总结|概括|梳理|读取|读一下|打开|查看|看一下|看|选)\s*)?"
    rf"{_DOCUMENT_ORDINAL}(?:文档)?(?P<body>的?正文)?[。！!]?"
)
_DOCUMENT_TODO_REFERENCE = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:把|将)\s*{_DOCUMENT_ORDINAL}(?:文档)?\s*"
    r"(?:加到|加入|添加到|转成|转为|设为)\s*(?:我的|我自己的|个人)?待办[。！!？?]?"
)


def _document_position(number):
    return int(number) if number.isascii() else "一二三四五六七八九十".index(number) + 1


def parse_document_todo_reference(question):
    match = _DOCUMENT_TODO_REFERENCE.fullmatch(question.strip())
    return _document_position(match["number"]) if match else None


def parse_document_reference(question):
    match = _DOCUMENT_REFERENCE.fullmatch(question.strip())
    if match is None:
        return None
    position = _document_position(match["number"])
    if match["action"] in {"总结", "概括", "梳理"}:
        return position, "summary"
    if match["action"] in {"读取", "读一下"} or match["body"]:
        return position, "content"
    return position, None


def validate_document_keyword(keyword):
    if (not isinstance(keyword, str) or not keyword or not keyword.isprintable()
            or keyword.strip() != keyword or len(keyword.encode()) > 256):
        raise ValueError("invalid document keyword")


def document_title(title, *, max_chars=120):
    cleaned = "".join(character if character.isprintable() else " " for character in title)
    return cleaned[:max_chars].strip() or "未命名文档"


def _format_result(result):
    lines = [MESSAGES.get(result.status, MESSAGES["unavailable"])]
    for number, item in enumerate(result.items, 1):
        lines.append(f"• 〔{number}〕{document_title(item.title)}（节点 {item.resource_ref}）")
    return "\n".join(lines)


def process_document_search(conn, oauth, pilot):
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("document worker requires its own transactions")
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=COMMAND, seconds=120, actor=pilot.actor)
        if lease is None:
            return None
        principal = Principal(tenant, installation, lease.actor)
        draft = conn.execute("""
            SELECT ciphertext FROM eureka_secrets.document_payloads
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
              AND NOT reply AND expires_at>clock_timestamp()
        """, lease.key).fetchone()
        grant = conn.execute("""
            SELECT credential_ref FROM personal_grants
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND idle_expires_at>clock_timestamp()
        """, principal.scope).fetchone()
    result = SearchResult("denied" if grant is None else "unavailable")
    if draft is not None and grant is not None:
        try:
            keyword = pilot.cipher.open_document_query(principal, lease.task_id, draft[0], workspace=pilot.workspace)
            result = search_document_pilot(conn, oauth, principal, keyword, admitted=True,
                                           pilot_actor=pilot.actor, workspace=pilot.workspace,
                                           expected_ref=grant[0],
                                           **({"allowed_nodes": pilot.allowed_nodes}
                                              if pilot.allowed_nodes is not None else {}))
        except (PermissionError, ValueError):
            result = SearchResult("unavailable")

    with conn.transaction():
        _require_owner(conn, lease)
        row = conn.execute("""
            DELETE FROM eureka_secrets.document_payloads
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND NOT reply
            RETURNING expires_at>clock_timestamp()
        """, lease.key).fetchone()
        stage_document_reply(conn, lease, principal, pilot, oauth, result,
                             grant[0] if row == (True,) and grant else None)
    return lease.task_id


def stage_document_reply(conn, lease, principal, pilot, oauth, result, credential_ref, *, notice=None, preview=None,
                         group_evidence=None, directory_evidence=None):
    if result.status in ("ok", "no_match", "partial"):
        if credential_ref is None or not oauth.cipher.credential_is_current(conn, principal, credential_ref):
            result = SearchResult("denied")
            credential_ref = None
            notice = None
    else:
        credential_ref = None
    payload = [notice or result.status, [[item.resource_ref, item.title] for item in result.items]]
    if preview is not None and credential_ref is not None:
        payload.append(preview)
    if group_evidence is not None and credential_ref is not None:
        payload.append({"group_evidence": group_evidence})
    if directory_evidence is not None and credential_ref is not None:
        payload.append({"directory_evidence": directory_evidence})
    sealed = pilot.cipher.seal_document_payload(principal, lease.task_id, json.dumps(payload), workspace=pilot.workspace)
    conn.execute("""
        INSERT INTO eureka_secrets.document_payloads
            (tenant_id, installation_id, task_id, reply, credential_ref, ciphertext)
        VALUES (%s,%s,%s,true,%s,%s)
    """, (*lease.key, credential_ref, sealed))
    finish_with_reply(conn, lease, template=TEMPLATE, status="SUCCEEDED" if credential_ref else "FAILED")


def take_document_reply(conn, principal, task_id, pilot, oauth, *, group_allowed=False, directory_allowed=False):
    row = conn.execute("""
        DELETE FROM eureka_secrets.document_payloads p USING tasks t, event_inbox e
        WHERE (p.tenant_id,p.installation_id,p.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          AND (t.tenant_id,t.installation_id,t.event_key)=(e.tenant_id,e.installation_id,e.event_key)
          AND p.tenant_id=%s AND p.installation_id=%s AND e.actor_ref=%s AND p.task_id=%s
          AND e.command IN (%s, 'model_query') AND e.conversation_kind='private' AND p.reply AND p.expires_at>clock_timestamp()
          AND ((t.status='SUCCEEDED' AND p.credential_ref IS NOT NULL)
            OR (t.status='FAILED' AND p.credential_ref IS NULL))
        RETURNING p.credential_ref, p.ciphertext
    """, (*principal.scope, task_id, COMMAND)).fetchone()
    if row is None or (row[0] is not None and not pilot.cipher.credential_is_current(conn, principal, row[0])):
        return None
    payload = pilot.cipher.open_document_payload(principal, task_id, row[1], workspace=pilot.workspace)
    try:
        status, nodes, *extra = json.loads(payload)
    except (TypeError, ValueError):
        return None  # Legacy queued text has no structured evidence to recheck.
    group_evidence = directory_evidence = None
    if extra and isinstance(extra[-1], dict):
        marker = extra.pop()
        if group_allowed and set(marker) == {"group_evidence"}:
            group_evidence = marker["group_evidence"]
            if not isinstance(group_evidence, str):
                return None
        elif directory_allowed and set(marker) == {"directory_evidence"} and len(nodes) == 1:
            directory_evidence = marker["directory_evidence"]
            if not isinstance(directory_evidence, str):
                return None
        else:
            return None
    if extra and (len(extra) != 1 or len(nodes) != 1 or not isinstance(extra[0], str)):
        return None
    if not nodes:
        rendered = _format_result(SearchResult(status))
        return f"{group_evidence}\n\n{rendered}" if group_evidence else rendered
    if any(not pilot.allows_node(ref) for ref, _ in nodes):
        return None
    scope = SearchScope(*principal.scope[:2], "document", pilot.workspace)
    items = tuple(Evidence(scope, ref, title=title) for ref, title in nodes)
    checked = recheck_document_reply(conn, oauth, principal, scope, row[0], items)
    if not checked:
        return _format_result(SearchResult("unavailable"))
    if directory_evidence is not None and not pilot.cipher.credential_is_current(conn, principal, row[0]):
        return None
    context = json.dumps([[item.resource_ref, item.title] for item in checked])
    sealed = pilot.cipher.seal_document_context(principal, task_id, context, workspace=pilot.workspace)
    conn.execute("""
        INSERT INTO eureka_secrets.document_context
            (tenant_id, installation_id, task_id, credential_ref, ciphertext)
        VALUES (%s,%s,%s,%s,%s)
    """, (*principal.scope[:2], task_id, row[0], sealed))
    if len(checked) != len(items):
        status = "select_document_partial" if status in {"select_document", "select_document_partial"} else "partial"
    rendered = _format_result(SearchResult(status, checked))
    if extra:
        rendered += "\n\n" + extra[0]
    if directory_evidence is not None:
        rendered += "\n\n" + directory_evidence
    return f"{group_evidence}\n\n{rendered}" if group_evidence else rendered


def read_document_reference(conn, lease, execution, pilot, *, position):
    principal = execution.principal
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if actor != principal.actor or kind != "private" or command != "model_query":
            raise PermissionError("document selection requires the original private requester")
        row = conn.execute("""
            WITH previous AS (
                SELECT t.tenant_id, t.installation_id, t.task_id
                FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
                WHERE (t.tenant_id,t.installation_id,e.actor_ref)=(%s,%s,%s)
                  AND e.conversation_ref=%s AND e.conversation_kind='private'
                  AND e.command IN ('model_query', 'document_search') AND e.received_at<%s
                ORDER BY e.received_at DESC, t.task_id DESC LIMIT 1
            )
            SELECT c.task_id, c.ciphertext
            FROM previous p JOIN eureka_secrets.document_context c USING (tenant_id, installation_id, task_id)
            JOIN reply_outbox o USING (tenant_id, installation_id, task_id)
            WHERE c.credential_ref=%s AND c.expires_at>clock_timestamp()
              AND o.template=%s AND o.destination_ref=%s AND o.conversation_kind='private'
              AND o.delivery_status IN ('ACCEPTED','DELIVERED') AND o.accepted_at<%s
        """, (*principal.scope, conversation, execution.received_at,
              execution.credential_ref, TEMPLATE, actor, execution.received_at)).fetchone()
    if row is None:
        return None
    task_id, sealed = row
    try:
        items = json.loads(pilot.cipher.open_document_context(principal, task_id, sealed, workspace=pilot.workspace))
    except (PermissionError, ValueError):
        return None
    if position > len(items):
        return None
    ref, title = items[position - 1]
    if not pilot.allows_node(ref):
        return None
    scope = SearchScope(*principal.scope[:2], "document", pilot.workspace)
    return SearchResult("ok", (Evidence(scope, ref, title=title),))


def discard_expired_document_payloads(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.document_payloads
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.document_context
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
