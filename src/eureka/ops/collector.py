"""Fail-open, content-free operational capture. Never connects on a request thread."""
from dataclasses import dataclass
from datetime import datetime, timezone
import hmac
import hashlib
from pathlib import Path
import os
from queue import Empty, Full, Queue
import re
from threading import Event, Thread
from time import monotonic
from uuid import NAMESPACE_OID, UUID, uuid4, uuid5

import psycopg
from psycopg.types.json import Jsonb

from eureka.ops import detail


def usage_key(secret, tenant, installation, actor):
    identity = "\0".join((tenant, installation, actor)).encode()
    return hmac.digest(secret, identity, "sha256").hex()[:32]


EVENTS = {
    "agent_model": ("model", "phase"),
    "agent_decision_checkpoint": ("decision", "tool_id"),
    "agent_tool_decision": ("decision", "tool_id"),
    "agent_read_reused": ("decision", "tool_id"),
    "agent_tool_result": ("tool", "tool_id"),
    "reply_send_finished": ("delivery", "template"),
    "reply_send_expired": ("delivery", "template"),
    "reply_receipt_checked": ("delivery", "template"),
    "write_transition_staged": ("business", "tool_id"),
    "ops_write_verified": ("business", "tool_id"),
    "ops_request": ("request", None),
    "ops_task_result": ("result", None),
    "ops_diagnosis": ("diagnostic", "stage"),
}
_CODE = re.compile(r"[A-Za-z0-9_.:-]{1,72}\Z")
_ACTIVE = None


def code(value, default="unknown"):
    return value.lower() if isinstance(value, str) and _CODE.fullmatch(value) else default


def number(value, max_value):
    return value if type(value) is int and 0 <= value <= max_value else None


@dataclass(frozen=True)
class Record:
    values: tuple


class Collector:
    def __init__(self, dsn, tenant, installation, secret, build, *, queue_size=2048):
        self.dsn, self.tenant, self.installation = dsn, tenant, installation
        self.secret, self.build = secret, code(build)
        self.queue = Queue(maxsize=queue_size)
        self.collector_id = uuid4()
        self.dropped = 0
        self.stop = Event()
        self.thread = Thread(target=self._consume, name="eureka-ops-collector", daemon=True)

    def record(self, payload, actor=None):
        family = EVENTS.get(payload.get("event"))
        if family is None:
            return
        kind, name_key = family
        task = UUID(str(payload["task_id"]))
        trace = UUID(str(payload.get("trace_id") or task))
        event_type = payload["event"]
        name = code(payload.get(name_key), event_type) if name_key else event_type
        outcome = code(payload.get("outcome", payload.get("state")))
        if kind == "tool" and outcome in {"proposal", "batch", "notice", "clarify"}:
            kind = "decision"
        user = None
        if actor:
            user = usage_key(self.secret, self.tenant, self.installation, actor)
        event_id = uuid5(NAMESPACE_OID, f"eureka-ops:request:{task}") if kind == "request" else uuid4()
        details = {"event_type": event_type, "schema_version": 1}
        raw_run = payload.get("run_id")
        if raw_run is not None:
            details["worker_run_id"] = str(UUID(str(raw_run)))
        if self.build != "unknown":
            details["build"] = self.build
        image = os.getenv("EUREKA_BUILD_SHA", "")
        if re.fullmatch(r"sha256:[0-9a-f]{64}", image):
            details["configured_image"] = image
        for field in ("step_id", "attempt_count"):
            value = number(payload.get(field), 100000)
            if value is not None:
                details[field] = value
        if payload.get("decision_source") in {"fixed", "model", "workflow"}:
            details["decision_source"] = payload["decision_source"]
        if payload.get("reused") is True:
            details["reused"] = True
        if event_type in {"write_transition_staged", "ops_task_result"}:
            details["transaction_staged"] = True
        if kind == "business" and payload.get("operation_id") is not None:
            details["operation_id"] = str(UUID(str(payload["operation_id"])))
            if event_type == "ops_write_verified":
                event_id = uuid5(NAMESPACE_OID, "eureka-ops:verified:" + details["operation_id"])
        record = Record((
            self.tenant, self.installation, event_id, trace, task, user, kind, name, outcome,
            number(payload.get("elapsed_ms"), 86_400_000),
            number(payload.get("prompt_tokens"), 2**40) if kind == "model" else None,
            number(payload.get("completion_tokens"), 2**40) if kind == "model" else None,
            details, datetime.now(timezone.utc),
        ))
        try:
            self.queue.put_nowait(record)
        except Full:
            # Operational estimate, not billing/audit. Do not wait for an overloaded sink.
            self.dropped += 1

    def _write(self, batch):
        with psycopg.connect(self.dsn, connect_timeout=2, options="-c statement_timeout=1500 -c lock_timeout=300") as conn:
            with conn.cursor() as cursor:
                if batch:
                    cursor.executemany("""
                        INSERT INTO eureka_ops.events VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                        ON CONFLICT DO NOTHING
                    """, [(*r.values[:12], Jsonb(r.values[12]), r.values[13]) for r in batch])
                cursor.execute("""
                    INSERT INTO eureka_ops.collector_health VALUES (%s,%s,%s,%s,now())
                    ON CONFLICT (tenant_id,installation_id,collector_id) DO UPDATE
                    SET dropped_events=excluded.dropped_events,updated_at=excluded.updated_at
                """, (self.tenant, self.installation, self.collector_id, self.dropped))

    def _consume(self):
        next_flush = 0.
        while not self.stop.is_set():
            self.stop.wait(max(0., next_flush - monotonic()))
            if self.stop.is_set():
                break
            batch = []
            try:
                for _ in range(128):
                    batch.append(self.queue.get_nowait())
            except Empty:
                pass
            try:
                self._write(batch)
            except psycopg.Error:
                self.dropped += len(batch)
                next_flush = monotonic() + 5.
            else:
                next_flush = monotonic() + (0.5 if batch else 5.)


