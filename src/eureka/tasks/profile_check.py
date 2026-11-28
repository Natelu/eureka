"""Run the admitted self-profile check and enqueue a private evidence reply."""
from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.tasks.leases import claim, finish_with_reply, profile_subject
from eureka.tools.gateway import SELF_PROFILE_TOOL, ReadResult, invoke


def process_profile_check(conn, tenant, installation, cipher):
    return _process(conn, tenant, installation, cipher, command="self_profile")


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher):
    return _process(conn, tenant, installation, cipher, command="model_query",
                    planner=planner, question_cipher=question_cipher)


def _process(conn, tenant, installation, cipher, *, command, planner=None, question_cipher=None):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=command)
    if lease is None:
        return None
    try:
        result = _read(conn, lease, cipher, planner, question_cipher)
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
            if command == "model_query":
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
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


def _read(conn, lease, cipher, planner, question_cipher):
    tool = SELF_PROFILE_TOOL
    if planner is not None:
        with conn.transaction():
            actor = profile_subject(conn, lease)
            principal = Principal(lease.tenant, lease.installation, actor)
            try:
                cipher.active_credential(conn, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked"))
            try:
                question = question_cipher.take_question(conn, principal, lease.task_id)
            except PermissionError:
                return ReadResult(ProfileCheck("InvalidArgument"))
        if question is None:
            return ReadResult(ProfileCheck("InvalidArgument"))
        try:
            tool = planner.select_tool(question)
        except PlanningFailed:
            return ReadResult(ProfileCheck("Transient"))
    return invoke(conn, lease, tool, {}, version=1,
                  admitted_scopes={SELF_PROFILE_SCOPE}, cipher=cipher)


def discard_expired_questions(conn, tenant, installation):
    with conn.transaction():
        conn.execute("""
            DELETE FROM eureka_secrets.model_questions
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
