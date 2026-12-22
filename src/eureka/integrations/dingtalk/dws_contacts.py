"""Read-only organization contact search backed by DingTalk DWS Contact MCP."""
from collections.abc import Callable
from dataclasses import dataclass, field
import re
from uuid import UUID

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import DwsMcpClient, DwsMcpSettings, SERVER_CONTACT
from eureka.workplace.entities import Candidate, Page, Resolution, resolve_entities
from eureka.workplace.query import QuerySpec, name_key, parse_query

MCP_TOOL_SEARCH_USER = "search_user_by_key_word"
MCP_TOOL_USER_INFO = "get_user_info_by_user_ids"
MAX_CONTACT_CANDIDATES = 10
MAX_DEPTS_DISPLAYED = 3
COVERAGE_CONTACT_ORG_DELEGATED = "contact_org_delegated"
CONTACT_DETAIL_FIELDS = (
    "organization", "department", "title", "email", "mobile",
    "direct_manager", "department_leader", "director",
)


@dataclass(frozen=True)
class ContactDetailResult:
    """Private result; never project values into the model or conversation memory."""
    status: str
    name: str = field(default="", repr=False)
    fields: tuple[tuple[str, str | None], ...] = field(default=(), repr=False)



@dataclass(frozen=True)
class ContactSearchResult:
    resolution: Resolution
    coverage: str = COVERAGE_CONTACT_ORG_DELEGATED

    @property
    def status(self) -> str:
        return self.resolution.status

    @property
    def candidates(self) -> tuple[Candidate, ...]:
        return self.resolution.candidates


def _clean_text(value: object, *, max_len: int) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = " ".join("".join(ch if ch.isprintable() else " " for ch in value).split())
    if not cleaned:
        return None
    return cleaned[:max_len]


def _extract_user_ids(payloads: list[dict]) -> list[str] | None:
    for payload in payloads:
        raw = payload.get("userId")
        if raw is None:
            continue
        if not isinstance(raw, list):
            return None
        uids: list[str] = []
        seen: set[str] = set()
        for item in raw:
            if not isinstance(item, str) or not item.strip() or any(ch.isspace() for ch in item):
                return None
            if item not in seen:
                seen.add(item)
                uids.append(item)
        return uids
    return None


def _format_hint(model: dict) -> str:
    dept_names: list[str] = []
    seen_depts: set[str] = set()
    raw_depts = model.get("depts")
    if isinstance(raw_depts, list):
        for dept in raw_depts:
            if not isinstance(dept, dict):
                continue
            dept_name = _clean_text(dept.get("deptName") or dept.get("name"), max_len=40)
            if dept_name and dept_name not in seen_depts:
                seen_depts.add(dept_name)
                dept_names.append(dept_name)
                if len(dept_names) >= MAX_DEPTS_DISPLAYED:
                    break
    title = _clean_text(model.get("orgTitle") or model.get("title"), max_len=40)
    parts: list[str] = []
    if dept_names:
        parts.append(" / ".join(dept_names))
    if title:
        parts.append(title)
    return " · ".join(parts)


