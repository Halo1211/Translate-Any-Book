"""Tests for Task P-2: PDF reading-order repair and local OCR.

Run with::

    ./.venv-tab/Scripts/python.exe -m pytest -q test_p2.py
"""

import base64
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pymupdf
import pytest

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import ocr, pdf_repair  # noqa: E402
from translate_any_book.extraction import Block, Document  # noqa: E402


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def make_doc(blocks, warnings=None, chapters=None):
    return Document(
        title="Test",
        source_path="test.pdf",
        source_sha256="0" * 64,
        format="pdf",
        blocks=list(blocks),
        warnings=list(warnings or []),
        chapters=list(chapters or [""]),
    )


def b(id, text, kind="paragraph", chapter=1, page=1):
    return Block(id=id, chapter=chapter, kind=kind, text=text, page=page, level=0)


def make_pdf(path, pages_text):
    doc = pymupdf.open()
    try:
        for text in pages_text:
            page = doc.new_page()
            page.insert_text((72, 72), text)
        doc.save(str(path))
    finally:
        doc.close()


def content_chars(text):
    return len(re.sub(r"\s", "", text))


# --------------------------------------------------------------------------- #
# pdf_repair
# --------------------------------------------------------------------------- #


def test_repair_joins_split_paragraph():
    doc = make_doc(
        [
            b("c001-b0001", "The quick brown fox"),
            b("c001-b0002", "jumped over the lazy dog."),
        ]
    )
    out, report = pdf_repair.repair(doc)

    assert len(out.blocks) == 1
    assert out.blocks[0].id == "c001-b0001"  # A keeps its id
    assert out.blocks[0].text == "The quick brown fox jumped over the lazy dog."
    assert report["merged"] == ["c001-b0002"]
    assert report["split_ratio_after"] == 0.0
    assert report["needs_review"] is False


def test_repair_dehyphenates_only_between_letters():
    doc = make_doc(
        [
            b("c001-b0001", "The patient swal-"),
            b("c001-b0002", "lowed the pill."),
        ]
    )
    out, report = pdf_repair.repair(doc)

    assert out.blocks[0].text == "The patient swallowed the pill."
    assert report["dehyphenated"] == 1

    # A hyphen after a digit is not a line-break hyphen: keep it.
    doc = make_doc(
        [
            b("c001-b0001", "Lead level 12-"),
            b("c001-b0002", "lead is still high."),
        ]
    )
    out, report = pdf_repair.repair(doc)
    assert out.blocks[0].text == "Lead level 12- lead is still high."
    assert report["dehyphenated"] == 0


def test_repair_never_drops_text():
    doc = make_doc(
        [
            b("c001-b0001", "First para swal-"),
            b("c001-b0002", "lowed text"),
            b("c001-b0003", "continued here."),
            b("c001-b0004", "A URL https://example.com/x stays."),
        ]
    )
    before = "".join(x.text for x in doc.blocks)

    out, report = pdf_repair.repair(doc)
    after = "".join(x.text for x in out.blocks)

    # Ignoring whitespace and line-break hyphens, every character survives.
    strip = lambda t: re.sub(r"[\s-]", "", t)  # noqa: E731
    assert strip(after) == strip(before)
    # Non-whitespace characters shrink by exactly the one consumed hyphen.
    assert content_chars(after) == content_chars(before) - report["dehyphenated"]


def test_split_ratio_gate_flags_review():
    blocks = [b(f"c001-b{i:04d}", f"Paragraph {i} is complete.") for i in range(1, 9)]
    blocks.append(b("c001-b0009", "This paragraph is cut"))
    blocks.append(b("c001-b0010", "continuation as a list item", kind="list_item"))

    out, report = pdf_repair.repair(make_doc(blocks))

    assert report["split_ratio_after"] > pdf_repair.SPLIT_RATIO_THRESHOLD
    assert report["needs_review"] is True
    assert report["warnings"]
    # The list item is not a paragraph, so it is never merged in.
    assert any(x.id == "c001-b0010" for x in out.blocks)


def test_split_ratio_clean_document_not_flagged():
    doc = make_doc(
        [
            b("c001-b0001", "One sentence."),
            b("c001-b0002", "Two sentence."),
        ]
    )
    _, report = pdf_repair.repair(doc)

    assert report["split_ratio_before"] == 0.0
    assert report["split_ratio_after"] == 0.0
    assert report["needs_review"] is False
    assert report["warnings"] == []


def test_repair_keeps_urls():
    doc = make_doc(
        [
            b("c001-b0001", "Visit https://example.com/page?id=1"),
            b("c001-b0002", "for details."),
        ]
    )
    out, _ = pdf_repair.repair(doc)

    assert len(out.blocks) == 1
    assert "https://example.com/page?id=1" in out.blocks[0].text


# --------------------------------------------------------------------------- #
# ocr: endpoint security
# --------------------------------------------------------------------------- #


def test_ocr_rejects_non_loopback_endpoint(tmp_path):
    pdf = tmp_path / "scan.pdf"
    make_pdf(pdf, ["Hello page one"])

    with pytest.raises(ValueError):
        ocr.ocr_pages(pdf, [1], endpoint="http://192.168.1.50:11434", model="m")
    with pytest.raises(ValueError):
        ocr.ocr_pages(pdf, [1], endpoint="http://localhost.evil.example:11434", model="m")


