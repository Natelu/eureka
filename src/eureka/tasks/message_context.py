"""Resolve references to recently delivered private group evidence."""

import json
from dataclasses import replace
from datetime import datetime

from eureka.tasks.group_messages_reply import (
    MAX_DISPLAYED_MESSAGES, SHANGHAI, displayed_history_sections, displayed_message_sections,
)
from eureka.tasks.group_read_reply import TEMPLATE
from eureka.tasks.leases import _require_owner
from eureka.tasks import memory_clear


def _beijing_day(timestamp):
    if isinstance(timestamp, datetime) and timestamp.utcoffset() is not None:
        return timestamp.astimezone(SHANGHAI).date().isoformat()
    return None


def reference_scope(outcome):
    """Bind a unique global hit for later authorized re-read without changing the displayed search."""
    if (outcome.group_ref or outcome.group_name or outcome.status != "ok" or not outcome.keyword
            or not outcome.date_range or len(outcome.hits) != 1 or outcome.review_unverified
            or outcome.conflicting_keys or outcome.summary_kind):
        return outcome
    hit, = outcome.hits
    if (hit.single_chat or not hit.open_conversation_id or not hit.open_message_id
            or not hit.conversation_title or not hit.occurred_at):
        return outcome
    day = hit.occurred_at.astimezone(SHANGHAI).date()
    if not outcome.date_range[0] <= day <= outcome.date_range[1]:
        return outcome
    return replace(outcome, group_ref=hit.open_conversation_id, group_name=hit.conversation_title,
                   date_range=(day, day))


def store_message_context(conn, lease, principal, outcome, credential_ref, cipher, *, card_accepted=False,
                          todo_selection=False):
    outcome = reference_scope(outcome)
    if outcome.status != "ok" or outcome.date_range is None or not outcome.hits:
        return
    hits = tuple(hit for section in displayed_message_sections(outcome).values() for hit in section)
    if not hits:
        return
    start, end = outcome.date_range
    if outcome.group_ref and outcome.group_name:
        if any(hit.open_conversation_id != outcome.group_ref or hit.single_chat for hit in hits):
            return
        arguments = {"group_name": outcome.group_name, "keyword": outcome.keyword,
                     "start_date": start.isoformat(), "end_date": end.isoformat()}
        if outcome.sender_name:
            arguments["sender_name"] = outcome.sender_name
        _store_context(conn, lease, principal, credential_ref, cipher, {
            "arguments": arguments, "group_ref": outcome.group_ref,
            "message_ids": [hit.open_message_id for hit in hits],
            "hit_dates": [_beijing_day(hit.occurred_at) for hit in hits],
            "implicit_allowed": not todo_selection and len(outcome.hits) == 1,
            "todo_selection": todo_selection,
            "followup_keyword": outcome.followup_keyword,
            "followup_message_ids": [hit.open_message_id for hit in hits
                                     if hit.open_message_id in outcome.followup_message_ids],
        }, card_accepted=card_accepted)
        return
    # Cross-group multi-hit search: bind each displayed group hit to its own verified group scope.
    if not outcome.keyword:
        return
    group_refs: list[str | None] = []
    group_names: list[str | None] = []
    message_ids: list[str] = []
    for hit in hits:
        if not hit.single_chat and hit.open_conversation_id and hit.conversation_title and hit.open_message_id:
            group_refs.append(hit.open_conversation_id)
            group_names.append(hit.conversation_title)
            message_ids.append(hit.open_message_id)
        else:
            group_refs.append(None)
            group_names.append(None)
            message_ids.append("")
    if not any(group_refs):
        return
    arguments = {"keyword": outcome.keyword, "start_date": start.isoformat(), "end_date": end.isoformat()}
    if outcome.sender_name:
        arguments["sender_name"] = outcome.sender_name
    _store_context(conn, lease, principal, credential_ref, cipher, {
        "arguments": arguments,
        "group_refs": group_refs,
        "group_names": group_names,
        "message_ids": message_ids,
        "hit_dates": [_beijing_day(hit.occurred_at) for hit in hits],
        "implicit_allowed": False,
        "todo_selection": todo_selection,
        "followup_keyword": outcome.followup_keyword,
        "followup_message_ids": [hit.open_message_id for hit in hits
                                 if hit.open_message_id in outcome.followup_message_ids],
    }, card_accepted=card_accepted)


def store_history_context(conn, lease, principal, outcome, credential_ref, cipher, *, card_accepted=False,
                          summarize=True):
    if outcome.status != "ok" or not outcome.group_name or not outcome.messages:
        return
    displayed = (tuple(item for section in displayed_history_sections(outcome).values() for item in section)
                 if summarize else outcome.messages[-MAX_DISPLAYED_MESSAGES:])
    if not displayed:
        return
    scope = displayed[0].scope
    if (scope.kind != "message" or (scope.tenant, scope.installation) != principal.scope[:2]
            or any(item.scope != scope or not _beijing_day(item.occurred_at) for item in displayed)):
        return
    _store_context(conn, lease, principal, credential_ref, cipher, {
        "arguments": {"group_name": outcome.group_name},
        "group_ref": scope.container_ref,
        "message_ids": [item.resource_ref for item in displayed],
        "history_dates": [_beijing_day(item.occurred_at) for item in displayed],
        "neighbors_only": not summarize,
        "implicit_allowed": len(outcome.messages) == 1,
    }, card_accepted=card_accepted)


