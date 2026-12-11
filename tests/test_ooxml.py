"""Unit tests for zero-dependency OOXML (DOCX / PPTX / XLSX) extraction and security guards."""
from __future__ import annotations

import io
from pathlib import Path
import zipfile

import pytest

from eureka.integrations.dingtalk.ooxml import (
    EncryptedOOXMLError,
    OOXMLSecurityError,
    _OLE2_MAGIC,
    _format_excel_serial,
    _is_date_format_code,
    _resolve_ooxml_target,
    extract_docx_text,
    extract_office_text,
    extract_pptx_text,
    extract_xlsx_text,
)


def _zip_bytes(entries: dict[str, str | bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, content in entries.items():
            zf.writestr(name, content.encode("utf-8") if isinstance(content, str) else content)
    return buf.getvalue()


def _sample_pptx_entries() -> dict[str, str]:
    return {
        "ppt/presentation.xml": (
            '<p:presentation xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<p:sldIdLst><p:sldId id="256" r:id="rId2"/><p:sldId id="257" r:id="rId1"/></p:sldIdLst>'
            "</p:presentation>"
        ),
        "ppt/_rels/presentation.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="slides/slide2.xml"/>'
            '<Relationship Id="rIdBad" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="../../etc/passwd"/>'
            '<Relationship Id="rIdExt" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide" Target="https://evil.invalid/x" TargetMode="External"/>'
            "</Relationships>"
        ),
        "ppt/slides/slide2.xml": (
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
            'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006">'
            "<p:cSld><p:spTree>"
            "<p:sp><p:txBody><a:p><a:r><a:t>Q4 汇报标题</a:t></a:r></a:p></p:txBody></p:sp>"
            "<p:grpSp><p:sp><p:txBody><a:p><a:r><a:t>组合框内</a:t></a:r><a:tab/><a:r><a:t>子项</a:t></a:r></a:p></p:txBody></p:sp></p:grpSp>"
            "<p:graphicFrame><a:graphic><a:graphicData><a:tbl>"
            "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>指标</a:t></a:r></a:p></a:txBody></a:tc>"
            "<a:tc><a:txBody><a:p><a:r><a:t>完成率</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
            "<a:tr><a:tc><a:txBody><a:p><a:r><a:t>交付</a:t></a:r></a:p></a:txBody></a:tc>"
            "<a:tc><a:txBody><a:p><a:r><a:t>98%</a:t></a:r></a:p></a:txBody></a:tc></a:tr>"
            "</a:tbl></a:graphicData></a:graphic></p:graphicFrame>"
            "<mc:AlternateContent>"
            "<mc:Choice><p:sp><p:txBody><a:p><a:r><a:t>兼容块首选</a:t></a:r></a:p></p:txBody></p:sp></mc:Choice>"
            "<mc:Fallback><p:sp><p:txBody><a:p><a:r><a:t>兼容块回退</a:t></a:r></a:p></p:txBody></p:sp></mc:Fallback>"
            "</mc:AlternateContent>"
            "</p:spTree></p:cSld></p:sld>"
        ),
        "ppt/slides/_rels/slide2.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdN1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide1.xml"/>'
            "</Relationships>"
        ),
        "ppt/notesSlides/notesSlide1.xml": (
            '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree>"
            '<p:sp><p:nvSpPr><p:nvPr><p:ph type="body"/></p:nvPr></p:nvSpPr>'
            "<p:txBody><a:p><a:r><a:t>强调稳定性指标</a:t></a:r></a:p></p:txBody></p:sp>"
            '<p:sp><p:nvSpPr><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr>'
            "<p:txBody><a:p><a:r><a:t>1</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:notes>"
        ),
        "ppt/slides/slide1.xml": (
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree>"
            "<p:sp><p:txBody><a:p><a:r><a:t>第二页正文</a:t></a:r><a:br/><a:r><a:t>换行内容</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:sld>"
        ),
        "ppt/slides/_rels/slide1.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rIdN2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide" Target="../notesSlides/notesSlide2.xml"/>'
            "</Relationships>"
        ),
        # Notes slide containing ONLY slide number placeholder should not emit "[备注] 2".
        "ppt/notesSlides/notesSlide2.xml": (
            '<p:notes xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree>"
            '<p:sp><p:nvSpPr><p:nvPr><p:ph type="sldNum"/></p:nvPr></p:nvSpPr>'
            "<p:txBody><a:p><a:r><a:t>2</a:t></a:r></a:p></p:txBody></p:sp>"
            "</p:spTree></p:cSld></p:notes>"
        ),
    }


