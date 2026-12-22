"""Unit tests for aggregated todo write tools, DWS todo mutations, safety guards, and batch execution."""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from model_http import streamed

from eureka.agent.planner import (
    ChatPlanner, PlanningFailed, TODO_MANAGE_FUNCTION, TODO_PROPOSE_FUNCTION, TODO_PROPOSE_TOOL,
)
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_mcp import (
    DEFAULT_ADMISSION_URL, DEFAULT_CONTACT_MCP_URL, DEFAULT_TODO_MCP_URL, DwsMcpSettings,
)
from eureka.integrations.dingtalk.dws_todo_write import (
    DwsTodoDetail, DwsTodoWriteSource, check_todo_mutable,
    todo_delete_plan, todo_done_plan, todo_update_plan, verify_dws_todo_mutation_once,
)
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.integrations.dingtalk.todo import (
    OwnTodoSource, TodoItem, TodoListResult, parse_todo_request, serialize_todo_request,
)
from eureka.tasks.batch_selection import BatchOption, _execute_single_todo_item
from eureka.tools.gateway_todo import build_todo_batch_create_spec, resolve_todo_assignment, resolve_todo_modification

ACTOR = Principal("T", "I", "A")
SETTINGS = DwsMcpSettings(StreamBinding("T", "I", "bot"), frozenset({"A"}))


def _mock_model_call(name, arguments):
    return streamed(Mock(status_code=200, json=lambda: {
        "choices": [{
            "finish_reason": "tool_calls",
            "message": {"tool_calls": [{
                "type": "function",
                "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)},
            }]},
        }],
    }))


def _mcp_json_resp(payload: dict, *, req_id: int = 1, status_code: int = 200, is_error: bool = False):
    envelope = {
        "jsonrpc": "2.0",
        "id": req_id,
        "result": {
            "isError": is_error,
            "content": [{"type": "text", "text": json.dumps(payload, ensure_ascii=False)}],
        },
    }
    text = json.dumps(envelope, ensure_ascii=False)
    resp = Mock(status_code=status_code, headers={"content-type": "application/json"}, text=text)
    resp.iter_content = Mock(return_value=iter([text.encode("utf-8")]))
    resp.json = Mock(return_value=envelope)
    return resp


def _admission_ok():
    text = json.dumps({"success": True, "result": {"cliAuthEnabled": True}})
    resp = Mock(status_code=200, headers={"content-type": "application/json"}, text=text)
    resp.iter_content = Mock(return_value=iter([text.encode("utf-8")]))
    return resp


def _profile_ok(actor="A", tenant="T", req_id=1):
    return _mcp_json_resp(
        {"success": True, "result": [{"orgEmployeeModel": {"corpId": tenant, "userId": actor}}]},
        req_id=req_id,
    )


@pytest.mark.parametrize(("extra", "group_bound"), [
    ({}, True),
    ({}, False),
    ({"executor_scope": "current_group"}, False),
    ({"executor_scope": "named"}, False),
    ({"executor_scope": "self", "executor_names": ["同事乙"]}, True),
    ({"executor_scope": "named", "executor_names": ["同事乙"], "executors": [{"union_id": "raw"}]}, True),
])
def test_todo_assignment_rejects_unbound_incomplete_or_raw_executors(extra, group_bound):
    from eureka.tools.todo_tools import todo_assignment_tool

    tool = todo_assignment_tool(group_bound=group_bound)
    with pytest.raises(ValueError):
        tool.parse_arguments({"subject": "核对清单", **extra})


