"""Open the authorized execution context for a leased Agent task."""
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
import logging
from uuid import UUID

from eureka.agent.budget import MIN_TOOL_DISPATCH_SECONDS
from eureka.agent.planner import ChatPlanner, PlanningFailed, parse_tool_proposal
from eureka.agent.telemetry import log_fields
from eureka.identity.admission import actor_admitted
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.agent_model_steps import DelegationChanged, has_dispatch_time, take_model_input
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway import resolve_active_delegated_token
from eureka.tools.registry import snapshot


logger = logging.getLogger(__name__)


class AgentContextError(Exception):
    """The leased request cannot start or resume."""


@dataclass(frozen=True)
class AgentContext:
    principal: Principal = field(repr=False)
    credential_ref: UUID = field(repr=False)
    question: str = field(repr=False)
    checkpoint: Callable | None = field(repr=False)
    received_at: datetime


def checkpoint_fixed_tool(checkpoint, tool, arguments):
    """Use the same validated checkpoint for a deterministic workflow decision."""
    step = snapshot("fixed", (tool,))
    expected = tool.parse_arguments(arguments)
    if expected.tool_id != tool.tool_id:
        raise PlanningFailed("fixed workflow tool changed")

    def parse_legacy(body):
        selected = parse_tool_proposal(body, step.allowed, require_exact_tool=True)
        if selected != expected:
            raise PlanningFailed("fixed workflow tool or scope changed")
        return selected

    return checkpoint(
        lambda: expected, parse_legacy,
        fixed_action={"tool_id": tool.tool_id, "arguments": arguments},
    )


def require_tool_dispatch(conn, lease, execution: AgentContext, cipher):
    with conn.transaction():
        if profile_subject(conn, lease) != execution.principal.actor:
            raise PermissionError("tool dispatch requires the original requester")
        if not cipher.credential_is_current(conn, execution.principal, execution.credential_ref):
            raise DelegationChanged("tool dispatch requires the current delegation")
        if not has_dispatch_time(conn, lease, MIN_TOOL_DISPATCH_SECONDS):
            raise PlanningFailed("insufficient task time for tool dispatch")


def open_agent_context(conn, lease, cipher, planner, question_cipher, oauth, *, document_pilot=None) -> AgentContext:
    with conn.transaction():
        actor = profile_subject(conn, lease)
        principal = Principal(lease.tenant, lease.installation, actor)
        received_at, = conn.execute("""
            SELECT e.received_at FROM tasks t
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            WHERE (t.tenant_id,t.installation_id,t.task_id)=(%s,%s,%s)
        """, lease.key).fetchone()
    if oauth is not None:
        try:
            credential_ref, _ = resolve_active_delegated_token(conn, oauth, principal)
        except PermissionError:
            raise AgentContextError("CredentialRevoked") from None
        except AuthorizationUnavailable:
            raise AgentContextError("Transient") from None
    else:
        try:
            credential_ref, _ = cipher.active_credential(conn, principal)
        except PermissionError:
            raise AgentContextError("CredentialRevoked") from None
    checkpoint = None
    try:
        if isinstance(planner, ChatPlanner):
            workspace = (document_pilot.workspace
                         if document_pilot and actor_admitted(actor, document_pilot.actor) else None)
            question, checkpoint = take_model_input(
                conn, lease, principal, question_cipher, credential_ref, document_workspace=workspace,
            )
        else:
            with conn.transaction():
                question = question_cipher.take_question(conn, principal, lease.task_id)
    except PermissionError:
        raise AgentContextError("InvalidArgument") from None
    if question is None:
        raise AgentContextError("InvalidArgument") from None
    logger.info("agent_input_opened", extra=log_fields(
        "agent_input_opened", received_at=received_at.isoformat(),
    ))
    return AgentContext(principal, credential_ref, question, checkpoint, received_at)
