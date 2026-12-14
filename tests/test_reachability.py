"""Every public function in the package must be reachable from a `tab` command.

A feature that is written and unit-tested but never called by the program is a skipped feature.
This test fails when new code is added without being wired in. PENDING lists the features that are
being wired now; it may only shrink. Entries in INTENTIONAL are helpers used by tests or tools on purpose."""
import ast
import collections
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "src" / "translate_any_book"

PENDING = {
    "assets.place_assets", "checks.ocr_junk", "enrich.audit_emphasis", "enrich.summarize_sections",
    "ocr_quality.cross_check", "ocr_quality.figure_text", "ocr_quality.patch_numbers",
    "ocr_quality.rapidocr_engine", "ocr_quality.read_numbers", "ocr_quality.render_figure_text",
    "settings_tools.book_overrides", "settings_tools.effective", "tables.render_colspan",
    "tables.repair_tables", "tables.review_table_with_ai",
}
INTENTIONAL = {
    "layout_team.clear_ai_cache", "layout_visual.clear_cache", "safeio.sha256_file",
    "layout_visual.render_note", "enrich.polish_sample", "enrich.severe",
}


def _unreachable():
    defs, refs = {}, collections.defaultdict(set)
    for f in sorted(ROOT.rglob("*.py")):
        mod = f.stem
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                key = f"{mod}.{node.name}"
                defs[key] = node
                for n in ast.walk(node):
                    if isinstance(n, ast.Name):
                        refs[key].add(n.id)
                    elif isinstance(n, ast.Attribute):
                        refs[key].add(n.attr)
                    elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.isidentifier():
                        refs[key].add(n.value)
        top = set()
        for node in tree.body:
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                for n in ast.walk(node):
                    if isinstance(n, ast.Name):
                        top.add(n.id)
                    elif isinstance(n, ast.Attribute):
                        top.add(n.attr)
        refs[f"{mod}.<module>"] = top
    by_name = collections.defaultdict(list)
    for k in defs:
        by_name[k.split(".", 1)[1]].append(k)
    seen, todo = set(), [k for k in refs if k.endswith(".<module>")] + [k for k in defs if k.startswith("cli.")]
    while todo:
        k = todo.pop()
        if k in seen:
            continue
        seen.add(k)
        for name in refs.get(k, ()):
            todo += by_name.get(name, [])
        if k in defs and isinstance(defs[k], ast.ClassDef):
            todo += [f"{k.split('.')[0]}.{n.name}" for n in defs[k].body
                     if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
    return {k for k in defs if k not in seen and not k.split(".", 1)[1].startswith("_")}


def test_every_public_function_is_used_by_the_program():
    unused = _unreachable() - PENDING - INTENTIONAL
    assert not unused, f"written but never called by any tab command (wire it in): {sorted(unused)}"


def test_pending_list_only_shrinks():
    stale = PENDING - _unreachable()
    assert not stale, f"now wired in, remove from PENDING: {sorted(stale)}"
