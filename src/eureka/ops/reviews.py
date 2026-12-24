"""OA-only conversation search and versioned human reviews."""
from contextlib import contextmanager
import json
import os
from typing import Literal
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from eureka.ops.detail import aad, encode


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


Category = Literal["", "意图理解", "工具选择", "参数提取", "数据检索", "模型幻觉",
                   "权限", "上下文丢失", "接口异常", "回复投递", "其他"]
State = Literal["", "待处理", "处理中", "已解决"]
Quality = Literal["未评", "正确", "错误", "不适用"]


class Review(Input):
    revision: int = Field(ge=0, le=2147483646)
    completion: Literal["未评", "成功", "部分成功", "失败"]
    accuracy: int | None = Field(default=None, ge=1, le=5)
    experience: int | None = Field(default=None, ge=1, le=5)
    tool: Quality
    arguments: Quality
    efficiency: Literal["未评", "合理", "冗余"]
    category: Category
    state: State
    favorite: bool
    note: str = Field(max_length=600)


class Search(Input):
    hours: int = Field(default=24, ge=1, le=720)
    offset: int = Field(default=0, ge=0, le=50000)
    user: str = Field(default="", pattern="^([a-f0-9]{32})?$")
    session: str = Field(default="", pattern="^([a-f0-9]{32})?$")
    build: str = Field(default="", max_length=100)
    tool: str = Field(default="", max_length=100)
    status: str = Field(default="", max_length=40)
    classification: Literal["", "business", "system", "greeting", "capability", "unknown"] = ""
    category: Category = ""
    state: State = ""
    mode: Literal["", "issues", "favorite", "pending", "missing", "failed"] = ""
    keyword: str = Field(default="", max_length=80)
    preview: bool = False
    origin: Literal["", "message", "followup", "captured", "history"] = ""


