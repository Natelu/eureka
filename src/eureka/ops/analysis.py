"""One bounded transaction per poll. Only structured metadata, never payloads."""
from collections import Counter, defaultdict
from datetime import timedelta
import hashlib
import logging
import os
import time

import psycopg
from psycopg.rows import dict_row

BATCH = 80
ERRORS = frozenset("""
failed error timeout unavailable rate_limited unexpected_status access_denied
response_too_large response_deadline_exceeded completion_budget_exceeded
transport_error invalid_json model_failure invalid_argument invalid_arguments
failure denied invalid_input permission_denied invalid_proposal planning_failed incomplete_goal no_proposal goal_conflict
turn_limit transient permissiondenied invalidargument
""".split())

# Each branch has its own indexed time range and limit before the small merge.
FEED = """
(SELECT created_at,task_id,'e'||event_id::text AS tie FROM eureka_ops.events
 WHERE tenant_id=%(t)s AND installation_id=%(i)s AND created_at >= %(pos)s
 AND created_at < %(cut)s AND (created_at,'e'||event_id::text)>(%(pos)s,%(tie)s)
 ORDER BY created_at,tie LIMIT 81)
UNION ALL
(SELECT created_at,task_id,'s'||task_id::text||span_id::text AS tie FROM eureka_ops.spans
 WHERE tenant_id=%(t)s AND installation_id=%(i)s AND created_at >= %(pos)s
 AND created_at < %(cut)s AND (created_at,'s'||task_id::text||span_id::text)>(%(pos)s,%(tie)s)
 ORDER BY created_at,tie LIMIT 81)
ORDER BY created_at,tie LIMIT 81
"""
DETAIL = """
SELECT d.* FROM unnest(%s::uuid[]) AS jobs(id)
CROSS JOIN LATERAL (
 (SELECT task_id,kind,name,outcome,duration_ms,created_at,user_key,details->>'build' AS build,
   details->>'step_id' AS step,coalesce(input_tokens,0)+coalesce(output_tokens,0) AS tokens
  FROM eureka_ops.events WHERE tenant_id=%s AND installation_id=%s AND task_id=jobs.id
  ORDER BY created_at DESC LIMIT 256)
 UNION ALL
 (SELECT task_id,kind,name,outcome,duration_ms,created_at,NULL,build,step_no::text,0
  FROM eureka_ops.spans WHERE tenant_id=%s AND installation_id=%s AND task_id=jobs.id
  ORDER BY created_at DESC LIMIT 256)
) d ORDER BY d.created_at
"""


def interval(previous, active, backlog):
    if backlog:
        return 5
    if active:
        return 10
    return min(120, max(30, previous * 2))


def detect(rows, status, now):
    hits = {}
    due = None

    def add(stage, reason, row, severity, evidence, component=""):
        fp = hashlib.sha256(f"{stage}|{reason}|{component}".encode()).hexdigest()
        step = str(row.get("step") or "")
        hits[fp] = (stage, reason, component, severity, row["created_at"], row.get("build"),
                    int(step) if step.isdigit() and len(step) <= 8 else None, evidence)

    if not rows:
        return hits, due
    deliveries = [r for r in rows if r["kind"] == "delivery"]
    if deliveries and deliveries[-1]["outcome"].lower() in {"failed", "rejected", "undeliverable"}:
        add("投递", "投递失败", deliveries[-1], 1, deliveries[-1]["outcome"], deliveries[-1]["name"])
    if any(r["kind"] == "diagnostic" and r["outcome"] in {
        "greeting", "capability", "CredentialRevoked", "selection_open", "already_handled"
    } for r in rows):
        return hits, due
    failed = status in {"FAILED", "UNKNOWN"}
    diagnosed = False
    calls = Counter()
    tokens = 0
    for r in rows:
        k, name, code = r["kind"], r["name"], r["outcome"].lower()
        if k == "diagnostic" and failed and code in ERRORS:
            add("任务诊断", code, r, 2, "任务终态 " + status, name)
            diagnosed = True
        if k not in {"tool", "mcp", "model"}:
            continue
        stage = {"tool": "工具", "mcp": "MCP", "model": "模型"}[k]
        if code in ERRORS:
            add(stage, code, r, 2 if failed else 3, "调用异常 · 任务 " + (status or "未确认"), name)
            diagnosed = True
        if (r["duration_ms"] or 0) >= 30000:
            add(stage, "单步耗时过高", r, 3, f"{r['duration_ms']} ms ≥ 30000 ms", name)
        if k == "model":
            tokens += r["tokens"]
        if k == "mcp":
            calls[name] += 1
            if calls[name] >= 5:
                add(stage, "疑似重复调用", r, 3, f"同一请求调用 {calls[name]} 次，需核对参数", name)
    if tokens >= 100000:
        add("模型", "Token 用量过高", rows[-1], 3, f"{tokens} ≥ 100000")
    if failed and not diagnosed and not any(r["kind"] == "diagnostic" for r in rows):
        add("待核实", "缺少失败归因", rows[-1], 3, "任务终态 " + status + "，未记录具体原因")
    kinds = {r["kind"] for r in rows}
    if "question" in kinds and "reply" not in kinds and status not in {"CANCELLED", "CANCELED"}:
        check = rows[-1]["created_at"] + timedelta(minutes=5)
        if now >= check and status in {"SUCCEEDED", "FAILED"}:
            add("采集", "缺少回复记录", rows[-1], 3, "等待 5 分钟仍无回复采样，不能据此判断投递失败")
        elif now < check:
            due = check
    return hits, due


