"""Pure deadline and priority filtering for read-only todo lists."""
from dataclasses import replace
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

BEIJING = ZoneInfo("Asia/Shanghai")
_DUE_LABELS = {
    "any": "", "today": "今天到期", "tomorrow": "明天到期", "week": "本周到期",
    "overdue": "已逾期", "unknown": "未取得截止时间",
}


def filter_todos(result, proposal, received_at):
    """Filter retrieved items before display; incomplete reads stay incomplete."""
    due, priority = proposal.todo_due, proposal.todo_priority
    high = priority == "high"
    label = _DUE_LABELS[due] + ("高优先级" if high else "")
    if not label or result.status not in {"ok", "partial"}:
        return result, label

    start_ms = end_ms = None
    if due in {"today", "tomorrow", "week", "overdue"}:
        if not isinstance(received_at, datetime) or received_at.utcoffset() is None:
            return replace(result, status="unavailable", items=()), label
        if due == "overdue":
            end_ms = received_at.timestamp() * 1000
        else:
            day = received_at.astimezone(BEIJING).date()
            if due == "tomorrow":
                day += timedelta(days=1)
            elif due == "week":
                day -= timedelta(days=day.weekday())
            end = day + timedelta(days=7 if due == "week" else 1)
            start_ms = datetime.combine(day, time.min, BEIJING).timestamp() * 1000
            end_ms = datetime.combine(end, time.min, BEIJING).timestamp() * 1000

    def matches(item):
        if high and item.priority not in {30, 40}:
            return False
        if due == "any":
            return True
        if due == "unknown":
            return item.due_time is None
        if item.due_time is None:
            return False
        if due == "overdue":
            return not item.done and item.due_time < end_ms
        return start_ms <= item.due_time < end_ms

    items = tuple(item for item in result.items if matches(item))
    status = result.status if result.status == "partial" or items else "no_match"
    return replace(result, status=status, items=items), label
