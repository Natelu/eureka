"""Shared, explicit admission for a private write pilot."""
import os
from dataclasses import dataclass, field

from eureka.identity.admission import INSTALLATION, FeatureScope
from eureka.identity.vault import CredentialCipher


@dataclass(frozen=True)
class WritePilot:
    actor: FeatureScope | str | frozenset[str] = field(repr=False)
    cipher: CredentialCipher = field(repr=False)

    @classmethod
    def from_env(cls, kind):
        prefix = f"EUREKA_{kind}_PILOT"
        if os.getenv(f"{prefix}_ENABLED") != "1":
            return None
        if os.getenv("EUREKA_OAUTH_ENABLED") != "1":
            raise ValueError("write features require OAuth")
        return cls(INSTALLATION, CredentialCipher(os.environ[f"{prefix}_KEY"]))
