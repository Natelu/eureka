"""Single-process DingTalk H5 console. Independent from business callbacks."""
import hmac
import json
import os
from pathlib import Path
import secrets
from threading import Lock, BoundedSemaphore
from time import monotonic
from urllib.parse import urlencode, quote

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


class Login:
    prefix = "/alpha/admin"

    def __init__(self, members, tenant, client, identity_key):
        self.members, self.tenant, self.client = members, tenant, client
        self.key = identity_key
        self.sessions = {}
        self.pending = {}
        self.lock = Lock()
        self.slots = BoundedSemaphore(3)
        self.names = {}
        self.name_lock = Lock()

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

    def label_users(self, items, installation):
        secret = os.getenv("EUREKA_OPS_IDENTITY_KEY", "").encode()
        if len(secret) < 32 or not items:
            return
        actors = {usage_key(secret, self.tenant, installation, a): a for a in self.roster()}
        token = None
        # Never hold a database connection or the login lock during directory calls.
        with self.name_lock:
            for item in items:
                key = item["user_key"]
                if key not in actors:
                    continue
                expiry, name = self.names.get(key, (0, None))
                if expiry <= monotonic():
                    name = None
                    try:
                        token = token or _directory_token(self.client, os.environ["DINGTALK_CLIENT_SECRET"])
                        data = _object_request(requests.post, USER_GET_URL,
                                               params={"access_token": token}, json={"userid": actors[key]})
                        profile = data.get("result")
                        if (data.get("errcode") == 0 and isinstance(profile, dict)
                                and profile.get("userid") == actors[key]):
                            name = _required_string(profile, "name").strip() or None
                    except (AuthorizationRejected, AuthorizationUnavailable):
                        # Fail closed for names while keeping anonymous usage available.
                        pass
                    self.names[key] = (monotonic() + (900 if name else 60), name)
                if name:
                    item["display_name"] = name

    def current(self, request):
        sid = request.cookies.get(COOKIE)
        with self.lock:
            actor, expiry = self.sessions.get(sid, (None, 0))
            if expiry <= monotonic() or not self.allowed(actor):
                self.sessions.pop(sid, None)
                return None
            return actor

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

        @app.get(self.prefix + "/identity")
        def identity():
            return JSONResponse({"corpId": self.tenant, "clientId": self.client}, headers=SECURITY_HEADERS)

        @app.post(self.prefix + "/login")
        def login(request: Request, payload: dict):
            self.check_post(request, "login")
            code = payload.get("code")
            if set(payload) != {"code"} or not isinstance(code, str) or not 1 <= len(code.strip()) <= 1024:
                reject(400)
            return finish(request, code)

        @app.get(self.prefix + "/login")
        def web(request: Request):
            params = request.query_params
            if not params:
                state, browser = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
                with self.lock:
                    now = monotonic()
                    self.pending = {s:v for s,v in self.pending.items() if v[1] > now}
                    if len(self.pending) >= 512:
                        reject(429)
                    self.pending[state] = (browser, now+300)
                url = AUTHORIZATION_URL + "?" + urlencode({
                    "client_id":self.client, "corpId":self.tenant, "response_type":"code",
                    "redirect_uri":ORIGIN+self.prefix+"/login", "scope":"openid corpid",
                    "state":state, "prompt":"consent"}, quote_via=quote)
                response = RedirectResponse(url, status_code=303, headers=SECURITY_HEADERS)
                response.set_cookie(STATE,browser,secure=True,httponly=True,samesite="lax",
                                    max_age=300,path=self.prefix+"/login")
                return response
            states, codes = params.getlist("state"), params.getlist("authCode")
            if len(states)!=1 or len(codes)!=1 or not 1 <= len(codes[0].strip()) <= 1024:
                reject(400)
            with self.lock:
                browser, expires = self.pending.get(states[0], ("",0))
                if expires <= monotonic() or not hmac.compare_digest(
                        browser.encode(),request.cookies.get(STATE,"").encode()):
                    reject(403)
                del self.pending[states[0]]
            return finish(request,codes[0],web_login=True)

        def finish(request, code, web_login=False):
            if not self.slots.acquire(False):
                reject(429)
            try:
                actor = web_exchange(code,self.client,self.tenant) if web_login else exchange(code)
            except AuthorizationRejected:
                reject(403)
            except AuthorizationUnavailable:
                reject(503)
            finally:
                self.slots.release()
            if not self.allowed(actor):
                reject(403)
            sid = secrets.token_urlsafe(32)
            with self.lock:
                now = monotonic()
                self.sessions = {k:v for k,v in self.sessions.items() if v[1] > now}
                self.sessions.pop(request.cookies.get(COOKIE), None)
                if len(self.sessions) >= 256:
                    reject(429)
                self.sessions[sid] = (actor, now+7200)
            if web_login:
                response = RedirectResponse(self.prefix+"/",status_code=303,headers=SECURITY_HEADERS)
                response.delete_cookie(STATE,path=self.prefix+"/login",secure=True,httponly=True)
            else:
                response = Response(status_code=204, headers=SECURITY_HEADERS)
            response.set_cookie(COOKIE, sid, path=self.prefix+"/", max_age=7200,
                                secure=True, httponly=True, samesite="lax" if web_login else "strict")
            return response

        @app.post(self.prefix + "/logout")
        def logout(request: Request):
            self.check_post(request, "logout")
            with self.lock:
                self.sessions.pop(request.cookies.get(COOKIE), None)
            response = Response(status_code=204, headers=SECURITY_HEADERS)
            response.delete_cookie(COOKIE, path=self.prefix+"/", secure=True, httponly=True, samesite="strict")
            return response


def create():
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None, redirect_slashes=False)
    settings = Settings(os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"],
                        os.environ["EUREKA_OPS_READ_DSN"], "", "", Path("/app/ops-admin"))
    key = bytes.fromhex(os.environ["EUREKA_OPS_PAYLOAD_KEY"])
    if len(key) != 32 or not os.environ["EUREKA_OPS_REVIEW_DSN"] or not os.environ["DINGTALK_CLIENT_SECRET"]:
        raise RuntimeError("Missing console configuration")
    oa = Login(Path("/etc/ops/members"), settings.tenant, os.environ["DINGTALK_CLIENT_ID"],
               hmac.digest(key, b"oa-audit", "sha256"))
    mount_ops_admin(app, settings, oa=oa)
    return app
