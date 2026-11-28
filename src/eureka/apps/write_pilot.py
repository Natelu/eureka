"""Shared, explicit admission for a private write pilot."""
import os
from dataclasses import dataclass, field

from eureka.identity.vault import CredentialCipher


@dataclass(frozen=True)
class WritePilot:
    actor: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)

    @classmethod
    def from_env(cls, kind):
        prefix = f"EUREKA_{kind}_PILOT"
        if os.getenv(f"{prefix}_ENABLED") != "1":
            return None
        actor = os.getenv(f"{prefix}_ACTOR", "")
        if os.getenv("EUREKA_OAUTH_ENABLED") != "1" or not actor or any(char.isspace() for char in actor):
            raise ValueError("write pilot requires OAuth and one employee")
        return cls(actor, CredentialCipher(os.environ[f"{prefix}_KEY"]))
