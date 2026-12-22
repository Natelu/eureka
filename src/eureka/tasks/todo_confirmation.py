"""Bind a personal todo create/mutation preview and its confirmation to the requesting private task."""
from eureka.integrations.dingtalk.dws_todo_write import (
    DWS_TODO_PROVIDER, TODO_MUTATION_TOOLS, _matches_private_dws_task,
    todo_delete_plan, todo_done_plan, todo_update_plan,
)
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
ALL_TODO_TOOLS = (TOOL, *TODO_MUTATION_TOOLS)
ALL_TODO_PROVIDERS = (PROVIDER, DWS_TODO_PROVIDER)


def _prepare_mutation_confirmation(conn, lease, source, fields: dict, cipher):
    if not _matches_private_dws_task(conn, lease, source):
        raise PermissionError("todo mutation confirmation requires the original private task and grant")
    action = fields["action"]
    task_id = fields["task_id"]
    orig_subject = fields["original_subject"]
    orig_due = fields.get("original_due_time")
    orig_prio = fields.get("original_priority")
    exec_count = fields.get("executor_count", 1)

    details: list[str] = []
    attention: str | None = None
    if action in ("complete", "reopen"):
        is_done = action == "complete"
        plan = todo_done_plan(task_id, is_done=is_done)
        title = "请确认标记待办完成" if is_done else "请确认重新打开待办"
        if orig_due is not None:
            details.append(f"截止时间：{format_due_time_beijing(orig_due)}（北京时间）")
        if orig_prio is not None:
            details.append(f"优先级：{PRIORITY_LABELS[orig_prio]}")
        if exec_count > 1:
            details.append(f"执行人数：{exec_count} 人")
            notice = f"该待办有 {exec_count} 位执行人，本次仅变更你本人的完成状态。请在 5 分钟内确认。"
        else:
            notice = (
                "确认后将把该个人待办标记为已完成并回查状态。请在 5 分钟内确认。"
                if is_done
                else "确认后将把该个人待办重新标为未完成并回查状态。请在 5 分钟内确认。"
            )
        subject_label = orig_subject
    elif action == "update":
        new_subject = fields["subject"]
        new_due = fields.get("due_time")
        new_prio = fields.get("priority")
        plan = todo_update_plan(task_id, subject=new_subject, due_time=new_due, priority=new_prio)
        title = "请确认修改待办"
        subject_label = new_subject
        if new_subject != orig_subject:
            details.append(f"原标题：{orig_subject}")
            details.append(f"新标题：{new_subject}")
        if new_due is not None:
            if orig_due is not None:
                details.append(f"原截止时间：{format_due_time_beijing(orig_due)}（北京时间）")
            details.append(f"新截止时间：{format_due_time_beijing(new_due)}（北京时间）")
        elif orig_due is not None:
            details.append(f"截止时间：{format_due_time_beijing(orig_due)}（北京时间）")
        if new_prio is not None:
            if orig_prio is not None:
                details.append(f"原优先级：{PRIORITY_LABELS[orig_prio]}")
            details.append(f"新优先级：{PRIORITY_LABELS[new_prio]}")
        elif orig_prio is not None:
            details.append(f"优先级：{PRIORITY_LABELS[orig_prio]}")
        notice = "确认后将修改该个人待办并回查结果。请在 5 分钟内确认。"
    elif action == "delete":
        plan = todo_delete_plan(task_id)
        title = "请确认删除待办"
        subject_label = orig_subject
        if orig_due is not None:
            details.append(f"截止时间：{format_due_time_beijing(orig_due)}（北京时间）")
        if orig_prio is not None:
            details.append(f"优先级：{PRIORITY_LABELS[orig_prio]}")
        attention = "⚠️ 删除后不可恢复"
        notice = "确认后将永久删除该个人待办并回查确认。请在 5 分钟内确认。"
    else:
        raise ValueError("unsupported todo mutation action")

    offer = offer_write(conn, lease, plan, source.credential_ref, cipher)
    spec = ConfirmationCardSpec(
        task_command=COMMAND,
        tool=plan.tool,
        provider=DWS_TODO_PROVIDER,
        title=title,
        subject=subject_label,
        details=tuple(details),
        notice=notice,
        confirm_command=CONFIRM_COMMAND,
        attention=attention,
    )
    store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)


def prepare_todo_confirmation(conn, lease, source, request, cipher):
    fields = request if isinstance(request, dict) else parse_todo_request(request)
    if fields.get("action") in ("complete", "reopen", "update", "delete"):
        _prepare_mutation_confirmation(conn, lease, source, fields, cipher)
        return
    if not _matches_private_task(conn, lease, source):
        raise PermissionError("todo confirmation requires the original private task and grant")
    create_fields = {k: v for k, v in fields.items() if k != "action"}
    executors = create_fields.pop("executors", None)
    executor_ids = [person["union_id"] for person in executors] if executors is not None else None
    plan = personal_todo_plan(source, **create_fields, executor_ids=executor_ids)
    offer = offer_write(conn, lease, plan, source.credential_ref, cipher)
    details = []
    if "dueTime" in plan.arguments:
        details.append(f"截止时间：{format_due_time_beijing(plan.arguments['dueTime'])}（北京时间）")
    if "priority" in plan.arguments:
        details.append(f"优先级：{PRIORITY_LABELS[plan.arguments['priority']]}")
    if "description" in plan.arguments:
        details.append(f"描述：{plan.arguments['description']}")
    title = "请确认创建个人待办"
    notice = "执行人：本人。无其他参与人。请在 5 分钟内确认。"
    if executors:
        names = "、".join(person["name"] for person in executors)
        if len(executors) > 1:
            title = f"请确认创建协作待办（共 {len(executors)} 人）"
            details.append(f"执行人：{names}（共 {len(executors)} 人）")
            notice = f"确认后将同时为以上 {len(executors)} 位执行人创建同一条待办，并回查确认名单。请在 5 分钟内确认。"
        elif executors[0]["union_id"] != source.union_id:
            title = "请确认指派待办"
            details.append(f"执行人：{names}")
            notice = f"确认后将为 {names} 创建该待办，并回查确认执行人。请在 5 分钟内确认。"
        else:
            details.append(f"执行人：{names}")
            notice = "确认后将向以上执行人创建同一条待办。请在 5 分钟内确认。"
    spec = ConfirmationCardSpec(
        task_command=COMMAND,
        tool=TOOL,
        provider=PROVIDER,
        title=title,
        subject=plan.arguments["subject"],
        details=tuple(details),
        notice=notice,
        confirm_command=CONFIRM_COMMAND,
    )
    store_confirmation_card_message(conn, lease, source.principal, offer, spec, cipher, template=TEMPLATE)


def accept_todo_confirmation(conn, principal, conversation, command, cipher):
    return accept_confirmation(
        conn, principal, conversation, command, cipher,
        verb=CONFIRM_COMMAND, task_command=COMMAND,
        tool=ALL_TODO_TOOLS, provider=ALL_TODO_PROVIDERS,
    )
