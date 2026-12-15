"""Server-only continuation state. Only bounded projections and opaque choices enter a model request."""
from dataclasses import asdict, dataclass, field

from eureka.agent.budget import MAX_UNIFIED_LOOP_STEPS
from eureka.tools.ask_user_question import ASK, ask_user_question


@dataclass(repr=False)
class LoopMemory:
    facts: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)
    docs: list = field(default_factory=list)
    contacts: dict = field(default_factory=dict)
    remaining: int = MAX_UNIFIED_LOOP_STEPS
    permissions: tuple = ()

    @classmethod
    def restore(cls, saved, caps):
        current = {k for k, v in caps.to_planner_kwargs().items() if v}
        if not saved:
            return cls(permissions=tuple(sorted(current)))
        if not set(saved["permissions"]) <= current:
            raise PermissionError("continuation capability revoked")
        return cls(**saved)

    def snapshot(self):
        return asdict(self)

    def next_ref(self, prefix):
        entries = self.groups if prefix == "G" else self.contacts
        return next(f"{prefix}{i}" for i in range(1, 17) if f"{prefix}{i}" not in entries)

    def record_group(self, cid, title, hint=""):
        if not cid or not title or not title.strip():
            return
        cleaned = title.strip()
        for ref, value in self.groups.items():
            if value[0] == cid:
                if value[1] in ("Current group", "当前群聊") and cleaned not in ("Current group", "当前群聊"):
                    self.groups[ref] = [cid, cleaned, hint or value[2]]
                return
        if len(self.groups) < 16:
            self.groups[self.next_ref("G")] = [cid, cleaned, hint or ""]

    def labels(self):
        result = {}
        for prefix, entries in (("G", self.groups.items()), ("C", self.contacts.items()),
                                ("D", ((f"D{i}", row) for i, row in enumerate(self.docs, 1)))):
            for ref, row in entries:
                hint = f" ({row[2]})" if len(row) > 2 and row[2] else ""
                label = " ".join((row[1] + hint).split())[:84]
                result[ref] = f"{ref} · {label}"
        return result

    def project(self):
        result = dict(self.facts)
        if self.labels():
            result["verified_candidates"] = self.labels()
        return result

    def bind(self, tools):
        labels = self.labels()
        if not labels:
            return tools
        return [
            ask_user_question(candidates=labels, allow_preference_options=True) if t.tool_id == ASK else t
            for t in tools
        ]

    def select(self, asked, reply):
        choices = asked.selection(reply) or []
        refs = [c["ref"] for c in choices if c["ref"]]
        if not refs:
            return
        if any(ref not in self.labels() for ref in refs):
            raise PermissionError("unknown candidate")
        chosen = {k: self.groups[k] for k in refs if k in self.groups}
        if chosen:
            self.groups = chosen
        people = {k: self.contacts[k] for k in refs if k in self.contacts}
        if people:
            self.contacts = people
        doc_map = {f"D{i}": row for i, row in enumerate(self.docs, 1)}
        docs = [doc_map[k] for k in refs if k in doc_map]
        if docs:
            self.docs = docs
        self.facts["selected_candidates"] = refs
