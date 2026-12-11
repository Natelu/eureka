"""Validate user-facing search criteria independently of platform identity."""
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import Literal
from unicodedata import normalize
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


@dataclass(frozen=True)
class DateRange:
    start_utc: datetime
    end_utc: datetime
    timezone: str


@dataclass(frozen=True)
class QuerySpec:
    kind: Literal["person", "group"]
    name: str
    dates: DateRange | None


def name_key(name):
    return " ".join(normalize("NFKC", name).casefold().split())


def parse_people_names(raw, *, max_people: int) -> tuple[str, ...]:
    """Validate model-proposed colleague names before resolving identities."""
    if raw is None:
        return ()
    if not isinstance(raw, list) or len(raw) > max_people:
        raise ValueError("invalid colleague names list")
    names: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or "\n" in item or "\r" in item:
            raise ValueError("invalid colleague name")
        cleaned = item.strip()
        key = name_key(cleaned)
        if not key or len(cleaned) > 60:
            raise ValueError("invalid colleague name")
        if key not in seen:
            seen.add(key)
            names.append(cleaned)
    return tuple(names)


def parse_query(arguments, *, default_timezone=None):
    """Parse a calendar interval where the end date is exclusive."""
    allowed = {"kind", "name", "from_date", "until_date", "timezone"}
    if not isinstance(arguments, dict) or arguments.keys() - allowed:
        raise ValueError("invalid search arguments")
    kind, name = arguments.get("kind"), arguments.get("name")
    if kind not in ("person", "group") or not isinstance(name, str) or not name_key(name):
        raise ValueError("a person or group name is required")

    start, end = arguments.get("from_date"), arguments.get("until_date")
    zone_name = arguments.get("timezone", default_timezone)
    if start is None and end is None:
        return QuerySpec(kind, name.strip(), None)
    if not all(isinstance(value, str) and value for value in (start, end, zone_name)):
        raise ValueError("both dates and a timezone are required")
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        zone = ZoneInfo(zone_name)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("invalid dates or timezone") from None
    if start != first.isoformat() or end != last.isoformat() or first >= last:
        raise ValueError("expected an increasing YYYY-MM-DD interval")
    try:
        dates = DateRange(_utc_midnight(first, zone), _utc_midnight(last, zone), zone.key)
    except OverflowError:
        raise ValueError("date interval is outside the supported timezone range") from None
    return QuerySpec(kind, name.strip(), dates)


def _utc_midnight(day, zone):
    local = datetime.combine(day, time.min)
    utc = local.replace(tzinfo=zone).astimezone(timezone.utc)
    if utc.astimezone(zone).replace(tzinfo=None) != local:
        raise ValueError("date boundary does not exist in the selected timezone")
    return utc
