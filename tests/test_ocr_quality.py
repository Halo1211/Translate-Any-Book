"""OCR quality team: synthetic files and stub engines/providers only (no network)."""
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from translate_any_book import ocr_quality as oq  # noqa: E402
from translate_any_book.providers import ProviderError, Result  # noqa: E402


# --------------------------------------------------------------------------- helpers

def _png(tmp_path: Path, name: str = "page.png") -> Path:
    doc = pymupdf.open()
    page = doc.new_page(width=80, height=40)
    page.insert_text((5, 20), "5 mg", fontsize=8)
    path = tmp_path / name
    page.get_pixmap().save(str(path))
    doc.close()
    return path


class Engine:
    """Callable second engine: returns text, records the png it was given."""

    def __init__(self, text=None, error=None):
        self.text, self.error = text, error
        self.calls, self.inputs = 0, []

    def __call__(self, png):
        self.calls += 1
        self.inputs.append(png)
        if self.error:
            raise self.error
        return self.text


class Vision:
    """Stub provider with the real Provider.run signature."""

    def __init__(self, answer: str = "", error=None):
        self.answer, self.error = answer, error
        self.calls = 0
        self.prompts, self.images, self.models, self.timeouts = [], [], [], []

    def run(self, model, prompt, timeout, images=None):
        self.calls += 1
        self.models.append(model)
        self.prompts.append(prompt)
        self.timeouts.append(timeout)
        self.images.append(list(images or []))
        if self.error:
            raise self.error
        return Result(self.answer, {})


# --------------------------------------------------------------------------- clean_ocr

def test_clean_ocr_keeps_clean_text():
    text = "Patient dose was 5 mg.\nBlood pressure 120/80.\n"
    cleaned, report = oq.clean_ocr(text)
    assert cleaned == text
    assert report["changed"] is False
    assert report["removed"] == [] and report["counts"] == {}


def test_clean_ocr_removes_model_chatter():
    text = "Here is the text:\nThe patient improved.\nI'm sorry, but I can't read this.\n"
    cleaned, report = oq.clean_ocr(text)
    assert cleaned == "The patient improved.\n"
    assert report["counts"]["model_chatter"] == 2
    assert any("Here is the text" in entry["text"] for entry in report["removed"])


def test_clean_ocr_keeps_book_lines_that_only_look_like_chatter():
    text = "Here is the text of the treaty.\nSure.\n"
    cleaned, report = oq.clean_ocr(text)
    assert cleaned == text
    assert report["changed"] is False


def test_clean_ocr_collapses_repeated_line_run():
    text = "Heading\n" + "identical hallucinated line\n" * 5 + "Real text.\n"
    cleaned, report = oq.clean_ocr(text)
    assert cleaned == "Heading\nidentical hallucinated line\nReal text.\n"
    assert report["counts"]["repeated_lines"] == 4
    assert report["removed_chars"] == sum(entry["chars"] for entry in report["removed"])


def test_clean_ocr_removes_two_line_loop():
    text = "A loop line.\nAnother loop line.\n" * 3 + "Tail.\n"
    cleaned, report = oq.clean_ocr(text)
    assert cleaned == "A loop line.\nAnother loop line.\nTail.\n"
    assert report["counts"]["repeated_loop"] == 4


def test_clean_ocr_removes_runaway_repetition():
    runaway = "abc123 " * 40
    cleaned, report = oq.clean_ocr(f"Before.\n{runaway}\nAfter.\n")
    assert cleaned == "Before.\nAfter.\n"
    assert report["counts"]["runaway_repetition"] == 1


def test_clean_ocr_removes_junk_symbol_run_but_keeps_table_separator():
    text = "Real text.\n~~~~~~ ~~~~~~~ ~~~~\n| --- | --- |\nMore text.\n"
    cleaned, report = oq.clean_ocr(text)
    assert "~~~~~~" not in cleaned
    assert "| --- | --- |" in cleaned
    assert report["counts"]["junk_symbols"] == 1


# --------------------------------------------------------------------------- cross_check

