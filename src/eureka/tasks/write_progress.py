"""Report the latest known write state without confirming or dispatching it."""
import re

from eureka.agent.planner import CALENDAR_ZONE
from eureka.tasks.agent_outcomes import OfficeNoticeOutcome
from eureka.tasks.calendar_read_reply import MESSAGE_TODO_NOTICE
from eureka.tasks.leases import _require_owner

_TARGET = r"(?P<kind>会议|日程|待办)"
_STATUS = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:查(?:看|一下)?\s*)?(?:刚才(?:的)?|最近一次(?:的)?)?\s*{_TARGET}\s*"
    r"(?:确认状态|执行状态|执行进度|处理进度|创建进度|(?:有|是否)?(?:建好|创建成功|执行完成|确认成功)(?:了吗|没有|吗)?)\s*[。！!？?]?"
)
_CLICKED = re.compile(r"(?:刚才)?(?:点(?:击|了)?(?:了)?确认)[，,\s]*(?:执行了吗|成功了吗|有结果了吗)[。！!？?]?")
_COMMANDS = {"会议": ("calendar_write", "calendar_batch"), "日程": ("calendar_write", "calendar_batch"),
             "待办": ("todo_write",)}
_LABELS = {"calendar_write": "日程变更", "calendar_batch": "批量日程任务", "todo_write": "待办创建"}
_LEDGER_MESSAGES = {
    "WAITING": "正在等你在原卡片上确认，尚未提交。",
    "CONFIRMED": "已收到确认，正在排队执行。",
    "DISPATCHED": "正在提交给钉钉，结果尚未核实。",
    "VERIFYING": "钉钉已受理，正在回查结果。",
    "VERIFIED": "已在钉钉回查确认完成。",
    "UNKNOWN": "暂时无法核实是否完成，请先在钉钉里查看，避免重复创建或修改。",
    "CANCELLED": "已取消。",
    "EXPIRED": "确认窗口已过期，未提交。",
}


def write_progress_commands(question):
    text = question.strip()
    match = _STATUS.fullmatch(text)
    if match:
        return _COMMANDS[match["kind"]]
    if _CLICKED.fullmatch(text):
        return (*_COMMANDS["日程"], *_COMMANDS["待办"])
    return ()


def _describe(command, task_status, ledger_status, expired):
    if ledger_status == "VERIFIED":
        return _LEDGER_MESSAGES[ledger_status]
    if task_status == "UNKNOWN" or ledger_status == "UNKNOWN":
        return _LEDGER_MESSAGES["UNKNOWN"]
    if task_status == "FAILED":
        if ledger_status in {"DISPATCHED", "VERIFYING"}:
            return _LEDGER_MESSAGES["UNKNOWN"]
        return "处理失败，未提交变更。"
    if expired and ledger_status in {"WAITING", "CONFIRMED"}:
        return "执行窗口已过期，未提交。"
    if ledger_status is not None:
        return _LEDGER_MESSAGES.get(ledger_status, _LEDGER_MESSAGES["UNKNOWN"])
    if task_status in {"WAITING_CONFIRMATION", "CANCELLED", "EXPIRED"}:
        state = "WAITING" if task_status == "WAITING_CONFIRMATION" else task_status
        return _LEDGER_MESSAGES[state]
    if command == "calendar_batch":
        return "请查看原批量日程卡片或结果消息，里面有各项变更的状态。"
    if task_status in {"QUEUED", "RUNNING"}:
        return "正在准备确认卡，尚未提交。"
    return _LEDGER_MESSAGES["UNKNOWN"]


def read_write_progress(conn, lease, execution, commands, cipher):
    principal, ref = execution.principal, execution.credential_ref
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if actor != principal.actor or kind != "private" or command != "model_query":
            raise PermissionError("write progress requires the original private requester")
        row = conn.execute("""
            SELECT e.command, e.received_at, t.status, w.status, w.credential_ref,
                   w.expires_at<=clock_timestamp()
            FROM event_inbox e JOIN tasks t USING (tenant_id, installation_id, event_key)
            LEFT JOIN write_operations w ON (w.tenant_id,w.installation_id,w.task_id)=(t.tenant_id,t.installation_id,t.task_id)
                AND (w.actor_ref,w.conversation_ref)=(e.actor_ref,e.conversation_ref)
            WHERE (e.tenant_id,e.installation_id,e.actor_ref,e.conversation_ref)=(%s,%s,%s,%s)
              AND e.conversation_kind='private' AND e.command IN ('calendar_write','calendar_batch','todo_write')
              AND e.command=ANY(%s) AND e.received_at>=clock_timestamp()-interval '1 day'
            ORDER BY e.received_at DESC, e.event_key DESC LIMIT 1
        """, (*principal.scope, conversation, list(commands))).fetchone()
        current = cipher.credential_is_current(conn, principal, ref)
    if not current:
        return OfficeNoticeOutcome("个人授权已失效，请重新授权后再试。", ref, ok=False, template=MESSAGE_TODO_NOTICE)
    if row is None or (row[4] is not None and row[4] != ref):
        message = "这个私聊最近 24 小时内没有可查询的相关写入记录。"
    else:
        command, received, task_status, ledger_status, _, expired = row
        timestamp = received.astimezone(CALENDAR_ZONE).strftime("%m-%d %H:%M")
        message = f"本私聊最近一条{_LABELS[command]}（{timestamp} 提交，北京时间）。"
        message += _describe(command, task_status, ledger_status, expired)
    return OfficeNoticeOutcome(message, ref, template=MESSAGE_TODO_NOTICE)
