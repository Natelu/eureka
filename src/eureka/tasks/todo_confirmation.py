"""Bind a personal todo preview and its confirmation to the requesting private task."""
from eureka.integrations.dingtalk.todo import COMMAND, PROVIDER, TOOL, _matches_private_task, personal_todo_plan
from eureka.tasks.private_confirmation import accept_confirmation, store_confirmation_message
from eureka.tasks.write_operations import offer_write

PROPOSE_COMMAND = "/propose-todo"
CONFIRM_COMMAND = "/confirm-todo"
TEMPLATE = "todo_confirmation_v1"


def prepare_todo_confirmation(conn, lease, source, subject, cipher):
    if not _matches_private_task(conn, lease, source):
        raise PermissionError("todo confirmation requires the original private task and grant")
    plan = personal_todo_plan(source, subject)
    offer = offer_write(conn, lease, plan, source.credential_ref, cipher)
    message = (
        f"请确认创建个人待办「{subject}」\n"
        "执行人：本人。无其他参与人。口令自生成起 5 分钟内有效。请在本私聊回复：\n"
        f"{CONFIRM_COMMAND} {offer.operation_id} {offer.nonce}\n"
        "由 AI 代发"
    )
    store_confirmation_message(conn, lease, source.principal, offer, message, cipher,
                               task_command=COMMAND, template=TEMPLATE)


def accept_todo_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(conn, principal, conversation, command, cipher,
                               verb=CONFIRM_COMMAND, task_command=COMMAND, tool=TOOL, provider=PROVIDER)
