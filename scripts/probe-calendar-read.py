"""Report only the status of an approved employee's current-day calendar probe."""
import os
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg

from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import Principal
from eureka.tools.gateway import read_calendar_pilot
from eureka.workplace.query import DateRange


def main():
    oauth = OAuthSettings.from_env()
    actor = os.getenv("EUREKA_PROBE_ACTOR")
    if not actor:
        raise SystemExit("Set EUREKA_PROBE_ACTOR to the approved test subject")
    if oauth is None or os.getenv("EUREKA_CALENDAR_READ_ENABLED") != "1":
        raise SystemExit("Calendar read pilot is disabled")

    zone = ZoneInfo("Asia/Shanghai")
    today = datetime.now(zone).date()
    start = datetime.combine(today, time.min, zone).astimezone(timezone.utc)
    dates = DateRange(start, start + timedelta(days=1), zone.key)
    principal = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, actor)

    with psycopg.connect(oauth.dsn, connect_timeout=5, autocommit=True) as conn:
        try:
            oauth.cipher.active_credential(conn, principal)
        except PermissionError:
            raise SystemExit("Calendar read pilot requires a current employee grant") from None
        result = read_calendar_pilot(conn, oauth, principal, dates, pilot_actor=actor)
    print(result.status)
    return 0 if result.status in {"ok", "no_match"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
