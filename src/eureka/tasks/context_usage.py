"""Save aggregate model telemetry under the same task/lease as its checkpoint."""
from psycopg.types.json import Jsonb

from eureka.agent.context_usage import current_context_usage


def persist_context_usage(conn, lease, usage=None):
    # Caller has verified lease ownership in its transaction.
    usage = current_context_usage() if usage is None else usage
    if not usage:
        return
    row = conn.execute(
        "SELECT model_context_usage FROM tasks WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s) FOR UPDATE",
        lease.key,
    ).fetchone()
    if row is None:
        raise PermissionError("task telemetry target no longer exists")
    merged = dict(row[0] or {})
    for key, value in usage.items():
        if key == "window_limit_tokens":
            # Model configuration may change across a restart. Avoid a ratio against
            # an inconsistent denominator rather than treating it as a peak.
            if key not in merged:
                merged[key] = value
            elif merged[key] != value:
                merged[key] = 0
        else:
            merged[key] = max(merged.get(key, 0), value)
    conn.execute(
        "UPDATE tasks SET model_context_usage=%s WHERE (tenant_id,installation_id,task_id)=(%s,%s,%s)",
        (Jsonb(merged), *lease.key),
    )