def runtime_build(root=None):
    """Stable code identity even when a rollout changes only the image, not Helm values."""
    folder = root or Path(__file__).resolve().parents[1]
    try:
        digest = hashlib.sha256()
        files = sorted(folder.rglob("*.py"))
        if not files:
            return "unknown"
        for path in files:
            digest.update(path.relative_to(folder).as_posix().encode() + b"\0")
            digest.update(path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
        return "src-" + digest.hexdigest()[:16]
    except OSError:
        return "unknown"


def start_from_env(tenant, installation):
    global _ACTIVE
    if os.getenv("EUREKA_OPS_CAPTURE_ENABLED") != "1" or _ACTIVE is not None:
        return
    dsn = os.getenv("EUREKA_OPS_WRITE_DSN")
    key = os.getenv("EUREKA_OPS_IDENTITY_KEY", "")
    if not dsn or len(key.encode()) < 32:
        return
    sink = Collector(dsn, tenant, installation, key.encode(), runtime_build())
    sink.thread.start()
    _ACTIVE = sink
    detail.start(tenant, installation, dsn, sink.build)


def stop_collector():
    global _ACTIVE
    detail.stop()
    if _ACTIVE is not None:
        _ACTIVE.stop.set()
        _ACTIVE = None


def emit(payload, actor=None):
    sink = _ACTIVE
    if sink is None:
        return
    try:
        sink.record(payload, actor)
    except (KeyError, ValueError, TypeError, AttributeError):
        sink.dropped += 1


def diagnose(lease, stage, reason):
    """Fixed codes only. Never capture exception strings, prompts or tool responses here."""
    if (_ACTIVE is None or not isinstance(reason,str)
            or (lease.tenant,lease.installation)!=(_ACTIVE.tenant,_ACTIVE.installation)):
        return
    if reason not in {
        "selection_open", "selection_expired", "source_unverified", "context_missing", "turn_limit",
        "resume_expired", "reschedule_expired", "already_handled",
        "greeting", "capability", "no_proposal", "permission_denied", "credential_revoked",
        "invalid_input", "past_meeting", "planning_failed", "group_not_found",
        "invalid_proposal", "incomplete_goal", "goal_conflict", "rate_limited", "access_denied",
        "provider_error", "unexpected_status", "response_too_large", "response_deadline_exceeded",
        "timeout", "transport_error", "invalid_response", "invalid_json", "model_failure", "context_reset",
    }:
        if stage != "model":
            return
        reason = "model_failure"
    emit({"event":"ops_diagnosis", "task_id":lease.task_id, "trace_id":lease.trace_id,
          "stage":stage, "outcome":reason}, lease.actor)


def task_event(lease, event, outcome=None):
    if _ACTIVE is not None:
        emit({"event": event, "task_id": lease.task_id, "trace_id": lease.trace_id, "outcome": outcome}, lease.actor)


def ingress_event(event, task_id):
    sink = _ACTIVE
    if sink is not None and (event.tenant_id, event.installation_id) == (sink.tenant, sink.installation):
        emit({"event": "ops_request", "task_id": task_id, "outcome": "accepted"}, event.actor_ref)


def verified_write(lease, operation_id, tool_id):
    """Only called after the write/readback transaction committed."""
    if _ACTIVE is not None:
        emit({"event": "ops_write_verified", "task_id": lease.task_id, "trace_id": lease.trace_id,
              "operation_id": operation_id, "tool_id": tool_id, "outcome": "verified"}, lease.actor)
