from datetime import datetime
from uuid import uuid4

import pytest

from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
from eureka.tasks.agent_execution import _read_identity
from eureka.tasks.todo_filters import filter_todos
from eureka.tasks.todo_read_reply import format_todo_reply
from eureka.tools.todo_tools import TODO_LIST


def _time(value):
    return datetime.fromisoformat(value)


def _item(ref, due=None, priority=20, done=False):
    return TodoItem(ref, ref, done, int(_time(due).timestamp() * 1000) if due else None, priority)


NOW = _time("2027-01-03T16:30:00+00:00")  # Monday 00:30 in Beijing
ROWS = (
    _item("late", "2027-01-04T00:25:00+08:00", 40),
    _item("equal", "2027-01-04T00:30:00+08:00", 30),
    _item("tomorrow", "2027-01-05T00:00:00+08:00", 30),
    _item("low", "2027-01-04T01:00:00+08:00"),
    _item("unknown", priority=30),
    _item("done", "2027-01-04T00:25:00+08:00", 40, done=True),
    _item("last_week", "2027-01-03T23:59:59+08:00", 30),
    _item("next_week", "2027-01-11T00:00:00+08:00", 30),
)


@pytest.mark.parametrize(("due", "expected"), [
    ("today", ("late", "equal", "done")),
    ("tomorrow", ("tomorrow",)),
    ("week", ("late", "equal", "tomorrow", "done")),
    ("overdue", ("late", "last_week")),
    ("unknown", ("unknown",)),
])
def test_filter_uses_beijing_deadline_and_only_high_priority(due, expected):
    proposal = TODO_LIST.parse_arguments({"status": "undone" if due == "overdue" else "all",
                                         "due": due, "priority": "high"})
    result, label = filter_todos(TodoListResult("ok", ROWS), proposal, NOW)
    assert tuple(item.ref for item in result.items) == expected
    assert "高优先级" in label


def test_filtered_empty_distinguishes_no_match_from_partial_and_retains_authorization_binding():
    ref = uuid4()
    proposal = TODO_LIST.parse_arguments({"status": "undone", "priority": "high"})
    result = TodoListResult("ok", (_item("低优先级"),), "personal_org", ref)
    filtered, label = filter_todos(result, proposal, NOW)
    assert filtered.status == "no_match"
    assert filtered.mcp_credential_ref == ref
    assert "高优先级" in format_todo_reply(filtered, authorized=True, filter_label=label)
    result = TodoListResult("partial", result.items, result.coverage, ref)
    filtered, label = filter_todos(result, proposal, NOW)
    assert filtered.status == "partial"
    assert "查询不完整" in format_todo_reply(filtered, authorized=True, filter_label=label)


def test_legacy_arguments_and_distinct_read_identities():
    plain = TODO_LIST.parse_arguments({"status": "undone"})
    same = TODO_LIST.parse_arguments({"status": "undone", "due": "any", "priority": "any"})
    filtered = TODO_LIST.parse_arguments({"status": "undone", "due": "today", "priority": "high"})
    assert filter_todos(TodoListResult("ok", ROWS), plain, None)[0].items == ROWS
    assert _read_identity(plain, NOW.date()) == _read_identity(same, NOW.date())
    assert _read_identity(filtered, NOW.date())[0] != _read_identity(plain, NOW.date())[0]
    with pytest.raises(ValueError):
        TODO_LIST.parse_arguments({"status": "all", "due": "overdue"})
    with pytest.raises(ValueError):
        TODO_LIST.parse_arguments({"status": "undone", "priority": ["high"]})


def test_display_limit_counts_all_filtered_items_without_inventing_a_partial_total():
    full = TodoListResult("ok", ROWS, "personal_org_delegated")
    count_only = format_todo_reply(full, authorized=True, display_limit=0)
    assert "共 8 项" in count_only and "〔1〕" not in count_only

    partial = TodoListResult("partial", ROWS, "personal_org_delegated")
    excerpt = format_todo_reply(partial, authorized=True, display_limit=3, titles_only=True)
    assert "已查到 8 项，部分结果" in excerpt and "共 8 项" not in excerpt
    assert "〔3〕tomorrow" in excerpt and "〔4〕" not in excerpt and "截止 " not in excerpt
    with pytest.raises(ValueError):
        TODO_LIST.parse_arguments({"status": "undone", "display_limit": True})
