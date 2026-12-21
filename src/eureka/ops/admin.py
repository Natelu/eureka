"""Optional internal dashboard. All reads are scoped server-side."""
from contextlib import contextmanager
from dataclasses import dataclass, field
import hmac
import os
from pathlib import Path
from threading import BoundedSemaphore
from uuid import UUID

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query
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


def mount_ops_admin(app: FastAPI, settings: Settings | None = None):
    settings = settings or Settings.from_env()
    if settings is None:
        return
    guard = BoundedSemaphore(2)
    basic = HTTPBasic(auto_error=False, realm="Eureka operations")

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

    router = APIRouter(prefix="/admin", dependencies=[Depends(authorize)], include_in_schema=False)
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
        except psycopg.Error:
            raise HTTPException(503, "Statistics unavailable", headers=SECURITY_HEADERS) from None
        finally:
            guard.release()

    @router.get("")
    def redirect():
        return RedirectResponse("/admin/", headers=SECURITY_HEADERS)

    @router.get("/")
    def index():
        path = settings.static_dir / "index.html"
        if not path.is_file():
            raise HTTPException(503, "Dashboard frontend is not built", headers=SECURITY_HEADERS)
        return FileResponse(path, headers=SECURITY_HEADERS)

    @router.get("/api/overview")
    def overview(response: Response, hours: int = Query(24, ge=1, le=720)):
        with connection(response) as conn:
            metrics = conn.execute(f"""
                SELECT count(*) FILTER (WHERE kind='request') AS requests,
                  count(DISTINCT user_key) FILTER (WHERE kind='request') AS active_users,
                  count(DISTINCT task_id) FILTER (WHERE kind='result' AND outcome='failed') AS failed_requests,
                  round(percentile_cont(0.95) WITHIN GROUP (ORDER BY duration_ms)
                    FILTER (WHERE kind='delivery' AND name <> 'reply_send_expired'))::integer p95_ms,
                  sum(input_tokens) AS input_tokens, sum(output_tokens) AS output_tokens,
                  count(*) FILTER (WHERE kind='model' AND (input_tokens IS NULL OR output_tokens IS NULL)) AS unknown_token_attempts,
                  max(created_at) AS last_event_at
                FROM eureka_ops.events WHERE {recent}
            """, (*scope, hours)).fetchone()
            failures = conn.execute(f"""
                SELECT trace_id,kind,name,outcome,created_at FROM eureka_ops.events
                WHERE {recent} AND outcome IN ('failed','unknown','unavailable','denied','error','timeout')
                ORDER BY created_at DESC LIMIT 15
            """, (*scope, hours)).fetchall()
            health = conn.execute("""
                SELECT sum(dropped_events) AS dropped_events,max(updated_at) AS last_collector_at
                FROM eureka_ops.collector_health WHERE tenant_id=%s AND installation_id=%s
                  AND updated_at >= now() - interval '1 day'
            """, scope).fetchone()
        return {**metrics, **health, "recent": failures}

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
                  count(DISTINCT task_id) FILTER (WHERE kind='result' AND outcome='failed') AS failed_requests,
                  sum(input_tokens) AS input_tokens,sum(output_tokens) AS output_tokens,max(created_at) AS last_seen
                FROM eureka_ops.events WHERE {recent} AND user_key IS NOT NULL
                GROUP BY user_key ORDER BY requests DESC,user_key LIMIT %s OFFSET %s
            """, (*scope, hours, limit, offset)).fetchall()
        return {"items": items, "limit": limit, "offset": offset}

    @router.get("/api/traces/{trace_id}")
    def trace(response: Response, trace_id: UUID):
        with connection(response) as conn:
            items = conn.execute("""
                SELECT event_id,kind,name,outcome,created_at,duration_ms,
                    details || jsonb_build_object('task_id',task_id,'input_tokens',input_tokens,
                                                   'output_tokens',output_tokens) AS details
                FROM eureka_ops.events WHERE tenant_id=%s AND installation_id=%s AND trace_id=%s
                ORDER BY created_at,event_id LIMIT 201
            """, (*scope, trace_id)).fetchall()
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

    app.include_router(router)
    assets = settings.static_dir / "assets"
    if assets.is_dir():
        app.mount("/admin/assets", AuthorizedAssets(assets, authorize_asset), name="ops-assets")
