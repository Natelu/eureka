"""Zero-dependency stdlib OOXML (DOCX / PPTX / XLSX) text extraction with Zip Bomb guards."""
from __future__ import annotations

import datetime as dt
import io
import posixpath
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO
import xml.etree.ElementTree as ET
import zipfile

# Shared memory and Zip Bomb safety caps (aligned with Worker 192Mi RAM budget).
MAX_OOXML_UNCOMPRESSED_BYTES = 8 * 1024 * 1024
MAX_OOXML_ENTRIES_READ = 256
MAX_XLSX_COLS_PER_ROW = 256
_STREAM_CHUNK_BYTES = 65536
_TRUNCATE_MARGIN_CHARS = 256

# OOXML XML namespaces
NS_REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS_DOC_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
NS_P = "http://schemas.openxmlformats.org/presentationml/2006/main"
NS_SS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"

# OLE2 Compound Binary File header used by encrypted OOXML and legacy binary Office files.
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"

# Excel built-in date/time numFmtId values (including CJK locale date IDs 27-36, 50-58).
_BUILTIN_DATE_FMT_IDS = frozenset(
    {14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47}
    | set(range(27, 37))
    | set(range(50, 59))
)
_NOTES_SKIP_PLACEHOLDERS = frozenset({"sldNum", "sldImg", "hdr", "ftr", "dt"})
_CELL_COL_RE = re.compile(r"^([A-Za-z]+)")
_NATURAL_NUM_RE = re.compile(r"(\d+)")
_STYLE_STRIP_RE = re.compile(r'"[^"]*"|\[[^\]]*\]|\\.')


class OOXMLSecurityError(OverflowError):
    """Raised when uncompressed size or XML entry count exceeds the safety budget."""


class EncryptedOOXMLError(PermissionError):
    """Raised when an OOXML file is wrapped in an OLE2 encrypted container."""


@dataclass(frozen=True)
class OfficeSectionSpan:
    start: int
    end: int
    slide_number: int | None = None
    sheet_name: str = field(default="", repr=False)


@dataclass
class _ZipBudget:
    max_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES
    max_entries: int = MAX_OOXML_ENTRIES_READ
    used_bytes: int = 0
    used_entries: int = 0

    @property
    def remaining(self) -> int:
        return self.max_bytes - self.used_bytes

    def track_entry(self) -> None:
        self.used_entries += 1
        if self.used_entries > self.max_entries:
            raise OOXMLSecurityError(f"OOXML XML entry count exceeded limit ({self.max_entries})")

    def consume(self, n: int) -> None:
        self.used_bytes += n
        if self.used_bytes > self.max_bytes:
            raise OOXMLSecurityError(
                f"OOXML uncompressed size exceeded limit ({self.max_bytes} bytes)"
            )


class _BudgetedStream:
    """Wrap ZipExtFile so no read() call can decompress past the shared byte budget."""

    def __init__(self, raw: BinaryIO, budget: _ZipBudget) -> None:
        self._raw = raw
        self._budget = budget

    def read(self, size: int = -1) -> bytes:
        rem = self._budget.remaining
        if rem <= 0:
            if self._raw.read(1):
                raise OOXMLSecurityError("OOXML uncompressed size exceeded limit")
            return b""
        limit = rem + 1 if (size is None or size < 0) else min(size, rem + 1)
        chunk = self._raw.read(limit)
        self._budget.consume(len(chunk))
        return chunk


def _open_ooxml_zip(source: bytes | bytearray | memoryview | str | Path) -> zipfile.ZipFile:
    if isinstance(source, (bytes, bytearray, memoryview)):
        raw = bytes(source)
        if raw[:8] == _OLE2_MAGIC:
            raise EncryptedOOXMLError("encrypted_ooxml")
        stream = io.BytesIO(raw)
        if not zipfile.is_zipfile(stream):
            raise zipfile.BadZipFile("invalid_ooxml_zip")
        stream.seek(0)
        return zipfile.ZipFile(stream, "r")

    path = Path(source)
    with path.open("rb") as f:
        head = f.read(8)
    if head == _OLE2_MAGIC:
        raise EncryptedOOXMLError("encrypted_ooxml")
    if not zipfile.is_zipfile(path):
        raise zipfile.BadZipFile("invalid_ooxml_zip")
    return zipfile.ZipFile(path, "r")


