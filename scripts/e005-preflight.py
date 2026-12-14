#!/usr/bin/env python3
"""Read-only E-005 readiness counts using the test Worker environment."""
import json
import os

import psycopg


def enabled(name):
    return os.getenv(name) == "1"


def roster(prefix):
    from eureka.identity.admission import employee_roster

    return employee_roster(os.getenv(prefix + "_ACTOR"), os.getenv(prefix + "_ACTORS"), prefix + "_ACTORS")


def readiness(conn, scope):
    from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings

    dws = DwsMcpSettings.from_env()
    calendar = roster("EUREKA_CALENDAR_READ")
    writer = roster("EUREKA_CALENDAR_PILOT") if enabled("EUREKA_CALENDAR_PILOT_ENABLED") else set()
    direct_todo = roster("EUREKA_TODO_PILOT") if enabled("EUREKA_TODO_PILOT_ENABLED") else set()
    mcp_todo = os.getenv("EUREKA_TODO_MCP_ACTOR") if enabled("EUREKA_TODO_MCP_ENABLED") else None
    schema_ready, = conn.execute("""
        SELECT to_regclass('eureka_secrets.agent_model_steps') IS NOT NULL
           AND to_regclass('eureka_secrets.calendar_context') IS NOT NULL
    """).fetchone()
    active, = conn.execute("""
        SELECT EXISTS (
            SELECT 1 FROM installations WHERE tenant_id=%s AND installation_id=%s AND active
        )
    """, scope).fetchone()
    valid = {row[0] for row in conn.execute("""
        SELECT actor_ref FROM personal_grants g
        JOIN eureka_secrets.delegated_tokens s USING (credential_ref)
        WHERE (g.tenant_id,g.installation_id)=(%s,%s) AND g.expires_at>clock_timestamp()
    """, scope)}
    todo = set(dws.actors) if dws else set()
    if direct_todo:
        todo.update(direct_todo)
    if mcp_todo and conn.execute("""
        SELECT 1 FROM mcp_grants g JOIN eureka_secrets.mcp_tokens s USING (credential_ref)
        WHERE (g.tenant_id,g.installation_id)=(%s,%s) AND g.actor_ref=%s
          AND g.provider='todo_mcp' AND g.expires_at>clock_timestamp()
    """, (*scope, mcp_todo)).fetchone():
        todo.add(mcp_todo)
    return {
        "candidate_schema_present": schema_ready,
        "installation_active": active,
        "model_enabled": enabled("EUREKA_MODEL_ASK_ENABLED"),
        "active_delegations": len(valid),
        "calendar_roster_size": len(calendar),
        "calendar_with_active_delegation": len(valid & calendar),
        "todo_with_active_delegation_and_channel": len(valid & todo),
        "calendar_and_todo_with_active_delegation": len(valid & calendar & todo),
        "calendar_write_actor_has_active_delegation": bool(writer & valid),
        "calendar_write_with_active_delegation": len(writer & valid),
        "todo_write_with_active_delegation": len(direct_todo & valid),
        "form_card_enabled": enabled("EUREKA_FORM_CARD_ENABLED"),
        "confirmation_card_enabled": enabled("EUREKA_CARD_CALLBACK_ENABLED"),
    }


def r3_readiness(conn, scope):
    """Return only configuration presence and counts for the installed test scope."""
    from eureka.apps.document_pilot import DocumentPilot
    from eureka.identity.admission import actor_admitted
    from eureka.identity.authorization import Principal
    from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings

    dws = DwsMcpSettings.from_env()
    pilot = DocumentPilot.from_env()
    actors = (row[0] for row in conn.execute("""
        SELECT g.actor_ref FROM personal_grants g
        JOIN eureka_secrets.delegated_tokens s USING (credential_ref)
        WHERE (g.tenant_id,g.installation_id)=(%s,%s) AND g.expires_at>clock_timestamp()
    """, scope))
    overlap = 0
    if dws and pilot:
        overlap = sum(actor_admitted(actor, pilot.actor) and dws.allows_group_messages(Principal(*scope, actor))
                      for actor in actors)
    return {
        "composed_read_enabled": bool(getattr(dws, "composed_read_enabled", False)),
        "evidence_comparison_enabled": bool(getattr(dws, "evidence_comparison_enabled", False)),
        "dynamic_message_read_enabled": (enabled("EUREKA_MESSAGE_SEARCH_FOLLOWUP_ENABLED")
                                         and os.getenv("EUREKA_MESSAGE_SEARCH_FOLLOWUP_MODE", "loop") == "loop"),
        "document_body_channel_configured": bool(dws and dws.document_url),
        "document_pilot_configured": pilot is not None,
        "approved_group_configured": bool(getattr(dws, "composed_group_ref", None)),
        "approved_document_nodes": len(getattr(pilot, "allowed_nodes", None) or ()),
        "active_delegations_with_both_rosters": overlap,
        **rollback_workload(conn, scope),
    }