def test_todo_tools_split_assignment_and_batch_without_widening_admission():
    from eureka.tools.todo_tools import todo_creation_tools, todo_assignment_tool

    personal, assigned, batch = todo_creation_tools(True, True)
    assert todo_creation_tools(False, False) == [personal]
    assert todo_creation_tools(True, False) == [personal, assigned]
    assert todo_creation_tools(False, True) == [personal, batch]
    assert todo_assignment_tool(group_bound=True).parameters["required"] == ["subject", "due_time", "executor_scope"]
    assert personal.parameters["required"] == ["subject", "due_time"]
    assert personal.parameters["properties"]["due_time"]["type"] == ["string", "null"]
    assert personal.parse_arguments({"subject": "核对", "due_time": None}).todo_subject == "核对"
    assert '"due_time":' in personal.parse_arguments({
        "subject": "核对", "due_time": "2026-12-18T17:00:00+08:00",
    }).todo_subject
    assert assigned.parse_arguments({"subject": "核对", "executor_names": ["同事甲"]}).todo_executor_names == ("同事甲",)
    for tool, args in (
        (personal, {"subject": "核对", "executor_names": ["同事甲"]}),
        (personal, {"subject": "核对", "executor_scope": "named"}),
        (assigned, {"subject": "核对"}),
        (assigned, {"subject": "核对", "executor_names": []}),
        (batch, {"items": [{"subject": "核对"}]}),
        (batch, {"items": [{"subject": "核对", "executor_names": ["同事甲"]}, {"subject": "检查"}]}),
    ):
        with pytest.raises(ValueError):
            tool.parse_arguments(args)


def test_initial_tool_repair_reports_schema_and_hides_untrusted_arguments(monkeypatch, caplog):
    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "model", "fixture")
    post = Mock(side_effect=[
        _mock_model_call(TODO_PROPOSE_FUNCTION, {
            "subject": "private-fixture", "priority": "bad-priority", "untrusted-field": "unknown",
        }),
        _mock_model_call(TODO_PROPOSE_FUNCTION, {"subject": "测试", "priority": 30}),
    ])
    monkeypatch.setattr("requests.post", post)
    proposal = planner.plan_tool("创建紧急待办测试", todo_write_enabled=True)
    assert proposal.todo_subject and post.call_count == 2
    first, retry = (c.kwargs["json"] for c in post.call_args_list)
    assert retry["tools"] == first["tools"]
    instruction = retry["messages"][0]["content"]
    report = json.loads(instruction.split("Validation report: ")[1])
    assert report["tool"] == "propose_my_todo"
    assert report["provided_fields"] == ["subject", "priority"]
    assert report["errors"][0]["reason"] == "unexpected_fields"
    assert report["errors"][1] == {"field": "priority", "reason": "wrong_type",
                                   "expected": {"type": "integer", "enum": [10, 20, 30, 40]}}
    for value in ("private-fixture", "bad-priority", "untrusted-field"):
        assert value not in instruction and value not in caplog.text


def test_already_satisfied_repair_instruction_stops_tool_calls():
    from eureka.agent.tool_feedback import repair_instruction

    instr = repair_instruction({
        "tool": "search_group_messages",
        "category": "goal_conflict",
        "errors": [{"goal": "complete", "reason": "already_satisfied", "hint": "Review the completed goal IDs."}],
    })
    assert "do NOT call any tool again" in instr
    assert "NEW_REQUEST" in instr
    assert '"completed"' in instr


def test_propose_my_todo_supports_single_and_batch_items(monkeypatch):
    planner = ChatPlanner("https://api.example.test/v1/chat/completions", "test-model", "test-key")

    # Single item via top-level subject (legacy shape)
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_PROPOSE_FUNCTION, {"subject": "周五提交周报", "priority": 30},
    )))
    p1 = planner.plan_tool("周五提交周报，紧急", todo_write_enabled=True, form_card_enabled=True)
    assert p1.tool_id == TODO_PROPOSE_TOOL
    assert p1.todo_subject is not None and p1.todo_batch_create is None

    # Multiple items via `items` array
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        "propose_my_todo_batch", {
            "items": [
                {"subject": "周五提交周报", "due_time": "2026-12-11T17:00:00+08:00"},
                {"subject": "下周一准备压测", "priority": 30},
            ],
        },
    )))
    p2 = planner.plan_tool("帮我建两个待办", todo_write_enabled=True, form_card_enabled=True)
    assert p2.tool_id == TODO_PROPOSE_TOOL
    assert p2.todo_subject is None and len(p2.todo_batch_create) == 2

    spec = build_todo_batch_create_spec(p2.todo_batch_create)
    assert spec.kind == "todo_create" and len(spec.items) == 2
    assert "周五提交周报" in spec.items[0].label and "2026-12-11 17:00" in spec.items[0].label
    assert "紧急" in spec.items[1].label

    # A one-item batch must be corrected to a single personal tool call.
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        _mock_model_call("propose_my_todo_batch", {"items": [{"subject": "仅一条"}]}),
        _mock_model_call(TODO_PROPOSE_FUNCTION, {"subject": "仅一条"}),
    ]))
    p3 = planner.plan_tool("建一个待办", todo_write_enabled=True, form_card_enabled=True)
    assert p3.todo_subject == "仅一条" and p3.todo_batch_create is None

    # Mixing top-level subject and items is rejected
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_PROPOSE_FUNCTION, {"subject": "冲突", "items": [{"subject": "a"}, {"subject": "b"}]},
    )))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("建待办", todo_write_enabled=True, form_card_enabled=True)


