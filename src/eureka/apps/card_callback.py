"""Authenticated DingTalk interactive card button callback for write confirmations."""
import json
import logging
import os
import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit
from time import monotonic

import psycopg
from fastapi import APIRouter, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from starlette.background import BackgroundTask

from eureka.apps.oauth_callback import CALLBACK_PATH as OAUTH_CALLBACK_PATH
from eureka.identity.vault import CredentialCipher
from eureka.integrations.dingtalk.inbound import StreamBinding
from eureka.integrations.dingtalk.reply import RobotReplies
from eureka.tasks.confirmation_card import (
    build_resolved_card, handle_card_click, parse_dingtalk_card_callback,
)

from eureka.tasks.group_interaction import accept_group_card, group_continue_feedback, parse_group_click
from eureka.tasks.onboarding_cards import (
    ACTION_START_AUTHORIZE, build_welcome_auth_sent_card, handle_onboarding_click, parse_onboarding_click,
)

logger = logging.getLogger(__name__)

CARD_CALLBACK_PATH = "/callbacks/dingtalk/card"
CARD_CALLBACK_PATH_PATTERN = re.compile(r"^(?:/[a-z0-9][a-z0-9-]{0,31})?/callbacks/dingtalk/card$")
MAX_CALLBACK_BODY_BYTES = 16384


def derive_card_callback_url(oauth_redirect_uri: str) -> str:
    uri = urlsplit(oauth_redirect_uri)
    if not uri.path.endswith(OAUTH_CALLBACK_PATH):
        raise ValueError("cannot derive card callback URL from OAuth redirect URI")
    prefix = uri.path[: -len(OAUTH_CALLBACK_PATH)]
    return f"{uri.scheme}://{uri.netloc}{prefix}{CARD_CALLBACK_PATH}"


@dataclass(frozen=True)
class CardCallbackSettings:
    binding: StreamBinding
    callback_url: str = field(repr=False)
    callback_path: str
    client_id: str
    client_secret: str = field(repr=False)
    dsn: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_CARD_CALLBACK_ENABLED") != "1" or os.getenv("EUREKA_OAUTH_ENABLED") != "1":
            return None
        callback_url = os.getenv("EUREKA_CARD_CALLBACK_URL")
        if not callback_url:
            callback_url = derive_card_callback_url(os.environ["DINGTALK_OAUTH_REDIRECT_URI"])
        uri = urlsplit(callback_url)
        return cls(
            binding=StreamBinding(
                os.environ["DINGTALK_TENANT_ID"],
                os.environ["DINGTALK_INSTALLATION_ID"],
                os.environ["DINGTALK_ROBOT_CODE"],
            ),
            callback_url=callback_url,
            callback_path=uri.path,
            client_id=os.environ["DINGTALK_CLIENT_ID"],
            client_secret=os.environ["DINGTALK_CLIENT_SECRET"],
            dsn=os.environ["DATABASE_URL"],
            cipher=CredentialCipher(os.environ["EUREKA_CREDENTIAL_KEY"]),
        )

    def __post_init__(self):
        if not isinstance(self.callback_path, str) or not CARD_CALLBACK_PATH_PATTERN.fullmatch(self.callback_path):
            raise ValueError("invalid card callback path")
        uri = urlsplit(self.callback_url)
        if (uri.scheme != "https" or not uri.hostname or uri.username is not None
                or uri.password is not None or uri.query or uri.fragment
                or uri.path != self.callback_path or any(char.isspace() for char in self.callback_url)):
            raise ValueError("invalid card callback URL")


def _json_response(body: dict, status_code: int) -> JSONResponse:
    return JSONResponse(body, status_code=status_code, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })


def _safe_payload_shape(payload) -> str:
    if not isinstance(payload, dict):
        return type(payload).__name__
    top_keys = sorted(str(k) for k in payload.keys())
    content = payload.get("content") if "content" in payload else payload.get("value")
    content_keys = []
    if isinstance(content, str):
        try:
            parsed = json.loads(content)
            if isinstance(parsed, dict):
                content_keys = sorted(str(k) for k in parsed.keys())
        except ValueError:
            content_keys = ["<non-json-str>"]
    elif isinstance(content, dict):
        content_keys = sorted(str(k) for k in content.keys())
    return f"top={top_keys} content={content_keys}"


