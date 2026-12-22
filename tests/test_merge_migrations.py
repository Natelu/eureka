"""Upgrade real populated branch heads to the unified runtime schema."""
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
import psycopg
import pytest


@pytest.mark.parametrize(("start", "kinds", "control", "template"), [
    ("0039_doc_read_batch_selection", ("doc_read", "todo_create"), "group_interaction", "group_handoff_v1"),
    ("0053_private_write_status", ("calendar_target",), "pause_model_query", "model_query_paused_v1"),
])
def test_preserve_existing_branch_cards(tmp_path, monkeypatch, start, kinds, control, template):
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path / "branch", cleanup_mode="stop")
    try:
        uri = server.get_uri()
        monkeypatch.setenv("DATABASE_URL", uri)
        config = Config("alembic.ini")
        command.upgrade(config, start)
        with psycopg.connect(uri) as conn:
            conn.execute("INSERT INTO installations (tenant_id,installation_id,active) VALUES ('T','I',true)")
            for kind in (*kinds, control):
                task_id = uuid4()
                conn.execute("""
                    INSERT INTO event_inbox
                        (tenant_id,installation_id,event_key,actor_ref,conversation_ref,conversation_kind,command)
                    VALUES ('T','I',%s,'A','dm-A','private',%s)
                """, (kind, control if kind == control else "calendar_batch"))
                conn.execute("""
                    INSERT INTO tasks (tenant_id,installation_id,event_key,task_id,status)
                    VALUES ('T','I',%s,%s,%s)
                """, (kind, task_id, "SUCCEEDED" if kind == control else "WAITING_CONFIRMATION"))
                if kind == control:
                    conn.execute("""
                        INSERT INTO reply_outbox
                            (tenant_id,installation_id,task_id,template,destination_ref,conversation_kind,delivery_status)
                        VALUES ('T','I',%s,%s,'A','private','PENDING')
                    """, (task_id, template))
                else:
                    conn.execute("""
                        INSERT INTO batch_selections
                            (tenant_id,installation_id,task_id,batch_id,actor_ref,conversation_ref,
                             credential_ref,kind,status,expires_at)
                        VALUES ('T','I',%s,%s,'A','dm-A',%s,%s,'WAITING',now()+interval '5 minutes')
                    """, (task_id, uuid4(), uuid4(), kind))
        command.upgrade(config, "head")
        with psycopg.connect(uri) as conn:
            assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [
                (ScriptDirectory.from_config(config).get_current_head(),)
            ]
            assert conn.execute("SELECT template FROM reply_outbox").fetchall() == [(template,)]
            assert {row[0] for row in conn.execute("SELECT kind FROM batch_selections")} == set(kinds)
            for constraint, values in (
                ("batch_selections_kind_check", ("calendar_target", "doc_read", "todo_create", "todo_delete")),
                ("event_inbox_command_check", ("group_interaction", "pause_model_query", "cancel_model_query")),
                ("reply_outbox_template_check", ("group_handoff_v1", "model_query_paused_v1", "todo_read_mcp_v1")),
            ):
                definition, = conn.execute(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conname=%s", (constraint,)
                ).fetchone()
                assert all(f"'{value}'" in definition for value in values)
    finally:
        server.cleanup()
