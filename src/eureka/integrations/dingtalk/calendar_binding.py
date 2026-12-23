"""Resolve a personal main calendar using an admitted, staff-bound OAuth grant."""
from urllib.parse import quote

import requests
from psycopg.pq import TransactionStatus

from eureka.integrations.dingtalk.calendar import OwnCalendarSource
from eureka.integrations.dingtalk.oauth import (
    AuthorizationRejected,
    AuthorizationUnavailable,
    _object_request,
    resolve_employee_union_id,
)
from eureka.integrations.dingtalk.reply import ORIGIN


def _valid_id(value):
    return isinstance(value, str) and value.strip() == value and bool(value) and value not in (".", "..")


def _primary_calendar(response):
    result = response.get("response")
    if not isinstance(result, dict) or not isinstance(result.get("calendars"), list):
        return None
    calendars = result["calendars"]
    if any(not isinstance(calendar, dict) or not isinstance(calendar.get("type"), str) for calendar in calendars):
        return None
    candidates = [calendar.get("id") for calendar in calendars if calendar["type"] == "primary"]
    if len(candidates) != 1 or not _valid_id(candidates[0]):
        return None
    return candidates[0]


def resolve_own_calendar(conn, principal, cipher, client_id, client_secret, *, admitted, expected_ref=None):
    """Discover one main calendar; the caller must establish the scope and provider admission."""
    if admitted is not True:
        return None
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("calendar binding must not hold a database transaction")
    try:
        ref, token = cipher.active_credential(conn, principal)
    except PermissionError:
        return None
    if expected_ref is not None and ref != expected_ref:
        return None

    def current():
        with conn.transaction():
            return cipher.credential_is_current(conn, principal, ref)

    try:
        union_id = resolve_employee_union_id(principal, client_id, client_secret, token)
        if not _valid_id(union_id) or not current():
            return None
        endpoint = f"{ORIGIN}/v1.0/calendar/users/{quote(union_id, safe='')}/calendars"
        reply = _object_request(requests.get, endpoint, headers={"x-acs-dingtalk-access-token": token})
    except (AuthorizationRejected, AuthorizationUnavailable):
        return None
    calendar_id = _primary_calendar(reply)
    if calendar_id is None or not current():
        return None
    return OwnCalendarSource(principal, union_id, calendar_id, token, current, credential_ref=ref)
