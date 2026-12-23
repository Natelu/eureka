"""Shared delegated identity dispatch and safe E-004 token renewal helpers."""
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import sys
from uuid import UUID

from psycopg.pq import TransactionStatus

from eureka.identity.authorization import Principal, refresh_personal_grant
from eureka.integrations.dingtalk.oauth import (
    AuthorizationRejected, AuthorizationUnavailable, refresh_user_token,
)
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck, check_self_profile
from eureka.tasks.leases import profile_subject

SELF_PROFILE_TOOL = "workplace.people.self_profile"


def gateway_dep(name: str, default):
    """Resolve a module attribute via eureka.tools.gateway when loaded (keeps monkeypatches compatible)."""
    mod = sys.modules.get("eureka.tools.gateway")
    return getattr(mod, name, default) if mod is not None else default


@dataclass(frozen=True)
class ReadResult:
    check: ProfileCheck
    credential_ref: UUID | None = field(default=None, repr=False)


def invoke(conn, lease, tool_id, arguments, *, version, admitted_scopes, cipher, oauth=None):
    if (tool_id != SELF_PROFILE_TOOL or type(version) is not int or version != 1
            or SELF_PROFILE_SCOPE not in admitted_scopes):
        return ReadResult(ProfileCheck("Unsupported"))
    if not isinstance(arguments, dict) or arguments:
        return ReadResult(ProfileCheck("InvalidArgument"))

    subject_fn = gateway_dep("profile_subject", profile_subject)
    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, subject_fn(conn, lease))
        if oauth is None:
            try:
                credential_ref, token = cipher.active_credential(conn, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked"))
    if oauth is not None:
        try:
            credential_ref, token = resolve_active_delegated_token(conn, oauth, principal)
        except PermissionError:
            return ReadResult(ProfileCheck("CredentialRevoked"))
        except AuthorizationUnavailable:
            return ReadResult(ProfileCheck("Transient"))
    return ReadResult(check_self_profile(token), credential_ref)


def resolve_active_delegated_token(conn, oauth, principal: Principal,
                                   *, expected_ref: UUID | None = None,
                                   refresh_window: timedelta = timedelta(minutes=5)) -> tuple[UUID, str]:
    """Return a valid E-004 delegated (credential_ref, access_token), refreshing safely if needed."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("delegated token resolution requires its own transactions")
    ref, expires_at, access_token, refresh_token = oauth.cipher.read_delegated_grant(conn, principal)
    if expected_ref is not None and ref != expected_ref:
        raise PermissionError("delegated credential was replaced")
    now = datetime.now(timezone.utc)
    if expires_at is not None and expires_at > now + refresh_window:
        return ref, access_token
    if refresh_token:
        try:
            refreshed = refresh_user_token(principal, oauth.client_id, oauth.client_secret, refresh_token)
            sealed_access = oauth.cipher.seal(principal, ref, refreshed.access_token)
            sealed_refresh = (
                oauth.cipher.seal_refresh(principal, ref, refreshed.refresh_token)
                if refreshed.refresh_token is not None else None
            )
            if not refresh_personal_grant(
                conn, principal, ref, refreshed.expires_at,
                sealed_token=sealed_access, sealed_refresh=sealed_refresh,
            ):
                raise PermissionError("delegated credential was revoked or replaced during refresh")
            return ref, refreshed.access_token
        except AuthorizationRejected:
            raise PermissionError("delegated credential refresh rejected") from None
        except AuthorizationUnavailable:
            if expires_at is not None and expires_at > now:
                return ref, access_token
            raise
    if expires_at is not None and expires_at > now:
        return ref, access_token
    raise PermissionError("delegated credential expired")
