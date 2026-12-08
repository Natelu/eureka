"""Run a desensitized C06 probe using an already-valid test employee grant."""
import argparse

import psycopg

from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_groups import DwsGroupMcpSource, GROUP_PAGE_BUDGET, MAX_GROUP_NAME
from eureka.integrations.dingtalk.dws_mcp import DwsMcpSettings
from eureka.workplace.entities import resolve_entities
from eureka.workplace.query import parse_query


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("keyword", help="Approved synthetic test group name or nonmatching keyword")
    parser.add_argument("--actor", help="Admitted test employee ID, required if multiple employees are configured")
    parser.add_argument("--expect", choices=("resolved", "clarify", "no_match", "partial"), required=True)
    args = parser.parse_args()
    keyword = args.keyword.strip()
    if not keyword.isprintable() or not 1 <= len(keyword) <= MAX_GROUP_NAME:
        parser.error("expected a valid group name")

    oauth = OAuthSettings.from_env()
    settings = DwsMcpSettings.from_env()
    if oauth is None or settings is None or not settings.group_search_enabled:
        raise SystemExit("OAuth, DWS MCP, and C06 must be enabled in the test runtime")
    if args.actor is None and len(settings.actors) != 1:
        parser.error("--actor is required for a multi-employee test runtime")
    actor = args.actor or next(iter(settings.actors))
    principal = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, actor)
    if not settings.allows_group_search(principal):
        raise SystemExit("employee is not admitted for the C06 pilot")

    with psycopg.connect(oauth.dsn, connect_timeout=5) as conn:
        try:
            ref, token = oauth.cipher.active_credential(conn, principal)
        except PermissionError:
            raise SystemExit("No currently usable personal grant for the test employee") from None

        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        source = DwsGroupMcpSource(principal, settings, token, current)
        query = parse_query({"kind": "group", "name": keyword})
        result = resolve_entities(source, principal, query, page_budget=GROUP_PAGE_BUDGET)
        if not current():
            raise SystemExit("The personal grant changed during the probe")
    print(f"group_search_status={result.status} candidate_count={len(result.candidates)}")
    return 0 if result.status == args.expect else 1


if __name__ == "__main__":
    raise SystemExit(main())
