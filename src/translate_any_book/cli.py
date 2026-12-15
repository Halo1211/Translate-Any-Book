"""`tab` / `translate-any-book` command line. Exit codes: 0 ok, 1 error, 2 invalid config/usage,
3 paused/budget/needs human, 4 book gate failed."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from . import __version__, config
from .banner import show_banner

EXIT_OK, EXIT_ERR, EXIT_CONFIG, EXIT_PAUSED, EXIT_GATE = 0, 1, 2, 3, 4


def out(args, obj, human: str | None = None):
    if getattr(args, "quiet", False):
        return None
    if getattr(args, "json", False):
        print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))
    else:
        print(human if human is not None else json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _settings(args):
    if args.settings and not Path(args.settings).is_file():
        raise config.ConfigError(f"the settings file {args.settings} does not exist. Check the name, or create it "
                                 f"with: tab setup --settings \"{args.settings}\"")
    return config.load(args.settings)


def _ledger(s):
    from .ledger import Ledger
    return Ledger(s.workspace / "state" / "tab.sqlite3")


def _resolve_job(db, ref: str | None):
    jobs = db.jobs()
    if not jobs:
        raise SystemExit("No jobs yet. Start one with: tab start <book file>")
    if not ref:
        return jobs[0]["id"]
    exact = [j for j in jobs if j["id"] == ref]
    if exact:
        return exact[0]["id"]
    prefixed = [j for j in jobs if j["id"].startswith(ref)]
    titled = [j for j in jobs if (j["title"] or "").casefold() == ref.casefold()]
    matches = prefixed + [j for j in titled if j not in prefixed]
    if len(matches) == 1:
        return matches[0]["id"]
    if not matches:
        raise SystemExit(f"job '{ref}' not found. Run `tab status` to list jobs.")
    listing = "\n".join(f"  {j['id']}  {j['title'] or ''}".rstrip() for j in matches)
    raise SystemExit(f"job '{ref}' matches {len(matches)} jobs; use the full job id:\n{listing}")


# --------------------------------------------------------------------------------------------- commands

def cmd_setup(args):
    from .wizard import run_wizard
    return run_wizard(args)


def cmd_doctor(args):
    from .hardware import scan
    from .providers import detect_installed
    s = _settings(args)
    hardware = scan()
    from .ocr_engines import inspect_engines, mineru_setup_commands, rapidocr_setup_command
    ocr_engines = inspect_engines(hardware=hardware, config=s.data.get("extraction", {}))
    mineru_commands = mineru_setup_commands()
    rapidocr_command = rapidocr_setup_command()
    rep = {"version": __version__, "python": sys.version.split()[0], "settings": str(s.path) if s.path else None,
           "settings_problems": config.validate(s), "hardware": hardware, "harnesses": detect_installed(),
           "ocr_engines": ocr_engines, "mineru_setup_commands": mineru_commands,
           "rapidocr_setup_command": rapidocr_command,
           "workspace": str(s.workspace)}
    if args.json:
        return out(args, rep) or EXIT_OK
    print(f"Translate Any Book {__version__}  (Python {rep['python']})")
    print(f"Settings : {rep['settings'] or 'none yet - run: tab setup'}")
    print(f"Workspace: {rep['workspace']}")
    hw = rep["hardware"]
    print(f"Hardware : {hw['cpu_cores']} CPU cores, RAM {hw['ram_total_gb']} GB, "
          f"GPU {', '.join(g['name'] + ' ' + str(g.get('vram_gb')) + ' GB' for g in hw['gpus']) or 'none detected'}")
    print(f"Suggested profile: {hw['suggested_profile']}  ({hw['why']})")
    print("OCR engines:")
    for engine in ("mineru", "ollama", "rapidocr"):
        info = ocr_engines[engine]
        installed = "installed" if info.get("installed") else "not installed"
        model = "model present" if info.get("model_present") else (
            "model status n/a" if info.get("model_present") is None else "model missing")
        print(f"  {engine:<9} {installed}; {model}; GPU {info.get('gpu_gb') or 0:g} GB")
        if engine == "rapidocr":
            package = info.get("package") or "none detected"
            model_name = info.get("model") or "none"
            print(f"            package/model: {package} / {model_name}")
    print(f"Recommended OCR: {ocr_engines['recommended']} ({ocr_engines['reason']})")
    print("RapidOCR English/Latin setup (recommended):")
    print("  Install the local English model and dictionary as described in docs/INSTALL.md.")
    print(f"  {rapidocr_command}")
    print("MinerU 4 local setup (download models before use):")
    for command in mineru_commands:
        print(f"  {command}")
    print("  TAB disables MinerU telemetry automatically before each MinerU OCR run.")
    print("AI tools on this computer:")
    support = {"verified": "tested with TAB", "untested": "may work, not tested with TAB yet",
               "experimental": "experimental"}
    found = [h for h in rep["harnesses"] if h["installed"]]
    for h in sorted(rep["harnesses"], key=lambda h: not h["installed"]):
        state = "found    " if h["installed"] else ("not running" if h.get("hint") else "not found")
        print(f"  [{'OK ' if h['installed'] else ' - '}] {h['label']:<28} {state:<11}  "
              f"({support.get(h['status'], h['status'])})")
        if h.get("hint"):
            print(f"        ! {h['hint']}")
    if not found:
        print("  No AI tool was found. Install one first: see docs/GETTING_STARTED.md, step 1.")
    print("  (Program locations: tab --json doctor)")
    for p in rep["settings_problems"]:
        print(f"  ! {p}")
    return EXIT_OK if not rep["settings_problems"] else EXIT_CONFIG


def cmd_providers(args):
    from .providers import CLI_PROFILES, HTTP_KINDS, make
    s = _settings(args)
    rows = []
    for pid, p in s.data["providers"].items():
        try:
            d = make(pid, p).describe()
        except Exception as e:  # noqa: BLE001
            d = {"id": pid, "error": str(e)}
        d["enabled"] = p.get("enabled", False)
        rows.append(d)
    supported = [{"kind": k, "label": v.label, "status": v.status} for k, v in CLI_PROFILES.items()] + \
                [{"kind": k, "label": v, "status": "experimental" if k not in ("ollama", "fake") else "verified"}
                 for k, v in HTTP_KINDS.items()]
    if args.json:
        return out(args, {"configured": rows, "supported": supported}) or EXIT_OK
    print("Configured providers:")
    for r in rows or [{"id": "(none - run tab setup)"}]:
        print(f"  {r.get('id'):<14} {r.get('label', '')} | enabled={r.get('enabled')} | "
              f"{r.get('status', '')} | {r.get('billing', '')}")
    print("\nSupported kinds:")
    for r in supported:
        print(f"  {r['kind']:<18} {r['status']:<12} {r['label']}")
    return EXIT_OK


def cmd_models(args):
    from .providers import make
    s = _settings(args)
    pids = [args.provider] if args.provider else list(s.data["providers"])
    res = {}
    for pid in pids:
        if pid not in s.data["providers"]:
            raise SystemExit(f"unknown provider '{pid}'")
        res[pid] = make(pid, s.data["providers"][pid]).models()
    out(args, res, "\n".join(f"{pid}:\n  " + ("\n  ".join(m) or "(could not list - type the model id manually)")
                             for pid, m in res.items()))
    return EXIT_OK


def _settings_path(args) -> Path:
    p = config.find_settings(args.settings)
    return Path(p) if p else Path(args.settings or (Path.cwd() / "settings.yaml"))


def cmd_config(args):
    import yaml
    from . import settings_tools as st
    a = args.action
    if a in ("show", "validate"):
        s = _settings(args)
        if a == "show":
            if args.changed:
                return out(args, st.diff(_settings_path(args)), None) or EXIT_OK
            return out(args, config.redacted(s)) or EXIT_OK
        errs = config.validate(s, for_run=args.for_run)
        out(args, {"valid": not errs, "problems": errs}, "Settings are valid." if not errs else
            "Problems:\n" + "\n".join("  - " + e for e in errs))
        return EXIT_OK if not errs else EXIT_CONFIG
    if a == "get":
        if not args.key:
            print("Usage: tab config get KEY   (example: tab config get translation.target_language)", file=sys.stderr)
            return EXIT_CONFIG
        try:
            value = st.get(_settings(args).data, args.key)
        except KeyError as e:
            print(e.args[0] if e.args else str(e), file=sys.stderr)
            return EXIT_CONFIG
        human = (yaml.safe_dump(value, sort_keys=False, allow_unicode=True).rstrip()
                 if isinstance(value, (dict, list)) else ("null" if value is None else str(value)))
        return out(args, value, human) or EXIT_OK
    if a == "explain":
        if not args.key:
            print("Usage: tab config explain KEY [--language id]", file=sys.stderr)
            return EXIT_CONFIG
        try:
            h = st.explain(args.key, args.language)
        except KeyError as e:
            print(e.args[0] if e.args else str(e), file=sys.stderr)
            return EXIT_CONFIG
        ex_word, def_word = ("Contoh", "Bawaan") if args.language == "id" else ("Example", "Default")
        return out(args, h, f"{args.key}\n  {h['text']}\n  {ex_word}: {h['example']}\n  {def_word}: {h['default']}") \
            or EXIT_OK
    path = _settings_path(args)
    if a == "history":
        items = [str(p) for p in st.history(path)]
        return out(args, items, "\n".join(items) or "No settings backups yet.") or EXIT_OK
    if a == "set":
        if not args.key or args.value is None:
            print("Usage: tab config set KEY VALUE   (example: tab config set export.formats '[obsidian, docx]')",
                  file=sys.stderr)
            return EXIT_CONFIG
        problems = st.set_value(path, args.key, args.value)
        done = f"Saved {args.key} in {path} (undo with: tab config undo)"
    elif a == "preset":
        if not args.key:
            print("Usage: tab config preset free|cheap|quality|local|medical", file=sys.stderr)
            return EXIT_CONFIG
        from .providers import detect_installed
        if args.key.lower() == "free":
            print("Note: free online models may store or learn from the text you send. Use them for books you may "
                  "share; for private or copyrighted books prefer your own paid account or the 'local' preset.")
        problems = st.apply_preset(path, args.key, detect_installed())
        done = f"Preset '{args.key}' saved in {path} (undo with: tab config undo)"
    else:  # undo
        problems = st.undo(path)
        done = f"Restored the previous settings in {path}"
    for p in problems:
        print("  - " + p, file=sys.stderr)
    if problems:
        return EXIT_CONFIG
    print(done)
    return EXIT_OK


def _parse_chapters(spec) -> set[int]:
    """'11' / '3,5' / '2-4' -> chapter numbers (1-based, as `tab plan --json` lists them).
    A wrong selection is an error, never 'the whole book' (that would translate - and pay for - far more)."""
    out: set[int] = set()
    for part in str(spec or "").split(","):
        part = part.strip()
        if not part:
            continue
        a, _, b = part.partition("-")
        if not a.strip().isdigit() or (b and not b.strip().isdigit()):
            raise SystemExit(f"--chapters {spec}: use chapter numbers such as 3, 3,5 or 2-4")
        lo, hi = int(a), int(b) if b else int(a)
        if lo < 1 or hi < lo:
            raise SystemExit(f"--chapters {spec}: '{part}' is not a valid range (write the smaller number first, "
                             "chapters start at 1)")
        out.update(range(lo, hi + 1))
    if spec is not None and str(spec).strip() and not out:
        raise SystemExit(f"--chapters {spec}: no chapter numbers found")
    return out


def _positive_int(text: str) -> int:
    try:
        v = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"'{text}' is not a whole number") from None
    if v < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return v


def _books_folders(s) -> list[Path]:
    """Where a book may be given by its name only: the 'books' folder next to the settings file, and in the current
    folder."""
    out = []
    for base in ((s.path.parent if getattr(s, "path", None) else None), Path.cwd()):
        if base is not None and (base / "books") not in out:
            out.append(base / "books")
    return out


def _find_book(name: str, s) -> Path:
    p = Path(name)
    if p.is_file():
        return p
    if not p.is_absolute():
        for folder in _books_folders(s):
            if (folder / p).is_file():
                return folder / p
    folders = " or ".join(str(f) for f in _books_folders(s))
    raise SystemExit(f"Book file not found: {name}\nPut the book in {folders} and type only its name, or give the "
                     "path in quotes, for example: tab plan \"books/My Book.pdf\"")


def _prepare(args, s):
    from .pipeline import estimate, plan_chunks
    from .prepare import pending_ocr_pages, prepare_document
    book = _find_book(args.book, s)
    args.book = str(book)
    ex = s.data.get("extraction", {})
    try:
        # planning and the pre-confirmation start only read the file: OCR (a vision model) is a separate,
        # deferred step so a plan really makes no AI calls and no scanned page is read before the user confirms.
        doc = prepare_document(args.book, ex, ocr=False)
    except (ValueError, OSError) as e:
        raise SystemExit(f"Cannot read {book.name}: {e}") from None
    except Exception as e:  # noqa: BLE001 - a damaged or locked file must give a clear message
        raise SystemExit(f"Cannot read {book.name}: the file looks damaged, password/DRM-protected, or is not really a "
                         f"{book.suffix.lstrip('.').upper() or 'supported'} file ({type(e).__name__}: {str(e)[:120]}).") from None
    if not doc.blocks and not pending_ocr_pages(doc):
        raise SystemExit(f"No text found in {book.name}. Check that the file contains readable pages.")
    chunks = plan_chunks(doc, s.profile()["chunk_chars"])
    sel = _parse_chapters(getattr(args, "chapters", None))
    if sel:
        chunks = [c for c in chunks if c["chapter"] in sel]
        if not chunks and doc.blocks:
            raise SystemExit(f"--chapters {args.chapters}: no such chapter (the book has {len(doc.chapters)})")
    return doc, chunks, estimate(chunks, s.profile())


def _effective_for_book(s, book_path):
    from .settings_tools import effective
    return effective(s, book_path)


def _pages_of_chunks(chunks) -> list[tuple[int, int]]:
    spans = []
    for c in chunks:
        pages = [b.get("page") for b in c["blocks"] if b.get("page")]
        if pages:
            spans.append((min(pages), max(pages)))
    return spans


def _reuse_cached_ocr(s, doc, pages: list[int]):
    """A previous run of the same source may already have read (and paid for) these scanned pages. Reuse that
    prepared text instead of spending the same hours again. Only accepted when every non-OCR block is identical,
    so a changed extraction can never be served from an old document."""
    from .prepare import is_ocr_block_id, load_document, pending_ocr_pages
    wanted = set(pages)
    jobs_dir = s.workspace / "jobs"
    if not wanted or not jobs_dir.is_dir():
        return None
    base = [(b.id, b.kind, b.text) for b in doc.blocks if not is_ocr_block_id(b.id)]
    for path in sorted(jobs_dir.glob("*/document.json")):
        try:
            other = load_document(path)
        except (OSError, ValueError, TypeError, KeyError):
            continue
        if other is None or other.source_sha256 != doc.source_sha256 or other.format != doc.format:
            continue
        if wanted & set(pending_ocr_pages(other)):
            continue                       # this saved copy is still missing a page that is needed now
        if [(b.id, b.kind, b.text) for b in other.blocks if not is_ocr_block_id(b.id)] == base:
            return other
    return None


def _apply_selected_ocr(args, s, doc):
    """Deferred OCR: read only the scanned pages that the selected chapters/chunks actually cover, after the user
    confirmed the work. Pages already read for this exact source are reused, never read twice."""
    from .pipeline import plan_chunks
    from .prepare import pending_ocr_pages, read_scanned_pages
    ex = s.data.get("extraction", {})
    pages = pending_ocr_pages(doc)
    if not pages:
        return doc, plan_chunks(doc, s.profile()["chunk_chars"])
    sel = _parse_chapters(getattr(args, "chapters", None))
    chunks = plan_chunks(doc, s.profile()["chunk_chars"])
    if sel:
        chunks = [c for c in chunks if c["chapter"] in sel]
    limit = getattr(args, "limit", None)
    if limit is not None:
        chunks = chunks[:max(0, limit)]
    spans = _pages_of_chunks(chunks)
    if spans and (sel or limit is not None):
        pages = [p for p in pages if any(lo <= p <= hi for lo, hi in spans)]
    cached = _reuse_cached_ocr(s, doc, pages)
    if cached is not None:
        doc = cached
    elif pages:
        from .prepare import ocr_ready
        if not ocr_ready(ex):
            raise config.ConfigError(
                f"Local OCR is disabled. Page(s) {', '.join(map(str, pages))} need OCR. "
                "Install the engine and models (docs/INSTALL.md), then run tab setup --ocr-engine "
                "<engine> and try again. No job was started.")
        ex = {**ex, "ocr": {**ex["ocr"], "require_selected_engine": True}}
        print(f"Extracting {len(pages)} scanned page(s) with local OCR before starting the job.", file=sys.stderr)

    def read_checked(document, selected_pages):
        result = read_scanned_pages(document, args.book, ex, selected_pages)
        missing = set(selected_pages).intersection(pending_ocr_pages(result))
        if missing:
            details = [w for w in result.warnings
                       if w.startswith(("OCR:", "OCR was not run:")) or ": OCR failed" in w]
            reason = f" {' '.join(details[-4:])}" if details else ""
            raise config.ConfigError(
                f"Local OCR could not extract page(s) {', '.join(map(str, sorted(missing)))}.{reason} "
                "Check the engine, installed models and dependencies with tab doctor and docs/INSTALL.md. "
                "No job was started.")
        return result

    if cached is None and pages and not spans and limit is not None:
        # A fully scanned book has no chunks until OCR runs. Read pages in order,
        # stopping as soon as the requested number of chunks is available.
        for page in pages:
            doc = read_checked(doc, [page])
            chunks = plan_chunks(doc, s.profile()["chunk_chars"])
            if sel:
                chunks = [c for c in chunks if c["chapter"] in sel]
            if len(chunks) >= max(0, limit):
                break
    elif cached is None and pages:
        doc = read_checked(doc, pages)
    chunks = plan_chunks(doc, s.profile()["chunk_chars"])
    if sel:
        chunks = [c for c in chunks if c["chapter"] in sel]
        if doc.blocks and not chunks:
            raise SystemExit(f"--chapters {args.chapters}: no such chapter (the book has {len(doc.chapters)})")
    return doc, chunks


def _confirm_start(args, s, doc, est) -> bool:
    from .prepare import pending_ocr_pages
    target = s.data["translation"]["target_language"]
    pages = pending_ocr_pages(doc)
    if not doc.blocks:
        print(f"About to translate '{doc.title}' -> {target}: this looks like a scanned book. {len(pages)} page(s) "
              "will be read with local OCR first, then translated. The number of AI calls cannot be "
              "estimated yet.", file=sys.stderr)
    else:
        print(f"About to translate '{doc.title}' -> {target}: {est['chunks']} chunks, "
              f"about {est['ai_calls']['base']} AI calls.", file=sys.stderr)
        if pages:
            print(f"{len(pages)} scanned page(s) need local OCR before translation.", file=sys.stderr)
    if not sys.stdin.isatty():
        print("Add --yes to confirm in non-interactive mode.", file=sys.stderr)
        return False
    return input("Continue? [y/N] ").strip().lower() in ("y", "yes", "ya")


def _estimated_summary_sections(blocks) -> int:
    sections = []
    current = 0
    chapter = None
    for block in blocks:
        if chapter is not None and block.get("chapter") != chapter:
            if current:
                sections.append(current)
            current = 0
        chapter = block.get("chapter")
        kind = block.get("kind")
        if kind == "heading":
            if current:
                sections.append(current)
            current = 0
        elif kind in ("paragraph", "list_item", "table", "caption"):
            current += len(str(block.get("text") or ""))
    if current:
        sections.append(current)
    return len(sections)


def _pending_polish_count(db, jid: str, completion_path: Path) -> int:
    try:
        completion = json.loads(completion_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        completion = {}
    count = 0
    for chunk in db.chunks(jid, ("passed", "approved")):
        for block in chunk["blocks"]:
            if block.get("kind") != "paragraph":
                continue
            draft = (chunk["translation"] or {}).get(block["id"], "")
            if not draft:
                continue
            source_hash = hashlib.sha256(str(block.get("text") or "").encode("utf-8")).hexdigest()
            translation_hash = hashlib.sha256(str(draft).encode("utf-8")).hexdigest()
            prior = completion.get(str(block["id"]), {})
            if not isinstance(prior, dict):
                prior = {}
            if (prior.get("source_sha256"), prior.get("translation_sha256")) != (source_hash, translation_hash):
                count += 1
    return count


def _enrichment_estimate(blocks, *, summary: bool, polish_all: bool) -> dict:
    from .enrich import POLISH_BATCH_SIZE
    paragraphs = [b for b in blocks if b.get("kind") == "paragraph"]
    return {
        "summary_calls_up_to": _estimated_summary_sections(blocks) if summary else 0,
        "polish_paragraphs_up_to": len(paragraphs) if polish_all else 0,
        "polish_calls_up_to": (2 * ((len(paragraphs) + POLISH_BATCH_SIZE - 1) // POLISH_BATCH_SIZE)
                               if polish_all and paragraphs else 0),
    }


def _polish_call_estimate(count: int) -> int:
    from .enrich import POLISH_BATCH_SIZE
    return 2 * ((count + POLISH_BATCH_SIZE - 1) // POLISH_BATCH_SIZE) if count else 0


def _confirm_enrichment(args, estimate: dict, *, action: str) -> bool:
    total = estimate["summary_calls_up_to"] + estimate["polish_calls_up_to"]
    if total == 0:
        return True
    print(f"Optional {action} AI cost estimate (before running): up to "
          f"{estimate['summary_calls_up_to']} summary call(s) and "
          f"{estimate['polish_calls_up_to']} whole-book polish/review call(s) "
          f"for up to {estimate['polish_paragraphs_up_to']} paragraph(s). "
          "Actual prices depend on the selected model.", file=sys.stderr)
    if getattr(args, "yes", False):
        return True
    if not sys.stdin.isatty():
        print("Proceeding: this optional task is explicitly enabled, and its estimate is shown above.",
              file=sys.stderr)
        return True
    return input("Continue with these optional AI tasks? [y/N] ").strip().lower() in ("y", "yes", "ya")


def _whole_book_polish(s, db, jid: str) -> dict | None:
    if not s.data.get("export", {}).get("polish_all", False):
        return None
    from .enrich import polish_all
    state_path = s.workspace / "jobs" / jid / "polish-completion.json"
    return polish_all(db, jid, _role_enricher(s, "reviewer_1"), state_path)


def _role_attempt_estimate(s, role: str) -> int:
    spec = s.data.get("roles", {}).get(role) or {}
    routes = int(bool(spec.get("route"))) + len(spec.get("fallbacks") or [])
    return routes * (int(s.data.get("orchestration", {}).get("retry_limit", 2)) + 1)


def _job_settings_problem(job, s) -> str | None:
    """Resume must not silently translate the rest of a book into another language (a mixed-language book)."""
    from .checks import pack_code
    from .prompts import lang_label
    wanted = pack_code(job["target_language"])
    current = pack_code(s.data["translation"]["target_language"])
    if wanted == current:
        return None
    return (f"This job was started for {lang_label(job['target_language'])} but the settings now say "
            f"{lang_label(s.data['translation']['target_language'])}. Resuming would mix two languages in one book."
            f"\nChange it back with: tab config set translation.target_language {job['target_language']}"
            "\nor start a fresh job for the new language: tab start \"<book>\" --redo")


def cmd_plan(args):
    s = _settings(args)
    book_path = _find_book(args.book, s)
    s = _effective_for_book(s, book_path)
    args.book = str(book_path)
    from .prepare import ocr_ready, pending_ocr_pages
    doc, chunks, est = _prepare(args, s)
    pages = pending_ocr_pages(doc)
    ocr_enabled = ocr_ready(s.data.get("extraction"))
    from .settings_tools import book_overrides
    override_path = book_path.with_name(book_path.name + ".tab.yaml")
    override_used = bool(book_overrides(book_path))
    rep = {"title": doc.title, "format": doc.format, "chapters": len(doc.chapters), "blocks": len(doc.blocks),
           "warnings": doc.warnings[:20], "estimate": est, "profile": s.data["translation"]["profile"],
           "workers": s.profile()["max_workers"], "reviewers": s.profile()["reviewers"],
           "book_override": str(override_path) if override_used else None,
           "ocr_pages_pending": len(pages), "ocr_enabled": ocr_enabled}
    if args.json:
        return out(args, rep) or EXIT_OK
    if not doc.blocks:
        print(f"Book        : {doc.title} ({doc.format.upper()})")
        print("Text        : no text layer found - this looks like a scanned book (pictures of pages).")
        if override_used:
            print(f"Book settings: using {override_path.name}")
        print(f"Scanned     : {len(pages)} page(s) need OCR.")
        print("\nNo AI was used for this plan, and nothing was sent anywhere.")
        if ocr_enabled:
            print("Next: tab start \"<book>\" checks the local OCR engine and reads scanned pages before translation.")
        else:
            print("Next: install an OCR engine and its models (docs/INSTALL.md), then select it with tab setup --ocr-engine.")
        return EXIT_OK
    words = sum(len(b.text.split()) for b in doc.blocks)
    calls = est["ai_calls"]
    print(f"Book        : {doc.title} ({doc.format.upper()})")
    print(f"Size        : {len(doc.chapters)} chapter(s), {len(doc.blocks):,} paragraphs, about {words:,} words")
    print(f"Work        : {est['chunks']} piece(s); each is translated, then checked "
          f"{rep['reviewers']} time(s) by AI")
    print(f"AI requests : about {calls['base']:,} (at least {calls['low']:,}, at most about {calls['high']:,} if many "
          "parts need repairs)")
    print(f"Speed       : {rep['profile']} - {rep['workers']} piece(s) at the same time")
    if override_used:
        print(f"Book settings: using {override_path.name}")
    if doc.warnings:
        print("Notes:")
    for w in doc.warnings[:10]:
        print(f"  ! {w}")
    if len(doc.warnings) > 10:
        print(f"  ... and {len(doc.warnings) - 10} more (tab --json plan <book>)")
    if pages:
        print(f"Scanned     : {len(pages)} page(s) need OCR; TAB reads them locally before translation.")
        if not ocr_enabled:
            print("Install an OCR engine and its models (docs/INSTALL.md), then select it with tab setup --ocr-engine.")
    from .book_profile import load_profile
    status = (load_profile(s.workspace, doc.source_sha256) or {}).get("status")
    print("Analysis    : " + {"approved": "approved - its terms and style guide are used",
                              "proposed": "proposed, not approved yet (tab analyze <book> --approve)"}
          .get(status, "not done yet - recommended: tab analyze <book>"))
    print("\nNo AI was used for this plan, and nothing was sent anywhere.")
    if pages:
        if ocr_enabled:
            print("Next: tab auto <book> checks local OCR and extracts the scanned pages before translation.")
    elif status != "approved":
        print("Next: let the lead AI study the book first:  tab analyze <book>")
    else:
        print("Next: try a small real test first:  tab start <book> --limit 3   then  tab status")
    return EXIT_OK


def _show_profile(p: dict) -> None:
    print(f"Field       : {p.get('field') or '-'}")
    for rule in p.get("style") or []:
        print(f"  style     : {rule}")
    gl = p.get("glossary") or {}
    print(f"Terms       : {len(gl)}")
    for k, v in list(gl.items())[:25]:
        print(f"  {k} -> {v}")
    if len(gl) > 25:
        print(f"  ... and {len(gl) - 25} more (see the file)")
    keep = p.get("keep_terms") or []
    if keep:
        print("Keep as is  : " + ", ".join(keep[:30]) + (" ..." if len(keep) > 30 else ""))


def cmd_analyze(args):
    """The lead AI studies a sample of the book and proposes a brief for this book (shown first, used only after
    approval)."""
    from . import book_profile as bp
    from .prompts import lang_label
    from .providers import is_local_kind, make, parse_json
    s = _settings(args)
    book_path = _find_book(args.book, s)
    s = _effective_for_book(s, book_path)
    args.book = str(book_path)
    doc, _chunks, _est = _prepare(args, s)
    if args.approve:
        try:
            p = bp.approve_profile(s.workspace, doc.source_sha256)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            return EXIT_CONFIG
        _show_profile(p)
        print("Approved: tab start uses these terms and this style guide for this book.")
        return EXIT_OK
    existing = bp.load_profile(s.workspace, doc.source_sha256)
    if existing and not args.again:
        _show_profile(existing)
        print(f"Status      : {existing.get('status')}  (file: {bp.book_dir(s.workspace, doc.source_sha256) / 'profile.yaml'})")
        print("Approve with: tab analyze <book> --approve     Analyse again with: tab analyze <book> --again")
        return EXIT_OK
    role = "judge" if s.data["roles"]["judge"].get("route") else "translator"
    route = s.data["roles"][role].get("route")
    if not route:
        print("No AI is chosen yet. Run tab setup first.", file=sys.stderr)
        return EXIT_CONFIG
    pid, model = config.split_route(route)
    pcfg = s.data["providers"].get(pid) or {}
    if not pcfg or not pcfg.get("enabled", True):
        print(f"The analysis provider '{pid}' is not configured or is disabled.", file=sys.stderr)
        return EXIT_CONFIG
    if not is_local_kind(pcfg) and s.data["privacy"].get("cloud_document_transfer") is not True:
        print(f"The analysis would send a sample of the book to {pid}, an online AI, but sending book text online is "
              "not allowed (privacy.cloud_document_transfer). Allow it with tab setup, or choose a local AI.",
              file=sys.stderr)
        return EXIT_CONFIG
    t = s.data["translation"]
    prompt = bp.analysis_prompt(bp.sample_text(doc), lang_label(t["target_language"]),
                                lang_label(t.get("source_language") or "auto"))
    print(f"The lead AI ({route}) is reading a sample of the book (one request)...")
    try:
        res = make(pid, pcfg).run(model, prompt, int(s.data["orchestration"]["timeout_seconds"]))
        answer = parse_json(res.text)
    except Exception as e:  # noqa: BLE001 - shown in plain words, nothing is saved
        print(f"The analysis did not work: {str(e)[:300]}", file=sys.stderr)
        return EXIT_ERR
    if not isinstance(answer, dict):
        print("The AI did not answer in the expected form; nothing was saved. Try again.", file=sys.stderr)
        return EXIT_ERR
    try:
        p = bp.profile_from_answer(answer, title=doc.title, target=t["target_language"], route=route)
    except ValueError as e:
        print(f"The AI returned invalid analysis: {e}", file=sys.stderr)
        return EXIT_ERR
    path = bp.save_profile(s.workspace, doc.source_sha256, p)
    _show_profile(p)
    print(f"\nSaved for your review: {path}")
    print("Change anything you like in that file (for example a term translation), then approve it:")
    print("  tab analyze <book> --approve")
    return EXIT_OK


def cmd_lessons(args):
    """Terms TAB learned while translating (per book), and confirmed terms used for every book."""
    from . import book_profile as bp
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    job = db.job(jid)
    sha, lang = job["source_sha256"], job["target_language"]
    if args.confirm:
        try:
            tgt = bp.confirm_lesson(s.workspace, sha, lang, args.confirm)
        except KeyError:
            print(f"No lesson for '{args.confirm}'. See: tab lessons", file=sys.stderr)
            return EXIT_CONFIG
        print(f"Confirmed: {args.confirm} -> {tgt}. Used and checked in every book translated into '{lang}'.")
        return EXIT_OK
    if args.forget:
        ok = bp.forget_lesson(s.workspace, sha, lang, args.forget)
        print(f"Forgotten: {args.forget}" if ok else f"No lesson for '{args.forget}'.")
        return EXIT_OK if ok else EXIT_CONFIG
    lessons = bp.load_lessons(s.workspace, sha)
    glob = bp.load_global(s.workspace, lang)
    if args.json:
        return out(args, {"book": lessons, "confirmed_for_all_books": glob}) or EXIT_OK
    print(f"Lessons from {job['title']} ({len(lessons)}):")
    for src, v in sorted(lessons.items(), key=lambda kv: -int((kv[1] or {}).get("count") or 0)):
        mark = "confirmed" if v.get("confirmed") else "learned"
        print(f"  {src} -> {v.get('target')}   ({mark}, seen {v.get('count', 1)}x)")
    if not lessons:
        print("  none yet - lessons appear when a checker corrects a term and the repair passes")
    print(f"Confirmed for every book into '{lang}': {len(glob)}")
    print("Confirm a lesson for all books: tab lessons --confirm \"<term>\"   Remove one: tab lessons --forget \"<term>\"")
    return EXIT_OK


def cmd_start(args):
    from .pipeline import Engine
    s = _settings(args)
    auto = getattr(args, "auto", False)
    db = _ledger(s)
    looks_like_file = bool(args.book) and Path(args.book).suffix.lower() in (
        ".pdf", ".epub", ".docx", ".html", ".htm", ".md", ".markdown", ".txt")
    is_book = bool(args.book) and (Path(args.book).is_file() or
                                   any((f / args.book).is_file() for f in _books_folders(s)))
    if looks_like_file and not is_book:
        _find_book(args.book, s)          # explains where the book was looked for
    if is_book:
        book_path = _find_book(args.book, s)
        s = _effective_for_book(s, book_path)
        args.book = str(book_path)
    else:
        job_id = _resolve_job(db, args.book)
        source_path = db.job(job_id).get("source_path")
        if source_path:
            s = _effective_for_book(s, source_path)
    errs = config.validate(s, for_run=True)
    if errs:
        print("Cannot start - fix these first (or run `tab setup`):\n" + "\n".join("  - " + e for e in errs),
              file=sys.stderr)
        return EXIT_CONFIG
    if is_book:
        doc, chunks, est = _prepare(args, s)
        if auto:
            print(f"Plan: {doc.title} · {len(doc.chapters)} chapter(s) · {est['chunks']} planned chunk(s).",
                  file=sys.stderr)
            for warning in doc.warnings[:10]:
                print(f"  ! {warning}", file=sys.stderr)
        if doc.format == "pdf" and s.data.get("extraction", {}).get("split_ratio_gate", True):
            from .pdf_repair import SPLIT_RATIO_THRESHOLD, split_candidates, split_ratio
            ratio = split_ratio(doc)
            if ratio > SPLIT_RATIO_THRESHOLD and not getattr(args, "allow_split_risk", False):
                pairs = split_candidates(doc)
                details = "\n".join(
                    f"  page {p['page'] or '?'}: {p['left']} -> {p['right']}" for p in pairs[:20]
                )
                more = f"\n  ... and {len(pairs) - 20} more pair(s)" if len(pairs) > 20 else ""
                print(f"PDF split-ratio safety gate: {ratio:.1%} of adjacent paragraphs still appear split "
                      f"(limit {SPLIT_RATIO_THRESHOLD:.0%}). Translation has not started. Inspect these pairs:\n"
                      f"{details}{more}\nAfter inspection, explicitly continue with --allow-split-risk.",
                      file=sys.stderr)
                return EXIT_PAUSED
        if args.redo or any(j["title"] == doc.title and j["format"] == doc.format and
                            j["source_sha256"] != doc.source_sha256 for j in db.jobs()):
            prior = [j for j in db.jobs() if j["title"] == doc.title and j["format"] == doc.format and
                     j["source_sha256"] != doc.source_sha256]
            if prior:
                old = max(prior, key=lambda j: j["created"])
                old_chunks = {c["id"]: c for c in db.chunks(old["id"])}
                changed = sum(1 for c in chunks if c["id"] not in old_chunks or
                              old_chunks[c["id"]]["blocks"] != c["blocks"])
                if changed > max(5, int(len(chunks) * .2)) and not args.allow_retranslate:
                    print(f"Re-translation guard: {changed}/{len(chunks)} chunks changed. Re-run with --allow-retranslate.",
                          file=sys.stderr)
                    return EXIT_PAUSED
        if (auto or s.data["budget"].get("confirm_before_start", True)) and not args.yes:
            if not _confirm_start(args, s, doc, est):
                return EXIT_PAUSED
        # only now (confirmed): scanned pages may be read by the local vision model, before chunking and the job
        doc, chunks = _apply_selected_ocr(args, s, doc)
        if s.data.get("extraction", {}).get("repair_continuations", False):
            from .prepare import repair_continuations
            from .pipeline import plan_chunks
            selected = _parse_chapters(getattr(args, "chapters", None))
            cache_path = (s.workspace / "continuation-decisions" /
                          f"{doc.source_sha256}.json")
            repair_report = repair_continuations(
                doc, _continuation_reviewers(s), cache_path, selected_chapters=selected,
            )
            if repair_report["applied"]:
                print(f"Verified and joined {len(repair_report['applied'])} source continuation(s).", file=sys.stderr)
            elif repair_report.get("pending"):
                print("No continuation was changed: reviewers did not agree or were unavailable.", file=sys.stderr)
            chunks = plan_chunks(doc, s.profile()["chunk_chars"])
            if selected:
                chunks = [chunk for chunk in chunks if chunk["chapter"] in selected]
        job_id = db.create_job(doc, chunks, s.data["translation"]["target_language"], s.data,
                               force_new=bool(args.redo))
        from .prepare import save_document
        save_document(doc, s.workspace / "jobs" / job_id / "document.json")
    else:
        est = None
        problem = _job_settings_problem(db.job(job_id), s)
        if problem:
            print(problem, file=sys.stderr)
            return EXIT_CONFIG
    job = db.job(job_id)
    if job["state"] in ("cancelled",):
        print("This job was cancelled.", file=sys.stderr)
        return EXIT_ERR
    ex = s.data.get("export", {})
    if args.export and (ex.get("summary") or ex.get("polish_all")):
        chunks_for_estimate = db.chunks(job_id)
        blocks_for_estimate = [b for c in chunks_for_estimate for b in c["blocks"]]
        extra_estimate = _enrichment_estimate(
            blocks_for_estimate, summary=bool(ex.get("summary")), polish_all=bool(ex.get("polish_all")))
        if ex.get("polish_all") and job["state"] in ("translated", "needs_human"):
            n = _pending_polish_count(db, job_id, s.workspace / "jobs" / job_id / "polish-completion.json")
            extra_estimate["polish_paragraphs_up_to"] = n
            extra_estimate["polish_calls_up_to"] = _polish_call_estimate(n)
        if not _confirm_enrichment(args, extra_estimate, action="export enrichment"):
            return EXIT_PAUSED
    quiet = getattr(args, "quiet", False)
    eng = Engine(s, db, log=(lambda m: None) if quiet else (lambda m: print(m, file=sys.stderr)))
    if not quiet:
        print(f"Job {job_id}: working... (watch progress in another window with `tab dashboard`)", file=sys.stderr)
    res = eng.run(job_id, limit=args.limit)
    result_obj = {"job": job_id, **res}
    human_status = _status_text(db, job_id, show_export_hint=not args.export)
    st = db.job(job_id)["state"]
    export_status = None
    if args.export and st == "translated":
        from .pipeline import export_job
        if is_book:
            export_document = doc
        else:
            from .prepare import load_document
            export_document = load_document(s.workspace / "jobs" / job_id / "document.json")
        polish_report = _whole_book_polish(s, db, job_id)
        extraction = s.data.get("extraction", {})
        r = export_job(
            db, job_id, s.output_dir, document=export_document,
            with_figures=ex.get("figures", True),
            layout_fix=ex.get("layout_fix", True), highlight=ex.get("highlight", True),
            audit_emphasis=ex.get("audit_emphasis", True), figure_audit=ex.get("figure_audit", True),
            typography=ex.get("typography", True),
            crop_ai=_role_ai(s, "vision"), layout_ai=_role_ai(s, "layout"),
            visual_ai=_role_ai(s, "vision") if ex.get("visual_check") else None,
            table_ai=_role_ai(s, "vision") if extraction.get("review_tables_with_ai", True) else None,
            review_tables=extraction.get("review_tables_with_ai", True),
            render_colspan=ex.get("render_colspan", True),
            cloud_document_transfer=s.data.get("privacy", {}).get("cloud_document_transfer") is True,
            formats=ex.get("formats") or ["obsidian"], split=ex.get("split", "book"),
            bilingual=bool(ex.get("bilingual")),
            summary=ex.get("summary", False),
            summary_ai=_role_enricher(s, "reviewer_1") if ex.get("summary") else None,
            polish_report=polish_report,
            caption_alignment=ex.get("caption_alignment", True),
            preserve_user_edits=ex.get("preserve_user_edits", True),
        )
        export_status = r["status"]
        result_obj["export"] = r
        human_status += f"\nExported to {r['path']}"
        if export_status == "enrichment_incomplete":
            human_status += "\nExport enrichment is incomplete; see the manifest for rejected or unreviewed items."
        if s.data.get("export", {}).get("audit_book_gate", True) and Path(r["path"]).is_dir():
            book_audit = _run_book_audit(s, db, job_id, Path(r["path"]))
            if not book_audit["gate"]["passed"]:
                export_status = "unverified"
            if not quiet:
                print(f"Book audit {'passed' if book_audit['gate']['passed'] else 'failed'}: "
                      f"{book_audit['report_path']}", file=sys.stderr)
        if not quiet and not auto:
            print(f"Exported ({export_status}) to {r['path']}")
        preserved = (r.get("manifest") or {}).get("preserved_user_content") or {}
        if preserved.get("conflicts") and not quiet and not (auto and args.json):
            print(f"  kept {len(preserved['conflicts'])} edited file(s); generated candidates are beside them.")
        if auto and export_status == "reviewed":
            coverage, coverage_text, coverage_exit = _coverage_result(s, db, job_id, notes_dir=Path(r["path"]))
            result_obj["coverage"] = coverage
            result_obj["coverage_passed"] = coverage_exit == EXIT_OK
            human_status += "\n" + coverage_text
            if coverage_exit != EXIT_OK:
                out(args, result_obj, human_status)
                return coverage_exit
            human_status += f"\nOpen the result folder with: tab open --job {job_id}"
    out(args, result_obj, human_status)
    # 'partial' is success only when an explicit --limit deliberately left work for later. A full run that stopped
    # with chunks pending (provider failures, crash) must not tell scripts or assistants that it is done.
    finished = st == "translated" or (st == "partial" and res.get("limit_reached")
                                      and not res.get("errors") and not res.get("stop_reason"))
    if export_status in ("enrichment_incomplete", "unverified"):
        print("Export completion gate failed; see manifest.json and the saved audit report.", file=sys.stderr)
        return EXIT_GATE
    return EXIT_OK if finished else EXIT_PAUSED


def cmd_auto(args):
    args.book = str(_find_book(args.book, _settings(args)))
    return cmd_start(args)


def _bar(done, total, width=30):
    if not total:
        return "[" + " " * width + "]"
    k = int(width * done / total)
    return "[" + "#" * k + "." * (width - k) + "]"


def _status_text(db, job_id, *, show_export_hint=True) -> str:
    j = db.job(job_id)
    c = db.counts(job_id)
    total = sum(c.values())
    done = c.get("passed", 0) + c.get("approved", 0)
    u = db.usage_totals(job_id)
    cost = f"${u['cost_usd']:.4f} reported" + (f" (+{u['cost_unknown_calls']} calls with unknown cost)"
                                               if u["cost_unknown_calls"] else "")
    lines = [f"{j['title']}  [{job_id}]  state: {j['state']}",
             f"{_bar(done, total)} {done}/{total} chunks verified",
             "  " + ", ".join(f"{k}: {v}" for k, v in sorted(c.items())),
             f"  AI calls: {u['calls']}, tokens in/out: {u['input_tokens']:,}/{u['output_tokens']:,}, cost: {cost}"]
    hint = {"needs_human": f"Some parts need your decision: tab review {job_id}",
            "paused": f"Paused. Continue with: tab resume {job_id}",
            "translated": f"All chunks verified. Export with: tab export {job_id}",
            "partial": f"Continue with: tab resume {job_id}"}.get(j["state"])
    if hint and (j["state"] != "translated" or show_export_hint):
        lines.append(hint)
    return "\n".join(lines)


def cmd_status(args):
    s = _settings(args)
    db = _ledger(s)
    jobs = db.jobs()
    if args.json:
        return out(args, [{**j, "settings_json": None, "counts": db.counts(j["id"]),
                           "usage": db.usage_totals(j["id"])} for j in jobs]) or EXIT_OK
    if not jobs:
        print("No jobs yet. Start one with: tab start <book file>")
    for j in jobs:
        print(_status_text(db, j["id"]) + "\n")
    return EXIT_OK


def _mutate(args, state):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    cur = db.job(jid)["state"]
    if state == "pause_requested" and cur not in ("running", "planned", "partial"):
        print(f"Job is {cur}; nothing to pause.")
        return EXIT_OK
    db.set_job_state(jid, state)
    print(f"{jid}: {state.replace('_', ' ')}")
    return EXIT_OK


def cmd_pause(args):
    return _mutate(args, "pause_requested")


def cmd_cancel(args):
    return _mutate(args, "cancel_requested")


def cmd_resume(args):
    args.book = args.job
    args.yes = True
    return cmd_start(args)


def cmd_upgrade(args):
    """Re-extract a saved job and carry forward only exact source matches."""
    from .pipeline import Engine, estimate, plan_chunks, upgrade_job
    from .prepare import is_ocr_block_id, load_document, pending_ocr_pages, prepare_document, save_document

    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    old_job = db.job(jid)
    source = Path(old_job.get("source_path") or "")
    if not source.is_file():
        print(f"Cannot upgrade: the original source is unavailable: {source}", file=sys.stderr)
        return EXIT_CONFIG
    s = _effective_for_book(s, source)
    problem = _job_settings_problem(old_job, s)
    if problem:
        print(problem, file=sys.stderr)
        return EXIT_CONFIG
    if not s.data.get("extraction", {}).get("incremental_upgrade", True):
        print("Incremental upgrade is disabled (extraction.incremental_upgrade).", file=sys.stderr)
        return EXIT_CONFIG
    errs = config.validate(s, for_run=True)
    if errs:
        print("Cannot upgrade - fix these first:\n" + "\n".join("  - " + e for e in errs), file=sys.stderr)
        return EXIT_CONFIG
    try:
        current = prepare_document(source, s.data.get("extraction", {}), ocr=False)
    except Exception as e:  # noqa: BLE001 - malformed/locked sources need a clear CLI result
        print(f"Cannot re-read {source.name}: {type(e).__name__}: {str(e)[:250]}", file=sys.stderr)
        return EXIT_ERR

    old_doc_path = s.workspace / "jobs" / jid / "document.json"
    previous = load_document(old_doc_path)
    if previous and previous.source_sha256 == current.source_sha256:
        # OCR accepted for this exact source is part of the user's reviewed extraction; keep it when the
        # current extractor still reports that same page as scanned.
        pending = set(pending_ocr_pages(current))
        existing_ids = {b.id for b in current.blocks}
        for block in previous.blocks:
            if is_ocr_block_id(block.id) and block.page in pending and block.id not in existing_ids:
                current.blocks.append(block)
                existing_ids.add(block.id)

    max_chars = s.profile()["chunk_chars"]
    chunks = plan_chunks(current, max_chars)
    estimate_result = estimate(chunks, s.profile())
    if s.data["budget"].get("confirm_before_start", True) and not args.yes:
        if not _confirm_start(args, s, current, estimate_result):
            return EXIT_PAUSED
    repaired = {}
    if current.format == "pdf" and s.data["extraction"].get("repair_continuations", False):
        from .prepare import repair_continuations
        cache_path = s.workspace / "continuation-decisions" / f"{current.source_sha256}.json"
        repaired = repair_continuations(current, _continuation_reviewers(s), cache_path)
    report = upgrade_job(db, jid, current, chunks, s, allow_retranslate=args.allow_retranslate,
                         verified_continuations=repaired.get("applied", ()))
    if repaired:
        report["continuation_repair"] = repaired
    if report.get("paused"):
        out(args, report, f"Upgrade paused: {report['changed_old_blocks']} old block(s) changed; "
                          f"approve this with --allow-retranslate (threshold {report['threshold']}).")
        return EXIT_PAUSED
    new_job = report["job"]
    save_document(current, s.workspace / "jobs" / new_job / "document.json")
    if report.get("no_change"):
        out(args, report, f"{new_job}: source and extractor version are unchanged; no upgrade needed.")
        return EXIT_OK
    result = Engine(s, db, log=lambda m: print(m, file=sys.stderr)).run(new_job, limit=args.limit)
    report["run"] = result
    out(args, report, f"Upgraded as {new_job}: {report['stable_blocks']} source block(s) reused, "
                      f"{report['queued_blocks']} block(s) queued, {report['retained_blocks']} old block(s) retained. "
                      f"{_status_text(db, new_job)}")
    state = db.job(new_job)["state"]
    return EXIT_OK if state == "translated" else EXIT_PAUSED


def cmd_review(args):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    blocked = db.chunks(jid, ("blocked",))
    rows = []
    for c in blocked:
        fs = [f for f in db.findings(jid, c["id"]) if f["status"] in ("human", "open")]
        rows.append({"chunk": c["id"], "note": c["note"], "findings": fs,
                     "blocks": [{"id": b["id"], "source": b["text"], "translation": (c["translation"] or {})
                                 .get(b["id"])} for b in c["blocks"] if any(f["block_id"] == b["id"] for f in fs)]})
    if args.json:
        return out(args, rows) or EXIT_OK
    if not rows:
        print("Nothing waits for a human decision.")
    for r in rows:
        print(f"=== chunk {r['chunk']}: {r['note']}")
        for b in r["blocks"]:
            print(f"  [{b['id']}] SOURCE: {b['source'][:400]}")
            print(f"  [{b['id']}] DRAFT : {(b['translation'] or '')[:400]}")
        for f in r["findings"]:
            print(f"    - ({f['severity']}, {f['reviewer']}) {f['problem']}  -> {f['fix']}")
        print(f"  Accept as is:  tab approve {jid} {r['chunk']} --note \"why\"")
        print(f"  Try again:     tab retry {jid} {r['chunk']}\n")
    return EXIT_OK


def cmd_approve(args):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    ch = [c for c in db.chunks(jid) if c["id"] == args.chunk]
    if not ch or ch[0]["state"] != "blocked":
        print("Only blocked chunks can be approved.", file=sys.stderr)
        return EXIT_ERR
    for f in db.findings(jid, args.chunk, "human"):
        db.decide_finding(jid, f["id"], "human_accepted", "human", args.note or "")
    db.update_chunk(jid, args.chunk, state="approved", note=f"approved by human: {args.note or ''}")
    print(f"{args.chunk} approved.")
    return EXIT_OK


def cmd_retry(args):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    if args.chunk is None and s.data.get("quality", {}).get("book_repair_pass", True):
        source_path = db.job(jid).get("source_path")
        if source_path:
            s = _effective_for_book(s, source_path)
        problem = _job_settings_problem(db.job(jid), s)
        if problem:
            print(problem, file=sys.stderr)
            return EXIT_CONFIG
        from .pipeline import Engine
        result = Engine(s, db, log=lambda m: print(m, file=sys.stderr)).run(jid, book_repair=True)
        out(args, {"job": jid, **result}, _status_text(db, jid))
        return EXIT_OK if not result.get("errors") and not result.get("counts", {}).get("blocked") else EXIT_PAUSED
    for c in db.chunks(jid, ("blocked",)):
        if args.chunk in (None, c["id"]):
            db.update_chunk(jid, c["id"], state="translated", repairs=0, note="retry requested")
            print(f"{c['id']} queued again. Run: tab resume {jid}")
    return EXIT_OK


def cmd_export(args):
    from .pipeline import export_job
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    source_path = db.job(jid).get("source_path")
    if source_path:
        s = _effective_for_book(s, source_path)
    try:
        ex = s.data.get("export", {})
        if ex.get("summary") or ex.get("polish_all"):
            chunks_for_estimate = db.chunks(jid)
            blocks_for_estimate = [b for c in chunks_for_estimate for b in c["blocks"]]
            extra_estimate = _enrichment_estimate(
                blocks_for_estimate, summary=bool(ex.get("summary")), polish_all=bool(ex.get("polish_all")))
            if ex.get("polish_all"):
                n = _pending_polish_count(db, jid, s.workspace / "jobs" / jid / "polish-completion.json")
                extra_estimate["polish_paragraphs_up_to"] = n
                extra_estimate["polish_calls_up_to"] = _polish_call_estimate(n)
            if not _confirm_enrichment(args, extra_estimate, action="export enrichment"):
                return EXIT_PAUSED
        fmts = [f.strip() for f in (args.format or ",".join(ex.get("formats") or ["obsidian"])).split(",") if f.strip()]
        from .exporters import FORMATS
        bad = [f for f in fmts if f not in FORMATS]
        if bad:
            print(f"Unknown format(s): {', '.join(bad)}. Choose from: {', '.join(FORMATS)}", file=sys.stderr)
            return EXIT_CONFIG
        from .prepare import load_document
        polish_report = _whole_book_polish(s, db, jid)
        r = export_job(db, jid, Path(args.out) if args.out else s.output_dir, args.allow_unverified,
                        document=load_document(s.workspace / "jobs" / jid / "document.json"),
                        layout_fix=ex.get("layout_fix", True), highlight=ex.get("highlight", True),
                        audit_emphasis=ex.get("audit_emphasis", True), figure_audit=ex.get("figure_audit", True),
                        typography=ex.get("typography", True),
                       crop_ai=_role_ai(s, "vision"), layout_ai=_role_ai(s, "layout"),
                       visual_ai=_role_ai(s, "vision") if ex.get("visual_check") else None,
                       table_ai=_role_ai(s, "vision") if s.data.get("extraction", {}).get(
                           "review_tables_with_ai", True) else None,
                       review_tables=s.data.get("extraction", {}).get("review_tables_with_ai", True),
                       render_colspan=ex.get("render_colspan", True),
                        cloud_document_transfer=s.data.get("privacy", {}).get("cloud_document_transfer") is True,
                        formats=fmts, split=args.split or ex.get("split", "book"),
                        bilingual=args.bilingual or bool(ex.get("bilingual")),
                        with_figures=ex.get("figures", True), summary=ex.get("summary", False),
                        summary_ai=_role_enricher(s, "reviewer_1") if ex.get("summary") else None,
                        caption_alignment=ex.get("caption_alignment", True),
                        preserve_user_edits=ex.get("preserve_user_edits", True),
                        polish_report=polish_report)
    except RuntimeError as e:
        print(str(e), file=sys.stderr)
        return EXIT_GATE
    m = r.get("manifest") or {}
    book_audit = None
    if s.data.get("export", {}).get("audit_book_gate", True) and Path(r["path"]).is_dir():
        book_audit = _run_book_audit(s, db, jid, Path(r["path"]))
        if book_audit["gate"]["failures"]:
            r["status"] = "unverified"
            lines_gate = "; ".join(book_audit["gate"]["failures"])
            m["book_audit"] = {"passed": False, "failures": book_audit["gate"]["failures"]}
        else:
            lines_gate = ""
            m["book_audit"] = {"passed": True, "failures": []}
    else:
        lines_gate = ""
    lines = [f"Exported ({r['status']}) to {r['path']}", "  obsidian : open this folder as a vault in Obsidian"]
    for fmt, files in (m.get("formats") or {}).items():
        lines.append(f"  {fmt:<9}: {len(files)} file(s) in formats\\")
    if m.get("assets"):
        lines.append(f"  figures  : {m['assets']} placed next to their text")
    ct = m.get("crop_team") or {}
    if ct.get("applied", {}).get("excluded") or ct.get("applied", {}).get("grown"):
        a = ct["applied"]
        lines.append(f"  crop team: {a.get('excluded', 0)} duplicate/junk picture(s) left out, "
                     f"{a.get('grown', 0) + a.get('shrunk', 0)} crop(s) fixed")
    lay = m.get("layout") or {}
    if lay:
        lines.append(f"  layout   : {lay.get('changed', 0)} note(s) tidied, {lay.get('remaining', 0)} finding(s) left "
                     "(see '00 - Layout report.md')")
    tg = m.get("text_guard") or {}
    if tg.get("restored_notes"):
        lines.append(f"  text check: {len(tg['restored_notes'])} note(s) kept without layout tidying, because tidying "
                     "would have removed words")
    if tg.get("missing_words"):
        lines.append(f"  ! text check: {tg['missing_words']} translated word(s) are missing from the notes "
                     f"(for example: {', '.join(tg['missing_examples'][:5])}). Please report this.")
    elif tg:
        lines.append("  text check: every translated word is in the notes")
    if r["status"] != "reviewed":
        lines.append("  ! DRAFT: some parts are not verified and are marked in the text.")
    preserved = m.get("preserved_user_content") or {}
    if preserved.get("conflicts"):
        lines.append(f"  user edits: kept {len(preserved['conflicts'])} file(s); see the manifest for `.new` candidates.")
    if preserved.get("carried_forward"):
        lines.append(f"  user files: kept {len(preserved['carried_forward'])} additional file(s).")
    alignment = m.get("caption_alignment") or {}
    if alignment.get("unresolved"):
        lines.append(f"  ! caption alignment: {len(alignment['unresolved'])} issue(s); see the manifest.")
    if book_audit:
        lines.append(f"  book audit: {'passed' if book_audit['gate']['passed'] else 'failed'} "
                     f"({book_audit['report_path']})")
    if lines_gate:
        lines.append("  ! completion gate: " + lines_gate)
    lines.append("Open this folder with: tab open")
    out(args, r, "\n".join(lines))
    return EXIT_GATE if r.get("status") in ("unverified", "enrichment_incomplete") \
        or (book_audit and not book_audit["gate"]["passed"]) \
        else EXIT_OK


def cmd_audit(args):
    from .pipeline import Engine
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    errs = config.validate(s, for_run=True)
    if errs:
        print("Cannot audit - fix these first:\n" + "\n".join("  - " + e for e in errs), file=sys.stderr)
        return EXIT_CONFIG
    repair = bool(getattr(args, "repair", False))
    if repair and not s.data.get("quality", {}).get("audit_repair_enabled", False):
        print("Audit repair is off. Enable quality.audit_repair_enabled after reviewing its AI cost, then retry.",
              file=sys.stderr)
        return EXIT_CONFIG
    repair_limit = int(s.data.get("quality", {}).get("audit_repair_max", 5))
    if repair:
        route_attempts = _role_attempt_estimate(s, "reviewer_1") + repair_limit * (
            _role_attempt_estimate(s, "translator") + _role_attempt_estimate(s, "reviewer_2"))
        print(f"Optional audit repair estimate (before running): up to {repair_limit} finding(s), "
              f"{1 + 2 * repair_limit} logical AI call(s) and {route_attempts} possible provider attempt(s) "
              f"at configured retry/fallback limits. Actual prices depend on the selected models.",
              file=sys.stderr)
        if not args.yes:
            if not sys.stdin.isatty():
                print("Add --yes to confirm in non-interactive mode.", file=sys.stderr)
                return EXIT_PAUSED
            if input("Continue with audit repair? [y/N] ").strip().lower() not in ("y", "yes", "ya"):
                return EXIT_PAUSED
    result = Engine(s, db).audit(jid, args.sample, repair=repair, repair_limit=repair_limit)
    extra = result.get("repair") or {}
    human = f"Audited {result['sampled']} paragraph(s); {len(result['findings'])} finding(s)."
    if repair:
        human += f" Repair accepted {len(extra.get('accepted', []))}; unresolved finding IDs: " \
                 f"{', '.join(map(str, extra.get('unresolved', []))) or 'none'}."
    out(args, result, human)
    return EXIT_OK


def _latest_export(db, jid: str) -> Path | None:
    paths = [e.get("data", {}).get("path") for e in db.events(jid, limit=100000)
             if e.get("type") == "exported" and e.get("data", {}).get("path")]
    return Path(paths[-1]) if paths else None


def _source_visual_inventory(doc, asset_inventory: list[dict]) -> dict:
    """Best-effort PDF source frame/caption inventory, tied to page geometry and exported asset IDs."""
    if (getattr(doc, "format", "") or "").lower() != "pdf":
        return {"available": False, "reason": "source frame geometry is available only for PDFs"}
    try:
        import pymupdf
        pdf = pymupdf.open(str(doc.source_path))
    except Exception as exc:  # noqa: BLE001
        return {"available": False, "reason": f"{type(exc).__name__}: {str(exc)[:160]}"}
    regions, boxes = [], []
    try:
        for page_no, page in enumerate(pdf, 1):
            for idx, info in enumerate(page.get_image_info(), 1):
                regions.append({"id": f"p{page_no}-image{idx}", "page": page_no,
                                "kind": "image", "bbox": [round(x, 2) for x in info["bbox"]]})
            page_text = page.get_text("blocks")
            for idx, drawing in enumerate(page.get_drawings(), 1):
                rect = pymupdf.Rect(drawing["rect"])
                if rect.get_area() < 500:
                    continue
                enclosed = [b for b in page_text if len(b) > 4 and str(b[4]).strip()
                            and rect.contains(pymupdf.Rect(b[:4]))]
                if enclosed and sum(len(str(b[4])) for b in enclosed) >= 12:
                    boxes.append({"id": f"p{page_no}-frame{idx}", "page": page_no,
                                  "bbox": [round(x, 2) for x in rect],
                                  "source_text_chars": sum(len(str(b[4])) for b in enclosed)})
    finally:
        pdf.close()
    def matches(region, asset):
        if int(asset.get("page") or 0) != region["page"] or not asset.get("bbox"):
            return False
        try:
            a, b = pymupdf.Rect(region["bbox"]), pymupdf.Rect(asset["bbox"])
            return a.intersects(b) and (a & b).get_area() >= 0.2 * min(a.get_area(), b.get_area())
        except Exception:
            return False
    for region in regions:
        region["asset_ids"] = [a.get("id") for a in asset_inventory if matches(region, a)]
        region["placed"] = any(asset.get("file") and
                               (asset.get("id") in region["asset_ids"]) for asset in asset_inventory)
    for box in boxes:
        page_blocks = [b for b in doc.blocks if b.page == box["page"] and b.bbox]
        box_rect = pymupdf.Rect(box["bbox"])
        box["block_ids"] = [b.id for b in page_blocks if box_rect.intersects(pymupdf.Rect(b.bbox))]
        box["represented"] = bool(box["block_ids"])
    return {"available": True, "source_image_regions": len(regions),
            "unmatched_source_images": [r for r in regions if not r["placed"]][:100],
            "source_text_frames": len(boxes), "unrepresented_source_frames": [b for b in boxes
                                                                                if not b["represented"]][:100],
            "images": regions, "frames": boxes}


def _run_book_audit(s, db, jid: str, vault: Path | None = None) -> dict:
    from .enrich import coverage_report
    from .layout_team import audit_export_assets, audit_finished_note, audit_markdown
    from .prepare import load_document
    from .safeio import atomic_write_json, atomic_write_text, sha256_file

    job = db.job(jid)
    doc = load_document(s.workspace / "jobs" / jid / "document.json")
    source_problem = "prepared document unavailable"
    if doc is None and job.get("source_path"):
        from .extraction import extract
        try:
            doc = extract(job["source_path"])
        except (OSError, ValueError, RuntimeError) as exc:
            source_problem = f"could not read original source ({type(exc).__name__})"
    coverage = coverage_report(db, jid, doc,
                               image_gap_review=s.data.get("export", {}).get("image_gap_review", True)) if doc else {
                                   "source_problem": source_problem}
    vault = vault or _latest_export(db, jid)
    manifest = {}
    layout_findings, asset_report = [], None
    source_inventory = {"available": False, "reason": "prepared document unavailable"}
    visual_findings = 0
    output_findings = 0
    if vault and vault.is_dir():
        try:
            manifest = json.loads((vault / "manifest.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
        generated_hashes = manifest.setdefault("generated_hashes", {})
        if doc:
            source_inventory = _source_visual_inventory(doc, manifest.get("asset_inventory") or [])
        for note in sorted(vault.rglob("*.md")):
            if ".layout-backup" in note.relative_to(vault).parts or note.name in (
                             "00 - Layout report.md", "00 - Asset audit.md", "00 - Book audit.md",
                             "00 - Visual check.md", "00 - Note second opinion.md"):
                continue
            text = note.read_text(encoding="utf-8")
            found = audit_markdown(text, assets_dir=vault)
            if s.data.get("export", {}).get("finished_note_audit", True):
                found.extend(audit_finished_note(text, assets_dir=vault))
            layout_findings.extend({"note": note.relative_to(vault).as_posix(), **f} for f in found)
        if s.data.get("export", {}).get("crop_recheck", True):
            asset_report = audit_export_assets(vault, manifest.get("asset_inventory") or [])
            if asset_report["findings"]:
                asset_lines = ["# Exported asset recheck", "",
                               f"- Assets checked: {asset_report['checked_assets']}",
                               f"- Findings: {asset_report['unresolved']}", ""]
                asset_lines.extend(f"- {f['rule_id']}: {f.get('asset') or f.get('asset_id')}: {f['detail']}"
                                   for f in asset_report["findings"])
                asset_path = vault / "00 - Asset audit.md"
                atomic_write_text(asset_path, "\n".join(asset_lines) + "\n")
                generated_hashes[asset_path.name] = sha256_file(asset_path)
        visual_path = vault / "00 - Visual check.md"
        if visual_path.is_file():
            visual_findings = max(0, len(re.findall(r"(?m)^- .+?:", visual_path.read_text(encoding="utf-8"))) - 1)
        output_findings = int((manifest.get("output_checks") or {}).get("unresolved", 0))
    failures = []
    if coverage.get("source_problem"):
        failures.append("source file could not be checked")
    if (coverage.get("missing_from_extraction") or coverage.get("untranslated_count")
            or coverage.get("number_mismatch_count")):
        failures.append("source coverage or translation checks found gaps")
    if coverage.get("source_sentences") and coverage.get("extraction_coverage_percent") is None:
        failures.append("source coverage could not be measured")
    if not vault or not vault.is_dir():
        failures.append("no exported note vault exists")
    if layout_findings:
        failures.append("finished-note audit has unresolved findings")
    if output_findings or (manifest.get("text_guard") or {}).get("missing_words"):
        failures.append("translated output is missing or suspicious")
    if asset_report and any(f["rule_id"] in ("ASSET001", "ASSET002") for f in asset_report["findings"]):
        failures.append("an embedded or manifest asset file is missing")
    if source_inventory.get("unmatched_source_images") or source_inventory.get("unrepresented_source_frames"):
        failures.append("source image/frame inventory has unverified material")
    report = {
        "job": jid, "title": job.get("title"), "vault": str(vault) if vault else None,
        "coverage": coverage, "finished_note_findings": layout_findings,
        "asset_recheck": asset_report, "source_visual_inventory": source_inventory,
        "visual_findings": visual_findings, "output_findings": output_findings,
        "gate": {"passed": not failures, "failures": failures,
                 "enforced": s.data.get("export", {}).get("audit_book_gate", True)},
    }
    if not report["gate"]["enforced"]:
        report["gate"]["passed"] = True
    report_path = (vault / "00 - Book audit.md") if vault and vault.is_dir() else \
        (s.workspace / "jobs" / jid / "book-audit.json")
    if report_path.suffix == ".md":
        lines = [f"# Book completion audit: {job.get('title') or jid}", "",
                 f"- Job: `{jid}`", f"- Gate: **{'passed' if report['gate']['passed'] else 'failed'}**",
                 f"- Finished-note findings: {len(layout_findings)}",
                 f"- Output findings: {output_findings}", f"- Visual findings: {visual_findings}",
                 f"- Source image regions: {source_inventory.get('source_image_regions', 'not checked')}",
                 f"- Unmatched source images: {len(source_inventory.get('unmatched_source_images') or [])}",
                 f"- Source text frames: {source_inventory.get('source_text_frames', 'not checked')}",
                 f"- Unrepresented frames: {len(source_inventory.get('unrepresented_source_frames') or [])}", ""]
        lines.extend(f"- Gate issue: {reason}" for reason in failures)
        if layout_findings:
            lines += ["", "## Finished-note findings", ""]
            lines.extend(f"- {f['note']}:{f['line']} {f['rule_id']}: {f['detail']}" for f in layout_findings)
        if asset_report and asset_report["findings"]:
            lines += ["", "## Asset recheck", ""]
            lines.extend(f"- {f['rule_id']} {f.get('asset') or f.get('asset_id')}: {f['detail']}"
                         for f in asset_report["findings"])
        if coverage.get("missing"):
            lines += ["", "## Source coverage gaps", ""]
            lines.extend(f"- page {m.get('page') or '?'}: {m.get('sentence')}" for m in coverage["missing"])
        atomic_write_text(report_path, "\n".join(lines) + "\n")
        generated_hashes[report_path.name] = sha256_file(report_path)
        manifest["book_audit"] = {"report": report_path.name, "passed": report["gate"]["passed"],
                                  "failures": failures}
        if failures and report["gate"]["enforced"]:
            manifest["status"] = "unverified"
            index_path = vault / "00 - Index.md"
            if index_path.is_file():
                generated = generated_hashes.get(index_path.name) == sha256_file(index_path)
                index = index_path.read_text(encoding="utf-8")
                index = index.replace("Status: **reviewed**", "Status: **unverified**")
                if "Whole-book audit has unresolved findings" not in index:
                    index += "\n> [!warning] Whole-book audit has unresolved findings. See `00 - Book audit.md`.\n"
                atomic_write_text(index_path, index)
                if generated:
                    generated_hashes[index_path.name] = sha256_file(index_path)
        atomic_write_json(vault / "manifest.json", manifest)
    else:
        atomic_write_json(report_path, report)
    report["report_path"] = str(report_path)
    return report


def cmd_audit_book(args):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    result = _run_book_audit(s, db, jid)
    out(args, result, f"Book audit {'passed' if result['gate']['passed'] else 'failed'}; "
                      f"{len(result['gate']['failures'])} gate issue(s). Report: {result['report_path']}")
    return EXIT_OK if result["gate"]["passed"] else EXIT_GATE


def cmd_polish(args):
    from .enrich import polish_all, polish_sample
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    source_path = db.job(jid).get("source_path")
    if source_path:
        s = _effective_for_book(s, source_path)
    if args.all:
        if not s.data.get("quality", {}).get("polish_all_enabled", False):
            print("Full-book polish is off. Enable quality.polish_all_enabled, then run `tab polish JOB --all`.",
                  file=sys.stderr)
            return EXIT_CONFIG
        completion_path = s.workspace / "jobs" / jid / "polish-completion.json"
        count = _pending_polish_count(db, jid, completion_path)
        estimate = {"summary_calls_up_to": 0, "polish_paragraphs_up_to": count,
                    "polish_calls_up_to": _polish_call_estimate(count)}
        if not _confirm_enrichment(args, estimate, action="full-book polish"):
            return EXIT_PAUSED
        result = polish_all(db, jid, _role_enricher(s, "reviewer_1"), completion_path)
    else:
        result = polish_sample(db, jid, _role_enricher(s, "reviewer_1"), args.sample)
    if args.json:
        return out(args, result) or EXIT_OK
    label = "Full book" if args.all else "Sample"
    print(f"{label} polish: {result.get('sampled', 0)} sampled, "
          f"{len(result.get('polished', []))} accepted, {len(result.get('rejected', []))} rejected, "
          f"{len(result.get('unreviewed', []))} unreviewed.")
    if result.get("note"):
        print("Note: " + result["note"])
    for rejected in result.get("rejected", []):
        print(f"  ! {rejected.get('id')}: {rejected.get('detail')}")
    for block_id in result.get("unreviewed", []):
        print(f"  ! {block_id}: no complete review; original translation retained")
    return EXIT_OK


def cmd_check_notes(args):
    from .layout_team import audit_finished_note, audit_markdown
    from .safeio import atomic_write_json, atomic_write_text
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    source_path = db.job(jid).get("source_path")
    if source_path:
        s = _effective_for_book(s, source_path)
    vault = _latest_export(db, jid)
    if not vault or not vault.is_dir():
        print("No exported note vault yet. Run `tab export` first.", file=sys.stderr)
        return EXIT_GATE
    requested = args.sample or s.data.get("export", {}).get("note_check_sample", 8)
    note_paths = sorted(p for p in vault.glob("[0-9][0-9][0-9]*.md")
                        if p.name not in ("00 - Layout report.md",))
    import random
    rng = random.Random(jid)
    sampled = sorted(rng.sample(note_paths, min(requested, len(note_paths))))
    report = {"job": jid, "vault": str(vault), "sampled": [p.name for p in sampled],
              "findings": [], "ai_findings": [], "ai_error": None}
    for path in sampled:
        text = path.read_text(encoding="utf-8")
        for finding in audit_markdown(text, assets_dir=vault) + audit_finished_note(text, assets_dir=vault):
            report["findings"].append({"note": path.name, **finding})
    manifest_path = vault / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    sampled_names = set(report["sampled"])
    report["findings"].extend(
        {"note": finding.get("note"), **finding}
        for finding in (manifest.get("output_checks") or {}).get("findings", [])
        if finding.get("note") in sampled_names
    )
    if s.data.get("export", {}).get("note_second_opinion", False) and sampled:
        bundle = _role_ai(s, "reviewer_1")
        if bundle:
            try:
                from .providers import parse_json
                for path in sampled:
                    text = path.read_text(encoding="utf-8")
                    prompt = (
                        "You are a second reviewer inspecting FINISHED translated book notes as the reader sees them. "
                        "Report only concrete issues: layout damage, duplicated/missing content, likely mistranslation, "
                        "or suspicious quantities. Do not rewrite. Be cautious and say when uncertain. "
                        'Return JSON only: {"findings":[{"kind":"layout|duplication|mistranslation|quantity|other",'
                        '"severity":"low|medium|high","excerpt":"short exact excerpt","explanation":"brief reason"}]}\n\n'
                        f"NOTE: {path.name}\n\n{text[:12000]}"
                    )
                    result = bundle["provider"].run(bundle["model"], prompt, bundle["timeout"])
                    parsed = parse_json(result.text) or {}
                    for finding in parsed.get("findings", []):
                        if isinstance(finding, dict):
                            report["ai_findings"].append({"note": path.name, **finding})
            except Exception as exc:  # noqa: BLE001 - optional second opinion must not damage the output
                report["ai_error"] = f"{type(exc).__name__}: {str(exc)[:240]}"
    report_path = vault / "00 - Note second opinion.json"
    atomic_write_json(report_path, report)
    lines = ["# Finished-note second opinion", "", f"- Job: `{jid}`",
             f"- Notes sampled: {len(sampled)}", f"- Deterministic findings: {len(report['findings'])}",
             f"- Reviewer findings: {len(report['ai_findings'])}", ""]
    for finding in report["findings"]:
        lines.append(f"- {finding.get('note', '')} {finding.get('rule_id', finding.get('kind', 'check'))}: "
                     f"{finding.get('detail', finding.get('examples', ''))}")
    for finding in report["ai_findings"]:
        lines.append(f"- {finding['note']} {finding.get('kind', 'review')}: "
                     f"{finding.get('explanation', '')} — {finding.get('excerpt', '')}")
    if report["ai_error"]:
        lines += ["", f"Reviewer could not complete: {report['ai_error']}"]
    if not report["findings"] and not report["ai_findings"]:
        lines.append("No findings in the sampled notes. This sample is not proof that the whole book is correct.")
    atomic_write_text(vault / "00 - Note second opinion.md", "\n".join(lines) + "\n")
    out(args, report, f"Checked {len(sampled)} finished note(s); {len(report['findings'])} deterministic and "
                      f"{len(report['ai_findings'])} reviewer finding(s). No notes were rewritten.")
    return EXIT_OK


def _role_ai(s, role: str) -> dict | None:
    """Provider bundle for an optional helper role (vision / layout), or None when not configured."""
    from .providers import make
    r = s.route(role)
    if not r:
        return None
    pid, model = r
    pcfg = (s.data.get("providers") or {}).get(pid)
    if not pcfg or not pcfg.get("enabled", True):
        print(f"! roles.{role}: provider '{pid}' is not configured/enabled; skipped", file=sys.stderr)
        return None
    from .providers import is_local_kind
    if not is_local_kind(pcfg) and (s.data.get("privacy") or {}).get("cloud_document_transfer") is not True:
        print(f"! roles.{role}: '{pid}' is an online service and sending book content online is not allowed "
              "(privacy.cloud_document_transfer); skipped", file=sys.stderr)
        return None
    return {"provider": make(pid, pcfg), "model": model,
            "provider_id": pid,
            "timeout": int(s.data.get("orchestration", {}).get("timeout_seconds") or 600)}


def _role_enricher(s, role: str):
    """Adapt a configured route to enrich's task-name provider interface."""
    bundle = _role_ai(s, role)
    if not bundle:
        return None

    class RoutedProvider:
        def run(self, _task, prompt, _timeout):
            return bundle["provider"].run(bundle["model"], prompt, bundle["timeout"])

    return RoutedProvider()


