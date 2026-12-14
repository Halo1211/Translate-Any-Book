"""Layout team for exported Obsidian vaults.

Three layers, all deterministic unless a provider is explicitly supplied:

1. ``audit_markdown`` - ID'd structural checks (LAY001..LAY011).
2. ``fix_markdown`` - safe automatic fixes; no existing word may be removed.
3. ``ai_fix`` - optional AI structure fixer with the legacy word guard; accepted
   answers are cached by the sha256 of the chunk.

``run_layout_team`` ties them together for a whole vault: audit, fix in place
(atomic write + backup under ``.layout-backup/``), optionally AI-fix leftover
chunks, and write ``00 - Layout report.md``.

The ideas are ported from the legacy ``legacy_layout_rules.py`` and
``legacy_tim_layout.py``; the rules here are English-ID'd and self-contained.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from collections import Counter
from pathlib import Path

from .providers import parse_json

RULE_IDS = ("LAY001", "LAY002", "LAY003", "LAY004", "LAY005",
            "LAY006", "LAY007", "LAY008", "LAY009", "LAY010", "LAY011")

REPORT_NOTE = "00 - Layout report.md"
BACKUP_DIR = ".layout-backup"

_WORD = re.compile(r"\w+", re.UNICODE)
_EMBED = re.compile(r"!\[\[([^\]]+)\]\]")
_HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*$")
_EMPTY_HEADING = re.compile(r"^#{1,6}\s*$")
_LIST = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")
_TABLE_ROW = re.compile(r"^\s*\|")
_CODE_ACCIDENT = re.compile(r"^(?:\t| {4,})\S")
_CAPTION = re.compile(r"^\*(?!\*)[^*].*\*\s*$")
_DUP_PREFIX = re.compile(r"^(\w[\w'’.-]*(?:\s+\w[\w'’.-]*){1,5})\s+\1(?=\W|$)", re.IGNORECASE)
_CALLOUT = re.compile(r"^[ \t]*>[ \t]*\[!([^\]]+)\][ \t]*(.*?)[ \t]*$")
_SOURCE_MARKER = re.compile(r"^\s*<!--\s*src:", re.I)
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", ".bmp", ".tif", ".tiff", ".pdf"}


# --------------------------------------------------------------------------------------------- helpers

def _words(text: str) -> Counter:
    """Word multiset used by the safety guards (image embeds are not words)."""
    return Counter(w.lower() for w in _WORD.findall(_EMBED.sub(" ", text)))


def _front_matter_end(lines: list[str]) -> int:
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                return i
    return -1


def _skip_mask(lines: list[str]) -> list[bool]:
    """True for YAML front matter and fenced code blocks (never edited)."""
    skip = [False] * len(lines)
    end = _front_matter_end(lines)
    for i in range(end + 1):
        skip[i] = True
    in_code = False
    for i, line in enumerate(lines):
        if i <= end:
            continue
        stripped = line.lstrip()
        if stripped.startswith(("```", "~~~")):
            skip[i] = True
            in_code = not in_code
        elif in_code:
            skip[i] = True
    return skip


def _prev_nonblank(lines: list[str], index: int) -> int | None:
    j = index - 1
    while j >= 0 and not lines[j].strip():
        j -= 1
    return j if j >= 0 else None


def _next_nonblank(lines: list[str], index: int) -> int | None:
    j = index + 1
    while j < len(lines) and not lines[j].strip():
        j += 1
    return j if j < len(lines) else None


def _note_callout_count(text: str) -> int:
    count = 0
    for line in text.splitlines():
        match = _CALLOUT.match(line)
        if match and match.group(1).strip().lower() == "note":
            count += 1
    return count


def _starts_with_words(text: str, phrase: str) -> bool:
    head = phrase.split()
    body = text.split()
    if not head or len(head) > len(body):
        return False
    norm = lambda tokens: [re.sub(r"^\W+|\W+$", "", t).lower() for t in tokens]  # noqa: E731
    return norm(head) == norm(body[:len(head)])


def _table_cells(row: str) -> list[str]:
    text = row.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|") and not text.endswith("\\|"):
        text = text[:-1]
    return re.split(r"(?<!\\)\|", text)


# --------------------------------------------------------------------------------------------- audit

def audit_markdown(md: str, assets_dir: str | Path | None = None) -> list[dict]:
    """Deterministic layout audit. Returns ``[{rule_id, line, detail}]`` sorted by line.

    ``assets_dir`` (usually the vault root) enables LAY005: an embed whose file is
    missing under that directory is reported as broken.
    """
    lines = md.splitlines()
    skip = _skip_mask(lines)
    findings: list[dict] = []

    def add(rule_id: str, index: int, detail: str) -> None:
        findings.append({"rule_id": rule_id, "line": index + 1, "detail": detail})

    # LAY001 - a blank line splits one list in two.
    for i, line in enumerate(lines):
        if skip[i] or line.strip():
            continue
        if i and not lines[i - 1].strip():
            continue  # report only the first blank line of a run
        prev, nxt = _prev_nonblank(lines, i), _next_nonblank(lines, i)
        if (prev is not None and nxt is not None
                and _LIST.match(lines[prev]) and _LIST.match(lines[nxt])):
            add("LAY001", i, "blank line breaks a list")

    # LAY002 - empty heading ("###" without text).
    for i, line in enumerate(lines):
        if not skip[i] and _EMPTY_HEADING.match(line):
            add("LAY002", i, "empty heading")

    # LAY003 - heading glued to its paragraph / phrase repeated at line start.
    # The first pattern is reported for review only: a paragraph that legitimately
    # starts with the same words as its heading looks exactly like a glued
    # duplicate (finding 54), so nothing is deleted automatically.
    glued_paragraphs: set[int] = set()
    for i, line in enumerate(lines):
        if skip[i]:
            continue
        match = _HEADING.match(line)
        if not match or not match.group(2).strip():
            continue
        heading = match.group(2).strip()
        j = _next_nonblank(lines, i)
        if j is None or skip[j] or _HEADING.match(lines[j]):
            continue
        if lines[j].lstrip().startswith(("![[", "|", ">")):
            continue
        if _starts_with_words(lines[j], heading):
            add("LAY003", i, f'paragraph starts like its heading "{heading}" (check for a glued heading)')
            glued_paragraphs.add(j)
    for i, line in enumerate(lines):
        if skip[i] or i in glued_paragraphs or _HEADING.match(line):
            continue
        if line.lstrip().startswith(("![[", "|", ">")):
            continue
        match = _DUP_PREFIX.match(line)
        if match:
            add("LAY003", i, f'glued duplicate heading "{match.group(1)}"')

    # LAY004 - the same image embed twice in one note.
    seen_embeds: dict[str, int] = {}
    for i, line in enumerate(lines):
        if skip[i]:
            continue
        for match in _EMBED.finditer(line):
            target = match.group(1).split("|")[0].strip()
            if target in seen_embeds:
                add("LAY004", i, f'duplicate image embed "![[{target}]]" '
                                 f"(first on line {seen_embeds[target] + 1})")
            else:
                seen_embeds[target] = i

    # LAY005 - embed points at a file that does not exist in the assets dir.
    if assets_dir is not None:
        base = Path(assets_dir)
        for i, line in enumerate(lines):
            if skip[i]:
                continue
            for match in _EMBED.finditer(line):
                target = match.group(1).split("|")[0].strip()
                if not target or target.startswith(("http://", "https://")):
                    continue
                if Path(target).suffix.lower() not in _IMAGE_SUFFIXES:
                    continue  # note embeds are not assets
                if not (base / target).exists():
                    add("LAY005", i, f'missing asset "{target}"')

    # LAY006 - table rows with a different cell count than the header row.
    i = 0
    while i < len(lines):
        if skip[i] or not _TABLE_ROW.match(lines[i]):
            i += 1
            continue
        block = [i]
        j = i + 1
        while j < len(lines) and not skip[j] and _TABLE_ROW.match(lines[j]):
            block.append(j)
            j += 1
        expected = len(_table_cells(lines[block[0]]))
        for k in block[1:]:
            got = len(_table_cells(lines[k]))
            if got != expected:
                add("LAY006", k, f"table row has {got} cells, expected {expected}")
        i = j

    # LAY007 - 4+ leading spaces outside a list render as an accidental code block.
    for i, line in enumerate(lines):
        if skip[i] or not _CODE_ACCIDENT.match(line) or _LIST.match(line):
            continue
        prev = _prev_nonblank(lines, i)
        if prev is not None and _LIST.match(lines[prev]):
            continue
        add("LAY007", i, "4+ leading spaces outside a list render as code")

    # LAY008 - heading level jump deeper than one.
    previous_level = 1
    for i, line in enumerate(lines):
        if skip[i]:
            continue
        match = _HEADING.match(line)
        if not match:
            continue
        level = len(match.group(1))
        if level > previous_level + 1:
            add("LAY008", i, f"heading level jumps from H{previous_level} to H{level}")
        previous_level = level

    # LAY009 - caption line without an image directly above it.
    for i, line in enumerate(lines):
        if skip[i] or not _CAPTION.match(line):
            continue
        prev = _prev_nonblank(lines, i)
        if prev is None or not lines[prev].lstrip().startswith("![["):
            add("LAY009", i, "caption without an image above it")

    # LAY010 - very long list line (likely several merged list items).
    for i, line in enumerate(lines):
        if not skip[i] and _LIST.match(line) and len(line) > 600:
            add("LAY010", i, f"very long list line ({len(line)} chars)")

    # LAY011 - a box callout has no title, or the source marker/member immediately
    # after its title escaped the blockquote. Keep this deliberately local so
    # ordinary prose and intentional blockquotes are not reclassified.
    for i, line in enumerate(lines):
        if skip[i]:
            continue
        match = _CALLOUT.match(line)
        if not match:
            continue
        if not match.group(2).strip():
            add("LAY011", i, "box broken: empty callout title")
        j = i + 1
        if j >= len(lines) or skip[j] or not lines[j].strip():
            continue
        following = lines[j]
        if _SOURCE_MARKER.match(following) or (
            not following.lstrip().startswith((">", "#", "|", "```", "~~~", "<"))
            and not _LIST.match(following)
        ):
            add("LAY011", j, "box broken: callout member line outside its callout")

    findings.sort(key=lambda f: (f["line"], f["rule_id"]))
    return findings


# ---------------------------------------------------------------------------------------------- fixes

def _fix_lay001(md: str) -> tuple[str, Counter]:
    lines = md.split("\n")
    skip = _skip_mask(lines)
    out: list[str] = []
    for i, line in enumerate(lines):
        if not skip[i] and not line.strip():
            prev, nxt = _prev_nonblank(lines, i), _next_nonblank(lines, i)
            if (prev is not None and nxt is not None and not skip[prev] and not skip[nxt]
                    and _LIST.match(lines[prev]) and _LIST.match(lines[nxt])):
                continue
        out.append(line)
    return "\n".join(out), Counter()


def _fix_lay002(md: str) -> tuple[str, Counter]:
    lines = md.split("\n")
    skip = _skip_mask(lines)
    drop: set[int] = set()
    for i, line in enumerate(lines):
        if skip[i] or not _EMPTY_HEADING.match(line):
            continue
        drop.add(i)
        # do not leave a double blank line behind
        if i and not lines[i - 1].strip() and i + 1 < len(lines) and not lines[i + 1].strip():
            drop.add(i + 1)
    return "\n".join(line for i, line in enumerate(lines) if i not in drop), Counter()


def _fix_lay003(md: str) -> tuple[str, Counter]:
    """Remove a phrase that repeats at the start of one line.

    Only the same-line duplicate ("Abses otak Abses otak akibat ...") has
    structural evidence.  A paragraph that merely starts with the words of the
    heading above it is left alone: "Introduction is the process of joining a
    system." under "# Introduction" is ordinary prose (finding 54).
    """
    lines = md.split("\n")
    skip = _skip_mask(lines)
    lost: Counter = Counter()
    for i, line in enumerate(lines):
        if skip[i] or _HEADING.match(line):
            continue
        if line.lstrip().startswith(("![[", "|", ">")):
            continue
        match = _DUP_PREFIX.match(line)
        if not match:
            continue
        start2 = match.end() - len(match.group(1))
        lost.update(_words(line[start2:match.end()]))
        lines[i] = line[:start2].rstrip() + line[match.end():]
    return "\n".join(lines), lost


def _fix_lay004(md: str) -> tuple[str, Counter]:
    lines = md.split("\n")
    skip = _skip_mask(lines)
    seen: set[str] = set()
    out: list[str] = []
    skip_next_blank = False
    for i, line in enumerate(lines):
        if skip_next_blank and not line.strip():
            skip_next_blank = False
            continue
        skip_next_blank = False
        if skip[i]:
            out.append(line)
            continue
        new = line
        offset = 0
        removed = False
        for match in _EMBED.finditer(line):
            target = match.group(1).split("|")[0].strip()
            if target in seen:
                start, end = match.start() + offset, match.end() + offset
                new = new[:start] + new[end:]
                offset -= match.end() - match.start()
                removed = True
            else:
                seen.add(target)
        if removed:
            new = re.sub(r"[ \t]{2,}", " ", new).rstrip()
            if not new.strip():
                if out and not out[-1].strip():
                    skip_next_blank = True
                continue
        out.append(new)
    return "\n".join(out), Counter()


def _fix_lay007(md: str) -> tuple[str, Counter]:
    lines = md.split("\n")
    skip = _skip_mask(lines)
    out: list[str] = []
    for i, line in enumerate(lines):
        if (not skip[i] and _CODE_ACCIDENT.match(line) and not _LIST.match(line)):
            prev = _prev_nonblank(lines, i)
            if prev is None or not _LIST.match(lines[prev]):
                line = line.lstrip(" \t")
        out.append(line)
    return "\n".join(out), Counter()


def _fix_lay011(md: str) -> tuple[str, Counter]:
    """Repair empty callout labels and pull an immediately escaped member back inside.

    The only added word is the visible fallback title ``Note``. No existing word
    is removed or rewritten; adding a quote marker is purely structural.
    """
    lines = md.split("\n")
    skip = _skip_mask(lines)
    for i, line in enumerate(lines):
        if skip[i]:
            continue
        match = _CALLOUT.match(line)
        if not match:
            continue
        if not match.group(2).strip():
            lines[i] = line.rstrip() + " Note"
        j = i + 1
        if j >= len(lines) or skip[j] or not lines[j].strip():
            continue
        following = lines[j]
        if _SOURCE_MARKER.match(following) or (
            not following.lstrip().startswith((">", "#", "|", "```", "~~~", "<"))
            and not _LIST.match(following)
        ):
            lines[j] = "> " + following.lstrip()
    return "\n".join(lines), Counter()


_FIXERS = {
    "LAY001": _fix_lay001,
    "LAY002": _fix_lay002,
    "LAY003": _fix_lay003,
    "LAY004": _fix_lay004,
    "LAY007": _fix_lay007,
    "LAY011": _fix_lay011,
}
# LAY003 (repeated words) is report-only: layout may change how text looks, never delete words.
_FIX_ORDER = ("LAY001", "LAY002", "LAY004", "LAY007", "LAY011")


def fix_markdown(md: str) -> tuple[str, list[str]]:
    """Apply safe deterministic layout fixes without deleting any existing words.

    Returns ``(fixed_md, applied_rule_ids)``. LAY011 may add the fallback callout
    title ``Note`` when the original title is empty; all original words must stay.
    """
    before = _words(md)
    removed: Counter = Counter()
    allowed_added: Counter = Counter()
    applied: list[str] = []
    text = md
    for rule_id in _FIX_ORDER:
        new, lost = _FIXERS[rule_id](text)
        if new != text:
            applied.append(rule_id)
            removed.update(lost)
            if rule_id == "LAY011":
                allowed_added.update(_words(new) - _words(text))
        text = new
    after = _words(text)
    lost = before - after
    extra = after - before
    assert not lost and not removed, f"layout fix removed words: {dict(lost or removed)}"
    assert not (extra - allowed_added), f"layout fix added unexpected words: {dict(extra - allowed_added)}"
    return text, applied


# ------------------------------------------------------------------------------------------------- AI

_AI_CACHE: dict[str, str] = {}

AI_PROMPT = """You fix ONLY the layout structure of one chunk of an Obsidian markdown note
(translated from a book). Fix list levels and indentation, blank lines that break a list,
standalone heading-like lines, and empty headings. Join sentence fragments that clearly belong together.
Do NOT change, add, remove or translate any word.
Never touch lines containing ![[, lines starting with | or >, or caption lines *...*.
If the chunk is already fine, return it exactly as it is.
Reply with JSON only: {"md": "<fixed chunk>"}"""


def clear_ai_cache() -> None:
    """Forget accepted AI fixes (tests and long-running processes)."""
    _AI_CACHE.clear()


def _word_guard(old: str, new: str) -> bool:
    """True only when *new* keeps every word of *old* in the same order.

    Layout edits must not delete content, even when a heading-like phrase is
    repeated. Any reordering or content change is rejected before it is written.
    """
    old_words = [word.lower() for word in _WORD.findall(_EMBED.sub(" ", old))]
    new_words = [word.lower() for word in _WORD.findall(_EMBED.sub(" ", new))]
    return old_words == new_words


def _protected_lines(md: str) -> list[str]:
    out = []
    for line in md.splitlines():
        stripped = line.strip()
        if "![[" in line or stripped.startswith(("|", ">")) or _CAPTION.match(stripped):
            out.append(line)
    return out


def ai_fix(md_chunk: str, provider, model: str, timeout: int = 120) -> str:
    """Ask a provider for a structure-only rewrite of one chunk.

    The answer is accepted only when the word multiset is unchanged (a glued
    duplicate heading may disappear once) and protected lines are untouched.
    Accepted answers are cached by sha256 of the chunk; anything else returns
    the original chunk.
    """
    key = hashlib.sha256(md_chunk.encode("utf-8")).hexdigest()
    if key in _AI_CACHE:
        return _AI_CACHE[key]
    prompt = AI_PROMPT + "\n\n<<<CHUNK\n" + md_chunk.rstrip("\n") + "\nCHUNK>>>"
    try:
        result = provider.run(model, prompt, timeout)
        answer = parse_json(str(getattr(result, "text", result))).get("md")
    except Exception:  # noqa: BLE001 - a broken AI answer must never break the note
        return md_chunk
    if not isinstance(answer, str) or not answer.strip():
        return md_chunk
    if not _word_guard(md_chunk, answer):
        return md_chunk
    if _protected_lines(md_chunk) != _protected_lines(answer):
        return md_chunk
    _AI_CACHE[key] = answer
    return answer


# ---------------------------------------------------------------------------------------------- vault

def _chunks(text: str, size: int = 40) -> list[str]:
    """Split at blank lines into chunks of roughly ``size`` lines (legacy behaviour)."""
    out: list[str] = []
    current: list[str] = []
    for line in text.split("\n"):
        current.append(line)
        if len(current) >= size and not line.strip():
            out.append("\n".join(current))
            current = []
    if current:
        out.append("\n".join(current))
    return out


_AI_RULES = {"LAY001", "LAY002", "LAY003", "LAY004", "LAY007", "LAY008", "LAY009", "LAY010"}


def _needs_ai(chunk: str) -> bool:
    return any(f["rule_id"] in _AI_RULES for f in audit_markdown(chunk))


def _ai_fix_text(text: str, fixer, budget: int) -> tuple[str, int]:
    out: list[str] = []
    sent = 0
    for chunk in _chunks(text):
        if sent >= budget or not chunk.strip() or not _needs_ai(chunk):
            out.append(chunk)
            continue
        sent += 1
        new = fixer(chunk)
        if new and new != chunk:
            # keep the chunk's own trailing blank lines so the note rejoins exactly
            new = new.rstrip("\n") + chunk[len(chunk.rstrip("\n")):]
        out.append(new or chunk)
    return "\n".join(out), sent


def _make_ai_fixer(ai):
    if ai is None:
        return None
    if isinstance(ai, dict):
        provider = ai.get("provider")
        if provider is None:
            raise ValueError("ai dict needs a 'provider'")
        return lambda chunk: ai_fix(chunk, provider, ai.get("model", ""), int(ai.get("timeout", 120)))
    if hasattr(ai, "run"):
        return lambda chunk: ai_fix(chunk, ai, "", 120)
    if callable(ai):
        return ai
    raise TypeError("ai must be None, a callable, a provider, or a dict with provider/model/timeout")


def _read_note(path: Path) -> tuple[str, str]:
    raw = path.read_bytes().decode("utf-8")
    newline = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n"), newline


def _atomic_write(path: Path, text: str, newline: str = "\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = text if newline == "\n" else text.replace("\n", newline)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".layout-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as handle:
            handle.write(data)
        os.replace(tmp_name, path)
    except BaseException:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _render_report(report: dict) -> str:
    totals = report["totals"]
    lines = ["# Layout report", "",
             f"- Vault: `{Path(report['vault']).name.split('.staging-')[-1].rsplit('-', 1)[0] if '.staging-' in str(report['vault']) else Path(report['vault']).name}`",
             f"- Notes scanned: {totals['notes']}",
             f"- Notes changed: {totals['changed']}",
             f"- AI chunks sent: {totals['ai_chunks']}",
             f"- Remaining findings: {totals['remaining']}", ""]
    box_count = report.get("box_count") or {}
    lines += ["## Box count", ""]
    if not box_count.get("measured"):
        lines += ["- Source box count: not available; box coverage was not measured.", ""]
    else:
        lines.append(f"- Boxes in source: {box_count['source']}")
        lines.append(f"- Boxes in notes: {box_count['notes']}")
        if box_count.get("missing"):
            lines.append(f"- Missing boxes: {box_count['missing']} (reported; not silently omitted)")
        if box_count.get("extra"):
            lines.append(f"- Extra callout boxes in notes: {box_count['extra']}")
        if not box_count.get("missing") and not box_count.get("extra"):
            lines.append("- Box counts match.")
        lines.append("")
    for entry in report["notes"]:
        lines += [f"## {entry['note']}", ""]
        if entry["fixed"]:
            lines.append(f"- Fixed: {', '.join(entry['fixed'])}")
        if entry["ai_chunks"]:
            lines.append(f"- AI chunks: {entry['ai_chunks']}")
        if entry["remaining"]:
            for finding in entry["remaining"]:
                lines.append(f"- {finding['rule_id']} (line {finding['line']}): {finding['detail']}")
        else:
            lines.append("- No remaining findings.")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def run_layout_team(vault_dir: str | Path, *, ai=None, max_ai_chunks: int = 20,
                    source_box_count: int | None = None) -> dict:
    """Audit an exported Obsidian vault, fix notes in place and write the layout report.

    Deterministic fixes always run (atomic writes, the original note is copied to
    ``<vault>/.layout-backup/``). When ``ai`` is given (a provider, a callable
    chunk->chunk, or ``{"provider", "model", "timeout"}``), remaining flagged
    chunks are offered to it, at most ``max_ai_chunks`` requests. When supplied,
    ``source_box_count`` is compared with Obsidian note callouts and reported.
    """
    vault = Path(vault_dir)
    if not vault.is_dir():
        raise NotADirectoryError(str(vault))
    backup_root = vault / BACKUP_DIR
    fixer = _make_ai_fixer(ai)
    ai_left = max(0, int(max_ai_chunks))
    entries: list[dict] = []
    totals = Counter()

    notes = sorted(p for p in vault.rglob("*.md")
                   if p.name != REPORT_NOTE and backup_root not in p.parents)
    for note in notes:
        rel = note.relative_to(vault).as_posix()
        original, newline = _read_note(note)
        text = original
        applied: list[str] = []
        for _ in range(3):
            fixed, rules = fix_markdown(text)
            applied.extend(rules)
            if fixed == text:
                break
            text = fixed
        ai_sent = 0
        if fixer is not None and ai_left > 0:
            text, ai_sent = _ai_fix_text(text, fixer, ai_left)
            ai_left -= ai_sent
        remaining = audit_markdown(text, assets_dir=vault)
        changed = text != original
        if changed:
            backup = backup_root / rel
            backup.parent.mkdir(parents=True, exist_ok=True)
            if not backup.exists():  # keep the first/original copy across runs
                shutil.copy2(note, backup)
            _atomic_write(note, text, newline)
        entries.append({"note": rel, "fixed": sorted(set(applied)), "ai_chunks": ai_sent,
                        "changed": changed, "remaining": remaining})
        totals["changed"] += int(changed)
        totals["remaining"] += len(remaining)
        totals["ai_chunks"] += ai_sent

    report = {"vault": str(vault),
              "notes": entries,
              "box_count": {
                  "measured": source_box_count is not None,
                  "source": int(source_box_count) if source_box_count is not None else None,
                  "notes": sum(
                      _note_callout_count((vault / Path(entry["note"])).read_text(
                          encoding="utf-8", errors="replace"
                      )) for entry in entries
                      if entry["note"].lower().endswith(".md")
                      and "formats/" not in entry["note"].replace("\\", "/").lower()
                  ),
                  "missing": 0,
                  "extra": 0,
              },
              "totals": {"notes": len(entries), "changed": totals["changed"],
                          "remaining": totals["remaining"], "ai_chunks": totals["ai_chunks"]}}
    if report["box_count"]["measured"]:
        delta = report["box_count"]["source"] - report["box_count"]["notes"]
        report["box_count"]["missing"] = max(0, delta)
        report["box_count"]["extra"] = max(0, -delta)
        if delta:
            report["totals"]["remaining"] += 1
    _atomic_write(vault / REPORT_NOTE, _render_report(report), "\n")
    return report
