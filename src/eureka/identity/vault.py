"""Encrypt delegated access tokens with a key supplied outside the database."""
import base64
import binascii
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

    def seal(self, principal: Principal, credential_ref, token: str) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._cipher.encrypt(nonce, token.encode(), _binding(principal, credential_ref))

    def read_active(self, conn, principal: Principal) -> str:
        """Resolve a currently valid credential for this exact actor at point of use."""
        with conn.transaction():
            row = conn.execute("""
                SELECT g.credential_ref, c.sealed_token FROM personal_grants g
                JOIN installations i USING (tenant_id, installation_id)
                JOIN eureka_secrets.delegated_tokens c USING (credential_ref)
                WHERE tenant_id=%s AND installation_id=%s AND actor_ref=%s
                  AND i.active AND g.expires_at>clock_timestamp()
            """, principal.scope).fetchone()
            if row is None:
                raise PermissionError("delegated credential unavailable")
            ref, value = row
            try:
                return self._cipher.decrypt(value[:12], value[12:], _binding(principal, ref)).decode()
            except (InvalidTag, ValueError):
                raise PermissionError("delegated credential cannot be decrypted") from None


def _binding(principal, credential_ref):
    return json.dumps(["eureka-delegated-token-v1", *principal.scope, str(credential_ref)]).encode()
