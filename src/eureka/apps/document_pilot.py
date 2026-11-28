"""Install-scoped configuration for the private knowledge base pilot."""
import os
from dataclasses import dataclass, field

from eureka.identity.vault import CredentialCipher


@dataclass(frozen=True)
class DocumentPilot:
    actor: str = field(repr=False)
    workspace: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_DOCUMENT_PILOT_ENABLED") != "1":
            return None
        actor, workspace = (os.environ[f"EUREKA_DOCUMENT_PILOT_{key}"] for key in ("ACTOR", "WORKSPACE"))
        if (os.getenv("EUREKA_OAUTH_ENABLED") != "1"
                or not all(value and not any(c.isspace() for c in value) for value in (actor, workspace))):
            raise ValueError("document pilot requires OAuth, one employee and one workspace")
        return cls(actor, workspace, CredentialCipher(os.environ["EUREKA_DOCUMENT_PILOT_KEY"]))
