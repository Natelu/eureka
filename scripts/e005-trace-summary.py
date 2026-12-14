#!/usr/bin/env python3
"""Summarize one Eureka task trace from structured JSON log lines on stdin."""
import argparse
from collections import Counter
from datetime import datetime
import json
import sys
from uuid import UUID


def _datetime(value):
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp if stamp.utcoffset() is not None else None


def _sum_observed(records, key):
    values = [row.get(key) for row in records]
    visible = [value for value in values if type(value) is int and value >= 0]
    return {"count": sum(visible) if visible else None, "unobserved_calls": len(values) - len(visible)}


def summarize(lines, trace_id):
    by_event = {}
    run_ids = set()
    seen = set()
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if not isinstance(record, dict) or record.get("trace_id") != trace_id:
            continue
        event = record.get("event")
        if not isinstance(event, str):
            continue
        if line.strip() in seen:
            continue
        seen.add(line.strip())
        by_event.setdefault(event, []).append(record)
        if isinstance(record.get("run_id"), str):
            run_ids.add(record["run_id"])
    models = by_event.get("agent_model", [])
    tools = by_event.get("agent_tool_result", [])
    deliveries = (by_event.get("reply_send_finished", []) + by_event.get("reply_card_finished", []))
    starts = [_datetime(row.get("received_at")) for row in by_event.get("agent_input_opened", [])]
    accepted = [_datetime(row.get("timestamp")) for row in deliveries
                if row.get("outcome") in ("ACCEPTED", "DELIVERED")]
    starts = [stamp for stamp in starts if stamp is not None]
    accepted = [stamp for stamp in accepted if stamp is not None]
    elapsed = (min(accepted) - min(starts)).total_seconds() if starts and accepted else None
    checkpoint_outcomes = Counter(
        row["outcome"] for row in by_event.get("agent_observation_checkpoint", []) +
        by_event.get("agent_decision_checkpoint", [])
        if row.get("outcome") in ("saved", "replayed", "dispatch_unknown")
    )
    return {
        "trace_found": bool(by_event),
        "worker_runs": len(run_ids),
        "model_outcomes_recorded": len(models),
        "input_tokens": _sum_observed(models, "prompt_tokens"),
        "output_tokens": _sum_observed(models, "completion_tokens"),
        "model_elapsed_ms": _sum_observed(models, "elapsed_ms")["count"],
        "tool_dispatches": len(by_event.get("agent_observation_dispatch", [])),
        "tool_results": len(tools),
        "tool_elapsed_ms": _sum_observed(tools, "elapsed_ms")["count"],
        "checkpoints": dict(checkpoint_outcomes),
        "platform_accepted": bool(accepted),
        "inbox_to_platform_accept_ms": round(elapsed * 1000) if elapsed is not None and elapsed >= 0 else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace_id", type=UUID)
    args = parser.parse_args()
    summary = summarize(sys.stdin, str(args.trace_id))
    print(json.dumps(summary, sort_keys=True))
    return 0 if summary["trace_found"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
