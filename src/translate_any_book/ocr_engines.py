"""Local OCR engine selection and adapters.

Optional engines are discovered lazily.  Engine failures are returned as
warnings/results so a missing extra never prevents book extraction.
"""
from __future__ import annotations

import importlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import pymupdf

_LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
_MINERU_PAGE_MARKER = re.compile(
    r"(?im)^\s*(?:<!--\s*page\s*[:#-]?\s*(\d+)(?:\s+of\s+\d+)?\s*-->|"
    r"#{1,3}\s*page\s+(\d+)\s*|page\s+(\d+)\s*:?\s*$)"
)


def _local_endpoint(endpoint: str) -> str:
    parts = urllib.parse.urlsplit(endpoint)
    if parts.scheme not in ("http", "https") or (parts.hostname or "").lower() not in _LOCAL_HOSTS:
        raise ValueError(f"refusing non-local OCR endpoint {endpoint!r}; OCR must stay on this computer")
    return endpoint.rstrip("/")


def _ollama_models(endpoint: str) -> list[str]:
    url = _local_endpoint(endpoint) + "/api/tags"
    req = urllib.request.Request(url, headers={"Accept": "application/json"})
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=2) as response:
        obj = json.loads(response.read().decode("utf-8", errors="replace"))
    return [str(m.get("name")) for m in obj.get("models", []) if isinstance(m, dict) and m.get("name")]


def _ocr_python(config: dict | None = None) -> str:
    cfg = config or {}
    configured = str(cfg.get("python") or "").strip()
    if configured:
        return configured
    root = Path(__file__).resolve().parents[2]
    candidates = ([root / ".venv-ocr" / "Scripts" / "python.exe", root / ".venv-ocr" / "bin" / "python"]
                  if os.name == "nt" else [root / ".venv-ocr" / "bin" / "python"])
    return str(next((path for path in candidates if path.is_file()), sys.executable))


def _mineru_executable(config: dict | None = None) -> str | None:
    python = Path(_ocr_python(config))
    scripts = python.parent
    name = "mineru.exe" if os.name == "nt" else "mineru"
    candidate = scripts / name
    if candidate.is_file():
        return str(candidate)
    return shutil.which("mineru")


def _mineru_installed(config: dict | None = None) -> bool:
    executable = _mineru_executable(config)
    if executable:
        return True
    try:
        result = subprocess.run(
            [_ocr_python(config), "-c", "import mineru"],
            capture_output=True, text=True, timeout=8,
            creationflags=0x08000000 if os.name == "nt" else 0,
        )
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def mineru_setup_commands() -> list[str]:
    """Copyable commands to install MinerU and its local standard-tier models."""
    if os.name == "nt":
        python = r".\.venv-ocr\Scripts\python.exe"
        downloader = r".\.venv-ocr\Scripts\mineru-models-download.exe"
    else:
        python = "./.venv-ocr/bin/python"
        downloader = "./.venv-ocr/bin/mineru-models-download"
    return [
        "python -m venv .venv-ocr",
        f"{python} -m pip install mineru",
        f"{downloader} --tier standard",
        "mineru telemetry disable",
    ]


def _rapidocr_installed() -> bool:
    from .ocr_quality import rapidocr_package_info
    return rapidocr_package_info()["installed"]


def rapidocr_setup_command() -> str:
    """Copyable command for installing the current English/Latin-capable package."""
    python = r".\.venv-ocr\Scripts\python.exe" if os.name == "nt" else "./.venv-ocr/bin/python"
    return f'{python} -m pip install "rapidocr>=3"'


