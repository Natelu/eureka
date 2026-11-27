from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier

import psycopg
import pytest
from alembic import command
from alembic.config import Config

from eureka.tasks.inbox import InboundEvent, receive


@pytest.fixture(scope="module")
def database(tmp_path_factory):
    pgserver = pytest.importorskip("pgserver", reason="uv run --group integration pytest")
    server = pgserver.get_server(tmp_path_factory.mktemp("pgdata"), cleanup_mode="stop")
    try:
        uri = server.get_uri()
        with pytest.MonkeyPatch.context() as env:
            env.setenv("DATABASE_URL", uri.replace("postgresql://", "postgresql+psycopg://", 1))
            command.upgrade(Config("alembic.ini"), "head")
            yield uri
            command.downgrade(Config("alembic.ini"), "base")
    finally:
        server.cleanup()


@pytest.fixture
def conn(database):
    with psycopg.connect(database, autocommit=True) as connection:
        connection.execute("TRUNCATE installations CASCADE")
        connection.execute("INSERT INTO installations VALUES ('T', 'I', true), ('T', 'off', false)")
        yield connection


EVENT = InboundEvent("T", "I", "event", "A", "private")


def counts(conn):
    return conn.execute("""SELECT (SELECT count(*) FROM event_inbox),
                           (SELECT count(*) FROM tasks), (SELECT count(*) FROM jobs)""").fetchone()


def test_concurrent_replay(conn, database):
    barrier = Barrier(2)

    def deliver():
        with psycopg.connect(database, autocommit=True) as session:
            barrier.wait(timeout=5)
            return receive(session, EVENT)

    with ThreadPoolExecutor(2) as pool:
        tasks = [pool.submit(deliver) for _ in range(2)]
        assert tasks[0].result() == tasks[1].result()
    assert counts(conn) == (1, 1, 1)


def test_rollback_on_job_failure(conn):
    conn.execute("ALTER TABLE jobs ADD CONSTRAINT reject_jobs CHECK (false)")
    try:
        with pytest.raises(psycopg.errors.CheckViolation):
            receive(conn, EVENT)
        assert counts(conn) == (0, 0, 0)
    finally:
        conn.execute("ALTER TABLE jobs DROP CONSTRAINT reject_jobs")
    receive(conn, EVENT)
    assert counts(conn) == (1, 1, 1)


def test_deny_cross_tenant_and_disabled(conn):
    for event in (replace(EVENT, tenant_id="other"), replace(EVENT, installation_id="off")):
        with pytest.raises(PermissionError):
            receive(conn, event)
    assert counts(conn) == (0, 0, 0)


def test_actor_or_conversation_collision(conn):
    receive(conn, EVENT)
    for event in (replace(EVENT, actor_ref="B"), replace(EVENT, conversation_ref="group")):
        with pytest.raises(ValueError):
            receive(conn, event)
    assert counts(conn) == (1, 1, 1)