def _read_xml_tree(
    zf: zipfile.ZipFile, member: str, budget: _ZipBudget
) -> ET.Element:
    with zf.open(member, "r") as raw:
        budget.track_entry()
        stream = _BudgetedStream(raw, budget)
        chunks: list[bytes] = []
        while True:
            chunk = stream.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            chunks.append(chunk)
    return ET.fromstring(b"".join(chunks))


def _resolve_ooxml_target(base_dir: str, target: str) -> str | None:
    """Normalize a .rels Target into a safe zip-internal POSIX path (blocking traversal)."""
    if not target:
        return None
    posix_target = target.replace("\\", "/")
    normalized = (
        posixpath.normpath(posix_target.lstrip("/"))
        if posix_target.startswith("/")
        else posixpath.normpath(posixpath.join(base_dir, posix_target))
    )
    if normalized.startswith("..") or normalized == "." or normalized.startswith("/"):
        return None
    return normalized


def _read_rels(
    zf: zipfile.ZipFile,
    names: set[str],
    rels_path: str,
    base_dir: str,
    budget: _ZipBudget,
) -> dict[str, tuple[str, str]]:
    """Return {rId: (rel_type, resolved_zip_path)} for internal relationships."""
    if rels_path not in names:
        return {}
    root = _read_xml_tree(zf, rels_path, budget)
    result: dict[str, tuple[str, str]] = {}
    for rel in root.findall(f"{{{NS_REL}}}Relationship"):
        if rel.attrib.get("TargetMode") == "External":
            continue
        rid = rel.attrib.get("Id", "")
        rel_type = rel.attrib.get("Type", "")
        target = _resolve_ooxml_target(base_dir, rel.attrib.get("Target", ""))
        if rid and target:
            result[rid] = (rel_type, target)
    return result


def _natural_sort_key(path: str) -> list[int | str]:
    return [int(part) if part.isdigit() else part for part in _NATURAL_NUM_RE.split(path)]


# =====================================================================
# DOCX
# =====================================================================

def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _extract_docx_paragraph(p_elem: ET.Element) -> str:
    """Extract text from a WordprocessingML <w:p> without descending into nested <w:p>."""
    parts: list[str] = []

    def walk(node: ET.Element) -> None:
        for child in node:
            tag = _local_tag(child.tag)
            if tag == "p":
                continue
            if tag == "t" and child.text:
                parts.append(child.text)
            elif tag == "tab":
                parts.append("\t")
            elif tag in ("br", "cr"):
                parts.append("\n")
            else:
                walk(child)

    walk(p_elem)
    return "".join(parts).strip()


def _iter_docx_row_cells(node: ET.Element):
    """Yield direct <w:tc> cells of a <w:tr> (including <w:sdt> wrappers, excluding nested tables)."""
    for child in node:
        local = _local_tag(child.tag)
        if local == "tc":
            yield child
        elif local in ("sdt", "sdtContent"):
            yield from _iter_docx_row_cells(child)


def _extract_docx_cell_text(tc_elem: ET.Element) -> str:
    """Collapse all paragraphs inside a table cell onto one Markdown-safe line."""
    parts: list[str] = []
    for elem in tc_elem.iter():
        if _local_tag(elem.tag) == "p":
            para = _extract_docx_paragraph(elem)
            if para:
                parts.append(para)
    joined = " ".join(parts).replace("\r\n", " ").replace("\n", " ").replace("\t", " ")
    return " ".join(joined.split()).replace("|", "\\|")


