"""Desensitized read-only probe for C05 organization contact search (OpenAPI + DWS Contact MCP)."""
import os
import sys

import psycopg
import requests

from eureka.apps.oauth_callback import OAuthSettings
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.dws_contacts import DwsContactMcpSource, resolve_contact_search
from eureka.integrations.dingtalk.dws_mcp import (
    DwsMcpClient, DwsMcpSettings, MCP_TOOL_SELF_PROFILE, SERVER_CONTACT,
)
from eureka.tools.gateway_delegated import resolve_active_delegated_token


def main():
    oauth = OAuthSettings.from_env()
    dws = DwsMcpSettings.from_env()
    if oauth is None or dws is None:
        raise SystemExit("OAuth and DWS MCP settings are required for the contact search probe")
    actor = os.getenv("EUREKA_PROBE_ACTOR")
    if not actor:
        raise SystemExit("Set EUREKA_PROBE_ACTOR to the approved test subject")
    principal = Principal(oauth.binding.tenant_id, oauth.binding.installation_id, actor)
    if not dws.allows(principal):
        raise SystemExit("Configured probe actor is not admitted for DWS MCP")

    with psycopg.connect(oauth.dsn, connect_timeout=5) as conn:
        try:
            ref, token = resolve_active_delegated_token(conn, oauth, principal)
        except Exception as exc:
            raise SystemExit(f"Could not resolve active delegated token: {type(exc).__name__}") from None

        client = DwsMcpClient(dws)
        admission = client.check_cli_admission(token)
        print(f"cli_admission={admission}")
        if admission != "allowed":
            return 1

        # Resolve requester's own display name in memory without printing any PII.
        st, payloads = client.call_tool(SERVER_CONTACT, MCP_TOOL_SELF_PROFILE, {}, token, request_id=1)
        own_name = None
        if st == "ok" and payloads:
            for payload in payloads:
                rows = payload.get("result")
                if isinstance(rows, list):
                    for row in rows:
                        model = row.get("orgEmployeeModel") if isinstance(row, dict) else None
                        if isinstance(model, dict) and model.get("corpId") == principal.tenant:
                            raw = model.get("orgUserName") or model.get("name")
                            if isinstance(raw, str) and raw.strip():
                                own_name = raw.strip()
                                break
        query = os.getenv("EUREKA_PROBE_CONTACT_QUERY") or own_name
        if not query:
            raise SystemExit("Could not determine contact query name")

        # 1. Verify OpenAPI SearchUser delegated status (desensitized).
        openapi = requests.post(
            "https://api.dingtalk.com/v1.0/contact/users/search",
            headers={"x-acs-dingtalk-access-token": token, "Content-Type": "application/json"},
            json={"queryWord": query, "offset": 0, "size": 5},
            timeout=(3, 10), allow_redirects=False,
        )
        openapi_code = None
        try:
            body = openapi.json()
            if isinstance(body, dict):
                openapi_code = body.get("code")
        except ValueError:
            pass
        print(f"openapi_search_http={openapi.status_code} openapi_code={openapi_code}")

        # 2. Verify DWS Contact MCP search + batch detail + EntitySource disambiguation.
        def current():
            with conn.transaction():
                return oauth.cipher.credential_is_current(conn, principal, ref)

        source = DwsContactMcpSource(principal, dws, token, current, ref)
        res = resolve_contact_search(source, principal, query)
        print(
            f"dws_contact_status={res.status} candidate_count={len(res.candidates)} "
            f"has_hint={any(bool(c.hint) for c in res.candidates)}"
        )

        # 3. Verify synthetic non-matching query returns clean no_match.
        empty_source = DwsContactMcpSource(principal, dws, token, current, ref)
        empty_res = resolve_contact_search(empty_source, principal, "eureka_nonexistent_zzz_9999")
        print(f"dws_contact_empty_status={empty_res.status} empty_count={len(empty_res.candidates)}")

    return 0 if res.status in {"resolved", "clarify", "partial"} and empty_res.status == "no_match" else 1


if __name__ == "__main__":
    raise SystemExit(main())