def _refresh_resolved_card(conn, updater, outcome):
    updated = recalled = False
    # Duplicate confirmations acknowledge without competing with terminal delivery.
    if outcome.status.startswith("already_") and outcome.status not in {"already_cancelled", "already_expired"}:
        return updated, recalled
    # Use the same card-row lock as terminal delivery; never overwrite terminal state.
    with conn.transaction():
        refresh = conn.execute("""
            SELECT EXISTS (
                SELECT 1 FROM personal_grants g
                JOIN eureka_secrets.delegated_tokens d USING (credential_ref)
                WHERE (g.tenant_id,g.installation_id,g.actor_ref,g.credential_ref)
                    = (w.tenant_id,w.installation_id,w.actor_ref,w.credential_ref)
                  AND g.expires_at>clock_timestamp()
            ), (
                SELECT o.process_query_key FROM reply_outbox o
                WHERE (o.tenant_id,o.installation_id,o.task_id)
                    = (w.tenant_id,w.installation_id,w.task_id)
                  AND o.template IN ('calendar_confirmation_v1', 'todo_confirmation_v1')
                  AND o.process_query_key IS NOT NULL
                LIMIT 1
            ) FROM eureka_secrets.confirmation_cards c
            JOIN write_operations w USING (operation_id)
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            WHERE c.operation_id=%s AND t.status NOT IN ('SUCCEEDED', 'FAILED', 'UNKNOWN')
            FOR UPDATE OF c
        """, (outcome.operation_id,)).fetchone()
        recalled = False
        if (outcome.status == "rescheduled" and refresh is not None and refresh[1]
                and callable(getattr(updater, "recall_private_messages", None))):
            recalled = bool(updater.recall_private_messages([refresh[1]]))
        if recalled:
            updated = True
        else:
            updated = refresh is not None and updater.update_confirmation_card(
                card_biz_id=str(outcome.operation_id),
                card_data=build_resolved_card(
                    outcome.spec, include_details=refresh[0],
                    header_title={
                        "confirmed": "已确认，正在执行",
                        "cancelled": "已取消操作",
                        "already_cancelled": "已取消操作",
                        "expired": "确认已过期",
                        "already_expired": "确认已过期",
                        "rescheduled": "正在调整时间",
                        "grant_revoked": "授权已失效",
                    }.get(outcome.status, "操作状态"),
                    status_label=(outcome.status_label if refresh[0]
                                  else "个人授权已失效，请在钉钉核对操作状态。"),
                ),
            ) == "ACCEPTED"
    return updated, recalled


def _refresh_confirmed_card(settings, updater, outcome):
    """Best-effort processing card, after HTTP acknowledgement.

    The confirmed write is already committed. Its terminal reply is durable in
    the existing worker/outbox path even if this refresh is interrupted.
    """
    start = monotonic()
    try:
        with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
            updated, _ = _refresh_resolved_card(conn, updater, outcome)
        logger.info("confirmation card refresh outcome=%s elapsed_ms=%d",
                    "accepted" if updated else "skipped_or_unconfirmed",
                    int((monotonic() - start) * 1000))
    except Exception as exc:
        # Never turn a committed click into a failed HTTP response.
        logger.warning("confirmation card refresh failed type=%s elapsed_ms=%d",
                       type(exc).__name__, int((monotonic() - start) * 1000))


