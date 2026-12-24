"""Read-only, installation-scoped execution statistics. No decrypted content here."""
from typing import Literal

from fastapi import Query, Response

from eureka.tools.registry import _BY_ID

# The caller-facing contract and the actual provider operation are different units.
WRITES = ("calendar.create", "calendar.update", "calendar.delete", "calendar.add_attendees",
          "calendar.remove_attendees", "todo.create", "todo.update", "todo.complete",
          "todo.reopen", "todo.delete")

# Each source may see only part of an invocation. Pair the nth event with the nth
# span for the same step, preserving repeated calls and unpaired observations.
FACTS = """
WITH ev AS MATERIALIZED (
    SELECT * FROM eureka_ops.events
    WHERE tenant_id=%(tenant)s AND installation_id=%(installation)s
      AND created_at >= now() - %(hours)s * interval '1 hour'
), actors AS (
    SELECT task_id, CASE WHEN count(distinct user_key)=1 THEN max(user_key) END AS actor
    FROM ev GROUP BY task_id
), events AS (
    SELECT *,row_number() OVER (PARTITION BY task_id,name,coalesce(details->>'step_id','')
                                ORDER BY created_at,event_id) AS seq
    FROM ev WHERE kind='tool'
), spans AS (
    SELECT *,row_number() OVER (PARTITION BY task_id,kind,name,step_no
                                ORDER BY created_at,span_id) AS seq
    FROM eureka_ops.spans
    WHERE tenant_id=%(tenant)s AND installation_id=%(installation)s
      AND created_at >= now() - %(hours)s * interval '1 hour' AND kind IN ('tool','mcp')
), calls AS (
    SELECT CASE WHEN s.kind='mcp' THEN 'provider' ELSE 'agent' END AS layer,
           coalesce(s.name,e.name) AS name,coalesce(s.task_id,e.task_id) AS task_id,
           e.trace_id,e.user_key,coalesce(s.build,e.details->>'build','unknown') AS build,
           coalesce(s.created_at,e.created_at) AS at_time,coalesce(s.duration_ms,e.duration_ms) AS ms,
           coalesce(s.span_id,e.event_id) AS id,
           CASE WHEN e.outcome IS NOT NULL AND e.outcome NOT IN ('unknown','returned','recorded')
                THEN e.outcome ELSE coalesce(s.outcome,e.outcome) END AS outcome
    FROM events e FULL JOIN spans s ON s.kind='tool' AND s.task_id=e.task_id AND s.name=e.name
       AND coalesce(s.step_no::text,'')=coalesce(e.details->>'step_id','') AND s.seq=e.seq
    UNION ALL
    SELECT 'business',name,task_id,trace_id,user_key,coalesce(details->>'build','unknown'),
           created_at,duration_ms,event_id,outcome
    FROM ev WHERE kind='business' AND details->>'event_type'='ops_write_verified' AND outcome='verified'
), facts AS (
    SELECT c.*,coalesce(c.user_key,a.actor) AS actor_key,
       CASE WHEN lower(outcome) IN ('ok','resolved','success','succeeded','verified') THEN 'success'
            WHEN lower(outcome) IN ('failed','failure','denied','unavailable','unsupported','error',
                 'timeout','invalid_argument','permission_denied','forbidden','unauthorized') THEN 'failure'
            WHEN lower(outcome) IN ('pending','waiting','awaiting_confirmation','clarify','proposal') THEN 'pending'
            WHEN lower(outcome) IN ('no_match','not_found','empty') THEN 'unmatched'
            WHEN lower(outcome) IN ('partial','returned') THEN lower(outcome)
            ELSE 'unknown' END AS state
    FROM calls c LEFT JOIN actors a USING(task_id)
)
"""
SUMMARY = """
SELECT layer,name,build,count(*) AS calls,count(distinct actor_key) AS active_users,
       count(*) FILTER(WHERE state='success') AS successes,
       count(*) FILTER(WHERE state='failure') AS failures,
       count(*) FILTER(WHERE state='unmatched') AS unmatched,
       count(*) FILTER(WHERE state='pending') AS pending,
       count(*) FILTER(WHERE state='partial') AS partial,
       count(*) FILTER(WHERE state='returned') AS returned,
       count(*) FILTER(WHERE state='unknown') AS unknown,
       count(*) FILTER(WHERE layer='business') AS verified_writes,
       round(avg(ms))::integer AS avg_ms,
       round(percentile_cont(.95) WITHIN GROUP(ORDER BY ms))::integer AS p95_ms
FROM facts GROUP BY GROUPING SETS ((layer,name),(layer,name,build))
ORDER BY calls DESC,layer,name,build NULLS FIRST
"""
HISTORY = """
SELECT f.at_time,f.state,f.outcome,f.build,f.ms,f.id,coalesce(t.task_id,parent.task_id) AS request_id
FROM facts f
LEFT JOIN eureka_ops.traces t ON t.tenant_id=%(tenant)s AND t.installation_id=%(installation)s
 AND t.task_id=f.task_id
LEFT JOIN eureka_ops.traces parent ON f.layer='business' AND parent.tenant_id=%(tenant)s
 AND parent.installation_id=%(installation)s AND parent.task_id=f.trace_id
WHERE f.layer=%(layer)s AND f.name=%(name)s AND (%(build)s='' OR f.build=%(build)s)
ORDER BY f.at_time DESC,f.id LIMIT 21 OFFSET %(offset)s
"""


def mount(router, scope, connection):
    def params(hours):
        return dict(tenant=scope[0], installation=scope[1], hours=hours)

    @router.get("/api/tools")
    def tools(response: Response, hours: int = Query(24, ge=1, le=720),
              limit: int = Query(30, ge=1, le=100), offset: int = Query(0, ge=0, le=5000),
              catalog: bool = False):
        with connection(response) as conn:
            rows = conn.execute(FACTS + SUMMARY, params(hours)).fetchall()
        if catalog:
            return {"items": rows, "agent": sorted(_BY_ID), "business": WRITES}
        totals = [r for r in rows if r["build"] is None]
        return {"items": totals[offset:offset+limit], "limit": limit, "offset": offset}

    @router.get("/api/tools/calls")
    def history(response: Response, layer: Literal["agent", "provider", "business"],
                name: str = Query(min_length=1, max_length=128), build: str = Query("", max_length=128),
                hours: int = Query(24, ge=1, le=720), offset: int = Query(0, ge=0, le=100000)):
        with connection(response) as conn:
            rows = conn.execute(FACTS + HISTORY, dict(params(hours), layer=layer, name=name,
                                                      build=build, offset=offset)).fetchall()
        return {"items": rows[:20], "more": len(rows)>20}
