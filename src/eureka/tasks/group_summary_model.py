"""Classify scoped evidence using the last available model step."""
from hashlib import sha256
from itertools import islice
import json

from eureka.agent.planner import PlanningFailed
from eureka.tasks.agent_model_steps import take_followup

MAX_CLASSIFIED_MESSAGES = 16
MAX_EXCERPT_CHARS = 200


def classify_message_excerpts(conn, lease, execution, *, planner, question_cipher, group_ref, excerpts):
    pairs = tuple(islice(excerpts, MAX_CLASSIFIED_MESSAGES))
    if not group_ref or not pairs:
        return ()
    ids, snippets = zip(*pairs, strict=True)
    snippets = tuple(" ".join(text.split())[:MAX_EXCERPT_CHARS] for text in snippets)
    material = json.dumps([group_ref, list(zip(ids, snippets, strict=True))])
    checkpoint = take_followup(conn, lease, execution.principal, question_cipher, execution.credential_ref,
                               observation_key=sha256(material.encode()).hexdigest())
    if checkpoint is None:
        return ()
    try:
        report = planner.classify_group_messages(snippets, checkpoint=checkpoint)
    except PlanningFailed:
        return ()
    if report is None:
        return ()
    return tuple((ids[index - 1], label) for index, label in report.message_labels)
