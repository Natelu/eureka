"""Validate the pilot's explicit timed-event request."""
import re
from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

COMMAND = "calendar_write"
PROPOSE_COMMAND = "/propose-calendar"
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:Z|[+-][0-9]{2}:[0-9]{2})")


def parse_calendar_request(request):
    if not isinstance(request, str) or not 1 <= len(request.encode()) <= 1024:
        raise ValueError("invalid calendar request")
    parts = request.split(maxsplit=3)
    if len(parts) != 4:
        raise ValueError("invalid calendar request")
    start_text, end_text, zone_name, summary = parts
    if (len(summary) > 120 or not all(character.isprintable() for character in summary)
            or not TIMESTAMP.fullmatch(start_text) or not TIMESTAMP.fullmatch(end_text)):
        raise ValueError("invalid calendar request")
    try:
        start, end = datetime.fromisoformat(start_text), datetime.fromisoformat(end_text)
        zone = ZoneInfo(zone_name)
        valid_offset = all(value.astimezone(zone).utcoffset() == value.utcoffset() for value in (start, end))
    except (ValueError, ZoneInfoNotFoundError, OverflowError):
        raise ValueError("invalid calendar request") from None
    if not valid_offset or start >= end:
        raise ValueError("invalid calendar request")
    return dict(summary=summary, start=start, end=end, time_zone=zone.key)
