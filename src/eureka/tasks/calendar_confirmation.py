"""Prepare and consume an explicitly enabled private calendar confirmation."""
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_write import PROVIDER, TOOL, _request_body
from eureka.tasks.calendar_request import COMMAND
from eureka.tasks.leases import _require_owner
from eureka.tasks.private_confirmation import accept_confirmation, store_confirmation_message
from eureka.tasks.write_operations import offer_write

CONFIRM_COMMAND = "/confirm-calendar"
TEMPLATE = "calendar_confirmation_v1"


def prepare_calendar_confirmation(conn, lease, source, plan, credential_ref, cipher):
    """Persist the private confirmation and its outbox intent in the task transaction."""
    actor, _, kind, command = _require_owner(conn, lease)
    if (kind != "private" or command != COMMAND
            or source.principal != Principal(lease.tenant, lease.installation, actor)
            or source.grant_is_current() is not True):
        raise PermissionError("calendar confirmation requires the original private task")
    body = _request_body(source, plan)
    title = body["summary"]
    if any(not character.isprintable() for character in title):
        raise ValueError("calendar title must be one printable line")
    offer = offer_write(conn, lease, plan, credential_ref, cipher)
    message = (
        f"请确认创建日程「{title}」\n"
        f"日历：本人主日历\n"
        f"开始：{body['start']['dateTime']}\n"
        f"结束：{body['end']['dateTime']}\n"
        f"时区：{body['start']['timeZone']}\n"
        "不会邀请其他人。口令自生成起 5 分钟内有效。请在本私聊回复：\n"
        f"{CONFIRM_COMMAND} {offer.operation_id} {offer.nonce}\n"
        "由 AI 代发"
    )
    store_confirmation_message(conn, lease, source.principal, offer, message, cipher,
                               task_command=COMMAND, template=TEMPLATE)


def accept_calendar_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(conn, principal, conversation, command, cipher,
                               verb=CONFIRM_COMMAND, task_command=COMMAND, tool=TOOL, provider=PROVIDER)
