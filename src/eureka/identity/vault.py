"""Encrypt delegated access tokens with a key supplied outside the database."""
import base64
import binascii
import hashlib
import hmac
import json
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from eureka.identity.authorization import Principal


class CredentialCipher:
    def __init__(self, encoded_key: str):
        try:
            key = base64.b64decode(encoded_key, validate=True)
        except (ValueError, binascii.Error):
            raise ValueError("invalid credential encryption key") from None
        if len(key) != 32:
            raise ValueError("expected a 256-bit credential encryption key")
        self._cipher = AESGCM(key)
        self._group_card_key = hmac.digest(key, b"eureka-group-card-key-v1", "sha256")
        self._onboarding_card_key = hmac.digest(key, b"eureka-onboarding-card-key-v1", "sha256")

    def onboarding_card_mac(self, message: bytes) -> str:
        return base64.urlsafe_b64encode(
            hmac.digest(self._onboarding_card_key, message, "sha256")[:24]
        ).decode("ascii").rstrip("=")

    def seal_calendar_reply(self, principal, task_id, message):
        return self._seal("calendar-read-reply", principal, task_id, message)

    def open_calendar_reply(self, principal, task_id, ciphertext):
        return self._open("calendar-read-reply", principal, task_id, ciphertext)

    def seal_todo_reply(self, principal, task_id, message):
        return self._seal("todo-read-reply", principal, task_id, message)

    def open_todo_reply(self, principal, task_id, ciphertext):
        return self._open("todo-read-reply", principal, task_id, ciphertext)

    def seal_contact_reply(self, principal, task_id, message, *, group_kind=None):
        purpose = "contact-read-reply" if group_kind is None else f"group-read-reply-{group_kind}"
        return self._seal(purpose, principal, task_id, message)

    def open_contact_reply(self, principal, task_id, ciphertext, *, group_kind=None):
        purpose = "contact-read-reply" if group_kind is None else f"group-read-reply-{group_kind}"
        return self._open(purpose, principal, task_id, ciphertext)

    def seal_mcp_state(self, principal: Principal, task_id, state: str) -> bytes:
        return self._seal("mcp-oauth-state", principal, task_id, state)

    def open_mcp_state(self, principal: Principal, task_id, ciphertext: bytes) -> str:
        return self._open("mcp-oauth-state", principal, task_id, ciphertext)

    def seal_mcp_verifier(self, principal: Principal, task_id, verifier: str) -> bytes:
        return self._seal("mcp-pkce-verifier", principal, task_id, verifier)

    def open_mcp_verifier(self, principal: Principal, task_id, ciphertext: bytes) -> str:
        return self._open("mcp-pkce-verifier", principal, task_id, ciphertext)

    def seal_mcp_token(self, principal: Principal, credential_ref, token: str, *, kind: str) -> bytes:
        if kind not in ("access", "refresh"):
            raise ValueError("invalid mcp token kind")
        return self._seal(f"mcp-{kind}-token", principal, credential_ref, token)

    def open_mcp_token(self, principal: Principal, credential_ref, ciphertext: bytes, *, kind: str) -> str:
        if kind not in ("access", "refresh"):
            raise ValueError("invalid mcp token kind")
        return self._open(f"mcp-{kind}-token", principal, credential_ref, ciphertext)

    def seal_document_query(self, principal, task_id, text, *, workspace):
        return self._seal(f"document-query:{workspace}", principal, task_id, text)

    def open_document_query(self, principal, task_id, ciphertext, *, workspace):
        return self._open(f"document-query:{workspace}", principal, task_id, ciphertext)

    def seal_document_context(self, principal, task_id, text, *, workspace):
        return self._seal(f"document-context:{workspace}", principal, task_id, text)

    def open_document_context(self, principal, task_id, ciphertext, *, workspace):
        return self._open(f"document-context:{workspace}", principal, task_id, ciphertext)

    def seal_goal_continuation(self, principal, child, text):
        return self._seal("goal-continuation", principal, child, text)

    def open_goal_continuation(self, principal, child, ciphertext):
        return self._open("goal-continuation", principal, child, ciphertext)

    def seal_goal(self, principal, goal_id, text):
        return self._seal("private-goal", principal, goal_id, text)

    def open_goal(self, principal, goal_id, ciphertext):
        return self._open("private-goal", principal, goal_id, ciphertext)

    def seal_meeting_clarification(self, principal, task_id, text):
        return self._seal("meeting-clarification", principal, task_id, text)

    def open_meeting_clarification(self, principal, task_id, ciphertext):
        return self._open("meeting-clarification", principal, task_id, ciphertext)

    def seal_document_payload(self, principal, task_id, text, *, workspace=None):
        purpose = f"document-reply:{workspace}" if workspace is not None else "document-query"
        return self._seal(purpose, principal, task_id, text)

    def open_document_payload(self, principal, task_id, ciphertext, *, workspace=None):
        purpose = f"document-reply:{workspace}" if workspace is not None else "document-query"
        return self._open(purpose, principal, task_id, ciphertext)

    def seal(self, principal: Principal, credential_ref, token: str) -> bytes:
        return self._seal("delegated-token", principal, credential_ref, token)

    def seal_refresh(self, principal: Principal, credential_ref, token: str) -> bytes:
        return self._seal("delegated-refresh-token", principal, credential_ref, token)

    def open_refresh(self, principal: Principal, credential_ref, ciphertext: bytes) -> str:
        return self._open("delegated-refresh-token", principal, credential_ref, ciphertext)

    def seal_state(self, principal: Principal, task_id, state: str) -> bytes:
        return self._seal("oauth-state", principal, task_id, state)

    def group_card_token(self, principal, task_id):
        digest = hmac.digest(self._group_card_key, _binding("group-card-click", principal, task_id), "sha256")
        return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")

    def question_card_token(self, principal, task_id, purpose):
        digest = hmac.digest(self._group_card_key, _binding(f"private-question-card:{purpose}", principal, task_id), "sha256")
        return base64.urlsafe_b64encode(digest[:16]).decode("ascii").rstrip("=")

    def seal_group_payload(self, principal, task_id, part, value):
        return self._seal(f"group-interaction-{part}", principal, task_id, value)

    def open_group_payload(self, principal, task_id, part, ciphertext):
        return self._open(f"group-interaction-{part}", principal, task_id, ciphertext)

    def seal_question(self, principal: Principal, task_id, question: str) -> bytes:
        return self._seal("model-question", principal, task_id, question)

    def seal_write_plan(self, principal: Principal, operation_id, plan: str) -> bytes:
        return self._seal("write-plan", principal, operation_id, plan)

    def open_write_plan(self, principal: Principal, operation_id, ciphertext: bytes) -> str:
        return self._open("write-plan", principal, operation_id, ciphertext)

    def seal_confirmation(self, task_command, principal: Principal, operation_id, message: str) -> bytes:
        return self._seal(f"{task_command.removesuffix('_write')}-confirmation", principal, operation_id, message)

    def open_confirmation(self, task_command, principal: Principal, operation_id, ciphertext: bytes) -> str:
        return self._open(f"{task_command.removesuffix('_write')}-confirmation", principal, operation_id, ciphertext)

    def seal_confirmation_card(self, principal: Principal, operation_id, context: str) -> bytes:
        return self._seal("confirmation-card", principal, operation_id, context)

    def open_confirmation_card(self, principal: Principal, operation_id, ciphertext: bytes) -> str:
        return self._open("confirmation-card", principal, operation_id, ciphertext)

    def seal_batch_payload(self, principal: Principal, batch_id, payload: str, *, part: str) -> bytes:
        if part not in ("items", "selected", "result"):
            raise ValueError("invalid batch payload part")
        return self._seal(f"batch-{part}", principal, batch_id, payload)

    def open_batch_payload(self, principal: Principal, batch_id, ciphertext: bytes, *, part: str) -> str:
        if part not in ("items", "selected", "result"):
            raise ValueError("invalid batch payload part")
        return self._open(f"batch-{part}", principal, batch_id, ciphertext)

    def seal_todo_request(self, principal: Principal, task_id, request: str) -> bytes:
        return self._seal("todo-request", principal, task_id, request)

    def open_todo_request(self, principal: Principal, task_id, ciphertext: bytes) -> str:
        return self._open("todo-request", principal, task_id, ciphertext)

    def seal_calendar_request(self, principal: Principal, task_id, request: str) -> bytes:
        return self._seal("calendar-request", principal, task_id, request)

    def open_calendar_request(self, principal: Principal, task_id, ciphertext: bytes) -> str:
        return self._open("calendar-request", principal, task_id, ciphertext)

    def open_question(self, principal: Principal, task_id, ciphertext: bytes) -> str:
        return self._open("model-question", principal, task_id, ciphertext)

    def seal_model_step(self, principal: Principal, task_id, step_no: int, value: str) -> bytes:
        return self._seal(f"agent-model-step:{step_no}", principal, task_id, value)

    def open_model_step(self, principal: Principal, task_id, step_no: int, ciphertext: bytes) -> str:
        return self._open(f"agent-model-step:{step_no}", principal, task_id, ciphertext)

    def seal_session_turn(self, principal, task_id, payload):
        return self._seal("session-turn-v1", principal, task_id, payload)

    def open_session_turn(self, principal, task_id, ciphertext):
        return self._open("session-turn-v1", principal, task_id, ciphertext)

    def seal_calendar_context(self, principal, task_id, payload):
        return self._seal("calendar-context", principal, task_id, payload)

    def open_calendar_context(self, principal, task_id, ciphertext):
        return self._open("calendar-context", principal, task_id, ciphertext)

    def seal_message_context(self, principal, task_id, payload):
        return self._seal("message-context", principal, task_id, payload)

    def open_message_context(self, principal, task_id, ciphertext):
        return self._open("message-context", principal, task_id, ciphertext)

    def seal_agent_observation(self, principal, task_id, step_no, value):
        return self._seal(f"agent-observation:{step_no}", principal, task_id, value)

    def open_agent_observation(self, principal, task_id, step_no, ciphertext):
        return self._open(f"agent-observation:{step_no}", principal, task_id, ciphertext)

    def take_question(self, conn, principal: Principal, task_id):
        """Reserve the only model dispatch before leaving database transaction scope."""
        row = conn.execute("""
            UPDATE eureka_secrets.model_questions SET dispatched_at=clock_timestamp()
            WHERE tenant_id=%s AND installation_id=%s AND task_id=%s AND expires_at>clock_timestamp()
              AND dispatched_at IS NULL RETURNING ciphertext
        """, (*principal.scope[:2], task_id)).fetchone()
        if row is None:
            return None
        return self.open_question(principal, task_id, row[0])

    def _seal(self, purpose, principal, reference, value):
        nonce = secrets.token_bytes(12)
        return nonce + self._cipher.encrypt(nonce, value.encode(), _binding(purpose, principal, reference))

    def _open(self, purpose, principal, reference, value):
        try:
            return self._cipher.decrypt(value[:12], value[12:], _binding(purpose, principal, reference)).decode()
        except (InvalidTag, ValueError):
            raise PermissionError("encrypted credential cannot be read") from None

    def read_pending_state(self, conn, principal: Principal, task_id, redirect_uri: str) -> str:
        row = conn.execute("""
            SELECT s.state_hash, q.sealed_state FROM oauth_states s
            JOIN eureka_secrets.oauth_reply_states q USING (state_hash)
            WHERE s.tenant_id=%s AND s.installation_id=%s AND s.actor_ref=%s
              AND s.task_id=%s AND s.redirect_hash=%s AND s.expires_at>clock_timestamp()
        """, (*principal.scope, task_id, hashlib.sha256(redirect_uri.encode()).digest())).fetchone()
        if row is None:
            raise PermissionError("authorization invitation is no longer valid")
        state = self._open("oauth-state", principal, task_id, row[1])
        if hashlib.sha256(state.encode()).digest() != row[0]:
            raise PermissionError("authorization invitation changed")
        return state

    def read_active(self, conn, principal: Principal) -> str:
        """Resolve a currently valid credential for this exact actor at point of use."""
        return self.active_credential(conn, principal)[1]

    def active_credential(self, conn, principal: Principal):
        with conn.transaction():
            row = conn.execute("""
                SELECT g.credential_ref, c.sealed_token FROM personal_grants g
                JOIN installations i USING (tenant_id, installation_id)
                JOIN eureka_secrets.delegated_tokens c USING (credential_ref)
                WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
                  AND i.active AND g.expires_at>clock_timestamp() AND g.idle_expires_at>clock_timestamp()
            """, principal.scope).fetchone()
            if row is None:
                raise PermissionError("delegated credential unavailable")
            ref, value = row
            return ref, self._open("delegated-token", principal, ref, value)

    def read_delegated_grant(self, conn, principal: Principal):
        """Read credentials within the active grant's idle window, including a refresh token if present."""
        with conn.transaction():
            row = conn.execute("""
                SELECT g.credential_ref, g.expires_at, c.sealed_token, c.sealed_refresh_token
                FROM personal_grants g
                JOIN installations i USING (tenant_id, installation_id)
                JOIN eureka_secrets.delegated_tokens c USING (credential_ref)
                WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND i.active
                  AND g.idle_expires_at>clock_timestamp()
            """, principal.scope).fetchone()
            if row is None:
                raise PermissionError("delegated credential unavailable")
            ref, expires_at, sealed_access, sealed_refresh = row
            access = self._open("delegated-token", principal, ref, sealed_access)
            refresh = (self.open_refresh(principal, ref, sealed_refresh)
                       if sealed_refresh is not None else None)
            return ref, expires_at, access, refresh

    def credential_is_current(self, conn, principal: Principal, credential_ref) -> bool:
        return conn.execute("""
            SELECT 1 FROM personal_grants g
            JOIN installations i USING (tenant_id, installation_id)
            JOIN eureka_secrets.delegated_tokens c USING (credential_ref)
            WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s AND g.credential_ref=%s
              AND i.active AND g.expires_at>clock_timestamp() AND g.idle_expires_at>clock_timestamp()
        """, (*principal.scope, credential_ref)).fetchone() is not None


def _binding(purpose, principal, reference):
    return json.dumps([f"eureka-{purpose}-v1", *principal.scope, str(reference)]).encode()
