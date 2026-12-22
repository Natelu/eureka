"""Build bounded validation feedback using trusted schema names, never model-supplied values."""

import json

from eureka.tools.calendar_tools import CALENDAR_PROPOSE_FUNCTION


# Parser messages are not generally safe to echo. Map known cross-field failures to static hints.
_HINTS = {
    "invalid goal action": ("objectives", "Declare the operation. Writes require create, update, delete, complete or reopen."),
    "invalid goal audience": ("objectives", "Creation requires self, named, named_self or group. Include targets for named recipients."),
    "invalid goal dates": ("objectives", "Use both inclusive calendar dates in YYYY-MM-DD format."),
    "invalid personal todo due_time": ("due_time", "Use ISO 8601 with +08:00, retaining the requested deadline."),
    "invalid todo executor scope": ("executor_scope", "Select the allowed scope matching the requested recipients."),
    "todo executor scope conflicts with the listed names": ("executor_names", "Supply names only for named scope."),
    "invalid todo subject": ("subject", "Use a nonempty single-line title up to 120 characters."),
    "unknown conversation reference": ("context_ref", "Use a verified reference from this conversation."),
    "invalid calendar summary": ("summary", "Provide a concise single-line title (1-120 chars)."),
    "invalid calendar is_all_day flag": ("is_all_day", "Set is_all_day to boolean false for timed events or true for all-day events."),
    "missing calendar start_at": ("start_at", "Provide start_at in ISO 8601 with +08:00 (e.g. 2026-12-22T15:00:00+08:00) for timed events."),
    "invalid calendar start_at format": ("start_at", "Use ISO 8601 datetime with +08:00 (e.g. 2026-12-22T15:00:00+08:00)."),
    "missing calendar end_at": ("end_at", "Provide end_at in ISO 8601 with +08:00 after start_at, or omit it for 30 min default."),
    "invalid calendar end_at format": ("end_at", "Use ISO 8601 datetime with +08:00 after start_at (e.g. 2026-12-22T16:00:00+08:00)."),
    "calendar end_at must be after start_at": ("end_at", "end_at must be strictly later than start_at."),
    "invalid calendar proposal times": ("start_at", "Provide start_at and end_at in ISO 8601 with +08:00 (e.g. 2026-12-22T15:00:00+08:00)."),
    "timed event must not specify start_date/end_date": ("start_date", "Omit start_date and end_date when is_all_day is false; use start_at and end_at."),
    "all-day event must not specify start_at/end_at": ("start_at", "Omit start_at and end_at when is_all_day is true; use start_date and end_date."),
    "invalid all-day date format": ("start_date", "Provide both start_date and end_date as YYYY-MM-DD when is_all_day is true."),
    "all-day date span out of bounds": ("end_date", "Ensure start_date <= end_date and span is within 14 days."),
    "calendar batch events cannot be combined with top-level event fields": ("events", "Provide EITHER top-level single-event fields OR ONLY events[], never both."),
    "invalid colleague name": ("attendee_names", "Provide clean single-line colleague names up to 60 characters."),
    "invalid attendee_group_name": ("attendee_group_name", "Provide a single-line group name without newlines."),
    "invalid reminder minutes": ("reminder_minutes", "Provide an integer between 0 and 40320 minutes."),
    "invalid calendar location": ("location", "Provide a concise single-line location or omit it."),
    "invalid calendar description": ("description", "Provide non-empty notes or omit description."),
    "invalid calendar request": ("start_at", "Use ISO 8601 datetimes with +08:00 offset (start_at < end_at) and single-line summary."),
    "single reference required": ("context_ref", "Omit context_ref when creating multiple events in a batch."),
    "invalid target calendar date range": ("target_start_date", "Provide both target_start_date and target_end_date in YYYY-MM-DD format."),
    "target calendar date range out of bounds": ("target_end_date", "Ensure target_start_date <= target_end_date within 31 days."),
}
_TYPES = {"string": str, "boolean": bool, "integer": int, "array": list, "object": dict}