def rollback_workload(conn, scope):
    """Count live records that may carry a checkpoint or reply from the newer Worker."""
    checkpoints, = conn.execute("""
        SELECT count(*) FROM tasks t
        JOIN eureka_secrets.model_questions q USING (tenant_id, installation_id, task_id)
        WHERE (t.tenant_id,t.installation_id)=(%s,%s)
          AND t.status IN ('QUEUED', 'RUNNING', 'PAUSED') AND q.expires_at>clock_timestamp()
          AND EXISTS (
            SELECT 1 FROM eureka_secrets.agent_model_steps s
            WHERE (s.tenant_id,s.installation_id,s.task_id)=(t.tenant_id,t.installation_id,t.task_id)
          )
    """, scope).fetchone()
    replies, = conn.execute("""
        SELECT count(*) FROM reply_outbox o
        JOIN eureka_secrets.document_payloads p USING (tenant_id, installation_id, task_id)
        WHERE (o.tenant_id,o.installation_id)=(%s,%s) AND o.template='document_reply_v1'
          AND o.delivery_status IN ('PENDING', 'SENDING') AND p.reply AND p.expires_at>clock_timestamp()
    """, scope).fetchone()
    return {"resumable_checkpoint_tasks": checkpoints, "pending_document_payloads": replies}


def authorization_progress(conn, scope):
    """Report where recent private authorization attempts reached."""
    row = conn.execute("""
        SELECT count(*),
               count(*) FILTER (WHERE t.status='QUEUED'),
               count(*) FILTER (WHERE s.expires_at>clock_timestamp()),
               count(*) FILTER (WHERE o.delivery_status IN ('ACCEPTED', 'DELIVERED')),
               count(*) FILTER (WHERE t.status='SUCCEEDED'),
               count(*) FILTER (WHERE t.status='EXPIRED')
        FROM event_inbox e JOIN tasks t USING (tenant_id, installation_id, event_key)
        LEFT JOIN oauth_states s USING (tenant_id, installation_id, task_id)
        LEFT JOIN reply_outbox o ON (o.tenant_id,o.installation_id,o.task_id)=
                                    (t.tenant_id,t.installation_id,t.task_id) AND o.template='authorize_v1'
        WHERE (e.tenant_id,e.installation_id)=(%s,%s)
          AND e.command='authorize' AND e.conversation_kind='private'
          AND e.received_at >= clock_timestamp() - interval '2 hours'
    """, scope).fetchone()
    keys = ("requests", "queued", "active_challenges", "platform_accepted_invites", "completed_callbacks", "expired")
    return dict(zip(keys, row, strict=True))


def accepted_read_cards(conn, scope):
    """Summarize accepted results and final dispatches needing client verification."""
    rows = conn.execute("""
        SELECT CASE WHEN t.status='SUCCEEDED' THEN e.actor_ref END,
               CASE WHEN t.status='SUCCEEDED' THEN t.accepted_read_card END
        FROM tasks t JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        WHERE (t.tenant_id,t.installation_id)=(%s,%s)
          AND e.conversation_kind='private' AND e.command='model_query'
          AND ((t.status='SUCCEEDED' AND t.accepted_read_card IS NOT NULL)
            OR (t.status='UNKNOWN' AND t.read_card_dispatched))
          AND e.received_at >= clock_timestamp() - interval '2 hours'
    """, scope)
    employees = {"calendar": set(), "todo": set()}
    unknown_tasks = 0
    for actor, kind in rows:
        if kind is None:
            unknown_tasks += 1
        else:
            employees[kind].add(actor)
    return {
        "calendar_card_employees": len(employees["calendar"]),
        "todo_card_employees": len(employees["todo"]),
        "both_card_employees": len(employees["calendar"] & employees["todo"]),
        "unknown_final_card_tasks": unknown_tasks,
    }


def main():
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--read-card-evidence", action="store_true",
                        help="include accepted and unknown read-card counts for the last two hours")
    parser.add_argument("--r3", action="store_true", help="include R3 configuration and rollback counts")
    parser.add_argument("--authorization-progress", action="store_true",
                        help="include recent private OAuth request and callback counts")
    args = parser.parse_args()
    try:
        scope = (os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"])
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            result = readiness(conn, scope)
            if args.read_card_evidence:
                result["read_card_evidence_2h"] = accepted_read_cards(conn, scope)
            if args.r3:
                result["r3"] = r3_readiness(conn, scope)
            if args.authorization_progress:
                result["authorization_2h"] = authorization_progress(conn, scope)
    except (ImportError, KeyError, ValueError, psycopg.Error) as exc:
        print(json.dumps({"error_type": type(exc).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
