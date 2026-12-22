"""Exercise the fixed personal todo detail call with synthetic provider responses."""
from model_http import streamed

from unittest.mock import Mock

import pytest

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.todo import OwnTodoSource


@pytest.mark.parametrize(("changes", "status", "expected_executors"), [
    ({}, "ok", None),
    ({"participantIds": ["fixture/user"], "tenantType": "user", "tenantId": "fixture/user", "priority": 20, "dueTime": 0}, "ok", None),
    ({"id": "different"}, "mismatch", None),
    ({"subject": "different"}, "mismatch", None),
    ({"creatorId": "other"}, "mismatch", None),
    ({"executorIds": ["fixture/user", "other"]}, "mismatch", None),
    ({"participantIds": ["other"]}, "mismatch", None),
    ({"participantIds": ["fixture/user", "other"]}, "mismatch", None),
    ({"tenantId": "other"}, "mismatch", None),
    ({"tenantType": "user", "tenantId": "other"}, "mismatch", None),
    ({"done": 0}, "mismatch", None),
    ({"executorIds": ["b"]}, "mismatch", ["c", "b"]),
    ({"executorIds": ["b", "c", "d"]}, "mismatch", ["c", "b"]),
    ({"executorIds": ["b", "b"]}, "mismatch", ["c", "b"]),
    ({"executorIds": ["b", "c"]}, "ok", ["c", "b"]),
])
def test_todo_readback_checks_identity_and_observed_fields(monkeypatch, changes, status, expected_executors):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture/user", "fixture-access", lambda: True)
    body = {"id": "task/1", "subject": "fixture todo", "creatorId": "fixture/user",
            "executorIds": ["fixture/user"], "participantIds": [], "done": False}
    body.update(changes)
    get = Mock(return_value=Mock(status_code=200, json=lambda: body))
    monkeypatch.setattr("requests.get", get)
    result = source.read_back(actor, "task/1", "fixture todo", expected_executor_ids=expected_executors)
    assert result.status == status
    if status == "ok":
        assert (result.ref, result.subject, result.done) == ("task/1", "fixture todo", False)
    else:
        assert result.ref is None and result.subject is None
    get.assert_called_once_with(
        "https://api.dingtalk.com/v1.0/todo/users/fixture%2Fuser/tasks/task%2F1",
        headers={"x-acs-dingtalk-access-token": "fixture-access"}, timeout=(3, 8), allow_redirects=False,
    )


@pytest.mark.parametrize(("code", "status"), [(403, "denied"), (404, "unavailable"), (429, "unavailable")])
def test_todo_readback_distinguishes_permission_and_unverified_results(monkeypatch, code, status):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture-user", "fixture-access", lambda: True)
    get = Mock(return_value=Mock(status_code=code))
    monkeypatch.setattr("requests.get", get)
    assert source.read_back(actor, "task-1", "fixture todo").status == status
    get.assert_called_once()


def test_todo_readback_checks_current_grant_before_and_after_network(monkeypatch):
    actor = Principal("T", "I", "A")
    current = Mock(side_effect=[True, False])
    source = OwnTodoSource(actor, "fixture-user", "fixture-access", current)
    get = Mock(return_value=Mock(status_code=200, json=lambda: {}))
    monkeypatch.setattr("requests.get", get)
    assert source.read_back(Principal("T", "I", "B"), "task-1", "fixture todo").status == "denied"
    get.assert_not_called()
    current.assert_not_called()
    result = source.read_back(actor, "task-1", "fixture todo")
    assert result.status == "denied" and result.ref is None
    get.assert_called_once()


