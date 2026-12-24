from fastapi import FastAPI
from fastapi.testclient import TestClient
from uuid import uuid4

from eureka.ops import oa
from eureka.ops.admin import Settings, mount_ops_admin


def test_roster_usage_names(tmp_path, monkeypatch):
    members = tmp_path / "members"
    members.write_text('["A","B","C"]')
    login = oa.Login(members, "T", "app", b"audit")
    monkeypatch.setenv("EUREKA_OPS_IDENTITY_KEY", "k"*32)
    monkeypatch.setenv("DINGTALK_CLIENT_SECRET", "test")
    monkeypatch.setattr(oa, "_directory_token", lambda *_: "test")
    calls = []

    def lookup(*args, json, **kwargs):
        calls.append(json["userid"])
        if json["userid"] == "C":
            raise oa.AuthorizationUnavailable("offline")
        return {"errcode": 0, "result": {"userid": "A", "name": "测试甲"}}

    monkeypatch.setattr(oa, "_object_request", lookup)
    keys = [oa.usage_key(b"k"*32, "T", "I", a) for a in "ABCD"]
    for _ in range(2):
        rows = [{"user_key": key} for key in keys]
        login.label_users(rows, "I")
        assert [r.get("display_name") for r in rows] == ["测试甲", None, None, None]
    rows = [{"user_key": keys[0]}]
    login.label_users(rows, "other")
    members.write_text('["B"]')
    login.label_users(rows, "I")
    assert "display_name" not in rows[0]
    assert calls == list("ABC")


def test_oa_only_session_and_revocation(tmp_path, monkeypatch):
    members = tmp_path / "members"
    members.write_text('["A","B","C"]')
    for name in ("login", "index"):
        (tmp_path / (name+".html")).write_text(name)
    login = oa.Login(members, "T", "app", b"key")
    app = FastAPI()
    mount_ops_admin(app, Settings("T","I","","","",tmp_path), oa=login)
    monkeypatch.setattr(oa, "exchange", lambda code: {"valid":"B"}.get(code, "D"))
    prefix = login.prefix
    headers = {"Origin":oa.ORIGIN, "X-Ops-Action":"login"}
    with TestClient(app, base_url=oa.ORIGIN) as c:
        assert c.get(prefix+"/").text == "login"
        assert c.get("/admin/").status_code == 404
        assert c.get(prefix+"/api/users").status_code == 401
        r = c.get(prefix+"/api/requests",auth=("",""))
        assert r.status_code == 401 and "www-authenticate" not in r.headers
        assert c.post(prefix+"/login",json={"code":"valid"}).status_code == 403
        assert c.post(prefix+"/login",json={"code":"valid"},headers={
            **headers, "Origin":"https://eurekab.top"}).status_code == 403
        assert c.post(prefix+"/login",json={"code":"bad"},headers=headers).status_code == 403
        assert c.post(prefix+"/login",json={"code":"bad","userid":"A"},headers=headers).status_code == 400
        r = c.post(prefix+"/login",json={"code":"valid"},headers=headers)
        assert r.status_code == 204
        assert all(v in r.headers["set-cookie"] for v in ("Secure","HttpOnly","SameSite=strict","Path=/alpha/admin/"))
        assert c.get(prefix+"/").text == "index"
        assert c.post(prefix+f"/api/requests/{uuid4()}/content").status_code == 403
        members.write_text("[]")
        assert c.get(prefix+"/").text == "login"
        members.write_text('["B"]')
        assert c.get(prefix+"/").text == "login"
        assert c.post(prefix+"/login",json={"code":"valid"},headers=headers).status_code == 204
        assert c.post(prefix+"/logout",headers={**headers,"X-Ops-Action":"logout"}).status_code == 204
        assert c.get(prefix+"/").text == "login"
        members.unlink()
        assert c.post(prefix+"/login",json={"code":"valid"},headers=headers).status_code == 403


def test_web_login_bound_to_browser_and_members(tmp_path, monkeypatch):
    from urllib.parse import urlsplit, parse_qs
    members = tmp_path / "members"
    members.write_text('["A"]')
    login = oa.Login(members, "T", "app", b"key")
    app = FastAPI()
    mount_ops_admin(app, Settings("T","I","","","",tmp_path),oa=login)
    monkeypatch.setattr(oa,"web_exchange",lambda code,*_:code)
    path = login.prefix + "/login"
    with TestClient(app,base_url=oa.ORIGIN,follow_redirects=False) as c:
        for code in ("D","A"):
            url = urlsplit(c.get(path).headers["location"])
            assert url.hostname == "login.dingtalk.com"
            args = parse_qs(url.query)
            assert args["redirect_uri"] == [oa.ORIGIN+path]
            params = {"authCode":code,"state":args["state"][0]}
            assert TestClient(app,base_url=oa.ORIGIN).get(path,params=params).status_code == 403
            result = c.get(path,params=params)
            assert result.status_code == (303 if code=="A" else 403)
            assert c.get(path,params=params).status_code == 403
        assert oa.COOKIE in c.cookies