def inspect_engines(*, hardware: dict | None = None, config: dict | None = None) -> dict:
    """Report local availability/model/GPU facts and the hardware recommendation."""
    config = config or {}
    ocr_cfg = config.get("ocr") or config
    endpoint = ocr_cfg.get("endpoint", "http://127.0.0.1:11434")
    requested_model = str(ocr_cfg.get("model") or "").strip()
    try:
        models = _ollama_models(endpoint)
        ollama_ok = True
    except Exception:
        models, ollama_ok = [], False
    vision_models = [model for model in models if re.search(
        r"(?:ocr|vision|\bvl\b|llava|minicpm|bakllava|moondream)", model, re.I)]
    model_present = (any(model == requested_model or model.split(":")[0] == requested_model.split(":")[0]
                         for model in models) if requested_model else bool(vision_models))
    gpu_values = [g.get("vram_gb") for g in (hardware or {}).get("gpus", []) if isinstance(g, dict)]
    gpu_gb = max((float(v) for v in gpu_values if isinstance(v, (int, float))), default=0.0)
    mineru = _mineru_installed(config.get("layout_detector"))
    from .ocr_quality import rapidocr_package_info
    rapid_info = rapidocr_package_info()
    result = {
        "mineru": {"installed": mineru, "model_present": None, "gpu_gb": gpu_gb,
                   "available": mineru},
        "ollama": {"installed": bool(shutil.which("ollama")) or ollama_ok, "running": ollama_ok,
                   "model_present": model_present, "models": models, "vision_models": vision_models,
                   "gpu_gb": gpu_gb, "available": ollama_ok and model_present},
        "rapidocr": {**rapid_info, "installed": rapid_info["installed"], "model_present": None,
                     "gpu_gb": gpu_gb, "available": rapid_info["installed"],
                     "setup_command": rapidocr_setup_command()},
        "gpu_gb": gpu_gb,
    }
    recommendation = recommend_engine(hardware=hardware, status=result)
    result["recommended"] = recommendation["engine"]
    result["reason"] = recommendation["reason"]
    return result


def recommend_engine(*, hardware: dict | None = None, status: dict | None = None) -> dict:
    """Select by GPU capability and local engine/model availability."""
    status = status or {}
    gpu_values = [g.get("vram_gb") for g in (hardware or {}).get("gpus", []) if isinstance(g, dict)]
    gpu_gb = float(status.get("gpu_gb") or max(
        (float(v) for v in gpu_values if isinstance(v, (int, float))), default=0.0))
    mineru = status.get("mineru") or {}
    ollama = status.get("ollama") or {}
    rapid = status.get("rapidocr") or {}
    if gpu_gb >= 8 and mineru.get("installed"):
        return {"engine": "mineru", "reason": f"GPU has {gpu_gb:g} GB and MinerU is installed"}
    if ollama.get("available") or ollama.get("model_present"):
        return {"engine": "ollama", "reason": "a local Ollama OCR vision model is available"}
    if rapid.get("available") or rapid.get("installed"):
        return {"engine": "rapidocr", "reason": "RapidOCR is installed; no local vision model is available"}
    return {"engine": "none", "reason": "no local OCR engine is installed"}


def _ranges(pages: list[int]) -> list[tuple[int, int]]:
    out = []
    for page in sorted(set(int(p) for p in pages)):
        if out and page == out[-1][1] + 1:
            out[-1] = (out[-1][0], page)
        else:
            out.append((page, page))
    return out


def _markdown_to_page_map(markdown: str, pages: list[int]) -> dict[int, str]:
    """Map MinerU page markers to text while leaving Markdown tables intact."""
    matches = list(_MINERU_PAGE_MARKER.finditer(markdown))
    if not matches:
        return {pages[0]: markdown.strip()} if pages and markdown.strip() else {}
    result: dict[int, list[str]] = {}
    for i, match in enumerate(matches):
        page = next((int(v) for v in match.groups() if v), None)
        start = match.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(markdown)
        if page is not None:
            result.setdefault(page, []).append(markdown[start:end].strip())
    return {p: "\n\n".join(x for x in chunks if x) for p, chunks in result.items()}


def _html_table_to_markdown(value: str) -> str:
    if "<table" not in value.casefold():
        return value
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(value, "html.parser")
        rows = []
        for row in soup.select("tr"):
            cells = [re.sub(r"\s+", " ", c.get_text(" ", strip=True)).replace("|", r"\|")
                     for c in row.find_all(["th", "td"], recursive=False)]
            if cells:
                rows.append(" | ".join(cells))
        return "\n".join(rows) if rows else soup.get_text("\n", strip=True)
    except Exception:
        return value


