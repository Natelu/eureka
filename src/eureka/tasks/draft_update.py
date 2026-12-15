"""Task-independent patch protocol. Only the server owns scope and lifetime."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class DraftUpdate:
    action: str
    changes: dict = field(repr=False)
    clear: tuple[str, ...] = ()

    @classmethod
    def parse(cls, arguments, properties, *, continuing):
        if not isinstance(arguments, dict) or arguments.keys() - {"action", "changes", "clear"}:
            raise ValueError("invalid draft update")
        action = arguments.get("action")
        changes, clear = arguments.get("changes", {}), arguments.get("clear", [])
        if not isinstance(changes, dict) or not isinstance(clear, list):
            raise ValueError("invalid draft fields")
        if (not all(isinstance(k, str) and k in properties for k in clear)
                or changes.keys() - properties.keys() or changes.keys() & set(clear)):
            raise ValueError("invalid draft keys")
        if action != "update" and (not continuing or action not in ("cancel", "new_request") or changes or clear):
            raise ValueError("invalid draft action")
        if clear and not continuing:
            raise ValueError("no draft to clear")
        return cls(action, changes, tuple(clear))

    def merge(self, previous):
        if self.action != "update":
            raise ValueError("not a draft update")
        return {**{k: v for k, v in previous.items() if k not in self.clear}, **self.changes}


def draft_function(name, properties, *, continuing):
    fields = {
        "action": {"type": "string", "enum": ["update", "cancel", "new_request"] if continuing else ["update"]},
        "changes": {"type": "object", "properties": properties, "additionalProperties": False},
    }
    if continuing:
        fields["clear"] = {"type": "array", "items": {"type": "string", "enum": list(properties)}}
    return {"type": "function", "function": {
        "name": name, "description": "Collect explicit fields for one draft. Omit unknown values. No external effect.",
        "parameters": {"type": "object", "properties": fields, "required": ["action"], "additionalProperties": False},
    }}
