"""DingTalk presentation-only attribution, separate from business content."""
AI_SIGNATURE = "由 AI 代发"
# DingTalk card Markdown supports themed color tokens and auxiliary font size.
# Native sampleText and the shared form template cannot carry this Markdown safely.
AI_SIGNATURE_MARKDOWN = f"<font color=common_level3_base_color size=12>{AI_SIGNATURE}</font>"


def attribution_component():
    """A separate, subordinate StandardCard element after the content and actions."""
    return {"type": "markdown", "text": AI_SIGNATURE_MARKDOWN, "id": "eureka_ai_attribution"}


def plain_attribution(text):
    """Retain explicit AI attribution without a blank paragraph or duplicate legacy footer."""
    text = text.rstrip()
    while text.endswith("\n" + AI_SIGNATURE):
        text = text.removesuffix("\n" + AI_SIGNATURE).rstrip()
    if text == AI_SIGNATURE:
        return text
    return f"{text}\n{AI_SIGNATURE}" if text else AI_SIGNATURE
