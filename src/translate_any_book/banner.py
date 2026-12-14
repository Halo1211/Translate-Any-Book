"""Startup banner. Printed once per interactive start, to stderr, never in workers or JSON mode."""
from __future__ import annotations

import os
import shutil
import sys
from importlib import resources
from typing import TextIO

COMPACT = "TRANSLATE ANY BOOK | One universe. Every book. Every language."
# gold -> magenta -> violet -> cyan (xterm-256)
COLORS = (220, 214, 208, 203, 207, 171, 135, 99, 75, 39, 45)


VARIANTS = ("banner_large.txt", "banner_medium.txt", "banner_compact.txt")


def _read_asset(name: str) -> list[str] | None:
    try:
        text = resources.files("translate_any_book").joinpath(f"assets/{name}").read_text(encoding="utf-8")
        return text.rstrip("\n").splitlines()
    except (OSError, FileNotFoundError, ModuleNotFoundError):
        return None


def load_lines(width: int = 200, height: int = 100) -> list[str]:
    """The largest banner that fits the terminal (columns, and rows so the art never scrolls the prompt away):
    crest + title (66 cols, 26 rows) -> medium crest (51 cols) -> compact (31 cols) -> one line."""
    for name in VARIANTS:
        lines = _read_asset(name)
        if not lines:
            continue
        widest = max((len(l) for l in lines), default=0)
        if widest <= width and len(lines) + 4 <= height:
            return lines
    return [COMPACT] if width >= len(COMPACT) else ["TRANSLATE ANY BOOK"]


def color_supported(stream: TextIO, env: dict | None = None) -> bool:
    env = os.environ if env is None else env
    if "NO_COLOR" in env or env.get("TERM") == "dumb":
        return False
    if not getattr(stream, "isatty", lambda: False)():
        return False
    if os.name == "nt":
        # Windows Terminal / VS Code / ANSICON support VT; classic conhost may not.
        return bool(env.get("WT_SESSION") or env.get("ANSICON") or env.get("TERM_PROGRAM")
                    or env.get("ConEmuANSI") == "ON")
    return True


def render(lines: list[str], width: int, use_color: bool, version: str = "") -> str:
    widest = max((len(l) for l in lines), default=0)
    if width < widest:
        lines = ["TRANSLATE ANY BOOK", "One universe. Every book. Every language."] if width >= 42 else ["TRANSLATE ANY BOOK"]
    out = []
    n = max(len(lines), 1)
    for i, line in enumerate(lines):
        if use_color and line.strip():
            c = COLORS[min(i * len(COLORS) // n, len(COLORS) - 1)]
            out.append(f"\x1b[38;5;{c}m{line}\x1b[0m")
        else:
            out.append(line)
    if version:
        out.append(f"v{version}".center(min(width, widest or width)).rstrip())
    return "\n".join(out) + "\n"


def show_banner(*, enabled: bool = True, color: bool = True, version: str = "",
                stream: TextIO | None = None, force: bool = False) -> bool:
    """Return True if printed. Skips non-TTY streams unless force=True (tests)."""
    stream = sys.stderr if stream is None else stream
    if not enabled or os.environ.get("TAB_NO_BANNER") or os.environ.get("TAB_WORKER"):
        return False
    if not force and not getattr(stream, "isatty", lambda: False)():
        return False
    size = shutil.get_terminal_size(fallback=(80, 24))
    use_color = color and color_supported(stream)
    stream.write(render(load_lines(size.columns, size.lines), size.columns, use_color, version))
    stream.flush()
    return True
