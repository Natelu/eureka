#!/usr/bin/env python3
"""Read-only E-005 readiness counts using the test Worker environment."""
import json
import os

import psycopg


def enabled(name):
    return os.getenv(name) == "1"


def calendar_roster():
    legacy = os.getenv("EUREKA_CALENDAR_READ_ACTOR")
    raw = os.getenv("EUREKA_CALENDAR_READ_ACTORS")
    if raw is None:
        return {legacy} if legacy else set()
    values = json.loads(raw)
    if not isinstance(values, list) or not all(isinstance(v, str) and v.strip() for v in values):
        raise ValueError("invalid calendar roster")
    return set(values)


def readiness(conn, scope):
    from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings

    dws = DwsMcpSettings.from_env()
    calendar = calendar_roster()
    writer = os.getenv("EUREKA_CALENDAR_PILOT_ACTOR") if enabled("EUREKA_CALENDAR_PILOT_ENABLED") else None
    direct_todo = os.getenv("EUREKA_TODO_PILOT_ACTOR") if enabled("EUREKA_TODO_PILOT_ENABLED") else None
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
        todo.add(direct_todo)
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
        "calendar_write_actor_has_active_delegation": writer in valid,
        "form_card_enabled": enabled("EUREKA_FORM_CARD_ENABLED"),
        "confirmation_card_enabled": enabled("EUREKA_CARD_CALLBACK_ENABLED"),
    }


def main():
    try:
        scope = (os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"])
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            result = readiness(conn, scope)
    except (ImportError, KeyError, ValueError, psycopg.Error) as exc:
        print(json.dumps({"error_type": type(exc).__name__}))
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