def _json_page_map(value, pages: list[int]) -> dict[int, str]:
    result: dict[int, list[str]] = {}

    def walk(node, inherited_page=None):
        if isinstance(node, dict):
            page = node.get("page_no", node.get("page_num", node.get("page_idx", node.get("page", inherited_page))))
            try:
                page = int(page) if page is not None else inherited_page
                # MinerU content-list page_idx is zero-based.
                if "page_idx" in node and "page_no" not in node and "page_num" not in node:
                    page += 1
            except (TypeError, ValueError):
                page = inherited_page
            kind = str(node.get("type") or node.get("kind") or "").casefold()
            text = node.get("text") or node.get("markdown") or node.get("content")
            if not text and kind in ("table", "table_body"):
                text = node.get("table_body") or node.get("html")
            if isinstance(text, str) and page is not None and page in pages:
                text = _html_table_to_markdown(text)
                result.setdefault(page, []).append(text)
            for key, child in node.items():
                if key not in ("text", "markdown", "content", "table_body", "html"):
                    walk(child, page)
        elif isinstance(node, list):
            for child in node:
                walk(child, inherited_page)

    walk(value)
    return {p: "\n\n".join(v for v in parts if v) for p, parts in result.items()}


def _mineru_outputs(output_dir: Path, pages: list[int]) -> dict[int, dict]:
    files = list(output_dir.rglob("*.md"))
    if files:
        by_name = {}
        for path in files:
            match = re.search(r"(?:page|p)[_-]?(\d+)", path.stem, re.I)
            if match:
                page = int(match.group(1))
                by_name.setdefault(page, []).append(path.read_text(encoding="utf-8", errors="replace"))
        if by_name:
            mapped = {p: "\n\n".join(chunks) for p, chunks in by_name.items() if p in pages}
            return {page: {"text": text, "error": None, "junk": False, "confidence": None}
                    for page, text in mapped.items() if text.strip()}
        if len(files) == len(pages) and len(pages) > 1:
            return {page: {"text": path.read_text(encoding="utf-8", errors="replace"),
                           "error": None, "junk": False, "confidence": None}
                    for page, path in zip(pages, sorted(files)) if path.stat().st_size}
        combined = "\n\n".join(path.read_text(encoding="utf-8", errors="replace") for path in files)
        if len(pages) > 1 and combined.strip() and not re.search(
                r"(?im)^\s*(?:<!--\s*page\s*[:#-]?\s*\d+\s*-->|#{1,3}\s*page\s+\d+\s*|page\s+\d+\s*:?\s*$)",
                combined):
            return {pages[0]: {"text": combined, "warning":
                               "MinerU output had no page markers; all output retained on this page for review"}}
        mapped = _markdown_to_page_map(combined, pages)
    else:
        mapped = {}
    if not mapped:
        for path in output_dir.rglob("*.json"):
            try:
                mapped = _json_page_map(json.loads(path.read_text(encoding="utf-8")), pages)
            except (OSError, ValueError):
                continue
            if mapped:
                break
    if not mapped:
        # Preserve every byte of usable engine output even if its page markers
        # are unknown.  It is attached to one page and explicitly flagged.
        candidates = [p for p in output_dir.rglob("*") if p.is_file() and p.suffix.lower() in (".md", ".json", ".txt")]
        raw = "\n\n".join(p.read_text(encoding="utf-8", errors="replace") for p in candidates)
        if pages and raw.strip():
            return {pages[0]: {"text": raw, "warning": "MinerU output had no page markers; all output retained on this page for review"}}
    return {page: {"text": text, "error": None, "junk": False, "confidence": None}
            for page, text in mapped.items() if text.strip()}


