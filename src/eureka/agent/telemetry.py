"""Structured, task-correlated runtime logging without provider payloads."""

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import logging
import os
from uuid import NAMESPACE_OID, uuid5

from eureka.ops.collector import emit as emit_ops
from eureka.agent.activity import observe_event


_TASK = ContextVar("agent_task_log", default=None)
_STEP = ContextVar("agent_step_log", default=None)
_ACTOR = ContextVar("agent_ops_actor", default=None)


@contextmanager
def task_log_context(lease):
    task_id = str(lease.task_id)
    run_id = str(uuid5(NAMESPACE_OID, str(lease.token)))
    trace_id = str(lease.trace_id or lease.task_id)
    token = _TASK.set({"trace_id": trace_id, "task_id": task_id, "run_id": run_id})
    actor = _ACTOR.set(getattr(lease, "actor", None))
    try:
        yield
    finally:
        _ACTOR.reset(actor)
        _TASK.reset(token)


@contextmanager
def agent_step_log_context(step_id):
    token = _STEP.set(step_id)
    try:
        yield
    finally:
        _STEP.reset(token)


def log_fields(event, *, task_id=None, trace_id=None, **fields):
    context = _TASK.get() or {}
    if task_id is not None:
        task_id = str(task_id)
        context = {"trace_id": str(trace_id or task_id), "task_id": task_id}
    step_id = _STEP.get()
    if step_id is not None and "step_id" not in fields:
        fields["step_id"] = step_id
    payload = {"event": event, **context, **fields}
    if context:
        emit_ops(payload, _ACTOR.get())
        observe_event(event, fields)
    return {"agent_event": payload}


class RuntimeJsonFormatter(logging.Formatter):
    def format(self, record):
        payload = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            **getattr(record, "agent_event", {"event": "unstructured_log"}),
        }
        if record.exc_info:
            payload["error_type"] = record.exc_info[0].__name__
        return json.dumps(payload, ensure_ascii=False)


def configure_runtime_logging():
    handler = logging.StreamHandler()
    handler.setFormatter(RuntimeJsonFormatter())
    logging.basicConfig(level=os.getenv("EUREKA_LOG_LEVEL", "INFO").upper(), handlers=[handler])
