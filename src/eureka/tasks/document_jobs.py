"""Execute and stage a private reply for an admitted knowledge base query."""
import json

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
    "denied": "本次查询缺少有效的个人授权或知识库权限。",
    "unavailable": "本次查询暂时无法完成，请稍后重试。",
}


def validate_document_keyword(keyword):
    if (not isinstance(keyword, str) or not keyword or not keyword.isprintable()
            or keyword.strip() != keyword or len(keyword.encode()) > 256):
        raise ValueError("invalid document keyword")


def _format_result(result):
    lines = [MESSAGES.get(result.status, MESSAGES["unavailable"])]
    for item in result.items:
        title = "".join(character if character.isprintable() else " " for character in item.title)[:120].strip()
        lines.append(f"• {title or '未命名文档'}（节点 {item.resource_ref}）")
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
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND expires_at>clock_timestamp()
        """, principal.scope).fetchone()
    result = SearchResult("denied" if grant is None else "unavailable")
    if draft is not None and grant is not None:
        try:
            keyword = pilot.cipher.open_document_query(principal, lease.task_id, draft[0], workspace=pilot.workspace)
            result = search_document_pilot(conn, oauth, principal, keyword, admitted=True,
                                           pilot_actor=pilot.actor, workspace=pilot.workspace,
                                           expected_ref=grant[0])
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


def stage_document_reply(conn, lease, principal, pilot, oauth, result, credential_ref):
    if result.status in ("ok", "no_match", "partial"):
        if credential_ref is None or not oauth.cipher.credential_is_current(conn, principal, credential_ref):
            result = SearchResult("denied")
            credential_ref = None
    else:
        credential_ref = None
    payload = json.dumps([result.status, [[item.resource_ref, item.title] for item in result.items]])
    sealed = pilot.cipher.seal_document_payload(principal, lease.task_id, payload, workspace=pilot.workspace)
    conn.execute("""
        INSERT INTO eureka_secrets.document_payloads
            (tenant_id, installation_id, task_id, reply, credential_ref, ciphertext)
        VALUES (%s,%s,%s,true,%s,%s)
    """, (*lease.key, credential_ref, sealed))
    finish_with_reply(conn, lease, template=TEMPLATE, status="SUCCEEDED" if credential_ref else "FAILED")


def take_document_reply(conn, principal, task_id, pilot, oauth):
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
        status, nodes = json.loads(payload)
    except ValueError:
        return None  # Legacy queued text has no structured evidence to recheck.
    if not nodes:
        return _format_result(SearchResult(status))
    scope = SearchScope(*principal.scope[:2], "document", pilot.workspace)
    items = tuple(Evidence(scope, ref, title=title) for ref, title in nodes)
    checked = recheck_document_reply(conn, oauth, principal, scope, row[0], items)
    if not checked:
        return _format_result(SearchResult("unavailable"))
    return _format_result(SearchResult(status if len(checked) == len(items) else "partial", checked))


def discard_expired_document_payloads(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.document_payloads
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