# --------------------------------------------------------------------------- #
# ocr: junk detection
# --------------------------------------------------------------------------- #


def test_junk_detection_flags_repetitive_text():
    junk = "This is repeated OCR noise. " * 100  # long, >= 20 parts, 1 unique
    assert ocr.is_junk(junk) is True
    assert ocr.is_junk("Normal page text. It has a few sentences.") is False
    # Long but varied text is not junk.
    varied = " ".join(f"Sentence number {i} is different." for i in range(100))
    assert ocr.is_junk(varied) is False


# --------------------------------------------------------------------------- #
# ocr: apply_ocr
# --------------------------------------------------------------------------- #


def test_apply_ocr_ids_and_warnings():
    doc = make_doc(
        [
            b("c001-b0001", "Existing page text.", page=1),
            b("c001-b0002", "Scanned page.", page=2),
        ],
        warnings=[
            "page 2: no text layer (OCR needed)",
            "page 9: no text layer (OCR needed)",
        ],
    )
    results = {
        2: {
            "text": "First OCR paragraph.\n\nSecond OCR paragraph.",
            "confidence": None,
            "junk": False,
            "error": None,
        }
    }

    out = ocr.apply_ocr(doc, results)

    ocr_blocks = [x for x in out.blocks if x.id.startswith("c001-o0002-")]
    assert [x.id for x in ocr_blocks] == ["c001-o0002-01", "c001-o0002-02"]
    assert all(x.kind == "paragraph" and x.page == 2 and x.chapter == 1 for x in ocr_blocks)
    assert [x.text for x in ocr_blocks] == ["First OCR paragraph.", "Second OCR paragraph."]

    assert "page 2: no text layer (OCR needed)" not in out.warnings
    assert "page 2: OCR text (verify)" in out.warnings
    assert "page 9: no text layer (OCR needed)" in out.warnings


def test_apply_ocr_retains_junk_for_review_and_reports_errors():
    doc = make_doc(
        [b("c001-b0001", "Scanned page.", page=1)],
        warnings=["page 1: no text layer (OCR needed)"],
    )
    results = {
        1: {"text": "junk junk junk", "confidence": None, "junk": True, "error": None},
        3: {"text": "", "confidence": None, "junk": False, "error": "TimeoutError: x"},
    }

    out = ocr.apply_ocr(doc, results)

    assert [x.id for x in out.blocks] == ["c001-b0001", "c001-o0001-01"]
    assert out.blocks[-1].text == "junk junk junk"
    assert "page 1: no text layer (OCR needed)" not in out.warnings
    assert any("junk pattern detected" in warning for warning in out.warnings)
    assert any("page 3: OCR failed" in warning for warning in out.warnings)


# --------------------------------------------------------------------------- #
# ocr: real HTTP round-trip against a fake loopback Ollama
# --------------------------------------------------------------------------- #


class _OCRHandler(BaseHTTPRequestHandler):
    requests = []
    response_text = "OCR text."

    def do_POST(self):  # noqa: N802 - http.server API
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        type(self).requests.append((self.path, json.loads(raw.decode("utf-8"))))
        body = json.dumps({"response": type(self).response_text}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):  # noqa: A002 - http.server API
        pass


@pytest.fixture
def ocr_server():
    handler = type(
        "TestOCRHandler",
        (_OCRHandler,),
        {"requests": [], "response_text": "OCR text."},
    )
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield handler, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_ocr_pages_posts_expected_payload(tmp_path, ocr_server):
    handler, endpoint = ocr_server
    pdf = tmp_path / "scan.pdf"
    make_pdf(pdf, ["Hello page one"])

    results = ocr.ocr_pages(pdf, [1], endpoint=endpoint, model="test-model", dpi=72)

    assert results[1]["error"] is None
    assert results[1]["text"] == "OCR text."
    assert results[1]["confidence"] is None
    assert results[1]["junk"] is False

    assert len(handler.requests) == 1
    path, payload = handler.requests[0]
    assert path == "/api/generate"
    assert payload["model"] == "test-model"
    assert payload["prompt"] == ocr.PROMPT
    assert payload["stream"] is False
    assert payload["options"] == {"temperature": 0}
    png = base64.b64decode(payload["images"][0])
    assert png.startswith(b"\x89PNG")


def test_ocr_pages_flags_junk_but_keeps_text(tmp_path, ocr_server):
    handler, endpoint = ocr_server
    handler.response_text = "Repeated noise. " * 100
    pdf = tmp_path / "scan.pdf"
    make_pdf(pdf, ["Hello page one"])

    results = ocr.ocr_pages(pdf, [1], endpoint=endpoint, model="test-model", dpi=72)

    assert results[1]["junk"] is True
    assert results[1]["text"]  # kept, only flagged
    assert results[1]["error"] is None


def test_ocr_pages_reports_bad_page_without_losing_others(tmp_path, ocr_server):
    _, endpoint = ocr_server
    pdf = tmp_path / "scan.pdf"
    make_pdf(pdf, ["Hello page one", "Hello page two"])

    results = ocr.ocr_pages(pdf, [2, 99], endpoint=endpoint, model="test-model", dpi=72)

    assert results[2]["error"] is None
    assert results[99]["error"] is not None
