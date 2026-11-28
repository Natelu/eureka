"""Static delegated tool dispatch with trusted task routing."""
from dataclasses import dataclass, field
from uuid import UUID

from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.calendar_binding import resolve_own_calendar
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck, check_self_profile
from eureka.tasks.calendar_jobs import process_calendar_write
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


def run_calendar_pilot(conn, oauth, pilot):
    """Run only the fixed calendar workflow with the configured installation and employee."""
    tenant, installation = oauth.binding.tenant_id, oauth.binding.installation_id

    def resolve(principal, _plan):
        return resolve_own_calendar(conn, principal, oauth.cipher, oauth.client_id, oauth.client_secret,
                                    admitted=principal == Principal(tenant, installation, pilot.actor))

    return process_calendar_write(conn, tenant, installation, pilot.cipher, resolve, pilot_actor=pilot.actor)
