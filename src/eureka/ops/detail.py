"""Bounded, opt-in conversation traces. Never route payloads through logging."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import fields, is_dataclass
from datetime import date, datetime, timezone
from itertools import islice
from queue import Full, Queue, Empty
from threading import Event, Thread
from time import monotonic
from uuid import UUID, uuid4
import hmac
import json
import math
import os
import re

import psycopg
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_sink = None
_delivery = ContextVar("ops_delivery", default=None)
_call = ContextVar("ops_tool", default=None)
_private = re.compile(
    r"token|secret|password|authorization|cookie|credential|callback|cipher|signature|"
    r"url|link|invite|receipt|principal|headers?|api_?key|private_?key|access_?key|"
    r"confirmation|nonce|staff_?id|union_?id|employee_?id|phone|email|payload|^raw$|"
    r"pilot|oauth|request_headers|cookie|password|passwd|robot_code|session_key|^key$|dsn", re.I)
_unsafe = re.compile(r"(?i)(?:[a-z]{1,24}://\S+|bearer\s+\S+|(?:token|password|secret|api[_-]?key)\s*[:=]\s*\S+)")


def encode(value):
    """Bound depth, breadth, bytes and inspected nodes even for nested tool output."""
    remaining, limited = 512, False

    def visit(item, depth):
        nonlocal remaining, limited
        remaining -= 1
        if remaining < 0 or depth > 10:
            raise OverflowError
        if isinstance(item, str):
            if len(item) > 8192:
                limited = True
            if re.search(r"(?i)(?:bearer\s+|password|access[_-]?token|api[_-]?key|client[_-]?secret|authorization:|cookie:)", item[:8192]):
                limited = True
                return "[filtered]"
            clean, count = _unsafe.subn("[filtered]", item[:8192])
            limited |= bool(count)
            return clean
        if item is None or type(item) in (int, bool) or (type(item) is float and math.isfinite(item)):
            return item
        if isinstance(item, (UUID, date)):
            return str(item)
        if isinstance(item, (tuple, list)):
            limited |= len(item) > 64
            return [visit(v, depth+1) for v in item[:64]]
        if is_dataclass(item) and not isinstance(item, type):
            pairs = ((f.name, getattr(item, f.name)) for f in fields(item))
        elif isinstance(item, dict):
            pairs = item.items()
        else:
            limited = True
            return "[omitted]"
        result = {}
        for i, (k, v) in enumerate(islice(pairs, 97)):
            if v is None:
                continue
            if i >= 96 or not isinstance(k, str) or not re.fullmatch(r"[\w.-]{1,80}", k) or _private.search(k):
                limited = True
                continue
            result[k] = visit(v, depth+1)
        return result

    try:
        raw = json.dumps(visit(value, 0), ensure_ascii=False, separators=(",", ":")).encode()
        if len(raw) <= 32768:
            return raw, limited
    except OverflowError:
        pass
    return b'{"omitted":"size limit"}', True


def aad(key):
    return json.dumps(list(map(str, key)), separators=(",", ":")).encode()


class Sink:
    def __init__(self, scope, actors, key, dsn, build):
        self.scope, self.actors, self.key = scope, actors, key
        self.dsn, self.build = dsn, build
        self.queue = Queue(maxsize=128)
        self.stop = Event()
        self.dropped = 0
        self.id = uuid4()
        self.thread = Thread(target=self.consume, daemon=True, name="ops-detail")

    def write(self, batch):
        with psycopg.connect(self.dsn, connect_timeout=2,
                             options="-c statement_timeout=1200 -c lock_timeout=200") as conn:
            for key, meta, blob in batch:
                conn.execute("""INSERT INTO eureka_ops.spans VALUES
                    (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (*key, *meta))
                conn.execute("""INSERT INTO eureka_ops.payloads
                    (tenant_id,installation_id,task_id,span_id,ciphertext)
                    VALUES (%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""", (*key, blob))
            conn.execute("""INSERT INTO eureka_ops.collector_health VALUES (%s,%s,%s,%s,now())
                ON CONFLICT (tenant_id,installation_id,collector_id) DO UPDATE
                SET dropped_events=excluded.dropped_events,updated_at=excluded.updated_at""",
                (*self.scope, self.id, self.dropped))

    def consume(self):
        next_cleanup = monotonic() + 60
        while not self.stop.is_set():
            batch = []
            try:
                batch.append(self.queue.get(timeout=10))
                while len(batch) < 32:
                    batch.append(self.queue.get_nowait())
            except Empty:
                pass
            try:
                self.write(batch)
            except psycopg.Error:
                self.dropped += len(batch)
                self.stop.wait(5)
            if monotonic() >= next_cleanup:
                next_cleanup = monotonic() + 900
                try:
                    with psycopg.connect(self.dsn, connect_timeout=2,
                                         options="-c statement_timeout=1500 -c lock_timeout=200") as conn:
                        conn.execute("SELECT eureka_ops.purge_expired()")
                except psycopg.Error:
                    import logging
                    logging.getLogger(__name__).warning("Ops retention pass unavailable")