def extract_docx_text(
    source: bytes | bytearray | memoryview | str | Path,
    *,
    max_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES,
    max_entries: int = MAX_OOXML_ENTRIES_READ,
    max_chars: int | None = None,
) -> tuple[str, bool]:
    """Stream-extract <w:body> paragraphs and <w:tbl> Markdown rows in document order."""
    budget = _ZipBudget(max_bytes=max_bytes, max_entries=max_entries)
    char_limit = (max_chars + _TRUNCATE_MARGIN_CHARS) if max_chars is not None else None
    blocks: list[str] = []
    current_tbl_rows: list[str] = []
    body_elem: ET.Element | None = None
    top_tbl: ET.Element | None = None
    tbl_depth = 0
    total_chars = 0
    truncated = False

    with _open_ooxml_zip(source) as zf:
        with zf.open("word/document.xml", "r") as raw:
            budget.track_entry()
            stream = _BudgetedStream(raw, budget)
            for event, elem in ET.iterparse(stream, events=("start", "end")):
                local = _local_tag(elem.tag)
                if event == "start":
                    if local == "body" and body_elem is None:
                        body_elem = elem
                    elif body_elem is not None and local == "tbl":
                        tbl_depth += 1
                        if tbl_depth == 1:
                            top_tbl = elem
                            current_tbl_rows = []
                    continue

                if body_elem is None:
                    continue

                if local == "body" and elem is body_elem:
                    body_elem = None
                    elem.clear()
                elif local == "p" and tbl_depth == 0:
                    line = _extract_docx_paragraph(elem)
                    elem.clear()
                    try:
                        body_elem.remove(elem)
                    except ValueError:
                        pass
                    if line:
                        blocks.append(line)
                        total_chars += len(line) + 2
                        if char_limit is not None and total_chars > char_limit:
                            truncated = True
                            break
                elif local == "tr" and tbl_depth == 1:
                    cells: list[str] = []
                    for col_idx, tc in enumerate(_iter_docx_row_cells(elem)):
                        if col_idx >= MAX_XLSX_COLS_PER_ROW:
                            break
                        cells.append(_extract_docx_cell_text(tc))
                    elem.clear()
                    if top_tbl is not None:
                        try:
                            top_tbl.remove(elem)
                        except ValueError:
                            pass
                    if any(cells):
                        row_line = "| " + " | ".join(cells) + " |"
                        current_tbl_rows.append(row_line)
                        total_chars += len(row_line) + 1
                        if char_limit is not None and total_chars > char_limit:
                            truncated = True
                            break
                elif local == "tbl" and tbl_depth > 0:
                    if tbl_depth == 1:
                        if current_tbl_rows:
                            blocks.append("\n".join(current_tbl_rows))
                            total_chars += 2
                            current_tbl_rows = []
                        top_tbl = None
                        elem.clear()
                        try:
                            body_elem.remove(elem)
                        except ValueError:
                            pass
                    tbl_depth -= 1
                elif local == "sdt" and tbl_depth == 0:
                    elem.clear()
                    try:
                        body_elem.remove(elem)
                    except ValueError:
                        pass

    if current_tbl_rows:
        blocks.append("\n".join(current_tbl_rows))

    return "\n\n".join(blocks), truncated


# =====================================================================
# PPTX
# =====================================================================

def _extract_drawingml_paragraphs(container: ET.Element) -> list[str]:
    """Extract DrawingML paragraphs while preserving soft line breaks and tabs."""
    lines: list[str] = []
    for p in container.findall(f".//{{{NS_A}}}p"):
        parts: list[str] = []
        for elem in p.iter():
            tag = elem.tag
            if tag == f"{{{NS_A}}}t" and elem.text:
                parts.append(elem.text)
            elif tag == f"{{{NS_A}}}br":
                parts.append("\n")
            elif tag == f"{{{NS_A}}}tab":
                parts.append("\t")
        text = "".join(parts).strip()
        if text:
            lines.append(text)
    return lines