def test_cross_company_login(tmp_path, monkeypatch):
    from urllib.parse import urlsplit, parse_qs
    remote = tmp_path/"alpha"
    local = tmp_path/"local"
    remote.write_text('["shared","alpha-only"]')
    local.write_text('["shared","local-only"]')
    for page in ("login","index"):
        (tmp_path/(page+".html")).write_text(page)
    monkeypatch.setenv("OPS_BRIDGE_TOKEN","k"*32)
    monkeypatch.setenv("DINGTALK_TENANT_ID","alpha")
    monkeypatch.setenv("DINGTALK_CLIENT_ID","remote-client")
    monkeypatch.setattr(oa,"Path",lambda _:remote)
    monkeypatch.setattr(oa,"exchange",lambda code:code)
    monkeypatch.setattr(oa,"web_exchange",lambda code,client,tenant:code)
    service = TestClient(oa.identity_service())
    assert service.post("/verify",json={"action":"identity"}).status_code == 403

    class Bridge:
        def call(self, action, value=""):
            r = service.post("/verify",json={"action":action,"value":value},
                             headers={"Authorization":"Bearer "+"k"*32})
            if r.status_code != 200:
                oa.reject(r.status_code)
            return r.json()

    app = FastAPI()
    login = oa.Login(local,"local","app",b"key",Bridge())
    mount_ops_admin(app,Settings("local","I","","","",tmp_path),oa=login)
    p = "/ops/admin/"
    h = {"Origin":oa.ORIGIN,"X-Ops-Action":"login"}
    with TestClient(app,base_url=oa.ORIGIN,follow_redirects=False) as c:
        assert c.get(p+"identity?org=alpha").json()["corpId"] == "alpha"
        assert c.get(p+"identity").json()["corpId"] == "local"
        assert c.get(p+"identity?org=wrong").status_code == 400
        assert c.post(p+"login",headers=h,json={"code":"alpha-only"}).status_code == 403
        assert c.post(p+"login?org=alpha",headers=h,json={"code":"local-only"}).status_code == 403
        assert c.post(p+"login?org=alpha",headers=h,json={"code":"shared"}).status_code == 204
        assert c.get(p).text == "index"
        remote.write_text('["alpha-only"]')
        assert c.get(p).text == "login"
        assert c.post(p+"login",headers=h,json={"code":"shared"}).status_code == 204
        local.write_text("[]")
        assert c.get(p).text == "login"
        args = parse_qs(urlsplit(c.get(p+"login?org=alpha").headers["location"]).query)
        assert args["client_id"] == ["remote-client"]
        params = {"authCode":"alpha-only","state":args["state"][0]}
        assert c.get(p+"login",params=params).status_code == 303
        assert c.get(p).text == "index"
        assert c.get(p+"login",params=params).status_code == 403


def test_usage_names_never_expand_login_or_accept_unverified_keys(tmp_path, monkeypatch):
    members = tmp_path / "members"
    members.write_text('["admin"]')
    login = oa.Login(members, "T", "app", b"audit", bridge=object())
    monkeypatch.setenv("EUREKA_OPS_IDENTITY_KEY", "k"*32)
    monkeypatch.setenv("DINGTALK_CLIENT_SECRET", "test")
    monkeypatch.setattr(oa, "_directory_token", lambda *_: "test")
    employee, wrong, missing = [oa.usage_key(b"k"*32, "T", "I", a) for a in "ABC"]
    monkeypatch.setattr(login, "_usage_actors", lambda *_: [(employee, "A"), (wrong, "X")])
    calls = []

    def lookup(*args, json, **kwargs):
        calls.append(json["userid"])
        return {"errcode": 0, "result": {"userid": "A", "name": "Example"}}

    monkeypatch.setattr(oa, "_object_request", lookup)
    for installation in ("I", "I", "other"):
        rows = [{"user_key": key} for key in (employee, wrong, missing, None)]
        login.label_users(rows, installation)
        assert rows[0].get("display_name") == ("Example" if installation == "I" else None)
        assert all(set(row) == {"user_key"} for row in rows[1:])
        assert set(rows[0]) <= {"user_key", "display_name"}
    assert calls == ["A"]
    assert login.allowed("admin") and not login.allowed("A")

    def unavailable(*args):
        raise oa.psycopg.OperationalError()

    monkeypatch.setattr(login, "_usage_actors", unavailable)
    rows = [{"user_key": employee}]
    login.label_users(rows, "I")
    assert rows == [{"user_key": employee}]