def test_todo_optional_fields_roundtrip_and_readback(monkeypatch):
    from eureka.integrations.dingtalk.todo import (
        parse_todo_request, personal_todo_plan, serialize_todo_request,
    )

    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture/user", "fixture-access", lambda: True)

    # Plain request stays plain text without optional fields.
    assert serialize_todo_request({"subject": "提交周报"}) == "提交周报"
    assert parse_todo_request("提交周报") == {"subject": "提交周报"}

    rich_text = serialize_todo_request({
        "subject": "提交周报",
        "description": "补充压测数据\n附上截图",
        "due_time": "2026-12-03T17:00:00+08:00",
        "priority": 30,
    })
    parsed = parse_todo_request(rich_text)
    assert parsed["subject"] == "提交周报"
    assert parsed["description"] == "补充压测数据\n附上截图"
    assert parsed["priority"] == 30
    due_ms = parsed["due_time"]
    assert type(due_ms) is int

    plan = personal_todo_plan(source, **parsed)
    assert plan.arguments == {
        "subject": "提交周报",
        "executorIds": ["fixture/user"],
        "participantIds": [],
        "description": "补充压测数据\n附上截图",
        "dueTime": due_ms,
        "priority": 30,
    }

    ok_body = {
        "id": "task/2", "subject": "提交周报", "creatorId": "fixture/user",
        "executorIds": ["fixture/user"], "participantIds": ["fixture/user"],
        "tenantType": "user", "tenantId": "fixture/user", "done": False,
        "description": "补充压测数据\n附上截图", "dueTime": due_ms, "priority": 30,
    }
    monkeypatch.setattr("requests.get", Mock(return_value=Mock(status_code=200, json=lambda: ok_body)))
    obs = source.read_back(
        actor, "task/2", "提交周报",
        expected_description="补充压测数据\n附上截图", expected_due_time=due_ms, expected_priority=30,
    )
    assert obs.status == "ok" and obs.priority == 30 and obs.due_time == due_ms

    # Provider ignoring requested priority or description must fail readback cleanly.
    for dropped in ({"priority": 20}, {"description": "different"}, {"dueTime": 0}):
        bad_body = ok_body | dropped
        monkeypatch.setattr("requests.get", Mock(return_value=Mock(status_code=200, json=lambda: bad_body)))
        assert source.read_back(
            actor, "task/2", "提交周报",
            expected_description="补充压测数据\n附上截图", expected_due_time=due_ms, expected_priority=30,
        ).status == "mismatch"


def test_org_todo_list_paginates_checks_revocation_and_classifies_errors(monkeypatch):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture/user", "fixture-access", lambda: True)

    card1 = {"taskId": "t1", "subject": "任务一", "isDone": False, "dueTime": 1796288400000, "priority": 30}
    card2 = {"taskId": "t2", "subject": "任务二", "isDone": False, "dueTime": 0, "priority": 20}
    post = Mock(side_effect=[
        Mock(status_code=200, json=lambda: {"todoCards": [card1], "nextToken": "page-2"}),
        Mock(status_code=200, json=lambda: {"todoCards": [card1, card2]}),
    ])
    monkeypatch.setattr("requests.post", post)
    res = source.list_org_tasks(actor, is_done=False)
    assert res.status == "ok" and len(res.items) == 2
    assert res.items[0].subject == "任务一" and res.items[0].priority == 30 and res.items[0].due_time == 1796288400000
    assert res.items[1].subject == "任务二" and res.items[1].due_time is None
    assert "任务一" not in repr(res)
    first, second = post.call_args_list
    assert first.args == ("https://api.dingtalk.com/v1.0/todo/users/fixture%2Fuser/org/tasks/query",)
    assert first.kwargs["json"] == {"isDone": False}
    assert second.kwargs["json"] == {"isDone": False, "nextToken": "page-2"}

    # Empty, denied, repeated cursor, and revoked mid-request remain distinct.
    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=200, json=lambda: {"todoCards": [], "totalCount": 0})))
    assert source.list_org_tasks(actor, is_done=False).status == "no_match"

    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=200, json=lambda: {"requestId": "req-1"})))
    assert source.list_org_tasks(actor, is_done=False).status == "no_match"

    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=200, json=lambda: {"todoCards": [card1], "nextToken": "dup"})))
    assert source.list_org_tasks(actor, is_done=False).status == "partial"

    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=403)))
    assert source.list_org_tasks(actor, is_done=False).status == "denied"

    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=429)))
    assert source.list_org_tasks(actor, is_done=False).status == "unavailable"

    # Wrong actor never calls provider.
    noop = Mock()
    monkeypatch.setattr("requests.post", noop)
    assert source.list_org_tasks(Principal("T", "I", "B"), is_done=False).status == "denied"
    noop.assert_not_called()

    # Revoked mid-flight discards page.
    revoking = OwnTodoSource(actor, "fixture/user", "fixture-access", Mock(side_effect=[True, True, False]))
    monkeypatch.setattr("requests.post", Mock(return_value=Mock(status_code=200, json=lambda: {"todoCards": [card1]})))
    assert revoking.list_org_tasks(actor, is_done=False).status == "denied"