def _store_context(conn, lease, principal, credential_ref, cipher, context, *, card_accepted):
    actor, _, kind, command = _require_owner(conn, lease)
    if actor != principal.actor or kind != "private" or command != "model_query":
        raise PermissionError("message context requires the original private requester")
    if not cipher.credential_is_current(conn, principal, credential_ref):
        return
    sealed = cipher.seal_message_context(principal, lease.task_id, json.dumps(context))
    conn.execute("""
        INSERT INTO eureka_secrets.message_context
            (tenant_id, installation_id, task_id, credential_ref, ciphertext, card_accepted_at)
        VALUES (%s,%s,%s,%s,%s,CASE WHEN %s THEN clock_timestamp() END)
    """, (*lease.key, credential_ref, sealed, card_accepted))


def read_message_context(conn, lease, execution, cipher, *, position, require_todo_selection=False, source_task=None,
                         for_neighbors=False):
    principal = execution.principal
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if actor != principal.actor or kind != "private" or command != "model_query":
            raise PermissionError("message context requires the original private requester")
        if not cipher.credential_is_current(conn, principal, execution.credential_ref):
            return None
        row = conn.execute(f"""
            WITH previous AS (
                SELECT t.tenant_id,t.installation_id,t.task_id
                FROM tasks t JOIN event_inbox e USING (tenant_id,installation_id,event_key)
                WHERE (t.tenant_id,t.installation_id,e.actor_ref)=(%s,%s,%s) AND e.conversation_ref=%s
                  AND e.command='model_query' AND e.conversation_kind='private' AND e.received_at<%s
                  AND {memory_clear.after_latest_clear("e")}
                AND (%s::uuid IS NULL OR t.task_id=%s)
                ORDER BY e.received_at DESC,t.task_id DESC LIMIT 1
            )
            SELECT c.task_id,c.ciphertext
            FROM previous p JOIN eureka_secrets.message_context c USING (tenant_id,installation_id,task_id)
            LEFT JOIN reply_outbox o ON (o.tenant_id,o.installation_id,o.task_id)=(c.tenant_id,c.installation_id,c.task_id)
                AND o.template=%s AND o.destination_ref=%s AND o.conversation_kind='private'
                AND o.delivery_status IN ('ACCEPTED','DELIVERED')
            WHERE c.credential_ref=%s AND c.expires_at>clock_timestamp()
              AND COALESCE(c.card_accepted_at,o.accepted_at)<%s
        """, (*principal.scope, conversation, execution.received_at, source_task, source_task, TEMPLATE, actor,
              execution.credential_ref, execution.received_at)).fetchone()
        if row is None:
            return None
        task_id, encrypted = row
        context = json.loads(cipher.open_message_context(principal, task_id, encrypted))
        if require_todo_selection and not context.get("todo_selection"):
            return None
        if context.get("neighbors_only") and not for_neighbors:
            return None
        if "message_id" in context:
            return context if not for_neighbors and position in (0, 1) else None
        if position == 0 and not context["implicit_allowed"]:
            return None
        index = max(position, 1) - 1
        if index >= len(context["message_ids"]):
            return None
        message_id = context["message_ids"][index]
        if not message_id:
            return None
        arguments = context["arguments"]
        if "group_refs" in context:
            group_refs = context["group_refs"]
            group_names = context.get("group_names", ())
            if index >= len(group_refs) or index >= len(group_names) or not group_refs[index] or not group_names[index]:
                return None
            group_ref = group_refs[index]
            arguments = {**arguments, "group_name": group_names[index]}
        else:
            group_ref = context["group_ref"]
        if for_neighbors:
            days = context.get("history_dates", context.get("hit_dates", ()))
            if (position < 1 or len(days) != len(context["message_ids"]) or not days[index]
                    or context["message_ids"].count(message_id) != 1):
                return None
            day = days[index]
            return {
                "arguments": {"group_name": arguments["group_name"], "start_date": day, "end_date": day},
                "group_ref": group_ref, "message_id": message_id,
            }
        if "history_dates" in context:
            day = context["history_dates"][index]
            return {
                "arguments": {**arguments, "start_date": day, "end_date": day},
                "group_ref": group_ref, "message_id": message_id, "from_history": True,
            }
        if message_id in context.get("followup_message_ids", ()) and context.get("followup_keyword"):
            arguments = {**arguments, "keyword": context["followup_keyword"]}
        return {"arguments": arguments, "group_ref": group_ref, "message_id": message_id}
