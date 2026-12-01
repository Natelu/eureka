"""Run the admitted self-profile check and enqueue a private evidence reply."""
from eureka.agent.planner import PlanningFailed
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.profile import SELF_PROFILE_SCOPE, ProfileCheck
from eureka.integrations.dingtalk.calendar import CalendarResult
from eureka.tasks.calendar_read_reply import stage_calendar_reply
from eureka.tasks.leases import claim, finish_with_reply, profile_subject
from eureka.tools.gateway import (
    CALENDAR_RANGE_TOOL,
    CALENDAR_TODAY_TOOL,
    SELF_PROFILE_TOOL,
    ReadResult,
    invoke,
    read_calendar_range,
    read_today_calendar,
)


def process_profile_check(conn, tenant, installation, cipher):
    return _process(conn, tenant, installation, cipher, command="self_profile")


def process_model_query(conn, tenant, installation, cipher, planner, question_cipher, *, oauth=None, calendar_actor=None):
    return _process(conn, tenant, installation, cipher, command="model_query",
                    planner=planner, question_cipher=question_cipher, oauth=oauth, calendar_actor=calendar_actor)


def _process(conn, tenant, installation, cipher, *, command, planner=None, question_cipher=None,
             oauth=None, calendar_actor=None):
    with conn.transaction():
        lease = claim(conn, tenant, installation, command=command, seconds=120)
    if lease is None:
        return None
    try:
        result = _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor)
        with conn.transaction():
            actor = profile_subject(conn, lease)
            if isinstance(result, tuple):
                calendar, credential_ref, date_range = result
                stage_calendar_reply(conn, lease, Principal(tenant, installation, actor),
                                     calendar, credential_ref, cipher, date_range=date_range)
                conn.execute("""
                    DELETE FROM eureka_secrets.model_questions
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                """, lease.key)
                return lease.task_id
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
            elif command == "model_query" and status == "Unsupported":
                finish_with_reply(conn, lease, template="help_v1", status="FAILED")
            else:
                finish_with_reply(conn, lease, template="profile_unavailable_v1", status="FAILED")
    except PermissionError:
        # A replacement worker or disabled installation owns the next transition.
        return None
    return lease.task_id


def _read(conn, lease, cipher, planner, question_cipher, oauth, calendar_actor):
    tool = SELF_PROFILE_TOOL
    if planner is not None:
        with conn.transaction():
            actor = profile_subject(conn, lease)
            principal = Principal(lease.tenant, lease.installation, actor)
            try:
                credential_ref, _ = cipher.active_credential(conn, principal)
            except PermissionError:
                return ReadResult(ProfileCheck("CredentialRevoked"))
            try:
                question = question_cipher.take_question(conn, principal, lease.task_id)
            except PermissionError:
                return ReadResult(ProfileCheck("InvalidArgument"))
        if question is None:
            return ReadResult(ProfileCheck("InvalidArgument"))
        try:
            calendar_enabled = oauth is not None and actor == calendar_actor
            proposal = (planner.plan_tool(question, calendar_enabled=True)
                        if calendar_enabled else planner.plan_tool(question))
            if proposal is None:
                return ReadResult(ProfileCheck("Unsupported"))
            if proposal.tool_id == CALENDAR_TODAY_TOOL:
                if not calendar_enabled:
                    return CalendarResult("denied"), credential_ref, None
                return read_today_calendar(conn, oauth, lease, pilot_actor=calendar_actor), credential_ref, None
            if proposal.tool_id == CALENDAR_RANGE_TOOL:
                date_range = (proposal.start_date, proposal.end_date)
                if not calendar_enabled:
                    return CalendarResult("denied"), credential_ref, date_range
                return (
                    read_calendar_range(conn, oauth, lease, proposal.start_date, proposal.end_date,
                                        pilot_actor=calendar_actor),
                    credential_ref, date_range,
                )
            tool = proposal.tool_id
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
        conn.execute("""
            DELETE FROM eureka_secrets.calendar_read_replies
            WHERE tenant_id=%s AND installation_id=%s AND expires_at<=clock_timestamp()
        """, (tenant, installation))