def _extract_pptx_shape_tree(node: ET.Element, out: list[str]) -> None:
    """Recursively traverse spTree / grpSp, handling shapes, tables, and AlternateContent."""
    for child in node:
        tag = child.tag
        if tag == f"{{{NS_P}}}sp":
            out.extend(_extract_drawingml_paragraphs(child))
        elif tag == f"{{{NS_P}}}grpSp":
            _extract_pptx_shape_tree(child, out)
        elif tag == f"{{{NS_P}}}graphicFrame":
            tbl = child.find(f".//{{{NS_A}}}tbl")
            if tbl is not None:
                for tr in tbl.findall(f"{{{NS_A}}}tr"):
                    cells: list[str] = []
                    for tc in tr.findall(f"{{{NS_A}}}tc"):
                        cell_text = " ".join(_extract_drawingml_paragraphs(tc))
                        cells.append(cell_text.replace("\t", " ").replace("\n", " "))
                    if any(cells):
                        out.append("\t".join(cells))
            else:
                out.extend(_extract_drawingml_paragraphs(child))
        elif tag == f"{{{NS_MC}}}AlternateContent":
            branch = child.find(f"{{{NS_MC}}}Choice")
            if branch is None:
                branch = child.find(f"{{{NS_MC}}}Fallback")
            if branch is not None:
                _extract_pptx_shape_tree(branch, out)


def _extract_pptx_notes_lines(notes_root: ET.Element) -> list[str]:
    """Extract speaker notes while skipping slide-number/thumbnail placeholder shapes."""
    sp_tree = notes_root.find(f".//{{{NS_P}}}cSld/{{{NS_P}}}spTree")
    if sp_tree is None:
        lines = _extract_drawingml_paragraphs(notes_root)
    else:
        lines = []
        for sp in sp_tree.findall(f".//{{{NS_P}}}sp"):
            ph = sp.find(f"./{{{NS_P}}}nvSpPr/{{{NS_P}}}nvPr/{{{NS_P}}}ph")
            if ph is not None and ph.attrib.get("type") in _NOTES_SKIP_PLACEHOLDERS:
                continue
            lines.extend(_extract_drawingml_paragraphs(sp))
    if lines and lines[-1].isdigit() and len(lines) > 1:
        lines.pop()
    return lines


def _resolve_pptx_slide_paths(
    zf: zipfile.ZipFile, names: set[str], budget: _ZipBudget
) -> list[str]:
    ordered: list[str] = []
    seen: set[str] = set()

    if "ppt/presentation.xml" in names:
        rels = _read_rels(zf, names, "ppt/_rels/presentation.xml.rels", "ppt", budget)
        pres_root = _read_xml_tree(zf, "ppt/presentation.xml", budget)
        for sld_id in pres_root.findall(f".//{{{NS_P}}}sldId"):
            rid = sld_id.attrib.get(f"{{{NS_DOC_REL}}}id", "")
            if rid in rels:
                _, target = rels[rid]
                if target in names and target not in seen:
                    seen.add(target)
                    ordered.append(target)

    if ordered:
        return ordered

    fallback = [
        name for name in names
        if re.fullmatch(r"ppt/slides/slide\d+\.xml", name)
    ]
    return sorted(fallback, key=_natural_sort_key)


def extract_pptx_text(
    source: bytes | bytearray | memoryview | str | Path,
    *,
    max_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES,
    max_entries: int = MAX_OOXML_ENTRIES_READ,
    include_notes: bool = True,
    max_chars: int | None = None,
    section_spans: list[OfficeSectionSpan] | None = None,
) -> tuple[str, bool]:
    """Extract slides in presentation order (shapes, tables, optional notes) under shared budget."""
    budget = _ZipBudget(max_bytes=max_bytes, max_entries=max_entries)
    char_limit = (max_chars + _TRUNCATE_MARGIN_CHARS) if max_chars is not None else None
    sections: list[str] = []
    total_chars = 0
    truncated = False

    with _open_ooxml_zip(source) as zf:
        names = set(zf.namelist())
        slide_paths = _resolve_pptx_slide_paths(zf, names, budget)

        for idx, slide_path in enumerate(slide_paths, start=1):
            slide_root = _read_xml_tree(zf, slide_path, budget)
            lines: list[str] = []
            sp_tree = slide_root.find(f".//{{{NS_P}}}cSld/{{{NS_P}}}spTree")
            if sp_tree is not None:
                _extract_pptx_shape_tree(sp_tree, lines)
            else:
                lines.extend(_extract_drawingml_paragraphs(slide_root))

            if include_notes:
                slide_dir, slide_file = posixpath.split(slide_path)
                rels_path = posixpath.join(slide_dir, "_rels", f"{slide_file}.rels")
                slide_rels = _read_rels(zf, names, rels_path, slide_dir, budget)
                for rel_type, target in slide_rels.values():
                    if rel_type.endswith("/notesSlide") and target in names:
                        notes_root = _read_xml_tree(zf, target, budget)
                        note_lines = _extract_pptx_notes_lines(notes_root)
                        if note_lines:
                            lines.append("[备注] " + " ".join(note_lines))
                        break

            if lines:
                heading = f"## Slide {idx}\n"
                section = heading + "\n".join(lines)
                if section_spans is not None:
                    section_spans.append(OfficeSectionSpan(
                        total_chars + len(heading), total_chars + len(section), slide_number=idx,
                    ))
                sections.append(section)
                total_chars += len(section) + 2
                if char_limit is not None and total_chars > char_limit:
                    if idx < len(slide_paths):
                        truncated = True
                    break

    return "\n\n".join(sections), truncated


