"""Open the authorized execution context for a leased Agent task."""
from collections.abc import Callable
from dataclasses import dataclass, field
from uuid import UUID

from eureka.agent.planner import ChatPlanner
from eureka.identity.authorization import Principal
from eureka.integrations.dingtalk.oauth import AuthorizationUnavailable
from eureka.tasks.agent_model_steps import take_model_input
from eureka.tasks.leases import profile_subject
from eureka.tools.gateway import resolve_active_delegated_token


class AgentContextError(Exception):
    """The leased request cannot start or resume."""


@dataclass(frozen=True)
class AgentContext:
    principal: Principal = field(repr=False)
    credential_ref: UUID = field(repr=False)
    question: str = field(repr=False)
    checkpoint: Callable | None = field(repr=False)


def open_agent_context(conn, lease, cipher, planner, question_cipher, oauth, *, document_pilot=None) -> AgentContext:
    with conn.transaction():
        actor = profile_subject(conn, lease)
        principal = Principal(lease.tenant, lease.installation, actor)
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
            workspace = document_pilot.workspace if document_pilot and actor == document_pilot.actor else None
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
    return AgentContext(principal, credential_ref, question, checkpoint)
