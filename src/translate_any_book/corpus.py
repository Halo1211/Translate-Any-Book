"""Bounded corpus orchestration built from the normal TAB job commands."""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from types import SimpleNamespace

SUPPORTED = {".pdf", ".epub", ".docx", ".html", ".htm", ".md", ".markdown", ".txt"}


def discover(root: Path, reference_patterns: list[str]) -> tuple[list[Path], list[dict]]:
    """Find supported books and explicitly report configured reference-only exclusions."""
    patterns = [re.compile(p, re.I) for p in reference_patterns]
    books, skipped = [], []
    for path in sorted(p for p in root.rglob("*") if p.is_file() and p.suffix.lower() in SUPPORTED):
        relative = path.relative_to(root).as_posix()
        matching = [p.pattern for p in patterns if p.search(relative)]
        if matching:
            skipped.append({"path": relative, "reason": "matched reference-only pattern",
                            "patterns": matching})
        else:
            books.append(path)
    return books, skipped


def _job_for_source(db, path: Path):
    wanted = str(path.resolve()).casefold()
    return next((job for job in db.jobs()
                 if str(Path(job.get("source_path") or "").resolve()).casefold() == wanted), None)


def _run_one(path: Path, settings_path: str | None, redo: bool) -> dict:
    """Run the same CLI stages a person would: start, coverage audit, language audit, then export."""
    from . import cli

    start = SimpleNamespace(
        settings=settings_path, book=str(path), redo=redo, allow_retranslate=False, limit=None,
        chapters=None, yes=True, export=False, json=False, quiet=True,
    )
    start_code = cli.cmd_start(start)
    settings = cli._settings(SimpleNamespace(settings=settings_path))
    db = cli._ledger(settings)
    try:
        job = _job_for_source(db, path)
        if job is None:
            return {"path": str(path), "status": "failed", "stage": "start",
                    "exit_code": start_code, "error": "no job was recorded"}
        result = {"path": str(path), "job": job["id"], "title": job["title"], "start_exit": start_code}
        if start_code != cli.EXIT_OK or db.job(job["id"])["state"] != "translated":
            result.update(status="failed", stage="translation")
            return result

        coverage_code = cli.cmd_coverage(SimpleNamespace(settings=settings_path, job=job["id"], json=True, quiet=True))
        result["coverage_exit"] = coverage_code
        if coverage_code != cli.EXIT_OK:
            result.update(status="failed", stage="coverage")
            return result

        audit_code = cli.cmd_audit(SimpleNamespace(settings=settings_path, job=job["id"], sample=30,
                                                   json=True, quiet=True))
        result["audit_exit"] = audit_code
        if audit_code != cli.EXIT_OK:
            result.update(status="failed", stage="audit")
            return result

        export_code = cli.cmd_export(SimpleNamespace(
            settings=settings_path, job=job["id"], out=None, allow_unverified=False, format=None,
            split=None, bilingual=False, json=True, quiet=True,
        ))
        result["export_exit"] = export_code
        result["status"] = "complete" if export_code == cli.EXIT_OK else "failed"
        if export_code != cli.EXIT_OK:
            result["stage"] = "export"
        return result
    finally:
        db.close()


def run(root: Path, settings, settings_path: str | None, redo: bool = False) -> dict:
    """Process eligible jobs with bounded concurrency, then merge only successful sibling books."""
    from . import cli

    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"corpus folder does not exist: {root}")
    cfg = settings.data["corpus"]
    if not cfg.get("enabled"):
        raise ValueError("corpus runs are disabled; enable with `tab config set corpus.enabled true`")
    books, skipped = discover(root, cfg.get("reference_patterns") or [])
    results = []
    with ThreadPoolExecutor(max_workers=int(cfg.get("max_workers") or 1)) as pool:
        futures = {pool.submit(_run_one, path, settings_path, redo): path for path in books}
        for future in as_completed(futures):
            path = futures[future]
            try:
                results.append(future.result())
            except Exception as exc:  # an unexpected book failure must not stop sibling books
                results.append({"path": str(path), "status": "failed", "stage": "exception",
                                "error": f"{type(exc).__name__}: {exc}"[:300]})
    results.sort(key=lambda item: item["path"])

    merges = []
    if cfg.get("auto_merge", True):
        groups: dict[Path, list[dict]] = {}
        for result in results:
            groups.setdefault(Path(result["path"]).parent, []).append(result)
        db = cli._ledger(settings)
        for folder, members in sorted(groups.items(), key=lambda item: str(item[0])):
            if len(members) < 2:
                continue
            if any(m["status"] != "complete" or not m.get("job") for m in members):
                merges.append({"folder": str(folder), "jobs": [m.get("job") for m in members if m.get("job")],
                               "status": "skipped", "reason": "not every eligible book completed its audit and export"})
                continue
            complete = members
            merge_args = SimpleNamespace(
                settings=settings_path, jobs=[m["job"] for m in complete],
                title=folder.name or root.name, format="obsidian", split="book", out=None, json=True, quiet=True,
            )
            code = cli.cmd_merge(merge_args)
            merges.append({"folder": str(folder), "jobs": merge_args.jobs, "exit_code": code,
                           "status": "complete" if code == cli.EXIT_OK else "failed"})
        db.close()

    return {
        "root": str(root), "discovered": len(books), "skipped": skipped, "books": results,
        "merges": merges, "failed": sum(book["status"] != "complete" for book in results),
    }