def _run_mineru(pdf_path, pages: list[int], cfg: dict) -> tuple[dict[int, dict], str | None]:
    python_cfg = cfg.get("layout_detector")
    executable = _mineru_executable(python_cfg)
    if executable:
        command = [executable]
    elif _mineru_installed(python_cfg):
        command = [_ocr_python(python_cfg), "-m", "mineru"]
    else:
        return {}, "MinerU is not installed in the OCR environment"

    def invoke(args, *, timeout=60, server_start=False):
        kwargs = {
            "capture_output": True, "text": True, "encoding": "utf-8", "errors": "replace",
            "timeout": timeout,
        }
        if server_start and os.name == "nt":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
            startupinfo.wShowWindow = subprocess.SW_HIDE
            kwargs.update(creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startupinfo)
        return subprocess.run(args, **kwargs)

    def output_text(run):
        return str(getattr(run, "stderr", "") or getattr(run, "stdout", "") or "").strip()

    def failed_call(label, run):
        detail = output_text(run)
        return f"{label} failed ({run.returncode})" + (f": {detail}" if detail else "")

    try:
        status = invoke([*command, "server", "status"])
        # "mineru server status" exits 0 even when it prints "Server is not running." (MinerU 4).
        server_running = status.returncode == 0 and "not running" not in output_text(status).lower() \
            and "not running" not in str(getattr(status, "stdout", "") or "").lower()
    except (OSError, subprocess.SubprocessError):
        server_running = False

    started_by_tab = False
    if not server_running:
        try:
            started = invoke([*command, "server", "start"], server_start=True)
        except (OSError, subprocess.SubprocessError) as exc:
            return {}, f"MinerU server start failed: {type(exc).__name__}: {exc}"
        if started.returncode:
            return {}, failed_call("MinerU server start", started)
        started_by_tab = bool(re.search(r"Server started \(PID \d+\)", str(started.stdout or "")))

    # MinerU enables anonymous telemetry by default. Its "telemetry disable" command only works while the
    # local server runs, so it is sent right after the server is up and before any parse.
    telemetry_error = None
    try:
        telemetry = invoke([*command, "telemetry", "disable"])
        if telemetry.returncode:
            telemetry_error = failed_call("MinerU telemetry disable", telemetry)
    except (OSError, subprocess.SubprocessError) as exc:
        telemetry_error = f"MinerU telemetry disable failed: {type(exc).__name__}: {exc}"
    if telemetry_error:
        if started_by_tab:
            try:
                invoke([*command, "server", "stop"])
            except (OSError, subprocess.SubprocessError):
                pass
        return {}, telemetry_error

    results: dict[int, dict] = {}
    failure = None
    try:
        for lo, hi in _ranges(pages):
            page_range = list(range(lo, hi + 1))
            deadline = time.monotonic() + 300
            while True:
                args = [*command, "parse", str(pdf_path), "--pages", f"{lo}-{hi}",
                        "--json", "--wait", "1800"]
                try:
                    run = invoke(args, timeout=1860)
                except (OSError, subprocess.SubprocessError) as exc:
                    failure = f"MinerU parse could not run: {type(exc).__name__}: {exc}"
                    break
                raw = str(getattr(run, "stdout", "") or "").strip()
                try:
                    response = json.loads(raw)
                except (TypeError, ValueError):
                    detail = output_text(run)
                    if not raw:
                        failure = "MinerU parse returned no JSON output" + (f": {detail}" if detail else "")
                    else:
                        failure = f"MinerU parse returned invalid JSON: {raw}"
                    break

                error = response.get("error") if isinstance(response, dict) else None
                if isinstance(error, dict):
                    code = str(error.get("code") or "unknown_error")
                    message = str(error.get("message") or "no error message")
                    if code == "quality_tier_unavailable" and time.monotonic() < deadline:
                        time.sleep(min(5, max(0, deadline - time.monotonic())))
                        continue
                    failure = f"{code}: {message}"
                    break
                parsed = response.get("parse") if isinstance(response, dict) else None
                content = response.get("content") if isinstance(response, dict) else None
                if not isinstance(parsed, dict) or parsed.get("status") != "done":
                    status_value = parsed.get("status") if isinstance(parsed, dict) else "missing"
                    failure = f"MinerU parse did not complete (status: {status_value}): {raw}"
                    break
                markdown = content.get("content") if isinstance(content, dict) else None
                if not isinstance(markdown, str):
                    failure = f"MinerU parse returned no Markdown content: {raw}"
                    break
                if not markdown.strip():
                    failure = "MinerU parse returned empty Markdown content"
                    break
                mapped = _markdown_to_page_map(markdown, page_range)
                has_markers = bool(_MINERU_PAGE_MARKER.search(markdown))
                for page, text in mapped.items():
                    if text.strip():
                        item = {"text": text, "error": None, "junk": False, "confidence": None}
                        if not has_markers and len(page_range) > 1:
                            item["warning"] = (
                                "MinerU output had no page markers; all output retained on this page for review")
                        results[page] = item
                break
            if failure:
                break
    finally:
        if started_by_tab:
            try:
                stopped = invoke([*command, "server", "stop"])
                if stopped.returncode:
                    stop_failure = failed_call("MinerU server stop", stopped)
                    failure = f"{failure}; {stop_failure}" if failure else stop_failure
            except (OSError, subprocess.SubprocessError) as exc:
                stop_failure = f"MinerU server stop failed: {type(exc).__name__}: {exc}"
                failure = f"{failure}; {stop_failure}" if failure else stop_failure
    return results, failure


