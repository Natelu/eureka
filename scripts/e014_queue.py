"""Exercise concurrent synthetic Stream inbox, job and reply transitions."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from math import ceil
from threading import Barrier, Lock
from time import perf_counter

import psycopg

from eureka.integrations.dingtalk.inbound import BOT_TOPIC, accept_callback
from eureka.tasks.delivery import deliver_one
from eureka.tasks.help_reply import process_help

EVENTS = 64
REPLAYS = 3
INGRESS_WORKERS = 8
QUEUE_WORKERS = 4


def _phase(dsn, worker_count, work):
    ready = Barrier(worker_count)

    def run(index):
        with psycopg.connect(dsn, connect_timeout=5, autocommit=True,
                             options="-c statement_timeout=15000") as conn:
            ready.wait(timeout=10)
            return work(conn, index)

    start = perf_counter()
    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        values = [item for result in pool.map(run, range(worker_count)) for item in result]
    return values, perf_counter() - start


def _drain(conn, operation):
    latencies = []
    while True:
        start = perf_counter()
        if not operation(conn):
            return latencies
        latencies.append(perf_counter() - start)


def _metrics(latencies, elapsed):
    ordered = sorted(latencies)
    return {
        "calls": len(ordered),
        "elapsed_ms": round(elapsed * 1000, 2),
        "p95_ms": round(ordered[ceil(0.95 * len(ordered)) - 1] * 1000, 2),
    }


def run_queue_load(dsn, binding):
    """Use an empty synthetic installation and a real restricted database role."""
    scope = binding.tenant_id, binding.installation_id
    employees = [f"fixture-employee-{i}" for i in range(EVENTS)]
    ambiguous = set(employees[::8])
    traffic = [(idx, actor) for idx, actor in enumerate(employees) for _ in range(REPLAYS)]

    def ingest(conn, worker):
        accepted = []
        for idx, actor in traffic[worker::INGRESS_WORKERS]:
            event = {
                "senderCorpId": binding.tenant_id, "chatbotCorpId": binding.tenant_id,
                "robotCode": binding.robot_code, "conversationType": "1",
                "senderId": f"fixture-sender-{idx}", "chatbotUserId": "fixture-robot",
                "senderStaffId": actor, "msgId": f"fixture-event-{idx}",
                "conversationId": f"fixture-private-{idx}", "msgtype": "text",
                "text": {"content": "/help"},
            }
            start = perf_counter()
            task = accept_callback(conn, binding, BOT_TOPIC, event)
            assert task is not None
            accepted.append((actor, task, perf_counter() - start))
        return accepted

    sent = Counter()
    send_lock = Lock()

    class SyntheticSender:
        def send_help(self, kind, destination):
            assert kind == "private" and destination in employees
            with send_lock:
                sent[destination] += 1
            if destination in ambiguous:
                return "UNKNOWN", None
            return "ACCEPTED", f"fixture-receipt-{destination}"

    ingress, ingress_elapsed = _phase(dsn, INGRESS_WORKERS, ingest)
    assert len(ingress) == EVENTS * REPLAYS
    assert Counter(actor for actor, _, _ in ingress) == {actor: REPLAYS for actor in employees}
    assert len({(actor, task) for actor, task, _ in ingress}) == EVENTS
    assert len({task for _, task, _ in ingress}) == EVENTS

    jobs, jobs_elapsed = _phase(dsn, QUEUE_WORKERS, lambda conn, _: _drain(
        conn, lambda c: process_help(c, *scope),
    ))
    sender = SyntheticSender()
    replies, replies_elapsed = _phase(dsn, QUEUE_WORKERS, lambda conn, _: _drain(
        conn, lambda c: deliver_one(c, *scope, sender),
    ))
    assert len(jobs) == len(replies) == EVENTS
    assert sent == {actor: 1 for actor in employees}
    with psycopg.connect(dsn, connect_timeout=5, autocommit=True) as conn:
        assert not deliver_one(conn, *scope, sender)
        counts = conn.execute("""
            SELECT
                (SELECT count(*) FROM event_inbox WHERE tenant_id=%s AND installation_id=%s),
                (SELECT count(*) FROM tasks WHERE tenant_id=%s AND installation_id=%s),
                (SELECT count(*) FROM jobs WHERE tenant_id=%s AND installation_id=%s),
                (SELECT count(*) FROM reply_outbox WHERE tenant_id=%s AND installation_id=%s)
        """, scope * 4).fetchone()
        assert counts == (EVENTS, EVENTS, 0, EVENTS)
        rows = conn.execute("""
            SELECT t.task_id, e.actor_ref, o.destination_ref, o.delivery_status
            FROM tasks t
            JOIN event_inbox e USING (tenant_id, installation_id, event_key)
            JOIN reply_outbox o USING (tenant_id, installation_id, task_id)
            WHERE t.tenant_id=%s AND t.installation_id=%s AND t.status='SUCCEEDED'
        """, scope).fetchall()
    expected = {
        (task, actor, actor, "UNKNOWN" if actor in ambiguous else "ACCEPTED") for actor, task, _ in ingress
    }
    assert len(rows) == EVENTS and set(rows) == expected

    return {
        "unique_events": EVENTS,
        "replayed_deliveries": len(ingress) - EVENTS,
        "duplicate_sends": sum(sent.values()) - EVENTS,
        "wrong_recipients": sum(actor != destination for _, actor, destination, _ in rows),
        "unknown": len(ambiguous),
        "accepted": EVENTS - len(ambiguous),
        "ingress_workers": INGRESS_WORKERS,
        "queue_workers": QUEUE_WORKERS,
        "ingress": _metrics([latency for _, _, latency in ingress], ingress_elapsed),
        "jobs": _metrics(jobs, jobs_elapsed),
        "outbox": _metrics(replies, replies_elapsed),
    }