def _continuation_reviewers(s):
    """Return two privacy-approved distinct reviewer callbacks, or an empty list."""
    from .providers import parse_json
    bundles = [_role_ai(s, "reviewer_1"), _role_ai(s, "reviewer_2")]
    if any(bundle is None for bundle in bundles):
        return []
    routes = {(bundle["provider_id"], bundle["model"]) for bundle in bundles}
    if len(routes) < 2:
        print("! extraction.repair_continuations: reviewer routes must be independent; skipped",
              file=sys.stderr)
        return []

    def callback_for(bundle):
        def review(prompt):
            result = bundle["provider"].run(bundle["model"], prompt, bundle["timeout"])
            return parse_json(str(getattr(result, "text", result)))
        return review

    return [callback_for(bundle) for bundle in bundles]


def _last_export_path(db, job_id):
    done = [event for event in db.events(job_id, limit=100000) if event["type"] == "exported"]
    return Path(done[-1]["data"]["path"]) if done else None


def cmd_open(args):
    """Open the folder with the translated book in the file manager (Explorer / Finder)."""
    s = _settings(args)
    db = _ledger(s)
    target = s.output_dir
    try:
        jid = _resolve_job(db, args.job)
        target = _last_export_path(db, jid) or target
    except SystemExit:
        pass
    if args.what == "books":
        target = _books_folders(s)[0]
        target.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        print("Nothing has been exported yet. Translate a book (tab start <book>) and run: tab export", file=sys.stderr)
        return EXIT_ERR
    print(f"Opening {target}")
    if not getattr(args, "print_only", False):
        if os.name == "nt":
            os.startfile(str(target))  # noqa: S606 - opens a folder in Explorer
        else:
            import subprocess
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(target)],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return EXIT_OK