def _render_page(pdf, page_no: int, dpi: int, directory: Path) -> Path:
    page = pdf[page_no - 1]
    target = directory / f"page-{page_no:04d}.png"
    page.get_pixmap(dpi=dpi, alpha=False).save(str(target))
    return target


def _rapidocr_pages(pdf_path, pages: list[int], dpi: int, *, repair_reading_order: bool = True) -> dict[int, dict]:
    from .ocr_quality import _rapidocr_instance, rapidocr_text
    engine, package = _rapidocr_instance()
    if engine is None:
        raise RuntimeError("neither rapidocr>=3 nor rapidocr_onnxruntime could be initialized")
    results = {}
    with pymupdf.open(str(pdf_path)) as pdf, tempfile.TemporaryDirectory(prefix="tab-rapidocr-") as work:
        root = Path(work)
        for page_no in pages:
            try:
                png = _render_page(pdf, page_no, dpi, root)
                text, quality = rapidocr_text(engine(str(png)), repair_reading_order=repair_reading_order)
                package = getattr(engine, "package", package)
                item = {"text": text, "error": None, "junk": False, "confidence": None,
                        "rapidocr_package": package, "reading_order": quality}
                warnings = []
                if quality.get("warning"):
                    warnings.append(quality["warning"])
                if quality.get("low_confidence"):
                    warnings.append(
                        f"{quality['low_confidence']} low-confidence RapidOCR line(s) were retained")
                if warnings:
                    item["warning"] = "; ".join(warnings)
                results[page_no] = item
            except Exception as exc:
                results[page_no] = {"text": "", "error": f"{type(exc).__name__}: {exc}",
                                    "junk": False, "confidence": None}
    return results


