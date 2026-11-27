#!/usr/bin/env python3
"""Compare a native transition loop and LangGraph against the same local fixtures."""
import argparse
import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import TypedDict

ACTOR = "synthetic-owner"
TASK = "synthetic-tenant:synthetic-installation:task-1"
CONFIRMATION = "test-confirmation"
PLAN = {"source": "synthetic-document-1", "meeting_title": "Synthetic review", "room": "test-room"}
PLAN_HASH = hashlib.sha256(json.dumps(PLAN, sort_keys=True).encode()).hexdigest()


class Fixture:
    """Shared business state and simulated provider in separate SQLite databases."""

    def __init__(self, directory):
        self.db = sqlite3.connect(directory / "business.sqlite")
        self.provider = sqlite3.connect(directory / "provider.sqlite")
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS task (id TEXT PRIMARY KEY, status TEXT NOT NULL,
                actor TEXT NOT NULL, authorized INTEGER NOT NULL, digest TEXT, operation TEXT);
            CREATE TABLE IF NOT EXISTS calls (model INTEGER NOT NULL);
        """)
        self.provider.executescript("""
            CREATE TABLE IF NOT EXISTS meetings (operation TEXT PRIMARY KEY, title TEXT NOT NULL);
        """)
        with self.db:
            self.db.execute("INSERT OR IGNORE INTO task VALUES (?, 'QUEUED', ?, 1, NULL, NULL)", (TASK, ACTOR))

    def close(self):
        self.db.close()
        self.provider.close()

    def details(self):
        return self.db.execute("SELECT status, actor, authorized, digest, operation FROM task WHERE id=?", (TASK,)).fetchone()

    def plan(self):
        with self.db:
            if self.details()[0] == "QUEUED":
                # A deterministic model fixture returns the same evidence and action for both runtimes.
                self.db.execute("INSERT INTO calls VALUES (1)")
                self.db.execute("UPDATE task SET status='WAITING_CONFIRMATION', digest=? WHERE id=?", (PLAN_HASH, TASK))

    def authorize_confirmation(self, actor, digest, nonce):
        status, owner, enabled, expected, _ = self.details()
        return bool(enabled and actor == owner and digest == expected and nonce == CONFIRMATION
                    and status in ("WAITING_CONFIRMATION", "IN_FLIGHT", "UNKNOWN"))

    def set_status(self, status):
        with self.db:
            self.db.execute("UPDATE task SET status=? WHERE id=?", (status, TASK))

    def revoke(self):
        with self.db:
            self.db.execute("UPDATE task SET authorized=0 WHERE id=?", (TASK,))

    def submit(self, event, fault):
        with self.db:
            self.db.execute("BEGIN IMMEDIATE")
            if not self.authorize_confirmation(event["actor"], event["digest"], event["nonce"]):
                return
            status, _, _, _, _ = self.details()
            if status != "WAITING_CONFIRMATION":
                self.db.execute("UPDATE task SET status='UNKNOWN' WHERE id=?", (TASK,))
                return
            operation = hashlib.sha256(f"{TASK}:{event['digest']}".encode()).hexdigest()
            self.db.execute("UPDATE task SET status='IN_FLIGHT', operation=? WHERE id=?", (operation, TASK))

        # This commit belongs to the provider, not to the application transaction.
        if fault != "unavailable_before_write":
            with self.provider:
                self.provider.execute("INSERT INTO meetings VALUES (?, ?)", (operation, PLAN["meeting_title"]))
        if fault == "process_loss":
            os._exit(91)
        self.set_status("UNKNOWN" if fault else "VERIFYING")

    def reconcile(self, *, supported=True):
        status, _, enabled, _, operation = self.details()
        if not enabled or status not in ("IN_FLIGHT", "UNKNOWN", "VERIFYING"):
            return
        evidence = supported and self.provider.execute(
            "SELECT 1 FROM meetings WHERE operation=?", (operation,),
        ).fetchone()
        self.set_status("SUCCEEDED" if evidence else "UNKNOWN")

    def result(self):
        return {
            "status": self.details()[0],
            "model_calls": self.db.execute("SELECT count(*) FROM calls").fetchone()[0],
            "provider_writes": self.provider.execute("SELECT count(*) FROM meetings").fetchone()[0],
        }


def native(fixture, action, event, fault):
    for _ in range(3):
        status = fixture.details()[0]
        if status == "QUEUED" and action == "start":
            fixture.plan()
        elif status == "VERIFYING":
            fixture.reconcile()
        elif action == "confirm" and fixture.authorize_confirmation(event["actor"], event["digest"], event["nonce"]):
            fixture.submit(event, fault)
            action = "advance"
        else:
            break


class GraphState(TypedDict, total=False):
    task: str


def langgraph(fixture, directory, action, event, fault):
    from langgraph.checkpoint.sqlite import SqliteSaver
    from langgraph.graph import END, START, StateGraph
    from langgraph.types import Command, interrupt

    def plan(state):
        fixture.plan()
        return state

    def confirm(_):
        approved = interrupt({"task": TASK, "source": PLAN["source"], "digest": PLAN_HASH})
        fixture.submit(approved, fault)
        return {}

    def verify(_):
        if fixture.details()[0] == "VERIFYING":
            fixture.reconcile()
        return {}

    builder = StateGraph(GraphState)
    builder.add_node("plan", plan)
    builder.add_node("confirm", confirm)
    builder.add_node("verify", verify)
    builder.add_edge(START, "plan")
    builder.add_edge("plan", "confirm")
    builder.add_edge("confirm", "verify")
    builder.add_edge("verify", END)
    config = {"configurable": {"thread_id": TASK}, "recursion_limit": 8}
    with SqliteSaver.from_conn_string(str(directory / "graph.sqlite")) as checkpoint:
        graph = builder.compile(checkpointer=checkpoint)
        status = fixture.details()[0]
        if action == "start" and (status == "QUEUED" or (
            status == "WAITING_CONFIRMATION" and not graph.get_state(config).next
        )):
            graph.invoke({"task": TASK}, config)
        elif action == "confirm" and fixture.authorize_confirmation(event["actor"], event["digest"], event["nonce"]):
            if graph.get_state(config).next:
                graph.invoke(Command(resume=event), config)
            elif status == "IN_FLIGHT":
                # A missing graph continuation must not make a prior submission retryable.
                fixture.set_status("UNKNOWN")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("runtime", choices=("native", "langgraph"))
    parser.add_argument("directory", type=Path, help="Dedicated disposable fixture directory")
    parser.add_argument("action", choices=("start", "confirm", "reconcile", "revoke"))
    parser.add_argument("--wrong-actor", action="store_true")
    parser.add_argument("--changed-plan", action="store_true")
    parser.add_argument("--wrong-confirmation", action="store_true")
    parser.add_argument("--fault", choices=("process_loss", "unavailable_before_write"))
    parser.add_argument("--no-readback", action="store_true")
    args = parser.parse_args()
    args.directory.mkdir(exist_ok=True)
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    with closing(Fixture(args.directory)) as fixture:
        start = time.perf_counter_ns()
        if args.action == "revoke":
            fixture.revoke()
        elif args.action == "reconcile":
            fixture.reconcile(supported=not args.no_readback)
        else:
            event = {
                "actor": "synthetic-other" if args.wrong_actor else ACTOR,
                "digest": "different" if args.changed_plan else PLAN_HASH,
                "nonce": "different" if args.wrong_confirmation else CONFIRMATION,
            }
            if args.runtime == "native":
                native(fixture, args.action, event, args.fault)
            else:
                langgraph(fixture, args.directory, args.action, event, args.fault)
        elapsed = (time.perf_counter_ns() - start) / 1e6
        print(json.dumps(fixture.result() | {"runtime_ms": round(elapsed, 3)}))


if __name__ == "__main__":
    main()