def test_manage_my_todos_validation_and_gating(monkeypatch):
    planner = ChatPlanner("https://api.example.test/v1/chat/completions", "test-model", "test-key")

    # Disabled when todo_manage_enabled=False
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_MANAGE_FUNCTION, {"action": "delete", "target_keyword": "测试"},
    )))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("删掉测试待办", todo_write_enabled=True, todo_manage_enabled=False)

    # Update requires at least one new_* field
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_MANAGE_FUNCTION, {"action": "update", "target_keyword": "周报"},
    )))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("改一下周报待办", todo_write_enabled=True, todo_manage_enabled=True)

    # Non-update rejects new_* fields
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_MANAGE_FUNCTION, {"action": "complete", "target_keyword": "周报", "new_priority": 30},
    )))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("完成周报", todo_write_enabled=True, todo_manage_enabled=True)

    # Inverted date filter rejected
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_MANAGE_FUNCTION, {
            "action": "complete", "target_due_after": "2026-12-15", "target_due_before": "2026-12-10",
        },
    )))
    with pytest.raises(PlanningFailed):
        planner.plan_tool("完成待办", todo_write_enabled=True, todo_manage_enabled=True)

    # Valid update with quotes stripped and due_time normalized to ms
    monkeypatch.setattr("requests.post", Mock(return_value=_mock_model_call(
        TODO_MANAGE_FUNCTION, {
            "action": "update",
            "target_keyword": "《提交周报》",
            "new_due_time": "2026-12-12T18:00:00+08:00",
            "new_priority": 40,
        },
    )))
    prop = planner.plan_tool("把提交周报改到12号18点非常紧急", todo_write_enabled=True, todo_manage_enabled=True)
    assert prop.todo_manage["target_keyword"] == "提交周报"
    assert prop.todo_manage["new_priority"] == 40
    assert type(prop.todo_manage["new_due_time"]) is int


def test_todo_mutation_request_roundtrip_and_safety_guards():
    upd_raw = serialize_todo_request({
        "action": "update",
        "task_id": "10001",
        "original_subject": "旧周报",
        "subject": "新周报",
        "priority": 30,
    })
    upd = parse_todo_request(upd_raw)
    assert upd["action"] == "update" and upd["subject"] == "新周报" and upd["priority"] == 30

    # No-op update must fail validation
    with pytest.raises(ValueError):
        serialize_todo_request({
            "action": "update", "task_id": "10001",
            "original_subject": "相同", "subject": "相同",
        })

    # Safety guards
    hrm = DwsTodoDetail("1", "入职审批", False, biz_tag="hrm", source="HRM", tenant_type="org")
    for act in ("complete", "reopen", "update", "delete"):
        ok, reason = check_todo_mutable(hrm, act)
        assert not ok and "外部业务系统" in reason

    multi = DwsTodoDetail("2", "联合评审", False, biz_tag="teambition", tenant_type="user", executor_count=3)
    assert not check_todo_mutable(multi, "delete")[0]
    assert not check_todo_mutable(multi, "update")[0]
    assert check_todo_mutable(multi, "complete")[0]

    done_item = DwsTodoDetail("3", "已完成项", True, biz_tag="teambition", tenant_type="user")
    assert not check_todo_mutable(done_item, "complete")[0]
    assert check_todo_mutable(done_item, "reopen")[0]


