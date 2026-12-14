"""Shared, explicit admission for a private write pilot."""
import os
from dataclasses import dataclass, field

from eureka.identity.admission import employee_roster
from eureka.identity.vault import CredentialCipher


@dataclass(frozen=True)
class WritePilot:
    actor: str | frozenset[str] = field(repr=False)
    cipher: CredentialCipher = field(repr=False)

    @classmethod
    def from_env(cls, kind):
        prefix = f"EUREKA_{kind}_PILOT"
        if os.getenv(f"{prefix}_ENABLED") != "1":
            return None
        actor = employee_roster(os.getenv(f"{prefix}_ACTOR"), os.getenv(f"{prefix}_ACTORS"), f"{prefix}_ACTORS")
        if os.getenv("EUREKA_OAUTH_ENABLED") != "1" or not actor or any(c.isspace() for staff in actor for c in staff):
            raise ValueError("write pilot requires OAuth and an explicit employee roster")
        return cls(actor, CredentialCipher(os.environ[f"{prefix}_KEY"]))
