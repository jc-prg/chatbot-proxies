"""read_document: text of PDF, Word, PowerPoint and OpenDocument files as Markdown.

Only the structure that helps a model read the document is kept (headings, lists, tables, slides, sheets, notes);
layout, images and inline formatting are dropped. The file is located through paths.Resolver like every other file
tool. Extractors are generators of Markdown blocks so that a large document is only converted as far as the
requested window needs.
"""

from __future__ import annotations

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Iterator

from .keys import KeyContext
from .paths import Denied, Invalid, Resolver, ToolError
from .tools_fs import Result, _file

FORMATS = {".pdf": "pdf", ".docx": "docx", ".pptx": "pptx", ".odt": "odt", ".odp": "odp", ".ods": "ods"}
LEGACY = {".doc": "Word 97-2003 (.doc)", ".ppt": "PowerPoint 97-2003 (.ppt)", ".xls": "Excel (.xls)",
          ".rtf": "RTF", ".xlsx": "Excel (.xlsx)"}
MAX_DOCUMENT_BYTES = 50_000_000  # largest document file that is opened
MAX_UNPACKED = 300_000_000     # sum of the uncompressed sizes of a zip based document (zip bomb guard)
MAX_XML = 100_000_000          # largest XML part read
_CID = re.compile(r"\(cid:\d+\)")   # pdfminer's marker for glyphs without a Unicode mapping
MAX_REPEAT = 256               # cap for repeated spreadsheet columns / rows


# ---------------------------------------------------------------------------- shared helpers

def _cell(text: str) -> str:
    return re.sub(r"\s*\n\s*", "<br>", text.strip()).replace("|", "\\|")


def table_md(rows: list[list[str]]) -> str:
    """Pipe table; the first row is the header."""
    width = max((len(r) for r in rows), default=0)
    if not width:
        return ""
    rows = [[_cell(c) for c in r] + [""] * (width - len(r)) for r in rows]
    lines = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * width]
    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(lines)


def _heading(level: int, text: str) -> str:
    return "#" * max(1, min(level, 6)) + " " + text


# ---------------------------------------------------------------------------- PDF

def _pdf(path: Path) -> Iterator[str]:
    from io import StringIO

    from pdfminer.layout import LAParams
    from pdfminer.pdfdocument import PDFDocument, PDFPasswordIncorrect, PDFTextExtractionNotAllowed
    from pdfminer.pdfinterp import PDFPageInterpreter, PDFResourceManager
    from pdfminer.pdfpage import PDFPage
    from pdfminer.pdfparser import PDFParser
    from pdfminer.converter import TextConverter

    with open(path, "rb") as f:
        try:
            doc = PDFDocument(PDFParser(f))
        except PDFPasswordIncorrect:
            raise ToolError("the PDF is password protected")
        rsrc = PDFResourceManager()
        try:
            for i, page in enumerate(PDFPage.create_pages(doc), 1):
                out = StringIO()
                dev = TextConverter(rsrc, out, laparams=LAParams())
                try:
                    PDFPageInterpreter(rsrc, dev).process_page(page)
                    text = _CID.sub("\ufffd", out.getvalue()).strip()
                except Exception:  # noqa: BLE001
                    yield f"## Page {i}\n\n_(text of this page could not be extracted)_"
                    continue
                finally:
                    dev.close()
                yield f"## Page {i}\n\n{text}" if text else f"## Page {i}\n\n_(no text on this page)_"
        except PDFTextExtractionNotAllowed:
            raise ToolError("the PDF does not allow text extraction")


# ---------------------------------------------------------------------------- zip based documents

def _zip_check(path: Path) -> None:
    try:
        with zipfile.ZipFile(path) as z:
            if sum(i.file_size for i in z.infolist()) > MAX_UNPACKED:
                raise Invalid("the document is too large when unpacked")
    except zipfile.BadZipFile:
        raise ToolError("the file is damaged or not a valid document of this type")


# ---------------------------------------------------------------------------- DOCX

def _docx(path: Path) -> Iterator[str]:
    from docx import Document
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    _zip_check(path)
    doc = Document(str(path))
    for child in doc.element.body.iterchildren():
        name = child.tag.rsplit("}", 1)[-1]
        if name == "p":
            p = Paragraph(child, doc)
            text = p.text.strip()
            if not text:
                continue
            style = (p.style.name or "") if p.style is not None else ""
            m = re.match(r"Heading (\d)", style)
            if m:
                yield _heading(int(m.group(1)), text)
            elif style == "Title":
                yield _heading(1, text)
            elif style == "Subtitle":
                yield _heading(2, text)
            else:
                num = child.pPr.numPr if child.pPr is not None else None
                if style.startswith("List") or num is not None:
                    level = int(num.ilvl.val) if num is not None and num.ilvl is not None else 0
                    marker = "1." if style.startswith("List Number") else "-"
                    yield "  " * level + f"{marker} {text}"
                else:
                    yield text
        elif name == "tbl":
            rows = []
            for row in Table(child, doc).rows:
                cells, last = [], None
                for c in row.cells:
                    if last is not None and c._tc is last:      # merged cell: show its text once
                        cells.append("")
                    else:
                        cells.append(c.text)
                    last = c._tc
                rows.append(cells)
            yield table_md(rows)


