"""The only model-facing user interaction tool. No office data access or write authority."""
from dataclasses import dataclass, field
from functools import partial
from datetime import date, time
import re

from eureka.tools.proposals import ModelTool, ToolProposal

ASK = "ask_user_question"
MAX_QUESTIONS = 6
MAX_OPTIONS = 8
_TEXT = {"type": "string", "minLength": 1, "maxLength": 160}
_OPTION = {"type": "string", "minLength": 1, "maxLength": 80}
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
                            "description": "Optional preference suggestions only (OMIT when using candidate_refs). Never invent people, groups or documents."},
                "candidate_refs": {"type": "array", "maxItems": MAX_OPTIONS, "items": _OPTION,
                                   "description": "Use ONLY bare ref keys from verified_candidates (e.g. ['C1','C2'] or ['G1','G2'], never 'C1 · name'). OMIT options on the same question."},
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


_CHOICE_PREFIX = r"(?:(?:那就|那|我要|我想|请|帮我|就|用|看|查|选|选择|读|查看|找)\s*){0,3}"
_LETTER_CHOICE_RE = re.compile(rf"^{_CHOICE_PREFIX}([A-Ha-h])(?:选项|项)?[。！!\.]?$")
_REF_CHOICE_RE = re.compile(rf"^{_CHOICE_PREFIX}([A-Za-z]\d+)[。！!\.]?$")
_ORDINAL_CHOICE_RE = re.compile(
    rf"^{_CHOICE_PREFIX}第\s*([1-8一二两三四五六七八])\s*(?:位|个|条|份|项|篇|人|群)?(?:吧|呗|好了|就行)?[。！!\.]?$"
)
_BARE_DIGIT_CHOICE_RE = re.compile(r"^([1-8])[。！!\.]?$")
_CN_ORDINALS = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8}


def _match_option_index(part: str, options: list[str], refs: list[str]) -> int | None:
    if not part or not options:
        return None
    if part in options:
        return options.index(part)
    letters = {chr(65 + n): n for n in range(len(options))}
    upper = part.upper()
    if upper in letters:
        return letters[upper]
    m_letter = _LETTER_CHOICE_RE.fullmatch(part)
    if m_letter:
        return letters.get(m_letter.group(1).upper())
    if refs:
        ref_map = {r.upper(): i for i, r in enumerate(refs) if isinstance(r, str) and r and r[0].isalpha()}
        m_ref = _REF_CHOICE_RE.fullmatch(part)
        if m_ref and m_ref.group(1).upper() in ref_map:
            return ref_map[m_ref.group(1).upper()]
    m_ord = _ORDINAL_CHOICE_RE.fullmatch(part) or _BARE_DIGIT_CHOICE_RE.fullmatch(part)
    if m_ord:
        token = m_ord.group(1)
        pos = int(token) if token.isascii() else _CN_ORDINALS.get(token)
        if pos is not None and 1 <= pos <= len(options):
            return pos - 1
    return None


_NUMBERED_LETTER_RE = re.compile(r"^(?:第\s*)?([1-6])(?:\s*题|[\.．:：、\-\s])?\s*([A-Ha-h])$")


def _match_multi_question_selection(questions: list[dict], reply: str) -> list[dict] | None:
    """Bind unambiguous compact multi-question letter replies such as 'AA', 'A B', 'A,B', '1A 2B'."""
    count = len(questions)
    if count < 2:
        return None
    cleaned = reply.strip()
    if not cleaned:
        return None
    letters: list[str] = []
    if re.fullmatch(r"[A-Ha-h]{2,6}", cleaned) and len(cleaned) == count:
        letters = [ch.upper() for ch in cleaned]
    else:
        tokens = [tok for tok in re.split(r"[\s,，、;；]+", cleaned) if tok]
        if len(tokens) != count:
            return None
        numbered: dict[int, str] = {}
        plain: list[str] = []
        for tok in tokens:
            if len(tok) == 1 and tok.upper() in "ABCDEFGH":
                plain.append(tok.upper())
            else:
                m = _NUMBERED_LETTER_RE.fullmatch(tok)
                if not m:
                    return None
                q_num = int(m.group(1))
                if not 1 <= q_num <= count or q_num in numbered:
                    return None
                numbered[q_num] = m.group(2).upper()
        if numbered and plain:
            return None
        letters = [numbered[i] for i in range(1, count + 1)] if numbered else plain
    selected: list[dict] = []
    for i, (item, ch) in enumerate(zip(questions, letters), start=1):
        options = item["options"]
        idx = ord(ch) - 65
        if not options or idx < 0 or idx >= len(options):
            return None
        refs = item["candidate_refs"]
        selected.append({
            "question_index": i,
            "question": item["question"],
            "choice": ch,
            "label": options[idx],
            "ref": refs[idx] if refs else None,
        })
    return selected