def test_cross_check_reports_agreement(tmp_path):
    png = _png(tmp_path)
    text = "The patient received 5 mg and blood pressure was 120/80."
    engine = Engine(text)
    report = oq.cross_check(png, text, engine)
    assert report["checked"] is True
    assert report["flagged"] is False
    assert report["differing_numbers"] == []
    assert report["word_recall"] >= 0.99
    assert report["secondary_text"] == text
    assert engine.inputs == [png]


def test_cross_check_flags_differing_numbers(tmp_path):
    png = _png(tmp_path)
    report = oq.cross_check(png, "Dose 5 mg, potassium 3,5 mmol.", Engine("Dose 7 mg, potassium 3.5 mmol."))
    assert report["checked"] is True and report["flagged"] is True
    assert report["differing_numbers"] == ["5", "7"]
    assert report["numbers"]["only_in_primary"] == ["5"]
    assert report["numbers"]["only_in_secondary"] == ["7"]


def test_cross_check_without_second_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(oq, "rapidocr_engine", lambda: None)
    assert oq.cross_check(_png(tmp_path), "some text", None) == {"checked": False, "reason": "no second engine"}


def test_cross_check_second_engine_error_is_reported(tmp_path):
    report = oq.cross_check(_png(tmp_path), "text", Engine(error=RuntimeError("boom")))
    assert report["checked"] is False and "boom" in report["reason"]


def test_cross_check_accepts_structured_engine_output(tmp_path):
    class Out:
        txts = ["Dose 5 mg", "low confidence noise"]
        scores = [0.9, 0.1]

    report = oq.cross_check(_png(tmp_path), "Dose 5 mg", lambda png: Out())
    assert report["checked"] is True and report["flagged"] is False


def test_rapidocr_adapter_absent_returns_none(monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr", None)
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)
    assert oq.rapidocr_engine() is None


def test_rapidocr_adapter_reads_texts(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "rapidocr", None)
    module = types.ModuleType("rapidocr_onnxruntime")

    class FakeRapidOCR:
        def __call__(self, png):
            return SimpleNamespace(txts=["Dose 5 mg", "second line"], scores=[0.99, 0.8])

    module.RapidOCR = FakeRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    engine = oq.rapidocr_engine()
    assert engine is not None
    text = engine(_png(tmp_path))
    assert "Dose 5 mg" in text and "second line" in text


def test_rapidocr_v3_adapter_prefers_latin_recognizer(tmp_path, monkeypatch):
    rapidocr = types.ModuleType("rapidocr")
    rapidocr.__path__ = []
    rapidocr.__file__ = str(tmp_path / "__init__.py")
    models = tmp_path / "models"
    models.mkdir()
    required = {
        "Det.model_path": "ch_PP-OCRv4_det_infer.onnx",
        "Cls.model_path": "ch_ppocr_mobile_v2.0_cls_infer.onnx",
        "Rec.model_path": "en_PP-OCRv4_rec_infer.onnx",
        "Rec.rec_keys_path": "en_dict.txt",
    }
    for filename in required.values():
        (models / filename).touch()
    utils = types.ModuleType("rapidocr.utils")
    utils.__path__ = []
    typings = types.ModuleType("rapidocr.utils.typings")
    typings.LangRec = SimpleNamespace(EN="english-latin")
    typings.OCRVersion = SimpleNamespace(PPOCRV4="v4")
    captured = {}

    class FakeRapidOCR:
        def __init__(self, *, params):
            captured["params"] = params

        def __call__(self, _image):
            return SimpleNamespace(boxes=[], txts=["Latin text"], scores=[0.99])

    rapidocr.RapidOCR = FakeRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr", rapidocr)
    monkeypatch.setitem(sys.modules, "rapidocr.utils", utils)
    monkeypatch.setitem(sys.modules, "rapidocr.utils.typings", typings)

    engine = oq.rapidocr_engine()

    assert engine is not None
    assert engine.package == "rapidocr"
    assert captured["params"] == {
        **{key: str(models / filename) for key, filename in required.items()},
        "Det.ocr_version": "v4",
        "Cls.ocr_version": "v4",
        "Rec.ocr_version": "v4",
        "Rec.lang_type": "english-latin",
    }


