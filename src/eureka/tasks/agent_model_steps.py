"""Persist the dispatch and the validated tool selection under the task lease."""
from functools import partial
import json

from eureka.agent.budget import MAX_AGENT_STEPS, MIN_TOOL_DISPATCH_SECONDS
from eureka.agent.planner import MODEL_DISPATCH_RESERVE_SECONDS, PlanningFailed
from eureka.tasks.leases import profile_subject, remaining_agent_seconds
from eureka.tasks.request_cancellation import CheckpointPaused, park_at_checkpoint
from eureka.tools.document_tools import DOCUMENT_CONTENT_TOOL, DOCUMENT_SEARCH_TOOL

_WORKSPACE_TOOLS = {DOCUMENT_SEARCH_TOOL, DOCUMENT_CONTENT_TOOL}


class DelegationChanged(PermissionError):
    """The task lost the delegation that authorized model planning."""


def take_model_input(conn, lease, principal, cipher, credential_ref, *, document_workspace=None):
    """Claim the first model step or recover its input after a worker restart."""
    with conn.transaction():
        if principal.scope[:2] != lease.key[:2] or profile_subject(conn, lease) != principal.actor:
            raise PermissionError("model step requires the original requester")
        row = conn.execute("""
            SELECT q.ciphertext, s.result_ciphertext, s.step_no
            FROM eureka_secrets.model_questions q
            LEFT JOIN eureka_secrets.agent_model_steps s
                ON (q.tenant_id, q.installation_id, q.task_id) = (s.tenant_id, s.installation_id, s.task_id)
                AND s.step_no = 1
            WHERE (q.tenant_id, q.installation_id, q.task_id) = (%s,%s,%s)
              AND q.expires_at > clock_timestamp()
        """, lease.key).fetchone()
        if row is None:
            return None, None
        ciphertext, result, step_no = row
        if step_no is None:
            question = cipher.take_question(conn, principal, lease.task_id)
            if question is None:
                return None, None
            conn.execute("""
                INSERT INTO eureka_secrets.agent_model_steps
                    (tenant_id, installation_id, task_id, step_no) VALUES (%s,%s,%s,1)
            """, lease.key)
        else:
            if result is None:
                # The previous model request may already have been billed.
                return None, None
            question = cipher.open_question(principal, lease.task_id, ciphertext)
    return question, partial(checkpoint_model_selection, conn, lease, principal, cipher, credential_ref, 1, result,
                             document_workspace=document_workspace)


