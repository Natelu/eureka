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
def database(tmp_path, monkeypatch, request):
    pgserver = pytest.importorskip("pgserver")
    server = pgserver.get_server(tmp_path / "postgres", cleanup_mode="stop")
    try:
        dsn = server.get_uri()
        monkeypatch.setenv("DATABASE_URL", dsn)
        config = Config("alembic.ini")
        if hasattr(request, "param"):
            command.upgrade(config, request.param)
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


@pytest.mark.parametrize("database", ["0064_legacy_clear_history", "0068_ops_outcomes"], indirect=True)
def test_business_trace_and_audited_evidence(database, tmp_path, monkeypatch):
    from hashlib import sha256
    from types import SimpleNamespace
    from eureka.ops import detail
    from eureka.tasks.inbox import InboundEvent, receive
    from eureka.tools.proposals import ToolProposal

    token = "synthetic-reviewer-token-0123456789"
    key = b"A"*32
    monkeypatch.setenv("EUREKA_OPS_PAYLOAD_KEY", key.hex())
    monkeypatch.setenv("EUREKA_OPS_REVIEWERS", '{"tester":"' + sha256(token.encode()).hexdigest() + '"}')
    monkeypatch.setenv("EUREKA_OPS_REVIEW_DSN", database)
    sink = detail.Sink(("T","I"), {"*"}, key, database, "abc123")
    monkeypatch.setattr(detail, "_sink", sink)
    with psycopg.connect(database, autocommit=True) as conn:
        conn.execute("INSERT INTO installations (tenant_id,installation_id,active) VALUES ('T','I',true)")
        event = InboundEvent("T","I","msg","actor","chat","private","model_query")
        task = receive(conn, event, question="synthetic question",
                       cipher=SimpleNamespace(seal_question=lambda *_: b"fake"))
    assert detail.target("T","other",task,"actor","chat","private") is None
    assert detail.target("T","I",task,"actor","chat","group")
    binding = detail.target("T","I",task,"actor","chat","private")
    result = ({"answer": "synthetic result","access_token": "private-token"}, None)
    assert detail.observe(binding, ToolProposal("read_calendar"), lambda: result, step=1) is result
    with detail.delivery(binding):
        detail.rendered("text", "synthetic reply")
    batch = [sink.queue.get_nowait() for _ in range(3)]
    assert "synthetic question" not in repr(batch)
    sink.write(batch)
    path = f"/admin/api/requests/{task}"
    headers = {"X-Ops-Review": "tester:"+token}
    with mount(database,tmp_path) as client:
        assert client.get("/admin/api/overview",auth=AUTH).json()["business"]["received"] == 1
        assert client.get("/admin/api/requests",auth=AUTH).json()["items"][0]["steps"] == 1
        assert "synthetic question" not in client.get(path,auth=AUTH).text
        assert client.post(path+"/content",headers=headers).status_code == 401
        assert client.post(path+"/content",auth=AUTH).status_code == 403
        response = client.post(path+"/content",auth=AUTH, headers=headers)
        assert response.status_code == 200, response.text
        assert "private-token" not in response.text and "synthetic result" in response.text
        assert "synthetic question" in response.text and "synthetic reply" in response.text
        from eureka.ops import oa
        roster = tmp_path / "members"
        roster.write_text('["A","B","C"]')
        monkeypatch.setattr(oa, "exchange", lambda code: "C")
        app = FastAPI()
        mount_ops_admin(app, Settings("T","I",database,"","",tmp_path),
                        oa=oa.Login(roster, "T", "app", b"synthetic"))
        with TestClient(app, base_url=oa.ORIGIN) as oa_client:
            assert oa_client.post("/alpha/admin/login", json={"code":"valid"},
                                  headers={"Origin":oa.ORIGIN, "X-Ops-Action":"login"}).status_code == 204
            reviewed = oa_client.post("/alpha"+path+"/content",
                                      headers={"Origin":oa.ORIGIN, "X-Ops-Action":"review"})
            assert reviewed.json() == response.json()
            search = "/alpha/admin/api/conversations"
            review = "/alpha"+path+"/review"
            action = {"Origin":oa.ORIGIN, "X-Ops-Action":"review"}
            assert client.post("/admin/api/conversations", auth=AUTH, json={}).status_code == 404
            assert oa_client.post(search, json={}).status_code == 403
            page = oa_client.post(search, json={"tool":"calendar","build":"abc"}, headers=action)
            assert page.status_code == 200, page.text
            assert page.json()["counts"]["pairs"] == 1 and "synthetic question" not in page.text
            assert page.json()["counts"]["message_pairs"] == 1
            base = "/alpha/admin/api/"
            report = oa_client.get(base+"quality").json()
            assert sum(r["pairs"] for r in report["rows"]) == 1
            assert sum(r["tools"] or 0 for r in report["rows"]) == 1
            case = base+"benchmark/"+str(task)+"/case"
            sample = dict(category="日程",difficulty="简单",question="合成问题",fixture="合成",
                          tool="calendar",arguments="{}",expected="无会议",rubric="不编造",sanitized=True)
            assert oa_client.post(case,json=sample).status_code == 403
            assert oa_client.post(case,json={**sample,"fixture":"password=x"},headers=action).status_code == 422
            assert oa_client.post(case,json=sample,headers=action).status_code == 200
            assert oa_client.post(case,json=sample,headers=action).status_code == 409
            assert oa_client.post(case,headers=action).json()["fixture"] == "合成"
            assert oa_client.post(base+"benchmark/"+str(uuid4())+"/case",json=sample,headers=action).status_code == 404
            catalog = oa_client.get(base+"benchmark")
            assert "合成问题" not in catalog.text
            grade = dict(target="a"*40,judge="human",safety="clear",
                         grades={k:5 for k in catalog.json()["weights"]})
            assess = case.removesuffix("case")+"score"
            assert oa_client.post(assess,json=grade,headers=action).json()["score"] == 100
            assert oa_client.post(assess,json={**grade,"grades":{}},headers=action).status_code == 422
            grade.update(target="b"*40,safety="unconfirmed")
            assert oa_client.post(assess,json=grade,headers=action).json()["blocked"]
            assert client.get("/admin/api/benchmark",auth=AUTH).status_code == 404
            assert "failure" not in page.json()["items"][0]
            with psycopg.connect(database) as db:
                db.execute("UPDATE tasks SET status='FAILED' WHERE task_id=%s", (task,))
                db.execute("""INSERT INTO self_profile_checks(tenant_id,installation_id,task_id,result_code)
                              VALUES ('T','I',%s,'Unsupported')""", (task,))
            failures = oa_client.post(search,json={"mode":"failed"},headers=action)
            assert failures.status_code == 200, failures.text
            failed = failures.json()["items"][0]
            assert failed["failure"]["reason"] == "Unsupported"
            assert not failed["failure"]["is_help"]
            assert oa_client.get("/alpha"+path).json()["failure"] == failed["failure"]
            assert "failure" not in client.get(path,auth=AUTH).json()
            events = make_sink(database)
            monkeypatch.setattr(collector,"_ACTIVE",events)
            lease = LeasedJob("T","I",task,task,"actor","chat","private")
            collector.task_event(lease, "ops_task_result", "failed")
            collector.diagnose(lease,"routing","greeting")
            collector.diagnose(lease,"routing","never store this secret")
            assert events.queue.qsize() == 2
            events._write([events.queue.get_nowait(),events.queue.get_nowait()])
            with psycopg.connect(database) as db:
                # Runtime greetings can succeed without a help card. A failed runtime
                # request without that card must still count as a failure.
                query = "SELECT classification,status FROM eureka_ops.outcomes WHERE task_id=%s"
                assert db.execute(query, (task,)).fetchone()[1] == "FAILED"
                db.execute("UPDATE tasks SET status='SUCCEEDED' WHERE task_id=%s", (task,))
                assert db.execute(query, (task,)).fetchone() == ("greeting", "SUCCEEDED")
                db.execute("UPDATE tasks SET status='FAILED' WHERE task_id=%s", (task,))
                db.execute("""INSERT INTO reply_outbox(tenant_id,installation_id,task_id,destination_ref,
                              conversation_kind,template) VALUES('T','I',%s,'actor','private','help_v1')""",(task,))
            summary=oa_client.get("/alpha/admin/api/overview").json()
            assert summary["business"]["greeting"] == 1 and summary["business"]["failed"] == 0
            assert summary["failed_requests"] == 0 and not summary["recent"]
            assert oa_client.get("/alpha/admin/api/users").json()["items"][0]["failed_requests"] == 0
            assert not oa_client.post(search,json={"mode":"failed"},headers=action).json()["items"]
            assert oa_client.post(search,json={"classification":"greeting"},headers=action).json()["items"][0]["status"]=="SUCCEEDED"
            for stage,reason,category in [("routing","capability","capability"),("planning","no_proposal","business"),
                                          ("model","rate_limited","system")]:
                collector.diagnose(lease,stage,reason)
                events._write([events.queue.get_nowait()])
                filtered=oa_client.post(search,json={"classification":category},headers=action).json()
                assert filtered["items"][0]["classification"]==category
                if category!="capability":
                    assert filtered["items"][0]["failure"]["stage"]==stage
                    assert filtered["items"][0]["failure"]["reason"]==reason
            from eureka.ops.help_history import label_history
            with psycopg.connect(database) as db:
                assert label_history(db,("T","I"),key)=={"unmatched":1}
                assert label_history(db,("T","other"),key)=={}
                assert db.execute("SELECT count(*) FROM eureka_ops.help_labels").fetchone()[0]==0
            assert not oa_client.post(search,json={"origin":"followup"},headers=action).json()["items"]
            assert oa_client.post(search,json={"origin":"captured"},headers=action).json()["counts"]["messages"] == 1
            session = page.json()["items"][0]["session_key"]
            assert not oa_client.post(search, json={"user":"f"*32}, headers=action).json()["items"]
            found = oa_client.post(search, json={"session":session,"keyword":"result"}, headers=action)
            assert not found.json()["items"]
            assert "synthetic reply" in oa_client.post(search, json={"keyword":"QUESTION"}, headers=action).text
            assert oa_client.post(review, headers=action).json() == {"revision":0}
            rating = dict(revision=0, completion="部分成功", tool="正确", arguments="错误",
                          category="参数提取", state="待处理", favorite=True, note="synthetic memo",
                          accuracy=3, experience=4, efficiency="合理")
            assert oa_client.post(review,json=rating).status_code == 403
            assert oa_client.post(review,json=dict(rating, accuracy=6), headers=action).status_code == 422
            assert oa_client.post(review,json=dict(rating, note="password=123"), headers=action).status_code == 422
            assert oa_client.post(review.replace(str(task),str(uuid4())),json=rating,headers=action).status_code == 404
            assert oa_client.post(review,json=rating,headers=action).json() == {"revision":1}
            assert oa_client.post(review,json=rating,headers=action).status_code == 409
            assert oa_client.post(review,headers=action).json()["note"] == "synthetic memo"
            issues = oa_client.post(search, json={"mode":"issues","state":"待处理"}, headers=action)
            assert issues.json()["counts"]["total"] == 1 and "synthetic memo" not in issues.text
            assert oa_client.post(review,json=dict(rating, revision=1,state="已解决"),headers=action).json()["revision"] == 2
            assert not oa_client.post(search, json={"state":"待处理"}, headers=action).json()["items"]
            with psycopg.connect(database) as db:
                assert b"synthetic memo" not in db.execute("SELECT note_cipher FROM eureka_ops.reviews").fetchone()[0]
                db.execute("UPDATE eureka_ops.payloads SET expires_at=now()")
            assert not oa_client.post(search,json={"keyword":"question"},headers=action).json()["items"]
            roster.write_text('[]')
            assert oa_client.post(review,headers=action).status_code == 401
        with psycopg.connect(database) as conn:
            operators = conn.execute("SELECT operator_name FROM eureka_ops.access_audit ORDER BY accessed_at").fetchall()
            assert operators[0] == ("tester",) and operators[1][0].startswith("oa-")
            conn.execute("UPDATE eureka_ops.payloads SET expires_at=now()")
        assert client.post(path+"/content",auth=AUTH,headers=headers).status_code == 404
        with psycopg.connect(database) as conn:
            conn.execute("SELECT eureka_ops.purge_expired()")
            assert conn.execute("SELECT count(*) FROM eureka_ops.payloads").fetchone() == (0,)
            assert conn.execute("SELECT count(*) FROM eureka_ops.spans").fetchone() == (3,)


