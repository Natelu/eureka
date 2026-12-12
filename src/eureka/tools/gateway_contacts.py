"""Organization contact search routing via DWS Contact MCP reusing E-004 delegated grants."""
from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_contacts import (
    COVERAGE_CONTACT_ORG_DELEGATED,
    ContactSearchResult,
    DwsContactMcpSource,
    resolve_contact_search,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.entities import Resolution

CONTACT_SEARCH_TOOL = "workplace.people.search"


def search_org_contacts(conn, oauth, lease, name: str, *, dws_mcp=None, expected_ref=None,
                        expected_job_number=None) -> ContactSearchResult:
    """Resolve the private task's requester and search visible colleagues in the current organization."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError("expected a non-empty contact search query")
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if dws_mcp is not None and oauth is not None and dws_mcp.allows(principal):
        return search_org_contacts_dws_mcp_pilot(
            conn, oauth, dws_mcp, principal, name, expected_ref=expected_ref, expected_job_number=expected_job_number,
        )
    return ContactSearchResult(Resolution("denied"), coverage=COVERAGE_CONTACT_ORG_DELEGATED)


def search_org_contacts_dws_mcp_pilot(conn, oauth, dws_mcp, principal: Principal, name: str,
                                      *, expected_ref=None, expected_job_number=None) -> ContactSearchResult:
    """Search organization colleagues via DWS Contact MCP reusing the employee's E-004 delegated grant."""
    cov = COVERAGE_CONTACT_ORG_DELEGATED
    if dws_mcp is None or oauth is None or not dws_mcp.allows(principal):
        return ContactSearchResult(Resolution("denied"), coverage=cov)
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("DWS contact MCP pilot requires its own transactions")
    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return ContactSearchResult(Resolution("denied"), coverage=cov)
    except AuthorizationUnavailable:
        return ContactSearchResult(Resolution("unavailable"), coverage=cov)

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsContactMcpSource(principal, dws_mcp, access_token, current, ref, expected_job_number=expected_job_number)
    return resolve_contact_search(source, principal, name)