def card_callback_router(settings: CardCallbackSettings, *, card_updater=None,
                         group_cipher=None, model_cipher=None):
    router = APIRouter()
    updater = card_updater or RobotReplies(
        settings.client_id, settings.client_secret, settings.binding.robot_code,
    )

    async def _handle(request: Request, token: str | None):
        if not token:
            tokens = request.query_params.getlist("token")
            token = tokens[0] if len(tokens) == 1 and tokens[0] else None
        if not token:
            logger.warning("card callback outcome=rejected reason=missing_token")
            return _json_response({"error": "forbidden"}, 403)
        raw = await request.body()
        if not raw or len(raw) > MAX_CALLBACK_BODY_BYTES:
            logger.warning("card callback outcome=invalid reason=body_size bytes=%d", len(raw))
            return _json_response({"error": "bad_request"}, 400)
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            logger.warning("card callback outcome=invalid reason=json_decode")
            return _json_response({"error": "bad_request"}, 400)
        try:
            group_click = parse_group_click(payload) if group_cipher is not None else None
        except ValueError:
            return _json_response({"error": "bad_request"}, 400)
        if group_click is not None:
            source_id, actor = group_click
            if payload.get("corpId") not in (None, settings.binding.tenant_id):
                return _json_response({"error": "forbidden"}, 403)
            try:
                with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
                    status = accept_group_card(conn, settings.binding, source_id, actor, token, group_cipher)
            except PermissionError:
                return _json_response({"error": "forbidden"}, 403)
            except psycopg.Error:
                return _json_response({"error": "unavailable"}, 503)
            updated = updater.update_confirmation_card(
                card_biz_id=str(source_id),
                card_data=group_continue_feedback(status, source_id),
            ) == "ACCEPTED"
            logger.info("group card callback outcome=%s card_updated=%s", status, updated)
            return _json_response({"status": status}, 200)
        try:
            onboarding_click = parse_onboarding_click(payload)
        except ValueError as exc:
            logger.warning("card callback outcome=invalid reason=%s shape=%s", exc, _safe_payload_shape(payload))
            return _json_response({"error": "bad_request"}, 400)
        if onboarding_click is not None:
            try:
                with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
                    status = handle_onboarding_click(
                        conn, settings.binding, token, onboarding_click, settings.cipher,
                        model_cipher=model_cipher or group_cipher,
                    )
            except PermissionError as exc:
                logger.warning("onboarding card callback outcome=rejected reason=%s shape=%s",
                               exc, _safe_payload_shape(payload))
                return _json_response({"error": "forbidden"}, 403)
            except ValueError as exc:
                logger.warning("onboarding card callback outcome=invalid reason=%s shape=%s",
                               exc, _safe_payload_shape(payload))
                return _json_response({"error": "bad_request"}, 400)
            except psycopg.Error:
                logger.warning("onboarding card callback outcome=db_unavailable")
                return _json_response({"error": "unavailable"}, 503)
            updated = False
            if onboarding_click.action == ACTION_START_AUTHORIZE:
                updated = updater.update_confirmation_card(
                    card_biz_id=str(onboarding_click.card_biz_id),
                    card_data=build_welcome_auth_sent_card(),
                ) == "ACCEPTED"
            logger.warning("onboarding card callback action=%s outcome=%s card_updated=%s",
                           onboarding_click.action, status, updated)
            return _json_response({"status": status}, 200)
        try:
            parsed = parse_dingtalk_card_callback(payload)
        except ValueError as exc:
            logger.warning("card callback outcome=invalid reason=%s shape=%s", exc, _safe_payload_shape(payload))
            return _json_response({"error": "bad_request"}, 400)
        start = monotonic()

        def process_click():
            with psycopg.connect(settings.dsn, connect_timeout=5) as conn:
                outcome = handle_card_click(
                    conn, settings.binding, token, parsed, settings.cipher,
                    model_cipher=model_cipher or group_cipher,
                )
                if outcome.status == "confirmed":
                    # Acknowledge the durable confirmation before the remote card PUT.
                    return outcome, False, False
                updated, recalled = _refresh_resolved_card(conn, updater, outcome)
                return outcome, updated, recalled

        try:
            outcome, updated, recalled = await run_in_threadpool(process_click)
        except PermissionError:
            logger.warning("card callback outcome=rejected shape=%s", _safe_payload_shape(payload))
            return _json_response({"error": "forbidden"}, 403)
        except psycopg.Error:
            logger.warning("card callback outcome=db_unavailable")
            return _json_response({"error": "unavailable"}, 503)

        response = _json_response({"status": outcome.status}, 200)
        ack_ms = int((monotonic() - start) * 1000)
        if outcome.status == "confirmed":
            response.background = BackgroundTask(_refresh_confirmed_card, settings, updater, outcome)
            logger.warning("card callback outcome=confirmed card_updated=pending ack_ms=%d", ack_ms)
        else:
            logger.warning("card callback outcome=%s card_updated=%s recalled=%s ack_ms=%d",
                           outcome.status, updated, recalled, ack_ms)
        return response

    @router.post(settings.callback_path, include_in_schema=False)
    async def card_callback_query(request: Request):
        return await _handle(request, None)

    @router.post(settings.callback_path + "/{token}", include_in_schema=False)
    async def card_callback_path(token: str, request: Request):
        return await _handle(request, token)

    return router