# Only use a unique actor/session. Mixed evidence is not attributed by guessing.
ROWS = """
WITH outcome_page AS MATERIALIZED (
 SELECT task_id,status,classification,tenant_id,installation_id,
   CASE WHEN status IN ('FAILED','UNKNOWN') THEN jsonb_build_object(
     'task_id',task_id,'reason',reason,'is_help',is_help,'delivery_status',delivery_status,
     'classification',classification,'stage',stage,'observed_name',observed_name,
     'observed_step',observed_step,'observed_outcome',observed_outcome,'status',status)
   END AS failure FROM eureka_ops.outcomes
 WHERE tenant_id=%(tenant)s AND installation_id=%(installation)s
 AND created_at>=now()-%(hours)s*interval '1 hour'
), first_capture AS (
 SELECT (SELECT t.created_at FROM eureka_ops.events e
   JOIN eureka_ops.traces t USING (tenant_id,installation_id,task_id)
   WHERE e.tenant_id=%(tenant)s AND e.installation_id=%(installation)s AND e.kind='request'
   ORDER BY e.created_at,e.event_id LIMIT 1) AS started
), linked AS MATERIALIZED (
 SELECT task_id,delivery_status,accepted_at,created_at FROM eureka_ops.write_deliveries
 WHERE tenant_id=%(tenant)s AND installation_id=%(installation)s
   AND created_at>=now()-%(hours)s*interval '1 hour'
), grouped AS (
 SELECT t.task_id,t.created_at,o.status,o.classification,o.failure,t.conversation_kind,t.card_accepted,
        i.origin,coalesce(t.created_at < f.started,false) AS historical,
        s.*,e.user_key,e.tokens,coalesce(e.worker_build,s.worker_span_build,s.span_build) AS build,
        d.delivery_status AS delivery,d.child AS write_child,r.rating,r.revision,
        round(extract(epoch FROM (coalesce(d.accepted_at,s.last_reply)-t.created_at))*1000) AS elapsed
 FROM eureka_ops.traces t
 JOIN eureka_ops.turn_info i USING (tenant_id,installation_id,task_id)
 JOIN outcome_page o USING (tenant_id,installation_id,task_id)
 CROSS JOIN first_capture f
 LEFT JOIN LATERAL (
    SELECT count(*) FILTER (WHERE kind='tool') AS steps,
           bool_or(kind='question') AS question,bool_or(kind='reply') AS reply,
           bool_or(limited) AS limited,string_agg(DISTINCT build,',' ORDER BY build) AS span_build,
           string_agg(DISTINCT build,',' ORDER BY build) FILTER (WHERE kind<>'question') AS worker_span_build,
           (array_agg(name ORDER BY created_at DESC,span_id DESC) FILTER (WHERE kind='reply'))[1] AS reply_type,
           max(created_at) FILTER (WHERE kind='reply') AS last_reply,
           CASE WHEN count(DISTINCT session_key)=1 THEN max(session_key) END AS session_key,
           bool_or(kind IN ('tool','mcp','proposal') AND strpos(lower(name),lower(%(tool)s))>0) AS used_tool
    FROM eureka_ops.spans WHERE (tenant_id,installation_id,task_id)=(t.tenant_id,t.installation_id,t.task_id)
 ) s ON true
 LEFT JOIN LATERAL (
    SELECT CASE WHEN count(DISTINCT user_key)=1 THEN max(user_key) END AS user_key,
           string_agg(DISTINCT details->>'build',',' ORDER BY details->>'build')
              FILTER (WHERE kind<>'request' AND details->>'build' LIKE 'src-%%') AS worker_build,
           sum(coalesce(input_tokens,0)+coalesce(output_tokens,0))
              FILTER (WHERE input_tokens IS NOT NULL OR output_tokens IS NOT NULL) AS tokens
    FROM eureka_ops.events WHERE (tenant_id,installation_id,task_id)=(t.tenant_id,t.installation_id,t.task_id)
 ) e ON true
 LEFT JOIN LATERAL (
    SELECT delivery_status,accepted_at,child FROM (
      SELECT delivery_status,accepted_at,created_at,false AS child FROM eureka_ops.deliveries
      WHERE (tenant_id,installation_id,task_id)=(t.tenant_id,t.installation_id,t.task_id)
      UNION ALL
      SELECT delivery_status,accepted_at,created_at,true FROM linked WHERE task_id=t.task_id
    ) deliveries
    ORDER BY created_at DESC LIMIT 1
 ) d ON true
 LEFT JOIN LATERAL (
    SELECT rating,revision FROM eureka_ops.reviews
    WHERE (tenant_id,installation_id,task_id)=(t.tenant_id,t.installation_id,t.task_id)
    ORDER BY revision DESC LIMIT 1
 ) r ON true
 WHERE t.tenant_id=%(tenant)s AND t.installation_id=%(installation)s
 AND t.created_at>=now()-%(hours)s*interval '1 hour'
)
SELECT *,count(*) OVER() AS total,
 count(*) FILTER(WHERE question) OVER() AS questions,
 count(*) FILTER(WHERE reply) OVER() AS replies,
 count(*) FILTER(WHERE question AND reply) OVER() AS pairs,
 count(*) FILTER(WHERE historical) OVER() AS history_count,
 count(*) FILTER(WHERE origin<>'message' AND NOT historical) OVER() AS followups,
 count(*) FILTER(WHERE origin='message' AND NOT historical) OVER() AS messages,
 count(*) FILTER(WHERE origin='message' AND NOT historical AND question AND reply) OVER() AS message_pairs,
 count(*) FILTER(WHERE limited) OVER() AS limited_count,
 count(*) FILTER(WHERE steps>0) OVER() AS with_tools
FROM grouped
WHERE (%(user)s='' OR user_key=%(user)s)
 AND CASE %(origin)s WHEN 'message' THEN origin='message' WHEN 'followup' THEN origin<>'message'
   WHEN 'captured' THEN origin='message' AND NOT historical WHEN 'history' THEN historical ELSE true END
 AND (%(session)s='' OR session_key=%(session)s)
 AND (%(build)s='' OR strpos(lower(build),lower(%(build)s))>0)
 AND (%(tool)s='' OR used_tool)
 AND (%(status)s='' OR status=%(status)s)
 AND (%(classification)s='' OR classification=%(classification)s)
 AND (%(category)s='' OR rating->>'category'=%(category)s)
 AND (%(state)s='' OR rating->>'state'=%(state)s)
 AND CASE %(mode)s
   WHEN 'issues' THEN rating->>'state'<>''
   WHEN 'favorite' THEN rating->>'favorite'='true'
   WHEN 'pending' THEN coalesce(rating->>'completion','未评')='未评'
   WHEN 'missing' THEN NOT coalesce(question AND reply,false)
   WHEN 'failed' THEN status IN ('FAILED','UNKNOWN') OR lower(delivery)='failed'
       OR (classification NOT IN ('greeting','capability') AND rating->>'completion'='失败')
   ELSE true END
ORDER BY CASE WHEN %(session)s<>'' THEN created_at END ASC,created_at DESC,task_id LIMIT 26 OFFSET %(offset)s
"""


