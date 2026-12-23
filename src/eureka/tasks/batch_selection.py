"""Reusable DingTalk native form-card multi-selection and bounded batch execution."""
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import re
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

import requests
from psycopg.pq import TransactionStatus

from eureka.tasks import goal_controller, memory_clear
from eureka.identity.admission import actor_admitted, actor_list
from eureka.identity.authorization import Principal, record_personal_activity
from eureka.integrations.dingtalk.calendar_write import (
    _provider_json, _provider_response,
    _request_body, _segment, calendar_delete_plan, calendar_update_plan, calendar_write_plan,
    fetch_calendar_event_detail, meeting_mutation_is_current, observed_calendar_plan,
)
from eureka.integrations.dingtalk.dws_todo_write import (
    todo_delete_plan, todo_done_plan, todo_update_plan, verify_dws_todo_mutation_once,
)
from eureka.integrations.dingtalk.reply import ORIGIN
from eureka.integrations.dingtalk.presentation import AI_SIGNATURE
from eureka.integrations.dingtalk.todo import (
    CREATE_PATH as TODO_CREATE_PATH, _identifier as _todo_identifier,
    parse_todo_request, personal_todo_plan,
)
from eureka.tasks.calendar_request import bind_calendar_request, meeting_card_time, parse_calendar_request
from eureka.tasks.leases import (
    LeasedJob, _lock_active_installation, _require_owner, discard_model_question, finish_with_reply,
)
from eureka.tasks.write_operations import _grant_current

COMMAND = "calendar_batch"
TEMPLATE_SELECTION = "batch_selection_v1"
TEMPLATE_RESULT = "batch_result_v1"
FORM_CARD_TEMPLATE_ID = "c2a6355b-9724-4f7e-9653-d33fcb3311bb.schema"
FORM_FIELD_NAME = "selected_items"
CUSTOM_TIME_FIELD_NAME = "custom_time"
RESET_TIME_FIELD = "reset_time"
MAX_BATCH_ITEMS = 10
CALENDAR_BATCH_KINDS = frozenset({"calendar_create", "calendar_update", "calendar_delete", "meeting_attendees", "calendar_target"})
TODO_BATCH_KINDS = frozenset({"todo_create", "todo_complete", "todo_update", "todo_delete"})
DOC_BATCH_KINDS = frozenset({"doc_read"})
VALID_KINDS = CALENDAR_BATCH_KINDS | TODO_BATCH_KINDS | DOC_BATCH_KINDS
_UNSET = object()


class MeetingSelectionAlreadyOpen(Exception):
    """This private chat already has an actionable attendee selection."""


def is_todo_batch_kind(kind: str) -> bool:
    return kind in TODO_BATCH_KINDS


def is_doc_batch_kind(kind: str) -> bool:
    return kind in DOC_BATCH_KINDS


def _select_batch_cipher(kind: str, calendar_cipher, todo_cipher, doc_cipher=_UNSET):
    if is_doc_batch_kind(kind):
        return calendar_cipher if doc_cipher is _UNSET else doc_cipher
    if is_todo_batch_kind(kind):
        return calendar_cipher if todo_cipher is _UNSET else todo_cipher
    return calendar_cipher


@dataclass(frozen=True)
class BatchOption:
    index: str
    label: str
    request_json: str

    def to_dict(self) -> dict:
        return {"index": self.index, "label": self.label, "request_json": self.request_json}

    @classmethod
    def from_dict(cls, data: dict) -> "BatchOption":
        if not isinstance(data, dict):
            raise ValueError("invalid batch option")
        idx, label, req = data.get("index"), data.get("label"), data.get("request_json")
        if not all(isinstance(v, str) and v.strip() for v in (idx, label, req)):
            raise ValueError("invalid batch option fields")
        return cls(index=idx, label=label, request_json=req)