def _sample_xlsx_entries() -> dict[str, str]:
    return {
        "xl/workbook.xml": (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="迭代排期" sheetId="1" r:id="rId1"/>'
            '<sheet name="图表页" sheetId="2" r:id="rIdChart"/>'
            '<sheet name="风险清单" sheetId="3" r:id="rId2"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rIdChart" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/chartsheet" Target="chartsheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet2.xml"/>'
            "</Relationships>"
        ),
        "xl/sharedStrings.xml": (
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<si><t>上线日期</t><rPh sb="0" eb="2"><t>SHANGXIAN</t></rPh></si>'
            "<si><r><t>解析</t></r><r><t>补齐</t></r></si>"
            "</sst>"
        ),
        "xl/styles.xml": (
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts><numFmt numFmtId="164" formatCode="yyyy&quot;年&quot;m&quot;月&quot;d&quot;日&quot;"/>'
            '<numFmt numFmtId="165" formatCode="0&quot;天&quot;"/></numFmts>'
            '<cellXfs><xf numFmtId="0"/><xf numFmtId="14"/><xf numFmtId="164"/><xf numFmtId="165"/></cellXfs>'
            "</styleSheet>"
        ),
        "xl/worksheets/sheet1.xml": (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="C1" t="inlineStr"><is><t>状态</t><rPh sb="0" eb="2"><t>ZHUANGTAI</t></rPh></is></c>'
            '<c r="XFD1" t="inlineStr"><is><t>越界稀疏列</t></is></c></row>'
            '<row r="2"><c r="A2" s="1"><v>46366</v></c><c r="B2" t="s"><v>1</v></c><c r="C2" t="b"><v>1</v></c></row>'
            '<row r="3"><c r="A3" s="2"><v>46367.5</v></c><c r="B3" s="3"><v>5</v></c><c r="C3" t="str"><v>公式结果</v></c></row>'
            "</sheetData></worksheet>"
        ),
        "xl/worksheets/sheet2.xml": (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" t="inlineStr"><is><t>无高危风险</t></is></c></row>'
            "</sheetData></worksheet>"
        ),
    }


def test_pptx_order_groups_tables_alternate_content_notes_and_fallback(tmp_path: Path):
    pptx_bytes = _zip_bytes(_sample_pptx_entries())
    text, truncated = extract_pptx_text(pptx_bytes)
    assert truncated is False
    assert "## Slide 1\nQ4 汇报标题\n组合框内\t子项\n指标\t完成率\n交付\t98%\n兼容块首选\n[备注] 强调稳定性指标" in text
    assert "兼容块回退" not in text
    assert "## Slide 2\n第二页正文\n换行内容" in text
    assert "[备注] 2" not in text

    # File path dispatch and include_notes=False
    pptx_file = tmp_path / "report.pptx"
    pptx_file.write_bytes(pptx_bytes)
    no_notes, _ = extract_office_text(pptx_file, include_notes=False)
    assert "强调稳定性指标" not in no_notes and "Q4 汇报标题" in no_notes

    # Fallback natural sorting when presentation.xml is absent (slide2 before slide10)
    fallback_bytes = _zip_bytes({
        "ppt/slides/slide10.xml": (
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>第十页</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
        ),
        "ppt/slides/slide2.xml": (
            '<p:sld xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
            'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
            "<p:cSld><p:spTree><p:sp><p:txBody><a:p><a:r><a:t>第二页</a:t></a:r></a:p></p:txBody></p:sp></p:spTree></p:cSld></p:sld>"
        ),
    })
    fb_text, _ = extract_pptx_text(fallback_bytes)
    assert fb_text.index("第二页") < fb_text.index("第十页")


