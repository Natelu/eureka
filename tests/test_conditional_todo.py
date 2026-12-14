from datetime import date
from unittest.mock import Mock

from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.integrations.dingtalk.todo import TodoItem, TodoListResult
from eureka.tasks import conditional_todo


def test_cross_day_condition_preserves_todo_title(monkeypatch):
    monkeypatch.setattr(conditional_todo, "checkpoint_observation", lambda *args, **kwargs: args[-1]())
    def local_followup(*args, model_dispatch):
        assert model_dispatch is False
        def checkpoint(dispatch, _parse_legacy, *, fixed_action):
            assert fixed_action["arguments"] == {"status": "undone"}
            return dispatch()

        return checkpoint

    monkeypatch.setattr(conditional_todo, "take_followup", local_followup)
    message, ok = conditional_todo.run_conditional_todo(
        None, None, None, None, None, day=date(2026, 12, 9), afternoon="2026-12-09 下午",
        read_calendar=lambda: CalendarResult("no_match"),
        read_todos=lambda: TodoListResult("ok", (TodoItem("test", "今天下午提交评审", False),)),
        decide=None, on_todo=Mock(),
    )
    assert ok
    assert message.startswith("2026-12-09 下午没有日程安排。")
    assert "今天下午提交评审" in message