def test_planner_validates_todo_list_and_optional_create_fields_strictly(monkeypatch):
    from datetime import date
    import json

    from eureka.agent.planner import (
        TODO_LIST_FUNCTION, TODO_PROPOSE_FUNCTION, TODO_PROPOSE_TOOL, ChatPlanner, PlanningFailed, ToolProposal,
    )
    from eureka.integrations.dingtalk.todo import parse_todo_request
    from eureka.tools.gateway import TODO_LIST_TOOL

    def mock_reply(name, arguments):
        return streamed(Mock(status_code=200, json=lambda: {
            "choices": [{
                "finish_reason": "tool_calls",
                "message": {"tool_calls": [{
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(arguments)},
                }]},
            }],
        }))

    planner = ChatPlanner("https://model.invalid/v1/chat/completions", "fixture-model", "fixture-key")

    for status_str, expected_done in (("undone", False), ("done", True), ("all", None)):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(TODO_LIST_FUNCTION, {"status": status_str})))
        assert planner.plan_tool(
            "我的待办", todo_read_enabled=True, today=date(2026, 12, 2),
        ) == ToolProposal(TODO_LIST_TOOL, todo_is_done=expected_done)

    with pytest.raises(PlanningFailed):
        planner.plan_tool("我的待办", todo_read_enabled=False, today=date(2026, 12, 2))

    for bad_list in ({"status": "open"}, {"status": "undone", "actor": "B"}, {}):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(TODO_LIST_FUNCTION, bad_list)))
        with pytest.raises(PlanningFailed):
            planner.plan_tool("bad list", todo_read_enabled=True, today=date(2026, 12, 2))

    rich_todo = {
        "subject": "提交周报",
        "description": "补充测试数据",
        "due_time": "2026-12-03T17:00:00+08:00",
        "priority": 30,
    }
    monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(TODO_PROPOSE_FUNCTION, rich_todo)))
    prop = planner.plan_tool("rich todo", todo_write_enabled=True, today=date(2026, 12, 2))
    assert prop.tool_id == TODO_PROPOSE_TOOL
    parsed = parse_todo_request(prop.todo_subject)
    assert parsed["subject"] == "提交周报" and parsed["priority"] == 30 and parsed["description"] == "补充测试数据"

    for bad_todo in (
        rich_todo | {"priority": 25},
        rich_todo | {"priority": True},
        rich_todo | {"due_time": "2026-12-03T17:00:00"},
        rich_todo | {"executorIds": ["other"]},
        rich_todo | {"participantIds": ["other"]},
    ):
        monkeypatch.setattr("requests.post", Mock(return_value=mock_reply(TODO_PROPOSE_FUNCTION, bad_todo)))
        with pytest.raises(PlanningFailed):
            planner.plan_tool("bad todo", todo_write_enabled=True, today=date(2026, 12, 2))


@pytest.mark.parametrize(("requested", "status", "expected"), [(False, "partial", ("open",)), (None, "ok", ("open", "closed"))])
def test_todo_gateway_checks_provider_status_filter(monkeypatch, requested, status, expected):
    from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
    from eureka.tools import gateway_todo

    monkeypatch.setattr(gateway_todo, "gateway_dep", lambda *_: lambda *_: "employee")
    result = TodoListResult("ok", (TodoItem("open", "待完成", False), TodoItem("closed", "已完成", True)))
    monkeypatch.setattr(gateway_todo, "read_todo_pilot", Mock(return_value=result))
    from unittest.mock import MagicMock

    checked = gateway_todo.read_todo_list(MagicMock(), None, Mock(), is_done=requested)
    assert checked.status == status
    assert tuple(item.ref for item in checked.items) == expected


def test_todo_pagination_drops_conflicting_statuses(monkeypatch):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture/user", "fixture-access", lambda: True)
    open_item = {"taskId": "conflict", "subject": "测试待办", "isDone": False}
    stable = {"taskId": "stable", "subject": "另一条待办", "isDone": False}
    pages = [
        {"todoCards": [open_item, stable], "nextToken": "next"},
        {"todoCards": [open_item | {"isDone": True}, open_item, stable]},
    ]
    monkeypatch.setattr("requests.post", Mock(side_effect=[
        Mock(status_code=200, json=Mock(return_value=page)) for page in pages
    ]))
    result = source.list_org_tasks(actor)
    assert result.status == "partial"
    assert [item.ref for item in result.items] == ["stable"]


def test_partial_empty_todo_reply_reports_incomplete_coverage():
    from eureka.integrations.dingtalk.todo import TodoListResult
    from eureka.tasks.todo_read_reply import format_todo_reply

    text = format_todo_reply(TodoListResult("partial", coverage="personal_org_delegated"), authorized=True)
    assert "在本组织的未完成待办查询不完整" in text
    assert "暂未查到可展示的条目" in text
    assert "完整待办请查看钉钉待办" in text


@pytest.mark.parametrize(("participants", "expected"), [
    ([], "ok"),
    (["fixture/user"], "ok"),
    (["fixture/user", "colleague-b"], "ok"),
    (["colleague-b", "fixture/user"], "ok"),
    (["fixture/user", "colleague-b", "unconfirmed-c"], "mismatch"),
    (["unconfirmed-c"], "mismatch"),
])
def test_multi_executor_readback_accepts_dingtalk_mirrored_participants_only(monkeypatch, participants, expected):
    actor = Principal("T", "I", "A")
    source = OwnTodoSource(actor, "fixture/user", "fixture-access", lambda: True)
    body = {
        "id": "todo-multi",
        "subject": "今晚6点吃饭",
        "creatorId": "fixture/user",
        "executorIds": ["colleague-b", "fixture/user"],
        "participantIds": participants,
        "tenantType": "user",
        "tenantId": "fixture/user",
        "done": False,
    }
    monkeypatch.setattr("requests.get", Mock(return_value=Mock(status_code=200, json=lambda: body)))
    res = source.read_back(
        actor, "todo-multi", "今晚6点吃饭",
        expected_executor_ids=["fixture/user", "colleague-b"],
    )
    assert res.status == expected


