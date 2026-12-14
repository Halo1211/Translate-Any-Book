"""Capture the screenshots used in docs/GETTING_STARTED.md from REAL runs.

Every picture comes from real output: terminal pictures are the exact text the command printed (rendered in a
terminal-style frame), the dashboard is the real local web page captured with a headless browser, and the result
pictures are pages of the real exported files. Use only the synthetic example book (never a private book).

Usage (from the repository root, after a real run on examples/synthetic/field_guide.pdf):
    python scripts/capture_guide_screens.py --settings <settings.yaml of that run> --out docs/images
"""
from __future__ import annotations

import argparse
import html
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / "examples" / "synthetic" / "field_guide.pdf"
BROWSERS = [r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe", "msedge", "google-chrome", "chromium"]


def browser() -> str:
    for b in BROWSERS:
        if Path(b).is_file() or shutil.which(b):
            return b
    raise SystemExit("No Edge/Chrome found for headless screenshots.")


def shoot(url: str, png: Path, width: int, height: int) -> None:
    png.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run([browser(), "--headless=new", "--disable-gpu", "--hide-scrollbars", "--no-first-run",
                    f"--window-size={width},{height}", f"--screenshot={png}", url],
                   check=True, capture_output=True, timeout=120)


def terminal_page(prompt: str, output: str, banner: str = "") -> str:
    body = (f'<pre class="banner">{banner}</pre>' if banner else "") + \
        f'<pre><span class="p">PS C:\\Books&gt;</span> <span class="c">{html.escape(prompt)}</span>\n' \
        f'{html.escape(output.rstrip())}</pre>'
    return ("<!doctype html><meta charset=utf-8><style>"
            "body{margin:0;background:#1e1e2e;font:15px/1.35 Consolas,'Cascadia Mono',monospace;color:#e6e6e6}"
            ".bar{background:#2d2d3f;color:#aaa;padding:6px 12px;font:13px Segoe UI,sans-serif}"
            "pre{margin:0;padding:14px 18px;white-space:pre-wrap}.p{color:#7fd88f}.c{color:#ffd479}"
            ".banner{padding-bottom:0}</style>"
            f'<div class="bar">Windows PowerShell</div>{body}')


def ansi_to_html(text: str) -> str:
    import re
    out, open_span = [], False
    for part in re.split(r"(\x1b\[[0-9;]*m)", text):
        m = re.fullmatch(r"\x1b\[38;5;(\d+)m", part)
        if m:
            n = int(m.group(1)) - 16
            r, g, b = (n // 36) * 51, ((n // 6) % 6) * 51, (n % 6) * 51
            out.append(("</span>" if open_span else "") + f'<span style="color:rgb({r},{g},{b})">')
            open_span = True
        elif part == "\x1b[0m":
            if open_span:
                out.append("</span>")
                open_span = False
        elif not part.startswith("\x1b["):
            out.append(html.escape(part))
    return "".join(out) + ("</span>" if open_span else "")


def run_tab(args: list[str], settings: str) -> str:
    env = {**os.environ, "TAB_NO_BANNER": "1", "PYTHONIOENCODING": "utf-8", "PYTHONWARNINGS": "ignore",
           "COLUMNS": "100"}
    p = subprocess.run([sys.executable, "-m", "translate_any_book.cli", "--settings", settings, *args],
                       capture_output=True, text=True, encoding="utf-8", env=env, cwd=Path(settings).resolve().parent,
                       timeout=600)
    text = (p.stdout + p.stderr).replace(str(Path(settings).parent), "C:\\Books")
    # never publish the capturing user's paths or account name
    home = str(Path.home())
    for variant in (home, home.replace("\\", "/"), Path.home().name):
        text = text.replace(variant, "local-home" if variant != Path.home().name else "you")
    return text


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs" / "images"))
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / "_html"
    tmp.mkdir(exist_ok=True)
    sys.path.insert(0, str(ROOT / "src"))
    from translate_any_book import __version__, banner

    shots = [
        ("01-doctor", "tab doctor", ["doctor"], True),
        ("03-plan", "tab plan field_guide.pdf", ["plan", str(BOOK)], False),
        ("05-status", "tab status", ["status"], False),
        ("07-coverage", "tab coverage", ["coverage"], False),
        ("08-export", "tab export", ["export"], False),
        ("09-config-explain", "tab config explain export.formats --language id",
         ["config", "explain", "export.formats", "--language", "id"], False),
    ]
    for name, prompt, args, with_banner in shots:
        text = run_tab(args, a.settings)
        bn = ansi_to_html(banner.render(banner.load_lines(100, 60), 100, True, __version__)) if with_banner else ""
        page = tmp / f"{name}.html"
        page.write_text(terminal_page(prompt, text, bn), encoding="utf-8")
        lines = text.count("\n") + (30 if with_banner else 3)
        shoot(page.as_uri(), out / f"{name}.png", 980, min(1400, 60 + lines * 21))
        print("captured", name)

    # setup wizard, in a scratch folder so no real settings are touched: first without consent (the privacy
    # guard refuses), then with --allow-cloud
    import tempfile
    base = ["setup", "--non-interactive", "--target", "id", "--translator", "codex:default",
            "--reviewer", "claude_code:default"]
    for name, extra in (("02b-privacy-guard", []), ("02-setup", ["--allow-cloud"])):
        with tempfile.TemporaryDirectory() as td:
            text = run_tab(base + extra, str(Path(td) / "settings.yaml")).replace(td, "C:\\Books")
            page = tmp / f"{name}.html"
            page.write_text(terminal_page("tab " + " ".join(a for a in base + extra if a != "--non-interactive"),
                                          text), encoding="utf-8")
            shoot(page.as_uri(), out / f"{name}.png", 980, min(1400, 80 + text.count("\n") * 21))
            print("captured", name)

    # real web dashboard
    env = {**os.environ, "TAB_NO_BANNER": "1", "PYTHONIOENCODING": "utf-8"}
    proc = subprocess.Popen([sys.executable, "-m", "translate_any_book.cli", "--settings", a.settings, "dashboard",
                             "--web", "--port", "8799"], cwd=Path(a.settings).resolve().parent, env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen("http://127.0.0.1:8799/", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        shoot("http://127.0.0.1:8799/", out / "06-dashboard.png", 1200, 900)
        print("captured 06-dashboard")
    finally:
        proc.terminate()
        proc.wait(timeout=10)

    # real exported files
    import pymupdf
    ws = Path(a.settings).resolve().parent
    vaults = sorted((p for p in ws.rglob("00 - Index.md")), key=lambda p: p.stat().st_mtime)
    if vaults:
        vault = vaults[-1].parent
        pdfs = sorted((vault / "formats").glob("*.pdf"))
        if pdfs:
            with pymupdf.open(pdfs[0]) as d:
                d[0].get_pixmap(dpi=90).save(str(out / "10-result-pdf.png"))
            print("captured 10-result-pdf")
        htmls = sorted((vault / "formats").glob("*.html"))
        if htmls:
            shoot(htmls[0].as_uri(), out / "11-result-html.png", 1000, 900)
            print("captured 11-result-html")
    shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
