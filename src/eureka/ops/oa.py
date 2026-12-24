"""Single-process DingTalk H5 console. Independent from business callbacks."""
from concurrent.futures import ThreadPoolExecutor
import logging
import hmac
import json
import os
from pathlib import Path
import secrets
from threading import Lock, BoundedSemaphore
from time import monotonic
from urllib.parse import urlencode, quote

import psycopg
import requests
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, RedirectResponse

from eureka.integrations.dingtalk.oauth import (
    _directory_token, _directory_staff_id, _object_request, _required_string,
    AuthorizationRejected, AuthorizationUnavailable, AUTHORIZATION_URL,
)
from eureka.ops.admin import SECURITY_HEADERS, Settings, mount_ops_admin
from eureka.ops.collector import usage_key
from eureka.integrations.dingtalk.calendar_freebusy import USER_GET_URL

COOKIE = "__Secure-alpha_ops"
STATE = "__Secure-alpha_oa_state"
ORIGIN = "https://eurekab.top:8443"


def exchange(code):
    token = _directory_token(os.environ["DINGTALK_CLIENT_ID"], os.environ["DINGTALK_CLIENT_SECRET"])
    result = _object_request(requests.post, "https://oapi.dingtalk.com/topapi/v2/user/getuserinfo",
                             params={"access_token": token}, json={"code": code})
    if result.get("errcode") != 0 or not isinstance(result.get("result"), dict):
        raise AuthorizationRejected("Invalid login")
    return result["result"].get("userid")


def web_exchange(code, client, tenant):
    secret = os.environ["DINGTALK_CLIENT_SECRET"]
    grant = _object_request(requests.post, "https://api.dingtalk.com/v1.0/oauth2/userAccessToken",
                            json={"clientId":client, "clientSecret":secret, "code":code,
                                  "grantType":"authorization_code"})
    if grant.get("corpId") != tenant:
        raise AuthorizationRejected("Unexpected organization")
    profile = _object_request(requests.get, "https://api.dingtalk.com/v1.0/contact/users/me",
                              headers={"x-acs-dingtalk-access-token":_required_string(grant,"accessToken")})
    return _directory_staff_id(_directory_token(client,secret),_required_string(profile,"unionId"))


def reject(status):
    raise HTTPException(status, "Access denied", headers=SECURITY_HEADERS)


class AlphaBridge:
    """Only pseudonymous, allowlisted identities leave the Alpha namespace."""
    endpoint = "https://ops-identity.alpha-eureka-dev.svc.cluster.local:8443/verify"

    def __init__(self):
        self.token = os.environ["OPS_BRIDGE_TOKEN"]
        if len(self.token) < 32:
            raise RuntimeError("Missing bridge credential")

    def call(self, action, value=""):
        try:
            with requests.Session() as client:
                client.trust_env = False
                r = client.post(self.endpoint, json={"action":action,"value":value},
                                headers={"Authorization":"Bearer " + self.token},
                                verify="/etc/bridge/tls.crt", timeout=(2,12), allow_redirects=False)
                if r.status_code == 403:
                    reject(403)
                if r.status_code != 200:
                    reject(503)
                return r.json()
        except (requests.RequestException, ValueError):
            reject(503)


def identity_service():
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    token = os.environ["OPS_BRIDGE_TOKEN"]
    if len(token) < 32:
        raise RuntimeError("Missing bridge credential")
    login = Login(Path("/etc/ops/members"), os.environ["DINGTALK_TENANT_ID"],
                  os.environ["DINGTALK_CLIENT_ID"], token.encode())

    def pseudonym(user):
        return hmac.digest(login.key, (login.tenant + "/" + user).encode(), "sha256").hex()

    @app.post("/verify")
    def verify(request: Request, payload: dict):
        if not hmac.compare_digest(request.headers.get("authorization","").encode(), ("Bearer "+token).encode()):
            reject(403)
        action, value = payload.get("action"), payload.get("value")
        if action == "identity":
            return {"clientId": login.client, "corpId": login.tenant}
        if not isinstance(value,str) or not 1 <= len(value) <= 1024:
            reject(400)
        if action == "check":
            return {"allowed": any(hmac.compare_digest(pseudonym(a).encode(), value.encode())
                                   for a in login.roster())}
        if action not in ("web","client"):
            reject(400)
        try:
            actor = web_exchange(value,login.client,login.tenant) if action=="web" else exchange(value)
        except AuthorizationRejected:
            reject(403)
        except AuthorizationUnavailable:
            reject(503)
        if not login.allowed(actor):
            reject(403)
        return {"id":pseudonym(actor)}

    return app


