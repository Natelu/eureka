"""Limits for model selection, reads, and optional source comparison."""

MAX_AGENT_STEPS = 2
MAX_COMPOSED_READ_STEPS = 3
MAX_UNIFIED_LOOP_STEPS = 6
MAX_EVIDENCE_COMPARISON_STEP = max(MAX_COMPOSED_READ_STEPS + 1, MAX_UNIFIED_LOOP_STEPS)
MAX_COMPOSED_INPUT_TOKENS = 12_000
MAX_MODEL_COMPLETION_TOKENS = 1024
MAX_MODEL_REQUEST_BYTES = 32 * 1024
MIN_TOOL_DISPATCH_SECONDS = 10



def model_usage_count(response, key):
    usage = response.get("usage") if isinstance(response, dict) else None
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if type(value) is int and value >= 0 else None
