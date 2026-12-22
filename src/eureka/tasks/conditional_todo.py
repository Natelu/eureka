"""Pure calendar availability projection used by the unified Agent Loop."""
from datetime import datetime, time, timedelta

from eureka.agent.planner import CALENDAR_ZONE


def afternoon_status(result, day):
    if result.status not in {"ok", "no_match", "partial"}:
        return result.status
    start = datetime.combine(day, time(12), CALENDAR_ZONE)
    end = datetime.combine(day + timedelta(days=1), time.min, CALENDAR_ZONE)
    for event in result.events:
        if isinstance(event.start, datetime) and isinstance(event.end, datetime):
            if event.start < end and event.end > start:
                return "busy"
        elif event.start <= day < event.end:
            return "busy"
    return "partial" if result.status == "partial" else "free"