def test_xlsx_sheets_dates_rph_sparse_cols_and_1904_mode(tmp_path: Path):
    xlsx_bytes = _zip_bytes(_sample_xlsx_entries())
    text, truncated = extract_xlsx_text(xlsx_bytes)
    assert truncated is False
    assert "## Sheet: 迭代排期" in text
    assert "上线日期\t\t状态" in text
    assert "SHANGXIAN" not in text and "ZHUANGTAI" not in text
    assert "越界稀疏列" not in text
    assert "2026-12-10\t解析补齐\tTRUE" in text
    assert "2026-12-11 12:00:00\t5\t公式结果" in text
    assert "## Sheet: 风险清单\n无高危风险" in text

    # Local path dispatch
    xlsx_file = tmp_path / "schedule.xlsx"
    xlsx_file.write_bytes(xlsx_bytes)
    via_path, _ = extract_office_text(xlsx_file)
    assert via_path == text

    # 1904 date system + edge date serials + date format heuristics
    assert _format_excel_serial("1", False) == "1900-01-01"
    assert _format_excel_serial("59", False) == "1900-02-28"
    assert _format_excel_serial("61", False) == "1900-03-01"
    assert _format_excel_serial("0.5", False) == "12:00:00"
    assert _format_excel_serial("1", True) == "1904-01-02"
    assert _is_date_format_code("yyyy-mm-dd") is True
    assert _is_date_format_code('yyyy"年"m"月"d"日"') is True
    assert _is_date_format_code("#,##0.00") is False
    assert _is_date_format_code('0"天"') is False

    # Workbook with date1904="1"
    xlsx_1904 = _zip_bytes({
        "xl/workbook.xml": (
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<workbookPr date1904="1"/>'
            '<sheets><sheet name="Mac表" sheetId="1" r:id="rId1"/></sheets></workbook>'
        ),
        "xl/_rels/workbook.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            "</Relationships>"
        ),
        "xl/styles.xml": (
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<cellXfs><xf numFmtId="14"/></cellXfs></styleSheet>'
        ),
        "xl/worksheets/sheet1.xml": (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            '<row r="1"><c r="A1" s="0"><v>1</v></c></row></sheetData></worksheet>'
        ),
    })
    mac_text, _ = extract_xlsx_text(xlsx_1904)
    assert "1904-01-02" in mac_text


def test_ooxml_security_budgets_encryption_traversal_and_early_truncation():
    xlsx_bytes = _zip_bytes(_sample_xlsx_entries())
    pptx_bytes = _zip_bytes(_sample_pptx_entries())

    # 1. Shared byte budget stops decompression before OOM (and inherits OverflowError)
    with pytest.raises(OOXMLSecurityError):
        extract_xlsx_text(xlsx_bytes, max_bytes=128)
    with pytest.raises(OverflowError):
        extract_pptx_text(pptx_bytes, max_bytes=128)

    # 2. Entry count budget stops excessive XML member reads
    with pytest.raises(OOXMLSecurityError):
        extract_pptx_text(pptx_bytes, max_entries=2)

    # 3. Encrypted OOXML (OLE2 magic) raises EncryptedOOXMLError (PermissionError), not BadZipFile
    encrypted_blob = _OLE2_MAGIC + b"\x00" * 64
    with pytest.raises(EncryptedOOXMLError):
        extract_xlsx_text(encrypted_blob)
    with pytest.raises(PermissionError):
        extract_pptx_text(encrypted_blob)
    with pytest.raises(PermissionError):
        extract_docx_text(encrypted_blob)

    # 4. Corrupted non-zip data raises BadZipFile
    with pytest.raises(zipfile.BadZipFile):
        extract_xlsx_text(b"not a zip at all")

    # 5. Path traversal helper blocks parent escape and preserves normalized Windows backslashes
    assert _resolve_ooxml_target("ppt", "../../etc/passwd") is None
    assert _resolve_ooxml_target("ppt", r"slides\slide1.xml") == "ppt/slides/slide1.xml"
    assert _resolve_ooxml_target("ppt", "/ppt/slides/slide1.xml") == "ppt/slides/slide1.xml"

    # 6. Early truncation stops streaming once char budget is reached
    big_rows = "".join(
        f'<row r="{i}"><c r="A{i}" t="inlineStr"><is><t>排期行-{i}-{"A" * 40}</t></is></c></row>'
        for i in range(1, 200)
    )
    big_xlsx = _zip_bytes({
        "xl/worksheets/sheet1.xml": (
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{big_rows}</sheetData></worksheet>"
        ),
    })
    short_text, is_cut = extract_xlsx_text(big_xlsx, max_chars=200)
    assert is_cut is True and "排期行-1-" in short_text and "排期行-199-" not in short_text

    # 7. Unsupported extension rejected cleanly
    with pytest.raises(ValueError, match="unsupported_type"):
        extract_office_text(b"abc", extension="xls")


