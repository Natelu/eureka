"""Prepare and consume an explicitly enabled private calendar confirmation."""
from datetime import date, timedelta

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_write import PROVIDER, TOOL, _request_body
from eureka.tasks.calendar_request import COMMAND
from eureka.tasks.confirmation_card import ConfirmationCardSpec, store_confirmation_card_message
from eureka.tasks.leases import _require_owner
from eureka.tasks.private_confirmation import accept_confirmation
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
    details = ["日历：本人主日历"]
    if body["isAllDay"]:
        start_day = date.fromisoformat(body["start"]["date"])
        last_inclusive = date.fromisoformat(body["end"]["date"]) - timedelta(days=1)
        span = start_day.isoformat() if start_day == last_inclusive else f"{start_day.isoformat()} 至 {last_inclusive.isoformat()}"
        details.append(f"时间：全天（{span}）")
    else:
        details.extend((
            f"开始：{body['start']['dateTime']}",
            f"结束：{body['end']['dateTime']}",
            f"时区：{body['start']['timeZone']}",
        ))
    if "location" in body:
        details.append(f"地点：{body['location']['displayName']}")
    if "description" in body:
        details.append(f"描述：{body['description']}")
    if "reminders" in body:
        minutes = body["reminders"][0]["minutes"]
        details.append("提醒：开始时提醒（钉钉提醒）" if minutes == 0 else f"提醒：提前 {minutes} 分钟（钉钉提醒）")
    if "onlineMeetingInfo" in body:
        details.append("视频会议：钉钉视频会议")
    spec = ConfirmationCardSpec(
        task_command=COMMAND,
        tool=TOOL,
        provider=PROVIDER,
        title="请确认创建日程",
        subject=title,
        details=tuple(details),
        notice="不会邀请其他人。请在 5 分钟内确认。",
        confirm_command=CONFIRM_COMMAND,
    )
    store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)


def accept_calendar_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(conn, principal, conversation, command, cipher,
                               verb=CONFIRM_COMMAND, task_command=COMMAND, tool=TOOL, provider=PROVIDER)
