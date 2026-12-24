from contextlib import contextmanager
from datetime import datetime, timezone, timedelta
from uuid import uuid4

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient
import psycopg
from psycopg.rows import dict_row
import pytest
from test_ops_admin import database  # noqa: F401

from eureka.ops import analysis, issues


def test_evidence():
    now = datetime.now(timezone.utc)
    def row(k, o):
        return dict(kind=k, name="lookup", outcome=o, created_at=now, duration_ms=None, tokens=0)
    for code in ("greeting", "capability", "selection_open"):
        assert not analysis.detect([row("diagnostic", code)], "FAILED", now)[0]
    assert not analysis.detect([row("tool", "no_match")], "SUCCEEDED", now)[0]
    rows = [row("question", "recorded")]
    hits, due = analysis.detect(rows, "SUCCEEDED", now)
    assert not hits and due > now
    assert analysis.detect(rows, "SUCCEEDED", due)[0]
    assert analysis.detect(rows+[row("reply","submitted")], "SUCCEEDED", due) == ({}, None)
    assert analysis.detect([row("delivery", "failed"), row("delivery","delivered")], None, now) == ({}, None)
    assert analysis.detect([row("mcp","ok")]*5, "SUCCEEDED", now)[0]
    assert analysis.detect([row("model","timeout")], "SUCCEEDED", now)[0]
    assert analysis.interval(10, True, True) == 5
    assert analysis.interval(120, True, False) == 10
    assert [analysis.interval(x, False, False) for x in (5,30,60,120)] == [30,60,120,120]


def test_poll_and_workflow(database, monkeypatch):
    scope = ("T", "I")
    with psycopg.connect(database, row_factory=dict_row, autocommit=True) as db:
        task = uuid4()
        db.execute("""INSERT INTO eureka_ops.spans SELECT 'T','I',%s,gen_random_uuid(),
            'tool','search','timeout',1,500,'v1',now()-interval '1 minute',false,'session'
            FROM generate_series(1,83)""", (task,))
        def event(tenant, delay):
            db.execute("""INSERT INTO eureka_ops.events VALUES
                (%s,'I',%s,%s,%s,'actor','tool','search','timeout',NULL,NULL,NULL,'{}',
                now()-%s*interval '1 second')""", (tenant,uuid4(),task,uuid4(),delay))
        event("T", 30)
        event("other", 30)
        with monkeypatch.context() as m:
            def fail(*args):
                raise RuntimeError()
            m.setattr(analysis, "process", fail)
            with pytest.raises(RuntimeError):
                analysis.tick(db, scope)
            assert not db.execute("select * from eureka_ops.issue_cursor").fetchall()
        assert analysis.tick(db, scope) == (5,1)
        assert analysis.tick(db, scope) == (10,2)
        assert analysis.tick(db, scope) == (30,0)
        event("T", 35)
        db.execute("update eureka_ops.issue_cursor set rewind_at=now()-interval '20 minutes'")
        assert analysis.tick(db, scope) == (5,1)
        assert analysis.tick(db, scope) == (10,3)

    def client(tenant):
        app = FastAPI()
        router = APIRouter()
        @app.middleware("http")
        async def operator(request, call_next):
            request.state.operator = "tester"
            return await call_next(request)

        @contextmanager
        def review_db(response):
            with psycopg.connect(database, row_factory=dict_row) as conn:
                yield conn
        issues.mount(router, (tenant, "I"), review_db, bytes(32))
        app.include_router(router)
        return TestClient(app)

    c, other = client("T"), client("other")
    path = "/api/issues"
    item, = c.get(path).json()["items"]
    assert item["occurrences"] == 3 and item["people"] == 1
    url = path+"/"+item["fingerprint"]
    assert len(c.get(url+"?build=v1").json()["samples"]) == 1
    action = dict(revision=0,state="已解决",note="已核实",priority=2)
    assert other.get(url).status_code == other.post(url,json=action).status_code == 404
    assert c.post(url,json=action).status_code == 200
    assert c.post(url,json=action).status_code == 409
    assert c.get(url).json()["history"][0]["note"] == "已核实"
    assert c.get(path).json()["items"][0]["state"] == "已解决"
    with psycopg.connect(database) as db:
        db.execute("update eureka_ops.issue_hits set occurred=now()")
    assert c.get(path).json()["items"][0]["state"] == "复发"
    assert c.post(path+"/new",json={**action,"note":"password=example"}).status_code == 422
    assert c.post(path+"/new",json=action).status_code == 200
    assert c.get(path+"?source=manual").json()["items"][0]["reason"] == "已核实"
    assert not other.get(path).json()["items"]