def run_ocr(pdf_path, pages: list[int], cfg: dict | None = None, *, hardware: dict | None = None):
    """Run the selected local engine, with deterministic availability fallback.

    Returns ``(page_results, report)``.  The report always names the selected
    engine and why; errors are warnings and never erase other page results.
    """
    cfg = cfg or {}
    requested = str(cfg.get("engine", "auto")).casefold()
    if requested not in ("auto", "mineru", "ollama", "rapidocr"):
        requested = "auto"
    status = inspect_engines(hardware=hardware, config={"ocr": cfg, "layout_detector": cfg.get("layout_detector")})
    recommendation = recommend_engine(hardware=hardware, status=status)
    engine = recommendation["engine"] if requested == "auto" else requested
    if requested == "auto" and engine == "none" and cfg.get("model"):
        # A configured vision model is an explicit user choice even when the
        # local Ollama server is temporarily unreachable during discovery.
        engine = "ollama"
        recommendation = {"engine": "ollama", "reason": "a local Ollama model is configured"}
    report = {"requested": requested, "engine": engine, "reason": recommendation["reason"], "warnings": []}
    if engine == "none":
        return {}, report
    results = {}
    failure = None
    try:
        if engine == "mineru":
            results, failure = _run_mineru(pdf_path, pages, cfg)
        elif engine == "ollama":
            model = cfg.get("model")
            if not model:
                model = next(iter(status["ollama"].get("vision_models") or []), None)
            if not model:
                failure = "Ollama OCR needs extraction.ocr.model"
            else:
                report["model"] = model
                from .ocr import ocr_pages
                results = ocr_pages(pdf_path, pages, endpoint=cfg.get("endpoint", "http://127.0.0.1:11434"),
                                    model=model, dpi=int(cfg.get("dpi", 200)))
                failure = next((r.get("error") for r in results.values() if r.get("error")), None)
        else:
            if not status["rapidocr"]["installed"]:
                failure = "RapidOCR is not installed"
            else:
                results = _rapidocr_pages(
                    pdf_path, pages, int(cfg.get("dpi", 200)),
                    repair_reading_order=bool(cfg.get("repair_reading_order", True)))
                actual_package = next((r.get("rapidocr_package") for r in results.values()
                                       if r.get("rapidocr_package")), status["rapidocr"].get("package"))
                report["package"] = actual_package
                report["model"] = ("legacy default (Chinese + English)" if actual_package == "rapidocr_onnxruntime"
                                   else "English/Latin (LangRec.EN)")
                failure = next((r.get("error") for r in results.values() if r.get("error")), None)
    except Exception as exc:
        failure = f"{type(exc).__name__}: {exc}"
    if failure:
        report["warnings"].append(f"{engine} OCR unavailable: {failure}")
        fallback_order = [recommendation["engine"], "ollama", "rapidocr", "mineru"]
        for fallback in dict.fromkeys(fallback_order):
            if fallback == engine or fallback not in ("ollama", "rapidocr", "mineru"):
                continue
            if fallback == "mineru" and float(status.get("gpu_gb") or 0) < 8:
                continue
            if not (status.get(fallback) or {}).get("available", (status.get(fallback) or {}).get("installed")):
                continue
            report["warnings"].append(f"Falling back to {fallback} OCR")
            retry_cfg = dict(cfg, engine=fallback)
            fallback_results, fallback_report = run_ocr(pdf_path, pages, retry_cfg, hardware=hardware)
            if fallback_results:
                # Never replace successful primary text with a fallback. Only
                # fill pages the primary engine failed to read.
                primary_success = any(r and not r.get("error") and (r.get("text") or "").strip()
                                      for r in results.values())
                for page_no, fallback_result in fallback_results.items():
                    primary_result = results.get(page_no)
                    if not primary_result or primary_result.get("error") or not (primary_result.get("text") or "").strip():
                        results[page_no] = fallback_result
                report.setdefault("fallback_engines", []).append(fallback)
                if not primary_success:
                    engine = fallback
                    report["engine"] = engine
                if fallback_report.get("model"):
                    report["model"] = fallback_report["model"]
                report["warnings"].extend(fallback_report.get("warnings", []))
                break
    missing_pages = sorted(set(int(p) for p in pages) - set(results))
    if missing_pages and not failure:
        report["warnings"].append(
            f"{engine} OCR returned no output for page(s) {', '.join(map(str, missing_pages))}; "
            "any available fallback is used")
        for fallback in ("ollama", "rapidocr", "mineru"):
            if fallback == engine or (fallback == "mineru" and float(status.get("gpu_gb") or 0) < 8):
                continue
            info = status.get(fallback) or {}
            if not info.get("available", info.get("installed")):
                continue
            fallback_results, fallback_report = run_ocr(
                pdf_path, [p for p in missing_pages], dict(cfg, engine=fallback), hardware=hardware)
            for page_no, fallback_result in fallback_results.items():
                results.setdefault(page_no, fallback_result)
            if fallback_results:
                report.setdefault("fallback_engines", []).append(fallback)
                report["warnings"].extend(fallback_report.get("warnings", []))
                break
    if not results and not report["warnings"]:
        report["warnings"].append(f"No usable local OCR engine: {recommendation['reason']}")
    return results, report