@dataclass
class DwsContactMcpSource:
    """EntitySource adapter using DingTalk DWS Contact MCP with the employee's E-004 token."""

    principal: Principal
    settings: DwsMcpSettings
    access_token: str = field(repr=False)
    grant_is_current: Callable[[], bool] = field(repr=False)
    credential_ref: UUID | None = field(default=None, repr=False)
    expected_job_number: str | None = field(default=None, repr=False)
    _visible_refs: set[str] = field(default_factory=set, init=False, repr=False)
    _revoked: bool = field(default=False, init=False, repr=False)

    def _current(self) -> bool:
        if self.grant_is_current() is not True:
            self._revoked = True
            return False
        return True

    def search(self, actor: Principal, query: QuerySpec, cursor: str | None) -> Page:
        if cursor is not None or query.kind != "person" or query.dates is not None or not name_key(query.name):
            return Page(status="unavailable")
        expected = self.expected_job_number
        if expected is not None and (
            not isinstance(expected, str) or not 1 <= len(expected) <= 64
            or not expected.isprintable() or any(ch.isspace() for ch in expected)
        ):
            return Page(status="unavailable")
        if actor != self.principal or not self.settings.allows(actor) or not self._current():
            return Page(status="denied")
        if not isinstance(self.access_token, str) or not self.access_token.strip():
            return Page(status="unavailable")

        client = DwsMcpClient(self.settings)
        admission = client.check_cli_admission(self.access_token)
        if admission != "allowed":
            return Page(status="denied" if admission == "denied" else "unavailable")
        if not self._current():
            return Page(status="denied")

        identity = client.verify_self_identity(actor, self.access_token)
        if identity != "verified":
            return Page(status="denied" if identity == "denied" else "unavailable")
        if not self._current():
            return Page(status="denied")

        search_status, search_payloads = client.call_tool(
            SERVER_CONTACT, MCP_TOOL_SEARCH_USER, {"keyWord": query.name}, self.access_token, request_id=2,
        )
        if search_status != "ok" or not search_payloads:
            return Page(status="denied" if search_status == "denied" else "unavailable")
        if not self._current():
            return Page(status="denied")

        uids = _extract_user_ids(search_payloads)
        if uids is None:
            return Page(status="unavailable")
        if not uids:
            return Page(candidates=(), cursor=None, complete=True, status="ok")

        batch_ids = uids[:MAX_CONTACT_CANDIDATES]
        batch_set = set(batch_ids)
        complete = len(uids) <= MAX_CONTACT_CANDIDATES

        detail_status, detail_payloads = client.call_tool(
            SERVER_CONTACT, MCP_TOOL_USER_INFO, {"user_id_list": batch_ids}, self.access_token, request_id=3,
        )
        if detail_status != "ok" or not detail_payloads:
            return Page(status="denied" if detail_status == "denied" else "unavailable")
        if not self._current():
            return Page(status="denied")

        rows = next(
            (payload["result"] for payload in detail_payloads if isinstance(payload.get("result"), list)),
            None,
        )
        if rows is None:
            return Page(status="unavailable")

        candidates: list[Candidate] = []
        seen_uids: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                return Page(status="unavailable")
            model = row.get("orgEmployeeModel") if isinstance(row.get("orgEmployeeModel"), dict) else row
            if not isinstance(model, dict):
                continue
            row_corp = model.get("corpId")
            if row_corp is not None and row_corp != actor.tenant:
                return Page(status="denied")
            uid = model.get("orgUserId") or model.get("userId") or model.get("staffId")
            display_name = _clean_text(model.get("orgUserName") or model.get("name"), max_len=60)
            # Inaccessible or hidden employees return stub objects with empty userId/name.
            if not isinstance(uid, str) or uid not in batch_set or not display_name or not name_key(display_name):
                continue
            if uid in seen_uids:
                if expected is not None:
                    return Page(status="unavailable")
                continue
            seen_uids.add(uid)
            if expected is not None:
                if name_key(display_name) != name_key(query.name):
                    continue
                observed = model.get("jobNumber")
                if (row_corp != actor.tenant or not isinstance(observed, str) or not observed
                        or not observed.isprintable() or any(ch.isspace() for ch in observed)):
                    complete = False
                    continue
                if observed != expected:
                    continue
            self._visible_refs.add(uid)
            candidates.append(
                Candidate(
                    tenant=actor.tenant,
                    installation=actor.installation,
                    kind="person",
                    ref=uid,
                    label=display_name,
                    hint=_format_hint(model),
                )
            )
        if expected is not None and seen_uids != batch_set:
            complete = False
        return Page(candidates=tuple(candidates), cursor=None, complete=complete, status="ok")

    def visible(self, actor: Principal, candidate: Candidate) -> bool | None:
        if actor != self.principal or not self._current():
            return False
        return candidate.ref in self._visible_refs


def resolve_contact_search(source: DwsContactMcpSource, actor: Principal, name: str) -> ContactSearchResult:
    """Resolve organization colleagues matching name using the shared EntitySource disambiguation rules."""
    try:
        query = parse_query({"kind": "person", "name": name})
    except ValueError:
        return ContactSearchResult(Resolution("unavailable"))
    resolution = resolve_entities(source, actor, query, page_budget=1)
    if source._revoked or source.grant_is_current() is not True:
        return ContactSearchResult(Resolution("denied"))
    return ContactSearchResult(resolution)


def _requested_detail_fields(fields):
    return (
        isinstance(fields, tuple) and bool(fields)
        and all(isinstance(key, str) and key in CONTACT_DETAIL_FIELDS for key in fields)
        and len(fields) == len(set(fields))
    )


def _read_email(model):
    # DWS mail documents orgAuthEmail as the organization-authenticated address.
    # The directory may expose orgEmail instead; never derive an address from a name.
    for key in ("orgAuthEmail", "orgEmail"):
        value = model.get(key)
        if (isinstance(value, str) and len(value) <= 254
                and re.fullmatch(r"[^\s@<>*]+@[^\s@<>*]+\.[^\s@<>*]+", value)):
            return value
    return None


def _read_mobile(model):
    value = model.get("orgUserMobile")
    if isinstance(value, str) and re.fullmatch(r"\+?[0-9][0-9 -]{5,23}", value):
        return value
    return None


def _department_names(model):
    names = []
    departments = model.get("depts")
    if isinstance(departments, list):
        for dept in departments:
            if isinstance(dept, dict):
                name = _clean_text(dept.get("deptName") or dept.get("name"), max_len=80)
                if name and name not in names:
                    names.append(name)
                    if len(names) >= MAX_DEPTS_DISPLAYED:
                        break
    return " / ".join(names) or None


