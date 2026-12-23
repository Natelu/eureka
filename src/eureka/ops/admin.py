"""Optional internal dashboard. All reads are scoped server-side."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import hmac
import json
import hashlib
import logging
import os
from pathlib import Path
from threading import BoundedSemaphore
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Header, Request
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
from eureka.ops.detail import aad
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
import psycopg
from psycopg.rows import dict_row
from starlette.exceptions import HTTPException as StarletteHTTPException

SECURITY_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                               "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'",
}
GOOD = ("ok", "no_match", "partial", "success", "verified")
BAD = ("failed", "failure", "denied", "unavailable", "unsupported", "error", "timeout")


@dataclass(frozen=True)
class Settings:
    tenant: str
    installation: str
    dsn: str = field(repr=False)
    username: str
    password: str = field(repr=False)
    static_dir: Path

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_OPS_ADMIN_ENABLED") != "1":
            return None
        tenant = os.getenv("DINGTALK_TENANT_ID")
        installation = os.getenv("DINGTALK_INSTALLATION_ID")
        dsn = os.getenv("EUREKA_OPS_READ_DSN")
        username = os.getenv("EUREKA_OPS_ADMIN_USER", "eureka-ops")
        password = os.getenv("EUREKA_OPS_ADMIN_PASSWORD", "")
        if not all((tenant, installation, dsn)) or not username.isascii() or not username or not password.isascii() or len(password) < 24:
            return None
        return cls(tenant, installation, dsn, username, password,
                   Path(os.getenv("EUREKA_OPS_STATIC_DIR", "/app/ops-admin")))


class AuthorizedAssets(StaticFiles):
    def __init__(self, directory, auth):
        super().__init__(directory=directory)
        self.auth = auth

    async def __call__(self, scope, receive, send):
        from starlette.requests import Request

        try:
            await self.auth(Request(scope))
        except StarletteHTTPException as exc:
            response = Response(status_code=exc.status_code, headers={**SECURITY_HEADERS, **(exc.headers or {})})
            await response(scope, receive, send)
            return

        async def secured_send(message):
            if message["type"] == "http.response.start":
                from starlette.datastructures import MutableHeaders
                headers = MutableHeaders(scope=message)
                for key, value in SECURITY_HEADERS.items():
                    headers[key] = value
            await send(message)

        await super().__call__(scope, receive, secured_send)


def mount_ops_admin(app: FastAPI, settings: Settings | None = None, *, oa=None):
    settings = settings or Settings.from_env()
    if settings is None:
        return
    guard = BoundedSemaphore(2)
    basic = HTTPBasic(auto_error=False, realm="Eureka operations")
    try:
        reviewers = json.loads(os.getenv("EUREKA_OPS_REVIEWERS", "{}"))
        key = bytes.fromhex(os.getenv("EUREKA_OPS_PAYLOAD_KEY", ""))
        if not isinstance(reviewers, dict) or len(key) != 32:
            reviewers = {}
    except ValueError:
        reviewers = {}
    audit_dsn = os.getenv("EUREKA_OPS_REVIEW_DSN")

    def check(credentials: HTTPBasicCredentials | None):
        candidate_user = credentials.username if credentials else ""
        candidate_pass = credentials.password if credentials else ""
        user_match = hmac.compare_digest(candidate_user.encode(), settings.username.encode())
        pass_match = hmac.compare_digest(candidate_pass.encode(), settings.password.encode())
        if not (user_match and pass_match):
            raise HTTPException(401, "Administrator authentication required",
                                headers={"WWW-Authenticate": 'Basic realm="Eureka operations"', **SECURITY_HEADERS})

    async def authorize_asset(request):
        check(await basic(request))

    def authorize(credentials=Depends(basic)):
        check(credentials)

    prefix = oa.prefix if oa else "/admin"
    router = APIRouter(prefix=prefix, dependencies=[Depends(oa.require if oa else authorize)], include_in_schema=False)
    scope = (settings.tenant, settings.installation)
    recent = "tenant_id=%s AND installation_id=%s AND created_at >= now() - %s*interval '1 hour'"

    @contextmanager
    def connection(response):
        if not guard.acquire(blocking=False):
            raise HTTPException(503, "Dashboard busy", headers={"Retry-After": "2", **SECURITY_HEADERS})
        try:
            response.headers.update(SECURITY_HEADERS)
            with psycopg.connect(settings.dsn, connect_timeout=2, row_factory=dict_row,
                                 options="-c default_transaction_read_only=on -c statement_timeout=1200 -c lock_timeout=200") as conn:
                yield conn
        except psycopg.Error as exc:
            logging.getLogger(__name__).warning("ops_read_failed type=%s state=%s",
                                                type(exc).__name__, exc.sqlstate or "connection")
            raise HTTPException(503, "Statistics unavailable", headers=SECURITY_HEADERS) from None
        finally:
            guard.release()

    @router.get("")
    def redirect():
        return RedirectResponse(prefix + "/", headers=SECURITY_HEADERS)

    @router.get("/")
    def index():
        path = settings.static_dir / "index.html"
        if not path.is_file():
            raise HTTPException(503, "Dashboard frontend is not built", headers=SECURITY_HEADERS)
        return FileResponse(path, headers=SECURITY_HEADERS)

    def annotate_failures(conn, rows):
        if not oa or not rows:
            return
        facts = conn.execute("""SELECT task_id,reason,is_help,delivery_status,classification,stage,
                    observed_name,observed_step,observed_outcome,status
            FROM eureka_ops.outcomes
            WHERE tenant_id=%s AND installation_id=%s AND task_id=ANY(%s)""",
            (*scope, list({r["task_id"] for r in rows}))).fetchall()
        by_task = {f["task_id"]: f for f in facts}
        for row in rows:
            fact = by_task.get(row["task_id"])
            if fact:
                row["classification"] = fact["classification"]
                if fact["classification"] in ("greeting","capability"):
                    if "status" in row:
                        row["status"] = fact["status"]
                    if row.get("kind") == "result":
                        row["outcome"] = "success"
                elif fact["status"] in ("FAILED","UNKNOWN"):
                    row["failure"] = fact

    @router.get("/api/overview")
    def overview(response: Response, hours: int = Query(24, ge=1, le=720)):
        with connection(response) as conn:
            metrics = conn.execute(f"""
                SELECT count(*) FILTER (WHERE kind='request') AS requests,
                  count(DISTINCT user_key) FILTER (WHERE kind='request') AS active_users,
                  count(DISTINCT task_id) FILTER (WHERE kind='result' AND outcome='failed' AND opening IS NULL) AS failed_requests,
                  round(percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms)
                    FILTER (WHERE kind='delivery' AND name <> 'reply_send_expired'))::integer p95_ms,
                  sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
                  count(*) FILTER (WHERE kind='model' AND (input_tokens IS NULL OR output_tokens IS NULL)) AS unknown_token_attempts,
                  max(created_at) AS last_event_at
                FROM eureka_ops.events LEFT JOIN (
                  SELECT tenant_id,installation_id,task_id,true AS opening FROM eureka_ops.outcomes
                  WHERE classification IN ('greeting','capability')
                ) o USING (tenant_id,installation_id,task_id) WHERE {recent}
            """, (*scope, hours)).fetchone()
            failures = conn.execute(f"""
                SELECT trace_id,task_id,kind,name,outcome,created_at FROM eureka_ops.events e
                WHERE {recent} AND outcome IN ('failed','unknown','unavailable','denied','error','timeout')
                AND kind<>'diagnostic'
                AND NOT (kind='result' AND EXISTS (SELECT 1 FROM eureka_ops.outcomes o
                    WHERE (o.tenant_id,o.installation_id,o.task_id)=(e.tenant_id,e.installation_id,e.task_id)
                    AND o.classification IN ('greeting','capability')))
                ORDER BY created_at DESC LIMIT 15
            """, (*scope, hours)).fetchall()
            annotate_failures(conn, failures)
            health = conn.execute("""
                SELECT sum(dropped_events) AS dropped_events,max(updated_at) AS last_collector_at
                FROM eureka_ops.collector_health WHERE tenant_id=%s AND installation_id=%s
                  AND updated_at >= now() - interval '1 day'
            """, scope).fetchone()
            business = conn.execute(f"""
                SELECT count(*) AS received,count(*) FILTER (WHERE o.status IN ('FAILED','UNKNOWN')) AS failed,
                    count(*) FILTER (WHERE classification='greeting') AS greeting,
                    count(*) FILTER (WHERE classification='capability') AS capability,
                    count(*) FILTER (WHERE classification='business') AS business_failed,
                    count(*) FILTER (WHERE classification='system') AS system_failed,
                    count(*) FILTER (WHERE classification='unknown') AS unresolved,
                    count(*) FILTER (WHERE conversation_kind='group') AS groups,
                    count(*) FILTER (WHERE card_accepted) AS cards
                FROM eureka_ops.traces JOIN (SELECT tenant_id,installation_id,task_id,status,classification
                    FROM eureka_ops.outcomes) o USING (tenant_id,installation_id,task_id) WHERE {recent}
            """, (*scope,hours)).fetchone()
            business.update(conn.execute(f"""
                SELECT count(*) AS outbox,count(accepted_at) AS accepted
                FROM eureka_ops.deliveries WHERE {recent}
            """, (*scope,hours)).fetchone())
            business.update(conn.execute("""
                SELECT coalesce(sum(jobs),0) AS jobs,coalesce(sum(leased),0) AS leased
                FROM eureka_ops.backlog WHERE tenant_id=%s AND installation_id=%s
            """, scope).fetchone())
            business.update(conn.execute("""
                SELECT count(*) AS verified FROM eureka_ops.writes
                WHERE tenant_id=%s AND installation_id=%s AND verified_at>=now()-%s*interval '1 hour'
            """, (*scope,hours)).fetchone())
        return {**metrics, **health, "recent": failures, "business": business}

    @router.get("/api/tools")
    def tools(response: Response, hours: int = Query(24, ge=1, le=720),
              limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=5000)):
        with connection(response) as conn:
            items = conn.execute(f"""
                SELECT name,count(*) AS calls,count(DISTINCT user_key) AS active_users,
                  count(*) FILTER (WHERE outcome=ANY(%s)) AS successes,
                  count(*) FILTER (WHERE outcome=ANY(%s)) AS failures,
                  count(*) FILTER (WHERE kind='business') AS verified_writes,
                  round(percentile_cont(.95) WITHIN GROUP (ORDER BY duration_ms))::integer p95_ms
                FROM eureka_ops.events WHERE {recent}
                  AND (kind='tool' OR (kind='business' AND details->>'event_type'='ops_write_verified'))
                GROUP BY name ORDER BY calls DESC,name LIMIT %s OFFSET %s
            """, (list(GOOD), list(BAD), *scope, hours, limit, offset)).fetchall()
        return {"items": items, "limit": limit, "offset": offset}

    @router.get("/api/users")
    def users(response: Response, hours: int = Query(24, ge=1, le=720),
              limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=5000)):
        with connection(response) as conn:
            items = conn.execute(f"""
                SELECT user_key,count(*) FILTER (WHERE kind='request') AS requests,
                  count(DISTINCT task_id) FILTER (WHERE kind='result' AND outcome='failed' AND opening IS NULL) AS failed_requests,
                  sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens,max(created_at) AS last_seen
                FROM eureka_ops.events LEFT JOIN (
                  SELECT tenant_id,installation_id,task_id,true AS opening FROM eureka_ops.outcomes
                  WHERE classification IN ('greeting','capability')
                ) o USING (tenant_id,installation_id,task_id) WHERE {recent} AND user_key IS NOT NULL
                GROUP BY user_key ORDER BY requests DESC,user_key LIMIT %s OFFSET %s
            """, (*scope, hours, limit, offset)).fetchall()
        if oa:
            oa.label_users(items, settings.installation)
        return {"items": items, "limit": limit, "offset": offset}

    @router.get("/api/requests")
    def requests(response: Response, hours: int = Query(24, ge=1, le=720),
                 limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0, le=5000)):
        with connection(response) as conn:
            items = conn.execute(f"""
                WITH page AS (SELECT * FROM eureka_ops.traces WHERE {recent}
                    ORDER BY created_at DESC,task_id LIMIT %s OFFSET %s)
                SELECT p.task_id,p.created_at,p.status,p.conversation_kind,p.card_accepted,
                       s.build,s.steps,s.question,s.reply,s.limited,s.session_key,
                       (SELECT delivery_status FROM eureka_ops.deliveries d
                        WHERE (d.tenant_id,d.installation_id,d.task_id)=(p.tenant_id,p.installation_id,p.task_id)
                        ORDER BY d.created_at DESC LIMIT 1) AS delivery
                FROM page p CROSS JOIN LATERAL (
                    SELECT count(*) FILTER (WHERE kind='tool') AS steps,
                        bool_or(kind='question') AS question,bool_or(kind='reply') AS reply,
                        bool_or(limited) AS limited,max(build) AS build,max(session_key) AS session_key
                    FROM eureka_ops.spans s
                    WHERE (s.tenant_id,s.installation_id,s.task_id)=(p.tenant_id,p.installation_id,p.task_id)
                ) s ORDER BY p.created_at DESC,p.task_id
            """, (*scope,hours,limit,offset)).fetchall()
            annotate_failures(conn, items)
        return {"items": items, "limit": limit,"offset": offset}

    @router.get("/api/requests/{task_id}")
    def request_info(response: Response, task_id: UUID):
        with connection(response) as conn:
            row = conn.execute("""SELECT task_id,status,conversation_kind,card_accepted,created_at
                FROM eureka_ops.traces WHERE tenant_id=%s AND installation_id=%s AND task_id=%s""",
                (*scope,task_id)).fetchone()
            if not row:
                raise HTTPException(404, headers=SECURITY_HEADERS)
            annotate_failures(conn, [row])
            spans = conn.execute("""SELECT span_id,kind,name,outcome,created_at,step_no,duration_ms,limited,build
                FROM eureka_ops.spans WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                ORDER BY created_at,span_id LIMIT 101""", (*scope,task_id)).fetchall()
            events = conn.execute("""SELECT event_id,kind,name,outcome,created_at,duration_ms,
                details || jsonb_build_object('input_tokens',input_tokens,'output_tokens',output_tokens) AS details
                FROM eureka_ops.events WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                ORDER BY created_at,event_id LIMIT 201""", (*scope,task_id)).fetchall()
            if row.get("classification") in ("greeting","capability"):
                for event in events:
                    if event["kind"] == "result":
                        event["outcome"] = "success"
        return {**row, "spans": spans[:100], "events": events[:200],
                "truncated": len(spans)>100 or len(events)>200, "review": bool((oa or reviewers) and audit_dsn)}

    @router.post("/api/requests/{task_id}/content")
    def content(request: Request, response: Response, task_id: UUID, x_ops_review: str = Header(default="")):
        operator, _, token = x_ops_review.partition(":")
        digest = hashlib.sha256(token.encode()).hexdigest()
        if oa:
            operator = request.state.operator
        elif (not audit_dsn or not reviewers or len(token)<32 or not operator or
                not hmac.compare_digest(digest.encode(), str(reviewers.get(operator,"")).encode())):
            raise HTTPException(403, headers=SECURITY_HEADERS)
        if not guard.acquire(blocking=False):
            raise HTTPException(503, headers=SECURITY_HEADERS)
        try:
            response.headers.update(SECURITY_HEADERS)
            with psycopg.connect(audit_dsn, connect_timeout=2,
                                 options="-c statement_timeout=1200 -c lock_timeout=200") as conn:
                conn.execute("""INSERT INTO eureka_ops.access_audit
                    (tenant_id,installation_id,task_id,operator_name) VALUES (%s,%s,%s,%s)""",
                    (*scope,task_id,operator))
                conn.commit()
                rows = conn.execute("""SELECT p.span_id,p.ciphertext FROM eureka_ops.payloads p
                    JOIN eureka_ops.spans s USING (tenant_id,installation_id,task_id,span_id)
                    JOIN eureka_ops.traces t USING (tenant_id,installation_id,task_id)
                    WHERE p.tenant_id=%s AND p.installation_id=%s AND p.task_id=%s AND p.expires_at>now()
                    ORDER BY s.created_at,p.span_id LIMIT 100""", (*scope,task_id)).fetchall()
            if not rows:
                raise HTTPException(404, headers=SECURITY_HEADERS)
            cipher = AESGCM(key)
            return {str(span): json.loads(cipher.decrypt(blob[:12],blob[12:],aad((*scope,task_id,span))))
                    for span,blob in rows}
        except (psycopg.Error, InvalidTag, ValueError):
            raise HTTPException(503, "Evidence unavailable", headers=SECURITY_HEADERS) from None
        finally:
            guard.release()

    @router.get("/api/traces/{trace_id}")
    def trace(response: Response, trace_id: UUID):
        with connection(response) as conn:
            items = conn.execute("""
                SELECT event_id,task_id,kind,name,outcome,created_at,duration_ms,
                    details || jsonb_build_object('task_id',task_id,'input_tokens',input_tokens,
                                                   'output_tokens',output_tokens) AS details
                FROM eureka_ops.events WHERE tenant_id=%s AND installation_id=%s AND trace_id=%s
                ORDER BY created_at,event_id LIMIT 201
            """, (*scope, trace_id)).fetchall()
            annotate_failures(conn, items)
        if not items:
            raise HTTPException(404, "Trace not found", headers=SECURITY_HEADERS)
        return {"trace_id": trace_id, "events": items[:200], "truncated": len(items) > 200}

    @router.get("/api/eval/runs")
    def runs(response: Response, hours: int = Query(168, ge=1, le=720),
             limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=5000)):
        with connection(response) as conn:
            items = conn.execute(f"""
                SELECT run_id,suite,baseline,candidate,created_at,summary
                FROM eureka_ops.eval_runs WHERE {recent}
                ORDER BY created_at DESC,run_id LIMIT %s OFFSET %s
            """, (*scope, hours, limit, offset)).fetchall()
        return {"items": items, "limit": limit, "offset": offset}

    @router.get("/api/eval/runs/{run_id}")
    def run(response: Response, run_id: UUID):
        with connection(response) as conn:
            item = conn.execute("""
                SELECT run_id,suite,baseline,candidate,created_at,summary,cases
                FROM eureka_ops.eval_runs WHERE tenant_id=%s AND installation_id=%s AND run_id=%s
            """, (*scope, run_id)).fetchone()
        if item is None:
            raise HTTPException(404, "Evaluation run not found", headers=SECURITY_HEADERS)
        return item

    if oa:
        from eureka.ops import reviews
        reviews.mount(router, scope, oa, connection, guard, audit_dsn, key, SECURITY_HEADERS)
        oa.mount(app, settings.static_dir)
    app.include_router(router)
    assets = settings.static_dir / "assets"
    if assets.is_dir():
        app.mount(prefix + "/assets", StaticFiles(directory=assets) if oa else AuthorizedAssets(assets, authorize_asset),
                  name="ops-assets")
