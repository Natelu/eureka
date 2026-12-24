"""Grant the migrated V2 schema's runtime privileges to an existing database login."""
import os

import psycopg
from psycopg import sql

GRANTS = (
    "USAGE ON SCHEMA public, eureka_secrets",
    "SELECT, UPDATE (lock_marker) ON public.installations",
    "SELECT, INSERT ON public.event_inbox, public.self_profile_checks",
    "SELECT, INSERT, UPDATE ON public.write_operations, public.batch_selections",
    "SELECT, INSERT, UPDATE ON public.tasks, public.reply_outbox, public.message_activity",
    "SELECT, INSERT, UPDATE, DELETE ON public.jobs, public.oauth_states, public.personal_grants",
    "SELECT, INSERT, UPDATE, DELETE ON public.mcp_oauth_states, public.mcp_grants",
    "SELECT, INSERT, UPDATE, DELETE ON eureka_secrets.delegated_tokens",
    "SELECT, INSERT, DELETE ON eureka_secrets.oauth_reply_states",
    "SELECT, INSERT, UPDATE, DELETE ON eureka_secrets.mcp_oauth_pending, eureka_secrets.mcp_tokens",
    "SELECT, INSERT, DELETE ON eureka_secrets.write_plans, eureka_secrets.calendar_confirmation_messages",
    "SELECT, INSERT, UPDATE, DELETE ON eureka_secrets.confirmation_cards, eureka_secrets.batch_selection_payloads",
    "SELECT, INSERT, DELETE ON eureka_secrets.calendar_requests, eureka_secrets.todo_requests",
    "SELECT, INSERT, DELETE ON eureka_secrets.document_payloads, eureka_secrets.document_context",
    "SELECT, INSERT, DELETE ON eureka_secrets.calendar_read_replies, eureka_secrets.todo_read_replies, eureka_secrets.contact_read_replies",
    "SELECT, INSERT, DELETE, UPDATE (dispatched_at) ON eureka_secrets.model_questions, "
    "eureka_secrets.group_interaction_payloads",
    "SELECT, INSERT, DELETE, UPDATE (ciphertext, stored_at) ON eureka_secrets.calendar_context",
    "SELECT, INSERT, DELETE ON eureka_secrets.message_context",
    "SELECT, INSERT, DELETE ON eureka_secrets.session_turns",
    "SELECT, INSERT, DELETE, UPDATE (current_task, state, child_task, review_step, continuation) ON eureka_secrets.agent_goals",
    "SELECT, INSERT, DELETE, UPDATE (resumed_by) ON eureka_secrets.meeting_clarifications",
    "SELECT, INSERT, UPDATE (result_ciphertext, observation_started, observation_ciphertext, calendar_context_task_id) ON eureka_secrets.agent_model_steps",
)


def grant_runtime(conn, role: str) -> None:
    with conn.transaction():
        eligible = conn.execute("""
            SELECT rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls)
              AND rolname <> current_user
              AND NOT EXISTS (SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid)
              AND NOT EXISTS (SELECT 1 FROM pg_database
                  WHERE datname=current_database() AND datdba=pg_roles.oid)
              AND NOT has_database_privilege(rolname, current_database(), 'CREATE')
              AND NOT has_schema_privilege(rolname, 'public', 'CREATE')
              AND NOT has_schema_privilege(rolname, 'eureka_secrets', 'CREATE')
              AND NOT has_table_privilege(rolname, 'public.installations', 'INSERT, UPDATE, DELETE, TRUNCATE')
              AND NOT has_column_privilege(rolname, 'public.installations', 'active', 'UPDATE')
              AND NOT has_column_privilege(rolname, 'public.installations', 'tenant_id', 'UPDATE')
              AND NOT has_column_privilege(rolname, 'public.installations', 'installation_id', 'UPDATE')
            FROM pg_roles WHERE rolname=%s
        """, (role,)).fetchone()
        if eligible != (True,):
            raise PermissionError("runtime role is missing or has incompatible privileges")
        for privilege in GRANTS:
            conn.execute(sql.SQL("GRANT " + privilege + " TO {}").format(sql.Identifier(role)))


def main():
    try:
        role = os.environ["EUREKA_DATABASE_RUNTIME_ROLE"]
        with psycopg.connect(os.environ["DATABASE_URL"], connect_timeout=5) as conn:
            grant_runtime(conn, role)
    except (KeyError, ValueError):
        raise SystemExit("Missing or invalid database privilege configuration") from None
    except PermissionError:
        raise SystemExit("Runtime role is missing or has incompatible privileges") from None
    except psycopg.Error:
        raise SystemExit("Could not grant runtime database privileges") from None
    print("Runtime database privileges applied")


if __name__ == "__main__":
    main()