def test_dws_todo_write_source_calls_and_readback_verification(monkeypatch):
    source = DwsTodoWriteSource(ACTOR, SETTINGS, "tok-a", lambda: True)
    detail_model = {
        "taskId": "8801",
        "subject": "新周报",
        "isDone": True,
        "dueTime": 1796979600000,
        "priority": 30,
        "bizTag": "teambition",
        "tenantType": "user",
        "executorIds": ["u1"],
        "participantIds": [],
    }
    calls = []

    def fake_get(url, **kwargs):
        assert url == DEFAULT_ADMISSION_URL
        return _admission_ok()

    def fake_post(url, **kwargs):
        body = kwargs["json"]
        calls.append((url, body["params"]["name"], body["params"]["arguments"]))
        name = body["params"]["name"]
        rid = body["id"]
        if url == DEFAULT_CONTACT_MCP_URL:
            return _profile_ok(req_id=rid)
        if name == "get_todo_detail":
            if body["params"]["arguments"]["taskId"] == "8801":
                return _mcp_json_resp({"success": True, "result": {"todoDetailModel": detail_model}}, req_id=rid)
            return _mcp_json_resp({"success": False, "errorCode": "500", "errorMsg": "bad taskId=9999"}, req_id=rid)
        return _mcp_json_resp({"success": True, "result": True}, req_id=rid)

    monkeypatch.setattr("requests.get", fake_get)
    monkeypatch.setattr("requests.post", fake_post)

    assert source.update_done_status(ACTOR, "8801", is_done=True) == "ok"
    assert calls[-1] == (DEFAULT_TODO_MCP_URL, "update_todo_done_status", {"taskId": "8801", "isDone": "true"})

    assert source.update_task(ACTOR, "8801", subject="新周报", due_time=1796979600000, priority=30) == "ok"
    assert calls[-1] == (
        DEFAULT_TODO_MCP_URL, "update_todo_task",
        {"TodoUpdateRequest": {"taskId": "8801", "subject": "新周报", "dueTime": 1796979600000, "priority": 30}},
    )

    assert source.delete_task(ACTOR, "9999") == "ok"
    assert calls[-1] == (DEFAULT_TODO_MCP_URL, "delete_todo", {"taskId": "9999"})

    # Readback checks
    assert verify_dws_todo_mutation_once(source, todo_done_plan("8801", is_done=True), "8801") is not None
    assert verify_dws_todo_mutation_once(source, todo_done_plan("8801", is_done=False), "8801") is None
    assert verify_dws_todo_mutation_once(
        source, todo_update_plan("8801", subject="新周报", due_time=1796979600000, priority=30), "8801",
    ) is not None
    assert verify_dws_todo_mutation_once(
        source, todo_update_plan("8801", subject="没改成功"), "8801",
    ) is None
    # Delete readback succeeds ONLY when get_todo_detail returns not_found
    assert verify_dws_todo_mutation_once(source, todo_delete_plan("9999"), "9999") is not None
    assert verify_dws_todo_mutation_once(source, todo_delete_plan("8801"), "8801") is None


