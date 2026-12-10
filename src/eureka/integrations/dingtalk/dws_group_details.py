"""Read-only group metadata and member list over DingTalk DWS MCP."""
from collections.abc import Callable
from dataclasses import dataclass, field

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_contacts import MCP_TOOL_USER_INFO, _clean_text, _format_hint
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, MCP_TOOL_SELF_PROFILE, SERVER_CONTACT, SERVER_IM_MESSAGES,
)
from eureka.tasks.calendar_request import MAX_ATTENDEES

MCP_TOOL_CONVERSATION_INFO = "get_conversation_info"
MCP_TOOL_GROUP_MEMBERS = "get_group_members"
MCP_TOOL_USER_ID_BY_OPEN_ID = "get_user_id_by_open_dingtalk_id"

GROUP_MEMBERS_PAGE_BUDGET = 5
MAX_GROUP_MEMBERS = 100
MAX_GROUP_TITLE_CHARS = 100
MAX_MEMBER_NAME_CHARS = 60
MAX_ROLE_DESC_CHARS = 24


@dataclass(frozen=True)
class GroupInfo:
    open_conversation_id: str = field(repr=False)
    corp_id: str = field(repr=False)
    title: str = field(repr=False)
    member_count: int | None = None
    owner_nick: str = field(default="", repr=False)
    create_at: str = ""
    single_chat: bool = False


@dataclass(frozen=True)
class GroupMember:
    open_dingtalk_id: str = field(repr=False)
    emp_name: str = field(default="", repr=False)
    nick: str = field(default="", repr=False)
    group_nick: str = field(default="", repr=False)
    role_type: int | None = None
    role_desc: str = ""
    staff_id: str = field(default="", repr=False)
    hint: str = field(default="", repr=False)
    is_self: bool = False

    @property
    def display_name(self) -> str:
        return self.emp_name or self.nick or self.group_nick or "成员"


@dataclass(frozen=True)
class GroupDetailResult:
    status: str  # "ok", "partial", "denied", "unavailable"
    info: GroupInfo | None = field(default=None, repr=False)
    members: tuple[GroupMember, ...] = field(default=(), repr=False)
    members_complete: bool = True
    self_open_dingtalk_id: str = field(default="", repr=False)


@dataclass(frozen=True)
class GroupStaffResolution:
    status: str  # Includes "membership_unverified" when the requester is absent from the complete member list.
    info: GroupInfo | None = field(default=None, repr=False)
    resolved_staff: tuple[dict, ...] = field(default=(), repr=False)
    unresolved_names: tuple[str, ...] = field(default=(), repr=False)
    total_other_members: int = 0
    members_complete: bool = True


def _valid_id(raw: object) -> str | None:
    if (not isinstance(raw, str) or not raw.strip() or len(raw.strip()) > 256
            or any(ch.isspace() or not ch.isprintable() for ch in raw.strip())):
        return None
    return raw.strip()


def _verify_self_and_open_id(
    client: DwsMcpClient,
    expected: Principal,
    access_token: str,
) -> tuple[str, str]:
    """Verify the delegated token belongs to expected (tenant, actor) and return its openDingTalkId."""
    status, payloads = client.call_tool(
        SERVER_CONTACT, MCP_TOOL_SELF_PROFILE, {}, access_token, request_id=1,
    )
    if status != "ok" or not payloads:
        return (status if status in ("denied", "unavailable") else "unavailable"), ""
    rows = [
        row
        for payload in payloads
        if isinstance(payload.get("result"), list)
        for row in payload["result"]
    ]
    models = [row.get("orgEmployeeModel") for row in rows if isinstance(row, dict)]
    matches = [
        model for model in models
        if isinstance(model, dict) and model.get("corpId") == expected.tenant
    ]
    if len(matches) != 1:
        return "denied", ""
    model = matches[0]
    staff = (
        model.get("orgUserId")
        or model.get("staffId")
        or model.get("userId")
        or model.get("userid")
    )
    if not isinstance(staff, str) or staff != expected.actor:
        return "denied", ""
    open_id = _valid_id(model.get("openDingTalkId") or model.get("openDingtalkId")) or ""
    return "verified", open_id


