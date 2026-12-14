"""The documentation must match the program: commands, options, presets, pictures and the generated reference."""
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from translate_any_book import cli  # noqa: E402
from translate_any_book.settings_tools import ALL_PRESETS as PRESETS  # noqa: E402

# Task handoff files are not product documentation and can contain findings for commands intentionally not yet
# implemented. Keep checking every maintained project document.
_HANDOFF_FILES = {"TASK.md", "FINDINGS.md", "FIX_REPORT.md"}
DOCS = sorted([p for p in [*ROOT.glob("*.md"), *(ROOT / "docs").glob("*.md"),
                           *(ROOT / "docs").glob("id/*.md")] if p.name not in _HANDOFF_FILES])


def _subcommands():
    parser = cli.build_parser()
    sub = next(a for a in parser._actions if a.__class__.__name__ == "_SubParsersAction")
    return sub.choices


def _code_spans(text):
    for block in re.findall(r"```[^\n]*\n(.*?)```", text, re.S):
        yield from block.splitlines()
    yield from re.findall(r"`([^`\n]+)`", text)


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_tab_command_and_option_in_the_docs_exists(doc):
    subs = _subcommands()
    problems = []
    for line in _code_spans(doc.read_text(encoding="utf-8")):
        line = line.split("#", 1)[0]
        for m in re.finditer(r"(?:^|\s|\.\\|\./)tab(?:\.cmd)?\s+((?:--?[\w-]+(?:\s+\S+)?\s+)*)([a-z][a-z-]*)\b([^|;&]*)", line):
            cmd, rest = m.group(2), m.group(3)
            if cmd not in subs:
                problems.append(f"unknown command: tab {cmd}")
                continue
            known = {o for a in subs[cmd]._actions for o in a.option_strings} | {"--settings", "--json",
                                                                                   "--no-banner", "--no-color"}
            for opt in re.findall(r"(?<![\w-])(--[a-z][\w-]*)", rest):
                if opt not in known:
                    problems.append(f"unknown option for tab {cmd}: {opt}")
            if cmd == "config":
                pm = re.match(r"\s*preset\s+([a-z|]+)", rest)
                if pm:
                    problems += [f"unknown preset {p}" for p in pm.group(1).split("|") if p not in PRESETS]
    assert not problems, f"{doc.name}: {sorted(set(problems))}"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_picture_and_local_link_exists(doc):
    text = doc.read_text(encoding="utf-8")
    missing = []
    targets = re.findall(r"\]\(([^)#\s]+)(?:#[^)]*)?\)", text) + \
        [t.split("#")[0] for t in re.findall(r'(?:href|src)="([^"]+)"', text)]
    for target in filter(None, targets):
        if re.match(r"[a-z]+:", target):
            continue
        if not (doc.parent / target).exists():
            missing.append(target)
    assert not missing, f"{doc.name}: missing {missing}"


def test_settings_reference_is_up_to_date():
    import gen_settings_doc
    assert (ROOT / "docs" / "SETTINGS.md").read_text(encoding="utf-8") == gen_settings_doc.render(), \
        "run: python scripts/gen_settings_doc.py"