# =====================================================================
# XLSX
# =====================================================================

def _extract_ss_text(elem: ET.Element) -> str:
    """Extract text from <si> or <is>, explicitly skipping <rPh> CJK ruby annotations."""
    parts: list[str] = []
    for child in elem:
        if child.tag == f"{{{NS_SS}}}t" and child.text:
            parts.append(child.text)
        elif child.tag == f"{{{NS_SS}}}r":
            t = child.find(f"{{{NS_SS}}}t")
            if t is not None and t.text:
                parts.append(t.text)
    return "".join(parts)


def _load_shared_strings(
    zf: zipfile.ZipFile, names: set[str], budget: _ZipBudget
) -> list[str]:
    if "xl/sharedStrings.xml" not in names:
        return []
    strings: list[str] = []
    sst: ET.Element | None = None
    with zf.open("xl/sharedStrings.xml", "r") as raw:
        budget.track_entry()
        stream = _BudgetedStream(raw, budget)
        for event, elem in ET.iterparse(stream, events=("start", "end")):
            if event == "start" and elem.tag == f"{{{NS_SS}}}sst":
                sst = elem
            elif event == "end" and elem.tag == f"{{{NS_SS}}}si":
                strings.append(_extract_ss_text(elem))
                elem.clear()
                if sst is not None:
                    try:
                        sst.remove(elem)
                    except ValueError:
                        pass
    return strings


def _is_date_format_code(code: str) -> bool:
    cleaned = _STYLE_STRIP_RE.sub("", code).lower()
    if not cleaned:
        return False
    return any(ch in cleaned for ch in ("y", "d", "h", "s", "m")) and "#" not in cleaned


def _load_date_style_indices(
    zf: zipfile.ZipFile, names: set[str], budget: _ZipBudget
) -> set[int]:
    """Parse xl/styles.xml and return cellXfs indices that represent date/time formats."""
    if "xl/styles.xml" not in names:
        return set()
    root = _read_xml_tree(zf, "xl/styles.xml", budget)

    custom_date_ids: set[int] = set()
    num_fmts = root.find(f"{{{NS_SS}}}numFmts")
    if num_fmts is not None:
        for nf in num_fmts.findall(f"{{{NS_SS}}}numFmt"):
            try:
                fmt_id = int(nf.attrib.get("numFmtId", "-1"))
            except ValueError:
                continue
            if _is_date_format_code(nf.attrib.get("formatCode", "")):
                custom_date_ids.add(fmt_id)

    date_fmt_ids = _BUILTIN_DATE_FMT_IDS | custom_date_ids
    date_xf_indices: set[int] = set()

    cell_xfs = root.find(f"{{{NS_SS}}}cellXfs")
    if cell_xfs is not None:
        for idx, xf in enumerate(cell_xfs.findall(f"{{{NS_SS}}}xf")):
            try:
                fmt_id = int(xf.attrib.get("numFmtId", "0"))
            except ValueError:
                continue
            if fmt_id in date_fmt_ids:
                date_xf_indices.add(idx)

    return date_xf_indices


