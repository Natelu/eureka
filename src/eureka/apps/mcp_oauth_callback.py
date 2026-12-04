"""Browser return path for the task-bound DingTalk Todo MCP OAuth 2.1 flow."""
from uuid import uuid4

import psycopg
from fastapi import APIRouter, Request

from eureka.apps.oauth_callback import _response
from eureka.identity.mcp_authorization import (
    PROVIDER_TODO_MCP, complete_mcp_authorization, lookup_pending_mcp_state,
)
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.integrations.dingtalk.todo_mcp import TodoMcpSettings, exchange_todo_mcp_code


def todo_mcp_oauth_router(settings: TodoMcpSettings):
    router = APIRouter()

    @router.get(settings.callback_path, include_in_schema=False)
    def todo_mcp_callback(request: Request):
        params = request.query_params
        states = params.getlist("state")
        codes = params.getlist("code")
        rejected = "待办授权未完成，请返回钉钉后重试。"
        if len(states) != 1 or len(codes) != 1 or not 1 <= len(codes[0]) <= 2048 or "error" in params:
            return _response(rejected, 400)
        state, code = states[0], codes[0]
        try:
            with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
                principal, _, verifier = lookup_pending_mcp_state(
                    conn, settings.binding.tenant_id, settings.binding.installation_id,
                    provider=PROVIDER_TODO_MCP, state=state,
                    redirect_uri=settings.redirect_uri, cipher=settings.cipher,
                )
                if principal.actor != settings.actor:
                    return _response(rejected, 400)
                token = exchange_todo_mcp_code(settings, code, verifier)
                ref = uuid4()
                sealed_access = settings.cipher.seal_mcp_token(principal, ref, token.access_token, kind="access")
                sealed_refresh = (
                    settings.cipher.seal_mcp_token(principal, ref, token.refresh_token, kind="refresh")
                    if token.refresh_token is not None else None
                )
                complete_mcp_authorization(
                    conn, principal, provider=PROVIDER_TODO_MCP, state=state,
                    redirect_uri=settings.redirect_uri, credential_ref=ref, expires_at=token.expires_at,
                    sealed_access=sealed_access, sealed_refresh=sealed_refresh,
                )
        except PermissionError:
            return _response(rejected, 400)
        except AuthorizationUnavailable:
            return _response("钉钉待办授权服务暂时不可用，请返回钉钉后重新发起授权。", 503)
        except psycopg.Error:
            return _response("暂时无法保存待办授权，请返回钉钉后重新发起授权。", 503)
        return _response("待办授权已完成，请返回钉钉。", 200)

    return router