def start(tenant, installation, dsn, build):
    global _sink
    if _sink is not None or os.getenv("EUREKA_OPS_DETAIL_ENABLED") != "1":
        return
    try:
        key = bytes.fromhex(os.getenv("EUREKA_OPS_PAYLOAD_KEY", ""))
        actors = json.loads(os.getenv("EUREKA_OPS_TEST_ACTORS", "[]"))
        if os.getenv("EUREKA_OPS_DETAIL_SCOPE") == "installation":
            actors = ["*"]
        if (len(key) != 32 or not isinstance(actors, list) or not actors
                or not all(isinstance(a, str) and a.strip() for a in actors)
                or ("*" in actors and os.getenv("EUREKA_OPS_DETAIL_SCOPE") != "installation")):
            return
        sink = Sink((tenant, installation), frozenset(actors), key, dsn, build)
        sink.thread.start()
        _sink = sink
    except (ValueError, RuntimeError):
        return


def stop():
    global _sink
    if _sink:
        _sink.stop.set()
        _sink = None


def target(tenant, installation, task_id, actor, conversation, kind):
    sink = _sink
    if (sink and kind in ("private", "group") and (tenant, installation) == sink.scope
            and ("*" in sink.actors or (kind == "private" and actor in sink.actors))):
        return sink, task_id, actor, conversation


def delivery_target(scope, row, kind, destination):
    """Only attach private write handoffs created by _handoff_write_proposal."""
    task, _, trace, actor, chat, source_kind, command, event = row
    if not ((kind == "private" and actor == destination) or (kind == "group" and chat == destination)):
        return None
    if command in ("calendar_write", "todo_write"):
        prefix = "model-calendar:" if command == "calendar_write" else "model-todo:"
        if kind != "private" or source_kind != "private" or not trace or event != prefix + str(trace):
            return None
        task = trace
    elif command not in ("model_query", "group_interaction"):
        return None
    return target(*scope, task, actor, chat, source_kind)


def for_job(lease):
    if _sink and getattr(lease, "kind", None) in ("private","group"):
        return target(*lease.key, lease.actor, lease.conversation, lease.kind)


def record(binding, kind, name, content, *, outcome="recorded", step=None, duration=None):
    if not binding:
        return
    sink, task, actor, chat = binding
    if sink is not _sink:
        return
    try:
        if sink.queue.full():
            raise Full
        span = uuid4()
        key = (*sink.scope, task, span)
        session = hmac.digest(sink.key, b"session:" + aad((*sink.scope, actor, chat)), "sha256").hex()[:32]
        raw, limited = encode(content)
        nonce = os.urandom(12)
        blob = nonce + AESGCM(sink.key).encrypt(nonce, raw, aad(key))
        def label(v):
            return v if isinstance(v, str) and re.fullmatch(r"[a-zA-Z0-9_.:-]{1,72}", v) else "unknown"
        meta = (kind, label(name), label(outcome), step, duration, sink.build,
                datetime.now(timezone.utc), limited, session)
        sink.queue.put_nowait((key, meta, blob))
    except Exception:
        # This observer cannot change a tool's result or a delivery decision.
        sink.dropped += 1


def observe(binding, proposal, invoke, *, step=None, loop=False):
    if not binding:
        return invoke()
    started = monotonic()
    result = None
    token = _call.set((binding, step))
    try:
        result = invoke()
        return result
    finally:
        _call.reset(token)
        elapsed = int((monotonic()-started)*1000)
        if result is None:
            output, outcome = None, "error"
        elif loop:
            output, outcome = getattr(result, "payload", None), getattr(result, "status", "unknown")
        else:
            output, outcome = result[0] if isinstance(result, tuple) and result else None, "returned"
        record(binding, "tool", getattr(proposal, "tool_id", "unknown"), {"input": proposal, "output": output},
               step=step, outcome=outcome, duration=elapsed)


@contextmanager
def delivery(binding):
    token = _delivery.set(binding)
    try:
        yield
    finally:
        _delivery.reset(token)


def rendered(name, content):
    record(_delivery.get(), "reply", name, content, outcome="submitted")


def visible_card(content):
    if _delivery.get():
        return {k: v for k, v in content.items() if k in {
            "title", "text", "body", "summary", "content", "markdown", "description",
            "question", "subtitle", "header", "contents", "message", "tips", "subTitle",
            "question_title", "question_desc", "selected_text", "card_status", "form_btn_text"}}


def model_calls(binding, calls, step):
    if not binding:
        return
    for call in calls:
        fn = call["function"]
        try:
            args = json.loads(fn["arguments"])
        except (ValueError, TypeError, RecursionError):
            args = {"omitted": "invalid"}
        record(binding, "proposal", fn["name"], args, step=step)


def group_reader(binding, read):
    if not binding:
        return read
    step = 0

    def invoke(conn, oauth, dws_mcp, principal, request, **kwargs):
        nonlocal step
        step += 1
        start = monotonic()
        result = None
        token = _call.set((binding, step))
        try:
            result = read(conn, oauth, dws_mcp, principal, request, **kwargs)
            return result
        finally:
            _call.reset(token)
            record(binding, "tool", request.action, {"input": request, "options": kwargs, "output": result},
                   outcome="returned" if result is not None else "error", step=step,
                   duration=int((monotonic()-start)*1000))
    return invoke


def mcp_call(name, arguments, invoke):
    context = _call.get()
    if not context:
        return invoke()
    binding, step = context
    started = monotonic()
    result = None
    try:
        result = invoke()
        return result
    finally:
        record(binding, "mcp", name, {"input": arguments, "output": result},
               outcome=result[0] if result else "error", step=step,
               duration=int((monotonic()-started)*1000))