# ---------------------------------------------------------------------------- PPTX

def _pptx_shapes(shapes, title_id) -> Iterator[str]:
    for sh in shapes:
        if getattr(sh, "shape_id", None) == title_id and title_id is not None:
            continue
        if sh.shape_type == 6:                                    # group
            yield from _pptx_shapes(sh.shapes, title_id)
        elif getattr(sh, "has_table", False) and sh.has_table:
            yield table_md([[c.text for c in r.cells] for r in sh.table.rows])
        elif getattr(sh, "has_text_frame", False) and sh.has_text_frame:
            lines = []
            for para in sh.text_frame.paragraphs:
                text = "".join(r.text for r in para.runs).strip() or para.text.strip()
                if not text:
                    continue
                lines.append("  " * para.level + "- " + text if (sh.is_placeholder or para.level) else text)
            if lines:
                yield "\n".join(lines)


def _pptx(path: Path) -> Iterator[str]:
    from pptx import Presentation

    _zip_check(path)
    prs = Presentation(str(path))
    for i, slide in enumerate(prs.slides, 1):
        title = slide.shapes.title
        ttext = title.text_frame.text.strip().replace("\n", " ") if title is not None and title.has_text_frame else ""
        out = [f"## Slide {i}" + (f": {ttext}" if ttext else "")]
        out += _pptx_shapes(slide.shapes, title.shape_id if title is not None else None)
        if slide.has_notes_slide:
            notes = slide.notes_slide.notes_text_frame
            if notes is not None and notes.text.strip():
                out.append("Notes:\n" + "\n".join("> " + ln for ln in notes.text.strip().splitlines()))
        yield "\n\n".join(out)


# ---------------------------------------------------------------------------- OpenDocument (odt, odp, ods)

_NS = {"text": "urn:oasis:names:tc:opendocument:xmlns:text:1.0",
       "table": "urn:oasis:names:tc:opendocument:xmlns:table:1.0",
       "office": "urn:oasis:names:tc:opendocument:xmlns:office:1.0",
       "draw": "urn:oasis:names:tc:opendocument:xmlns:drawing:1.0",
       "pres": "urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"}


def _q(prefix: str, name: str) -> str:
    return "{%s}%s" % (_NS[prefix], name)


def _odf_root(path: Path) -> ET.Element:
    _zip_check(path)
    with zipfile.ZipFile(path) as z:
        try:
            with z.open("content.xml") as f:
                data = f.read(MAX_XML + 1)
        except KeyError:
            raise ToolError("the file is not a valid OpenDocument file")
    if len(data) > MAX_XML:
        raise Invalid("the document content is too large")
    try:
        return ET.fromstring(data)
    except ET.ParseError:
        raise ToolError("the document content is damaged")


def _otext(el: ET.Element) -> str:
    """Text of a paragraph-like element (spaces, tabs, line breaks, spans and links resolved)."""
    parts = [el.text or ""]
    for c in el:
        if c.tag == _q("text", "s"):
            parts.append(" " * int(c.get(_q("text", "c"), "1")))
        elif c.tag == _q("text", "tab"):
            parts.append("\t")
        elif c.tag == _q("text", "line-break"):
            parts.append("\n")
        elif c.tag in (_q("text", "note"), _q("office", "annotation")):
            pass
        else:
            parts.append(_otext(c))
        parts.append(c.tail or "")
    return "".join(parts)


def _ocell(cell: ET.Element) -> str:
    text = "\n".join(t for t in (_otext(p).strip() for p in cell.iter(_q("text", "p"))) if t)
    return text or cell.get(_q("office", "value"), "") or cell.get(_q("office", "date-value"), "")


def _orows(table: ET.Element, spreadsheet: bool) -> list[list[str]]:
    rows: list[list[str]] = []
    for row in table.iter(_q("table", "table-row")):
        cells: list[str] = []
        for c in row:
            if c.tag not in (_q("table", "table-cell"), _q("table", "covered-table-cell")):
                continue
            rep = min(int(c.get(_q("table", "number-columns-repeated"), "1")), MAX_REPEAT if spreadsheet else 1)
            cells += [_ocell(c) if c.tag == _q("table", "table-cell") else ""] * rep
        while cells and not cells[-1]:
            cells.pop()
        if not cells and spreadsheet:
            continue
        rep = min(int(row.get(_q("table", "number-rows-repeated"), "1")), MAX_REPEAT if spreadsheet else 1)
        rows += [cells] * rep if cells else [[]]
    return rows


def _olist(el: ET.Element, depth: int) -> Iterator[str]:
    for item in el.findall(_q("text", "list-item")):
        for c in item:
            if c.tag in (_q("text", "p"), _q("text", "h")):
                text = _otext(c).strip()
                if text:
                    yield "  " * depth + "- " + text
            elif c.tag == _q("text", "list"):
                yield from _olist(c, depth + 1)


