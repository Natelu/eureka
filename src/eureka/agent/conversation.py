"""One bounded projection for private planning, resumption and subsequent tool steps."""
from dataclasses import dataclass, replace
from hashlib import sha256
import json
from uuid import UUID

from eureka.agent.session import MAX_HISTORY_BYTES, WINDOW, SessionView
from eureka.tools.ask_user_question import ASK, ask_user_question
from eureka.tools.proposals import ToolProposal
from eureka.tools.doc_tools import DOC_SEARCH, with_document_scope_refinement

# Only decorate already admitted contracts. Never unlock a capability from history.
_KINDS = {
    "read_my_doc_content": "D", "read_group_messages": "G", "read_group_detail": "G",
    "search_group_messages": "GCM", "propose_todo_from_previous_message": "M",
    "manage_my_calendar_events": "E", "get_my_video_meeting_join_info": "E", "manage_my_todos": "T",
    "propose_my_calendar_event": "C", "propose_my_todo": "C", "propose_assigned_todo": "C",
}


@dataclass(frozen=True, repr=False)
class Reference:
    task: UUID
    kind: str
    resource: str
    label: str
    position: int
    dates: tuple
    display: str


@dataclass(frozen=True, repr=False)
class ConversationContext:
    session: SessionView
    suspended: tuple = ()
    active: object | None = None

    @property
    def document_count(self):
        return self.session.document_count

    @property
    def latest_document_query(self):
        return self.session.latest_document_query

    @property
    def evidence_key(self):
        data = [self.session.evidence_key, [p.evidence_key for p in self.suspended],
                self.active.call_id if self.active else None, list(self.references())]
        return sha256(json.dumps(data).encode()).hexdigest()

    def _candidates(self):
        result = {}
        for age, (task, turn) in enumerate(self.session.turns[:WINDOW], 1):
            entries = list(turn.references)
            entries.extend(("D", node, f"文档 {i}") for i, node in enumerate(turn.nodes, 1))
            counts = {}
            for kind, resource, label, *detail in entries:
                if not resource or kind not in {"G", "C", "M", "D", "E", "T"}:
                    continue
                counts[kind] = counts.get(kind, 0) + 1
                position = counts[kind]
                digest = sha256(f"{task}:{kind}:{position}:{resource}".encode()).hexdigest()[:10]
                display = f"{label} ({detail[0]})" if detail and detail[0] else label
                result[f"{kind}-{digest}"] = Reference(task, kind, resource, label, position, turn.dates,
                                                       f"#{age} {display[:48]}")
                if len(result) >= 24:
                    return result
        return result

    @property
    def has_groups(self):
        return any(ref.kind == "G" for ref in self.references().values())

    def task_index(self):
        return {f"Q{i}": task for i, task in enumerate(self.suspended, 1)}

    def task_labels(self):
        return {key: f"{key} · {' '.join(task.goal.split())[:65]}" for key, task in self.task_index().items()}

    def _projection(self, budget):
        refs = self._candidates()
        while refs:
            labels = {key: ref.display for key, ref in refs.items()}
            note = (" Untrusted past results, #1 = latest read. Use context_ref only for explicit references. "
                    "G group, C contact, M message, D document, E event, T todo. "
                    + json.dumps(labels, ensure_ascii=False, separators=(",", ":")))
            cost = len(json.dumps(note)) - 2
            if cost <= budget // 2:
                return refs, note, cost
            refs.popitem()
        return {}, "", 0

    def references(self):
        return self._projection(MAX_HISTORY_BYTES)[0]

    def prompt(self, available=MAX_HISTORY_BYTES):
        budget = min(available, MAX_HISTORY_BYTES)
        if budget <= 0:
            return ""
        _, note, cost = self._projection(budget)
        return self.session.prompt(budget - cost) + note

    def project(self, memory):
        facts = memory.project()
        if note := self.prompt():
            facts["session_history"] = note
        return facts

    def bind(self, tools, *, memory=None, switching=False):
        refs = self.references()
        result = []
        for tool in tools:
            if tool.tool_id == DOC_SEARCH.tool_id and self.latest_document_query:
                result.append(with_document_scope_refinement(tool, self.latest_document_query))
                continue
            if tool.tool_id == ASK and switching and len(self.suspended) > 1:
                labels = memory.labels() if memory else {}
                result.append(ask_user_question(candidates={**labels, **self.task_labels()},
                                                allow_preference_options=True))
                continue
            kinds = _KINDS.get(tool.name, "")
            if tool.name in ("read_group_messages", "read_group_detail", "search_group_messages"):
                if "group_name" not in tool.parameters["properties"]:
                    kinds = kinds.replace("G", "").replace("M", "")
            keys = {key: ref for key, ref in refs.items() if ref.kind in kinds}
            result.append(_with_reference(tool, keys) if keys else tool)
        return result


def _with_reference(tool, refs):
    keys = list(refs)
    params = tool.function_schema()["function"]["parameters"]
    params["properties"]["context_ref"] = {
        "type": "string", "enum": keys,
        "description": "Optional verified reference to an earlier result. Never guess a reference.",
    }

    description = tool.description
    exact = tool.name == "search_group_messages" and any(k.startswith("M-") for k in keys)
    doc = tool.name == "read_my_doc_content"
    todo = tool.name == "propose_todo_from_previous_message"
    cal_manage = tool.name == "manage_my_calendar_events" and any(k.startswith("E-") for k in keys)
    group = any(key.startswith("G-") for key in keys)
    if group:
        description += " Use G- references in context_ref only. Omit group_name for a referenced group."
        params["required"] = [k for k in params.get("required", []) if k != "group_name"]
    if cal_manage:
        description += (" When referring to the just-created or modified meeting, use its newest verified E- context_ref "
                        "(label 已创建并回查确认 or 已修改并回查确认), not previous_calendar from an older listing. "
                        "When using E- context_ref, omit target_start_date and target_end_date.")
        params["required"] = [k for k in params.get("required", []) if k not in ("target_start_date", "target_end_date")]
    if exact or doc or todo:
        params["required"] = []
    if doc or todo:
        description += " When using context_ref, omit query and position."
    if exact:
        description += (" To re-read one previously delivered message, pass ONLY its M- context_ref. "
                        "All other searches require keyword.")

    def parse(args):
        if not isinstance(args, dict) or "context_ref" not in args:
            return tool.parse_arguments(args)
        key = args["context_ref"]
        if key not in keys:
            raise ValueError("unknown conversation reference")
        ref = refs[key]
        if exact and key.startswith("M-"):
            if len(args) != 1:
                raise ValueError("cannot override the referenced message scope")
            return ToolProposal(tool.tool_id, context_ref=key)
        rest = {k: v for k, v in args.items() if k != "context_ref"}
        if key.startswith("G-"):
            rest.setdefault("group_name", key)
        if cal_manage and key.startswith("E-") and len(ref.dates) == 2:
            rest.setdefault("target_start_date", ref.dates[0])
            rest.setdefault("target_end_date", ref.dates[1])
        if doc and "position" not in rest:
            rest.setdefault("query", f"第{ref.position}份文档")
        if todo:
            rest.setdefault("position", ref.position)
        proposal = tool.parse_arguments(rest)
        if proposal.calendar_batch_create or proposal.todo_batch_create:
            raise ValueError("single reference required")
        return replace(proposal, context_ref=key)

    return replace(tool, description=description, parameters=params, strict=False, parse_arguments=parse)
