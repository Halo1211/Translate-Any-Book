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
import re
import shutil
import subprocess
import sys
import tempfile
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
                    "--disable-background-networking", "--disable-component-update", "--no-default-browser-check",
                    f"--window-size={width},{height}", f"--screenshot={png}", url],
                   check=True, capture_output=True, timeout=120)


# TAB commands are shown in the window that "Open-TAB.cmd" opens (prompt "TAB>"), exactly as the guide tells
# people to use it; other programs are shown in a normal terminal.
TAB_PROMPT, TAB_TITLE = "TAB&gt;", "Translate Any Book"
OS_PROMPT, OS_TITLE = "PS C:\\&gt;", "Windows PowerShell"


def terminal_page(prompt: str, output: str, banner: str = "", *, ps: str = TAB_PROMPT, title: str = TAB_TITLE) -> str:
    body = (f'<pre class="banner">{banner}</pre>' if banner else "") + \
        f'<pre><span class="p">{ps}</span> <span class="c">{html.escape(prompt)}</span>\n' \
        f'{html.escape(output.rstrip())}</pre>'
    return ("<!doctype html><meta charset=utf-8><style>"
            "body{margin:0;background:#1e1e2e;font:15px/1.35 Consolas,'Cascadia Mono',monospace;color:#e6e6e6}"
            ".bar{background:#2d2d3f;color:#aaa;padding:6px 12px;font:13px Segoe UI,sans-serif}"
            "pre{margin:0;padding:14px 18px;white-space:pre-wrap}.p{color:#7fd88f}.c{color:#ffd479}"
            ".banner{padding-bottom:0}</style>"
            f'<div class="bar">{html.escape(title)}</div>{body}')


def terminal_session(steps: list[tuple[str, str]], *, ps: str = TAB_PROMPT, title: str = TAB_TITLE) -> str:
    """Several commands and their real output in one terminal picture."""
    body = "".join(f'<span class="p">{ps}</span> <span class="c">{html.escape(cmd)}</span>\n'
                   f'{html.escape(out.rstrip())}\n' for cmd, out in steps)
    page = terminal_page("", "", ps=ps, title=title)
    return page[:page.index("<pre>")] + f"<pre>{body}</pre>"


def mask(text: str) -> str:
    """Never publish the capturing user's paths or account name."""
    for source, replacement in ((ROOT, "<project>"), (Path.home(), "<home>")):
        for variant in (str(source), source.as_posix()):
            text = re.sub(re.escape(variant), lambda _: replacement, text, flags=re.IGNORECASE)
    return re.sub(r"\b" + re.escape(Path.home().name) + r"\b", "you", text, flags=re.IGNORECASE)


def run_cmd(argv: list[str], cwd: Path | None = None, timeout: int = 900) -> str:
    exe = shutil.which(argv[0]) or argv[0]
    p = subprocess.run([exe, *argv[1:]], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       cwd=cwd, timeout=timeout, stdin=subprocess.DEVNULL,
                       env={**os.environ, "TAB_NO_BANNER": "1", "NO_COLOR": "1", "PYTHONIOENCODING": "utf-8"})
    return mask(p.stdout + p.stderr)


def capture_prerequisites(out: Path, tmp: Path) -> None:
    """00: the AI tools and helpers, checked with their own version commands (real output of this computer)."""
    steps = []
    for argv in (["node", "--version"], ["git", "--version"], ["python", "--version"], ["claude", "--version"],
                 ["codex", "--version"], ["opencode", "--version"], ["hermes", "--version"]):
        if shutil.which(argv[0]):
            steps.append((" ".join(argv), run_cmd(argv, timeout=60).strip().splitlines()[0]))
    page = tmp / "00-tool-versions.html"
    page.write_text(terminal_session(steps, ps=OS_PROMPT, title=OS_TITLE), encoding="utf-8")
    shoot(page.as_uri(), out / "00-tool-versions.png", 980, 70 + len(steps) * 44)
    print("captured 00-tool-versions")


