"""Exercise the release migration against historical private clear data."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from alembic import command
import psycopg
from psycopg.conninfo import make_conninfo
import pytest

from eureka.tasks import memory_clear
from migrations.upgrade import LEGACY_HEAD, migration_config, upgrade_database


@pytest.fixture
def legacy_database(tmp_path, monkeypatch):
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path / "postgres", cleanup_mode="stop")
    try:
        uri = server.get_uri()
        monkeypatch.setenv("DATABASE_URL", uri)
        command.upgrade(migration_config(None, include_legacy=True), LEGACY_HEAD)
        yield uri
    finally:
        server.cleanup()


def test_upgrade_legacy_memory_with_history_and_restore(legacy_database, tmp_path):
    import pgserver

    uri = legacy_database
    credential = uuid4()
    tasks = {key: uuid4() for key in ("query-before", "clear", "query-tied", "query-after", "other-chat")}
    with psycopg.connect(uri) as conn:
        conn.execute("CREATE ROLE fixture_legacy_runtime LOGIN")
        conn.execute("GRANT USAGE ON SCHEMA eureka_secrets TO fixture_legacy_runtime")
        conn.execute("GRANT SELECT ON eureka_secrets.conversation_turns TO fixture_legacy_runtime")
        conn.execute("INSERT INTO installations (tenant_id, installation_id, active) VALUES ('T','I',true)")
        conn.execute("""
            INSERT INTO personal_grants (tenant_id, installation_id, actor_ref, credential_ref, expires_at)
            VALUES ('T','I','A',%s,now()+interval '1 hour')
        """, (credential,))
        conn.execute("""
            INSERT INTO eureka_secrets.delegated_tokens (credential_ref, sealed_token)
            VALUES (%s,%s)
        """, (credential, bytes(29)))
        for key, offset in (("query-before", -1), ("clear", 0), ("query-tied", 0),
                            ("query-after", 1), ("other-chat", 0)):
            conn.execute("""
                INSERT INTO event_inbox (
                    tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                    conversation_kind, command, received_at
                ) VALUES ('T','I',%s,'A',%s,'private',%s,now() + make_interval(secs => %s))
            """, (key, "dm-B" if key == "other-chat" else "dm-A",
                  "clear_memory" if key == "clear" else "model_query", offset))
            conn.execute("""
                INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status)
                VALUES ('T','I',%s,%s,'SUCCEEDED')
            """, (key, tasks[key]))
        conn.execute("""
            INSERT INTO reply_outbox (
                tenant_id, installation_id, task_id, destination_ref, conversation_kind, template,
                delivery_status, started_at, process_query_key, accepted_at, verification_count,
                next_verification_at
            ) VALUES ('T','I',%s,'A','private','memory_cleared_v1',
                      'ACCEPTED', now(), 'fixture-receipt', now(), 2, now()+interval '1 minute')
        """, (tasks["clear"],))
        conn.execute("""
            INSERT INTO eureka_secrets.conversation_turns
                (tenant_id, installation_id, task_id, credential_ref, ciphertext, expires_at)
            VALUES ('T','I',%s,%s,%s,now()+interval '10 minutes')
        """, (tasks["query-after"], credential, bytes(29)))
        original_reply = conn.execute("SELECT * FROM reply_outbox").fetchone()

    bin_dir = next(Path(pgserver.__file__).parent.rglob(
        "pg_dump.exe" if sys.platform == "win32" else "pg_dump"
    )).parent
    archive = tmp_path / "legacy.dump"
    subprocess.run([bin_dir / "pg_dump", "--dbname", uri, "--format=custom", "--file", archive],
                   check=True, capture_output=True, timeout=20)

    with pytest.raises(PermissionError, match="runtime role is missing"):
        upgrade_database(uri, "fixture_missing")
    with psycopg.connect(uri) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [(LEGACY_HEAD,)]
        assert conn.execute("SELECT * FROM reply_outbox").fetchone() == original_reply
        assert conn.execute("SELECT count(*) FROM eureka_secrets.conversation_turns").fetchone() == (1,)
        assert conn.execute("SELECT to_regclass('eureka_ops.events')").fetchone() == (None,)
        assert conn.execute("SELECT command FROM event_inbox WHERE event_key='clear'").fetchone() == (
            "clear_memory",
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        upgrades = [pool.submit(upgrade_database, uri, "fixture_legacy_runtime") for _ in range(2)]
        for upgrade in upgrades:
            upgrade.result(timeout=30)

    with psycopg.connect(uri, autocommit=True) as conn:
        assert conn.execute("SELECT version_num FROM alembic_version").fetchall() == [
            ("0071_merge_agent_loop_activity",),
        ]
        assert conn.execute("SELECT * FROM reply_outbox").fetchone() == original_reply
        assert conn.execute("SELECT to_regclass('eureka_secrets.conversation_turns')").fetchone() == (None,)
        assert conn.execute("SELECT count(*) FROM eureka_secrets.session_turns").fetchone() == (0,)
        assert conn.execute("SELECT command FROM event_inbox WHERE event_key='clear'").fetchone() == (
            memory_clear.COMMAND,
        )
        assert conn.execute("SELECT status FROM tasks WHERE task_id=%s", (tasks["clear"],)).fetchone() == (
            "SUCCEEDED",
        )
        assert not memory_clear.context_task_current(conn, ("T", "I", "A", "dm-A"), tasks["query-before"])
        assert not memory_clear.context_task_current(conn, ("T", "I", "A", "dm-A"), tasks["query-tied"])
        assert memory_clear.context_task_current(conn, ("T", "I", "A", "dm-A"), tasks["query-after"])
        assert memory_clear.context_task_current(conn, ("T", "I", "A", "dm-B"), tasks["other-chat"])
        conn.execute("CREATE DATABASE fixture_legacy_restore")

    runtime_dsn = make_conninfo(uri, user="fixture_legacy_runtime")
    with psycopg.connect(runtime_dsn, autocommit=True) as runtime:
        assert runtime.execute("SELECT count(*) FROM eureka_secrets.session_turns").fetchone() == (0,)
        assert runtime.execute("SELECT * FROM reply_outbox").fetchone() == original_reply
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            runtime.execute("UPDATE event_inbox SET command = NULL WHERE event_key='clear'")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            runtime.execute("ALTER TABLE eureka_secrets.session_turns ADD COLUMN extra text")

    restore_dsn = make_conninfo(uri, dbname="fixture_legacy_restore")
    subprocess.run([bin_dir / "pg_restore", "--dbname", restore_dsn, "--exit-on-error", archive],
                   check=True, capture_output=True, timeout=20)
    with psycopg.connect(restore_dsn) as restored:
        assert restored.execute("SELECT version_num FROM alembic_version").fetchall() == [(LEGACY_HEAD,)]
        assert restored.execute("SELECT * FROM reply_outbox").fetchone() == original_reply
        assert restored.execute("SELECT command FROM event_inbox WHERE event_key='clear'").fetchone() == (
            "clear_memory",
        )
    with psycopg.connect(make_conninfo(restore_dsn, user="fixture_legacy_runtime")) as runtime:
        assert runtime.execute("SELECT count(*) FROM eureka_secrets.conversation_turns").fetchone() == (1,)
