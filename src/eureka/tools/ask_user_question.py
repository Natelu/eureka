"""The only model-facing user interaction tool. No office data access or write authority."""
from dataclasses import dataclass, field
from functools import partial

from eureka.tools.proposals import ModelTool, ToolProposal

ASK = "ask_user_question"
MAX_QUESTIONS = 6
MAX_OPTIONS = 8
_TEXT = {"type": "string", "minLength": 1, "maxLength": 160}
_OPTION = {"type": "string", "minLength": 1, "maxLength": 48}
_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["questions"],
    "properties": {
        "known": {"type": "array", "maxItems": 16, "description": "All currently known parameters, after edits.",
                  "items": {"type": "object", "additionalProperties": False, "required": ["label", "value"],
                            "properties": {"label": _OPTION, "value": _TEXT}}},
        "questions": {"type": "array", "minItems": 1, "maxItems": MAX_QUESTIONS, "items": {
            "type": "object", "additionalProperties": False, "required": ["question"],
            "properties": {
                "question": _TEXT,
                "parameter": {**_OPTION, "description": "Optional name of the single business argument being requested."},
                "multi_select": {"type": "boolean"},
                "options": {"type": "array", "maxItems": MAX_OPTIONS, "items": _OPTION,
                            "description": "Optional preference suggestions only. Never invent people, groups or search results."},
                "candidate_refs": {"type": "array", "maxItems": MAX_OPTIONS, "items": _OPTION,
                                   "description": "Only references from the supplied verified candidates."},
            },
        }},
    },
}


def _text(value, limit=160):
    if not isinstance(value, str) or not value.strip() or not value.isprintable() or len(value) > limit:
        raise ValueError("invalid question text")
    return value.strip()


def _items(values, limit):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError("invalid question list")
    return values


@dataclass(frozen=True)
class UserQuestions:
    known: dict[str, str] = field(repr=False)
    questions: list[dict] = field(repr=False)

    def selection(self, reply):
        """Bind unambiguous single-question choices. Other replies remain free text."""
        if len(self.questions) != 1:
            return None
        item = self.questions[0]
        options = item["options"]
        letters = {chr(65 + n): n for n in range(len(options))}
        parts = [part.strip() for part in reply.replace("，", ",").split(",")]
        indices = []
        for part in parts:
            if part in options:
                index = options.index(part)
            elif part.upper() in letters:
                index = letters[part.upper()]
            else:
                return None
            if index in indices or (indices and not item["multi_select"]):
                return None
            indices.append(index)
        refs = item["candidate_refs"]
        return [{"label": options[n], "ref": refs[n] if refs else None} for n in indices]

    def render(self):
        lines = [f"• {key}：{value}" for key, value in self.known.items()]
        for index, item in enumerate(self.questions, 1):
            lines.append(f"{index}. {item['question']}" + ("（可多选）" if item["multi_select"] else ""))
            lines.extend(f"  {chr(65 + n)}. {label}" for n, label in enumerate(item["options"]))
        return "\n".join(lines)


_ENTITY_PARAMETERS = frozenset({
    "group", "group_name", "attendee", "attendees", "attendee_names",
    "executor", "executors", "executor_names", "person", "people",
    "contact", "contacts", "document", "doc", "doc_title", "candidate", "candidates",
})


def _parse(args, *, candidates, allow_preference_options=False):
    if not isinstance(args, dict) or args.keys() - {"known", "questions"}:
        raise ValueError("unexpected question parameters")
    known = {}
    for pair in _items(args.get("known", []), 16):
        if not isinstance(pair, dict) or pair.keys() != {"label", "value"}:
            raise ValueError("invalid known parameter")
        label = _text(pair["label"], 48)
        if label in known:
            raise ValueError("duplicate parameter")
        known[label] = _text(pair["value"])
    questions = []
    for item in _items(args.get("questions"), MAX_QUESTIONS):
        if not isinstance(item, dict) or item.keys() - {"question", "parameter", "options", "multi_select", "candidate_refs"}:
            raise ValueError("unexpected question")
        question = _text(item.get("question"))
        multi = item.get("multi_select", False)
        if type(multi) is not bool or any(q["question"] == question for q in questions):
            raise ValueError("invalid question")
        refs = [_text(r, 48) for r in _items(item.get("candidate_refs", []), MAX_OPTIONS)]
        options = [_text(o, 48) for o in _items(item.get("options", []), MAX_OPTIONS)]
        parameter = _text(item["parameter"], 48) if "parameter" in item else None
        if refs and options:
            raise ValueError("cannot mix candidate_refs and options")
        if any(not candidates or r not in candidates for r in refs):
            raise ValueError("untrusted candidate")
        if candidates is not None and options:
            if not allow_preference_options or (parameter is not None and parameter.lower() in _ENTITY_PARAMETERS):
                raise ValueError("untrusted candidate")
        if refs:
            options = [_text(candidates[r], 96) for r in refs]
        if len(set(options)) != len(options) or (multi and not options):
            raise ValueError("invalid options")
        questions.append(dict(question=question, options=options, multi_select=multi, candidate_refs=refs,
                              parameter=parameter))
    result = UserQuestions(known, questions)
    if not questions or len(result.render().encode()) > 3000:
        raise ValueError("invalid question budget")
    return ToolProposal(ASK, user_questions=result)


def ask_user_question(*, candidates=None, allow_preference_options=False):
    """Candidate mode takes an authorized ref-to-display mapping from the caller, never from model data."""
    return ModelTool(
        ASK, ASK,
        "Ask only for missing or ambiguous information. Choose questions and optional choices dynamically. "
        "List known values. Accept free text. Never request secrets or authorization, confirm writes or claim success.",
        _SCHEMA,
        parse_arguments=partial(
            _parse,
            candidates=None if candidates is None else dict(candidates),
            allow_preference_options=allow_preference_options,
        ),
        strict=False,
    )


ASK_USER_QUESTION = ask_user_question()
