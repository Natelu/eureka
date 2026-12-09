"""Format authorized group candidates and group details for the original private requester."""
from eureka.tasks.contact_read_reply import stage_lookup_reply

TEMPLATE = "group_read_v1"
MAX_DISPLAYED_GROUPS = 10
MAX_DISPLAYED_MEMBERS = 30


def format_group_reply(result, *, authorized: bool, enabled: bool = True) -> str:
    if not enabled:
        return "当前账号暂未开通找群功能。你可以发送 /help 查看可用功能。"
    if not authorized:
        return ("找群需要有效的个人授权，请检查权限或发送 /authorize。"
                if result.status != "unavailable" else "暂时无法查询群聊，请稍后重试。")
    if result.status == "no_match":
        return "在你可见的本组织内部群中没有找到匹配项。"
    header = {
        "resolved": "找到了这个群：",
        "clarify": "找到了以下候选群，请根据群名和人数核对：",
        "partial": "群查询结果不完整。请用更准确的群名重试：",
    }[result.status]
    lines = [header]
    for candidate in result.candidates[:MAX_DISPLAYED_GROUPS]:
        hint = f"（{candidate.hint}）" if candidate.hint else ""
        lines.append(f"• {candidate.label}{hint}")
    if len(result.candidates) > MAX_DISPLAYED_GROUPS:
        lines.append("此处仅显示部分候选，请补充更准确的群名缩小范围。")
    return "\n".join(lines)


def stage_group_reply(conn, lease, principal, result, credential_ref, cipher, *, enabled=True):
    authorized = (enabled and result.status in {"resolved", "clarify", "no_match", "partial"}
                  and cipher.credential_is_current(conn, principal, credential_ref))
    message = format_group_reply(result, authorized=authorized, enabled=enabled)
    stage_lookup_reply(conn, lease, principal, message, credential_ref if authorized else None,
                       cipher, template=TEMPLATE)


def format_group_detail_reply(outcome, *, authorized: bool) -> str:
    if not authorized:
        return ("查看群详情与成员需要有效的个人授权，请检查权限或发送 /authorize。"
                if outcome.status != "unavailable" else "暂时无法查询群详情与成员，请稍后重试。")
    label = outcome.group_name or "该群"
    if outcome.status == "group_not_found":
        return f"在你可见的本组织内部群中没有找到「{label}」。"
    if outcome.status in ("clarify_group", "group_partial"):
        prefix = (
            f"「{label}」匹配到多个群，请用完整群名重试："
            if outcome.status == "clarify_group"
            else f"「{label}」群搜索结果不完整，请用更准确的群名重试："
        )
        lines = [prefix]
        for candidate in outcome.group_candidates[:MAX_DISPLAYED_GROUPS]:
            hint = f"（{candidate.hint}）" if candidate.hint else ""
            lines.append(f"• {candidate.label}{hint}")
        return "\n".join(lines)

    info = outcome.info
    if info is None:
        return "暂时无法查询群详情与成员，请稍后重试。"
    lines = [f"群详情：**{info.title}**"]
    meta: list[str] = []
    if info.member_count is not None:
        meta.append(f"人数：{info.member_count} 人")
    if info.owner_nick:
        meta.append(f"群主：{info.owner_nick}")
    if info.create_at:
        meta.append(f"创建时间：{info.create_at}")
    if meta:
        lines.append(" · ".join(meta))

    members = outcome.members
    if members:
        lines.append(f"\n群成员（已读取 {len(members)} 人）：")
        for member in members[:MAX_DISPLAYED_MEMBERS]:
            tags: list[str] = []
            if member.role_desc and member.role_desc != "普通成员":
                tags.append(member.role_desc)
            if member.is_self:
                tags.append("本人")
            suffix = f"（{' · '.join(tags)}）" if tags else ""
            lines.append(f"• {member.display_name}{suffix}")
        if len(members) > MAX_DISPLAYED_MEMBERS:
            lines.append(f"… 仅展示前 {MAX_DISPLAYED_MEMBERS} 位成员。")
    else:
        lines.append("\n暂未读取到群成员列表。")

    if not outcome.members_complete or outcome.status == "partial":
        lines.append("（提示：群成员列表未完整获取，以上仅为部分成员。）")
    return "\n".join(lines)


def stage_group_detail_reply(conn, lease, principal, outcome, credential_ref, cipher):
    ok_statuses = {"ok", "partial", "clarify_group", "group_partial", "group_not_found"}
    authorized = (outcome.status in ok_statuses
                  and cipher.credential_is_current(conn, principal, credential_ref))
    message = format_group_detail_reply(outcome, authorized=authorized)
    stage_lookup_reply(conn, lease, principal, message, credential_ref if authorized else None,
                       cipher, template=TEMPLATE)