def test_resolve_todo_modification_routes_single_batch_guard_and_fallback(monkeypatch):
    mock_conn = Mock()
    mock_conn.transaction.return_value = Mock(__enter__=Mock(), __exit__=Mock(return_value=False))
    oauth = SimpleNamespace(binding=SimpleNamespace(tenant_id="T", installation_id="I"), cipher=object())
    lease = SimpleNamespace(tenant="T", installation="I", task_id="task-1")
    monkeypatch.setattr("eureka.tools.gateway.profile_subject", lambda _c, _l: "A")

    due_dec10 = int(datetime(2026, 12, 10, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)  # 17:00 Beijing
    items = (
        TodoItem("t1", "提交周报", False, due_time=due_dec10, priority=30),
        TodoItem("t2", "提交月报", False, due_time=due_dec10, priority=20),
        TodoItem("t3", "HRM入职流程", False, due_time=due_dec10, priority=20),
    )
    monkeypatch.setattr(
        "eureka.tools.gateway.read_todo_dws_mcp_pilot",
        lambda *_a, **_kw: TodoListResult("ok", items, coverage="personal_org_delegated"),
    )

    details = {
        "t1": DwsTodoDetail("t1", "提交周报", False, due_time=due_dec10, priority=30, biz_tag="teambition", tenant_type="user"),
        "t2": DwsTodoDetail("t2", "提交月报", False, due_time=due_dec10, priority=20, biz_tag="teambition", tenant_type="user"),
        "t3": DwsTodoDetail("t3", "HRM入职流程", False, due_time=due_dec10, priority=20, biz_tag="hrm", source="HRM", tenant_type="org"),
    }
    fake_source = Mock(principal=ACTOR)
    fake_source._preflight.return_value = ("ok", object())
    fake_source.get_detail.side_effect = lambda _a, tid, **_kw: SimpleNamespace(status="ok", detail=details[tid])
    monkeypatch.setattr("eureka.tools.gateway.make_todo_dws_resolver", lambda *_a, **_kw: (lambda _p: fake_source))

    # 1. Single exact match -> proposal
    k, content = resolve_todo_modification(
        mock_conn, oauth, lease, {"action": "complete", "target_keyword": "提交周报"},
        pilot_actor="A", dws_mcp=SETTINGS, form_card_enabled=True,
    )
    assert k == "proposal"
    assert parse_todo_request(content)["task_id"] == "t1"

    # 2. Multiple matches + form_card_enabled -> batch (HRM item filtered out automatically)
    k, spec = resolve_todo_modification(
        mock_conn, oauth, lease, {"action": "complete", "target_keyword": "提交"},
        pilot_actor="A", dws_mcp=SETTINGS, form_card_enabled=True,
    )
    assert k == "batch" and spec.kind == "todo_complete" and len(spec.items) == 2

    # 3. Multiple matches + form_card_enabled=False -> text notice
    k, text = resolve_todo_modification(
        mock_conn, oauth, lease, {"action": "complete", "target_keyword": "提交"},
        pilot_actor="A", dws_mcp=SETTINGS, form_card_enabled=False,
    )
    assert k == "notice" and "匹配到 2 条" in text

    # 4. External HRM todo blocked with clear reason
    k, reason = resolve_todo_modification(
        mock_conn, oauth, lease, {"action": "delete", "target_keyword": "HRM"},
        pilot_actor="A", dws_mcp=SETTINGS, form_card_enabled=True,
    )
    assert k == "notice" and "外部业务系统" in reason

    # 5. Priority filter narrows to single match
    k, content = resolve_todo_modification(
        mock_conn, oauth, lease, {"action": "complete", "target_priority": 30},
        pilot_actor="A", dws_mcp=SETTINGS, form_card_enabled=True,
    )
    assert k == "proposal" and parse_todo_request(content)["task_id"] == "t1"


def test_execute_single_todo_batch_item_covers_create_and_mutations(monkeypatch):
    open_src = OwnTodoSource(ACTOR, "union-a", "tok-a", lambda: True)
    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=200, json=lambda: {"taskId": "new-1"})))
    monkeypatch.setattr("requests.get", Mock(return_value=Mock(status_code=200, json=lambda: {
        "id": "new-1", "subject": "批量项1", "creatorId": "union-a",
        "executorIds": ["union-a"], "participantIds": [], "done": False,
    })))
    opt_create = BatchOption("opt_1", "批量项1", serialize_todo_request({"subject": "批量项1"}))
    assert _execute_single_todo_item(open_src, None, opt_create)[0] == "verified"

    dws_src = Mock(principal=ACTOR)
    dws_src.grant_is_current.return_value = True
    dws_src.update_done_status.return_value = "ok"
    dws_src.get_detail.return_value = SimpleNamespace(
        status="ok",
        detail=DwsTodoDetail("t1", "周报", True),
    )
    opt_done = BatchOption("opt_1", "周报", serialize_todo_request({
        "action": "complete", "task_id": "t1", "original_subject": "周报",
    }))
    assert _execute_single_todo_item(None, dws_src, opt_done)[0] == "verified"

    # Delete readback returns not_found -> verified
    dws_src.delete_task.return_value = "ok"
    dws_src.get_detail.return_value = SimpleNamespace(status="not_found", detail=None)
    opt_del = BatchOption("opt_2", "测试项", serialize_todo_request({
        "action": "delete", "task_id": "t2", "original_subject": "测试项",
    }))
    assert _execute_single_todo_item(None, dws_src, opt_del)[0] == "verified"

    # Revoked mid-flight -> revoked
    dws_src.grant_is_current.return_value = False
    assert _execute_single_todo_item(None, dws_src, opt_del)[0] == "revoked"


