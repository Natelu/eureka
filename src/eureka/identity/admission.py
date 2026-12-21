"""Feature scope inside an already verified tenant and installation."""
from collections.abc import Collection
from enum import Enum


class FeatureScope(Enum):
    INSTALLATION = "installation"


# Never accept an employee-supplied string as an installation-wide switch.
INSTALLATION = FeatureScope.INSTALLATION
Admission = FeatureScope | str | Collection[str] | None


def valid_employee(actor: object) -> bool:
    return isinstance(actor, str) and bool(actor) and actor.isprintable() and not any(c.isspace() for c in actor)


def actor_admitted(actor: str, admitted: Admission) -> bool:
    """Feature availability only. The gateway must still verify the personal grant."""
    if not valid_employee(actor):
        return False
    if admitted is INSTALLATION:
        return True
    # Internal callers can narrow an operation to a specific subject or subset.
    if isinstance(admitted, str):
        return actor == admitted
    return admitted is not None and actor in admitted


def actor_list(admitted: Admission):
    """SQL job selection only. Never use an unfiltered selector as authorization."""
    if admitted is None or admitted is INSTALLATION:
        return None
    return [admitted] if isinstance(admitted, str) else list(admitted)