def test_docx_preserves_body_order_and_formats_tables_as_markdown_rows():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        "<w:p><w:r><w:t>一、季度报价台账</w:t></w:r>"
        "<w:ins><w:r><w:t>（定稿）</w:t></w:r></w:ins>"
        "<w:del><w:r><w:delText>（草稿）</w:delText></w:r></w:del></w:p>"
        "<w:tbl>"
        "<w:tr>"
        "<w:tc><w:p><w:r><w:t>事项</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>负责人</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>报价</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "<w:tr>"
        "<w:tc><w:p><w:r><w:t>网关扩容</w:t></w:r></w:p><w:p><w:r><w:t>含备机</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>A | B</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p><w:r><w:t>12万</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "<w:tr>"
        "<w:tc><w:p><w:r><w:t>待定项</w:t></w:r></w:p></w:tc>"
        "<w:tc><w:p/></w:tc>"
        "<w:tc><w:p><w:r><w:t>3万</w:t></w:r></w:p></w:tc>"
        "</w:tr>"
        "<w:tr><w:tc><w:p/></w:tc><w:tc><w:p/></w:tc><w:tc><w:p/></w:tc></w:tr>"
        "</w:tbl>"
        "<w:sdt><w:sdtContent>"
        "<w:p><w:r><w:t>二、补充说明</w:t></w:r></w:p>"
        "<w:tbl><w:tr>"
        "<w:tc><w:p><w:r><w:t>外层列</w:t></w:r></w:p>"
        "<w:tbl><w:tr><w:tc><w:p><w:r><w:t>内嵌明细</w:t></w:r></w:p></w:tc></w:tr></w:tbl></w:tc>"
        "<w:tc><w:p><w:r><w:t>状态OK</w:t></w:r></w:p></w:tc>"
        "</w:tr></w:tbl>"
        "</w:sdtContent></w:sdt>"
        "<w:p><w:r><w:t>结语段落</w:t></w:r></w:p>"
        "</w:body></w:document>"
    )
    docx_bytes = _zip_bytes({"word/document.xml": xml})
    text, truncated = extract_docx_text(docx_bytes)
    assert truncated is False
    expected = (
        "一、季度报价台账（定稿）\n\n"
        "| 事项 | 负责人 | 报价 |\n"
        "| 网关扩容 含备机 | A \\| B | 12万 |\n"
        "| 待定项 |  | 3万 |\n\n"
        "二、补充说明\n\n"
        "| 外层列 内嵌明细 | 状态OK |\n\n"
        "结语段落"
    )
    assert text == expected
    assert "草稿" not in text

    # Mid-table early truncation still flushes rows collected so far
    many_rows = "".join(
        f"<w:tr><w:tc><w:p><w:r><w:t>任务-{i}</w:t></w:r></w:p></w:tc>"
        f"<w:tc><w:p><w:r><w:t>{'明细' * 20}</w:t></w:r></w:p></w:tc></w:tr>"
        for i in range(1, 100)
    )
    big_tbl_docx = _zip_bytes({
        "word/document.xml": (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            f"<w:body><w:tbl>{many_rows}</w:tbl></w:body></w:document>"
        ),
    })
    short_text, is_cut = extract_docx_text(big_tbl_docx, max_chars=200)
    assert is_cut is True and "| 任务-1 |" in short_text and "| 任务-99 |" not in short_text