@dataclass(frozen=True)
class UserQuestions:
    known: dict[str, str] = field(repr=False)
    questions: list[dict] = field(repr=False)

    def selection(self, reply):
        """Bind unambiguous single- or multi-question choices. Other replies remain free text."""
        if not self.questions or not isinstance(reply, str) or not reply.strip():
            return None
        if len(self.questions) > 1:
            return _match_multi_question_selection(self.questions, reply)
        item = self.questions[0]
        options = item["options"]
        refs = item["candidate_refs"]
        parts = [part.strip() for part in reply.replace("，", ",").replace("、", ",").split(",")]
        indices = []
        for part in parts:
            index = _match_option_index(part, options, refs)
            if index is None:
                return None
            if index in indices or (indices and not item["multi_select"]):
                return None
            indices.append(index)
        return [{"label": options[n], "ref": refs[n] if refs else None} for n in indices]

    def render(self):
        if not self.questions:
            raise ValueError("empty clarification")
        lines = [f"• {key}：{value}" for key, value in self.known.items()]
        for index, item in enumerate(self.questions, 1):
            lines.append(f"{index}. {item['question']}" + ("（可多选）" if item["multi_select"] else ""))
            lines.extend(f"  {chr(65 + n)}. {label}" for n, label in enumerate(item["options"]))
        return "\n".join(lines)


_ENTITY_TYPES = {
    **dict.fromkeys(("group", "group_name", "groups", "attendee_group_name"), "G"),
    **dict.fromkeys(("attendee", "attendees", "attendee_names", "executor", "executors", "executor_names",
                     "person", "people", "contact", "contacts", "sender", "sender_name", "contact_name"), "C"),
    **dict.fromkeys(("document", "doc", "doc_title", "document_title", "position"), "D"),
}


def _typed_preferences(parameter, options):
    # Only independently checkable values can coexist with trusted entity choices.
    try:
        if parameter in {"start_at", "end_at", "time"}:
            return all(len(v) == 5 and time.fromisoformat(v).isoformat(timespec="minutes") == v for v in options)
        if parameter in {"date", "start_date", "end_date"}:
            return all(date.fromisoformat(v).isoformat() == v for v in options)
        if parameter == "duration_minutes":
            return all(v.isascii() and v.isdecimal() and 0 < int(v) <= 1440 for v in options)
    except ValueError:
        return False
    return False


def _normalize_candidate_ref(raw: str, candidates: dict | None) -> str:
    if not candidates:
        return raw
    if raw in candidates:
        return raw
    if "·" in raw:
        head = raw.split("·", 1)[0].strip()
        if head in candidates and raw == candidates[head]:
            return head
    return raw


def _match_verified_options(options: list[str], candidates: dict) -> list[str] | None:
    """If every option uniquely matches a server-verified candidate label, bind to its ref."""
    if not options or not candidates:
        return None
    by_text: dict[str, list[str]] = {}
    for ref, label in candidates.items():
        clean_full = " ".join(label.split())
        by_text.setdefault(clean_full, []).append(ref)
        if "·" in label:
            tail = " ".join(label.split("·", 1)[1].split())
            if tail:
                by_text.setdefault(tail, []).append(ref)
                # Also accept full-width parentheses in verified display labels.
                normalized = tail.replace("（", "(").replace("）", ")").replace(" ", "")
                by_text.setdefault(normalized, []).append(ref)
    resolved: list[str] = []
    for opt in options:
        clean = " ".join(opt.split())
        matches = by_text.get(clean) or by_text.get(clean.replace("（", "(").replace("）", ")").replace(" ", ""))
        if not matches or len(set(matches)) != 1:
            return None
        resolved.append(matches[0])
    if len(set(resolved)) != len(resolved):
        return None
    return resolved


