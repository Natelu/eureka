"""Format authorized group candidates for the original private requester."""
from eureka.tasks.contact_read_reply import GROUP_DIRECTORY, stage_lookup_reply

TEMPLATE = "group_read_v1"
MAX_DISPLAYED_GROUPS = 10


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
                       cipher, template=TEMPLATE, group_kind=GROUP_DIRECTORY)