def capture_install(out: Path, tmp: Path) -> None:
    """00b: the real TAB installer, run in a clean copy of this repository (nothing outside that copy changes)."""
    import tempfile
    if os.name != "nt":
        return
    with tempfile.TemporaryDirectory() as td:
        copy = Path(td) / "Translate-Any-Book"
        files = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        for rel in files.splitlines():
            if not (ROOT / rel).is_file():      # deleted in the working tree (e.g. pictures being re-made)
                continue
            dst = copy / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / rel, dst)
        text = run_cmd(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "install.ps1",
                        "-NoWizard"], cwd=copy)
        for variant in (str(copy), mask(str(copy))):
            text = text.replace(variant, "C:\\Books\\Translate-Any-Book")
        text = "\n".join(l for l in text.splitlines() if "notice]" not in l)
        page = tmp / "00-install.html"
        page.write_text(terminal_session([("powershell -ExecutionPolicy Bypass -File install.ps1 -NoWizard", text)],
                                         ps="PS C:\\Books\\Translate-Any-Book&gt;", title=OS_TITLE), encoding="utf-8")
        shoot(page.as_uri(), out / "00-install.png", 980, min(1500, 90 + text.count("\n") * 21))
        print("captured 00-install")
        # 00c: what a double-click on Open-TAB.cmd shows, followed by a first command typed by the user
        p = subprocess.run(["cmd.exe", "/c", str(copy / "Open-TAB.cmd")], input="tab --version\nexit\n",
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120,
                           env={**os.environ, "TAB_NO_BANNER": "1"})
        window = mask(p.stdout).replace(str(copy), "C:\\Books\\Translate-Any-Book").rstrip()
        window = window.rsplit("TAB>", 1)[0].rstrip() + "\nTAB> "      # drop the final 'exit'
        page = tmp / "00-open-tab.html"
        page.write_text(terminal_page("", "", ps="", title=TAB_TITLE).replace(
            '<pre><span class="p"></span> <span class="c"></span>\n</pre>',
            f"<pre>{html.escape(window)}</pre>"), encoding="utf-8")
        shoot(page.as_uri(), out / "00-open-tab.png", 760, 70 + window.count("\n") * 21)
        print("captured 00-open-tab")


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
    parent = Path(settings).resolve().parent
    text = p.stdout + p.stderr
    for variant in (str(parent), parent.as_posix()):
        text = re.sub(re.escape(variant), "<demo>", text, flags=re.IGNORECASE)
    return mask(text)


def capture_setup(out: Path, tmp: Path) -> None:
    base = ["setup", "--non-interactive", "--target", "id", "--profile", "balanced",
            "--translator", "claude_code:claude-opus-5",
            "--reviewer", "opencode:opencode/deepseek-v4.1-flash-free",
            "--reviewer2", "codex:gpt-6-luna", "--judge", "claude_code:claude-opus-5",
            "--vision", "codex:gpt-6-luna", "--layout", "opencode:opencode/deepseek-v4.1-flash-free",
            "--ocr-engine", "rapidocr", "--doclayout"]
    for name, extra in (("02b-privacy-guard", []), ("02-setup", ["--allow-cloud"])):
        with tempfile.TemporaryDirectory() as td:
            args = base + extra
            text = run_tab(args, str(Path(td) / "settings.yaml"))
            page = tmp / f"{name}.html"
            page.write_text(terminal_page("tab " + " ".join(args), text), encoding="utf-8")
            shoot(page.as_uri(), out / f"{name}.png", 1050, min(1400, 165 + text.count("\n") * 22))
            print("captured", name)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--settings", required=True)
    ap.add_argument("--out", default=str(ROOT / "docs" / "images"))
    a = ap.parse_args()
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    scratch = tempfile.TemporaryDirectory(prefix="tab-guide-")
    tmp = Path(scratch.name)
    sys.path.insert(0, str(ROOT / "src"))
    from translate_any_book import __version__, banner

    capture_prerequisites(out, tmp)
    capture_install(out, tmp)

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

    # where the results are: the real output folder of this run, as a folder tree
    import json as _json
    out_dir = None
    status = run_tab(["--json", "status"], a.settings)
    ws = Path(a.settings).resolve().parent
    for cand in sorted((ws.glob("*/output/*")), key=lambda p: p.stat().st_mtime, reverse=True):
        if (cand / "manifest.json").is_file():
            out_dir = cand
            break
    if out_dir:
        rel_root = "workspace\\output\\" + out_dir.name
        lines = [rel_root]

        def walk(d: Path, prefix: str) -> None:
            items = sorted([p for p in d.iterdir() if not p.name.startswith(".")],
                           key=lambda p: (p.is_file(), p.name.lower()))
            for i, p in enumerate(items):
                last = i == len(items) - 1
                lines.append(prefix + ("└── " if last else "├── ") + p.name + ("\\" if p.is_dir() else ""))
                if p.is_dir():
                    walk(p, prefix + ("    " if last else "│   "))
        walk(out_dir, "")
        text = "\n".join(lines)
        page = tmp / "12-output-folder.html"
        page.write_text(terminal_page("tab open", "Opening C:\\Books\\Translate-Any-Book\\" + rel_root +
                                      "\n\nWhat is inside that folder:\n" + text), encoding="utf-8")
        shoot(page.as_uri(), out / "12-output-folder.png", 980, 110 + len(lines) * 21)
        print("captured 12-output-folder")

    # setup wizard, in a scratch folder so no real settings are touched: first without consent (the privacy
    # guard refuses), then with --allow-cloud
    capture_setup(out, tmp)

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
    scratch.cleanup()


if __name__ == "__main__":
    main()
