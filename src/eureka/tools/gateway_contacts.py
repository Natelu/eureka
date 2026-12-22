"""Organization contact search routing via DWS Contact MCP reusing E-004 delegated grants."""
from dataclasses import dataclass, field

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_contacts import (
    COVERAGE_CONTACT_ORG_DELEGATED,
    ContactDetailResult,
    ContactSearchResult,
    DwsContactMcpSource,
    resolve_contact_details,
    resolve_contact_search,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway_delegated import gateway_dep, resolve_active_delegated_token
from eureka.workplace.entities import Candidate, Resolution

CONTACT_SEARCH_TOOL = "workplace.people.search"
CONTACT_DETAIL_TOOL = "workplace.people.detail"


@dataclass
class NamedStaffMatches:
    staff: list[dict] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ambiguous: list[tuple[str, tuple[Candidate, ...]]] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)
    error: str | None = None


def resolve_named_staff(source, principal: Principal, names: tuple[str, ...], *, lookup=resolve_contact_search, selected_staff=None):
    """Resolve people in the requester's visible organization, preserving unresolved names for clarification."""
    matches = NamedStaffMatches()
    seen: set[str] = set()
    for name in names:
        res = lookup(source, principal, name)
        if res.status in ("denied", "unavailable"):
            matches.error = res.status
            return matches
        pinned = (selected_staff or {}).get(name)
        if pinned:
            # Never replace a stale selection with another colleague of the same name.
            visible = {c.ref: c for c in res.candidates if c.kind == "person" and c.label == name
                       and (c.tenant, c.installation) == (principal.tenant, principal.installation)}
            if res.status not in {"resolved", "clarify"} or any(uid not in visible for uid in pinned):
                matches.error = "denied"
                return matches
            for uid in pinned:
                if uid not in seen:
                    seen.add(uid)
                    candidate = visible[uid]
                    matches.staff.append({"staff_id": uid, "name": name, "hint": candidate.hint})
            continue
        if res.status == "resolved" and len(res.candidates) == 1:
            candidate = res.candidates[0]
            if candidate.ref not in seen:
                seen.add(candidate.ref)
                matches.staff.append({"staff_id": candidate.ref, "name": candidate.label, "hint": candidate.hint})
        elif res.candidates:
            matches.ambiguous.append((name, res.candidates))
            if res.status == "partial":
                matches.partial.append(name)
        else:
            matches.missing.append(name)
    return matches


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


def read_org_contact_details(conn, oauth, lease, candidate: Candidate, fields: tuple[str, ...],
                             *, dws_mcp=None, expected_ref=None) -> ContactDetailResult:
    """Resolve employee-specific credentials and read a server-selected contact under the current grant."""
    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
    if dws_mcp is None or oauth is None or not dws_mcp.allows(principal):
        return ContactDetailResult("denied")
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("DWS contact MCP requires its own transactions")
    try:
        ref, access_token = resolve_active_delegated_token(conn, oauth, principal, expected_ref=expected_ref)
    except PermissionError:
        return ContactDetailResult("denied")
    except AuthorizationUnavailable:
        return ContactDetailResult("unavailable")

    def current():
        with conn.transaction():
            return oauth.cipher.credential_is_current(conn, principal, ref)

    source = DwsContactMcpSource(principal, dws_mcp, access_token, current, ref)
    return resolve_contact_details(source, principal, candidate, fields)