class Login:
    prefix = "/alpha/admin"

    def __init__(self, members, tenant, client, identity_key, bridge=None):
        self.bridge = bridge
        if bridge:
            self.prefix = "/ops/admin"
        self.cookie = "__Secure-eureka_ops" if bridge else COOKIE
        self.state_cookie = "__Secure-eureka_state" if bridge else STATE
        self.members, self.tenant, self.client = members, tenant, client
        self.key = identity_key
        self.sessions = {}
        self.pending = {}
        self.lock = Lock()
        self.slots = BoundedSemaphore(3)
        self.names = {}
        self.name_lock = Lock()
        self.resolving = set()
        self.directory = ThreadPoolExecutor(max_workers=3, thread_name_prefix="ops-directory")

    def roster(self):
        try:
            roster = json.loads(self.members.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return []
        if isinstance(roster, list) and all(
            isinstance(i, str) and i.strip() and i == i.strip() and i != "*" for i in roster
        ):
            return roster
        return []

    def allowed(self, actor):
        return isinstance(actor, str) and actor in self.roster()

    def _usage_actors(self, installation, keys):
        with psycopg.connect(os.environ["EUREKA_OPS_REVIEW_DSN"], connect_timeout=2,
                             options="-c default_transaction_read_only=on -c statement_timeout=1000 -c lock_timeout=200") as db:
            return db.execute("""
                SELECT user_key,actor_ref FROM eureka_ops.usage_actors
                WHERE tenant_id=%s AND installation_id=%s AND user_key=ANY(%s)
            """, (self.tenant, installation, list(keys))).fetchall()

    def _resolve_names(self, entries):
        token = None
        try:
            for key, actor in entries.items():
                name = None
                try:
                    token = token or _directory_token(self.client, os.environ["DINGTALK_CLIENT_SECRET"])
                    data = _object_request(requests.post, USER_GET_URL,
                                           params={"access_token": token}, json={"userid": actor})
                    profile = data.get("result")
                    if (data.get("errcode") == 0 and isinstance(profile, dict)
                            and profile.get("userid") == actor):
                        name = _required_string(profile, "name").strip() or None
                except (AuthorizationRejected, AuthorizationUnavailable):
                    # Skip the rest of the batch if the application token is unavailable.
                    if not token:
                        break
                with self.name_lock:
                    self.names[key] = (monotonic() + (900 if name else 60), name)
        finally:
            with self.name_lock:
                for key in entries:
                    self.names.setdefault(key, (monotonic() + 60, None))
                self.resolving.difference_update(entries)

    def label_users(self, items, installation):
        secret = os.getenv("EUREKA_OPS_IDENTITY_KEY", "").encode()
        keys = {row.get("user_key") for row in items} - {None, ""}
        if len(secret) < 32 or not keys:
            return
        actors = {usage_key(secret, self.tenant, installation, a): a for a in self.roster()}
        if self.bridge and keys - actors.keys():
            try:
                for key, actor in self._usage_actors(installation, keys - actors.keys()):
                    if key in keys and usage_key(secret, self.tenant, installation, actor) == key:
                        actors[key] = actor
            except psycopg.Error as exc:
                logging.getLogger(__name__).warning("ops_usage_lookup_failed type=%s", type(exc).__name__)
        # Never hold a database connection or login lock across directory calls.
        with self.name_lock:
            now = monotonic()
            self.names = {k: v for k, v in self.names.items() if v[0] > now}
            pending = {k: a for k, a in actors.items()
                       if k in keys and k not in self.names and k not in self.resolving}
            if len(self.resolving) + len(pending) > 300:
                pending = {}
            self.resolving.update(pending)
        if pending:
            future = self.directory.submit(self._resolve_names, pending)
            try:
                future.result(timeout=3)
            except TimeoutError:
                # A later refresh can use the completed lookups.
                pass
        with self.name_lock:
            for item in items:
                key = item.get("user_key")
                if key in actors and (name := self.names.get(key, (0, None))[1]):
                    item["display_name"] = name

    def current(self, request):
        sid = request.cookies.get(self.cookie)
        with self.lock:
            actor, expiry, remote = self.sessions.get(sid, (None, 0, False))
        if actor and expiry > monotonic():
            if remote:
                if self.bridge.call("check", actor).get("allowed") is True:
                    return "alpha/" + actor
            elif self.allowed(actor):
                return "local/" + actor if self.bridge else actor
        with self.lock:
            self.sessions.pop(sid, None)
        return None

    def require(self, request: Request):
        actor = self.current(request)
        if not actor:
            reject(401)
        if request.method == "POST":
            self.check_post(request, "review")
        request.state.operator = "oa-" + hmac.digest(self.key, actor.encode(), "sha256").hex()[:32]

    @staticmethod
    def check_post(request, action):
        if request.headers.get("origin") != ORIGIN or request.headers.get("x-ops-action") != action:
            reject(403)

    def mount(self, app, static):
        @app.get(self.prefix + "/")
        def landing(request: Request):
            page = "index.html" if self.current(request) else "login.html"
            return FileResponse(static / page, headers=SECURITY_HEADERS)

        def organization(request):
            if not request.query_params:
                return False
            if self.bridge and list(request.query_params.multi_items()) == [("org","alpha")]:
                return True
            reject(400)

        def config(remote):
            return self.bridge.call("identity") if remote else {"corpId":self.tenant, "clientId":self.client}

        @app.get(self.prefix + "/identity")
        def identity(request: Request):
            return JSONResponse(config(organization(request)), headers=SECURITY_HEADERS)

        @app.post(self.prefix + "/login")
        def login(request: Request, payload: dict):
            self.check_post(request, "login")
            code = payload.get("code")
            if set(payload) != {"code"} or not isinstance(code, str) or not 1 <= len(code.strip()) <= 1024:
                reject(400)
            return finish(request, code, remote=organization(request))

        @app.get(self.prefix + "/login")
        def web(request: Request):
            params = request.query_params
            if not params or "org" in params:
                remote = organization(request)
                provider = config(remote)
                state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                with self.lock:
                    now = monotonic()
                    self.pending = {s:v for s,v in self.pending.items() if v[1] > now}
                    if len(self.pending) >= 512:
                        reject(429)
                    self.pending[state] = (browser, now+300, remote)
                url = AUTHORIZATION_URL + "?" + urlencode({
                    "client_id":provider["clientId"], "corpId":provider["corpId"], "response_type":"code",
                    "redirect_uri":ORIGIN+self.prefix+"/login", "scope":"openid corpid",
                    "state":state, "prompt":"consent"}, quote_via=quote)
                response = RedirectResponse(url, status_code=303, headers=SECURITY_HEADERS)
                response.set_cookie(self.state_cookie,browser,secure=True,httponly=True,samesite="lax",
                                    max_age=300,path=self.prefix+"/login")
                return response
            states, codes = params.getlist("state"), params.getlist("authCode")
            if len(states)!=1 or len(codes)!=1 or not 1 <= len(codes[0].strip()) <= 1024:
                reject(400)
            with self.lock:
                browser, expires, remote = self.pending.get(states[0], ("",0,False))
                if expires <= monotonic() or not hmac.compare_digest(
                        browser.encode(),request.cookies.get(self.state_cookie,"").encode()):
                    reject(403)
                del self.pending[states[0]]
            return finish(request,codes[0],web_login=True, remote=remote)

        def finish(request, code, web_login=False, remote=False):
            if not self.slots.acquire(False):
                reject(429)
            try:
                if remote:
                    actor = self.bridge.call("web" if web_login else "client", code).get("id")
                    if not isinstance(actor, str) or len(actor) != 64:
                        reject(403)
                else:
                    actor = web_exchange(code,self.client,self.tenant) if web_login else exchange(code)
            except AuthorizationRejected:
                reject(403)
            except AuthorizationUnavailable:
                reject(503)
            finally:
                self.slots.release()
            if not remote and not self.allowed(actor):
                reject(403)
            sid = secrets.token_urlsafe(32)
            with self.lock:
                now = monotonic()
                self.sessions = {k:v for k,v in self.sessions.items() if v[1] > now}
                self.sessions.pop(request.cookies.get(self.cookie), None)
                if len(self.sessions) >= 256:
                    reject(429)
                self.sessions[sid] = (actor, now+7200, remote)
            if web_login:
                response = RedirectResponse(self.prefix+"/",status_code=303,headers=SECURITY_HEADERS)
                response.delete_cookie(self.state_cookie,path=self.prefix+"/login",secure=True,httponly=True)
            else:
                response = Response(status_code=204, headers=SECURITY_HEADERS)
            response.set_cookie(self.cookie, sid, path=self.prefix+"/", max_age=7200,
                                secure=True, httponly=True, samesite="lax" if web_login else "strict")
            return response

        @app.post(self.prefix + "/logout")
        def logout(request: Request):
            self.check_post(request, "logout")
            with self.lock:
                self.sessions.pop(request.cookies.get(self.cookie), None)
            response = Response(status_code=204, headers=SECURITY_HEADERS)
            response.delete_cookie(self.cookie, path=self.prefix+"/", secure=True, httponly=True, samesite="strict")
            return response


def create():
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    settings = Settings(os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"],
                        os.environ["EUREKA_OPS_READ_DSN"], "", "", Path("/app/ops-admin"))
    key = bytes.fromhex(os.environ["EUREKA_OPS_PAYLOAD_KEY"])
    if len(key) != 32 or not os.environ["EUREKA_OPS_REVIEW_DSN"] or not os.environ["DINGTALK_CLIENT_SECRET"]:
        raise RuntimeError("Missing console configuration")
    oa = Login(Path("/etc/ops/members"), settings.tenant, os.environ["DINGTALK_CLIENT_ID"],
               hmac.digest(key, b"oa-audit", "sha256"),
               AlphaBridge() if os.getenv("OPS_BRIDGE_TOKEN") else None)
    mount_ops_admin(app, settings, oa=oa)
    return app