def _owalk(el: ET.Element, skip: tuple = ()) -> Iterator[str]:
    for c in el:
        if c in skip or c.tag == _q("pres", "notes"):
            continue
        if c.tag == _q("text", "h"):
            text = _otext(c).strip()
            if text:
                yield _heading(int(c.get(_q("text", "outline-level"), "1")), text)
        elif c.tag == _q("text", "p"):
            text = _otext(c).strip()
            if text:
                yield text
        elif c.tag == _q("text", "list"):
            yield "\n".join(_olist(c, 0))
        elif c.tag == _q("table", "table"):
            yield table_md(_orows(c, False))
        else:                                       # sections, frames, text boxes, groups, ...
            yield from _owalk(c, skip)


def _odt(path: Path) -> Iterator[str]:
    body = _odf_root(path).find(f"{_q('office', 'body')}/{_q('office', 'text')}")
    if body is not None:
        yield from _owalk(body)


def _odp(path: Path) -> Iterator[str]:
    body = _odf_root(path).find(f"{_q('office', 'body')}/{_q('office', 'presentation')}")
    if body is None:
        return
    for i, page in enumerate(body.findall(_q("draw", "page")), 1):
        title = next((f for f in page.iter(_q("draw", "frame")) if f.get(_q("pres", "class")) == "title"), None)
        ttext = " ".join(_otext(p).strip() for p in title.iter(_q("text", "p"))).strip() if title is not None else ""
        out = [f"## Slide {i}" + (f": {ttext}" if ttext else "")]
        out += _owalk(page, skip=(title,) if title is not None else ())
        notes = page.find(_q("pres", "notes"))
        if notes is not None:
            nt = "\n".join(t for t in _owalk(notes) if t.strip())
            if nt:
                out.append("Notes:\n" + "\n".join("> " + ln for ln in nt.splitlines()))
        yield "\n\n".join(out)


def _ods(path: Path) -> Iterator[str]:
    body = _odf_root(path).find(f"{_q('office', 'body')}/{_q('office', 'spreadsheet')}")
    if body is None:
        return
    for sheet in body.findall(_q("table", "table")):
        rows = _orows(sheet, True)
        yield f"## Sheet: {sheet.get(_q('table', 'name'), '')}\n\n" + (table_md(rows) if rows else "_(empty)_")


EXTRACTORS = {"pdf": _pdf, "docx": _docx, "pptx": _pptx, "odt": _odt, "odp": _odp, "ods": _ods}


# ---------------------------------------------------------------------------- tool

def read_document(kc: KeyContext, res: Resolver, path: str, offset: int = 0, max_chars: int | None = None) -> Result:
    p = _file(res, path)
    if offset < 0:
        raise Invalid("offset must be >= 0")
    ext = p.suffix.lower()
    fmt = FORMATS.get(ext)
    if fmt is None:
        if ext in LEGACY:
            raise Invalid(f"{LEGACY[ext]} is not supported; save the file as "
                          f"{'PDF, .docx or .odt' if ext in ('.doc', '.rtf') else 'PDF, .pptx or .odp' if ext == '.ppt' else '.ods'}")
        raise Invalid("unsupported file type; supported: " + ", ".join(sorted(FORMATS)))
    size = p.stat().st_size
    if size > MAX_DOCUMENT_BYTES:
        raise Denied(f"the file is larger than the limit of {MAX_DOCUMENT_BYTES} bytes")
    cap = kc.limit("max_read_bytes")
    want = min(max_chars or cap, cap)
    # stop converting once the requested window is complete (+1 character to detect "more follows")
    stop = offset + want + 1
    parts: list[str] = []
    total = 0
    try:
        for block in EXTRACTORS[fmt](p):
            if not block:
                continue
            total += len(block) + (2 if parts else 0)
            parts.append(block)
            if total >= stop:
                break
    except ToolError:
        raise
    except Exception as e:  # noqa: BLE001 - damaged or hostile files can fail in many ways inside the parsers
        raise ToolError(f"could not read the {fmt} document ({type(e).__name__})")
    text = "\n\n".join(parts)
    window = text[offset:offset + want]
    # the byte limit is what the server promises; characters can be several bytes
    raw = window.encode("utf-8")
    if len(raw) > cap:
        window = raw[:cap].decode("utf-8", errors="ignore")
    truncated = offset + len(window) < len(text)
    out = {"path": res.rel(p), "format": fmt, "size": size, "offset": offset, "length": len(window),
           "truncated": truncated}
    if truncated:
        out["next_offset"] = offset + len(window)
    if "\ufffd" in window:
        out["note"] = "some characters could not be decoded and are shown as \ufffd (broken font mapping in the file)"
    if not text.strip():
        out["note"] = "no text found; the document may consist of scanned images"
    out["markdown"] = window
    return Result(out, len(window.encode("utf-8")))
