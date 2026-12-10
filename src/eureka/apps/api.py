"""Eureka API process. Process-health and optional DingTalk OAuth callback."""
import os

import psycopg
from fastapi import FastAPI
from fastapi.responses import JSONResponse

from eureka.apps.card_callback import CardCallbackSettings, card_callback_router
from eureka.apps.mcp_oauth_callback import todo_mcp_oauth_router
from eureka.apps.oauth_callback import OAuthSettings, oauth_router
from eureka.identity.installations import is_active_installation
from eureka.integrations.dingtalk.todo_mcp import TodoMcpSettings

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False)
oauth_settings = OAuthSettings.from_env()
if oauth_settings is not None:
    app.include_router(oauth_router(oauth_settings))
todo_mcp_settings = TodoMcpSettings.from_env()
if todo_mcp_settings is not None:
    app.include_router(todo_mcp_oauth_router(todo_mcp_settings))
card_callback_settings = CardCallbackSettings.from_env()
if card_callback_settings is not None:
    group_cipher = group_private_members = None
    if os.getenv("EUREKA_GROUP_INTERACTION_ENABLED") == "1":
        from eureka.apps.bot import parse_private_members
        from eureka.identity.vault import CredentialCipher

        group_cipher = CredentialCipher(os.environ["EUREKA_MODEL_QUESTION_KEY"])
        group_private_members = parse_private_members(os.getenv("EUREKA_PRIVATE_MEMBERS"))
    app.include_router(card_callback_router(card_callback_settings, group_cipher=group_cipher,
                                           group_private_members=group_private_members))


@app.get("/health/live")
def live() -> dict[str, str]:
    return {"status": "live"}


@app.get("/health/ready")
def ready():
    if oauth_settings is not None:
        try:
            with psycopg.connect(oauth_settings.dsn, connect_timeout=3,
                                 options="-c statement_timeout=3000") as conn:
                binding = oauth_settings.binding
                if not is_active_installation(conn, binding.tenant_id, binding.installation_id):
                    return JSONResponse({"status": "unavailable"}, status_code=503)
                conn.execute("SELECT idle_expires_at FROM personal_grants LIMIT 0")
                conn.execute("SELECT sealed_token FROM eureka_secrets.delegated_tokens LIMIT 0")
                if todo_mcp_settings is not None:
                    conn.execute("SELECT sealed_access_token FROM eureka_secrets.mcp_tokens LIMIT 0")
                if card_callback_settings is not None:
                    conn.execute("SELECT sealed_context FROM eureka_secrets.confirmation_cards LIMIT 0")
        except psycopg.Error:
            return JSONResponse({"status": "unavailable"}, status_code=503)
    return {"status": "ready"}
