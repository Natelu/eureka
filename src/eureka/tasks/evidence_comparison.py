"""Compare two admitted sources and validate verbatim citations before rendering."""
from hashlib import sha256
import json
import logging

from eureka.agent.budget import MAX_EVIDENCE_COMPARISON_STEP
from eureka.agent.planner import PlanningFailed
from eureka.agent.runtime import DecisionContext
from eureka.agent.telemetry import log_fields
from eureka.tasks.agent_model_steps import take_followup
from eureka.tools.document_tools import REPORT_EXCERPT_CONFLICT


logger = logging.getLogger(__name__)


def compare_evidence(conn, lease, execution, cipher, planner, *, left, right, workspace):
    if not left or not right:
        return None
    evidence_key = sha256(json.dumps([left, right], ensure_ascii=False).encode()).hexdigest()
    checkpoint = take_followup(
        conn, lease, execution.principal, cipher, execution.credential_ref,
        step_no=MAX_EVIDENCE_COMPARISON_STEP, step_limit=MAX_EVIDENCE_COMPARISON_STEP,
        observation_key=evidence_key, document_workspace=workspace,
    )
    if checkpoint is None:
        return None

    def validate(proposal):
        left_quote, right_quote = proposal.conflicting_excerpts
        if not any(left_quote in excerpt for excerpt in left) or right_quote not in right:
            raise PlanningFailed("source comparison used a quote outside the observed evidence")

    try:
        result = planner.select_read_tool(
            DecisionContext(execution.question, {"left": json.dumps(left, ensure_ascii=False), "right": right}),
            (REPORT_EXCERPT_CONFLICT,), checkpoint=checkpoint, validate=validate,
            phase="evidence_comparison",
            guidance="Only report an explicit contradiction about the same claim, subject, and period. "
                     "Differences in wording, scope, time, or a missing detail are insufficient. "
                     "Use exact short quotes from the supplied sides. Otherwise stop, including when uncertain.",
        )
    except PlanningFailed:
        logger.info("agent_evidence_comparison", extra=log_fields("agent_evidence_comparison", outcome="unavailable"))
        return None
    logger.info("agent_evidence_comparison", extra=log_fields(
        "agent_evidence_comparison", outcome="conflict_reported" if result is not None else "no_report",
    ))
    return result.conflicting_excerpts if result is not None else None
