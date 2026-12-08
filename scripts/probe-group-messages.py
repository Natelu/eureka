"""Run a desensitized C07 historical group message probe using an already-valid test employee grant."""
import argparse
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

import psycopg

from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource, GROUP_PAGE_BUDGET, MAX_GROUP_NAME
from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
from eureka.integrations.dingtalk.dws_messages import (
    DwsGroupMessagesMcpSource, MAX_MESSAGE_HISTORY_DAYS, MESSAGE_PAGE_BUDGET,
)
from eureka.workplace.entities import resolve_entities
from eureka.workplace.query import DateRange, parse_query
from eureka.workplace.retrieval import SearchRequest, SearchScope, retrieve

SHANGHAI = ZoneInfo("Asia/Shanghai")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("group", help="Approved test group name (must resolve uniquely)")
    parser.add_argument("--days", type=int, default=1, help="Number of days ending today (1..14)")
    parser.add_argument("--actor", help="Admitted test employee ID, required if multiple employees are configured")
    parser.add_argument(
        "--expect", choices=("ok", "no_match", "partial", "clarify_group", "group_not_found"),
        help="Optional expected outcome status for exit-code assertion",
    )
    args = parser.parse_args()
    keyword = args.group.strip()
    if not keyword.isprintable() or not 1 <= len(keyword) <= MAX_GROUP_NAME:
        parser.error("expected a valid group name")
    if not 1 <= args.days <= MAX_MESSAGE_HISTORY_DAYS:
        parser.error(f"--days must be between 1 and {MAX_MESSAGE_HISTORY_DAYS}")

    oauth = OAuthSettings.from_env()
    settings = DwsMcpSettings.from_env()
    if oauth is None or settings is None or not settings.group_messages_enabled:
        raise SystemExit("OAuth, DWS MCP, and C07 (EUREKA_DWS_MCP_GROUP_MESSAGES_ENABLED=1) must be enabled")
    if args.actor is None and len(settings.actors) != 1:
        parser.error("--actor is required for a multi-employee test runtime")
    actor = args.actor or next(iter(settings.actors))
    principal = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, actor)
    if not settings.allows_group_messages(principal):
        raise SystemExit("employee is not admitted for the C07 pilot")

    today = datetime.now(SHANGHAI).date()
    start_day = today - timedelta(days=args.days - 1)
    start_utc = datetime.combine(start_day, time.min, SHANGHAI).astimezone(timezone.utc)
    end_utc = datetime.combine(today + timedelta(days=1), time.min, SHANGHAI).astimezone(timezone.utc)
    dates = DateRange(start_utc, end_utc, SHANGHAI.key)

    with psycopg.connect(oauth.dsn, connect_timeout=5) as conn:
        try:
            ref, token = oauth.cipher.active_credential(conn, principal)
        except PermissionError:
            raise SystemExit("No currently usable personal grant for the test employee") from None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        group_source = DwsGroupMcpSource(principal, settings, token, current)
        group_res = resolve_entities(
            group_source, principal, parse_query({"kind": "group", "name": keyword}),
            page_budget=GROUP_PAGE_BUDGET,
        )
        if not current():
            raise SystemExit("The personal grant changed during group resolution")
        if group_res.status != "resolved" or len(group_res.candidates) != 1:
            mapped = {
                "no_match": "group_not_found",
                "clarify": "clarify_group",
            }.get(group_res.status, group_res.status)
            print(f"group_status={mapped} candidate_count={len(group_res.candidates)} message_count=0")
            return 0 if args.expect is None or mapped == args.expect else 1

        target = group_res.candidates[0]
        scope = SearchScope(principal.tenant, principal.installation, "message", target.ref)
        msg_source = DwsGroupMessagesMcpSource(principal, settings, target.ref, token, current)
        result = retrieve(msg_source, principal, SearchRequest(scope, dates), page_budget=MESSAGE_PAGE_BUDGET)
        if not current():
            raise SystemExit("The personal grant changed during message retrieval")

    print(
        f"group_messages_status={result.status} days={args.days} "
        f"message_count={len(result.items)} complete={result.status in ('ok', 'no_match')}"
    )
    return 0 if args.expect is None or result.status == args.expect else 1


if __name__ == "__main__":
    raise SystemExit(main())
