"""Todo list read routing (DWS MCP, OAuth 2.1 MCP, OpenAPI) and write dispatch."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from psycopg.pq import TransactionStatus

from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.identity.mcp_authorization import (
    PROVIDER_TODO_MCP, mcp_grant_is_current, read_active_mcp_grant, update_refreshed_mcp_grant,
)
from eureka.integrations.dingtalk.dws_mcp import COVERAGE_PERSONAL_ORG_DELEGATED, DwsTodoMcpSource
from eureka.integrations.dingtalk.oauth import (
    AuthorizationRejected, AuthorizationUnavailable, resolve_employee_union_id,
)
from eureka.integrations.dingtalk.todo import OwnTodoSource, TodoListResult
from eureka.integrations.dingtalk.todo_mcp import TodoMcpSource, refresh_todo_mcp_token
from eureka.tasks.leases import profile_subject
from eureka.tasks.todo_jobs import process_todo_write
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token

TODO_LIST_TOOL = "workplace.todo.list_tasks"


def read_todo_list(conn, oauth, lease, *, is_done=False, pilot_actor=None, todo_mcp=None, dws_mcp=None,
                   expected_ref=None):
    """Use the private task's actor to read bounded todo items (DWS MCP > OAuth 2.1 MCP > OpenAPI org)."""
    if is_done is not None and type(is_done) is not bool:
        raise ValueError("expected a valid todo status filter")
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if dws_mcp is not None and oauth is not None and dws_mcp.allows(principal):
        result = read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, principal, is_done=is_done, expected_ref=expected_ref)
    elif todo_mcp is not None:
        result = read_todo_mcp_pilot(conn, todo_mcp, principal, is_done=is_done)
    else:
        result = read_todo_pilot(conn, oauth, principal, is_done=is_done, pilot_actor=pilot_actor,
                                 expected_ref=expected_ref)
    if is_done is None or result.status not in {"ok", "partial"}:
        return result
    filtered = tuple(item for item in result.items if item.done is is_done)
    return replace(result, status="partial", items=filtered) if len(filtered) != len(result.items) else result


def read_todo_dws_mcp_pilot(conn, oauth, dws_mcp, principal, *, is_done=False, expected_ref=None):
    """Read personal + org todos via DWS MCP reusing the employee's E-004 delegated grant."""
    cov = COVERAGE_PERSONAL_ORG_DELEGATED
    if not dws_mcp.allows(principal):
        return TodoListResult("denied", coverage=cov)
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("DWS MCP pilot requires its own transactions")
    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return TodoListResult("denied", coverage=cov)
    except AuthorizationUnavailable:
        return TodoListResult("unavailable", coverage=cov)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsTodoMcpSource(principal, dws_mcp, access_token, current, ref)
    return source.list_personal_todos(principal, is_done=is_done)


def read_todo_mcp_pilot(conn, todo_mcp, principal, *, is_done=False):
    """Read personal + org todos in the current org via the user's OAuth 2.1 Todo MCP grant."""
    expected = Principal(todo_mcp.binding.tenant_id, todo_mcp.binding.installation_id, todo_mcp.actor)
    if principal != expected:
        return TodoListResult("denied", coverage="personal_org")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo MCP pilot requires its own transactions")
    try:
        grant = read_active_mcp_grant(conn, principal, provider=PROVIDER_TODO_MCP, cipher=todo_mcp.cipher)
    except PermissionError:
        return TodoListResult("denied", coverage="personal_org")
    if grant is None:
        return TodoListResult("denied", coverage="personal_org")

    now = datetime.now(timezone.utc)
    access_token = grant.access_token
    if grant.expires_at is None or grant.expires_at <= now + timedelta(minutes=5):
        if grant.refresh_token:
            try:
                refreshed = refresh_todo_mcp_token(todo_mcp, grant.refresh_token)
                sealed_access = todo_mcp.cipher.seal_mcp_token(
                    principal, grant.credential_ref, refreshed.access_token, kind="access",
                )
                sealed_refresh = (
                    todo_mcp.cipher.seal_mcp_token(
                        principal, grant.credential_ref, refreshed.refresh_token, kind="refresh",
                    )
                    if refreshed.refresh_token is not None else None
                )
                if not update_refreshed_mcp_grant(
                    conn, principal, provider=PROVIDER_TODO_MCP, expected_ref=grant.credential_ref,
                    new_expires_at=refreshed.expires_at, sealed_access=sealed_access,
                    sealed_refresh=sealed_refresh,
                ):
                    return TodoListResult("denied", coverage="personal_org")
                access_token = refreshed.access_token
            except AuthorizationRejected:
                return TodoListResult("denied", coverage="personal_org")
            except AuthorizationUnavailable:
                if grant.expires_at is None or grant.expires_at <= now:
                    return TodoListResult("unavailable", coverage="personal_org")
        elif grant.expires_at is None or grant.expires_at <= now:
            return TodoListResult("denied", coverage="personal_org")

    def current():
        return mcp_grant_is_current(conn, principal, provider=PROVIDER_TODO_MCP, credential_ref=grant.credential_ref)

    source = TodoMcpSource(principal, todo_mcp.resource, access_token, current, grant.credential_ref)
    result = source.list_personal_todos(principal, is_done=is_done)
    return replace(result, mcp_credential_ref=grant.credential_ref)


def read_todo_pilot(conn, oauth, principal, *, is_done=False, pilot_actor, expected_ref=None):
    """Read the admitted employee's org todo list using their active delegated credential."""
    if (principal.scope[:2] != (oauth.binding.tenant_id, oauth.binding.installation_id)
            or not actor_admitted(principal.actor, pilot_actor)):
        return TodoListResult("denied")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("todo read pilot requires its own transactions")
    resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
    try:
        ref, token = oauth.cipher.active_credential(conn, principal)
        if expected_ref is not None and ref != expected_ref:
            return TodoListResult("denied")
        union_id = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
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

    def resolve(principal, *, expected_ref=None):
        if (principal.scope[:2] != (tenant, installation)
                or not actor_admitted(principal.actor, pilot.actor)):
            return None
        resolve_union = gateway_dep("resolve_employee_union_id", resolve_employee_union_id)
        try:
            ref, token = oauth.cipher.active_credential(conn, principal)
            if expected_ref is not None and ref != expected_ref:
                return None
            union_id = resolve_union(principal, oauth.client_id, oauth.client_secret, token)
        except (PermissionError, AuthorizationUnavailable):
            return None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        return OwnTodoSource(principal, union_id, token, current, ref) if current() else None

    return process_todo_write(conn, tenant, installation, pilot.cipher, resolve, admitted=True, pilot_actor=pilot.actor)
