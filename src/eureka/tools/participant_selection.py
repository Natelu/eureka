"""Server-held selection for an attendee change; a choice is not write approval."""
from dataclasses import dataclass, field
import re

from eureka.tools.ask_user_question import UserQuestions
from eureka.workplace.query import name_key


@dataclass(frozen=True)
class ParticipantClarification:
    asked: UserQuestions
    state: dict = field(repr=False)


def _line(value, limit):
    return " ".join(value.split())[:limit]


def participant_clarification(spec, match, matches):
    """Preserve the exact event and all previously resolved identities, encrypted on handoff."""
    query, candidates = matches.ambiguous[0]
    options, rows = [], []
    for candidate in candidates[:8]:
        name, hint = candidate.label, candidate.hint or ""
        label = _line(f"{name}（{hint}）" if hint else name, 80)
        rows.append({"ref": f"C{len(rows) + 1}", "staff_id": candidate.ref, "name": name, "hint": hint})
        options.append(label)
    if len(rows) < 2:
        return None
    pinned = {}
    for staff in matches.staff:
        pinned.setdefault(staff["name"], []).append(staff["staff_id"])
    names = list(dict.fromkeys([staff["name"] for staff in matches.staff] +
                               [name for name, _ in matches.ambiguous]))
    verb = "添加" if spec["action"] == "add_attendees" else "移除"
    asked = UserQuestions(
        {"会议": _line(match.summary, 120) or "未命名日程", "操作": f"{verb}参会人"},
        [{"question": f"要{verb}哪位「{_line(query, 60)}」？请回复姓名、部门或选项。",
          "parameter": "attendee_names", "multi_select": False, "options": options,
          "candidate_refs": [row["ref"] for row in rows]}],
    )
    return ParticipantClarification(asked, {
        "spec": {**spec, "context_refs": [match.ref], "select_one": True},
        "names": names, "query": query, "pins": pinned, "candidates": rows,
    })


def selected_participant_change(saved, asked, reply):
    """Accept an explicit, unique answer to the original question only.

    The selected ID is rechecked by the directory Gateway before a confirmation
    can be prepared. A bare name shared by several candidates is not a selection.
    """
    if not saved or not asked or not isinstance(reply, str):
        return None
    rows = saved["candidates"]
    choices = asked.selection(reply)
    if choices and len(choices) == 1:
        matched = [row for row in rows if row["ref"] == choices[0]["ref"]]
    else:
        core = reply.strip().rstrip("。！!").strip()
        if len(core) < 2 or len(core) > 80:
            return None
        core = re.sub(r"^(?:选|选择|就是|是|就用)", "", core)
        core = re.sub(r"(?:那个|那位|这个|这位|吧)$", "", core)
        key = name_key(core)
        exact = [row for row in rows if key == name_key(row["name"])
                 or (row["hint"] and key == name_key(row["name"] + "（" + row["hint"] + "）"))]
        matched = exact or [row for row in rows if row["hint"] and len(key) >= 2
                            and key in name_key(row["hint"])]
    if len(matched) != 1:
        return None
    person = matched[0]
    pins = {name: list(ids) for name, ids in saved["pins"].items()}
    if person["staff_id"] not in pins.setdefault(person["name"], []):
        pins[person["name"]].append(person["staff_id"])
    names = tuple(dict.fromkeys(person["name"] if name == saved["query"] else name for name in saved["names"]))
    return dict(saved["spec"]), names, pins

def repeats_participant_query(saved, reply):
    """Repeated ambiguous name is still an answer, not a new office goal."""
    if not saved or not isinstance(reply, str):
        return False
    key = name_key(reply.strip().rstrip("。！!"))
    return any(key == name_key(value) for value in
               [saved["query"], *(row["name"] for row in saved["candidates"])])
