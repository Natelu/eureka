"""Run the admitted /whoami check and enqueue a private evidence reply."""
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE
from eureka.tasks.leases import claim, finish_with_reply, profile_subject
from eureka.tools.gateway import SELF_PROFILE_TOOL, invoke


def process_profile_check(conn, tenant, installation, cipher, *, oauth=None):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command="self_profile", seconds=120)
    if lease is None:
        return None
    try:
        result = read_profile(conn, lease, cipher, oauth=oauth)
        with conn.transaction():
            principal = Principal(tenant, installation, profile_subject(conn, lease))
            status = result.check.status
            if status == "OK" and not cipher.credential_is_current(conn, principal, result.credential_ref):
                status = "CredentialRevoked"
            record_profile_check(conn, lease, status)
            finish_profile_reply(conn, lease, status)
    except PermissionError:
        # A replacement worker or disabled installation owns the next transition.
        return None
    return lease.task_id


def read_profile(conn, lease, cipher, *, oauth=None):
    return invoke(conn, lease, SELF_PROFILE_TOOL, {}, version=1,
                  admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher, oauth=oauth)


def record_profile_check(conn, lease, status):
    conn.execute("""
        INSERT INTO self_profile_checks (tenant_id, installation_id, task_id, result_code)
        VALUES (%s,%s,%s,%s)
    """, (*lease.key, status))


def profile_reply_template(status):
    if status == "OK":
        return "profile_ok_v1"
    if status in {"PermissionDenied", "CredentialRevoked"}:
        return "profile_denied_v1"
    return "profile_unavailable_v1"


def finish_profile_reply(conn, lease, status, *, unsupported_as_help=False):
    template = "help_v1" if status == "Unsupported" and unsupported_as_help else profile_reply_template(status)
    finish_with_reply(conn, lease, template=template, status="SUCCEEDED" if status == "OK" else "FAILED")
