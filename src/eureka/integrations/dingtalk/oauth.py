"""Resolve a delegated grant to a staff ID in its bound DingTalk installation."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from time import monotonic
from urllib.parse import quote, urlencode

import requests

from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal, pending_principal
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE
from eureka.integrations.dingtalk.reply import ORIGIN

DIRECTORY = "https://oapi.dingtalk.com/topapi/user/getbyunionid"
AUTHORIZATION_URL = "https://login.dingtalk.com/oauth2/auth"


def send_invitation(conn, principal, task_id, *, settings, sender, profile_enabled=False,
                    calendar_read_actor=None, calendar_write_actor=None, todo_write_actor=None):
    state = settings.cipher.read_pending_state(conn, principal, task_id, settings.redirect_uri)
    scopes = ["openid", "corpid"]
    if profile_enabled:
        scopes.append(SELF_PROFILE_SCOPE)
    if (actor_admitted(principal.actor, calendar_read_actor)
            or (calendar_write_actor is not None and principal.actor == calendar_write_actor)):
        scopes.extend(("Calendar.Calendar.Read", "Calendar.Event.Read"))
    if calendar_write_actor is not None and principal.actor == calendar_write_actor:
        scopes.append("Calendar.Event.Write")
    if todo_write_actor is not None and principal.actor == todo_write_actor:
        scopes.append("Todo.PersonalTodo.Write")
    query = urlencode({
        "client_id": settings.client_id,
        "redirect_uri": settings.redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "corpId": principal.tenant,
        "prompt": "consent",
        "state": state,
    }, quote_via=quote)
    return sender.send_authorization(principal.actor, AUTHORIZATION_URL + "?" + query)


class AuthorizationRejected(PermissionError):
    """A grant or identity could not be verified."""


class AuthorizationUnavailable(Exception):
    """The identity provider failed to return a usable response."""


@dataclass(frozen=True)
class VerifiedGrant:
    principal: Principal
    expires_at: datetime
    access_token: str = field(repr=False)
    refresh_token: str | None = field(default=None, repr=False)


def _object_request(method, url, **kwargs):
    try:
        response = method(url, timeout=(3, 8), allow_redirects=False, **kwargs)
        if response.status_code == 429 or response.status_code >= 500:
            raise AuthorizationUnavailable("DingTalk identity service unavailable")
        if response.status_code == 200:
            result = response.json()
            if isinstance(result, dict):
                return result
            raise AuthorizationUnavailable("DingTalk identity response invalid")
    except (ValueError, requests.RequestException):
        pass
    else:
        raise AuthorizationRejected("DingTalk identity request failed")
    raise AuthorizationUnavailable("DingTalk identity service unavailable")


def _required_string(data, key):
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise AuthorizationRejected("DingTalk identity response incomplete")
    return value


def redeem_code(expected: Principal, client_id: str, client_secret: str, code: str) -> VerifiedGrant:
    """Redeem only for a pre-resolved installation and the original task requester."""
    if not all(isinstance(v, str) and v.strip() for v in (*expected.scope, client_id, client_secret, code)):
        raise AuthorizationRejected("incomplete authorization context")

    # Start the lifetime before exchanging the code so network latency cannot extend it.
    issued_at = datetime.now(timezone.utc)
    grant = _object_request(requests.post, ORIGIN + "/v1.0/oauth2/userAccessToken", json={
        "clientId": client_id, "clientSecret": client_secret,
        "code": code, "grantType": "authorization_code",
    })
    if grant.get("corpId") != expected.tenant:
        raise AuthorizationRejected("grant organization differs from the task")
    lifetime = grant.get("expireIn")
    if type(lifetime) is not int or not 0 < lifetime <= 86400:
        raise AuthorizationRejected("invalid delegated credential lifetime")
    token = _required_string(grant, "accessToken")
    raw_refresh = grant.get("refreshToken")
    refresh = raw_refresh.strip() if isinstance(raw_refresh, str) and raw_refresh.strip() else None
    resolve_employee_union_id(expected, client_id, client_secret, token)
    return VerifiedGrant(expected, issued_at + timedelta(seconds=lifetime), token, refresh)


def refresh_user_token(expected: Principal, client_id: str, client_secret: str,
                       refresh_token: str) -> VerifiedGrant:
    """Refresh an E-004 delegated grant and revalidate that it still resolves to the same employee."""
    if not all(isinstance(v, str) and v.strip() for v in (*expected.scope, client_id, client_secret, refresh_token)):
        raise AuthorizationRejected("incomplete refresh context")
    issued_at = datetime.now(timezone.utc)
    grant = _object_request(requests.post, ORIGIN + "/v1.0/oauth2/userAccessToken", json={
        "clientId": client_id, "clientSecret": client_secret,
        "refreshToken": refresh_token, "grantType": "refresh_token",
    })
    corp_id = grant.get("corpId")
    if corp_id is not None and corp_id != expected.tenant:
        raise AuthorizationRejected("refreshed grant organization differs from the task")
    lifetime = grant.get("expireIn")
    if type(lifetime) is not int or not 0 < lifetime <= 86400:
        raise AuthorizationRejected("invalid delegated credential lifetime")
    token = _required_string(grant, "accessToken")
    raw_refresh = grant.get("refreshToken")
    rotated_refresh = raw_refresh.strip() if isinstance(raw_refresh, str) and raw_refresh.strip() else None
    resolve_employee_union_id(expected, client_id, client_secret, token)
    return VerifiedGrant(expected, issued_at + timedelta(seconds=lifetime), token, rotated_refresh)


def resolve_employee_union_id(expected: Principal, client_id: str, client_secret: str, token: str) -> str:
    """Revalidate the delegated identity against the expected staff ID in this installation."""
    profile = _object_request(requests.get, ORIGIN + "/v1.0/contact/users/me",
                              headers={"x-acs-dingtalk-access-token": token})
    union_id = _required_string(profile, "unionId")
    staff_id = _directory_staff_id(_directory_token(client_id, client_secret), union_id)
    if staff_id != expected.actor:
        raise AuthorizationRejected("authorized employee differs from the task requester")
    return union_id


def _directory_token(client_id: str, client_secret: str) -> str:
    grant = _object_request(requests.post, ORIGIN + "/v1.0/oauth2/accessToken",
                            json={"appKey": client_id, "appSecret": client_secret})
    return _required_string(grant, "accessToken")


def _directory_staff_id(app_token: str, union_id: str) -> str:
    record = _object_request(requests.post, DIRECTORY,
                             params={"access_token": app_token},
                             json={"unionid": union_id})
    employee = record.get("result")
    if record.get("errcode") != 0 or not isinstance(employee, dict):
        raise AuthorizationRejected("staff mapping unavailable")
    if type(employee.get("contact_type")) is not int or employee["contact_type"] != 0:
        raise AuthorizationRejected("mapped identity is not an internal employee")
    return _required_string(employee, "userid")


def resolve_attendee_staff_ids(client_id, client_secret, union_ids, *, grant_is_current, deadline):
    """Resolve only previously verified meeting participants to internal staff IDs."""
    if not union_ids or monotonic() >= deadline or grant_is_current() is not True:
        return {}
    try:
        app_token = _directory_token(client_id, client_secret)
    except (AuthorizationRejected, AuthorizationUnavailable):
        return {}
    resolved = {}
    for union_id in union_ids:
        if grant_is_current() is not True:
            return {}
        if monotonic() >= deadline:
            break
        try:
            resolved[union_id] = _directory_staff_id(app_token, union_id)
        except (AuthorizationRejected, AuthorizationUnavailable):
            continue
    return resolved if grant_is_current() is True else {}


def redeem_callback(conn, binding, redirect_uri: str, state: str, code: str,
                    client_id: str, client_secret: str) -> VerifiedGrant:
    """Use the stored requester as the expected subject, then verify with DingTalk."""
    principal = pending_principal(conn, binding.tenant_id, binding.installation_id, state, redirect_uri)
    return redeem_code(principal, client_id, client_secret, code)
