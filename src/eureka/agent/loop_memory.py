"""Server-only continuation state. Only bounded projections and opaque choices enter a model request."""
from dataclasses import asdict, dataclass, field

from eureka.agent.budget import MAX_UNIFIED_LOOP_STEPS
from eureka.tools.ask_user_question import ASK, ask_user_question
from eureka.tools.doc_tools import DOC_READ_TOOL, with_recent_documents
from eureka.workplace.query import name_key


@dataclass(repr=False)
class LoopMemory:
    facts: dict = field(default_factory=dict)
    groups: dict = field(default_factory=dict)
    docs: list = field(default_factory=list)
    doc_numbers: dict = field(default_factory=dict)
    selected_people: list = field(default_factory=list)
    last_ref: dict = field(default_factory=dict)
    contacts: dict = field(default_factory=dict)
    unlocked_domains: list = field(default_factory=list)
    write_keys: list = field(default_factory=list)
    # Only persisted in encrypted continuation state. Never project rendered replies to the planner.
    read_cache: dict = field(default_factory=dict)
    resuming_reads: bool = False
    remaining: int = MAX_UNIFIED_LOOP_STEPS
    permissions: tuple = ()
    # Provider IDs are server state, never planner observations.
    latest_calendar_refs: list[str] = field(default_factory=list)

    def __post_init__(self):
        if "latest_calendar_refs" in self.facts:
            # Older encrypted checkpoints kept the positional mapping in facts.
            self.facts = dict(self.facts)
            legacy = self.facts.pop("latest_calendar_refs")
            if not self.latest_calendar_refs:
                self.latest_calendar_refs = list(legacy)

    @classmethod
    def restore(cls, saved, caps):
        current = {k for k, v in caps.to_planner_kwargs().items() if v}
        if not saved:
            return cls(permissions=tuple(sorted(current)))
        if not set(saved["permissions"]) <= current:
            raise PermissionError("continuation capability revoked")
        return cls(**saved)

    def documents(self):
        result = {}
        for row in self.docs:
            number = self.doc_numbers.setdefault(row[0], len(self.doc_numbers) + 1)
            result[f"D{number}"] = row
        return result

    def document_node(self, proposal):
        documents = self.documents()
        if not documents:
            return None
        query = (proposal.doc_query or "").strip()
        if proposal.recent_doc_position is not None:
            query = f"D{proposal.recent_doc_position}"
        if query in documents:
            return documents[query][0]
        if query.startswith("D") and query[1:].isdecimal():
            raise ValueError("inactive document reference")
        exact = [row[0] for row in documents.values() if row[1] == query]
        if len(exact) > 1:
            raise ValueError("ambiguous document title")
        return exact[0] if exact else None

    def contact_name(self, value):
        if not value:
            return value
        for key in self.selected_people:
            if value in (key, self.labels()[key]) or name_key(value) == name_key(self.contacts[key][1]):
                return self.contacts[key][1]
        return value

    def contact_bindings(self):
        result = {}
        for key in self.selected_people:
            ref, name, _ = self.contacts[key]
            result.setdefault(name, []).append(ref)
        return result

    def unlock_domains(self, domains):
        for domain in domains:
            if domain not in self.unlocked_domains:
                self.unlocked_domains.append(domain)

    def snapshot(self):
        return asdict(self)

    def next_ref(self, prefix):
        entries = self.groups if prefix == "G" else self.contacts
        number = max(self.last_ref.get(prefix, 0), *(int(k[1:]) for k in entries), 0) + 1
        self.last_ref[prefix] = number
        return f"{prefix}{number}"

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
        for entries in (self.groups, self.contacts, self.documents()):
            for ref, row in entries.items():
                hint = f" ({row[2]})" if len(row) > 2 and row[2] else ""
                label = " ".join((row[1] + hint).split())[:84]
                result[ref] = f"{ref} · {label}"
        return result

    def evidence(self):
        return {**self.facts.get("prior_reads", {}),
                **{str(w["step"]): w["kind"] for w in self.facts.get("verified_writes", [])}}

    def remember_read(self, step, kind, key, body, scope):
        index = str(step)
        self.facts.setdefault("prior_reads", {})[index] = kind
        # Leave room for the original goal, observations and history in the encrypted 18 KB state.
        used = sum(len(row["body"].encode()) for row in self.read_cache.values())
        limit = max(256, min(2900, 6000 - used))
        if len(body.encode()) > limit:
            body = body.encode()[:limit].decode(errors="ignore") + "\n（仅展示部分结果）"
        self.read_cache[index] = {"key": key, "body": body}
        if scope:
            self.facts.setdefault("read_scopes", {})[index] = scope

    def project(self):
        result = dict(self.facts)
        if labels := self.labels():
            result["verified_candidates"] = labels
        return result

    def bind(self, tools):
        labels = self.labels()
        if not labels:
            return tools
        bound = []
        for tool in tools:
            if tool.tool_id == ASK:
                tool = ask_user_question(candidates=labels, allow_preference_options=True)
            elif self.docs and tool.tool_id == DOC_READ_TOOL:
                positions = [int(k[1:]) for k in self.documents()]
                summarize_enabled = "summarize" in tool.parameters.get("properties", {})
                tool = with_recent_documents(
                    len(positions), positions=positions, summarize_enabled=summarize_enabled,
                )
            bound.append(tool)
        return bound

    def select(self, asked, reply):
        choices = asked.selection(reply) or []
        refs = [c["ref"] for c in choices if c["ref"]]
        if not refs:
            return
        labels = self.labels()
        if any(ref not in labels for ref in refs):
            raise PermissionError("unknown candidate")
        chosen = {k: self.groups[k] for k in refs if k in self.groups}
        if chosen:
            self.groups = chosen
        people = {k: self.contacts[k] for k in refs if k in self.contacts}
        if people:
            changed = {name_key(row[1]) for row in people.values()}
            for key in self.selected_people:
                if name_key(self.contacts[key][1]) not in changed:
                    people[key] = self.contacts[key]
            self.contacts = people
            self.selected_people = list(people)
        doc_map = self.documents()
        docs = [doc_map[k] for k in refs if k in doc_map]
        if docs:
            self.docs = docs
        self.facts["selected_candidates"] = refs