def test_rapidocr_v3_falls_back_locally_without_starting_a_model_download(tmp_path, monkeypatch):
    calls = []
    v3 = SimpleNamespace(__file__=str(tmp_path / "__init__.py"), RapidOCR=lambda **_: calls.append("v3"))
    legacy_engine = object()
    legacy = SimpleNamespace(RapidOCR=lambda: legacy_engine)
    monkeypatch.setitem(sys.modules, "rapidocr", v3)
    monkeypatch.setitem(sys.modules, "rapidocr.utils.typings", SimpleNamespace())
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", legacy)

    assert oq._rapidocr_instance() == (legacy_engine, "rapidocr_onnxruntime")
    assert calls == []


# --------------------------------------------------------------------------- patch_numbers

def test_patch_numbers_applies_when_second_and_third_agree():
    text, report = oq.patch_numbers(
        "Dose was 35 mg.", "Dose was 3.5 mg.",
        {"differing_numbers": ["35", "3.5"], "third_read": "Dose was 3.5 mg."},
    )
    assert text == "Dose was 3.5 mg."
    assert report["changed"] is True
    assert report["applied"][0]["from"] == "35" and report["applied"][0]["to"] == "3.5"


def test_patch_numbers_flags_when_third_disagrees():
    primary = "Dose was 35 mg."
    text, report = oq.patch_numbers(
        primary, "Dose was 3.5 mg.",
        {"differing_numbers": ["35", "3.5"], "third_read": primary},
    )
    assert text == primary
    assert report["applied"] == []
    assert report["review"] and "disagree" in report["review"][0]["reason"]


def test_patch_numbers_without_third_read_flags_for_human():
    primary = "Dose was 35 mg."
    text, report = oq.patch_numbers(primary, "Dose was 3.5 mg.", ["35", "3.5"])
    assert text == primary
    assert report["review"][0]["reason"] == "no third read"


def test_patch_numbers_never_invents_from_one_engine():
    primary = "Dose was 5 mg."
    text, report = oq.patch_numbers(
        primary, "Dose was 5 mg, repeat 9 mg.",
        {"differing_numbers": ["9"], "third_read": primary},
    )
    assert text == primary
    assert report["applied"] == []
    assert report["review"]


# --------------------------------------------------------------------------- figure text

def test_figure_text_returns_lines(tmp_path):
    provider = Vision("```\nSystolic\nDiastolic 80\n```")
    png = _png(tmp_path)
    result = oq.figure_text(png, provider, "vision-model", 42)
    assert result == {"text": "Systolic\nDiastolic 80", "lines": ["Systolic", "Diastolic 80"]}
    assert provider.images == [[png]] and provider.timeouts == [42]
    assert "inside this figure" in provider.prompts[0].lower()


def test_figure_text_unavailable_returns_empty(tmp_path):
    provider = Vision(error=ProviderError("unavailable", "no images"))
    assert oq.figure_text(_png(tmp_path), provider, "m", 5) == {"text": "", "lines": []}


def test_render_figure_text_callout():
    out = oq.render_figure_text("Label A\nValue 5", "English")
    assert out.startswith("> [!info]- Text in picture (English)")
    assert "> Label A" in out and "> Value 5" in out
    assert oq.render_figure_text("", "id") == ""


def test_read_numbers_asks_only_for_numbers(tmp_path):
    provider = Vision("12\n5.5")
    png = _png(tmp_path)
    assert oq.read_numbers(png, provider, "m", 30) == "12\n5.5"
    assert provider.images == [[png]]
    assert "only the numbers" in provider.prompts[0].lower()


def test_read_numbers_unavailable_returns_empty(tmp_path):
    provider = Vision(error=ProviderError("unavailable", "no images"))
    assert oq.read_numbers(_png(tmp_path), provider, "m", 30) == ""