def cmd_coverage(args):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    report, human, code = _coverage_result(s, db, jid)
    out(args, report, human)
    return code


def _coverage_result(s, db, jid, *, notes_dir=None):
    from .enrich import coverage_report
    from .prepare import load_document, prepare_document

    doc = load_document(s.workspace / "jobs" / jid / "document.json")
    settings_data = getattr(s, "data", {})
    if doc is None:
        doc = prepare_document(db.job(jid)["source_path"], settings_data.get("extraction", {}), ocr=False)
    if notes_dir is None and hasattr(db, "events"):
        previous = _last_export_path(db, jid)
        if previous is not None and previous.is_dir():
            notes_dir = previous
    output_root = getattr(s, "output_dir", s.workspace / "output")
    if notes_dir is None and output_root.is_dir():
        for manifest_path in output_root.glob("*/manifest.json"):
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if manifest.get("job") == jid:
                notes_dir = manifest_path.parent
                break
    extraction_settings = settings_data.get("extraction", {})
    box_count_measured = not (
        str(getattr(doc, "format", "")).lower() == "pdf"
        and extraction_settings.get("repair_text") is False
    )
    import inspect
    coverage_kwargs = {}
    supported = inspect.signature(coverage_report).parameters
    if "notes_dir" in supported:
        coverage_kwargs["notes_dir"] = notes_dir
    if "box_count_measured" in supported:
        coverage_kwargs["box_count_measured"] = box_count_measured
    if "image_gap_review" in supported:
        coverage_kwargs["image_gap_review"] = settings_data.get("export", {}).get("image_gap_review", True)
    if hasattr(s, "data"):
        r = coverage_report(db, jid, doc, **coverage_kwargs)
    else:  # compatibility for external embedding callers with a minimal settings shim
        r = coverage_report(db, jid, doc)
    not_measured = False
    if r.get("source_problem"):
        ext_line = (f"Extraction: NOT CHECKED - the original file cannot be read any more ({r['source_problem']}).\n"
                    "  Put the book back where it was to check this part.")
    elif r["extraction_coverage_percent"] is None:
        ext_line = ("Extraction: NOT CHECKED - the original has no sentences of 8 or more words to compare "
                    "(very short texts cannot be checked this way).")
        # A nonempty source that yields no measurable sentence must never pass as "0 missing" (finding 30).
        not_measured = bool(r.get("source_has_text"))
    else:
        ext_line = (f"Extraction: {r['extraction_coverage_percent']}% of {r['source_sentences']} source sentences "
                    f"found ({r['missing_from_extraction']} missing)")
    human = (ext_line + "\n"
                 f"Translation: {r['translation_coverage_percent']}% of {r['blocks_total']} blocks translated "
                 f"({r['untranslated_count']} untranslated, {r['number_mismatch_count']} with different numbers)"
                 + _coverage_box_line(r.get("box_counts")))
    box_counts = r.get("box_counts")
    bad = (r.get("source_problem") or r["missing_from_extraction"] or r["untranslated_count"]
           or r["number_mismatch_count"] or not_measured
           or (box_counts is not None and (
               box_counts.get("missing") or box_counts.get("source") is None
               or (box_counts.get("source", 0) > 0 and box_counts.get("notes") is None)
           )))
    return r, human, EXIT_GATE if bad else EXIT_OK


