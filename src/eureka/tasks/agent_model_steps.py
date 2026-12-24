"""Persist the dispatch and the validated tool selection under the task lease."""
from functools import partial
import json
import logging

from eureka.agent.budget import (
    MAX_AGENT_STEPS, MAX_COMPOSED_INPUT_TOKENS, MAX_EVIDENCE_COMPARISON_STEP, MIN_TOOL_DISPATCH_SECONDS,
    model_usage_count,
)
from eureka.agent.planner import MODEL_DISPATCH_RESERVE_SECONDS, PlanningFailed
from eureka.agent.telemetry import agent_step_log_context, log_fields
from eureka.ops import detail
from eureka.tasks.leases import profile_subject, remaining_agent_seconds
from eureka.tasks.context_usage import persist_context_usage
from eureka.tasks.request_cancellation import CheckpointPaused, park_at_checkpoint

logger = logging.getLogger(__name__)


class DelegationChanged(PermissionError):
    """The task lost the delegation that authorized model planning."""


def _check_step(step_no, step_limit):
    if (type(step_limit) is not int or not 1 <= step_limit <= MAX_EVIDENCE_COMPARISON_STEP
            or type(step_no) is not int or not 1 <= step_no <= step_limit):
        raise PlanningFailed("agent step budget exceeded")


def take_model_input(conn, lease, principal, cipher, credential_ref):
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
    return question, partial(checkpoint_model_selection, conn, lease, principal, cipher, credential_ref, 1, result)


