"""Browser return path for the task-bound DingTalk authorization flow."""
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from uuid import uuid4

import psycopg
from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse

from eureka.identity.authorization import complete_authorization
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable, redeem_callback

CALLBACK_PATH = "/callbacks/dingtalk/oauth"
CALLBACK_PATH_PATTERN = re.compile(r"^(?:/[a-z0-9][a-z0-9-]{0,31})?/callbacks/dingtalk/oauth$")


@dataclass(frozen=True)
class OAuthSettings:
    binding: StreamBinding
    redirect_uri: str = field(repr=False)
    client_id: str
    client_secret: str = field(repr=False)
    dsn: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)
    callback_path: str = CALLBACK_PATH

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_OAUTH_ENABLED") != "1":
            return None
        return cls(
            StreamBinding(os.environ["DINGTALK_TENANT_ID"], os.environ["DINGTALK_INSTALLATION_ID"],
                          os.environ["DINGTALK_ROBOT_CODE"]),
            os.environ["DINGTALK_OAUTH_REDIRECT_URI"], os.environ["DINGTALK_CLIENT_ID"],
            os.environ["DINGTALK_CLIENT_SECRET"], os.environ["DATABASE_URL"],
            CredentialCipher(os.environ["EUREKA_CREDENTIAL_KEY"]),
            os.getenv("EUREKA_OAUTH_CALLBACK_PATH") or CALLBACK_PATH,
        )

    def __post_init__(self):
        if not isinstance(self.callback_path, str) or not CALLBACK_PATH_PATTERN.fullmatch(self.callback_path):
            raise ValueError("invalid OAuth callback configuration")
        uri = urlsplit(self.redirect_uri)
        if (uri.scheme != "https" or not uri.hostname or uri.username is not None
                or uri.password is not None or uri.query or uri.fragment
                or uri.path != self.callback_path or any(char.isspace() for char in self.redirect_uri)):
            raise ValueError("invalid OAuth callback configuration")


def oauth_router(settings: OAuthSettings):
    router = APIRouter()

    @router.get(settings.callback_path, include_in_schema=False)
    def oauth_callback(request: Request):
        params = request.query_params
        states = params.getlist("state")
        codes = params.getlist("authCode")
        rejected = "授权未完成，请返回钉钉后重试。"
        if len(states) != 1 or len(codes) != 1 or not 1 <= len(codes[0]) <= 2048 or "error" in params:
            return _response(rejected, 400)
        state, code = states[0], codes[0]
        try:
            with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
                grant = redeem_callback(conn, settings.binding, settings.redirect_uri, state, code,
                                        settings.client_id, settings.client_secret)
                ref = uuid4()
                sealed_token = settings.cipher.seal(grant.principal, ref, grant.access_token)
                sealed_refresh = (
                    settings.cipher.seal_refresh(grant.principal, ref, grant.refresh_token)
                    if grant.refresh_token is not None else None
                )
                complete_authorization(conn, grant.principal, state, settings.redirect_uri, ref,
                                       grant.expires_at, sealed_token=sealed_token,
                                       sealed_refresh=sealed_refresh)
        except PermissionError:
            return _response(rejected, 400)
        except AuthorizationUnavailable:
            return _response("钉钉授权服务暂时不可用，请返回钉钉后重新发起授权。", 503)
        except psycopg.Error:
            return _response("暂时无法保存授权，请返回钉钉后重新发起授权。", 503)
        return _response("授权已完成，请返回钉钉。", 200)

    return router


def _response(message, status):
    return PlainTextResponse(message, status, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })
