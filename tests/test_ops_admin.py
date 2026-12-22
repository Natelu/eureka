from datetime import datetime, timezone
from threading import Event
from uuid import uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from psycopg.types.json import Jsonb

from eureka.agent.telemetry import log_fields, task_log_context
from eureka.ops import collector
from eureka.ops.admin import Settings, mount_ops_admin
from eureka.tasks.leases import LeasedJob

PASSWORD = "synthetic-password-for-tests-only"
AUTH = ("operator", PASSWORD)


@pytest.fixture
def database(tmp_path, monkeypatch):
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path / "postgres", cleanup_mode="stop")
    try:
        dsn = server.get_uri()
        monkeypatch.setenv("DATABASE_URL", dsn)
        config = Config("alembic.ini")
        command.upgrade(config, "head")
        yield dsn
        with psycopg.connect(dsn) as conn:
            conn.execute("SELECT count(*) FROM eureka_ops.events")
        command.downgrade(config, "0062_clear_private_memory")
        with psycopg.connect(dsn) as conn:
            assert conn.execute("select to_regclass('eureka_ops.events')").fetchone() == (None,)
            assert conn.execute("select to_regclass('public.tasks')").fetchone()[0] is not None
    finally:
        server.cleanup()


def mount(dsn, static):
    app = FastAPI()
    app.get("/health/live")(lambda: {"status": "live"})
    mount_ops_admin(app, Settings("T", "I", dsn, AUTH[0], AUTH[1], static))
    return TestClient(app)


def _writer_dsn(database):
    return make_conninfo(database, options="-c role=ops_test_writer")


@pytest.mark.parametrize("dsn", ["postgresql://localhost/test", "postgresql:///test?host=/tmp/fixture"])
def test_writer_role_keeps_existing_connection_parameters(dsn):
    assert conninfo_to_dict(_writer_dsn(dsn)) == {
        **conninfo_to_dict(dsn), "options": "-c role=ops_test_writer",
    }


def make_sink(dsn="", *, size=20):
    return collector.Collector(dsn, "T", "I", b"x"*32, "0123456", queue_size=size)


def test_admin_disabled_and_incomplete(monkeypatch):
    monkeypatch.setenv("EUREKA_OPS_ADMIN_ENABLED", "1")
    monkeypatch.delenv("EUREKA_OPS_ADMIN_PASSWORD", raising=False)
    app = FastAPI()
    mount_ops_admin(app)
    assert TestClient(app).get("/admin/").status_code == 404


def test_stalled_collector_does_not_wait_or_capture_private_content(monkeypatch):
    sink = make_sink(size=1)
    monkeypatch.setattr(collector, "_ACTIVE", sink)
    entered, unstall = Event(), Event()

    def blocked_write(_batch):
        entered.set()
        unstall.wait(3)

    monkeypatch.setattr(sink, "_write", blocked_write)
    sink.thread.start()
    assert entered.wait(2)
    lease = LeasedJob("T", "I", uuid4(), uuid4(), "employee-private", "chat-secret", "private")
    try:
        collector.task_event(lease, "ops_request", "admitted")
        with task_log_context(lease):
            log_fields("agent_model", phase="plan", outcome="ok", messages="sensitive", tool_args={"private": 1})
        assert not unstall.is_set() and sink.dropped >= 1
        values = sink.queue.get_nowait().values
        assert all(v not in repr(values) for v in ("employee-private", "chat-secret", "sensitive"))
    finally:
        sink.stop.set()
        unstall.set()
        sink.thread.join(2)