def mount(router, scope, oa, connection, guard, dsn, key, headers):
    @contextmanager
    def review_db(response):
        if not guard.acquire(blocking=False):
            raise HTTPException(503, headers=headers)
        try:
            response.headers.update(headers)
            with psycopg.connect(dsn, connect_timeout=2, row_factory=dict_row,
                                 options="-c statement_timeout=1200 -c lock_timeout=200") as conn:
                yield conn
        except psycopg.errors.UniqueViolation:
            raise HTTPException(409, "Review changed", headers=headers) from None
        except (psycopg.Error, InvalidTag, ValueError):
            raise HTTPException(503, "Review unavailable", headers=headers) from None
        finally:
            guard.release()

    def audit(conn, ids, operator):
        conn.execute("""INSERT INTO eureka_ops.access_audit(tenant_id,installation_id,task_id,operator_name)
                        SELECT %s,%s,unnest(%s::uuid[]),%s""", (*scope, ids, operator))
        conn.commit()

    from eureka.ops import issues, quality
    issues.mount(router, scope, review_db, key)
    quality.mount(router, scope, connection, review_db, audit, key)

    @router.post("/api/conversations")
    def conversations(query: Search, request: Request, response: Response):
        with connection(response) as conn:
            rows = conn.execute(ROWS, dict(query.model_dump(), tenant=scope[0], installation=scope[1])).fetchall()
        for row in rows:
            if row["failure"] is None:
                del row["failure"]
        items = rows[:25]
        keyword = query.keyword.strip().casefold()
        if items and (keyword or query.preview):
            by_id = {i["task_id"]: i for i in items}
            with review_db(response) as conn:
                audit(conn, list(by_id), request.state.operator)
                data = conn.execute("""
                    SELECT DISTINCT ON (p.task_id,s.kind) p.task_id,s.kind,p.span_id,p.ciphertext
                    FROM eureka_ops.payloads p JOIN eureka_ops.spans s
                    USING (tenant_id,installation_id,task_id,span_id)
                    WHERE p.tenant_id=%s AND p.installation_id=%s AND p.task_id=ANY(%s)
                    AND s.kind IN ('question','reply') AND p.expires_at>now()
                    ORDER BY p.task_id,s.kind,s.created_at DESC,p.span_id
                """, (*scope, list(by_id))).fetchall()
                cipher = AESGCM(key)
                for row in data:
                    task, blob = row["task_id"], row["ciphertext"]
                    value = json.loads(cipher.decrypt(blob[:12], blob[12:], aad((*scope, task, row["span_id"]))))
                    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                    index = text.casefold().find(keyword)
                    start = max(0, index-32)
                    by_id[task][row["kind"]+"_text"] = ("…" if start else "") + text[start:start+160]
                    if index >= 0:
                        by_id[task]["matched"] = True
            if keyword:
                items = [item for item in items if item.get("matched")]
        counts = {k: rows[0][k] if rows else 0 for k in
                   ("total","questions","replies","pairs","limited_count","with_tools",
                    "history_count","followups","messages","message_pairs")}
        return {"items": items, "counts": counts, "more": len(rows)>25}

    @router.post("/api/requests/{task_id}/review")
    def review(task_id: UUID, request: Request, response: Response, update: Review | None = None):
        identity = (*scope, task_id)
        actor = request.state.operator
        with review_db(response) as conn:
            if not conn.execute("""SELECT 1 FROM eureka_ops.traces
                    WHERE tenant_id=%s AND installation_id=%s AND task_id=%s""", identity).fetchone():
                raise HTTPException(404, headers=headers)
            if update is not None:
                clean, limited = encode(update.note)
                if limited or bool(update.category) != bool(update.state):
                    raise HTTPException(422, "Invalid note or issue", headers=headers)
                revision = update.revision + 1
                nonce = os.urandom(12)
                blob = nonce + AESGCM(key).encrypt(nonce, clean, aad(("review", *identity, revision)))
                # Single shared review. A concurrent editor cannot silently overwrite another revision.
                inserted = conn.execute("""INSERT INTO eureka_ops.reviews
                    (tenant_id,installation_id,task_id,revision,operator_name,rating,note_cipher)
                    SELECT %s,%s,%s,%s,%s,%s,%s WHERE %s=(
                      SELECT coalesce(max(revision),0) FROM eureka_ops.reviews
                      WHERE tenant_id=%s AND installation_id=%s AND task_id=%s)
                    RETURNING revision""", (*identity, revision, actor,
                        Jsonb(update.model_dump(exclude={"revision","note"})), blob,
                        update.revision, *identity)).fetchone()
                if not inserted:
                    raise HTTPException(409, "Review changed", headers=headers)
                return inserted
            audit(conn, [task_id], actor)
            row = conn.execute("""SELECT revision,rating,note_cipher,created_at,operator_name
                FROM eureka_ops.reviews WHERE tenant_id=%s AND installation_id=%s AND task_id=%s
                ORDER BY revision DESC LIMIT 1""", identity).fetchone()
            if not row:
                return {"revision": 0}
            blob = row.pop("note_cipher")
            row["note"] = json.loads(AESGCM(key).decrypt(
                blob[:12], blob[12:], aad(("review", *identity, row["revision"]))))
            return row
