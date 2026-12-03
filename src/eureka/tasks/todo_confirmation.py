"""Bind a personal todo preview and its confirmation to the requesting private task."""
from eureka.integrations.dingtalk.todo import (
    COMMAND, PRIORITY_LABELS, PROVIDER, TOOL, _matches_private_task,
    format_due_time_beijing, parse_todo_request, personal_todo_plan,
)
from eureka.tasks.confirmation_card import ConfirmationCardSpec, store_confirmation_card_message
from eureka.tasks.private_confirmation import accept_confirmation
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
    details = []
    if "dueTime" in plan.arguments:
        details.append(f"截止时间：{format_due_time_beijing(plan.arguments['dueTime'])}（北京时间）")
    if "priority" in plan.arguments:
        details.append(f"优先级：{PRIORITY_LABELS[plan.arguments['priority']]}")
    if "description" in plan.arguments:
        details.append(f"描述：{plan.arguments['description']}")
    spec = ConfirmationCardSpec(
        task_command=COMMAND,
        tool=TOOL,
        provider=PROVIDER,
        title="请确认创建个人待办",
        subject=plan.arguments["subject"],
        details=tuple(details),
        notice="执行人：本人。无其他参与人。请在 5 分钟内确认。",
        confirm_command=CONFIRM_COMMAND,
    )
    store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)


def accept_todo_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(conn, principal, conversation, command, cipher,
                               verb=CONFIRM_COMMAND, task_command=COMMAND, tool=TOOL, provider=PROVIDER)
