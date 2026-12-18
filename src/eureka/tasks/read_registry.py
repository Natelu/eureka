"""Bind request-scoped readers without exposing task dependencies to model contracts."""
from types import MappingProxyType

from eureka.agent.goal_policy import READ_KINDS
from eureka.tools.domain_tools import PLANNING_TOOLS


def bind_read_handlers(handlers):
    """Reject missing readers and accidental registration of external write handlers."""
    if handlers.keys() != READ_KINDS.keys() | PLANNING_TOOLS or not all(map(callable, handlers.values())):
        raise ValueError("inconsistent private read registry")
    return MappingProxyType(dict(handlers))