def take_followup(conn, lease, principal, cipher, credential_ref, *, model_dispatch=True,
                  observation_key=None, step_no=2, step_limit=MAX_AGENT_STEPS,
                  enforce_token_budget: bool | None = None):
    """Reserve a continuation or recover it without repeating the model call."""
    _check_step(step_no, step_limit)
    if step_no == 1:
        raise PlanningFailed("agent continuation requires a prior step")
    with conn.transaction():
        if principal.scope[:2] != lease.key[:2] or profile_subject(conn, lease) != principal.actor:
            raise PermissionError("model step requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            raise DelegationChanged("model step requires the current delegation")
        row = conn.execute("""
            SELECT result_ciphertext FROM eureka_secrets.agent_model_steps
            WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,%s)
        """, (*lease.key, step_no)).fetchone()
        if row is None:
            inserted = conn.execute("""
                INSERT INTO eureka_secrets.agent_model_steps (tenant_id, installation_id, task_id, step_no)
                SELECT tenant_id, installation_id, task_id, %s FROM eureka_secrets.model_questions
                WHERE (tenant_id, installation_id, task_id) = (%s,%s,%s) AND expires_at > clock_timestamp()
                  AND EXISTS (
                    SELECT 1 FROM eureka_secrets.agent_model_steps
                    WHERE (tenant_id, installation_id, task_id, step_no) = (%s,%s,%s,%s)
                      AND result_ciphertext IS NOT NULL
                  )
                RETURNING step_no
            """, (step_no, *lease.key, *lease.key, step_no - 1)).fetchone()
            if inserted is None:
                return None
            result = None
        else:
            result, = row
            if result is None:
                return None
    return partial(checkpoint_model_selection, conn, lease, principal, cipher, credential_ref, step_no, result,
                   model_dispatch=model_dispatch, observation_key=observation_key,
                   step_limit=step_limit, enforce_token_budget=enforce_token_budget)


def has_dispatch_time(conn, lease, minimum_seconds):
    """Use the earlier of the current lease and the original request expiry."""
    return remaining_agent_seconds(conn, lease) >= minimum_seconds


def _remaining_input_tokens(conn, lease, principal, cipher, credential_ref, step_no):
    available = MAX_COMPOSED_INPUT_TOKENS
    prior = conn.execute("""
        SELECT step_no, result_ciphertext FROM eureka_secrets.agent_model_steps
        WHERE (tenant_id, installation_id, task_id) = (%s,%s,%s) AND step_no < %s ORDER BY step_no
    """, (*lease.key, step_no)).fetchall()
    if [number for number, _ in prior] != list(range(1, step_no)):
        return None
    for number, encrypted in prior:
        if encrypted is None:
            return None
        envelope = json.loads(cipher.open_model_step(principal, lease.task_id, number, encrypted))
        if envelope.get("credential_ref") != str(credential_ref):
            raise DelegationChanged("model budget requires the original delegation")
        used = envelope.get("prompt_tokens")
        if type(used) is not int or used < 0:
            return None
        available -= used
    return available


def _log_input_budget(step_no, outcome):
    logger.info("agent_input_budget", extra=log_fields(
        "agent_input_budget", step_id=step_no, outcome=outcome,
    ))


def checkpoint_model_selection(conn, lease, principal, cipher, credential_ref, step_no, result, dispatch, parse,
                               *, model_dispatch=True, observation_key=None,
                               fixed_action=None, step_limit=MAX_AGENT_STEPS,
                               enforce_token_budget: bool | None = None):
    _check_step(step_no, step_limit)
    remaining_tokens = None
    enforce_input_budget = (
        (step_limit > MAX_AGENT_STEPS if enforce_token_budget is None else enforce_token_budget)
        and model_dispatch and fixed_action is None
    )
    with conn.transaction():
        if profile_subject(conn, lease) != principal.actor:
            raise PermissionError("model step requires the original requester")
        if not cipher.credential_is_current(conn, principal, credential_ref):
            raise DelegationChanged("model step requires the current delegation")
        reserve = MODEL_DISPATCH_RESERVE_SECONDS if model_dispatch and fixed_action is None else MIN_TOOL_DISPATCH_SECONDS
        if result is None and not has_dispatch_time(conn, lease, reserve):
            raise PlanningFailed("insufficient task lease time for model dispatch")
        if result is None and enforce_input_budget:
            remaining_tokens = _remaining_input_tokens(conn, lease, principal, cipher, credential_ref, step_no)
            if remaining_tokens is None or remaining_tokens <= 0:
                _log_input_budget(step_no, "unobserved" if remaining_tokens is None else "exhausted")
                raise PlanningFailed("composed input token budget unavailable or exhausted")
    if result is not None:
        saved = cipher.open_model_step(principal, lease.task_id, step_no, result)
        envelope = json.loads(saved)
        if envelope.get("credential_ref") != str(credential_ref):
            raise DelegationChanged("model checkpoint requires its original delegation")
        if step_no > 1 and envelope.get("model_dispatch") is not model_dispatch:
            raise PlanningFailed("agent continuation mode changed")
        if envelope.get("observation_key") != observation_key:
            raise PlanningFailed("agent continuation evidence changed")
        if "fixed_action" in envelope:
            if fixed_action is None or envelope["fixed_action"] != fixed_action:
                raise PlanningFailed("fixed workflow tool or scope changed")
            proposal = dispatch()
        else:
            replay = envelope["response"]
            if envelope.get("dialogue_relation") in {"social", "meta"}:
                choice = replay["choices"][0]
                content = json.loads(choice["message"]["content"])
                if not isinstance(content, dict) or "reply" not in content:
                    raise PlanningFailed("invalid dialogue checkpoint")
                choice["message"]["content"] = json.dumps(
                    {**content, "relation": envelope["dialogue_relation"]}, ensure_ascii=False,
                )
            proposal = parse(replay)
        logger.info("agent_decision_checkpoint", extra=log_fields(
            "agent_decision_checkpoint", step_id=step_no, outcome="replayed",
            tool_id=proposal.tool_id if proposal else None,
        ))
        return proposal
    envelope = {"credential_ref": str(credential_ref), "model_dispatch": model_dispatch}
    if fixed_action is None:
        with agent_step_log_context(step_no):
            response = dispatch()
        input_tokens = model_usage_count(response, "prompt_tokens") if model_dispatch else 0
        if enforce_input_budget and (input_tokens is None or input_tokens > remaining_tokens):
            _log_input_budget(step_no, "unobserved" if input_tokens is None else "exceeded")
            raise PlanningFailed("model response outside the composed input token budget")
        envelope["prompt_tokens"] = input_tokens
        proposal = parse(response)
        choice, = response["choices"]
        # Persist only the gateway arguments that passed the tool parser.
        calls = [
            {"type": call["type"], "function": {key: call["function"][key] for key in ("name", "arguments")}}
            for call in (choice["message"].get("tool_calls") or [])
        ]
        detail.model_calls(detail.for_job(lease), calls, step_no)
        finish = choice["finish_reason"]
        if getattr(proposal, "review", None):
            # A redundant tool call can resolve to a validated review. Replay only the accepted decision.
            calls, finish = [], "stop"
        envelope["response"] = {"choices": [{"finish_reason": finish, "message": {"tool_calls": calls}}]}
        if getattr(proposal, "review", None):
            envelope["response"]["choices"][0]["message"]["content"] = proposal.review
        if not calls and getattr(proposal, "kind", None) == "REPLY" and proposal.reply:
            # Replay the validated text via the encrypted, principal-bound checkpoint.
            envelope["response"]["choices"][0]["message"]["content"] = json.dumps(
                {"reply": proposal.reply, "kind": proposal.reason},
                ensure_ascii=False,
            )
            if proposal.dialogue_relation:
                envelope["dialogue_relation"] = proposal.dialogue_relation
        if not calls and (getattr(proposal, "reason", None) in ("CANCEL", "NEW_REQUEST", "SELECT_MESSAGE_FOR_TODO")
                          or getattr(proposal, "reason", "").startswith(("SWITCH Q", "DONE "))):
            envelope["response"]["choices"][0]["message"]["content"] = proposal.reason
    else:
        proposal = dispatch()
        envelope["fixed_action"] = fixed_action
        envelope["prompt_tokens"] = 0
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
        persist_context_usage(conn, lease)
        paused = park_at_checkpoint(conn, lease)
    logger.info("agent_decision_checkpoint", extra=log_fields(
        "agent_decision_checkpoint", step_id=step_no, outcome="saved",
        tool_id=proposal.tool_id if proposal else None,
        decision_source="fixed" if fixed_action is not None else "model",
    ))
    if paused:
        raise CheckpointPaused
    return proposal


def checkpoint_observation(conn, lease, principal, cipher, credential_ref, step_no, call, *, encode, decode, failed,
                           step_limit=MAX_AGENT_STEPS):
    _check_step(step_no, step_limit)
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
            logger.info("agent_observation_checkpoint", extra=log_fields(
                "agent_observation_checkpoint", step_id=step_no, outcome="dispatch_unknown",
            ))
            return failed("unavailable")
        saved = json.loads(cipher.open_agent_observation(principal, lease.task_id, step_no, ciphertext))
        if saved.pop("credential_ref") != str(credential_ref):
            return failed("denied")
        decoded = decode(saved)
        detail.record(detail.for_job(lease), "observation", "checkpoint", saved, step=step_no, outcome="replayed")
        logger.info("agent_observation_checkpoint", extra=log_fields(
            "agent_observation_checkpoint", step_id=step_no, outcome="replayed",
        ))
        return decoded
    logger.info("agent_observation_dispatch", extra=log_fields("agent_observation_dispatch", step_id=step_no))
    outcome = call()
    observation = {**encode(outcome), "credential_ref": str(credential_ref)}
    detail.record(detail.for_job(lease), "observation", "gateway_result", observation, step=step_no)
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
    logger.info("agent_observation_checkpoint", extra=log_fields(
        "agent_observation_checkpoint", step_id=step_no, outcome="saved",
    ))
    if paused:
        raise CheckpointPaused
    return outcome