def test_dynamic_help_mentions_full_todo_lifecycle(monkeypatch):
    sent = {}

    def fake_post(url, **kwargs):
        if url.endswith("/v1.0/oauth2/accessToken"):
            return Mock(status_code=200, json=lambda: {"accessToken": "app-tok"})
        sent["text"] = json.loads(kwargs["json"]["msgParam"])["content"]
        return Mock(status_code=200, json=lambda: {"processQueryKey": "pq-1"})

    monkeypatch.setattr("requests.post", fake_post)
    replies = RobotReplies(
        "cid", "sec", "bot",
        authorization_enabled=True, profile_enabled=True, model_enabled=True,
        todo_write_actor="A", contact_search_actors=("A",), form_card_enabled=True,
    )
    assert replies.send_help("private", "A")[0] == "ACCEPTED"
    assert "建待办/管待办" in sent["text"]
    assert "标记完成" in sent["text"] and "批量操作" in sent["text"]


def test_full_surface_discloses_distinct_todo_proposals(monkeypatch):
    planner = ChatPlanner("https://api.example.test/v1/chat/completions", "test-model", "test-key")
    seen = []

    def fake_post(_url, **kwargs):
        seen.append((
            [t["function"]["name"] for t in kwargs["json"]["tools"]],
            kwargs["json"]["messages"][0]["content"],
        ))
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{"finish_reason": "stop", "message": {"content": ""}}],
        }))

    monkeypatch.setattr("requests.post", fake_post)
    # 1. All capabilities enabled -> distinct personal, assigned and batch tools, self-profile hidden
    planner.plan_tool(
        "今天有什么安排",
        calendar_enabled=True, calendar_write_enabled=True, meeting_invite_enabled=True,
        todo_read_enabled=True, todo_write_enabled=True, todo_manage_enabled=True,
        contact_search_enabled=True, group_search_enabled=True, group_messages_enabled=True,
        doc_search_enabled=True, form_card_enabled=True,
    )
    full_tools, full_prompt = seen[-1]
    assert full_tools == [
        "search_org_contacts",
        "search_visible_groups",
        "search_group_messages",
        "check_my_chat_inbox",
        "search_my_docs",
        "read_my_doc_content",
        "list_my_calendar_events",
        "propose_my_calendar_event",
        "manage_my_calendar_events",
        "list_my_todos",
        "propose_my_todo",
        "propose_assigned_todo",
        "propose_my_todo_batch",
        "manage_my_todos",
    ]
    assert "propose_*" in full_prompt and "manage_*" in full_prompt and len(full_prompt) < 1100

    # 2. No workplace tools enabled -> falls back to check_my_directory_permission
    planner.plan_tool("验证我的权限")
    assert seen[-1][0] == ["check_my_directory_permission"]


@pytest.mark.parametrize("operation", ["assign", "modify"])
def test_todo_lookup_stops_if_original_grant_changes(monkeypatch, operation):
    from contextlib import nullcontext
    from uuid import uuid4

    from psycopg.pq import TransactionStatus

    conn = SimpleNamespace(transaction=nullcontext, info=SimpleNamespace(transaction_status=TransactionStatus.IDLE))
    oauth = SimpleNamespace(binding=StreamBinding("T", "I", "bot"))
    lease = SimpleNamespace(tenant="T", installation="I")
    original = uuid4()
    monkeypatch.setattr("eureka.tools.gateway.profile_subject", lambda *_: "A")
    resolve = Mock(side_effect=PermissionError("delegated credential was replaced"))
    monkeypatch.setattr("eureka.tools.gateway_todo.resolve_active_delegated_token", resolve)
    if operation == "assign":
        status, _ = resolve_todo_assignment(
            conn, oauth, lease, "draft", pilot_actor="A", dws_mcp=SETTINGS,
            executor_names=("测试同事",), include_self=False, expected_ref=original,
        )
    else:
        status, _ = resolve_todo_modification(
            conn, oauth, lease, {"action": "complete"}, pilot_actor="A", dws_mcp=SETTINGS,
            expected_ref=original,
        )
    assert status == "error"
    resolve.assert_called_once_with(conn, oauth, ACTOR, expected_ref=original)