def _detail_value(model, key):
    if key == "organization":
        return _clean_text(model.get("orgName"), max_len=100)
    if key == "department":
        return _department_names(model)
    if key == "title":
        return _clean_text(model.get("orgTitle") or model.get("title"), max_len=80)
    if key == "email":
        return _read_email(model)
    if key == "mobile":
        return _read_mobile(model)
    if key == "direct_manager":
        # Provider contract explicitly identifies these fields as direct supervisor:
        # https://github.com/DingTalk-Real-AI/dingtalk-workspace-cli/blob/main/internal/helpers/contact.go
        if _explicit_manager_id(model):
            return _clean_text(model.get("orgMasterDisplayName"), max_len=60)
    # Neither an employee's title, admin flag, department membership nor a direct
    # reporting line establishes who leads a department or is its director.
    return None


def _explicit_manager_id(model):
    manager_id = model.get("orgMasterUserId")
    if (isinstance(manager_id, str) and manager_id.strip()
            and not any(ch.isspace() or not ch.isprintable() for ch in manager_id)
            and manager_id != (model.get("orgUserId") or model.get("userId") or model.get("staffId"))):
        return manager_id
    return None


def _manager_display_name(client, source, actor, manager_id):
    """Resolve a provider-declared manager ID, without trying other people or guessing."""
    if not source._current():
        return None
    status, payloads = client.call_tool(
        SERVER_CONTACT, MCP_TOOL_USER_INFO, {"user_id_list": [manager_id]},
        source.access_token, request_id=3,
    )
    if not source._current() or status != "ok" or not payloads:
        return None
    rows = next((payload["result"] for payload in payloads if isinstance(payload.get("result"), list)), None)
    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict):
        return None
    row = rows[0]
    model = row.get("orgEmployeeModel") if isinstance(row.get("orgEmployeeModel"), dict) else row
    corp = model.get("corpId")
    uid = model.get("orgUserId") or model.get("userId") or model.get("staffId")
    if (corp is not None and corp != actor.tenant) or uid != manager_id:
        return None
    return _clean_text(model.get("orgUserName") or model.get("name"), max_len=60)


def resolve_contact_details(source: DwsContactMcpSource, actor: Principal, candidate: Candidate,
                            fields: tuple[str, ...]) -> ContactDetailResult:
    """Fresh delegated read of a previously server-resolved person, returning only requested fields."""
    if not _requested_detail_fields(fields):
        return ContactDetailResult("unavailable")
    if (not isinstance(candidate, Candidate)
            or (candidate.tenant, candidate.installation, candidate.kind) != (actor.tenant, actor.installation, "person")
            or not isinstance(candidate.ref, str) or not candidate.ref.strip()
            or any(ch.isspace() for ch in candidate.ref)
            or not isinstance(candidate.label, str) or not name_key(candidate.label)):
        return ContactDetailResult("denied")
    if actor != source.principal or not source.settings.allows(actor) or not source._current():
        return ContactDetailResult("denied")
    if not isinstance(source.access_token, str) or not source.access_token.strip():
        return ContactDetailResult("unavailable")

    client = DwsMcpClient(source.settings)
    admission = client.check_cli_admission(source.access_token)
    if admission != "allowed":
        return ContactDetailResult("denied" if admission == "denied" else "unavailable")
    if not source._current():
        return ContactDetailResult("denied")
    identity = client.verify_self_identity(actor, source.access_token)
    if identity != "verified":
        return ContactDetailResult("denied" if identity == "denied" else "unavailable")
    if not source._current():
        return ContactDetailResult("denied")
    status, payloads = client.call_tool(
        SERVER_CONTACT, MCP_TOOL_USER_INFO, {"user_id_list": [candidate.ref]},
        source.access_token, request_id=2,
    )
    if not source._current():
        return ContactDetailResult("denied")
    if status != "ok" or not payloads:
        return ContactDetailResult("denied" if status == "denied" else "unavailable")
    rows = next((payload["result"] for payload in payloads if isinstance(payload.get("result"), list)), None)
    if not isinstance(rows, list):
        return ContactDetailResult("unavailable")
    if len(rows) != 1 or not isinstance(rows[0], dict):
        return ContactDetailResult("denied" if not rows else "unavailable")
    row = rows[0]
    model = row.get("orgEmployeeModel") if isinstance(row.get("orgEmployeeModel"), dict) else row
    row_corp = model.get("corpId")
    uid = model.get("orgUserId") or model.get("userId") or model.get("staffId")
    name = _clean_text(model.get("orgUserName") or model.get("name"), max_len=60)
    # DWS may return no corpId, in which case the fresh self-identity check binds
    # the response to the current organization. A hidden employee returns a stub.
    if (row_corp is not None and row_corp != actor.tenant) or uid != candidate.ref or not name:
        return ContactDetailResult("denied")
    if name_key(name) != name_key(candidate.label):
        return ContactDetailResult("unavailable")
    values = []
    for key in fields:
        value = _detail_value(model, key)
        if key == "direct_manager" and value is None:
            manager_id = _explicit_manager_id(model)
            if manager_id is not None:
                value = _manager_display_name(client, source, actor, manager_id)
        values.append((key, value))
    if source._revoked or not source._current():
        return ContactDetailResult("denied")
    return ContactDetailResult("resolved", name, tuple(values))