def _parse_conversation_info(
    payloads: list[dict],
    *,
    expected_cid: str,
    expected_tenant: str,
) -> GroupInfo | None:
    raw_info = None
    for payload in payloads:
        candidate = payload.get("conversationInfo")
        if isinstance(candidate, dict):
            raw_info = candidate
            break
    if raw_info is None:
        return None
    cid = _valid_id(raw_info.get("openConversationId"))
    corp_id = _valid_id(raw_info.get("corpId"))
    if cid != expected_cid or corp_id != expected_tenant:
        return None
    single_chat = raw_info.get("singleChat")
    if single_chat is not False:
        return None
    title = _clean_text(raw_info.get("title"), max_len=MAX_GROUP_TITLE_CHARS)
    if not title:
        return None
    raw_count = raw_info.get("memberCount")
    member_count = raw_count if type(raw_count) is int and 0 < raw_count <= 1_000_000 else None
    owner_nick = _clean_text(raw_info.get("ownerNick"), max_len=MAX_MEMBER_NAME_CHARS) or ""
    create_at = _clean_text(raw_info.get("createAt"), max_len=32) or ""
    return GroupInfo(
        open_conversation_id=cid,
        corp_id=corp_id,
        title=title,
        member_count=member_count,
        owner_nick=owner_nick,
        create_at=create_at,
        single_chat=False,
    )


def _extract_members_page(payloads: list[dict]) -> tuple[list | None, bool | None, str | None]:
    page = next(
        (obj for obj in payloads if isinstance(obj.get("list"), list) or "hasMore" in obj),
        None,
    )
    if page is None:
        return None, None, None
    raw_list = page.get("list")
    if raw_list is None:
        raw_list = []
    if not isinstance(raw_list, list):
        return None, None, None
    has_more = page.get("hasMore")
    if has_more is not None and type(has_more) is not bool:
        return None, None, None
    raw_cursor = page.get("nextCursor")
    if raw_cursor is None:
        raw_cursor = page.get("cursor")
    if type(raw_cursor) is int and raw_cursor > 0:
        raw_cursor = str(raw_cursor)
    next_cursor = raw_cursor.strip() if isinstance(raw_cursor, str) and raw_cursor.strip() else None
    if next_cursor is not None and (len(next_cursor) > 512 or not next_cursor.isprintable()):
        next_cursor = None
    return raw_list, has_more, next_cursor


def _parse_member_row(row: object, *, self_open_id: str) -> GroupMember | None:
    if not isinstance(row, dict):
        return None
    open_id = _valid_id(row.get("openDingtalkId") or row.get("openDingTalkId"))
    if open_id is None:
        return None
    emp_name = _clean_text(row.get("memberEmpName"), max_len=MAX_MEMBER_NAME_CHARS) or ""
    nick = _clean_text(row.get("memberNick"), max_len=MAX_MEMBER_NAME_CHARS) or ""
    group_nick = _clean_text(row.get("memberGroupNick"), max_len=MAX_MEMBER_NAME_CHARS) or ""
    raw_role = row.get("memberRoleType")
    role_type = raw_role if type(raw_role) is int and 0 <= raw_role <= 100 else None
    role_desc = _clean_text(row.get("memberRoleDesc"), max_len=MAX_ROLE_DESC_CHARS) or ""
    if not role_desc and role_type is not None:
        role_desc = {1: "群主", 2: "管理员", 3: "普通成员"}.get(role_type, "")
    return GroupMember(
        open_dingtalk_id=open_id,
        emp_name=emp_name,
        nick=nick,
        group_nick=group_nick,
        role_type=role_type,
        role_desc=role_desc,
        is_self=bool(self_open_id and open_id == self_open_id),
    )


