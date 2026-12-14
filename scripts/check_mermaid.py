#!/usr/bin/env python3
"""Validate Mermaid fenced blocks in Markdown files using only the standard library."""

from __future__ import annotations

import re
import sys
from pathlib import Path

MERMAID_FENCE = re.compile(r"^\s*```mermaid\s*$", re.IGNORECASE)
OPEN_FENCE = re.compile(r"^\s*```")
VALID_STARTS = ("flowchart", "stateDiagram-v2", "sequenceDiagram")
PAIRS = {")": "(", "]": "[", "}": "{"}


def check_block(lines: list[str], path: Path, start_line: int) -> list[str]:
    errors: list[str] = []
    body = [line.rstrip("\r\n") for line in lines]
    first = next((line.strip() for line in body if line.strip()), "")
    if not any(first.startswith(prefix) for prefix in VALID_STARTS):
        errors.append(f"{path}:{start_line}: Mermaid block must start with flowchart, stateDiagram-v2, or sequenceDiagram")

    stack: list[tuple[str, int, int]] = []
    in_quote = False
    quote_line = quote_col = 0
    for row, line in enumerate(body, start_line + 1):
        i = 0
        while i < len(line):
            char = line[i]
            if char == "\\":
                i += 2
                continue
            if char == '"':
                if in_quote:
                    in_quote = False
                else:
                    in_quote = True
                    quote_line, quote_col = row, i + 1
                i += 1
                continue
            if in_quote:
                i += 1
                continue
            if char == "%" and line[i:i + 2] == "%%":
                break
            if char in "([{":
                stack.append((char, row, i + 1))
            elif char in ")]}":
                if not stack or stack[-1][0] != PAIRS[char]:
                    errors.append(f"{path}:{row}:{i + 1}: unbalanced or mismatched bracket {char}")
                else:
                    stack.pop()
            i += 1
    if in_quote:
        errors.append(f"{path}:{quote_line}:{quote_col}: unbalanced double quote")
    for bracket, row, col in stack:
        errors.append(f"{path}:{row}:{col}: unclosed bracket {bracket}")
    return errors


def check_file(path: Path) -> list[str]:
    try:
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    except (OSError, UnicodeError) as exc:
        return [f"{path}: cannot read: {exc}"]
    errors: list[str] = []
    i = 0
    while i < len(lines):
        if not MERMAID_FENCE.match(lines[i]):
            i += 1
            continue
        start = i + 1
        i += 1
        body: list[str] = []
        while i < len(lines) and not OPEN_FENCE.match(lines[i]):
            body.append(lines[i])
            i += 1
        if i >= len(lines):
            errors.append(f"{path}:{start}: unclosed Mermaid code fence")
            errors.extend(check_block(body, path, start))
            break
        errors.extend(check_block(body, path, start))
        i += 1
    return errors


def repository_root() -> Path:
    """The repository root: the ``scripts`` folder's parent, not ``scripts``."""
    return Path(__file__).resolve().parents[1]


def collect_markdown(root: Path) -> list[Path]:
    root = Path(root)
    skip = {".git", "private", "workspace", "books", "node_modules", "build", "dist"}
    return sorted(path for path in root.rglob("*.md")
                  if not skip.intersection(path.relative_to(root).parts)
                  and not any(part.startswith(".venv") for part in path.relative_to(root).parts))


def validate(root: Path) -> int:
    """Check every Markdown file under *root*; return the process exit code."""
    root = Path(root)
    files = collect_markdown(root)
    if not files:
        print(f"FAILED: no Markdown file found under {root} - wrong root?")
        return 1
    errors = [error for path in files for error in check_file(path)]
    if errors:
        print("\n".join(errors))
        print(f"FAILED: {len(errors)} Mermaid validation error(s) in {len(files)} Markdown file(s)")
        return 1
    blocks = 0
    for path in files:
        try:
            blocks += sum(1 for line in path.read_text(encoding="utf-8").splitlines()
                          if MERMAID_FENCE.match(line))
        except (OSError, UnicodeError):
            pass
    print(f"OK: {blocks} Mermaid block(s) in {len(files)} Markdown file(s); valid starts and balanced brackets/quotes.")
    return 0


def main(argv=None) -> int:
    """``main()`` checks the repository; ``main([root])`` checks another tree."""
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) > 1:
        print("usage: check_mermaid.py [repository root]")
        return 2
    root = Path(argv[0]).resolve() if argv else repository_root()
    return validate(root)


if __name__ == "__main__":
    sys.exit(main())