def _format_excel_serial(raw_val: str, date1904: bool) -> str:
    try:
        serial = float(raw_val)
    except ValueError:
        return raw_val
    if serial < 0 or serial > 2958465:
        return raw_val

    base = dt.datetime(1904, 1, 1) if date1904 else dt.datetime(1899, 12, 30)
    if not date1904 and 1 <= serial < 60:
        serial += 1

    days = int(serial)
    frac = serial - days
    seconds = round(frac * 86400)
    if days == 0 and frac > 0:
        t = dt.datetime(2000, 1, 1) + dt.timedelta(seconds=seconds)
        return t.strftime("%H:%M:%S")
    val_dt = base + dt.timedelta(days=days, seconds=seconds)
    if seconds == 0:
        return val_dt.strftime("%Y-%m-%d")
    return val_dt.strftime("%Y-%m-%d %H:%M:%S")


def _col_ref_to_index(cell_ref: str) -> int | None:
    match = _CELL_COL_RE.match(cell_ref)
    if not match:
        return None
    idx = 0
    for ch in match.group(1).upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _resolve_xlsx_sheets(
    zf: zipfile.ZipFile, names: set[str], budget: _ZipBudget
) -> tuple[list[tuple[str, str]], bool]:
    """Return ([(sheet_name, zip_path), ...], date1904)."""
    sheets: list[tuple[str, str]] = []
    seen_targets: set[str] = set()
    date1904 = False

    if "xl/workbook.xml" in names:
        rels = _read_rels(zf, names, "xl/_rels/workbook.xml.rels", "xl", budget)
        wb_root = _read_xml_tree(zf, "xl/workbook.xml", budget)

        wb_pr = wb_root.find(f"{{{NS_SS}}}workbookPr")
        if wb_pr is not None and wb_pr.attrib.get("date1904") in ("1", "true", "True"):
            date1904 = True

        for sheet in wb_root.findall(f".//{{{NS_SS}}}sheets/{{{NS_SS}}}sheet"):
            name = sheet.attrib.get("name", "Sheet")
            rid = sheet.attrib.get(f"{{{NS_DOC_REL}}}id", "")
            if rid in rels:
                rel_type, target = rels[rid]
                if rel_type and not rel_type.endswith("/worksheet"):
                    continue
                if target in names and target not in seen_targets:
                    seen_targets.add(target)
                    sheets.append((name, target))

    if sheets:
        return sheets, date1904

    fallback = sorted(
        (name for name in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", name)),
        key=_natural_sort_key,
    )
    return [(Path(path).stem, path) for path in fallback], date1904


def _parse_xlsx_sheet_rows(
    zf: zipfile.ZipFile,
    sheet_path: str,
    shared_strings: list[str],
    date_styles: set[int],
    date1904: bool,
    budget: _ZipBudget,
    *,
    char_limit: int | None = None,
) -> tuple[list[str], bool]:
    rows_out: list[str] = []
    total_chars = 0
    truncated = False
    sheet_data: ET.Element | None = None

    with zf.open(sheet_path, "r") as raw:
        budget.track_entry()
        stream = _BudgetedStream(raw, budget)
        for event, elem in ET.iterparse(stream, events=("start", "end")):
            if event == "start" and elem.tag == f"{{{NS_SS}}}sheetData":
                sheet_data = elem
            elif event == "end" and elem.tag == f"{{{NS_SS}}}row":
                cells: list[str] = []
                next_col = 0

                for c in elem.findall(f"{{{NS_SS}}}c"):
                    col_idx = _col_ref_to_index(c.attrib.get("r", ""))
                    if col_idx is None:
                        col_idx = next_col
                    if col_idx >= MAX_XLSX_COLS_PER_ROW:
                        continue
                    next_col = col_idx + 1

                    c_type = c.attrib.get("t", "")
                    val = ""
                    if c_type == "inlineStr":
                        is_elem = c.find(f"{{{NS_SS}}}is")
                        if is_elem is not None:
                            val = _extract_ss_text(is_elem)
                    else:
                        v_elem = c.find(f"{{{NS_SS}}}v")
                        raw_v = v_elem.text if (v_elem is not None and v_elem.text is not None) else ""
                        if c_type == "s":
                            try:
                                val = shared_strings[int(raw_v)]
                            except (ValueError, IndexError):
                                val = raw_v
                        elif c_type == "b":
                            val = "TRUE" if raw_v == "1" else "FALSE"
                        elif c_type in ("str", "e", "d"):
                            val = raw_v
                        else:
                            style_raw = c.attrib.get("s")
                            if raw_v and style_raw is not None and style_raw.isdigit():
                                if int(style_raw) in date_styles:
                                    val = _format_excel_serial(raw_v, date1904)
                                else:
                                    val = raw_v
                            else:
                                val = raw_v

                    val = val.replace("\r\n", " ").replace("\n", " ").replace("\t", " ").strip()
                    if col_idx >= len(cells):
                        cells.extend([""] * (col_idx - len(cells) + 1))
                    cells[col_idx] = val

                while cells and not cells[-1]:
                    cells.pop()
                if any(cells):
                    row_line = "\t".join(cells)
                    rows_out.append(row_line)
                    total_chars += len(row_line) + 1

                elem.clear()
                if sheet_data is not None:
                    try:
                        sheet_data.remove(elem)
                    except ValueError:
                        pass

                if char_limit is not None and total_chars > char_limit:
                    truncated = True
                    break

    return rows_out, truncated


def extract_xlsx_text(
    source: bytes | bytearray | memoryview | str | Path,
    *,
    max_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES,
    max_entries: int = MAX_OOXML_ENTRIES_READ,
    max_chars: int | None = None,
    section_spans: list[OfficeSectionSpan] | None = None,
) -> tuple[str, bool]:
    """Stream-extract sheets and tab-delimited rows from a .xlsx archive under shared budget."""
    budget = _ZipBudget(max_bytes=max_bytes, max_entries=max_entries)
    char_limit = (max_chars + _TRUNCATE_MARGIN_CHARS) if max_chars is not None else None
    sections: list[str] = []
    total_chars = 0
    truncated = False

    with _open_ooxml_zip(source) as zf:
        names = set(zf.namelist())
        sheets, date1904 = _resolve_xlsx_sheets(zf, names, budget)
        shared_strings = _load_shared_strings(zf, names, budget)
        date_styles = _load_date_style_indices(zf, names, budget)

        for idx, (sheet_name, sheet_path) in enumerate(sheets, start=1):
            remaining_chars = (char_limit - total_chars) if char_limit is not None else None
            rows, sheet_truncated = _parse_xlsx_sheet_rows(
                zf,
                sheet_path,
                shared_strings,
                date_styles,
                date1904,
                budget,
                char_limit=remaining_chars,
            )
            if rows:
                heading = f"## Sheet: {sheet_name}\n"
                section = heading + "\n".join(rows)
                if section_spans is not None:
                    section_spans.append(OfficeSectionSpan(
                        total_chars + len(heading), total_chars + len(section), sheet_name=sheet_name,
                    ))
                sections.append(section)
                total_chars += len(section) + 2
            if sheet_truncated or (char_limit is not None and total_chars > char_limit):
                if sheet_truncated or idx < len(sheets):
                    truncated = True
                break

    return "\n\n".join(sections), truncated


def extract_office_text(
    source: bytes | bytearray | memoryview | str | Path,
    *,
    extension: str | None = None,
    max_bytes: int = MAX_OOXML_UNCOMPRESSED_BYTES,
    max_entries: int = MAX_OOXML_ENTRIES_READ,
    max_chars: int | None = None,
    include_notes: bool = True,
) -> tuple[str, bool]:
    """Dispatch local path or in-memory bytes for .docx / .pptx / .xlsx extraction."""
    if extension is not None:
        ext = extension.strip().lower().lstrip(".")
    elif isinstance(source, (str, Path)):
        ext = Path(source).suffix.lower().lstrip(".")
    else:
        raise ValueError("unsupported_type")

    if ext == "docx":
        return extract_docx_text(source, max_bytes=max_bytes, max_entries=max_entries, max_chars=max_chars)
    if ext == "pptx":
        return extract_pptx_text(
            source,
            max_bytes=max_bytes,
            max_entries=max_entries,
            include_notes=include_notes,
            max_chars=max_chars,
        )
    if ext == "xlsx":
        return extract_xlsx_text(source, max_bytes=max_bytes, max_entries=max_entries, max_chars=max_chars)
    raise ValueError("unsupported_type")