def _validate_question_text(text, has_choices):
    # Bounded to 160 characters. Catch decoding loops even when punctuation varies.
    compact = "".join(c for c in text.casefold() if c.isalnum())
    if any(compact.count(compact[i:i + 6]) >= 3 for i in range(len(compact) - 5)):
        raise ValueError("repeated question fragment")
    if not has_choices and any(marker in compact for marker in (
        "以下选项", "下列选项", "以下候选", "候选消息如下", "回复选项字母",
        "下方选项", "followingoptions", "optionsbelow",
    )):
        raise ValueError("question refers to absent choices")


def _parse(args, *, candidates, allow_preference_options=False):
    if not isinstance(args, dict) or args.keys() - {"known", "questions"}:
        raise ValueError("unexpected question parameters")
    known = {}
    raw_known = args.get("known")
    for pair in _items([] if raw_known is None else raw_known, 16):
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
        raw_multi = item.get("multi_select")
        multi = False if raw_multi is None else raw_multi
        if type(multi) is not bool or any(q["question"] == question for q in questions):
            raise ValueError("invalid question")
        raw_refs = item.get("candidate_refs")
        raw_options = item.get("options")
        refs = [_normalize_candidate_ref(_text(r, 96), candidates) for r in _items([] if raw_refs is None else raw_refs, MAX_OPTIONS)]
        options = [_text(o, 80) for o in _items([] if raw_options is None else raw_options, MAX_OPTIONS)]
        raw_param = item.get("parameter")
        parameter = _text(raw_param, 48) if raw_param is not None else None
        if refs and options:
            raise ValueError("cannot mix candidate_refs and options")
        if any(not candidates or r not in candidates for r in refs):
            raise ValueError("untrusted candidate")
        if not refs and options and candidates:
            matched_refs = _match_verified_options(options, candidates)
            if matched_refs is not None:
                refs = matched_refs
                options = []
        field_name = (parameter or "").casefold()
        expected = _ENTITY_TYPES.get(field_name)
        if options and (candidates is not None or expected or field_name in {"candidate", "candidates"}):
            if not allow_preference_options or not _typed_preferences(field_name, options):
                raise ValueError("untrusted candidate")
        if refs:
            kinds = {ref[0] if ref[0] in "CGD" else "opaque" for ref in refs}
            if len(kinds) != 1 or (expected and kinds != {expected}):
                raise ValueError("incompatible candidate types")
            if field_name and field_name not in {"candidate", "candidates"} and not expected:
                raise ValueError("unknown candidate parameter")
            if len(set(refs)) != len(refs):
                raise ValueError("invalid options")
            options = [_text(candidates[r], 96) for r in refs]
        if len(set(options)) != len(options) or (multi and not options):
            raise ValueError("invalid options")
        _validate_question_text(question, bool(options))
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
        "Ask each question once. Never announce missing options or put choice lists in question text. "
        "List known values. Accept free text. Never request secrets or authorization, confirm writes or claim success."
        + (" For entities use candidate_refs of one type. Omit parameter or use contact, group, document. "
           "Only offer other options for time (HH:MM), date (YYYY-MM-DD) or duration_minutes (digits). "
           "Otherwise ask for free text." if candidates is not None else ""),
        _SCHEMA,
        parse_arguments=partial(
            _parse,
            candidates=None if candidates is None else dict(candidates),
            allow_preference_options=allow_preference_options,
        ),
        strict=False,
    )


ASK_USER_QUESTION = ask_user_question()
