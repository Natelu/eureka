"""Shared, explicit admission for the private calendar pilot."""
import os
from dataclasses import dataclass, field

from eureka.identity.vault import CredentialCipher


@dataclass(frozen=True)
class CalendarPilot:
    actor: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_CALENDAR_PILOT_ENABLED") != "1":
            return None
        actor = os.getenv("EUREKA_CALENDAR_PILOT_ACTOR", "")
        if os.getenv("EUREKA_OAUTH_ENABLED") != "1" or not actor or any(char.isspace() for char in actor):
            raise ValueError("calendar pilot requires OAuth and one employee")
        return cls(actor, CredentialCipher(os.environ["EUREKA_CALENDAR_PILOT_KEY"]))