def take_followup(conn, lease, principal, cipher, credential_ref, *, model_dispatch=True, document_workspace=None,
                  observation_key=None):
    """Reserve the last dispatch; recover a completed decision without another model request."""
    with conn.transaction():
        if principal.scope[:2] != lease.key[:2] or profile_subject(conn, lease) != principal.actor:
            raise PermissionError("model step requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            raise DelegationChanged("model step requires the current delegation")
        row = conn.execute("""
            SELECT result_ciphertext FROM eureka_secrets.agent_model_steps
            WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,2)
        """, lease.key).fetchone()
        if row is None:
            inserted = conn.execute("""
                INSERT INTO eureka_secrets.agent_model_steps (tenant_id, installation_id, task_id, step_no)
                SELECT tenant_id, installation_id, task_id, %s FROM eureka_secrets.model_questions
                WHERE (tenant_id, installation_id, task_id) = (%s,%s,%s) AND expires_at > clock_timestamp()
                RETURNING step_no
            """, (MAX_AGENT_STEPS, *lease.key)).fetchone()
            if inserted is None:
                return None
            result = None
        else:
            result, = row
            if result is None:
                return None
    return partial(checkpoint_model_selection, conn, lease, principal, cipher, credential_ref, MAX_AGENT_STEPS, result,
                   model_dispatch=model_dispatch, document_workspace=document_workspace, observation_key=observation_key)


def has_dispatch_time(conn, lease, minimum_seconds):
    """Use the earlier of the current lease and the original request expiry."""
    return remaining_agent_seconds(conn, lease) >= minimum_seconds


def checkpoint_model_selection(conn, lease, principal, cipher, credential_ref, step_no, result, dispatch, parse,
                               *, document_workspace=None, model_dispatch=True, observation_key=None):
    if type(step_no) is not int or not 1 <= step_no <= MAX_AGENT_STEPS:
        raise PlanningFailed("agent step budget exceeded")
    with conn.transaction():
        if profile_subject(conn, lease) != principal.actor:
            raise PermissionError("model step requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            raise DelegationChanged("model step requires the current delegation")
        reserve = MODEL_DISPATCH_RESERVE_SECONDS if model_dispatch else MIN_TOOL_DISPATCH_SECONDS
        if result is None and not has_dispatch_time(conn, lease, reserve):
            raise PlanningFailed("insufficient task lease time for model dispatch")
    if result is not None:
        saved = cipher.open_model_step(principal, lease.task_id, step_no, result)
        envelope = json.loads(saved)
        if envelope.get("credential_ref") != str(credential_ref):
            raise DelegationChanged("model checkpoint requires its original delegation")
        if step_no > 1 and envelope.get("model_dispatch") is not model_dispatch:
            raise PlanningFailed("agent continuation mode changed")
        if envelope.get("observation_key") != observation_key:
            raise PlanningFailed("agent continuation evidence changed")
        proposal = parse(envelope["response"])
        if (proposal is not None and proposal.tool_id in _WORKSPACE_TOOLS
                and (not document_workspace or envelope.get("document_workspace") != document_workspace)):
            raise PlanningFailed("document checkpoint workspace changed")
        return proposal
    response = dispatch()
    proposal = parse(response)
    choice, = response["choices"]
    # Persist only the gateway arguments that passed the tool parser.
    calls = [
        {"type": call["type"], "function": {key: call["function"][key] for key in ("name", "arguments")}}
        for call in choice["message"].get("tool_calls", [])
    ]
    saved = {"choices": [{"finish_reason": choice["finish_reason"], "message": {"tool_calls": calls}}]}
    envelope = {"credential_ref": str(credential_ref), "response": saved, "model_dispatch": model_dispatch}
    if proposal is not None and proposal.tool_id in _WORKSPACE_TOOLS:
        envelope["document_workspace"] = document_workspace
    if observation_key is not None:
        envelope["observation_key"] = observation_key
    encrypted = cipher.seal_model_step(principal, lease.task_id, step_no, json.dumps(envelope))
    with conn.transaction():
        if profile_subject(conn, lease) != principal.actor:
            raise PermissionError("model step requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            raise DelegationChanged("model step requires the current delegation")
        updated = conn.execute("""
            UPDATE eureka_secrets.agent_model_steps SET result_ciphertext=%s
            WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,%s)
              AND result_ciphertext IS NULL
            RETURNING step_no
        """, (encrypted, *lease.key, step_no)).fetchone()
        if updated is None:
            raise PlanningFailed("model step no longer available")
        paused = park_at_checkpoint(conn, lease)
    if paused:
        raise CheckpointPaused
    return proposal


def checkpoint_observation(conn, lease, principal, cipher, credential_ref, step_no, call, *, encode, decode, failed):
    if type(step_no) is not int or not 1 <= step_no <= MAX_AGENT_STEPS:
        raise PlanningFailed("agent step budget exceeded")
    with conn.transaction():
        if profile_subject(conn, lease) != principal.actor:
            raise PermissionError("agent observation requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            return failed("denied")
        row = conn.execute("""
            SELECT observation_started, observation_ciphertext
            FROM eureka_secrets.agent_model_steps
            WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,%s)
              AND result_ciphertext IS NOT NULL
        """, (*lease.key, step_no)).fetchone()
        if row is None:
            return failed("unavailable")
        started, ciphertext = row
        if not started:
            if not has_dispatch_time(conn, lease, MIN_TOOL_DISPATCH_SECONDS):
                return failed("unavailable")
            conn.execute("""
                UPDATE eureka_secrets.agent_model_steps SET observation_started=true
                WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,%s)
            """, (*lease.key, step_no))
    if started:
        if ciphertext is None:
            # An interrupted read may have used the remaining provider budget.
            return failed("unavailable")
        saved = json.loads(cipher.open_agent_observation(principal, lease.task_id, step_no, ciphertext))
        if saved.pop("credential_ref") != str(credential_ref):
            return failed("denied")
        return decode(saved)
    outcome = call()
    observation = {**encode(outcome), "credential_ref": str(credential_ref)}
    ciphertext = cipher.seal_agent_observation(
        principal, lease.task_id, step_no, json.dumps(observation),
    )
    with conn.transaction():
        if profile_subject(conn, lease) != principal.actor:
            raise PermissionError("agent observation requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            return failed("denied")
        conn.execute("""
            UPDATE eureka_secrets.agent_model_steps SET observation_ciphertext=%s
            WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,%s)
        """, (ciphertext, *lease.key, step_no))
        paused = park_at_checkpoint(conn, lease)
    if paused:
        raise CheckpointPaused
    return outcome
