"""Static delegated tool dispatch with trusted task routing."""
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.documents import WorkspaceDocumentSource
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, resolve_employee_union_id
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck, check_self_profile
from eureka.integrations.dingtalk.todo import OwnTodoSource, TodoListResult
from eureka.tasks.calendar_jobs import process_calendar_write
from eureka.tasks.leases import profile_subject
from eureka.tasks.todo_jobs import process_todo_write
from eureka.workplace.query import DateRange
from eureka.workplace.retrieval import SearchRequest, SearchResult, SearchScope, retrieve

CALENDAR_TODAY_TOOL = "workplace.calendar.today"
CALENDAR_RANGE_TOOL = "workplace.calendar.list_events"
TODO_LIST_TOOL = "workplace.todo.list_tasks"
SELF_PROFILE_TOOL = "workplace.people.self_profile"
MAX_CALENDAR_DAYS = 14


@dataclass(frozen=True)
class ReadResult:
    check: ProfileCheck
    credential_ref: UUID | None = field(default=None, repr=False)


def invoke(conn, lease, tool_id, arguments, *, version, admitted_scopes, cipher):
    if (tool_id != SELF_PROFILE_TOOL or type(version) is not int or version != 1
            or SELF_PROFILE_SCOPE not in admitted_scopes):
        return ReadResult(ProfileCheck("Unsupported"))
    if not isinstance(arguments, dict) or arguments:
        return ReadResult(ProfileCheck("InvalidArgument"))

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
        try:
            credential_ref, token = cipher.active_credential(conn, principal)
        except PermissionError:
            return ReadResult(ProfileCheck("CredentialRevoked"))
    return ReadResult(check_self_profile(token), credential_ref)


def read_today_calendar(conn, oauth, lease, *, pilot_actor):
    """Use the private task's actor and a server-defined day for the calendar tool."""
    day = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    return read_calendar_range(conn, oauth, lease, day, day, pilot_actor=pilot_actor)


def read_calendar_range(conn, oauth, lease, start_date, end_date, *, pilot_actor):
    """Use the private task's actor and a bounded Asia/Shanghai inclusive date range."""
    if (type(start_date) is not date or type(end_date) is not date
            or start_date > end_date or (end_date - start_date).days >= MAX_CALENDAR_DAYS):
        raise ValueError("expected a bounded calendar date range")
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    zone = ZoneInfo("Asia/Shanghai")
    start = datetime.combine(start_date, time.min, zone)
    end = datetime.combine(end_date + timedelta(days=1), time.min, zone)
    dates = DateRange(start.astimezone(timezone.utc), end.astimezone(timezone.utc), zone.key)
    return read_calendar_pilot(conn, oauth, principal, dates, pilot_actor=pilot_actor)


def read_calendar_pilot(conn, oauth, principal, dates, *, pilot_actor):
    """Read the approved employee's main calendar using their delegated credential."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if not pilot_actor or principal != expected:
        return CalendarResult("denied")
    source = resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                                  admitted=True)
    if source is None:
        return CalendarResult("unavailable")
    return source.list_events(principal, dates)


def run_calendar_pilot(conn, oauth, pilot):
    """Run only the fixed calendar workflow with the configured installation and employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal, _plan):
        return resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                                    admitted=principal == Principal(tenant, installation, pilot.actor))

    return process_calendar_write(conn, tenant, installation, pilot.cipher, resolve, pilot_actor=pilot.actor)


def search_document_pilot(conn, oauth, principal, keyword, *, admitted, pilot_actor, workspace):
    """Search a workspace selected by trusted pilot configuration using only the employee's grant."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if admitted is not True or not pilot_actor or principal != expected:
        return SearchResult("denied")
    if (not isinstance(workspace, str) or not workspace.strip() or workspace.strip() != workspace
            or not isinstance(keyword, str) or not keyword.strip()
            or not keyword.isprintable() or len(keyword.encode()) > 256):
        raise ValueError("invalid document pilot scope or keyword")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("document pilot requires its own transactions")
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        operator = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return SearchResult("denied")
    except AuthorizationUnavailable:
        return SearchResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    scope = SearchScope(*principal.scope[:2], "document", workspace)
    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    return retrieve(source, principal, SearchRequest(scope, keyword=keyword.strip()), page_budget=1, visibility_budget=4)



def recheck_document_reply(conn, oauth, principal, scope, expected_ref, items):
    """Verify node visibility again using the original employee's current grant."""
    if oauth is None or expected_ref is None or not 1 <= len(items) <= 4:
        return ()
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if ref != expected_ref:
            return ()
        operator = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
    except (PermissionError, AuthorizationUnavailable):
        return ()

    def current():
        return oauth.cipher.credential_is_current(conn, principal, ref)

    source = WorkspaceDocumentSource(principal, scope, operator, token, current)
    visible = tuple(item for item in items if source.visible(principal, item) is True)
    return visible if current() else ()


def read_todo_list(conn, oauth, lease, *, is_done=False, pilot_actor):
    """Use the private task's actor to read bounded org todo items visible to that employee."""
    if is_done not in (None, True, False):
        raise ValueError("expected a valid todo status filter")
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    return read_todo_pilot(conn, oauth, principal, is_done=is_done, pilot_actor=pilot_actor)


def read_todo_pilot(conn, oauth, principal, *, is_done=False, pilot_actor):
    """Read the admitted employee's org todo list using their active delegated credential."""
    expected = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, pilot_actor)
    if not pilot_actor or principal != expected:
        return TodoListResult("denied")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo read pilot requires its own transactions")
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        union_id = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
    except PermissionError:
        return TodoListResult("denied")
    except AuthorizationUnavailable:
        return TodoListResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = OwnTodoSource(principal, union_id, token, current, ref)
    return source.list_org_tasks(principal, is_done=is_done)


def run_todo_pilot(conn, oauth, pilot):
    """Resolve a verified delegated binding for the sole admitted employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal):
        if principal != Principal(tenant, installation, pilot.actor):
            return None
        try:
            ref, token = oauth.cipher.active_credential(conn, principal)
            union_id = resolve_employee_union_id(principal, oauth.client_id, oauth.client_secret, token)
        except (PermissionError, AuthorizationUnavailable):
            return None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        return OwnTodoSource(principal, union_id, token, current, ref) if current() else None

    return process_todo_write(conn, tenant, installation, pilot.cipher, resolve, admitted=True, pilot_actor=pilot.actor)
