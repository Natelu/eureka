"""One-time audited classification of retained help-card questions. No raw output."""
from collections import Counter
import json
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.exceptions import InvalidTag
import psycopg

from eureka.ops.detail import aad
from eureka.tasks.onboarding_cards import onboarding_kind


def label_history(conn, scope, key):
    ids = [row[0] for row in conn.execute("""
        SELECT DISTINCT c.task_id FROM eureka_ops.help_candidates c
        JOIN eureka_ops.spans s USING (tenant_id,installation_id,task_id)
        JOIN eureka_ops.payloads p USING (tenant_id,installation_id,task_id,span_id)
        WHERE c.tenant_id=%s AND c.installation_id=%s AND s.kind='question'
          AND NOT s.limited AND p.expires_at>now()
        ORDER BY c.task_id LIMIT 250""", scope)]
    if not ids:
        return {}
    conn.execute("""INSERT INTO eureka_ops.access_audit(tenant_id,installation_id,task_id,operator_name)
                    SELECT %s,%s,unnest(%s::uuid[]),'ops-help-classifier-v1'""", (*scope,ids))
    conn.commit()
    counts = Counter()
    cipher = AESGCM(key)
    for task, span, blob in conn.execute("""
        SELECT DISTINCT ON (s.task_id) s.task_id,s.span_id,p.ciphertext FROM eureka_ops.spans s
        JOIN eureka_ops.payloads p USING (tenant_id,installation_id,task_id,span_id)
        WHERE s.tenant_id=%s AND s.installation_id=%s AND s.task_id=ANY(%s) AND s.kind='question'
        AND NOT s.limited AND p.expires_at>now() ORDER BY s.task_id,s.created_at,s.span_id""", (*scope,ids)):
        try:
            label = onboarding_kind(json.loads(cipher.decrypt(blob[:12],blob[12:],aad((*scope,task,span)))))
        except (InvalidTag, ValueError):
            counts["unavailable"] += 1
            continue
        if label:
            conn.execute("""INSERT INTO eureka_ops.help_labels VALUES (%s,%s,%s,%s)
                            ON CONFLICT DO NOTHING""", (*scope,task,label))
        counts[label or "unmatched"] += 1
    conn.commit()
    return dict(counts)


if __name__ == "__main__":
    with psycopg.connect(os.environ["EUREKA_OPS_REVIEW_DSN"],connect_timeout=2,
                         options="-c statement_timeout=1500 -c lock_timeout=250") as db:
        print(label_history(db, (os.environ["DINGTALK_TENANT_ID"],os.environ["DINGTALK_INSTALLATION_ID"]),
                            bytes.fromhex(os.environ["EUREKA_OPS_PAYLOAD_KEY"])))
