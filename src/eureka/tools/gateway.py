"""Static delegated tool dispatch with trusted task routing."""
from dataclasses import dataclass, field
from uuid import UUID

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck, check_self_profile
from eureka.tasks.leases import profile_subject

SELF_PROFILE_TOOL = "workplace.people.self_profile"


@dataclass(frozen=True)
class ReadResult:
    check: ProfileCheck
    credential_ref: UUID | None = field(default=None, repr=False)


def invoke(conn, lease, tool_id, arguments, *, version, admitted_scopes, cipher):
    if (tool_id != SELF_PROFILE_TOOL or type(version) is not int or version != 1
            or SELF_PROFILE_SCOPE not in admitted_scopes):
        return ReadResult(ProfileCheck("Unsupported"))
    if not isinstance(arguments, dict) or arguments:
        return ReadResult(ProfileCheck("InvalidArgument"))

    with conn.transaction():
        principal = Principal(lease.tenant, lease.installation, profile_subject(conn, lease))
        try:
            credential_ref, token = cipher.active_credential(conn, principal)
        except PermissionError:
            return ReadResult(ProfileCheck("CredentialRevoked"))
    return ReadResult(check_self_profile(token), credential_ref)
