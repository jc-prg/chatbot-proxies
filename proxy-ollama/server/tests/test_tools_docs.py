import zipfile

import pytest

from app import tools_docs as docs
from app.paths import Denied, Invalid, ToolError
from conftest import make_kc, make_resolver

ODF_NS = ('xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
          'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
          'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
          'xmlns:draw="urn:oasis:names:tc:opendocument:xmlns:drawing:1.0" '
          'xmlns:presentation="urn:oasis:names:tc:opendocument:xmlns:presentation:1.0"')


@pytest.fixture
def kc(settings):
    return make_kc(settings, mode="read_write")


@pytest.fixture
def res(settings, kc):
    return make_resolver(settings, kc)


def _odf(path, body_xml):
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.text")
        z.writestr("content.xml", f'<?xml version="1.0"?><office:document-content {ODF_NS}>'
                                  f"<office:body>{body_xml}</office:body></office:document-content>")


def _read(kc, res, path, **kw):
    return docs.read_document(kc, res, path, **kw).data


def test_pdf(kc, res, workspace):
    stream = b"BT /F1 12 Tf 72 700 Td (Hello PDF world) Tj ET"
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    pdf, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(pdf))
        pdf += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(pdf)
    pdf += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    pdf += b"".join(b"%010d 00000 n \n" % o for o in offs)
    pdf += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    (workspace / "a.pdf").write_bytes(pdf)
    out = _read(kc, res, "a.pdf")
    assert out["format"] == "pdf" and "## Page 1" in out["markdown"] and "Hello PDF world" in out["markdown"]


def test_docx(kc, res, workspace):
    from docx import Document
    d = Document()
    d.add_heading("Report", 1)
    d.add_paragraph("Intro text.")
    d.add_paragraph("first", style="List Bullet")
    t = d.add_table(rows=2, cols=2)
    for i, v in enumerate(["A", "B", "1", "2|x"]):
        t.cell(i // 2, i % 2).text = v
    d.save(workspace / "r.docx")
    md = _read(kc, res, "r.docx")["markdown"]
    assert md.startswith("# Report")
    assert "Intro text." in md and "- first" in md
    assert "| A | B |" in md and "| 1 | 2\\|x |" in md


def test_pptx(kc, res, workspace):
    from pptx import Presentation
    prs = Presentation()
    s = prs.slides.add_slide(prs.slide_layouts[1])
    s.shapes.title.text = "Plan"
    s.placeholders[1].text = "point one\npoint two"
    s.notes_slide.notes_text_frame.text = "say hello"
    prs.save(workspace / "p.pptx")
    md = _read(kc, res, "p.pptx")["markdown"]
    assert "## Slide 1: Plan" in md and "- point one" in md and "- point two" in md
    assert "> say hello" in md
    assert md.count("Plan") == 1       # the title is not repeated as body text


def test_odt(kc, res, workspace):
    _odf(workspace / "d.odt",
         '<office:text><text:h text:outline-level="2">Head</text:h>'
         '<text:p>One <text:span>two</text:span><text:s text:c="2"/>three</text:p>'
         '<text:list><text:list-item><text:p>a</text:p><text:list><text:list-item><text:p>b</text:p>'
         '</text:list-item></text:list></text:list-item></text:list>'
         '<table:table><table:table-row><table:table-cell><text:p>H1</text:p></table:table-cell>'
         '<table:table-cell><text:p>H2</text:p></table:table-cell></table:table-row>'
         '<table:table-row><table:table-cell><text:p>x</text:p></table:table-cell>'
         '<table:table-cell><text:p>y</text:p></table:table-cell></table:table-row></table:table>'
         '</office:text>')
    md = _read(kc, res, "d.odt")["markdown"]
    assert "## Head" in md and "One two  three" in md
    assert "- a\n  - b" in md and "| H1 | H2 |" in md and "| x | y |" in md


def test_odp(kc, res, workspace):
    _odf(workspace / "s.odp",
         '<office:presentation><draw:page><draw:frame presentation:class="title"><draw:text-box>'
         '<text:p>Intro</text:p></draw:text-box></draw:frame>'
         '<draw:frame><draw:text-box><text:p>body text</text:p></draw:text-box></draw:frame>'
         '<presentation:notes><draw:frame><draw:text-box><text:p>my note</text:p></draw:text-box></draw:frame>'
         '</presentation:notes></draw:page></office:presentation>')
    md = _read(kc, res, "s.odp")["markdown"]
    assert "## Slide 1: Intro" in md and "body text" in md and "> my note" in md
    assert md.count("my note") == 1


def test_ods(kc, res, workspace):
    _odf(workspace / "t.ods",
         '<office:spreadsheet><table:table table:name="Data"><table:table-row>'
         '<table:table-cell office:value-type="string"><text:p>Name</text:p></table:table-cell>'
         '<table:table-cell office:value-type="float" office:value="5"><text:p>5</text:p></table:table-cell>'
         '<table:table-cell table:number-columns-repeated="1000"/></table:table-row>'
         '<table:table-row table:number-rows-repeated="1000"><table:table-cell table:number-columns-repeated="1024"/>'
         '</table:table-row></table:table></office:spreadsheet>')
    md = _read(kc, res, "t.ods")["markdown"]
    assert md.startswith("## Sheet: Data") and "| Name | 5 |" in md
    assert len(md) < 200               # empty repeated cells and rows are dropped


def test_paging(kc, res, workspace):
    body = "".join(f"<text:p>paragraph number {i:04d}</text:p>" for i in range(200))
    _odf(workspace / "long.odt", f"<office:text>{body}</office:text>")
    first = _read(kc, res, "long.odt")
    assert first["truncated"] and first["length"] <= 1000 and first["next_offset"] == first["length"]
    second = _read(kc, res, "long.odt", offset=first["next_offset"])
    assert second["markdown"] and not second["markdown"].startswith(first["markdown"][:30])
    chunks, off = [], 0
    while True:
        o = _read(kc, res, "long.odt", offset=off, max_chars=300)
        chunks.append(o["markdown"])
        if not o["truncated"]:
            break
        off = o["next_offset"]
    assert "paragraph number 0000" in chunks[0] and "paragraph number 0199" in chunks[-1]
    assert "".join(chunks).count("paragraph number") == 200


def test_errors(kc, res, workspace):
    with pytest.raises(Invalid):
        _read(kc, res, "hello.txt")
    (workspace / "old.doc").write_bytes(b"x")
    with pytest.raises(Invalid, match="not supported"):
        _read(kc, res, "old.doc")
    (workspace / "bad.docx").write_bytes(b"not a zip")
    with pytest.raises(ToolError):
        _read(kc, res, "bad.docx")
    (workspace / "bad.pdf").write_bytes(b"not a pdf")
    with pytest.raises(ToolError):
        _read(kc, res, "bad.pdf")
    with pytest.raises(Invalid):
        _read(kc, res, "sub")
    with pytest.raises(Denied):
        _read(kc, res, "../outside.txt")


def test_size_limit(kc, res, workspace, monkeypatch):
    _odf(workspace / "ok.odt", "<office:text><text:p>x</text:p></office:text>")
    monkeypatch.setattr(docs, "MAX_DOCUMENT_BYTES", 100)
    with pytest.raises(Denied):
        _read(kc, res, "ok.odt")