def test_admin_roundtrip_auth_scope_and_unknown_tokens(database, tmp_path, monkeypatch):
    sink = make_sink(database)
    monkeypatch.setattr(collector, "_ACTIVE", sink)
    lease = LeasedJob("T", "I", uuid4(), uuid4(), "employee-private", "chat-secret", "private")
    with task_log_context(lease):
        collector.task_event(lease, "ops_request", "admitted")
        collector.task_event(lease, "ops_request", "admitted")
        log_fields("agent_model", phase="plan", outcome="ok", prompt_tokens=9, completion_tokens=None,
                   prompt="no private payload", elapsed_ms=40)
        log_fields("agent_decision_checkpoint", tool_id="read_calendar", decision_source="model", outcome="saved")
        log_fields("agent_tool_result", tool_id="read_calendar", outcome="ok", elapsed_ms=41)
        collector.task_event(lease, "ops_task_result", "succeeded")
    log_fields("reply_send_finished", task_id=lease.task_id, template="calendar_read_v1", outcome="accepted", elapsed_ms=50)
    operation = uuid4()
    collector.verified_write(lease, operation, "create_calendar_event")
    collector.verified_write(lease, operation, "create_calendar_event")
    with psycopg.connect(database) as conn:
        conn.execute("CREATE ROLE ops_test_writer NOLOGIN")
        conn.execute("GRANT USAGE ON SCHEMA eureka_ops TO ops_test_writer")
        conn.execute("GRANT INSERT ON eureka_ops.events TO ops_test_writer")
        conn.execute("GRANT INSERT,UPDATE,SELECT ON eureka_ops.collector_health TO ops_test_writer")
    sink.dsn = _writer_dsn(database)
    sink._write([sink.queue.get_nowait() for _ in range(sink.queue.qsize())])
    foreign = uuid4()
    run_id = uuid4()
    with psycopg.connect(database) as conn:
        conn.execute("""
            INSERT INTO eureka_ops.events
            (tenant_id,installation_id,event_id,trace_id,task_id,kind,name,outcome,created_at)
            VALUES ('T','OTHER',%s,%s,%s,'request','foreign','ok',%s)
        """, (uuid4(), foreign, uuid4(), datetime.now(timezone.utc)))
        conn.execute("""
            INSERT INTO eureka_ops.eval_runs (tenant_id,installation_id,run_id,suite,baseline,candidate,summary,cases)
            VALUES ('T','I',%s,'core@1','old','new',%s,%s)
        """, (run_id, Jsonb({"improved": 1}), Jsonb([{"id": "test", "delta": "improved"}])))
    static = tmp_path / "static"
    (static / "assets").mkdir(parents=True)
    (static / "index.html").write_text("<h1>Eureka</h1>")
    (static / "assets/ui.js").write_text("console.log('synthetic')")
    with mount(database, static) as client:
        for path in ("/admin/", "/admin/assets/ui.js", "/admin/api/overview"):
            assert client.get(path).status_code == 401
            assert client.get(path, auth=("operator", "wrong")).status_code == 401
            verified = client.get(path, auth=AUTH)
            assert verified.status_code == 200, verified.text
            assert verified.headers["cache-control"] == "no-store"
        metrics = client.get("/admin/api/overview", auth=AUTH).json()
        assert metrics["requests"] == metrics["active_users"] == 1
        assert metrics["input_tokens"] == 9 and metrics["output_tokens"] is None
        assert metrics["unknown_token_attempts"] == 1 and metrics["p95_ms"] == 50
        tools = {row["name"]: row for row in client.get("/admin/api/tools", auth=AUTH).json()["items"]}
        assert tools["read_calendar"]["successes"] == 1
        assert tools["create_calendar_event"]["verified_writes"] == 1
        assert client.get("/admin/api/users", auth=AUTH).json()["items"][0]["requests"] == 1
        assert client.get(f"/admin/api/traces/{foreign}", auth=AUTH).status_code == 404
        traced = client.get(f"/admin/api/traces/{lease.task_id}", auth=AUTH)
        assert traced.status_code == 200
        assert "employee-private" not in traced.text and "no private payload" not in traced.text
        assert len(traced.json()["events"]) == 7
        assert client.get(f"/admin/api/eval/runs/{run_id}", auth=AUTH).json()["summary"]["improved"] == 1
        assert client.get("/admin/api/tools?hours=721", auth=AUTH).status_code == 422
        assert client.get("/health/live").status_code == 200