def fetch_group_detail_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    conversation_id: str,
    grant_is_current: Callable[[], bool],
    page_budget: int = GROUP_MEMBERS_PAGE_BUDGET,
) -> GroupDetailResult:
    """Fetch verified group metadata and bounded member list via DWS IM Messages MCP."""
    cid = _valid_id(conversation_id)
    if cid is None or not isinstance(access_token, str) or not access_token.strip():
        return GroupDetailResult("unavailable")
    if not settings.allows_group_messages(principal) or grant_is_current() is not True:
        return GroupDetailResult("denied")

    client = DwsMcpClient(settings)
    admission = client.check_cli_admission(access_token)
    if admission != "allowed":
        return GroupDetailResult("denied" if admission == "denied" else "unavailable")
    if grant_is_current() is not True:
        return GroupDetailResult("denied")

    identity, self_open_id = _verify_self_and_open_id(client, principal, access_token)
    if identity != "verified":
        return GroupDetailResult("denied" if identity == "denied" else "unavailable")
    if grant_is_current() is not True:
        return GroupDetailResult("denied")

    info_status, info_payloads = client.call_tool(
        SERVER_IM_MESSAGES,
        MCP_TOOL_CONVERSATION_INFO,
        {"openConversationId": cid},
        access_token,
        request_id=2,
    )
    if grant_is_current() is not True:
        return GroupDetailResult("denied")
    if info_status != "ok" or not info_payloads:
        return GroupDetailResult("denied" if info_status == "denied" else "unavailable")

    info = _parse_conversation_info(
        info_payloads, expected_cid=cid, expected_tenant=principal.tenant,
    )
    if info is None:
        return GroupDetailResult("unavailable")

    members: list[GroupMember] = []
    seen_ids: set[str] = set()
    seen_cursors: set[str] = {"0"}
    cursor = "0"
    complete = True

    for page_idx in range(page_budget):
        if grant_is_current() is not True:
            return GroupDetailResult("denied")
        mem_status, mem_payloads = client.call_tool(
            SERVER_IM_MESSAGES,
            MCP_TOOL_GROUP_MEMBERS,
            {"openconversation_id": cid, "cursor": cursor},
            access_token,
            request_id=3 + page_idx,
        )
        if grant_is_current() is not True:
            return GroupDetailResult("denied")
        if mem_status != "ok" or not mem_payloads:
            if page_idx == 0:
                return GroupDetailResult("denied" if mem_status == "denied" else "unavailable")
            complete = False
            break

        raw_list, has_more, next_cursor = _extract_members_page(mem_payloads)
        if raw_list is None:
            if page_idx == 0:
                return GroupDetailResult("unavailable")
            complete = False
            break

        for row in raw_list:
            parsed = _parse_member_row(row, self_open_id=self_open_id)
            if parsed is None:
                return GroupDetailResult("unavailable")
            if parsed.open_dingtalk_id not in seen_ids:
                seen_ids.add(parsed.open_dingtalk_id)
                members.append(parsed)
                if len(members) >= MAX_GROUP_MEMBERS:
                    if has_more is True or len(raw_list) > len(members):
                        complete = False
                    break

        if len(members) >= MAX_GROUP_MEMBERS:
            if info.member_count is not None and len(members) < info.member_count:
                complete = False
            break
        if has_more is not True:
            break
        if not next_cursor or next_cursor in seen_cursors:
            complete = False
            break
        seen_cursors.add(next_cursor)
        cursor = next_cursor
    else:
        complete = False

    if grant_is_current() is not True:
        return GroupDetailResult("denied")
    if info.member_count is not None and len(members) < info.member_count and complete:
        # Upstream reported more members than were returned across all pages.
        complete = False

    status = "ok" if complete else "partial"
    return GroupDetailResult(
        status=status,
        info=info,
        members=tuple(members),
        members_complete=complete,
        self_open_dingtalk_id=self_open_id,
    )


def _extract_mapped_staff_id(payloads: list[dict]) -> str | None:
    for payload in payloads:
        for key in ("user_id", "userId", "staffId", "orgUserId"):
            val = _valid_id(payload.get(key))
            if val is not None:
                return val
    return None


