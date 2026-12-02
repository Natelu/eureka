"""Bind a personal todo preview and its confirmation to the requesting private task."""
from eureka.integrations.dingtalk.todo import (
    COMMAND, PRIORITY_LABELS, PROVIDER, TOOL, _matches_private_task,
    format_due_time_beijing, parse_todo_request, personal_todo_plan,
)
from eureka.tasks.private_confirmation import accept_confirmation, store_confirmation_message
from eureka.tasks.write_operations import offer_write

PROPOSE_COMMAND = "/propose-todo"
CONFIRM_COMMAND = "/confirm-todo"
TEMPLATE = "todo_confirmation_v1"


def prepare_todo_confirmation(conn, lease, source, request, cipher):
    if not _matches_private_task(conn, lease, source):
        raise PermissionError("todo confirmation requires the original private task and grant")
    fields = request if isinstance(request, dict) else parse_todo_request(request)
    plan = personal_todo_plan(source, **fields)
    offer = offer_write(conn, lease, plan, source.credential_ref, cipher)
    lines = [f"请确认创建个人待办「{plan.arguments['subject']}」"]
    if "dueTime" in plan.arguments:
        lines.append(f"截止时间：{format_due_time_beijing(plan.arguments['dueTime'])}（北京时间）")
    if "priority" in plan.arguments:
        lines.append(f"优先级：{PRIORITY_LABELS[plan.arguments['priority']]}")
    if "description" in plan.arguments:
        lines.append(f"描述：{plan.arguments['description']}")
    lines.extend((
        "执行人：本人。无其他参与人。口令自生成起 5 分钟内有效。请在本私聊回复：",
        f"{CONFIRM_COMMAND} {offer.operation_id} {offer.nonce}",
    ))
    store_confirmation_message(conn, lease, source.principal, offer, "\n".join(lines), cipher,
                               task_command=COMMAND, template=TEMPLATE)


def accept_todo_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(conn, principal, conversation, command, cipher,
                               verb=CONFIRM_COMMAND, task_command=COMMAND, tool=TOOL, provider=PROVIDER)
