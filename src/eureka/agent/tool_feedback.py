"""Build bounded validation feedback using trusted schema names, never model-supplied values."""

import json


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
            for key, child in fields.items():
                if len(issues) >= 5:
                    break
                field = f"{path}.{key}" if path != "arguments" else key
                if key in value:
                    if path == "arguments":
                        present.append(key)
                    check(child, value[key], field)
                elif key in schema.get("required", []) and not (
                    isinstance(child.get("type"), list) and "null" in child["type"]
                ):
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
    return (" No operation was performed by the rejected call. " + action +
            "Correct the call using this validation report and the admitted tool schemas. "
            "Preserve requested recipients and deadlines. Do not turn an assignment into a personal todo. "
            "Ask for clarification only for genuinely missing business details. Validation report: "
            + json.dumps(feedback, ensure_ascii=True, separators=(",", ":")))