def tick(conn, scope):
    with conn.transaction():
        state = conn.execute("""SELECT *,now() AS ts FROM eureka_ops.issue_cursor
            WHERE tenant_id=%s AND installation_id=%s FOR UPDATE NOWAIT""", scope).fetchone()
        if not state:
            state = conn.execute("""INSERT INTO eureka_ops.issue_cursor(tenant_id,installation_id,pos)
                VALUES (%s,%s,now()-interval '30 days') RETURNING *,now() AS ts""", scope).fetchone()
        now = state["ts"]
        pos, tie, rewind = state["pos"], state["tie"], state["rewind_at"]
        cut = now - timedelta(seconds=15)
        # Recover late collector commits without replaying the whole retention window.
        if now - rewind >= timedelta(minutes=15) and pos > cut - timedelta(minutes=5):
            pos, tie, rewind = cut - timedelta(minutes=5), "", now
        feed = conn.execute(FEED, dict(t=scope[0], i=scope[1], pos=pos, tie=tie, cut=cut)).fetchall()
        pending = conn.execute("""SELECT task_id FROM eureka_ops.issue_pending
            WHERE tenant_id=%s AND installation_id=%s AND due<=now() ORDER BY due LIMIT 6""", scope).fetchall()
        ids = {r["task_id"] for r in pending[:5]}
        backlog = len(pending) > 5
        for n, r in enumerate(feed):
            if n == BATCH or (len(ids) >= 20 and r["task_id"] not in ids):
                backlog = True
                break
            ids.add(r["task_id"])
            pos, tie = r["created_at"], r["tie"]
        else:
            pos, tie = max(cut, pos), ""
        if ids:
            process(conn, scope, list(ids), now)
        if rewind != state["rewind_at"]:
            conn.execute("""DELETE FROM eureka_ops.issue_hits WHERE ctid IN (
                SELECT ctid FROM eureka_ops.issue_hits WHERE tenant_id=%s AND installation_id=%s
                AND occurred < now()-interval '30 days' LIMIT 500)""", scope)
        delay = interval(state["delay"], bool(ids), backlog)
        conn.execute("""UPDATE eureka_ops.issue_cursor SET pos=%s,tie=%s,rewind_at=%s,
            heartbeat=now(),processed=processed+%s,delay=%s WHERE tenant_id=%s AND installation_id=%s""",
                     (pos, tie, rewind, len(ids), delay, *scope))
        return delay, len(ids)


def process(conn, scope, ids, now):
    args = (*scope, ids)
    groups = defaultdict(list)
    for r in conn.execute(DETAIL, (ids, *scope, *scope)):
        groups[r["task_id"]].append(r)
    statuses = {r["task_id"]: r["status"] for r in conn.execute("""
        SELECT task_id,status FROM eureka_ops.traces
        WHERE tenant_id=%s AND installation_id=%s AND task_id=ANY(%s)""", args)}
    conn.execute("""DELETE FROM eureka_ops.issue_pending
        WHERE tenant_id=%s AND installation_id=%s AND task_id=ANY(%s)""", args)
    for task, rows in groups.items():
        actor = next((r["user_key"] for r in rows if r["user_key"]), None)
        hits, due = detect(rows, statuses.get(task), now)
        if due:
            conn.execute("INSERT INTO eureka_ops.issue_pending VALUES(%s,%s,%s,%s)", (*scope, task, due))
        conn.execute("""DELETE FROM eureka_ops.issue_hits WHERE tenant_id=%s AND installation_id=%s
            AND task_id=%s AND fingerprint<>ALL(%s::text[])""", (*scope, task, list(hits)))
        for fp, (stage, reason, component, level, at, build, step, evidence) in hits.items():
            conn.execute("""INSERT INTO eureka_ops.issue_hits AS h VALUES
                (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(tenant_id,installation_id,fingerprint,task_id) DO UPDATE SET
                (severity,occurred,build,user_key,step,evidence)=
                (excluded.severity,excluded.occurred,excluded.build,excluded.user_key,excluded.step,excluded.evidence)
                WHERE h IS DISTINCT FROM excluded""",
                         (*scope, fp, task, stage, reason, component, level, at, build, actor, step, evidence))


def main():
    scope = tuple(os.environ["DINGTALK_" + k + "_ID"] for k in ("TENANT", "INSTALLATION"))
    backoff = 15
    while True:
        try:
            start = time.monotonic()
            with psycopg.connect(os.environ["EUREKA_OPS_ANALYSIS_DSN"], connect_timeout=3,
                                 application_name="ops-analysis", row_factory=dict_row,
                                 options="-c statement_timeout=1000 -c lock_timeout=200 "
                                         "-c idle_in_transaction_session_timeout=5000") as conn:
                delay, count = tick(conn, scope)
            print(f"tasks={count} elapsed_ms={int((time.monotonic()-start)*1000)} next_s={delay}", flush=True)
            backoff = 15
        except Exception as exc:
            backoff = delay = min(300, backoff * 2)
            logging.error("analysis rollback %s sqlstate=%s next_s=%s", type(exc).__name__,
                          getattr(exc, "sqlstate", None), delay)
        time.sleep(delay)


if __name__ == "__main__":
    main()
