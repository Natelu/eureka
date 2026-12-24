"""OA team workflow, isolated from collector and analysis writes."""
import json
import os
from typing import Literal
from uuid import uuid4

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field

from eureka.ops.detail import aad, encode


class Action(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0, le=2147483646)
    state: Literal["待处理", "处理中", "已解决", "已忽略", "误报"]
    priority: int | None = Field(default=None, ge=1, le=3)
    note: str = Field(max_length=600)


LIST = """
WITH hits AS (
 SELECT fingerprint,stage,reason,component,min(severity) AS severity,
 min(occurred) AS first_at,max(occurred) AS last_at,count(*) AS occurrences,
 count(distinct user_key) AS people,count(distinct build) AS builds,
 count(*) FILTER(WHERE occurred>=now()-%(hours)s*interval '30 minutes') AS recent
 FROM eureka_ops.issue_hits WHERE tenant_id=%(t)s AND installation_id=%(i)s
 AND occurred>=now()-%(hours)s*interval '1 hour'
 AND (%(build)s='' OR strpos(lower(build),lower(%(build)s))>0)
 GROUP BY fingerprint,stage,reason,component
 UNION ALL
 SELECT fingerprint,'人工','手动创建','',2,min(created_at),max(created_at),0,0,0,0
 FROM eureka_ops.issue_actions WHERE tenant_id=%(t)s AND installation_id=%(i)s
 AND fingerprint LIKE 'm%%' AND %(build)s=''
 GROUP BY fingerprint HAVING max(created_at)>=now()-%(hours)s*interval '1 hour'
), board AS (
 SELECT h.*,coalesce(a.revision,0) AS revision,a.priority,
 coalesce(a.priority,CASE WHEN people>=3 OR occurrences>=5 THEN 1 ELSE severity END) AS level,
 CASE WHEN a.state='已解决' AND last_at>a.created_at THEN '复发'
 ELSE coalesce(a.state,'待处理') END AS state
 FROM hits h LEFT JOIN LATERAL (
    SELECT revision,priority,state,created_at FROM eureka_ops.issue_actions
    WHERE tenant_id=%(t)s AND installation_id=%(i)s AND fingerprint=h.fingerprint
    ORDER BY revision DESC LIMIT 1
 ) a ON true
)
SELECT *,count(*) OVER() AS total FROM board
WHERE (%(state)s='' OR state=%(state)s)
 AND (%(source)s='' OR (%(source)s='manual')=(stage='人工'))
 AND (%(search)s='' OR strpos(lower(stage||' '||reason||' '||component),lower(%(search)s))>0)
ORDER BY state IN ('已解决','已忽略','误报'),level,last_at DESC,fingerprint LIMIT 25 OFFSET %(offset)s
"""


def mount(router, scope, review_db, key):
    def decode(row, fp):
        blob = row.pop("note_cipher")
        row["note"] = json.loads(AESGCM(key).decrypt(
            blob[:12], blob[12:], aad(("issue", *scope, fp, row["revision"]))))

    @router.get("/api/issues")
    def board(response: Response, hours: int = Query(24, ge=1, le=720),
              offset: int = Query(0, ge=0, le=50000), state: str = Query("", max_length=20),
              search: str = Query("", max_length=100), build: str = Query("", max_length=100),
              source: Literal["", "auto", "manual"] = ""):
        with review_db(response) as conn:
            health = conn.execute("""SELECT heartbeat,delay,heartbeat<now()-interval '6 minutes' AS stale
                FROM eureka_ops.issue_cursor WHERE tenant_id=%s AND installation_id=%s""", scope).fetchone()
            items = conn.execute(LIST, dict(t=scope[0], i=scope[1], hours=hours, offset=offset,
                                           state=state, search=search, build=build, source=source)).fetchall()
            for row in items:
                fp = row["fingerprint"]
                if fp.startswith("m"):
                    first = conn.execute("""SELECT revision,note_cipher FROM eureka_ops.issue_actions
                        WHERE tenant_id=%s AND installation_id=%s AND fingerprint=%s AND revision=1""",
                                         (*scope, fp)).fetchone()
                    decode(first, fp)
                    row["reason"] = first["note"][:80]
            return dict(health=health, items=items, total=items[0]["total"] if items else 0)

    @router.get("/api/issues/{fp}")
    def detail(fp: str, response: Response, hours: int = Query(24, ge=1, le=720),
               build: str = Query("", max_length=100)):
        with review_db(response) as conn:
            identity = (*scope, fp)
            samples = conn.execute("""SELECT task_id,occurred,build,step,evidence
                FROM eureka_ops.issue_hits WHERE tenant_id=%s AND installation_id=%s AND fingerprint=%s
                AND occurred>=now()-%s*interval '1 hour' AND (%s='' OR strpos(lower(build),lower(%s))>0)
                ORDER BY occurred DESC LIMIT 20""", (*identity, hours, build, build)).fetchall()
            history = conn.execute("""SELECT revision,state,priority,note_cipher,created_at
                FROM eureka_ops.issue_actions WHERE tenant_id=%s AND installation_id=%s AND fingerprint=%s
                ORDER BY revision DESC LIMIT 20""", identity).fetchall()
            if not samples and not history:
                raise HTTPException(404)
            for row in history:
                decode(row, fp)
            return dict(samples=samples, history=history)

    @router.post("/api/issues/{fp}")
    def save(fp: str, action: Action, request: Request, response: Response):
        new = fp == "new"
        if new:
            fp = "m" + uuid4().hex
        clean, limited = encode(action.note.strip())
        if limited or (new and (action.revision or not action.note.strip())):
            raise HTTPException(422)
        identity = (*scope, fp)
        with review_db(response) as conn:
            if not new and not conn.execute("""SELECT 1 FROM eureka_ops.issue_hits
                WHERE tenant_id=%s AND installation_id=%s AND fingerprint=%s
                UNION ALL SELECT 1 FROM eureka_ops.issue_actions
                WHERE tenant_id=%s AND installation_id=%s AND fingerprint=%s LIMIT 1""",
                                            identity * 2).fetchone():
                raise HTTPException(404)
            revision = action.revision + 1
            nonce = os.urandom(12)
            blob = nonce + AESGCM(key).encrypt(nonce, clean, aad(("issue", *identity, revision)))
            if not conn.execute("""INSERT INTO eureka_ops.issue_actions
                (tenant_id,installation_id,fingerprint,revision,state,priority,operator_name,note_cipher)
                SELECT %s,%s,%s,%s,%s,%s,%s,%s WHERE %s=(SELECT coalesce(max(revision),0)
                FROM eureka_ops.issue_actions WHERE tenant_id=%s AND installation_id=%s AND fingerprint=%s)
                RETURNING revision""", (*identity, revision, action.state, action.priority,
                                        request.state.operator, blob, action.revision, *identity)).fetchone():
                raise HTTPException(409)
            return dict(fingerprint=fp, revision=revision)
