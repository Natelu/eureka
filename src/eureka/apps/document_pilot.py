"""Install-scoped configuration for the private knowledge base pilot."""
import os
from dataclasses import dataclass, field

from eureka.identity.admission import employee_roster
from eureka.identity.vault import CredentialCipher


@dataclass(frozen=True)
class DocumentPilot:
    actor: str | frozenset[str] = field(repr=False)
    workspace: str = field(repr=False)
    cipher: CredentialCipher = field(repr=False)
    allowed_nodes: frozenset[str] | None = field(default=None, repr=False)

    def allows_node(self, node_id):
        return self.allowed_nodes is None or node_id in self.allowed_nodes

    @classmethod
    def from_env(cls):
        if os.getenv("EUREKA_DOCUMENT_PILOT_ENABLED") != "1":
            return None
        actor = employee_roster(os.getenv("EUREKA_DOCUMENT_PILOT_ACTOR"), os.getenv("EUREKA_DOCUMENT_PILOT_ACTORS"),
                                "EUREKA_DOCUMENT_PILOT_ACTORS")
        workspace = os.environ["EUREKA_DOCUMENT_PILOT_WORKSPACE"]
        if (os.getenv("EUREKA_OAUTH_ENABLED") != "1"
                or not actor or any(c.isspace() for staff in actor for c in staff)
                or not workspace or any(c.isspace() for c in workspace)):
            raise ValueError("document pilot requires OAuth, an explicit employee roster and one workspace")
        raw_nodes = os.getenv("EUREKA_DOCUMENT_PILOT_ALLOWED_NODES")
        nodes = frozenset(value.strip() for value in raw_nodes.split(",")) if raw_nodes is not None else None
        if nodes is not None and any(not value or not value.isprintable() or any(c.isspace() for c in value)
                                     for value in nodes):
            raise ValueError("document pilot has invalid approved node identifiers")
        if os.getenv("EUREKA_COMPOSED_READ_ENABLED") == "1" and not nodes:
            raise ValueError("composed document pilot requires explicitly approved nodes")
        return cls(actor, workspace, CredentialCipher(os.environ["EUREKA_DOCUMENT_PILOT_KEY"]), nodes)
