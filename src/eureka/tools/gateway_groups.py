"""Search internal groups using the original private task's delegated grant."""
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource, GROUP_PAGE_BUDGET
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import resolve_active_delegated_token
from eureka.workplace.entities import Resolution, resolve_entities
from eureka.workplace.query import parse_query

GROUP_SEARCH_TOOL = "workplace.groups.search"


def search_visible_groups(conn, oauth, lease, name: str, *, dws_mcp, credential_ref) -> Resolution:
    query = parse_query({"kind": "group", "name": name})
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
    if oauth is None or dws_mcp is None or not dws_mcp.allows_group_search(principal):
        return Resolution("denied")
    try:
        ref, token = resolve_active_delegated_token(conn, oauth, principal)
    except PermissionError:
        return Resolution("denied")
    except AuthorizationUnavailable:
        return Resolution("unavailable")
    if ref != credential_ref:
        return Resolution("denied")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsGroupMcpSource(principal, dws_mcp, token, current)
    result = resolve_entities(source, principal, query, page_budget=GROUP_PAGE_BUDGET)
    return result if current() else Resolution("denied")
