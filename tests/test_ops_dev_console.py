"""Standalone admin must leave older bot databases usable until coordinated upgrade."""
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

from scripts import ops_dev_console as console


def test_different_robot_version_blocks_bootstrap(monkeypatch):
    calls = []
    def query(sql):
        calls.append(sql)
        return "newer_revision"
    monkeypatch.setattr(console.dev, "sql", query)
    with pytest.raises(SystemExit, match="Unexpected database version"):
        console.prepare(commit=True)
    assert calls == ["SELECT version_num FROM alembic_version;"]


def test_preinstalled_projection_adopted(tmp_path):
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path / "postgres", cleanup_mode="stop")
    engine = create_engine(server.get_uri().replace("postgresql://", "postgresql+psycopg://"))
    try:
        with engine.begin() as conn:
            cfg = Config("alembic.ini")
            cfg.attributes["connection"] = conn
            command.upgrade(cfg, console.BASE)
            conn.exec_driver_sql(console.projection(), execution_options={"no_parameters": True})
            assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar() == console.BASE
            oid = conn.exec_driver_sql("SELECT 'eureka_ops.spans'::regclass::oid").scalar()
            command.upgrade(cfg, "head")
            assert conn.exec_driver_sql("SELECT 'eureka_ops.spans'::regclass::oid").scalar() == oid
            assert conn.exec_driver_sql("SELECT count(*) FROM eureka_ops.outcomes").scalar() == 0
    finally:
        engine.dispose()
        server.cleanup()