def validation_feedback(tool, arguments, error):
    """Use only static schema field names, positions and small enum constraints."""
    issues = []
    present = []

    def constraints(schema, path):
        result = {k: schema[k] for k in ("type", "minItems", "maxItems", "minimum", "maximum")
                  if k in schema}
        # History references are dynamic. Do not persist their values in a rejection.
        if "enum" in schema and len(schema["enum"]) <= 12 and path != "context_ref":
            result["enum"] = schema["enum"]
        return result

    def check(schema, value, path="arguments"):
        if len(issues) >= 5:
            return
        kind = schema.get("type")
        if isinstance(kind, list):
            allowed_types = tuple(_TYPES[k] for k in kind if k in _TYPES)
            allows_null = "null" in kind
            if value is None:
                if not allows_null:
                    issues.append(dict(field=path, reason="wrong_type", expected=constraints(schema, path)))
                return
            if allowed_types and type(value) not in allowed_types:
                issues.append(dict(field=path, reason="wrong_type", expected=constraints(schema, path)))
                return
        else:
            expected = _TYPES.get(kind) if isinstance(kind, str) else None
            if expected and type(value) is not expected:
                issues.append(dict(field=path, reason="wrong_type", expected=constraints(schema, path)))
                return
        if "enum" in schema and value not in schema["enum"]:
            issues.append(dict(field=path, reason="invalid_choice", expected=constraints(schema, path)))
        elif isinstance(value, dict):
            fields = schema.get("properties", {})
            if value.keys() - fields.keys() and schema.get("additionalProperties") is False:
                issues.append(dict(field=path, reason="unexpected_fields", allowed=list(fields)))
            # Diagnose invalid supplied values before spending the issue budget on absent keys.
            if path == "arguments":
                present.extend(key for key in fields if key in value)
            for key, child in sorted(fields.items(), key=lambda item: item[0] not in value):
                if len(issues) >= 5:
                    break
                field = f"{path}.{key}" if path != "arguments" else key
                if key in value:
                    check(child, value[key], field)
                elif key in schema.get("required", []):
                    issues.append(dict(field=field, reason="missing", expected=constraints(child, field)))
        elif isinstance(value, list):
            if not schema.get("minItems", 0) <= len(value) <= schema.get("maxItems", len(value)):
                issues.append(dict(field=path, reason="invalid_length", expected=constraints(schema, path)))
            if isinstance(schema.get("items"), dict):
                for i, item in enumerate(value[:10]):
                    check(schema["items"], item, f"{path}[{i}]")

    check(tool.parameters, arguments)
    if tool.name == "plan_task" and isinstance(arguments, dict) and isinstance(arguments.get("objectives"), list):
        for i, item in enumerate(arguments["objectives"][:8]):
            if not isinstance(item, dict):
                continue
            kind = item.get("kind")
            fields = {"quantity", "targets", "audience", "due_times"} if (
                kind not in ("calendar_write", "todo_write") or item.get("action") != "create"
            ) else set()
            if kind != "calendar":
                fields.update(("start_date", "end_date"))
            for field in sorted(fields.intersection(item)):
                if len(issues) < 5:
                    issues.append(dict(field=f"objectives[{i}].{field}", reason="not_applicable",
                                       hint="Remove this field entirely. A simple read needs only kind."))
            if kind == "calendar" and ("start_date" in item) != ("end_date" in item) and len(issues) < 5:
                field = "end_date" if "start_date" in item else "start_date"
                issues.append(dict(field=f"objectives[{i}].{field}", reason="required",
                                   hint="Provide both inclusive dates, equal for a single day."))
    # Keep the parser's actionable condition even when other schema keys are missing.
    if tool.name == CALENDAR_PROPOSE_FUNCTION and str(error) in _HINTS:
        field, hint = _HINTS[str(error)]
        matching = next((item for item in issues if item["field"] == field), None)
        if matching is not None:
            matching["hint"] = hint
        else:
            issues.insert(0, dict(field=field, reason="invalid_arguments", hint=hint))
            del issues[5:]
    if not issues:
        field, hint = _HINTS.get(str(error), ("arguments", "Check formats, field combinations and verified references."))
        issues.append(dict(field=field, reason="invalid_arguments", hint=hint))
    return {"tool": tool.name, "provided_fields": present, "errors": issues}


def repair_instruction(feedback, *, repeated=False):
    if feedback.get("category") == "incomplete_goal":
        if feedback["errors"][0]["reason"] == "requested_outcomes_mismatch":
            return (" Compare every clause of the original request with the evidence. Fetch missing results. "
                    "Otherwise include requested with the verified kind for each result. Validation report: "
                    + json.dumps(feedback, ensure_ascii=True, separators=(",", ":")))
        return (" Completion rejected. Inspect goal_items, use the next missing tool or clarify missing details. "
                "If all have evidence, return only JSON with all completed IDs and an empty remaining array. "
                "Do not repeat verified actions. Validation report: "
                + json.dumps(feedback, ensure_ascii=True, separators=(",", ":")))
    if feedback.get("category") == "goal_conflict" and any(
        err.get("reason") == "already_satisfied" for err in feedback.get("errors", ())
    ):
        return (
            " No operation was performed by the rejected call. ALL planned objectives in goal_items are ALREADY "
            "satisfied—do NOT call any tool again. Call NO tool and return ONLY the completion JSON matching "
            'goal_items (e.g. {"completed":["O1"],"remaining":[]}). If resuming an interrupted turn and the '
            "user's latest reply requests a NEW action not in goal_plan (such as creating a todo or event from "
            "the displayed result), return exactly NEW_REQUEST without tools. Validation report: "
            + json.dumps(feedback, ensure_ascii=True, separators=(",", ":"))
        )
    action = ("The same error recurred. Rebuild from the original request using only required fields and "
              "explicitly requested details. Do not repeat the rejected call. " if repeated else "")
    guidance = ""
    if feedback.get("tool") == CALENDAR_PROPOSE_FUNCTION and not feedback.get("category"):
        guidance = (
            "Return the complete event, preserving the requested title, attendees and video setting. "
            "For timed events set is_all_day=false, resolve start_at against the supplied local date "
            "with +08:00, and calculate end_at from any stated duration. For all-day events use "
            "inclusive start_date/end_date and null for nullable timestamps. Never copy example dates. "
        )
    elif feedback.get("tool") == "propose_my_todo":
        guidance = "Preserve requested recipients and deadlines. Do not turn an assignment into a personal todo. "
    return (" No operation was performed by the rejected call. " + action +
            "Correct the call using this validation report and the admitted tool schemas. "
            "Include every required key. Use null only where allowed and no value applies. " + guidance +
            "Ask for clarification only for genuinely missing business details. Validation report: "
            + json.dumps(feedback, ensure_ascii=True, separators=(",", ":")))
