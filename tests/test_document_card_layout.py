from types import SimpleNamespace as NS

from eureka.tasks.doc_read_reply import format_doc_read_card_reply
from eureka.tasks.model_read_outcomes import doc_read_outcome


def document(**overrides):
    base = dict(status="ok", query="search", doc=NS(
        node_id="node-1", name="示例方案", type_label="Word", doc_url="https://alidocs.dingtalk.com/i/nodes/a"),
        content="第一段\n\n第二段", content_keyword="", keyword_matches=(), search_truncated=False, truncated=False)
    return NS(**(base | overrides))


def test_body_preview_preserves_paragraphs_and_labels_source():
    outcome = doc_read_outcome(document(), "credential")
    body = outcome.render_card_body(True)
    assert body.startswith("**示例方案**")
    assert "**正文预览（非摘要）**" in body
    assert "第一段\n\n第二段" in body
    assert "[打开原文档](https://alidocs.dingtalk.com/i/nodes/a)" in body
    assert "正文预览（非摘要）" not in outcome.render(True)[1]


def test_preview_is_bounded_and_document_markup_is_not_interpreted():
    doc = document().doc
    doc.doc_url = "https://example.invalid/tracker"
    body = format_doc_read_card_reply(document(
        doc=doc, content="## Section\n![tracker](https://example.invalid/a)\n**原词**\n" + "长" * 850,
    ), authorized=True)
    assert "##" not in body and "example.invalid" not in body
    assert r"\*\*原词\*\*" in body
    assert "仅展示部分原文" in body
    assert len(body) < 620


def test_keyword_and_denied_are_distinct_from_summary():
    match = NS(page_number=3, slide_number=None, sheet_name=None, snippet="matching phrase")
    result = document(content="private text", content_keyword="phrase", keyword_matches=(match,), search_truncated=True)
    body = format_doc_read_card_reply(result, authorized=True)
    assert "PDF 第 3 页" in body and "matching phrase" in body and "部分正文" in body
    assert "private text" not in body
    assert "matching phrase" not in format_doc_read_card_reply(result, authorized=False)