@dataclass(frozen=True)
class BatchSelectionSpec:
    kind: str
    title: str
    description: str
    field_label: str
    items: tuple[BatchOption, ...]
    default_all: bool = False
    replacement: bool = False
    revision: str = ""

    def __post_init__(self):
        if self.kind not in VALID_KINDS:
            raise ValueError("unsupported batch selection kind")
        if self.revision and (self.kind != "meeting_attendees" or not re.fullmatch(r"[a-f0-9]{16}", self.revision)):
            raise ValueError("invalid meeting card revision")
        if not 1 <= len(self.items) <= MAX_BATCH_ITEMS:
            raise ValueError("batch selection item count out of bounds")

    def to_fallback_text(self) -> str:
        lines = [self.title, self.description]
        lines.extend(f"• {item.label}" for item in self.items)
        return "\n".join(lines)

    def to_json(self) -> str:
        return json.dumps({
            "kind": self.kind,
            "title": self.title,
            "description": self.description,
            "field_label": self.field_label,
            "default_all": self.default_all,
            **({"replacement": True} if self.replacement else {}),
            **({"revision": self.revision} if self.revision else {}),
            "items": [item.to_dict() for item in self.items],
        }, ensure_ascii=False, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> "BatchSelectionSpec":
        data = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("invalid batch selection payload")
        items = tuple(BatchOption.from_dict(item) for item in data.get("items", []))
        return cls(
            kind=data["kind"],
            title=data["title"],
            description=data["description"],
            field_label=data["field_label"],
            items=items,
            default_all=bool(data.get("default_all", False)),
            replacement=data.get("replacement") is True,
            revision=data.get("revision", ""),
        )


@dataclass(frozen=True)
class ParsedFormCallback:
    corp_id: str | None
    batch_id: UUID
    user_id: str
    cancelled: bool
    selected_indices: tuple[str, ...]
    question_proof: str | None = None
    out_track_id: str | None = None
    custom_text: str | None = None
    reset_token: str | None = None


@dataclass(frozen=True)
class BatchCallbackOutcome:
    status: str
    batch_id: UUID
    card_params: dict[str, str]


def build_form_card_params(batch_id: UUID, spec: BatchSelectionSpec, *, field_suffix: str = "") -> dict[str, str]:
    """Build stringified cardParamMap for DingTalk's native form template."""
    # DingTalk's MULTI_CHECKBOX_GROUP widget mishandles falsy/numeric "0" option values and
    # object-shaped defaultValue payloads; always use non-numeric values and no defaultValue.
    custom_label = getattr(spec, "custom_text_label", None)
    field_type = getattr(spec, "field_type", None) or "MULTI_CHECKBOX_GROUP"
    custom_field_type = getattr(spec, "custom_field_type", None) or "TEXT"
    fields: list[dict] = []
    if spec.items:
        fields.append({
            "name": f"{FORM_FIELD_NAME}{field_suffix}",
            "label": spec.field_label,
            "type": field_type,
            "required": not bool(custom_label),
            "options": [{"value": item.index, "text": item.label} for item in spec.items],
        })
    if custom_label:
        fields.append({
            "name": f"{CUSTOM_TIME_FIELD_NAME}{field_suffix}",
            "label": custom_label,
            "type": custom_field_type,
            "placeholder": getattr(spec, "custom_text_placeholder", None) or "如：明天 16:00 或 12-23 10:00",
            "required": not bool(spec.items),
        })
    return {
        "question_id": str(batch_id),
        "question_title": spec.title,
        "question_desc": f"{spec.description}\n{AI_SIGNATURE}",
        "card_status": "pending",
        "form_btn_text": "待确认",
        "selected_text": "",
        "selected_values": "[]",
        "form": json.dumps({"fields": fields}, ensure_ascii=False, separators=(",", ":")),
    }


def build_form_card_update(*, card_status: str, description: str, button_text: str,
                           selected_text: str | None = None) -> dict[str, str]:
    params = {
        "card_status": card_status,
        "question_desc": f"{description}\n{AI_SIGNATURE}",
        "form_btn_text": button_text,
    }
    if selected_text is not None:
        params["selected_text"] = selected_text
    return params


def _read_selected_values(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    if isinstance(value, dict):
        raw = value.get("value")
        if isinstance(raw, list):
            return [str(v).strip() for v in raw if str(v).strip()]
        if raw is not None and str(raw).strip():
            return [str(raw).strip()]
        return []
    text = str(value).strip()
    if not text:
        return []
    if text.startswith("["):
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                return [str(v).strip() for v in parsed if str(v).strip()]
        except ValueError:
            pass
    return [text]


_SHANGHAI = ZoneInfo("Asia/Shanghai")


def _read_versioned_form_field(form: dict, base_name: str):
    """Read the highest-generation field matching base_name or base_name_r<hex>."""
    best_gen = -1
    best_key = None
    prefix = f"{base_name}_r"
    for key in form:
        if not isinstance(key, str):
            continue
        if key == base_name:
            gen = 0
        elif key.startswith(prefix):
            suffix = key[len(prefix):]
            if not 1 <= len(suffix) <= 20 or not all(ch in "0123456789abcdef" for ch in suffix):
                continue
            gen = int(suffix, 16) + 1
        else:
            continue
        if gen > best_gen:
            best_gen = gen
            best_key = key
    return form.get(best_key) if best_key is not None else None


def _read_custom_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, dict):
        value = value.get("value") if "value" in value else (
            value.get("timestamp") if "timestamp" in value else value.get("text")
        )
    if value in (0, "0"):
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if ts > 1e11:
            ts /= 1000.0
        try:
            dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(_SHANGHAI)
            return dt.strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    cleaned = " ".join(value.split()).strip()
    if not cleaned or len(cleaned) > 120 or not all(ch.isprintable() for ch in cleaned):
        return None
    if cleaned.isdigit() and len(cleaned) in (10, 13):
        ts = int(cleaned) / (1000.0 if len(cleaned) == 13 else 1.0)
        try:
            dt = datetime.fromtimestamp(ts, tz=timezone.utc).astimezone(_SHANGHAI)
            return dt.strftime("%Y-%m-%d %H:%M")
        except (OSError, OverflowError, ValueError):
            return None
    return cleaned


def parse_stream_form_callback(payload: dict, *, on_ignored=None) -> ParsedFormCallback | None:
    """Parse DingTalk Stream /v1.0/card/instances/callback for a native form card submission.

    Returns None for non-business card callbacks (neither form submission nor cancellation).
    """
    if not isinstance(payload, dict):
        raise ValueError("form callback payload must be a dict")
    corp_id = payload.get("corpId")
    if corp_id is not None and (not isinstance(corp_id, str) or not corp_id.strip()):
        raise ValueError("invalid corpId")
    user_id = payload.get("userId")
    if not isinstance(user_id, str) or not user_id.strip():
        raise ValueError("missing userId")

    content = payload.get("content")
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            raise ValueError("invalid callback content JSON") from None
    if not isinstance(content, dict):
        content = {}
    value_obj = payload.get("value")
    if isinstance(value_obj, str):
        try:
            value_obj = json.loads(value_obj)
        except ValueError:
            value_obj = {}
    if not isinstance(value_obj, dict):
        value_obj = {}
    private_data = content.get("cardPrivateData") or value_obj.get("cardPrivateData")
    if not isinstance(private_data, dict):
        private_data = content
    params = private_data.get("params") or content.get("params") or value_obj.get("params")
    if not isinstance(params, dict):
        params = {}

    raw_track = payload.get("outTrackId") or content.get("outTrackId") or value_obj.get("outTrackId")
    if not raw_track:
        action_ids = private_data.get("actionIds")
        if isinstance(action_ids, list) and action_ids and isinstance(action_ids[0], str):
            raw_track = action_ids[0]
    if not isinstance(raw_track, str) or not raw_track.strip():
        raise ValueError("missing outTrackId")
    raw_track = raw_track.strip()
    question_track = re.fullmatch(r"q([0-9a-f]{32})-([A-Za-z0-9_-]{22})", raw_track)
    try:
        batch_id = UUID(question_track[1] if question_track else raw_track)
    except ValueError:
        raise ValueError("invalid batch outTrackId") from None

    cancel_flag = params.get("user_cancel")
    cancelled = cancel_flag is True or (isinstance(cancel_flag, str) and cancel_flag.lower() in ("true", "1", "yes"))
    form = params.get("form")
    if question_track and not cancelled and isinstance(form, str) and form.lstrip().startswith("{"):
        try:
            form = json.loads(form)
        except ValueError:
            raise ValueError("invalid form JSON") from None
    # A click on the card background (fromConfig) or a form_update marker
    # without submitted values is not permission to act on a selection.
    reset = params.get(RESET_TIME_FIELD) if question_track and not cancelled else None
    if reset and not isinstance(form, dict):
        form = {}
    if not cancelled and not isinstance(form, dict):
        if on_ignored:
            reason = ("card_surface" if "fromConfig" in params else
                      "form_update_marker" if form == "form_update" else
                      "missing_form" if form is None else "unsupported_form")
            on_ignored(reason)
        return None
    if question_track and not cancelled and not reset:
        tokens = _read_selected_values(_read_versioned_form_field(form, RESET_TIME_FIELD))
        if len(tokens) > 1:
            raise ValueError("multiple time reset options")
        reset = tokens[0] if tokens else None
    if reset is not None and (not isinstance(reset, str) or not re.fullmatch(r"[A-Za-z0-9_-]{22}", reset)):
        raise ValueError("invalid time reset proof")
    selected = [] if cancelled else _read_selected_values(_read_versioned_form_field(form, FORM_FIELD_NAME))
    custom_text = None if cancelled else _read_custom_text(_read_versioned_form_field(form, CUSTOM_TIME_FIELD_NAME))
    return ParsedFormCallback(
        corp_id=corp_id.strip() if corp_id is not None else None,
        batch_id=batch_id,
        user_id=user_id.strip(),
        cancelled=cancelled,
        selected_indices=tuple(selected),
        question_proof=question_track[2] if question_track else None,
        out_track_id=raw_track if question_track else None,
        custom_text=custom_text,
        reset_token=reset,
    )


def pending_meeting_selections(conn, lease, execution, cipher):
    """Find at most one previously sent attendee card in this exact private conversation."""
    principal = execution.principal
    with conn.transaction():
        actor, conversation, kind, command = _require_owner(conn, lease)
        if principal.scope != (*lease.key[:2], actor) or (kind, command) != ("private", "model_query"):
            raise PermissionError("meeting draft edit requires the requester")
        rows = conn.execute(f"""
            SELECT b.task_id, b.batch_id, EXISTS (
                SELECT 1 FROM eureka_secrets.agent_goals g
                WHERE (g.tenant_id,g.installation_id,g.child_task)=(b.tenant_id,b.installation_id,b.task_id)
                  AND (g.state<>'WAITING_SELECTION' OR g.continuation IS NOT NULL)
            ) AS protected FROM batch_selections b
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            JOIN event_inbox child USING (tenant_id,installation_id,event_key)
            JOIN tasks parent ON (parent.tenant_id,parent.installation_id)=(b.tenant_id,b.installation_id)
                             AND child.event_key='model-batch:' || parent.task_id::text
            JOIN event_inbox origin ON (origin.tenant_id,origin.installation_id,origin.event_key)
                                      =(parent.tenant_id,parent.installation_id,parent.event_key)
            JOIN reply_outbox o ON (o.tenant_id,o.installation_id,o.task_id)=(b.tenant_id,b.installation_id,b.task_id)
            WHERE origin.actor_ref=b.actor_ref AND origin.conversation_ref=b.conversation_ref
              AND origin.conversation_kind='private' AND origin.command='model_query'
              AND {memory_clear.after_latest_clear("origin")}
              AND (b.tenant_id,b.installation_id,b.actor_ref,b.conversation_ref,b.credential_ref)
                  =(%s,%s,%s,%s,%s)
              AND b.kind='meeting_attendees' AND b.status='WAITING' AND t.status='WAITING_CONFIRMATION'
              AND b.expires_at>clock_timestamp() AND o.destination_ref=b.actor_ref
              AND o.template=%s AND o.delivery_status IN ('ACCEPTED','DELIVERED')
              AND o.accepted_at<=%s
            ORDER BY b.batch_id LIMIT 2
        """, (*principal.scope, conversation, execution.credential_ref,
              TEMPLATE_SELECTION, execution.received_at)).fetchall()
        if not rows or not _grant_current(conn, principal, execution.credential_ref):
            return ()
        if len(rows) > 1:
            return tuple((batch_id, None, protected) for _, batch_id, protected in rows)
        task_id, batch_id, protected = rows[0]
        if protected:
            return ((batch_id, None, True),)
        entry = take_batch_selection_card(conn, principal, task_id, cipher)
        return ((*entry, False),) if entry else ()


def _expire_locked_meeting_selection(conn, key, batch_id):
    conn.execute("UPDATE batch_selections SET status='EXPIRED' WHERE batch_id=%s", (batch_id,))
    conn.execute("UPDATE tasks SET status='EXPIRED' WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)", key)
    conn.execute("DELETE FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (batch_id,))


def expire_undelivered_meeting_selection(conn, key, batch_id):
    """A definite delivery failure must not leave a hidden editable/usable selection."""
    row = conn.execute("""
        SELECT 1 FROM batch_selections b JOIN tasks t USING (tenant_id,installation_id,task_id)
        WHERE (b.tenant_id,b.installation_id,b.task_id,b.batch_id)=(%s,%s,%s,%s)
          AND b.kind='meeting_attendees' AND b.status='WAITING' AND t.status='WAITING_CONFIRMATION'
        FOR UPDATE OF b,t
    """, (*key, batch_id)).fetchone()
    if row:
        _expire_locked_meeting_selection(conn, key, batch_id)
        conn.execute("""
            UPDATE eureka_secrets.agent_goals SET state='BLOCKED'
            WHERE (tenant_id,installation_id,child_task)=(%s,%s,%s) AND state='WAITING_SELECTION'
        """, key)
    return row is not None


def stage_batch_selection(conn, lease, principal: Principal, credential_ref: UUID,
                          spec: BatchSelectionSpec, cipher, *, replaces: UUID | None = None,
                          refresh_from: str | None = None) -> bool:
    """Create a WAITING_CONFIRMATION batch task and outbox form card in the parent model_query transaction."""
    actor, conversation, kind, command = _require_owner(conn, lease)
    if kind != "private" or command != "model_query" or principal.scope != (*lease.key[:2], actor):
        raise PermissionError("batch selection requires the original private model task")
    if not _grant_current(conn, principal, credential_ref):
        return False

    if spec.kind == "meeting_attendees":
        scope = (*principal.scope, conversation)
        memory_clear.lock_context_scope(conn, scope)
        if not memory_clear.handoff_context_current(conn, lease.key):
            return False
        if replaces is None and conn.execute("""
            SELECT 1 FROM batch_selections
            WHERE (tenant_id,installation_id,actor_ref,conversation_ref)=(%s,%s,%s,%s)
              AND kind='meeting_attendees' AND status='WAITING' AND expires_at>clock_timestamp()
            LIMIT 1
        """, scope).fetchone():
            raise MeetingSelectionAlreadyOpen()
    if replaces is not None:
        if spec.kind != "meeting_attendees" or not spec.replacement:
            raise ValueError("only a versioned meeting attendee card may be replaced")
        previous = conn.execute(f"""
            SELECT b.task_id FROM batch_selections b JOIN tasks t USING (tenant_id,installation_id,task_id)
            JOIN event_inbox child USING (tenant_id,installation_id,event_key)
            JOIN tasks parent ON (parent.tenant_id,parent.installation_id)=(b.tenant_id,b.installation_id)
                             AND child.event_key='model-batch:' || parent.task_id::text
            JOIN event_inbox origin ON (origin.tenant_id,origin.installation_id,origin.event_key)
                                      =(parent.tenant_id,parent.installation_id,parent.event_key)
            WHERE origin.actor_ref=b.actor_ref AND origin.conversation_ref=b.conversation_ref
              AND origin.conversation_kind='private' AND origin.command='model_query'
              AND {memory_clear.after_latest_clear("origin")}
              AND (b.tenant_id,b.installation_id,b.actor_ref,b.conversation_ref,b.credential_ref,b.batch_id)
                  =(%s,%s,%s,%s,%s,%s)
              AND b.kind='meeting_attendees' AND b.status='WAITING' AND t.status='WAITING_CONFIRMATION'
              AND b.expires_at>clock_timestamp()
            FOR UPDATE OF b,t
        """, (*principal.scope, conversation, credential_ref, replaces)).fetchone()
        if previous is None:
            return False
        old_goals = conn.execute("""
            SELECT state, continuation IS NOT NULL
            FROM eureka_secrets.agent_goals WHERE (tenant_id,installation_id,child_task)=(%s,%s,%s)
            FOR UPDATE
        """, (*lease.key[:2], previous[0])).fetchall()
        if any(state != "WAITING_SELECTION" or has_continuation for state, has_continuation in old_goals):
            return False

    if refresh_from is not None:
        if replaces is None:
            raise ValueError("a refresh requires an existing card")
        # Lock the delivered outbox row and use a compare-and-swap over the encrypted
        # spec. Concurrent edits and form callbacks must not reuse stale values.
        row = conn.execute("""
            SELECT p.sealed_items FROM eureka_secrets.batch_selection_payloads p
            JOIN reply_outbox o ON (o.tenant_id,o.installation_id,o.task_id)=(%s,%s,%s)
            WHERE p.batch_id=%s AND o.template=%s AND o.destination_ref=%s
              AND o.delivery_status IN ('ACCEPTED','DELIVERED')
            FOR UPDATE OF o
        """, (*lease.key[:2], previous[0], replaces, TEMPLATE_SELECTION, actor)).fetchone()
        if row is None:
            return False
        current = BatchSelectionSpec.from_json(cipher.open_batch_payload(principal, replaces, row[0], part="items"))
        if current.revision != refresh_from:
            return False
        revision = uuid4().hex[:16]
        spec = replace(spec, revision=revision, description=spec.description.replace(
            "会议草稿已更新，旧卡已失效。请在本卡重新勾选。", "会议草稿已更新，请在本卡重新勾选。",
        ), items=tuple(replace(item, index=f"v{revision}_{i}")
                       for i, item in enumerate(spec.items, 1)))
        sealed = cipher.seal_batch_payload(principal, replaces, spec.to_json(), part="items")
        conn.execute("""
            UPDATE eureka_secrets.batch_selection_payloads SET sealed_items=%s
            WHERE batch_id=%s
        """, (sealed, replaces))
        conn.execute("""
            UPDATE reply_outbox SET delivery_status='PENDING', started_at=NULL, accepted_at=NULL,
                                    process_query_key=NULL, verification_count=0, next_verification_at=DEFAULT
            WHERE (tenant_id,installation_id,task_id,template)=(%s,%s,%s,%s)
        """, (*lease.key[:2], previous[0], TEMPLATE_SELECTION))
        conn.execute("UPDATE tasks SET status='SUCCEEDED' WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)", lease.key)
        conn.execute("DELETE FROM jobs WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)", lease.key)
        discard_model_question(conn, lease)
        return True

    if spec.revision:
        spec = replace(spec, revision="", items=tuple(
            replace(item, index=f"opt_{i}") for i, item in enumerate(spec.items, 1)
        ))
    event_key = f"model-batch:{lease.task_id}"
    inserted = conn.execute("""
        INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                 conversation_kind, command)
        VALUES (%s,%s,%s,%s,%s,'private',%s)
        ON CONFLICT DO NOTHING RETURNING event_key
    """, (lease.tenant, lease.installation, event_key, actor, conversation, COMMAND)).fetchone()
    if inserted is not None:
        if replaces is not None:
            _expire_locked_meeting_selection(conn, (*lease.key[:2], previous[0]), replaces)
        child_task_id = uuid4()
        batch_id = uuid4()
        conn.execute("""
            INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status, trace_id)
            VALUES (%s,%s,%s,%s,'WAITING_CONFIRMATION',%s)
        """, (lease.tenant, lease.installation, event_key, child_task_id, lease.trace_id or lease.task_id))
        if replaces is None:
            goal_controller.transition(conn, lease, "WAITING_SELECTION", child=child_task_id)
        else:
            # Keep the original goal identity, scope and expiry across text edits. The edit
            # turn is not a new independent goal and cannot drop prior objectives.
            conn.execute("""
                UPDATE eureka_secrets.agent_goals SET child_task=%s
                WHERE (tenant_id,installation_id,child_task)=(%s,%s,%s)
            """, (child_task_id, *lease.key[:2], previous[0]))
        conn.execute("""
            INSERT INTO batch_selections
                (tenant_id, installation_id, task_id, batch_id, actor_ref, conversation_ref,
                 credential_ref, kind, status, expires_at)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,'WAITING',clock_timestamp()+interval '5 minutes')
        """, (lease.tenant, lease.installation, child_task_id, batch_id, actor, conversation,
              credential_ref, spec.kind))
        sealed = cipher.seal_batch_payload(principal, batch_id, spec.to_json(), part="items")
        conn.execute("""
            INSERT INTO eureka_secrets.batch_selection_payloads (batch_id, sealed_items)
            VALUES (%s,%s)
        """, (batch_id, sealed))
        conn.execute("""
            INSERT INTO reply_outbox (tenant_id, installation_id, task_id, destination_ref,
                                      conversation_kind, template)
            VALUES (%s,%s,%s,%s,'private',%s)
        """, (lease.tenant, lease.installation, child_task_id, actor, TEMPLATE_SELECTION))

    conn.execute("UPDATE tasks SET status='SUCCEEDED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                 lease.key)
    conn.execute("DELETE FROM jobs WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", lease.key)
    discard_model_question(conn, lease)
    return True


def take_batch_selection_card(conn, principal: Principal, task_id: UUID, cipher, *,
                              todo_cipher=_UNSET, doc_cipher=_UNSET):
    """Return (batch_id, spec) while the batch remains confirmable under the active grant."""
    row = conn.execute("""
        SELECT b.batch_id, b.kind, b.credential_ref, p.sealed_items
        FROM batch_selections b
        JOIN eureka_secrets.batch_selection_payloads p USING (batch_id)
        JOIN tasks t USING (tenant_id, installation_id, task_id)
        WHERE b.tenant_id=%s AND b.installation_id=%s AND b.actor_ref=%s AND b.task_id=%s
          AND b.status='WAITING' AND t.status='WAITING_CONFIRMATION'
          AND b.expires_at > clock_timestamp()
    """, (*principal.scope, task_id)).fetchone()
    if row is None or not _grant_current(conn, principal, row[2]):
        return None
    batch_id, kind, _, sealed = row
    active_cipher = _select_batch_cipher(kind, cipher, todo_cipher, doc_cipher)
    if active_cipher is None:
        return None
    spec = BatchSelectionSpec.from_json(active_cipher.open_batch_payload(principal, batch_id, sealed, part="items"))
    return batch_id, spec


def take_batch_result_entry(conn, principal: Principal, task_id: UUID, cipher, *,
                            todo_cipher=_UNSET, doc_cipher=_UNSET):
    """Consume the encrypted batch summary along with its kind (rechecking grant for doc_read)."""
    row = conn.execute("""
        SELECT b.batch_id, b.kind, b.credential_ref, p.sealed_result
        FROM batch_selections b
        JOIN eureka_secrets.batch_selection_payloads p USING (batch_id)
        WHERE b.tenant_id=%s AND b.installation_id=%s AND b.actor_ref=%s AND b.task_id=%s
          AND b.status='DONE' AND p.sealed_result IS NOT NULL AND p.expires_at>clock_timestamp()
    """, (*principal.scope, task_id)).fetchone()
    if row is None:
        return None
    batch_id, kind, credential_ref, sealed = row
    if not _grant_current(conn, principal, credential_ref):
        conn.execute("UPDATE eureka_secrets.batch_selection_payloads SET sealed_result=NULL WHERE batch_id=%s",
                     (batch_id,))
        return None
    active_cipher = _select_batch_cipher(kind, cipher, todo_cipher, doc_cipher)
    if active_cipher is None:
        return None
    text = active_cipher.open_batch_payload(principal, batch_id, sealed, part="result")
    conn.execute("UPDATE eureka_secrets.batch_selection_payloads SET sealed_result=NULL WHERE batch_id=%s",
                 (batch_id,))
    return batch_id, kind, text


def take_batch_result(conn, principal: Principal, task_id: UUID, cipher, *,
                      todo_cipher=_UNSET, doc_cipher=_UNSET):
    """Consume the encrypted batch execution summary for in-place card update or text fallback."""
    entry = take_batch_result_entry(
        conn, principal, task_id, cipher, todo_cipher=todo_cipher, doc_cipher=doc_cipher,
    )
    if entry is None:
        return None
    batch_id, _, text = entry
    return batch_id, text


def handle_batch_form_callback(conn, binding, callback: ParsedFormCallback, cipher, *,
                               todo_cipher=_UNSET, doc_cipher=_UNSET,
                               calendar_actor=None, todo_actor=None, doc_actors=None) -> BatchCallbackOutcome:
    """Authenticate and atomically commit a multi-select form submission or cancellation."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("batch callback must own its transaction")
    if callback.corp_id is not None and callback.corp_id != binding.tenant_id:
        raise PermissionError("batch callback tenant mismatch")

    with conn.transaction():
        if not _lock_active_installation(conn, binding.tenant_id, binding.installation_id):
            raise PermissionError("installation inactive")
        row = conn.execute("""
            SELECT b.task_id, b.kind, b.actor_ref, b.credential_ref, b.status,
                   b.expires_at <= clock_timestamp(), p.sealed_items
            FROM batch_selections b
            LEFT JOIN eureka_secrets.batch_selection_payloads p USING (batch_id)
            JOIN tasks t USING (tenant_id, installation_id, task_id)
            WHERE b.batch_id=%s AND b.tenant_id=%s AND b.installation_id=%s
            FOR UPDATE OF b, t
        """, (callback.batch_id, binding.tenant_id, binding.installation_id)).fetchone()
        if row is None:
            raise PermissionError("unknown batch card")
        task_id, kind, actor_ref, credential_ref, status, is_expired, sealed_items = row
        if actor_ref != callback.user_id:
            raise PermissionError("batch callback user mismatch")
        if is_doc_batch_kind(kind):
            if doc_actors is not None and not actor_admitted(actor_ref, doc_actors):
                raise PermissionError("batch callback actor not admitted for doc read")
        elif is_todo_batch_kind(kind):
            if todo_actor is not None and not actor_admitted(actor_ref, todo_actor):
                raise PermissionError("batch callback actor not admitted for todo pilot")
        else:
            if calendar_actor is not None and not actor_admitted(actor_ref, calendar_actor):
                raise PermissionError("batch callback actor not admitted for calendar pilot")
        active_cipher = _select_batch_cipher(kind, cipher, todo_cipher, doc_cipher)
        if active_cipher is None:
            raise PermissionError("batch callback domain pilot disabled")
        principal = Principal(binding.tenant_id, binding.installation_id, actor_ref)

        cancel_text = (
            "已取消本次文档选择。"
            if is_doc_batch_kind(kind)
            else "已取消本次批量操作，未执行任何写入。"
        )
        submitted_text = (
            "该文档读取请求已受理，无需重复提交。"
            if is_doc_batch_kind(kind)
            else "该批量操作已受理，无需重复提交。"
        )

        if status != "WAITING":
            if status == "CANCELLED":
                params = build_form_card_update(
                    card_status="cancelled", description=cancel_text, button_text="已取消",
                )
            elif status == "EXPIRED":
                params = build_form_card_update(
                    card_status="expired", description="本次选择卡片已过期，请重新发起。", button_text="已失效",
                )
            else:
                params = build_form_card_update(
                    card_status="submitted", description=submitted_text, button_text="已受理",
                )
            return BatchCallbackOutcome(f"already_{status.lower()}", callback.batch_id, params)

        if is_expired or sealed_items is None:
            conn.execute("UPDATE batch_selections SET status='EXPIRED' WHERE batch_id=%s", (callback.batch_id,))
            conn.execute("UPDATE tasks SET status='EXPIRED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                         (binding.tenant_id, binding.installation_id, task_id))
            conn.execute("DELETE FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (callback.batch_id,))
            return BatchCallbackOutcome(
                "expired", callback.batch_id,
                build_form_card_update(card_status="expired", description="本次选择卡片已过期，请重新发起。", button_text="已失效"),
            )

        if callback.cancelled:
            conn.execute("UPDATE batch_selections SET status='CANCELLED' WHERE batch_id=%s", (callback.batch_id,))
            conn.execute("UPDATE tasks SET status='CANCELLED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                         (binding.tenant_id, binding.installation_id, task_id))
            conn.execute("DELETE FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (callback.batch_id,))
            return BatchCallbackOutcome(
                "cancelled", callback.batch_id,
                build_form_card_update(card_status="cancelled", description=cancel_text, button_text="已取消"),
            )

        if not _grant_current(conn, principal, credential_ref):
            return BatchCallbackOutcome(
                "grant_revoked", callback.batch_id,
                build_form_card_update(
                    card_status="expired",
                    description="个人授权已失效或已撤销，未能执行。请先发送 /authorize 重新授权。",
                    button_text="已失效",
                ),
            )

        spec = BatchSelectionSpec.from_json(
            active_cipher.open_batch_payload(principal, callback.batch_id, sealed_items, part="items")
        )
        valid_indices = {item.index for item in spec.items}
        selected = []
        for idx in callback.selected_indices:
            if idx in valid_indices and idx not in selected:
                selected.append(idx)
        if spec.kind == "meeting_attendees" and spec.revision and (
            not selected or len(selected) != len(callback.selected_indices)
        ):
            # An old client can still post the old option values. Never map them
            # by position or cancel the current draft on an empty old submit.
            return BatchCallbackOutcome("stale_selection", callback.batch_id, {})
        if spec.kind == "calendar_target" and (len(callback.selected_indices) != 1 or len(selected) != 1):
            return BatchCallbackOutcome(
                "invalid_selection", callback.batch_id,
                build_form_card_update(
                    card_status="pending", description="请选择一场会议后重新提交。", button_text="选定会议",
                ),
            )

        if not selected:
            conn.execute("UPDATE batch_selections SET status='CANCELLED' WHERE batch_id=%s", (callback.batch_id,))
            conn.execute("UPDATE tasks SET status='CANCELLED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s",
                         (binding.tenant_id, binding.installation_id, task_id))
            conn.execute("DELETE FROM eureka_secrets.batch_selection_payloads WHERE batch_id=%s", (callback.batch_id,))
            return BatchCallbackOutcome(
                "empty_selection", callback.batch_id,
                build_form_card_update(card_status="cancelled", description="未勾选任何条目，已取消本次操作。", button_text="已取消"),
            )

        sealed_selected = active_cipher.seal_batch_payload(
            principal, callback.batch_id, json.dumps(selected, separators=(",", ":")), part="selected",
        )
        record_personal_activity(conn, principal, credential_ref=credential_ref)
        conn.execute("UPDATE batch_selections SET status='CONFIRMED' WHERE batch_id=%s", (callback.batch_id,))
        conn.execute("UPDATE eureka_secrets.batch_selection_payloads SET sealed_selected=%s WHERE batch_id=%s",
                     (sealed_selected, callback.batch_id))
        key = (binding.tenant_id, binding.installation_id, task_id)
        conn.execute("UPDATE tasks SET status='QUEUED' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s", key)
        conn.execute("INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)", key)
        processing_desc = (
            "已选定会议，正在生成变更确认卡片…"
            if spec.kind == "calendar_target"
            else f"已选定 {len(selected)} 位参会人，正在查询忙闲并生成最终确认卡片…"
            if spec.kind == "meeting_attendees"
            else f"已选定 {len(selected)} 篇文档，正在读取文档内容…"
            if is_doc_batch_kind(spec.kind)
            else f"已确认 {len(selected)} 项，正在逐条执行并回查结果…"
        )
        if spec.kind == "meeting_attendees":
            head = spec.description.splitlines()[0] if spec.description else ""
            if head.startswith("待建会议："):
                processing_desc = f"{head}\n{processing_desc}"
        return BatchCallbackOutcome(
            "confirmed", callback.batch_id,
            build_form_card_update(
                card_status="processing",
                description=processing_desc,
                button_text="处理中",
            ),
        )


def _execute_single_calendar_item(source, item: BatchOption) -> tuple[str, str]:
    """Execute one calendar create/update/delete item and independently read back provider state."""
    if source.grant_is_current() is not True:
        return "revoked", "授权已失效"
    req = dict(parse_calendar_request(item.request_json))
    action = req.pop("action", "create")
    for key in ("original_summary", "original_time_text", "original_location", "freebusy_note"):
        req.pop(key, None)

    if action == "delete":
        plan = calendar_delete_plan(source, event_id=req["event_id"], meeting_guard=req.get("meeting_guard"))
        if not meeting_mutation_is_current(source, plan):
            return "failed", "会议详情已变更或无法核验，请重新发起"
        if source.grant_is_current() is not True:
            return "revoked", "授权已失效"
        resp = _provider_response(requests.delete, source, plan.resource)
        if resp is None or resp.status_code not in (200, 204):
            return ("failed", "未提交") if (resp is not None and resp.status_code in (400, 401, 403, 404)) else ("unknown", "结果待核对")
        if source.grant_is_current() is not True:
            return "unknown", "已提交但授权失效，回查未确认"
        check = _provider_response(requests.get, source, plan.resource)
        if source.grant_is_current() is not True:
            return "unknown", "已提交但授权失效，回查未确认"
        if check is not None and check.status_code == 404:
            return "verified", "已取消并回查确认"
        if check is not None and check.status_code == 200:
            try:
                body = check.json()
                if isinstance(body, dict) and body.get("id") == req["event_id"] and body.get("status") == "cancelled":
                    return "verified", "已取消并回查确认"
            except ValueError:
                pass
        return "unknown", "已提交但回查未确认"

    if action == "update":
        plan = calendar_update_plan(source, **req)
        body = _request_body(source, plan)
        if not meeting_mutation_is_current(source, plan):
            return "failed", "会议详情已变更或无法核验，请重新发起"
        if source.grant_is_current() is not True:
            return "revoked", "授权已失效"
        result = _provider_json(requests.put, source, plan.resource, json=body)
        if not isinstance(result, dict) or result.get("id") != req["event_id"]:
            return "unknown", "结果待核对"
        if source.grant_is_current() is not True:
            return "unknown", "已提交但授权失效，回查未确认"
        detail = fetch_calendar_event_detail(source, req["event_id"])
        if _verify_event_detail(source, plan, req["event_id"], detail):
            return "verified", "已修改并回查确认"
        return "unknown", "已提交但回查未确认"

    # create
    plan = calendar_write_plan(source, **req)
    body = _request_body(source, plan)
    if source.grant_is_current() is not True:
        return "revoked", "授权已失效"
    result = _provider_json(requests.post, source, plan.resource, json=body)
    if not isinstance(result, dict):
        return "unknown", "结果待核对"
    try:
        event_id = result["id"]
        _segment(event_id)
    except (KeyError, ValueError):
        return "unknown", "结果待核对"
    if source.grant_is_current() is not True:
        return "unknown", "已提交但授权失效，回查未确认"
    detail = fetch_calendar_event_detail(source, event_id)
    if _verify_event_detail(source, plan, event_id, detail):
        return "verified", "已创建并回查确认"
    return "unknown", "已提交但回查未确认"


def _verify_event_detail(source, plan, expected_id: str, body) -> bool:
    return source.grant_is_current() is True and observed_calendar_plan(source, plan, expected_id, body) == plan


def _execute_single_todo_item(open_source, dws_source, item: BatchOption) -> tuple[str, str]:
    """Execute one todo create/complete/reopen/update/delete item and independently read back provider state."""
    req = dict(parse_todo_request(item.request_json))
    action = req.get("action", "create")

    if action == "create":
        if open_source is None or open_source.grant_is_current() is not True:
            return "revoked", "授权已失效"
        create_fields = {k: v for k, v in req.items() if k != "action"}
        plan = personal_todo_plan(open_source, **create_fields)
        receipt = None
        try:
            resp = requests.post(
                ORIGIN + TODO_CREATE_PATH, json=plan.arguments,
                headers={"x-acs-dingtalk-access-token": open_source.access_token},
                timeout=(3, 8), allow_redirects=False,
            )
            if resp.status_code in (400, 401, 403):
                return "failed", "未提交"
            body = resp.json() if resp.status_code == 200 else None
            if isinstance(body, dict) and _todo_identifier(body.get("taskId")):
                receipt = body["taskId"]
        except (ValueError, requests.RequestException):
            return "unknown", "结果待核对"
        if receipt is None:
            return "unknown", "结果待核对"
        if open_source.grant_is_current() is not True:
            return "unknown", "已提交但授权失效，回查未确认"
        obs = open_source.read_back(
            open_source.principal, receipt, plan.arguments["subject"],
            expected_description=plan.arguments.get("description"),
            expected_due_time=plan.arguments.get("dueTime"),
            expected_priority=plan.arguments.get("priority"),
        )
        if obs.status == "ok":
            return "verified", "已创建并回查确认"
        return "unknown", "已提交但回查未确认"

    if dws_source is None or dws_source.grant_is_current() is not True:
        return "revoked", "授权已失效"
    task_id = req["task_id"]
    if action in ("complete", "reopen"):
        is_done = action == "complete"
        plan = todo_done_plan(task_id, is_done=is_done)
        st = dws_source.update_done_status(dws_source.principal, task_id, is_done=is_done)
        if st == "denied":
            return "failed", "未提交（授权拒绝）"
        if st != "ok":
            return "unknown", "结果待核对"
        if verify_dws_todo_mutation_once(dws_source, plan, task_id) is not None:
            return "verified", "已标记完成并回查确认" if is_done else "已重新打开并回查确认"
        return "unknown", "已提交但回查未确认"

    if action == "update":
        plan = todo_update_plan(
            task_id, subject=req["subject"],
            due_time=req.get("due_time"), priority=req.get("priority"),
        )
        st = dws_source.update_task(
            dws_source.principal, task_id,
            subject=req["subject"], due_time=req.get("due_time"), priority=req.get("priority"),
        )
        if st == "denied":
            return "failed", "未提交（授权拒绝）"
        if st != "ok":
            return "unknown", "结果待核对"
        if verify_dws_todo_mutation_once(dws_source, plan, task_id) is not None:
            return "verified", "已修改并回查确认"
        return "unknown", "已提交但回查未确认"

    if action == "delete":
        plan = todo_delete_plan(task_id)
        st = dws_source.delete_task(dws_source.principal, task_id)
        if st == "denied":
            return "failed", "未提交（授权拒绝）"
        if st != "ok":
            return "unknown", "结果待核对"
        if verify_dws_todo_mutation_once(dws_source, plan, task_id) is not None:
            return "verified", "已删除并回查确认"
        return "unknown", "已提交但回查未确认"

    return "failed", "不支持的操作"


def _batch_action_label(kind: str) -> str:
    return {
        "calendar_create": "批量创建日程",
        "calendar_update": "批量修改日程",
        "calendar_delete": "批量取消日程",
        "meeting_attendees": "选择会议参会人",
        "calendar_target": "选择要修改的会议",
        "todo_create": "批量创建待办",
        "todo_complete": "批量更新待办状态",
        "todo_update": "批量修改待办",
        "todo_delete": "批量删除待办",
        "doc_read": "读取所选文档",
    }.get(kind, "批量操作")


def _claim_batch_job(conn, tenant, installation, *, has_calendar: bool, calendar_actor: str | None,
                     has_todo: bool, todo_actor: str | None,
                     has_doc: bool = False, doc_actors=None, seconds: int = 120):
    if not _lock_active_installation(conn, tenant, installation):
        return None
    doc_actor_list = actor_list(doc_actors)
    row = conn.execute("""
        SELECT j.task_id, e.actor_ref, e.conversation_ref, e.conversation_kind, t.trace_id
        FROM jobs j
        JOIN tasks t USING (tenant_id, installation_id, task_id)
        JOIN event_inbox e USING (tenant_id, installation_id, event_key)
        LEFT JOIN batch_selections b USING (tenant_id, installation_id, task_id)
        WHERE j.tenant_id=%s AND j.installation_id=%s AND e.command=%s
          AND e.conversation_kind='private' AND j.available_at<=clock_timestamp()
          AND (t.status='QUEUED' AND j.lease_token IS NULL
               OR t.status='RUNNING' AND j.lease_until<=clock_timestamp())
          AND (
              (b.kind IS NULL AND %s AND (%s::text[] IS NULL OR e.actor_ref=ANY(%s::text[])))
              OR (b.kind = ANY(%s) AND %s AND (%s::text[] IS NULL OR e.actor_ref=ANY(%s::text[])))
              OR (b.kind = ANY(%s) AND %s AND (%s::text[] IS NULL OR e.actor_ref=ANY(%s::text[])))
              OR (b.kind = ANY(%s) AND %s AND (%s::text[] IS NULL OR e.actor_ref = ANY(%s)))
          )
        ORDER BY j.available_at, j.task_id LIMIT 1 FOR UPDATE OF j, t SKIP LOCKED
    """, (
        tenant, installation, COMMAND,
        has_calendar, actor_list(calendar_actor), actor_list(calendar_actor),
        sorted(CALENDAR_BATCH_KINDS), has_calendar, actor_list(calendar_actor), actor_list(calendar_actor),
        sorted(TODO_BATCH_KINDS), has_todo, actor_list(todo_actor), actor_list(todo_actor),
        sorted(DOC_BATCH_KINDS), has_doc, doc_actor_list, doc_actor_list,
    )).fetchone()
    if row is None:
        return None
    task_id, actor, conversation, conv_kind, trace_id = row
    lease = LeasedJob(tenant, installation, task_id, uuid4(), actor, conversation, conv_kind, trace_id=trace_id)
    conn.execute("""
        UPDATE jobs SET lease_token=%s, lease_until=clock_timestamp()+%s*interval '1 second'
        WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, (lease.token, seconds, *lease.key))
    conn.execute("""
        UPDATE tasks SET status='RUNNING' WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
    """, lease.key)
    return lease


def _handoff_calendar_confirmation(conn, lease, principal: Principal, batch_id: UUID,
                                  request_json: str, cipher, credential_ref: UUID) -> None:
    actor, conversation, kind, command = _require_owner(conn, lease)
    if kind != "private" or command != COMMAND or actor != principal.actor:
        raise PermissionError("meeting handoff requires the original private batch task")
    event_key = f"meeting-confirm:{batch_id}"
    inserted = conn.execute("""
        INSERT INTO event_inbox (tenant_id, installation_id, event_key, actor_ref, conversation_ref,
                                 conversation_kind, command)
        VALUES (%s,%s,%s,%s,%s,'private','calendar_write')
        ON CONFLICT DO NOTHING RETURNING event_key
    """, (lease.tenant, lease.installation, event_key, actor, conversation)).fetchone()
    if inserted is not None:
        child_task_id = uuid4()
        conn.execute("""
            INSERT INTO tasks (tenant_id, installation_id, event_key, task_id, status, trace_id)
            VALUES (%s,%s,%s,%s,'QUEUED',%s)
        """, (lease.tenant, lease.installation, event_key, child_task_id, lease.trace_id or lease.task_id))
        conn.execute("""
            INSERT INTO jobs (tenant_id, installation_id, task_id) VALUES (%s,%s,%s)
        """, (lease.tenant, lease.installation, child_task_id))
        request = bind_calendar_request(request_json, credential_ref)
        sealed = cipher.seal_calendar_request(principal, child_task_id, request)
        conn.execute("""
            INSERT INTO eureka_secrets.calendar_requests (tenant_id, installation_id, task_id, ciphertext)
            VALUES (%s,%s,%s,%s)
        """, (lease.tenant, lease.installation, child_task_id, sealed))


def process_calendar_batch(conn, tenant, installation, cipher, resolve_source, *,
                           pilot_actor=None, resolve_meeting_handoff=None, on_batch_progress=None,
                           todo_cipher=None, todo_pilot_actor=None,
                           resolve_todo_open_source=None, resolve_todo_dws_source=None,
                           doc_cipher=None, doc_actors=None, resolve_doc_read=None):
    """Execute one confirmed batch selection job (calendar, todo, or doc_read) with single-dispatch fencing."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        raise ValueError("batch worker requires its own transactions")
    has_calendar = cipher is not None and resolve_source is not None
    has_todo = todo_cipher is not None and (resolve_todo_open_source is not None or resolve_todo_dws_source is not None)
    has_doc = doc_cipher is not None and resolve_doc_read is not None
    if not has_calendar and not has_todo and not has_doc:
        return None

    with conn.transaction():
        lease = _claim_batch_job(
            conn, tenant, installation,
            has_calendar=has_calendar, calendar_actor=pilot_actor,
            has_todo=has_todo, todo_actor=todo_pilot_actor,
            has_doc=has_doc, doc_actors=doc_actors,
            seconds=120,
        )
        if lease is None:
            return None
        principal = Principal(tenant, installation, lease.actor)
        row = conn.execute("""
            SELECT b.batch_id, b.kind, b.status, b.credential_ref, p.sealed_items, p.sealed_selected
            FROM batch_selections b
            LEFT JOIN eureka_secrets.batch_selection_payloads p USING (batch_id)
            WHERE b.tenant_id=%s AND b.installation_id=%s AND b.task_id=%s
            FOR UPDATE OF b
        """, lease.key).fetchone()
        if row is None:
            finish_with_reply(conn, lease, template=TEMPLATE_RESULT, status="FAILED")
            return lease.task_id
        batch_id, kind, status, credential_ref, sealed_items, sealed_selected = row
        doc_domain = is_doc_batch_kind(kind)
        todo_domain = is_todo_batch_kind(kind)
        active_cipher = doc_cipher if doc_domain else (todo_cipher if todo_domain else cipher)
        target_surface = "钉钉待办" if todo_domain else "钉钉日历"
        if status == "RUNNING":
            if doc_domain:
                msg = json.dumps({
                    "card_summary": "文档读取中断，请重新发起请求。",
                    "body": "文档读取中断，请重新发起请求。",
                }, ensure_ascii=False, separators=(",", ":"))
                _finish_batch(conn, lease, principal, batch_id, msg, active_cipher, task_status="FAILED")
                return lease.task_id
            # Never blindly replay external mutations after a mid-batch crash.
            msg = f"{_batch_action_label(kind)}执行中断，部分条目结果无法确认，请先查看{target_surface}后再决定是否重试。"
            _finish_batch(conn, lease, principal, batch_id, msg, active_cipher, task_status="UNKNOWN")
            return lease.task_id
        if active_cipher is None or status != "CONFIRMED" or sealed_items is None or sealed_selected is None or not _grant_current(
            conn, principal, credential_ref,
        ):
            fallback_cipher = active_cipher or cipher or todo_cipher or doc_cipher
            msg = f"{_batch_action_label(kind)}未执行（确认状态或个人授权已失效）。"
            if doc_domain:
                msg = json.dumps({"card_summary": msg, "body": msg}, ensure_ascii=False, separators=(",", ":"))
            _finish_batch(conn, lease, principal, batch_id, msg, fallback_cipher, task_status="FAILED")
            return lease.task_id
        spec = BatchSelectionSpec.from_json(active_cipher.open_batch_payload(principal, batch_id, sealed_items, part="items"))
        selected_ids = json.loads(active_cipher.open_batch_payload(principal, batch_id, sealed_selected, part="selected"))
        by_index = {item.index: item for item in spec.items}
        selected_items = [by_index[idx] for idx in selected_ids if idx in by_index]
        if kind == "calendar_target":
            if len(selected_items) != 1:
                _finish_batch(conn, lease, principal, batch_id,
                              "无法确定选中的会议，请重新发起。", cipher, task_status="FAILED")
            else:
                _handoff_calendar_confirmation(conn, lease, principal, batch_id, selected_items[0].request_json, cipher,
                                                credential_ref)
                _finish_batch(conn, lease, principal, batch_id,
                              "已选定会议，请在确认卡片核对变更。", cipher, task_status="SUCCEEDED")
            return lease.task_id
        # Commit RUNNING before leaving the DB transaction so crashes never re-dispatch writes.
        conn.execute("UPDATE batch_selections SET status='RUNNING' WHERE batch_id=%s", (batch_id,))

    if doc_domain:
        def _doc_step(label: str):
            if on_batch_progress is not None:
                try:
                    on_batch_progress(batch_id, f"● 正在{label}…", "读取中")
                except Exception:
                    pass

        if resolve_doc_read is None or not selected_items:
            payload_text = json.dumps({
                "card_summary": "未选择目标文档，已取消读取。",
                "body": "未选择目标文档，请重新发起请求。",
            }, ensure_ascii=False, separators=(",", ":"))
            with conn.transaction():
                _finish_batch(conn, lease, principal, batch_id, payload_text, active_cipher, task_status="FAILED")
            return lease.task_id

        card_summary, body, final_status = resolve_doc_read(
            conn, lease, principal, credential_ref, selected_items, on_step=_doc_step,
        )
        payload_text = json.dumps({
            "card_summary": card_summary,
            "body": body,
        }, ensure_ascii=False, separators=(",", ":"))
        with conn.transaction():
            _finish_batch(conn, lease, principal, batch_id, payload_text, active_cipher, task_status=final_status)
        return lease.task_id

    if kind == "meeting_attendees":
        if resolve_meeting_handoff is None or not selected_items:
            with conn.transaction():
                _finish_batch(conn, lease, principal, batch_id,
                              "选择参会人失败：服务配置不可用或未选择参会人。", active_cipher, task_status="FAILED")
            return lease.task_id
        try:
            first_payload = json.loads(selected_items[0].request_json)
            base_request_json = first_payload["meeting_request"]
            time_line = meeting_card_time(parse_calendar_request(base_request_json))
            combined: list[dict] = list(first_payload.get("fixed_attendees") or [])
            seen_staff = {a["staff_id"] for a in combined if isinstance(a, dict) and isinstance(a.get("staff_id"), str)}
            for item in selected_items:
                cand = json.loads(item.request_json)["candidate"]
                sid = cand["staff_id"]
                if sid not in seen_staff:
                    seen_staff.add(sid)
                    combined.append(cand)
        except (ValueError, KeyError, TypeError):
            with conn.transaction():
                _finish_batch(conn, lease, principal, batch_id,
                              "选择参会人失败：候选数据无效，请重新发起。", active_cipher, task_status="FAILED")
            return lease.task_id

        def _meeting_step(label: str, _prev=None):
            if on_batch_progress is not None:
                try:
                    on_batch_progress(batch_id, f"{time_line}\n● 正在{label}…", "处理中")
                except Exception:
                    pass

        try:
            outcome_kind, payload = resolve_meeting_handoff(
                conn, principal, base_request_json, combined, on_step=_meeting_step,
            )
        except TypeError:
            outcome_kind, payload = resolve_meeting_handoff(conn, principal, base_request_json, combined)
        with conn.transaction():
            if outcome_kind == "proposal":
                _handoff_calendar_confirmation(conn, lease, principal, batch_id, payload, active_cipher, credential_ref)
                chosen = "、".join(item.label for item in selected_items)
                _finish_batch(
                    conn, lease, principal, batch_id,
                    f"{time_line}\n已选定参会人：{chosen}。请在最终确认卡上核对后创建。",
                    active_cipher, task_status="SUCCEEDED",
                )
            else:
                _finish_batch(conn, lease, principal, batch_id,
                              f"{time_line}\n{payload}", active_cipher, task_status="FAILED")
        return lease.task_id

    if todo_domain:
        open_source = resolve_todo_open_source(principal) if (kind == "todo_create" and resolve_todo_open_source) else None
        dws_source = resolve_todo_dws_source(principal) if (kind != "todo_create" and resolve_todo_dws_source) else None
        required_source = open_source if kind == "todo_create" else dws_source
        if required_source is None or required_source.principal != principal:
            with conn.transaction():
                msg = f"{_batch_action_label(kind)}未提交执行：未能验证个人待办授权或授权已失效。"
                _finish_batch(conn, lease, principal, batch_id, msg, active_cipher, task_status="FAILED")
            return lease.task_id

        outcomes = []
        verified_count = 0
        unknown_count = 0
        total_items = len(selected_items)
        for idx, item in enumerate(selected_items, start=1):
            if on_batch_progress is not None and total_items > 1:
                try:
                    on_batch_progress(batch_id, f"● 正在执行第 {idx}/{total_items} 项：{item.label}…", f"执行中 {idx}/{total_items}")
                except Exception:
                    pass
            code, detail = _execute_single_todo_item(open_source, dws_source, item)
            if code == "verified":
                verified_count += 1
                icon = "✅"
            elif code == "unknown":
                unknown_count += 1
                icon = "⚠️"
            else:
                icon = "❌"
            outcomes.append(f"{icon} {item.label}（{detail}）")

        header = f"{_batch_action_label(kind)}完成（{verified_count}/{len(selected_items)} 已回查确认）："
        summary = "\n".join([header, *outcomes])
        final_status = "SUCCEEDED" if verified_count == len(selected_items) else ("UNKNOWN" if unknown_count else "FAILED")
        with conn.transaction():
            _finish_batch(conn, lease, principal, batch_id, summary, active_cipher, task_status=final_status)
        return lease.task_id

    source = resolve_source(principal, None)
    if source is None or source.principal != principal:
        with conn.transaction():
            msg = f"{_batch_action_label(kind)}未提交执行：未能绑定本人主日历或授权已失效。"
            _finish_batch(conn, lease, principal, batch_id, msg, active_cipher, task_status="FAILED")
        return lease.task_id

    outcomes = []
    verified_count = 0
    unknown_count = 0
    total_items = len(selected_items)
    for idx, item in enumerate(selected_items, start=1):
        if on_batch_progress is not None and total_items > 1:
            try:
                on_batch_progress(batch_id, f"● 正在执行第 {idx}/{total_items} 项：{item.label}…", f"执行中 {idx}/{total_items}")
            except Exception:
                pass
        code, detail = _execute_single_calendar_item(source, item)
        if code == "verified":
            verified_count += 1
            icon = "✅"
        elif code == "unknown":
            unknown_count += 1
            icon = "⚠️"
        else:
            icon = "❌"
        outcomes.append(f"{icon} {item.label}（{detail}）")

    header = f"{_batch_action_label(kind)}完成（{verified_count}/{len(selected_items)} 已回查确认）："
    summary = "\n".join([header, *outcomes])
    final_status = "SUCCEEDED" if verified_count == len(selected_items) else ("UNKNOWN" if unknown_count else "FAILED")
    with conn.transaction():
        _finish_batch(conn, lease, principal, batch_id, summary, active_cipher, task_status=final_status)
    return lease.task_id


def _finish_batch(conn, lease, principal: Principal, batch_id: UUID, summary: str, cipher, *, task_status: str):
    _require_owner(conn, lease)
    sealed_result = cipher.seal_batch_payload(principal, batch_id, summary, part="result")
    conn.execute("UPDATE batch_selections SET status='DONE' WHERE batch_id=%s", (batch_id,))
    conn.execute("""
        UPDATE eureka_secrets.batch_selection_payloads
        SET sealed_selected=NULL, sealed_result=%s, expires_at=clock_timestamp()+interval '15 minutes'
        WHERE batch_id=%s
    """, (sealed_result, batch_id))
    finish_with_reply(conn, lease, template=TEMPLATE_RESULT, status=task_status)


def discard_expired_batch_selections(conn, tenant, installation):
    """Expire overdue WAITING batches and purge expired encrypted payloads."""
    with conn.transaction():
        conn.execute("""
            WITH expired AS (
                SELECT b.tenant_id, b.installation_id, b.task_id, b.batch_id
                FROM batch_selections b JOIN tasks t USING (tenant_id, installation_id, task_id)
                WHERE b.tenant_id=%s AND b.installation_id=%s
                  AND b.status='WAITING' AND t.status='WAITING_CONFIRMATION'
                  AND b.expires_at<=clock_timestamp()
                ORDER BY b.expires_at, b.batch_id LIMIT 100
                FOR UPDATE OF b, t SKIP LOCKED
            ), closed AS (
                UPDATE batch_selections b SET status='EXPIRED' FROM expired e
                WHERE b.batch_id=e.batch_id
                RETURNING b.tenant_id, b.installation_id, b.task_id, b.batch_id
            ), finished AS (
                UPDATE tasks t SET status='EXPIRED' FROM closed c
                WHERE (t.tenant_id,t.installation_id,t.task_id)=(c.tenant_id,c.installation_id,c.task_id)
                RETURNING c.batch_id
            )
            DELETE FROM eureka_secrets.batch_selection_payloads p USING finished f
            WHERE p.batch_id=f.batch_id
        """, (tenant, installation))
        conn.execute("""
            DELETE FROM eureka_secrets.batch_selection_payloads p USING batch_selections b
            WHERE p.batch_id=b.batch_id AND b.tenant_id=%s AND b.installation_id=%s
              AND p.expires_at<=clock_timestamp()
        """, (tenant, installation))
