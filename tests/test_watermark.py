import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from translate_any_book.extraction import Block, Document  # noqa: E402
from translate_any_book.watermark import looks_like_stamp, strip_watermarks  # noqa: E402


def _doc(pages):
    blocks = []
    for i, text in enumerate(pages, 1):
        blocks.append(Block(id=f"c001-b{i:04d}", chapter=1, kind="paragraph", text=text, page=i))
    return Document(title="t", source_path="x.pdf", source_sha256="0", format="pdf", blocks=blocks,
                    warnings=[], chapters=["c"])


def test_portal_stamp_removed_on_every_page_and_reported():
    pages = [f"Real content of page {i}.\nDownloaded from www.example-portal.com on 2024-0{i % 9 + 1}-01" for i in range(1, 7)]
    doc, rep = strip_watermarks(_doc(pages))
    assert all("Downloaded" not in b.text for b in doc.blocks)
    assert all(b.text.startswith("Real content") for b in doc.blocks)
    assert rep["lines_removed"] == 6
    assert any("watermark removed" in w for w in doc.warnings)


def test_bare_url_stamp_block_dropped_but_listed():
    pages = []
    for i in range(1, 6):
        pages += [f"Body text {i} with facts.", "http://library.example.org/"]
    blocks = [Block(id=f"c001-b{n:04d}", chapter=1, kind="paragraph", text=t, page=(n + 1) // 2)
              for n, t in enumerate(pages, 1)]
    doc = Document("t", "x.pdf", "0", "pdf", blocks, [], ["c"])
    out, rep = strip_watermarks(doc)
    assert len(out.blocks) == 5 and len(rep["blocks_dropped"]) == 5


def test_url_inside_real_sentence_is_kept():
    pages = [f"See https://www.who.int/guidelines for page {i} details." for i in range(1, 6)]
    doc, rep = strip_watermarks(_doc(pages))
    assert rep["lines_removed"] == 0
    assert all("who.int" in b.text for b in doc.blocks)


def test_rare_stamp_not_removed_and_switch_off():
    pages = ["Licensed to the reader"] + [f"Content {i}" for i in range(2, 11)]
    _, rep = strip_watermarks(_doc(pages))
    assert rep["lines_removed"] == 0           # appears on 1 page only: could be real content
    pages = [f"text {i}\nLicensed to Jane Clinic" for i in range(1, 6)]
    _, rep = strip_watermarks(_doc(pages), enabled=False)
    assert rep["lines_removed"] == 0


def test_user_pattern_and_indonesian_stamp():
    pages = [f"Isi {i}.\nDiunduh dari perpustakaan-digital.id" for i in range(1, 5)]
    _, rep = strip_watermarks(_doc(pages))
    assert rep["lines_removed"] == 4
    pages = [f"Text {i}.\nCONFIDENTIAL COPY 1234" for i in range(1, 3)]
    _, rep = strip_watermarks(_doc(pages), extra_patterns=[r"confidential copy"])
    assert rep["lines_removed"] == 2
    assert looks_like_stamp("www.medicalportal.net")
    assert not looks_like_stamp("Give 500 mg every 6 hours.")