def _coverage_box_line(box_counts):
    """Human-readable source-to-note box check appended to tab coverage."""
    if not box_counts:
        return ""
    source, notes = box_counts.get("source"), box_counts.get("notes")
    if source is None:
        return f"\nBoxes: source count not measured ({box_counts.get('problem') or 'box detection is disabled'})."
    if notes is None:
        return f"\nBoxes: {source} in source; notes not checked ({box_counts.get('problem') or 'not available'})."
    missing = box_counts.get("missing") or 0
    return f"\nBoxes: {source} in source, {notes} in notes ({missing} missing)."


def cmd_merge(args):
    from . import exporters
    from .merge import merge_books
    s = _settings(args)
    db = _ledger(s)
    jids = [_resolve_job(db, j) for j in args.jobs]
    if s.data.get("merge", {}).get("semantic_enabled"):
        from .merge import semantic_merge_books
        bundle = _role_ai(s, "reviewer_1")
        assets_by_job = {}
        for job_id in jids:
            exported = [event for event in db.events(job_id, limit=100000) if event["type"] == "exported"]
            if not exported:
                continue
            export_path = Path(exported[-1]["data"].get("path") or "")
            try:
                manifest = json.loads((export_path / "manifest.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if manifest.get("asset_manifest"):
                assets_by_job[job_id] = {
                    "assets": manifest["asset_manifest"], "asset_dir": str(export_path / "assets"),
                }
        book = semantic_merge_books(
            jids, db, args.title, provider=bundle,
            cache_dir=s.workspace / "cache" / "semantic-merge",
            assets_by_job=assets_by_job,
        )
    else:
        book = merge_books(jids, db, args.title)
    from .pipeline import drop_duplicate_title_headings
    drop_duplicate_title_headings(book["chapters"])
    fmts = [f.strip() for f in args.format.split(",") if f.strip()]
    paths = exporters.export(book, Path(args.out) if args.out else s.output_dir / "merged",
                              fmts, split=args.split)
    report = book.get("merge_report")
    human = f"Merged {len(jids)} book(s) into {len(paths)} file(s)."
    if report:
        human += (f" Semantic merge: {report['assigned_sections']}/{report['source_sections']} source sections "
                  f"retained, {report['syntheses_accepted']} synthesis note(s) accepted.")
        if report.get("fallback"):
            human += f" Fallback: {report['fallback']}."
    out(args, {"written": [str(p) for p in paths], "merge_report": report}, human)
    return EXIT_OK


def cmd_corpus_run(args):
    from .corpus import run

    s = _settings(args)
    problems = config.validate(s)
    if problems:
        print("Cannot run corpus - fix these settings first:\n" + "\n".join(f"  - {p}" for p in problems),
              file=sys.stderr)
        return EXIT_CONFIG
    try:
        result = run(Path(args.folder), s, str(s.path) if s.path else None, redo=args.redo)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_CONFIG
    out(args, result, (
        f"Corpus: {result['discovered']} book(s), {len(result['skipped'])} reference-only exclusion(s), "
        f"{result['failed']} failure(s), {len(result['merges'])} group merge(s)."
    ))
    if not args.json:
        for item in result["skipped"]:
            print(f"Skipped reference-only book: {item['path']} ({', '.join(item['patterns'])})")
        for item in result["books"]:
            if item["status"] != "complete":
                print(f"Failed {item['path']} at {item.get('stage', 'unknown stage')}.")
    return EXIT_GATE if result["failed"] or any(m["status"] != "complete" for m in result["merges"]) else EXIT_OK


def cmd_dashboard(args):
    from .dashboard import run_dashboard
    return run_dashboard(args, _settings(args), _ledger)


def cmd_events(args):
    s = _settings(args)
    db = _ledger(s)
    jid = _resolve_job(db, args.job)
    return out(args, db.events(jid, 0, args.limit)) or EXIT_OK


def build_parser():
    p = argparse.ArgumentParser(prog="tab", description="Translate Any Book - translate whole books with the AI "
                                "tools you already have. One universe. Every book. Every language.")
    p.add_argument("--version", action="version", version=f"Translate Any Book {__version__}")
    p.add_argument("--settings", help="path to settings.yaml (default: ./settings.yaml or $TAB_SETTINGS)")
    p.add_argument("--no-banner", action="store_true")
    p.add_argument("--no-color", action="store_true")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("setup", help="friendly setup wizard (choose AI tools, models, language)")
    modes = sp.add_mutually_exclusive_group()
    modes.add_argument("--menu", action="store_true", help="configure roles, language, OCR and output folder")
    modes.add_argument("--easy", action="store_true", help="choose a language and one tool with guided defaults")
    modes.add_argument("--quick", action="store_true", help="accept recommended choices")
    modes.add_argument("--non-interactive", action="store_true")
    sp.add_argument("--target")
    sp.add_argument("--translator")
    sp.add_argument("--reviewer")
    sp.add_argument("--reviewer2")
    sp.add_argument("--judge")
    sp.add_argument("--vision", metavar="TOOL:MODEL", help="picture and crop reviewer for non-interactive setup")
    sp.add_argument("--layout", metavar="TOOL:MODEL", help="note layout editor for non-interactive setup")
    sp.add_argument("--ocr-engine", choices=["off", "auto", "mineru", "ollama", "rapidocr"],
                    help="configure local OCR for scanned pages")
    sp.add_argument("--ocr-model", help="installed local vision model for Ollama OCR")
    sp.add_argument("--doclayout", action=argparse.BooleanOptionalAction,
                    help="use installed DocLayout-YOLO weights for PDF crops")
    sp.add_argument("--profile")
    sp.add_argument("--allow-cloud", action="store_true")
    sp.set_defaults(fn=cmd_setup)
    sub.add_parser("doctor", help="check this computer, installed AI tools and settings").set_defaults(fn=cmd_doctor)
    sub.add_parser("providers", help="list configured and supported AI providers").set_defaults(fn=cmd_providers)
    sp = sub.add_parser("models", help="list models a provider offers")
    sp.add_argument("provider", nargs="?")
    sp.set_defaults(fn=cmd_models)
    sp = sub.add_parser("config", help="see, change, explain or undo settings",
                        description="tab config show [--changed] | validate | get KEY | set KEY VALUE | "
                                    "explain KEY [--language id] | preset NAME | undo | history")
    sp.add_argument("action", choices=["show", "validate", "get", "set", "explain", "preset", "undo", "history"])
    sp.add_argument("key", nargs="?", help="setting name like export.formats, or a preset name")
    sp.add_argument("value", nargs="?", help="new value (YAML), for `set`")
    sp.add_argument("--changed", action="store_true", help="with show: only what differs from the defaults")
    sp.add_argument("--language", choices=["en", "id"], default="en", help="language of `explain`")
    sp.add_argument("--for-run", action="store_true")
    sp.set_defaults(fn=cmd_config)
    sp = sub.add_parser("plan", help="read a book and estimate the work (no AI calls)")
    sp.add_argument("book")
    sp.add_argument("--chapters", help="only these chapters, e.g. 11 or 3,5 or 2-4")
    sp.set_defaults(fn=cmd_plan)
    sp = sub.add_parser("start", help="translate a book (or continue a job)")
    sp.add_argument("book", nargs="?")
    sp.add_argument("--limit", type=_positive_int, help="only process the first N chunks (small real test)")
    sp.add_argument("--chapters", help="only these chapters, e.g. 11 or 3,5 or 2-4 (see `tab plan`)")
    sp.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    sp.add_argument("--export", action="store_true", help="export automatically when everything passed")
    sp.add_argument("--redo", action="store_true", help="create a fresh job for this source")
    sp.add_argument("--allow-retranslate", action="store_true", help="confirm mass re-translation")
    sp.add_argument("--allow-split-risk", action="store_true",
                    help="after inspecting the reported PDF paragraph pairs, override the split-ratio gate")
    sp.set_defaults(fn=cmd_start)
    sp = sub.add_parser("auto", help="plan, translate, export and check coverage in one run")
    sp.add_argument("book", help="book filename or path")
    sp.add_argument("--yes", action="store_true", help="confirm the run without an interactive prompt")
    sp.set_defaults(fn=cmd_auto, auto=True, export=True, limit=None, chapters=None,
                    redo=False, allow_retranslate=False, allow_split_risk=False)
    sp = sub.add_parser("upgrade", help="re-read a changed job and reuse unchanged translations")
    sp.add_argument("job", nargs="?", help="job id or title")
    sp.add_argument("--yes", action="store_true", help="confirm any newly queued translation work")
    sp.add_argument("--allow-retranslate", action="store_true",
                    help="approve an upgrade when many old source blocks changed")
    sp.add_argument("--limit", type=_positive_int, help="only process the first N upgraded chunks")
    sp.set_defaults(fn=cmd_upgrade)
    sub.add_parser("status", help="progress, cost and next step").set_defaults(fn=cmd_status)
    for name, fn, h in (("pause", cmd_pause, "pause after current tasks"),
                        ("cancel", cmd_cancel, "cancel a job (keeps everything done)"),
                        ("resume", cmd_resume, "continue a paused/partial job"),
                        ("review", cmd_review, "show parts that need a human decision")):
        sp = sub.add_parser(name, help=h)
        sp.add_argument("job", nargs="?")
        sp.add_argument("--limit", type=_positive_int)
        if name == "resume":   # resume never asks; accept --yes like `start` so scripts and AIs can use both
            sp.add_argument("--yes", "-y", action="store_true", help=argparse.SUPPRESS)
        sp.add_argument("--export", action="store_true")
        sp.set_defaults(fn=fn)
    sp = sub.add_parser("audit", help="language audit of a sample of passed paragraphs (reports findings)")
    sp.add_argument("job", nargs="?")
    sp.add_argument("--sample", type=int, default=30)
    sp.add_argument("--repair", action="store_true", help="bounded repair; requires quality.audit_repair_enabled")
    sp.add_argument("--yes", action="store_true", help="confirm the displayed AI-call estimate")
    sp.set_defaults(fn=cmd_audit)
    sp = sub.add_parser("audit-book", help="whole-book completion gate: source coverage, notes, figures and assets")
    sp.add_argument("job", nargs="?")
    sp.set_defaults(fn=cmd_audit_book)
    sp = sub.add_parser("check-notes", help="sample finished notes for layout, duplication, mistranslation and quantities")
    sp.add_argument("job", nargs="?")
    sp.add_argument("--sample", type=_positive_int, help="number of chapter notes to inspect")
    sp.set_defaults(fn=cmd_check_notes)
    sp = sub.add_parser("polish", help="polish translated paragraphs (safe changes only)")
    sp.add_argument("job", nargs="?")
    sp.add_argument("--sample", type=_positive_int, default=60, help="number of paragraphs to sample")
    sp.add_argument("--all", action="store_true", help="polish every eligible paragraph; requires opt-in setting")
    sp.add_argument("--yes", action="store_true", help="confirm the displayed AI-call estimate")
    sp.set_defaults(fn=cmd_polish)
    sp = sub.add_parser("coverage", help="prove nothing was lost: source -> extraction -> translation (no AI)")
    sp.add_argument("job", nargs="?")
    sp.set_defaults(fn=cmd_coverage)
    sp = sub.add_parser("merge", help="combine several translated books on one subject into one output")
    sp.add_argument("jobs", nargs="+")
    sp.add_argument("--title", required=True)
    sp.add_argument("--format", default="obsidian")
    sp.add_argument("--split", choices=["book", "chapter"], default="book")
    sp.add_argument("--out")
    sp.set_defaults(fn=cmd_merge)
    sp = sub.add_parser("corpus-run", help="translate, audit, export and optionally merge books in a folder")
    sp.add_argument("folder", help="folder containing supported book files and optional subfolders")
    sp.add_argument("--redo", action="store_true", help="create fresh jobs instead of resuming existing jobs")
    sp.set_defaults(fn=cmd_corpus_run)
    sp = sub.add_parser("approve", help="accept a blocked chunk after checking it yourself")
    sp.add_argument("job")
    sp.add_argument("chunk")
    sp.add_argument("--note")
    sp.set_defaults(fn=cmd_approve)
    sp = sub.add_parser("retry", help="send blocked chunk(s) back for another repair round")
    sp.add_argument("job", nargs="?", help="default: the most recent job")
    sp.add_argument("chunk", nargs="?")
    sp.set_defaults(fn=cmd_retry)
    sp = sub.add_parser("analyze", help="let the lead AI study the book first (shown to you; used after --approve)")
    sp.add_argument("book")
    sp.add_argument("--approve", action="store_true", help="use the (possibly edited) analysis for this book")
    sp.add_argument("--again", action="store_true", help="analyse again, replacing the proposal")
    sp.set_defaults(fn=cmd_analyze)
    sp = sub.add_parser("lessons", help="terms TAB learned while translating; confirm them for all books")
    sp.add_argument("job", nargs="?", help="default: the most recent job")
    sp.add_argument("--confirm", metavar="TERM", help="use this learned term in every book of this language")
    sp.add_argument("--forget", metavar="TERM", help="remove a learned term")
    sp.set_defaults(fn=cmd_lessons)
    sp = sub.add_parser("open", help="open the folder with your translated book (or: tab open books)")
    sp.add_argument("what", nargs="?", choices=["result", "books"], default="result")
    sp.add_argument("--job")
    sp.add_argument("--print-only", action="store_true", help=argparse.SUPPRESS)
    sp.set_defaults(fn=cmd_open)
    sp = sub.add_parser("export", help="write the translated book: Obsidian, Markdown, Word (docx), PDF, EPUB, HTML, TXT")
    sp.add_argument("job", nargs="?")
    sp.add_argument("--out")
    sp.add_argument("--allow-unverified", action="store_true")
    sp.add_argument("--format", help="comma list: obsidian,markdown,docx,pdf,epub,html,txt (default from settings)")
    sp.add_argument("--split", choices=["book", "chapter"], help="one file for the whole book or one per chapter")
    sp.add_argument("--bilingual", action="store_true", help="show the original text under each translated block")
    sp.add_argument("--yes", action="store_true", help="confirm displayed optional AI-call estimates")
    sp.set_defaults(fn=cmd_export)
    sp = sub.add_parser("dashboard", help="live progress view (no AI calls)")
    sp.add_argument("--web", action="store_true", help="open the local web dashboard (127.0.0.1 only)")
    sp.add_argument("--port", type=int, default=8765)
    sp.add_argument("--once", action="store_true")
    sp.set_defaults(fn=cmd_dashboard)
    sp = sub.add_parser("events", help="raw event log of a job")
    sp.add_argument("job", nargs="?")
    sp.add_argument("--limit", type=_positive_int, default=200)
    sp.set_defaults(fn=cmd_events)
    return p


_GLOBAL_FLAGS = ("--json", "--no-banner", "--no-color")


def _hoist_global_options(argv: list[str]) -> list[str]:
    """Allow `tab setup --settings x.yaml` as well as `tab --settings x.yaml setup`: people and AIs type both."""
    front, rest, i = [], [], 0
    while i < len(argv):
        a = argv[i]
        if a == "--":
            rest.extend(argv[i:])
            break
        if a in _GLOBAL_FLAGS:
            front.append(a)
        elif a == "--settings" and i + 1 < len(argv):
            front += [a, argv[i + 1]]
            i += 1
        elif a.startswith("--settings="):
            front.append(a)
        else:
            rest.append(a)
        i += 1
    return front + rest


def main(argv=None) -> int:
    if os.name == "nt":
        for st in (sys.stdout, sys.stderr):
            try:
                st.reconfigure(encoding="utf-8")
            except (AttributeError, ValueError):
                pass
    args = build_parser().parse_args(_hoist_global_options(sys.argv[1:] if argv is None else list(argv)))
    if args.no_color:
        os.environ["NO_COLOR"] = "1"
    if not args.json and not args.no_banner and args.cmd in ("setup", "start", "doctor", "dashboard", "resume"):
        try:
            enabled = config.load(args.settings).data["banner"]["enabled"]
        except Exception:  # noqa: BLE001
            enabled = True
        show_banner(enabled=enabled, color=not args.no_color, version=__version__)
    try:
        try:
            return int(args.fn(args) or 0)
        except Exception as e:  # noqa: BLE001 - a stopped job is a normal state, not a crash
            from .pipeline import JobBusy, Paused
            if isinstance(e, JobBusy):
                print(str(e), file=sys.stderr)
                return EXIT_PAUSED
            if isinstance(e, Paused):
                print(f"The job is stopped ({e}). Continue it with `tab resume`, or check `tab status`.",
                      file=sys.stderr)
                return EXIT_PAUSED
            raise
    except config.ConfigError as e:
        print(f"Settings problem: {e}", file=sys.stderr)
        return EXIT_CONFIG
    except KeyboardInterrupt:
        print("\nStopped. Everything finished so far is saved; continue with `tab resume`.", file=sys.stderr)
        return EXIT_PAUSED
    except Exception as e:  # noqa: BLE001 - last resort: a clear message; full details with TAB_DEBUG=1
        if os.environ.get("TAB_DEBUG"):
            raise
        print(f"Unexpected error in `tab {args.cmd}`: {type(e).__name__}: {e}\n"
              "Your work so far is saved. Run the same command with TAB_DEBUG=1 set to see the details, and "
              "include them when you report the problem.", file=sys.stderr)
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