class _LocalOllamaProvider:
    """Minimal image-capable provider for the third, local number read."""

    def __init__(self, endpoint: str):
        self.endpoint = _local_endpoint(endpoint)

    def run(self, model, prompt, timeout, images=None):
        import base64
        from .ocr import _post
        encoded = [base64.b64encode(Path(image).read_bytes()).decode("ascii") for image in (images or [])]
        reply = _post(self.endpoint, {"model": model, "prompt": prompt, "images": encoded,
                                      "stream": False, "options": {"temperature": 0}}, timeout)
        return reply.get("response") or ""


def quality_check(pdf_path, pages: list[int], results: dict[int, dict], primary_engine: str, cfg: dict):
    """Cross-check pages with RapidOCR, apply only triply-agreed numeric fixes and retain reports."""
    from . import checks, ocr_quality
    if not results:
        return results
    second = None
    if primary_engine != "rapidocr":
        try:
            try:
                second = ocr_quality.rapidocr_engine(
                    repair_reading_order=bool(cfg.get("repair_reading_order", True)))
            except TypeError:
                # Keep the no-argument adapter seam usable by third-party wrappers.
                second = ocr_quality.rapidocr_engine()
        except Exception:
            second = None
    if primary_engine == "rapidocr":
        second = None
    try:
        pdf = pymupdf.open(str(pdf_path))
    except Exception as exc:
        for page_no in pages:
            if page_no in results:
                results[page_no].setdefault("quality", {})["warning"] = (
                    f"OCR quality check unavailable: {type(exc).__name__}: {exc}")
        return results
    try:
        with tempfile.TemporaryDirectory(prefix="tab-ocr-check-") as work:
            root = Path(work)
            for page_no in pages:
                result = results.get(page_no)
                if not result or result.get("error"):
                    continue
                text = str(result.get("text") or "")
                junk = checks.ocr_junk(text)
                result["junk"] = bool(junk)
                try:
                    page_png = _render_page(pdf, page_no, int(cfg.get("dpi", 200)), root)
                    if junk and second:
                        # Lesson: a vision model can loop or chatter. Read the page again with the
                        # independent engine before giving up on it.
                        retry = str(second(page_png) or "")
                        if retry.strip() and not checks.ocr_junk(retry):
                            text = retry
                            result["text"] = retry
                            junk = False
                            result["junk"] = False
                            result["warning"] = (f"the {primary_engine} OCR output was junk (repeated or invented text); "
                                                 f"the page was read again with the second OCR engine")
                    cross = ocr_quality.cross_check(page_png, text, second) if second else {
                        "checked": False, "reason": "no independent second OCR engine"}
                    numeric_report = {"applied": [], "review": [], "changed": False}
                    if cross.get("flagged"):
                        flags = dict(cross)
                        model = cfg.get("model")
                        if model:
                            try:
                                provider = _LocalOllamaProvider(cfg.get("endpoint", "http://127.0.0.1:11434"))
                                flags["third_read"] = ocr_quality.read_numbers(page_png, provider, model, 120)
                            except Exception:
                                pass
                        corrected, numeric_report = ocr_quality.patch_numbers(
                            text, cross.get("secondary_text") or "", flags)
                        if numeric_report.get("changed"):
                            result["text"] = corrected
                    result["quality"] = {"junk": junk, "cross_check": cross, "patch_numbers": numeric_report}
                except Exception as exc:
                    result.setdefault("quality", {})["warning"] = (
                        f"OCR quality check unavailable: {type(exc).__name__}: {exc}")
    finally:
        pdf.close()
    return results
