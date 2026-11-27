"""Run the admitted self-profile check and enqueue a private evidence reply."""
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE
from eureka.tasks.leases import claim, finish_with_reply, profile_subject
from eureka.tools.gateway import SELF_PROFILE_TOOL, invoke


def process_profile_check(conn, tenant, installation, cipher):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command="self_profile")
    if lease is None:
        return None
    try:
        result = invoke(conn, lease, SELF_PROFILE_TOOL, {}, version=1,
                        admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)
        with conn.transaction():
            actor = profile_subject(conn, lease)
            status = result.check.status
            if status == "OK" and not cipher.credential_is_current(
                conn, Principal(tenant, installation, actor), result.credential_ref,
            ):
                status = "CredentialRevoked"
            conn.execute("""
                INSERT INTO self_profile_checks (tenant_id, installation_id, task_id, result_code)
                VALUES (%s,%s,%s,%s)
            """, (*lease.key, status))
            if status == "OK":
                finish_with_reply(conn, lease, template="profile_ok_v1")
            elif status in {"PermissionDenied", "CredentialRevoked"}:
                finish_with_reply(conn, lease, template="profile_denied_v1", status="FAILED")
            else:
                finish_with_reply(conn, lease, template="profile_unavailable_v1", status="FAILED")
    except PermissionError:
        # A replacement worker or disabled installation owns the next transition.
        return None
    return lease.task_id