def test_runtime_identity_tracks_code(tmp_path, monkeypatch):
    monkeypatch.setenv("EUREKA_BUILD_SHA", "stale")
    module = tmp_path / "worker.py"
    module.write_bytes(b"one\r\n")
    first = collector.runtime_build(tmp_path)
    assert first.startswith("src-")
    module.write_bytes(b"one\n")
    assert collector.runtime_build(tmp_path) == first
    module.write_bytes(b"two\n")
    assert collector.runtime_build(tmp_path) != first


def test_write_capture_scope_and_card_updates(monkeypatch):
    from types import SimpleNamespace
    from eureka.ops import detail
    from eureka.integrations.dingtalk import reply
    scope = ("T","I")
    parent, child = uuid4(), uuid4()
    sink = detail.Sink(scope, {"actor"}, b"x"*32, "", "src-test")
    monkeypatch.setattr(detail, "_sink", sink)
    row = (child,"template",parent,"actor","chat","private","calendar_write","model-calendar:"+str(parent))
    binding = detail.delivery_target(scope,row,"private","actor")
    assert binding[1] == parent
    assert not detail.delivery_target(scope,row,"private","other")
    assert not detail.delivery_target(scope,row[:-1]+("other",),"private","actor")
    assert not detail.delivery_target(("T","J"),row,"private","actor")
    assert not detail.delivery_target(scope,row,"group","chat")
    todo = row[:6]+("todo_write","model-todo:"+str(parent))
    assert detail.delivery_target(scope,todo,"private","actor")[1] == parent
    sender = reply.RobotReplies("app","test","robot")
    monkeypatch.setattr(sender, "_token", lambda: "test")
    monkeypatch.setattr(reply.requests, "put", lambda *a,**kw: SimpleNamespace(status_code=200))
    with detail.delivery(binding):
        card = {"question_desc":"synthetic update","question_id":"hidden"}
        assert detail.visible_card(card) == {"question_desc":"synthetic update"}
        assert sender.update_form_card(out_track_id="x",card_param_map=card) == "ACCEPTED"
        detail.rendered("confirmation", {"title":"synthetic card"})
    for name in ("form_update","confirmation"):
        key, meta, blob = sink.queue.get_nowait()
        assert key[:3] == (*scope,parent) and meta[:2] == ("reply",name)
        assert b"synthetic" not in blob


