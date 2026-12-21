"""Format authorized group candidates for the original private requester."""
from eureka.tasks.ai_card_stream import numbered, result_count
from eureka.tasks.contact_read_reply import GROUP_DIRECTORY, stage_lookup_reply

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
    return format_group_candidates(header, result.candidates, partial=result.status == "partial")


def format_group_candidates(header, candidates, *, partial):
    if not candidates:
        return header.rstrip("：") + "。"
    count = result_count(len(candidates), "个", partial=partial)
    lines = [f"{header.rstrip('：')}（{count}）："]
    for i, candidate in enumerate(candidates[:MAX_DISPLAYED_GROUPS], 1):
        hint = f"（{candidate.hint}）" if candidate.hint else ""
        lines.append(numbered(i, f"{candidate.label}{hint}"))
    if len(candidates) > MAX_DISPLAYED_GROUPS:
        lines.append(f"仅展示前 {MAX_DISPLAYED_GROUPS} 个候选群，请补充更准确的群名。")
    return "\n".join(lines)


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
        return format_group_candidates(prefix, outcome.group_candidates, partial=outcome.status == "group_partial")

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
        count = result_count(len(members), "人", partial=not outcome.members_complete or outcome.status == "partial")
        lines.append(f"\n群成员（{count}）：")
        for i, member in enumerate(members[:MAX_DISPLAYED_MEMBERS], 1):
            tags: list[str] = []
            if member.role_desc and member.role_desc != "普通成员":
                tags.append(member.role_desc)
            if member.is_self:
                tags.append("本人")
            suffix = f"（{' · '.join(tags)}）" if tags else ""
            lines.append(numbered(i, f"{member.display_name}{suffix}"))
        if len(members) > MAX_DISPLAYED_MEMBERS:
            lines.append(f"… 仅展示前 {MAX_DISPLAYED_MEMBERS} 位成员。")
    else:
        lines.append("\n暂未读取到群成员列表。")

    if not outcome.members_complete or outcome.status == "partial":
        lines.append("（提示：群成员列表未完整获取，以上仅为部分成员。）")
    return "\n".join(lines)
def stage_group_reply(conn, lease, principal, result, credential_ref, cipher, *, enabled=True):
    authorized = (enabled and result.status in {"resolved", "clarify", "no_match", "partial"}
                  and cipher.credential_is_current(conn, principal, credential_ref))
    message = format_group_reply(result, authorized=authorized, enabled=enabled)
    stage_lookup_reply(conn, lease, principal, message, credential_ref if authorized else None,
                       cipher, template=TEMPLATE, group_kind=GROUP_DIRECTORY)