def test_todo_list_supports_beijing_due_date_filtering_and_partial_preservation(monkeypatch):
    from datetime import date, datetime, timezone
    from unittest.mock import MagicMock
    from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
    from eureka.tasks.todo_read_reply import format_todo_reply
    from eureka.tools import gateway_todo
    from eureka.tools.todo_tools import TODO_LIST

    # 1. Schema & argument parsing (single day, range, nulls, invalid inverted range)
    assert TODO_LIST.parameters["required"] == ["status"]
    assert {"due", "priority", "due_after", "due_before"} <= set(TODO_LIST.parameters["properties"])
    p_day = TODO_LIST.parse_arguments({"status": "undone", "due_after": "2026-12-18", "due_before": "2026-12-18"})
    assert p_day.todo_due_after == date(2026, 12, 18) and p_day.todo_due_before == date(2026, 12, 18)
    p_null = TODO_LIST.parse_arguments({"status": "undone", "due_after": None, "due_before": None})
    assert p_null.todo_due_after is None and p_null.todo_due_before is None
    with pytest.raises(ValueError):
        TODO_LIST.parse_arguments({"status": "undone", "due_after": "2026-12-19", "due_before": "2026-12-18"})

    # 2. Beijing timezone boundary & no-deadline exclusion
    # 2026-12-17T16:30:00Z == 2026-12-18 00:30 Asia/Shanghai (belongs to 2026-12-18!)
    ms_dec18_early = int(datetime(2026, 12, 17, 16, 30, tzinfo=timezone.utc).timestamp() * 1000)
    ms_dec18_1700 = int(datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc).timestamp() * 1000)
    ms_dec17_1800 = int(datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc).timestamp() * 1000)
    raw = TodoListResult(
        "ok",
        (
            TodoItem("t1", "联调测试清理", False, due_time=ms_dec18_1700),
            TodoItem("t2", "跨日凌晨任务", False, due_time=ms_dec18_early),
            TodoItem("t3", "今天任务", False, due_time=ms_dec17_1800),
            TodoItem("t4", "无截止时间任务", False, due_time=None),
        ),
        coverage="personal_org_delegated",
    )
    monkeypatch.setattr(gateway_todo, "gateway_dep", lambda *_: lambda *_: "employee")
    monkeypatch.setattr(gateway_todo, "read_todo_pilot", Mock(return_value=raw))

    filtered = gateway_todo.read_todo_list(
        MagicMock(), None, Mock(), is_done=False,
        due_after=date(2026, 12, 18), due_before=date(2026, 12, 18),
    )
    assert filtered.status == "ok"
    assert [item.ref for item in filtered.items] == ["t1", "t2"]

    reply = format_todo_reply(filtered, authorized=True, is_done=False,
                              due_range=(date(2026, 12, 18), date(2026, 12, 18)))
    assert "你在本组织 2026-12-18 截止的未完成待办（共 2 项）：" in reply
    assert reply.index("〔1〕") < reply.index("〔2〕")
    assert "联调测试清理" in reply and "今天任务" not in reply

    empty = gateway_todo.filter_todos_by_due_date(raw, due_after=date(2026, 12, 20), due_before=date(2026, 12, 20))
    assert empty.status == "no_match" and empty.items == ()
    assert "当前未查到你在本组织 2026-12-20 截止的未完成待办（共 0 项）。" in format_todo_reply(
        empty, authorized=True, is_done=False, due_range=(date(2026, 12, 20), date(2026, 12, 20)),
    )

    # 3. Partial upstream must never downgrade to full no_match
    partial_raw = TodoListResult("partial", (TodoItem("t3", "今天任务", False, due_time=ms_dec17_1800),),
                                 coverage="personal_org_delegated")
    partial_filtered = gateway_todo.filter_todos_by_due_date(
        partial_raw, due_after=date(2026, 12, 18), due_before=date(2026, 12, 18),
    )
    assert partial_filtered.status == "partial" and partial_filtered.items == ()
    partial_text = format_todo_reply(partial_filtered, authorized=True, is_done=False,
                                     due_range=(date(2026, 12, 18), date(2026, 12, 18)))
    assert "2026-12-18 截止的未完成待办查询不完整" in partial_text