def resolve_group_member_staff_mcp(
    *,
    principal: Principal,
    settings: DwsMcpSettings,
    access_token: str,
    conversation_id: str,
    grant_is_current: Callable[[], bool],
    max_attendees: int = MAX_ATTENDEES,
) -> GroupStaffResolution:
    """Fetch a visible internal group's members and map every non-self member to a verified org staffId."""
    detail = fetch_group_detail_mcp(
        principal=principal,
        settings=settings,
        access_token=access_token,
        conversation_id=conversation_id,
        grant_is_current=grant_is_current,
    )
    if detail.status in ("denied", "unavailable") or detail.info is None:
        return GroupStaffResolution(detail.status)

    others = [member for member in detail.members if not member.is_self]
    if not detail.members_complete:
        return GroupStaffResolution(
            "partial",
            info=detail.info,
            total_other_members=len(others),
            members_complete=False,
        )
    if not any(member.is_self for member in detail.members):
        return GroupStaffResolution("membership_unverified")
    if not others:
        return GroupStaffResolution("no_other_members", info=detail.info, total_other_members=0)
    if len(others) > max_attendees:
        return GroupStaffResolution(
            "too_many_members",
            info=detail.info,
            total_other_members=len(others),
        )

    client = DwsMcpClient(settings)
    mapped_pairs: list[tuple[GroupMember, str]] = []
    seen_staff: set[str] = set()
    unresolved: list[str] = []

    for idx, member in enumerate(others, start=20):
        if grant_is_current() is not True:
            return GroupStaffResolution("denied")
        st, payloads = client.call_tool(
            SERVER_CONTACT,
            MCP_TOOL_USER_ID_BY_OPEN_ID,
            {"open_dingtalk_id": member.open_dingtalk_id},
            access_token,
            request_id=idx,
        )
        if grant_is_current() is not True:
            return GroupStaffResolution("denied")
        if st == "denied":
            return GroupStaffResolution("denied")
        if st != "ok" or not payloads:
            unresolved.append(member.display_name)
            continue
        staff_id = _extract_mapped_staff_id(payloads)
        if staff_id is None:
            unresolved.append(member.display_name)
            continue
        if staff_id == principal.actor:
            continue
        if staff_id in seen_staff:
            continue
        seen_staff.add(staff_id)
        mapped_pairs.append((member, staff_id))

    if not mapped_pairs and not unresolved:
        return GroupStaffResolution("no_other_members", info=detail.info, total_other_members=0)
    if unresolved:
        return GroupStaffResolution(
            "unresolved_members",
            info=detail.info,
            unresolved_names=tuple(unresolved),
            total_other_members=len(others),
        )

    # Batch-verify every mapped staffId belongs to the same organization and enrich department hints.
    staff_ids = [sid for _, sid in mapped_pairs]
    if grant_is_current() is not True:
        return GroupStaffResolution("denied")
    info_status, info_payloads = client.call_tool(
        SERVER_CONTACT,
        MCP_TOOL_USER_INFO,
        {"user_id_list": staff_ids},
        access_token,
        request_id=50,
    )
    if grant_is_current() is not True:
        return GroupStaffResolution("denied")
    if info_status == "denied":
        return GroupStaffResolution("denied")

    org_profiles: dict[str, tuple[str, str]] = {}
    if info_status == "ok" and info_payloads:
        rows = next(
            (payload["result"] for payload in info_payloads if isinstance(payload.get("result"), list)),
            None,
        )
        if isinstance(rows, list):
            for row in rows:
                if not isinstance(row, dict):
                    continue
                model = row.get("orgEmployeeModel") if isinstance(row.get("orgEmployeeModel"), dict) else row
                if not isinstance(model, dict):
                    continue
                row_corp = model.get("corpId")
                if row_corp is not None and row_corp != principal.tenant:
                    return GroupStaffResolution("denied")
                uid = _valid_id(model.get("orgUserId") or model.get("userId") or model.get("staffId"))
                if uid is None:
                    continue
                name = _clean_text(model.get("orgUserName") or model.get("name"), max_len=MAX_MEMBER_NAME_CHARS) or ""
                org_profiles[uid] = (name, _format_hint(model))

    resolved_staff: list[dict] = []
    for member, staff_id in mapped_pairs:
        profile_name, hint = org_profiles.get(staff_id, ("", ""))
        resolved_staff.append({
            "staff_id": staff_id,
            "name": profile_name or member.display_name,
            "hint": hint,
        })

    return GroupStaffResolution(
        "ok",
        info=detail.info,
        resolved_staff=tuple(resolved_staff),
        total_other_members=len(resolved_staff),
    )