def test_stalled_detail_capture_never_retries_tool(monkeypatch):
    from eureka.ops import detail
    from eureka.tools.proposals import ToolProposal
    sink = detail.Sink(("T","I"), {"allowed"}, b"K"*32, "", "build")
    monkeypatch.setattr(detail, "_sink", sink)
    assert not detail.target("T","I",uuid4(),"other","chat","private")
    assert not detail.target("T","I",uuid4(),"allowed","chat","group")
    binding = detail.target("T","I",uuid4(),"allowed","chat","private")
    for _ in range(sink.queue.maxsize):
        sink.queue.put_nowait(None)
    calls = []
    def fail():
        calls.append(1)
        raise TimeoutError
    with pytest.raises(TimeoutError):
        detail.observe(binding, ToolProposal("example"), fail)
    assert calls == [1] and sink.dropped == 1
    assert detail.encode({"url":"https://invalid.example","secret":"x","body":"a"*9000})[1]


def test_usage_actor_view_keeps_full_key_mapping(database, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from eureka.tasks.inbox import InboundEvent, receive

    key = collector.usage_key(b"k"*32, "T", "I", "staff")
    with psycopg.connect(database, autocommit=True) as db:
        db.execute("INSERT INTO installations (tenant_id,installation_id,active) VALUES ('T','I',true)")
        event = InboundEvent("T","I","msg","staff","chat","private","model_query")
        task = receive(db, event, question="synthetic",
                       cipher=SimpleNamespace(seal_question=lambda *_: b"fake"))
        for _ in range(2):
            db.execute("""INSERT INTO eureka_ops.events
                (tenant_id,installation_id,event_id,trace_id,task_id,user_key,kind,name,outcome,created_at)
                VALUES ('T','I',%s,%s,%s,%s,'request','ops_request','accepted',now())""",
                (uuid4(), uuid4(), task, key))
        query = "SELECT user_key,actor_ref FROM eureka_ops.usage_actors WHERE tenant_id=%s AND installation_id=%s AND user_key=%s"
        assert db.execute(query, ("T","other",key)).fetchall() == []
        assert db.execute(query, ("T","I",key)).fetchall() == [(key,"staff")]
        assert not db.execute(query, ("T","I",key[:6])).fetchall()
    from eureka.ops import oa
    roster = tmp_path / "members"
    roster.write_text('["staff"]')
    monkeypatch.setattr(oa, "exchange", lambda _: "staff")
    monkeypatch.setenv("EUREKA_OPS_IDENTITY_KEY", "k"*32)
    monkeypatch.setenv("EUREKA_OPS_PAYLOAD_KEY", "ab"*32)
    monkeypatch.setenv("EUREKA_OPS_REVIEW_DSN", database)
    monkeypatch.setattr(oa, "_directory_token", lambda *_: pytest.fail("unexpected directory lookup"))
    app = FastAPI()
    mount_ops_admin(app, Settings("T","I",database,"","",tmp_path), oa=oa.Login(roster, "T", "app", b"audit"))
    with TestClient(app, base_url=oa.ORIGIN) as client:
        base = "/alpha/admin/"
        assert client.post(base+"login", json={"code":"valid"},
                           headers={"Origin":oa.ORIGIN,"X-Ops-Action":"login"}).status_code == 204
        for response in (client.get(base+"api/users"),
                         client.post(base+"api/conversations", json={},
                                     headers={"Origin":oa.ORIGIN,"X-Ops-Action":"review"})):
            assert response.status_code == 200
            assert response.json()["items"][0]["user_key"] == key
            assert "display_name" not in response.text and "staff" not in response.text


def test_tool_center_pairs_calls_scopes_builds_and_separates_results(database, tmp_path):
    task = uuid4()
    name = "workplace.people.search"
    with psycopg.connect(database) as db:
        def span(kind, label, outcome, duration, build="v1", tenant="T", step=2):
            db.execute("""INSERT INTO eureka_ops.spans VALUES
                (%s,'I',%s,%s,%s,%s,%s,%s,%s,%s,now(),false,'session')""",
                (tenant, task, uuid4(), kind, label, outcome, step, duration, build))

        def event(kind, outcome, label=name, event_type="agent_tool_result"):
            db.execute("""INSERT INTO eureka_ops.events VALUES
                ('T','I',%s,%s,%s,'actor',%s,%s,%s,NULL,NULL,NULL,%s,now())""",
                (uuid4(), task, task, kind, label, outcome,
                 Jsonb(dict(step_id=2, build="v1", event_type=event_type))))

        event("tool", "resolved")
        span("tool", name, "ok", 120)
        span("tool", name, "timeout", 240)
        span("tool", name, "no_match", 60, "v2", step=3)
        span("tool", name, "pending", None, "v2", step=4)
        span("tool", name, "unrecognized", None, "v2", step=5)
        span("tool", name, "returned", None, "v2", step=6)
        span("tool", name, "error", 1, tenant="another")
        span("proposal", name, "recorded", 0)
        span("mcp", "query_busy_status", "ok", 34)
        event("business", "verified", "calendar.update", "write_transition_staged")
        event("business", "verified", "calendar.update", "ops_write_verified")
        event("tool", "resolved", "event_only")

    with mount(database, tmp_path) as client:
        url = "/admin/api/tools"
        assert client.get(url).status_code == client.get(url+"/calls").status_code == 401
        response = client.get(url+"?catalog=true", auth=AUTH)
        assert response.status_code == 200
        report = response.json()
        assert "agent.tool_search" in report["agent"]
        rows = {(r["name"],r["build"]):r for r in report["items"]}
        total = rows[name,None]
        assert [total[k] for k in ("calls","successes","failures","active_users","avg_ms")] == [6,1,1,1,140]
        assert all(total[k] == 1 for k in ("pending","unmatched","returned","unknown"))
        assert rows[name,"v1"]["calls"] == 2 and rows[name,"v2"]["calls"] == 4
        assert rows["event_only",None]["successes"] == 1
        assert rows["query_busy_status",None]["layer"] == "provider"
        assert rows["calendar.update",None]["calls"] == 1
        args = dict(layer="agent", name=name, build="v1")
        history = client.get(url+"/calls", params=args, auth=AUTH).json()["items"]
        assert sorted(r["state"] for r in history) == ["failure","success"]
        assert all(r["request_id"] is None and "actor_key" not in r for r in history)
        assert client.get(url+"/calls", params={**args,"layer":"provider"}, auth=AUTH).json()["items"] == []
        assert client.get(url+"/calls", params={**args,"layer":"invalid"}, auth=AUTH).status_code == 422
