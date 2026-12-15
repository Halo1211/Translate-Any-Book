"""Translation workflow: plan -> translate -> deterministic checks -> independent reviews -> judge -> targeted
repair -> whole-book gate -> export. The scheduler is deterministic: it never asks an AI what to do next, and
waiting/idle/progress reporting costs zero inference calls."""
from __future__ import annotations

import json
import hashlib
from collections import Counter
import os
import shutil
import re
import random
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict
from pathlib import Path

import yaml

from . import checks, prompts
from .config import Settings
from .book_profile import term_from_issue
from .ledger import DONE_STATES, Ledger
from .providers import ProviderError, is_local_kind, make, parse_json
from .safeio import atomic_write_json, atomic_write_text, contained, safe_slug, sha256_file, sha256_text

SEVERE = ("critical", "high")


# ------------------------------------------------------------------------------------ response schemas
# Validated inside Engine.call(), i.e. inside the bad-output retry/fallback boundary, so a malformed answer is
# retried instead of crashing the scheduler or being trusted as a completed task.

def _need_list(obj, key: str, where: str) -> list:
    if not isinstance(obj, dict):
        raise ProviderError("bad_output", f"{where}: expected one JSON object, got {type(obj).__name__}")
    value = obj.get(key)
    if not isinstance(value, list):
        raise ProviderError("bad_output", f"{where}: '{key}' must be a list, got {type(value).__name__}")
    return value


def validate_translations(obj):
    """`{"translations": null}` (or a wrong item shape) used to raise TypeError outside retry handling."""
    for it in _need_list(obj, "translations", "translator answer"):
        if not isinstance(it, dict) or it.get("id") in (None, "") or not isinstance(it.get("text"), str):
            raise ProviderError("bad_output", "translator answer: every item needs an 'id' and a text string")
    return obj


def review_covers(obj, ids) -> bool:
    """True when a (fresh or cached) review proves it looked at every selected item."""
    if not isinstance(obj, dict) or not isinstance(obj.get("reviewed_ids"), list):
        return False
    return {str(x) for x in obj["reviewed_ids"]} == {str(i) for i in ids}


def validate_review(ids):
    ids = [str(i) for i in ids]

    def check(obj):
        for it in _need_list(obj, "issues", "reviewer answer"):
            if not isinstance(it, dict):
                raise ProviderError("bad_output", "reviewer answer: every issue must be an object")
        if not review_covers(obj, ids):
            reviewed = obj.get("reviewed_ids")
            if not isinstance(reviewed, list):
                raise ProviderError("bad_output", "reviewer answer: 'reviewed_ids' is missing")
            missing = sorted(set(ids) - {str(x) for x in reviewed})[:5]
            extra = sorted({str(x) for x in reviewed} - set(ids))[:5]
            raise ProviderError("bad_output", f"reviewer answer did not cover every item "
                                              f"(missing {missing}, unexpected {extra})")
        return obj

    return check


def validate_decisions(obj):
    for it in _need_list(obj, "decisions", "judge answer"):
        if not isinstance(it, dict):
            raise ProviderError("bad_output", "judge answer: every decision must be an object")
    return obj


def validate_issues(obj):
    for it in _need_list(obj, "issues", "review answer"):
        if not isinstance(it, dict):
            raise ProviderError("bad_output", "review answer: every issue must be an object")
    return obj


class JobBusy(RuntimeError):
    """Another live TAB process holds this job's lease."""


class Paused(Exception):
    pass


# ------------------------------------------------------------------------------------------ planning

def plan_chunks(doc, max_chars: int) -> list[dict]:
    """Structure-aware: never split a block, never cross a chapter, start a new chunk at headings when the
    current chunk is already half full."""
    chunks, cur, size, chap = [], [], 0, None

    def flush():
        nonlocal cur, size
        if cur:
            chunks.append({"id": f"k{len(chunks) + 1:05d}", "chapter": cur[0]["chapter"], "blocks": cur})
        cur, size = [], 0

    for b in doc.blocks:
        bd = asdict(b) if not isinstance(b, dict) else b
        n = len(bd["text"])
        if chap is not None and bd["chapter"] != chap:
            flush()
        elif cur and (size + n > max_chars or (bd["kind"] == "heading" and size > max_chars // 2)):
            flush()
        cur.append(bd)
        size += n
        chap = bd["chapter"]
    flush()
    return chunks


def upgrade_job(ledger: Ledger, job_id: str, document, chunks: list[dict], settings: Settings,
                *, allow_retranslate: bool = False, verified_continuations=()) -> dict:
    """Create an incrementally upgraded job without throwing away the prior source or translations.

    Exact source blocks retain their previous translations, even when stable IDs moved. Old blocks that no longer
    match are copied into the upgraded document as clearly reported retained blocks; they are never silently dropped.
    """
    if not settings.data.get("extraction", {}).get("incremental_upgrade", True):
        raise RuntimeError("incremental upgrade is disabled by extraction.incremental_upgrade")
    old_job = ledger.job(job_id)
    if not old_job:
        raise RuntimeError(f"job '{job_id}' was not found")
    old_chunks = ledger.chunks(job_id)
    old_doc_blocks = []
    old_extractor_version = None
    saved_doc_path = settings.workspace / "jobs" / job_id / "document.json"
    if saved_doc_path.is_file():
        from .prepare import load_document
        saved = load_document(saved_doc_path)
        if saved:
            old_doc_blocks = [asdict(b) if not isinstance(b, dict) else dict(b) for b in saved.blocks]
            old_extractor_version = getattr(saved, "extractor_version", None)
    if not old_doc_blocks:
        old_doc_blocks = [dict(b) for c in old_chunks for b in c["blocks"]]

    old_translations = {}
    old_verified_ids = set()
    for chunk in old_chunks:
        translations = chunk.get("translation") or {}
        for block in chunk["blocks"]:
            block_id = block["id"]
            if translations.get(block_id) is not None:
                old_translations[str(block_id)] = str(translations[block_id])
            if chunk["state"] in DONE_STATES:
                old_verified_ids.add(str(block_id))
    if verified_continuations:
        old_by_id = {str(block["id"]): block for block in old_doc_blocks}
        new_by_id = {str(block.id): block for block in document.blocks}
        links = {item["cut"]: item["continuation"] for item in verified_continuations}
        targets = set(links.values())
        combined = set()
        for root in links:
            if root in targets:
                continue
            chain = [root]
            while chain[-1] in links:
                chain.append(links[chain[-1]])
            if root not in new_by_id or not all(
                bid in old_by_id and bid in old_verified_ids and old_translations.get(bid, "").strip()
                for bid in chain
            ):
                continue
            joined_source = " ".join(old_by_id[bid]["text"].strip() for bid in chain)
            if joined_source != new_by_id[root].text:
                continue
            old_by_id[root]["text"] = joined_source
            old_translations[root] = " ".join(old_translations[bid].strip() for bid in chain)
            combined.update(chain[1:])
        old_doc_blocks = [block for block in old_doc_blocks if str(block["id"]) not in combined]

    def key(block):
        return (str(block.get("kind") or "paragraph"),
                re.sub(r"\s+", " ", str(block.get("text") or "")).strip())

    new_blocks = [asdict(b) if not isinstance(b, dict) else dict(b) for b in document.blocks]
    recovered_lists = 0
    if getattr(document, "format", "") == "pdf":
        from .text_repair import _BULLET_RE

        # A previously verified translation can be reused when it already has
        # explicit item boundaries and the new extraction preserves the source.
        new_pos = {str(block["id"]): pos for pos, block in enumerate(new_blocks)}
        revised_old_blocks = []
        for old in old_doc_blocks:
            oid = str(old["id"])
            pos = new_pos.get(oid)
            if (pos is None or oid not in old_verified_ids or old["kind"] != "paragraph"
                    or new_blocks[pos]["kind"] != "list_item"):
                revised_old_blocks.append(old)
                continue
            items = []
            for index, block in enumerate(new_blocks[pos:], 1):
                expected_id = oid if index == 1 else f"{oid}-L{index}"
                if block["id"] != expected_id or block["kind"] != "list_item":
                    break
                items.append(block)
            lines = [line.strip() for line in old_translations.get(oid, "").splitlines() if line.strip()]
            matches = [re.fullmatch(r"[-*+]\s+(\S.*)", line) for line in lines]
            source_tokens = r"\w+|[^\w\s]"
            if (len(items) < 2 or len(items) != len(matches) or not all(matches) or
                    re.findall(source_tokens, _BULLET_RE.sub(" ", old["text"])) !=
                    re.findall(source_tokens, " ".join(block["text"] for block in items))):
                revised_old_blocks.append(old)
                continue
            for item, match in zip(items, matches):
                old_translations[str(item["id"])] = match.group(1)
            revised_old_blocks.extend(items)
            recovered_lists += 1
        old_doc_blocks = revised_old_blocks
    available: dict[tuple[str, str], list[int]] = {}
    for i, block in enumerate(new_blocks):
        available.setdefault(key(block), []).append(i)
    used_new: set[int] = set()
    old_to_new: dict[str, str] = {}
    matched_old: set[str] = set()
    retained: list[dict] = []
    for old in old_doc_blocks:
        oid = str(old.get("id") or "")
        candidates = available.get(key(old), [])
        same_id = next((i for i in candidates if i not in used_new and new_blocks[i].get("id") == oid), None)
        idx = same_id if same_id is not None else next(
            (i for i in candidates if i not in used_new and new_blocks[i].get("chapter") == old.get("chapter")), None)
        if idx is None:
            idx = next((i for i in candidates if i not in used_new), None)
        if idx is not None:
            used_new.add(idx)
            old_to_new[oid] = str(new_blocks[idx]["id"])
            matched_old.add(oid)
            continue
        retained_id = f"retained-{oid or len(retained) + 1}"
        while any(str(b.get("id")) == retained_id for b in new_blocks):
            retained_id += "-old"
        retained_block = {
            "id": retained_id,
            "chapter": max(1, int(old.get("chapter") or 1)),
            "kind": "paragraph",
            "text": str(old.get("text") or ""),
            "page": old.get("page"),
            "level": 0,
            "bbox": old.get("bbox"),
        }
        new_blocks.append(retained_block)
        retained.append({"old_id": oid, "retained_id": retained_id, "page": old.get("page"),
                         "text": retained_block["text"]})
        old_to_new[oid] = retained_id

    if retained:
        from .extraction import Block
        document.blocks = [Block(**b) for b in new_blocks]
        document.warnings.extend(
            f"Upgrade retained unmatched prior source block {r['old_id']} as {r['retained_id']} "
            f"(page {r['page'] or 'unknown'}); compare it with the updated source."
            for r in retained
        )
        while len(document.chapters) < max(b["chapter"] for b in new_blocks):
            document.chapters.append("Retained prior material")

    translations: dict[str, str] = {}
    for old_id, text in old_translations.items():
        new_id = old_to_new.get(old_id)
        if new_id:
            translations[new_id] = text

    old_ids = {str(b.get("id")) for b in old_doc_blocks}
    changed_old = len(old_ids - matched_old)
    limit = max(5, int(len(old_doc_blocks) * 0.2))
    if changed_old > limit and not allow_retranslate:
        return {
            "paused": True, "old_job": job_id, "changed_old_blocks": changed_old,
            "stable_blocks": len(matched_old), "added_blocks": max(0, len(new_blocks) - len(old_doc_blocks) - len(retained)),
            "retained_blocks": len(retained), "approval_required": True, "threshold": limit,
        }

    new_chunks = plan_chunks(document, settings.profile()["chunk_chars"])
    if (document.source_sha256 == old_job["source_sha256"]
            and getattr(document, "extractor_version", None) == old_extractor_version
            and Ledger.plan_sha(new_chunks) == Ledger.plan_sha(old_chunks)):
        return {
            "paused": False, "no_change": True, "old_job": job_id, "job": job_id,
            "source_changed": False, "extractor_version": old_extractor_version,
            "stable_blocks": len(matched_old), "changed_old_blocks": 0, "added_blocks": 0,
            "retained_blocks": [], "inherited_translations": 0, "queued_blocks": 0,
        }
    new_job_id = ledger.create_job(document, new_chunks, old_job["target_language"], settings.data,
                                  force_new=True)
    queued_blocks = 0
    for chunk in ledger.chunks(new_job_id):
        inherited = {b["id"]: translations[b["id"]] for b in chunk["blocks"] if b["id"] in translations}
        merged = dict(chunk.get("translation") or {})
        merged.update(inherited)
        queued_blocks += len({b["id"] for b in chunk["blocks"]} - set(merged))
        if merged:
            ledger.update_chunk(new_job_id, chunk["id"], translation=merged, state="translated",
                                note="inherited only from exact matching prior source blocks")
    report = {
        "paused": False, "old_job": job_id, "job": new_job_id,
        "source_changed": document.source_sha256 != old_job["source_sha256"],
        "extractor_version": getattr(document, "extractor_version", None),
        "stable_blocks": len(matched_old), "changed_old_blocks": changed_old,
        "added_blocks": max(0, len(new_blocks) - len(old_doc_blocks) - len(retained)),
        "retained_blocks": retained, "inherited_translations": len(translations),
        "queued_blocks": queued_blocks, "recovered_translated_lists": recovered_lists,
    }
    ledger.event(new_job_id, "incremental_upgrade", **report)
    return report


def estimate(chunks: list[dict], profile: dict) -> dict:
    chars = sum(len(b["text"]) for c in chunks for b in c["blocks"])
    n = len(chunks)
    reviewers = profile["reviewers"]
    calls_base = n * (1 + reviewers)
    return {"chunks": n, "characters": chars, "approx_source_tokens": chars // 4,
            "ai_calls": {"low": calls_base, "base": int(calls_base * 1.25), "high": int(calls_base * 2.2)},
            "note": "Token/cost per call depends on the model; run a small real test (tab start --limit 3) "
                    "and read `tab status` for measured usage before translating a whole book."}


# ------------------------------------------------------------------------------------------ engine

class Engine:
    def __init__(self, settings: Settings, ledger: Ledger, providers: dict | None = None,
                 log=lambda msg: None):
        self.s = settings
        self.db = ledger
        self.log = log
        self.prof = settings.profile()
        self.cfg = settings.data
        self._providers = providers or {}
        import socket
        self.owner = f"tab-{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self._stop = threading.Event()
        self._gate_lock = threading.Lock()
        self._lease = None
        self.glossary = self._load_glossary()
        t = self.cfg["translation"]
        self.tgt_lang = checks.pack_code(t.get("target_language"))
        self.src_lang_cfg = None if (t.get("source_language") or "auto") == "auto" else checks.pack_code(t["source_language"])

    def _load_glossary(self) -> dict:
        g = self.cfg["translation"].get("glossary")
        if not g:
            return {}
        p = Path(g)
        if not p.is_absolute() and self.s.path:
            p = self.s.path.parent / p
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}

    def provider(self, pid: str):
        if pid not in self._providers:
            self._providers[pid] = make(pid, self.cfg["providers"][pid])
        return self._providers[pid]

    # ----------------------------------------------------------------- AI call with retry + fallback
    def call(self, job_id, chunk_id, role, prompt, revision, validate=None) -> dict:
        routes = [self.cfg["roles"][role]["route"]] + list(self.cfg["roles"][role].get("fallbacks") or [])
        routes = [r for r in routes if r]
        retry_limit = int(self.cfg["orchestration"]["retry_limit"])
        retry_window = int(self.cfg["orchestration"].get("retry_window_seconds") or 0)
        timeout = int(self.cfg["orchestration"]["timeout_seconds"])
        last = None
        cloud_ok = (self.cfg.get("privacy") or {}).get("cloud_document_transfer") is True
        for route in routes:
            pid, model = route.split(":", 1)
            if not cloud_ok and not is_local_kind(self.cfg["providers"].get(pid) or {}):
                # defence in depth (settings are validated before a run): never send book text online unasked
                self.db.event(job_id, "route_skipped_privacy", role=role, provider=pid)
                last = ProviderError("unavailable", f"{pid} is online and privacy.cloud_document_transfer is false")
                continue
            route_started = time.monotonic() if retry_window else None
            retry_waited = 0.0
            attempt = 0
            while True:
                attempt += 1
                with self._gate_lock:   # check the budget and register the call as one step (parallel workers)
                    self._budget_gate(job_id)
                    tid = self.db.start_task(job_id, chunk_id, role, pid, model, attempt, revision,
                                             sha256_text(prompt))
                try:
                    res = self.provider(pid).run(model, prompt, timeout)
                    obj = parse_json(res.text)
                    if validate is not None:
                        validate(obj)      # role-specific schema: a retryable ProviderError("bad_output")
                    self.db.finish_task(job_id, tid, "completed", res.usage)
                    return obj
                except BaseException as e:
                    if not isinstance(e, ProviderError):   # unexpected: record it, never leave the task "running"
                        self.db.finish_task(job_id, tid, "failed", None, f"{type(e).__name__}: {e}"[:500])
                        raise
                    self.db.finish_task(job_id, tid, "failed", None, str(e)[:500])
                    last = e
                    if e.kind in ("auth", "quota", "unavailable"):
                        break                     # this route is unusable now: try the next approved fallback
                    if not e.retryable:
                        break
                    persistent_network = retry_window and e.kind in ("network", "timeout", "rate_limit")
                    if persistent_network:
                        remaining = retry_window - max(time.monotonic() - route_started, retry_waited)
                        if remaining <= 0:
                            break
                        waits = (5, 20, 60, 120)
                        wait = waits[min(attempt - 1, len(waits) - 1)] if attempt <= len(waits) else 300
                        wait = min(wait, remaining)
                        self._wait_retry(job_id, wait)
                        retry_waited += wait
                        if retry_waited >= retry_window:
                            break
                    elif attempt > retry_limit:
                        break
                    else:
                        pause = min(60, 2 ** attempt) * (0.5 + random.random())
                        if not os.environ.get("TAB_FAST_RETRY"):
                            self._wait_retry(job_id, pause)
        if last and last.kind in ("auth", "quota", "unavailable"):
            raise Paused(f"{role}: {last}")
        raise last or ProviderError("other", f"no route for role {role}")

    def _wait_retry(self, job_id: str, seconds: float) -> None:
        """Wait in heartbeat-sized pieces so long network backoff remains pausable and leased."""
        fast = bool(os.environ.get("TAB_FAST_RETRY"))
        remaining = 0 if fast else max(0.0, seconds)
        while remaining > 0:
            self._budget_gate(job_id)
            interval = min(1.0, remaining)
            time.sleep(interval)
            remaining -= interval
        self._budget_gate(job_id)

    def _budget_gate(self, job_id):
        if self._stop.is_set():
            raise Paused("stop requested")
        lease = getattr(self, "_lease", None)
        if lease and lease[0] == job_id:          # heartbeat: a long chunk must not lose the job to another process
            self.db.renew_lease(job_id, self.owner, lease[1])
        cap = self.cfg["budget"].get("max_ai_calls_per_book")
        if cap and self.db.ai_calls(job_id) >= int(cap):
            raise Paused(f"budget cap reached: {cap} AI calls")
        usd = self.cfg["budget"].get("max_usd_per_book")
        if usd is not None:
            tot = self.db.usage_totals(job_id)
            if tot["cost_usd"] >= float(usd):
                raise Paused(f"budget cap reached: ${usd}")
        job = self.db.job(job_id)
        if job["state"] in ("pause_requested", "cancel_requested"):
            raise Paused(job["state"])

    # ----------------------------------------------------------------- per-chunk workflow
    def _items(self, chunk, translation=None, ids=None):
        out = []
        for b in chunk["blocks"]:
            if ids is not None and b["id"] not in ids:
                continue
            it = {"id": b["id"], "kind": b["kind"], "source": b["text"]}
            if translation is not None:
                it["draft"] = translation.get(b["id"], "")
            out.append(it)
        return out

    def _guide(self, job_id) -> dict:
        """Glossary, keep-terms and style notes for this book: user settings + approved book analysis + lessons."""
        from .book_profile import guidance
        t = self.cfg["translation"]
        job = self.db.job(job_id) or {}
        return guidance(self.s.workspace, job.get("source_sha256") or "", t["target_language"], self.glossary,
                        t.get("keep_terms_in_source_language"))

    def _learn(self, job_id, chunk, learned, translation) -> None:
        """A repaired wrong term whose correction is now in the passed translation becomes a lesson."""
        from .book_profile import record_lesson, term_used
        job = self.db.job(job_id) or {}
        for block_id, (src_term, tgt_term) in learned:
            if term_used(translation.get(block_id, ""), tgt_term):
                if record_lesson(self.s.workspace, job.get("source_sha256") or "", src_term, tgt_term,
                                 chunk=chunk["id"], target_language=job.get("target_language") or self.tgt_lang):
                    self.db.event(job_id, "lesson_learned", chunk=chunk["id"], source=src_term, target=tgt_term)

    def _translate(self, job_id, chunk, block_ids=None):
        t = self.cfg["translation"]
        g = self._guide(job_id)
        selected = chunk if block_ids is None else {
            **chunk, "blocks": [b for b in chunk["blocks"] if b["id"] in set(block_ids)]
        }
        p = prompts.translate(self._items(selected), t["target_language"], t["mode"],
                              g["keep_terms"], g["prompt"], t.get("source_language", "auto"), notes=g["notes"])
        obj = self.call(job_id, chunk["id"], "translator", p, chunk["revision"], validate_translations)
        return {str(x.get("id")): str(x.get("text", "")) for x in obj.get("translations", []) if isinstance(x, dict)}

    def process_chunk(self, job_id: str, chunk: dict):
        t = self.cfg["translation"]
        max_rep = int(self.cfg["orchestration"]["max_repair_iterations"])
        translation = dict(chunk["translation"] or {})
        missing_ids = {b["id"] for b in chunk["blocks"]} - set(translation)
        if missing_ids:
            translation.update(self._translate(job_id, chunk, missing_ids))
            self.db.update_chunk(job_id, chunk["id"], translation=translation, state="translated")
        rev = chunk["revision"]
        repairs = chunk["repairs"]
        medical = t["profile"] == "medical"
        human_waiting = 0            # findings this run already decided as "needs a human": never pass over them
        guide = self._guide(job_id)
        learned: list[tuple[str, tuple[str, str]]] = []      # (block id, (source term, corrected term))
        while True:
            # 1. deterministic gate
            src_lang = self.src_lang_cfg or checks.detect_language([b["text"] for b in chunk["blocks"]])
            det = checks.check_chunk(chunk["blocks"], translation, src_lang=src_lang, tgt_lang=self.tgt_lang,
                                     terms=tuple(guide["keep_terms"]),
                                     glossary=guide["enforced"] or None)
            open_issues = []
            flagged = set(det)
            for bid, fs in det.items():
                for f in fs:
                    fid = self.db.add_finding(job_id, chunk["id"], bid, rev, "deterministic", "checks",
                                              f["severity"], f["problem"], f["fix"])
                    open_issues.append({"fid": fid, "block_id": bid, **f, "reviewer": "checks"})
            # 2. independent reviewers (separate calls, they never see each other's verdicts)
            self.db.update_chunk(job_id, chunk["id"], state="reviewing")
            mode = "all" if medical else self.cfg["quality"].get("review_mode", "all")
            def should_review(b):
                if mode == "all": return True
                if b["id"] in flagged: return True
                if _fewer_sentences(b["text"], translation.get(b["id"])): return True   # possible omission
                if mode == "flagged": return False
                return checks.is_risky(b["text"], src_lang)
            selected = [b for b in chunk["blocks"] if should_review(b)]
            for b in chunk["blocks"]:
                if b not in selected:
                    if mode == "all":
                        continue
                    reason = "no deterministic findings" if mode == "flagged" else "low risk and no deterministic findings"
                    self.db.event(job_id, "review_skipped", chunk=chunk["id"], block=b["id"], reason=reason)
            items = self._items({**chunk, "blocks": selected}, translation)
            item_ids = [it["id"] for it in items]
            n_rev = self.prof["reviewers"]
            rev_roles = [r for r in ("reviewer_1", "reviewer_2")[:n_rev] if self.cfg["roles"][r].get("route")]
            per_reviewer = {}
            with ThreadPoolExecutor(max_workers=max(1, len(rev_roles))) as ex:
                futs = {}
                for r in rev_roles:
                    route = self.cfg["roles"][r]["route"]
                    keydata = json.dumps(sorted((it["id"], it["source"], it["draft"]) for it in items),
                                         ensure_ascii=False, separators=(",", ":"))
                    cache_key = hashlib.sha256("\0".join((prompts.PROMPT_VERSION, route, t["target_language"],
                                                              keydata, str(rev), f"medical={bool(medical)}")
                                                             ).encode("utf-8")).hexdigest()
                    cached = self.db.get_review_cache(cache_key) if items else \
                        {"issues": [], "reviewed_ids": []}
                    if cached is not None and items and not review_covers(cached, item_ids):
                        # a truncated or old-format review may not approve (or be reused for) a chunk
                        self.db.event(job_id, "review_cache_incomplete", chunk=chunk["id"], reviewer=r,
                                      key=cache_key)
                        cached = None
                    if cached is not None:
                        per_reviewer[r] = cached
                        self.db.event(job_id, "review_cache_hit", chunk=chunk["id"], reviewer=r, key=cache_key)
                    else:
                        futs[ex.submit(self.call, job_id, chunk["id"], r,
                                       prompts.review(items, t["target_language"], medical), rev,
                                       validate_review(item_ids))] = (r, cache_key)
                for f in as_completed(futs):
                    r, cache_key = futs[f]
                    per_reviewer[r] = f.result()
                    self.db.put_review_cache(cache_key, per_reviewer[r])
            valid_ids = {b["id"] for b in chunk["blocks"]}
            for r, obj in per_reviewer.items():
                for iss in obj.get("issues") or []:
                    if not isinstance(iss, dict) or str(iss.get("id")) not in valid_ids:
                        continue
                    sev = str(iss.get("severity", "high")).lower()
                    sev = sev if sev in ("critical", "high", "medium", "low") else "high"
                    fid = self.db.add_finding(job_id, chunk["id"], str(iss["id"]), rev, "review", r, sev,
                                              str(iss.get("problem", ""))[:2000], str(iss.get("fix", ""))[:4000])
                    open_issues.append({"fid": fid, "block_id": str(iss["id"]), "severity": sev,
                                        "problem": iss.get("problem", ""), "fix": iss.get("fix", ""), "reviewer": r,
                                        "term": term_from_issue(iss)})
            if not open_issues:
                if human_waiting:
                    # another finding in this chunk already waits for a human: a clean re-review of the repaired
                    # block does not resolve it, so the chunk stays blocked (finding 1).
                    note = f"{human_waiting} finding(s) need a human decision"
                    self.db.update_chunk(job_id, chunk["id"], state="blocked", revision=rev, repairs=repairs,
                                         note=note)
                    return "blocked"
                self.db.update_chunk(job_id, chunk["id"], state="passed", revision=rev, repairs=repairs)
                self._learn(job_id, chunk, learned, translation)
                self.db.save_translation_memory(hashlib.sha256(self._chunk_source(chunk).encode()).hexdigest(),
                                                t["target_language"], translation)
                return "passed"
            # 3. adjudication: judge when configured and reviewers/checks produced findings
            to_repair, to_human = [], []
            if self.cfg["roles"]["judge"].get("route") and any(i["reviewer"] != "checks" for i in open_issues):
                payload = []
                for i in open_issues:
                    b = next(b for b in chunk["blocks"] if b["id"] == i["block_id"])
                    payload.append({"id": str(i["fid"]), "block": i["block_id"], "source": b["text"],
                                    "draft": translation.get(b["id"], ""), "reviewer": i["reviewer"],
                                    "severity": i["severity"], "problem": i["problem"], "fix": i["fix"]})
                obj = self.call(job_id, chunk["id"], "judge", prompts.judge(payload, t["target_language"]), rev,
                                validate_decisions)
                verdicts = {str(d.get("id")): d for d in obj.get("decisions") or [] if isinstance(d, dict)}
                for i in open_issues:
                    d = verdicts.get(str(i["fid"]), {"verdict": "repair" if i["reviewer"] == "checks" else "human",
                                                     "rationale": "judge gave no decision"})
                    v = d.get("verdict")
                    if i["reviewer"] == "checks" and v == "dismiss" and i["severity"] in SEVERE:
                        v = "human"        # an AI may not silently overrule a hard deterministic gate
                    self.db.decide_finding(job_id, i["fid"], {"repair": "accepted", "dismiss": "dismissed"}
                                           .get(v, "human"), "judge", str(d.get("rationale", ""))[:1000])
                    if v == "repair":
                        to_repair.append(i)
                    elif v != "dismiss":
                        to_human.append(i)
                human_waiting += len(to_human)
            else:
                for i in open_issues:
                    if i["severity"] in ("low",):
                        self.db.decide_finding(job_id, i["fid"], "noted", "policy", "low severity, no judge")
                    else:
                        self.db.decide_finding(job_id, i["fid"], "accepted", "policy", "no judge configured")
                        to_repair.append(i)
            if not to_repair and not to_human:
                if human_waiting:
                    note = f"{human_waiting} finding(s) need a human decision"
                    self.db.update_chunk(job_id, chunk["id"], state="blocked", revision=rev, repairs=repairs,
                                         note=note)
                    return "blocked"
                self.db.update_chunk(job_id, chunk["id"], state="passed", revision=rev, repairs=repairs)
                self._learn(job_id, chunk, learned, translation)
                self.db.save_translation_memory(hashlib.sha256(self._chunk_source(chunk).encode()).hexdigest(),
                                                t["target_language"], translation)
                return "passed"
            if not to_repair or repairs >= max_rep:
                note = f"{len(to_human)} finding(s) need a human decision" if to_human and not to_repair else \
                    f"unresolved after {repairs} repair round(s)"
                for i in to_repair:
                    self.db.decide_finding(job_id, i["fid"], "human", "policy", note)
                self.db.update_chunk(job_id, chunk["id"], state="blocked", revision=rev, repairs=repairs, note=note)
                return "blocked"
            # 4. targeted repair: only affected blocks, new revision, then re-check & re-review
            self.db.update_chunk(job_id, chunk["id"], state="repairing")
            ids = {i["block_id"] for i in to_repair}
            p = prompts.repair(self._items(chunk, translation, ids), t["target_language"], t["mode"], to_repair,
                               guide["keep_terms"], guide["prompt"], notes=guide["notes"])
            learned += [(i["block_id"], i["term"]) for i in to_repair if i.get("term")]
            obj = self.call(job_id, chunk["id"], "translator", p, rev + 1, validate_translations)
            for x in obj.get("translations") or []:
                if isinstance(x, dict) and str(x.get("id")) in ids:
                    translation[str(x["id"])] = str(x.get("text", ""))
            for i in to_repair:
                self.db.decide_finding(job_id, i["fid"], "repaired", "translator", f"revision {rev + 1}")
            rev += 1
            repairs += 1
            self.db.update_chunk(job_id, chunk["id"], translation=translation, revision=rev, repairs=repairs,
                                 state="translated")

    # ----------------------------------------------------------------- scheduler
    def run(self, job_id: str, limit: int | None = None, *, book_repair: bool = False) -> dict:
        lease = int(self.cfg["orchestration"]["lease_seconds"])
        if not self.db.acquire_lease(job_id, self.owner, lease):
            raise JobBusy("another TAB window is still working on this job. Wait for it to finish, or stop it "
                               "with `tab pause` and then run `tab resume`.")
        self.db.set_job_state(job_id, "running", owner=self.owner)
        stop_reason = None
        errors = 0
        try:
            repair_blocks: dict[str, set[str]] = {}
            repair_finding_ids: dict[str, list[int]] = {}
            if book_repair:
                # One explicit book-wide pass over only blocks with open findings. Human-owned findings are never
                # overridden; they remain blocked for the user to decide.
                todo_all = []
                for chunk in self.db.chunks(job_id):
                    open_findings = self.db.findings(job_id, chunk["id"], "open")
                    block_ids = {f["block_id"] for f in open_findings if f.get("block_id")}
                    if not block_ids:
                        continue
                    repair_blocks[chunk["id"]] = block_ids
                    repair_finding_ids[chunk["id"]] = [finding["id"] for finding in open_findings]
                    self.db.update_chunk(job_id, chunk["id"], state="translated", repairs=0,
                                         note="book-wide second repair pass")
                    todo_all.append({**chunk, "state": "translated", "repairs": 0,
                                     "blocks": [b for b in chunk["blocks"] if b["id"] in block_ids]})
                    self.db.event(job_id, "book_repair_queued", chunk=chunk["id"], blocks=sorted(block_ids))
            else:
                todo_all = self.db.chunks(job_id, ("pending", "translated", "reviewing", "repairing"))
            # A limit that leaves work behind is a deliberate small test; a full run ending partial is unfinished work.
            limit_reached = limit is not None and len(todo_all) > max(0, limit)
            todo = todo_all[:max(0, limit)] if limit is not None else todo_all
            self._lease = (job_id, lease)          # renewed before every AI call (see _budget_gate)
            with ThreadPoolExecutor(max_workers=self.prof["max_workers"]) as ex:
                futs = {}
                for c in todo:
                    futs[ex.submit(self._safe_chunk, job_id, c)] = c["id"]
                try:
                    for f in as_completed(futs):
                        r = f.result()
                        self.db.renew_lease(job_id, self.owner, lease)
                        if r == "error":
                            errors += 1
                        if book_repair:
                            if r in ("passed", "blocked"):
                                for fid in repair_finding_ids.get(futs[f], []):
                                    self.db.decide_finding(job_id, fid, "superseded", "book_repair",
                                                           "re-reviewed in explicit book-wide second pass")
                            unresolved = (self.db.findings(job_id, futs[f], "open")
                                          + self.db.findings(job_id, futs[f], "human"))
                            if unresolved:
                                self.db.update_chunk(job_id, futs[f], state="blocked",
                                                     note=f"{len(unresolved)} finding(s) remain after book-wide pass")
                        if isinstance(r, Paused) and not stop_reason:
                            stop_reason = str(r)
                            self._stop.set()
                except BaseException:
                    # Ctrl+C (or any crash): stop starting new AI calls at once, drop queued chunks
                    self._stop.set()
                    ex.shutdown(wait=True, cancel_futures=True)
                    self.db.set_job_state(job_id, "paused", reason="stopped by the user")
                    raise
        finally:
            self._lease = None
            self.db.release_lease(job_id, self.owner)
        counts = self.db.counts(job_id)
        job = self.db.job(job_id)
        if job["state"] == "cancel_requested":
            self.db.set_job_state(job_id, "cancelled")
        elif stop_reason or job["state"] == "pause_requested":
            self.db.set_job_state(job_id, "paused", reason=stop_reason or "pause requested")
        elif all(k in DONE_STATES for k in counts):
            self.db.set_job_state(job_id, "translated")
        elif counts.get("blocked"):
            self.db.set_job_state(job_id, "needs_human", blocked=counts["blocked"])
        else:
            self.db.set_job_state(job_id, "partial", counts=counts)
        return {"counts": counts, "stop_reason": stop_reason, "errors": errors,
                "limit_reached": limit_reached, "usage": self.db.usage_totals(job_id)}

    def _safe_chunk(self, job_id, c):
        if self._stop.is_set():
            return Paused("stopping")
        try:
            return self.process_chunk(job_id, c)
        except Paused as e:
            return e
        except ProviderError as e:
            self.db.update_chunk(job_id, c["id"], state="pending" if not c["translation"] else "translated",
                                 note=str(e)[:300])
            self.db.event(job_id, "chunk_error", chunk=c["id"], error=str(e)[:300])
            return "error"

    @staticmethod
    def _chunk_source(chunk):
        return json.dumps([(b.get("id"), b.get("text", "")) for b in chunk["blocks"]],
                          ensure_ascii=False, separators=(",", ":"))

    def audit(self, job_id: str, sample: int = 30, *, repair: bool = False,
              repair_limit: int = 5) -> dict:
        import random
        passed = [c for c in self.db.chunks(job_id, ("passed", "approved"))]
        blocks = [{"id": b["id"], "source": b["text"], "draft": (c["translation"] or {}).get(b["id"], "")}
                  for c in passed for b in c["blocks"] if b.get("kind") == "paragraph"]
        rng = random.Random(job_id)
        selected = sorted(rng.sample(blocks, min(max(0, sample), len(blocks))), key=lambda x: x["id"])
        if not selected:
            return {"sampled": 0, "findings": []}
        obj = self.call(job_id, "language-audit", "reviewer_1",
                        prompts.language_audit(selected, self.cfg["translation"]["target_language"]), 0,
                        validate_issues)
        findings = []
        for iss in obj.get("issues", []):
            if iss.get("id") not in {x["id"] for x in selected}: continue
            fid = self.db.add_finding(job_id, "language-audit", iss["id"], 0, "language_audit", "reviewer_1",
                                      iss.get("severity", "medium"), iss.get("problem", ""), iss.get("fix", ""))
            findings.append(fid)
        result = {"sampled": len(selected), "findings": findings, "blocks": selected}
        if not repair or not findings:
            return result

        selected_by_id = {str(item["id"]): item for item in selected}
        issue_by_block: dict[str, list[int]] = {}
        findings_by_id = {f["id"]: f for f in self.db.findings(job_id)}
        for fid in findings:
            row = findings_by_id.get(fid)
            if row:
                issue_by_block.setdefault(str(row["block_id"]), []).append(fid)
        repairs = []
        unresolved = []
        chunks = self.db.chunks(job_id, ("passed", "approved"))
        for block_id, fids in list(issue_by_block.items())[:max(0, int(repair_limit))]:
            item = selected_by_id.get(block_id)
            pair = next(((c, b) for c in chunks for b in c["blocks"] if str(b["id"]) == block_id), None)
            if not item or not pair or not self.cfg["roles"].get("reviewer_2", {}).get("route"):
                unresolved.extend(fids)
                continue
            chunk, block = pair
            old_text = (chunk["translation"] or {}).get(block_id, "")
            try:
                prompt = (
                    "<task>audit-repair</task>\n"
                    "Carefully improve only awkward language in this translation. Preserve every fact, "
                    "meaning, number, unit, condition and negation. Do not summarize or omit anything.\n"
                    + json.dumps([{"id": block_id, "source": block["text"], "draft": old_text,
                                   "findings": [{"problem": findings_by_id[fid]["problem"],
                                                 "suggested_fix": findings_by_id[fid]["fix"]} for fid in fids
                                                if fid in findings_by_id]}],
                                 ensure_ascii=False)
                    + '\nReply with JSON only: {"translations":[{"id":"...","text":"..."}]}'
                )
                proposed = self.call(job_id, "language-audit-repair", "translator", prompt, 1,
                                     validate_translations)
                values = [x for x in proposed.get("translations", [])
                          if str(x.get("id")) == block_id and isinstance(x.get("text"), str)]
                if len(values) != 1:
                    unresolved.extend(fids)
                    continue
                new_text = values[0]["text"].strip()
                if not new_text or new_text == old_text:
                    unresolved.extend(fids)
                    continue
                src_lang = self.src_lang_cfg or checks.detect_language([block.get("text", "")])
                after = checks.check_block(block, new_text, src_lang=src_lang,
                                           tgt_lang=self.tgt_lang)
                if after:
                    unresolved.extend(fids)
                    continue

                review_prompt = (
                    "<task>audit-repair-semantic-review</task>\n"
                    "Independently compare source, previous translation, and proposed revision. Approve only "
                    "if every meaning, fact, condition, quantity, unit, and negation is preserved.\n"
                    + json.dumps([{"id": block_id, "source": block["text"], "previous": old_text,
                                   "proposed": new_text,
                                   "findings": [{"problem": findings_by_id[fid]["problem"],
                                                 "suggested_fix": findings_by_id[fid]["fix"]} for fid in fids
                                                if fid in findings_by_id]}], ensure_ascii=False)
                    + '\nReply with JSON only: {"reviews":[{"id":"...","equivalent":true|false}]}'
                )

                def validate_semantic(obj):
                    rows = obj.get("reviews") if isinstance(obj, dict) else None
                    if not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict) \
                            or str(rows[0].get("id")) != block_id or rows[0].get("equivalent") is not True:
                        raise ProviderError("bad_output", "independent semantic review did not approve the revision")
                    return obj

                self.call(job_id, "language-audit-repair", "reviewer_2", review_prompt, 1, validate_semantic)
            except Exception:
                unresolved.extend(fids)
                continue

            translation = dict(chunk["translation"] or {})
            translation[block_id] = new_text
            self.db.update_chunk(job_id, chunk["id"], translation=translation)
            for fid in fids:
                self.db.decide_finding(job_id, fid, "repaired", "audit_repair",
                                       "deterministic recheck and independent semantic review passed")
            repairs.append(block_id)

        attempted_blocks = set(list(issue_by_block)[:max(0, int(repair_limit))])
        unresolved.extend(fid for block_id, fids in issue_by_block.items() if block_id not in attempted_blocks
                          for fid in fids)
        result["repair"] = {"attempted": len(attempted_blocks), "accepted": repairs,
                            "unresolved": sorted(set(unresolved))}
        return result


# ------------------------------------------------------------------------------------------ export

_ORDERED = re.compile(r"^\s*(\d{1,3})[.)]\s+")


def split_caption(text: str) -> tuple[str, list[str]]:
    """'Fig. 3.4 Title Notes • point one • point two' -> ('Fig. 3.4 Title Notes', ['point one', 'point two']).
    Some publishers put a bullet list of notes inside the figure legend."""
    parts = [p.strip() for p in (text or "").split("•")]
    head, items = parts[0], [p for p in parts[1:] if p]
    return (head, items) if items else (text, [])


def _fewer_sentences(source: str, draft: str | None) -> bool:
    """True when the draft has fewer sentences than its source: a cheap hint that something may be missing,
    used to send that part to the AI reviewer even in the economy review modes."""
    count = lambda t: len([s for s in re.split(r"(?<=[.!?\u3002\uff01\uff1f])\s*", t or "") if s.strip()])
    return draft is not None and count(draft) < count(source)


def _word_counts(text: str) -> Counter:
    """Words (letters/digits, any script), lower-cased; Markdown marks such as == ** [[ ]] are ignored."""
    return Counter(w.lower() for w in re.findall(r"[^\W_]+", text or ""))


def _join_note_blocks(blocks: list[str]) -> str:
    """Use blank lines between Markdown blocks, but keep adjacent callout lines together."""
    out = ""
    previous = ""
    for block in blocks:
        if not out:
            out = block
        else:
            previous_is_quote = previous.lstrip().startswith(">")
            block_is_quote = block.lstrip().startswith(">")
            starts_new_callout = block.lstrip().startswith("> [!note]")
            separator = "\n" if previous_is_quote and block_is_quote and not starts_new_callout else "\n\n"
            out += separator + block
        previous = block
    return re.sub(r"\n{3,}", "\n\n", out).strip() + "\n"


def _audit_output_blocks(chunks: list[dict], notes: list[Path], target_language: str,
                        source_language: str = "auto") -> dict:
    """Compare each translated block with the Markdown region immediately before its source marker."""
    from . import checks
    note_text = [(p.name, p.read_text(encoding="utf-8")) for p in notes if p.exists()]
    blocks = [b for chunk in chunks for b in chunk["blocks"]]
    detected_source = (checks.detect_language([b.get("text", "") for b in blocks])
                       if source_language == "auto" else source_language)
    findings = []
    missing_total = 0
    for block in blocks:
        bid = str(block["id"])
        rendered = None
        note_name = None
        for name, text in note_text:
            matches = list(re.finditer(r"<!--\s*src:" + re.escape(bid) + r"(?:\s|--)", text))
            if matches:
                marker = matches[-1]
                prior = list(re.finditer(r"<!--\s*src:[^>]*-->", text[:marker.start()]))
                start = prior[-1].end() if prior else 0
                rendered, note_name = text[start:marker.start()], name
                break
        translation = next((str((c.get("translation") or {}).get(bid, ""))
                            for c in chunks if any(str(b.get("id")) == bid for b in c["blocks"])), "")
        absent = _word_counts(translation) - _word_counts(rendered or "")
        if absent:
            missing_total += sum(absent.values())
            findings.append({"block_id": bid, "note": note_name, "kind": "missing_exported_words",
                             "missing_words": sum(absent.values()), "examples": sorted(absent)[:10]})
        for issue in checks.check_block(block, translation, src_lang=detected_source,
                                        tgt_lang=target_language):
            problem = issue.get("problem", "")
            if ("untranslated source-language" in problem
                    or "translation much shorter than source" in problem):
                findings.append({"block_id": bid, "note": note_name, "kind": "translation_quality",
                                 "severity": issue.get("severity"), "detail": problem})
    return {"checked_blocks": len(blocks), "missing_words": missing_total, "findings": findings,
            "unresolved": len(findings)}


def drop_duplicate_title_headings(chapters) -> None:
    """Every exporter prints the chapter title itself; an identical first heading would appear twice."""
    for ch in chapters:
        first = next((b for b in ch["blocks"] if b["kind"] != "image"), None)
        if first and first["kind"] == "heading" and first["text"].strip() == str(ch.get("title") or "").strip():
            ch["blocks"].remove(first)


def build_book(ledger: Ledger, job_id: str, assets: list[dict] | None = None, asset_dir: Path | None = None,
               drop_title_heading: bool = True) -> dict:
    """Neutral book structure for exporters.py, built only from the ledger (+ optional asset manifest)."""
    job = ledger.job(job_id)
    chunks = ledger.chunks(job_id)
    complete = all(c["state"] in DONE_STATES for c in chunks)
    by_anchor: dict[str, list[dict]] = {}
    for a in assets or []:
        by_anchor.setdefault(a.get("anchor_block_id") or "", []).append(a)
    if assets:
        # Use the shared placement helper to establish deterministic per-anchor image order.
        from .assets import place_assets
        placed_order: dict[str, int] = {}
        for chapter_no in sorted({int(a.get("chapter", 0) or 0) for a in assets}):
            entries = [a for a in assets if int(a.get("chapter", 0) or 0) == chapter_no]
            anchors = list(dict.fromkeys(str(a.get("anchor_block_id") or "") for a in entries))
            placed = place_assets([f"<!-- block:{anchor} -->" for anchor in anchors], entries, chapter_no)
            for position, line in enumerate(placed):
                match = re.search(r"!\[\[assets/([^\]]+)\]\]", line)
                if match:
                    placed_order[match.group(1)] = position
        for entries in by_anchor.values():
            entries.sort(key=lambda a: placed_order.get(str(a.get("file") or ""), 10**9))
    placed_captions = {a.get("caption_block_id") for a in assets or [] if a.get("caption_block_id")}
    # Book-wide maps keyed by block id: a figure anchor and its caption may be in different chunks, so a lookup in
    # the anchor's own chunk loses the caption (neither the translation nor the original survived).
    translations: dict[str, str] = {}
    sources: dict[str, str] = {}
    for c in chunks:
        translations.update(c["translation"] or {})
        for b in c["blocks"]:
            sources[b["id"]] = b["text"]

    def translated(block_id: str) -> str:
        source = sources.get(block_id, "")
        return translations.get(block_id) or (f"[UNTRANSLATED] {source}" if source else "")

    chapters: dict[int, dict] = {}
    for c in chunks:
        ch = chapters.setdefault(c["chapter"], {"number": c["chapter"], "title": "", "blocks": []})
        verified = c["state"] in DONE_STATES
        for b in c["blocks"]:
            text = translated(b["id"])
            if b["kind"] == "heading" and not ch["title"]:
                ch["title"] = text
            kind = b["kind"]
            if kind == "caption" and b["id"] in placed_captions:
                kind = None                  # written under its figure below, not a second time here
            if kind == "list_item" and _ORDERED.match(text):
                kind = "paragraph"           # "1. step" already carries its own number: no extra bullet
            if kind is not None:
                ch["blocks"].append({"id": b["id"], "kind": kind, "text": text, "source": b["text"],
                                     "level": b.get("level") or 0, "page": b.get("page"), "verified": verified,
                                     "image_path": None})
            for a in by_anchor.get(b["id"], []):
                cap_id = a.get("caption_block_id") or ""
                cap_src = sources.get(cap_id, str(a.get("caption") or ""))
                cap, notes = split_caption(translated(cap_id) or str(a.get("caption") or ""))
                src_head, src_notes = split_caption(cap_src)
                ch["blocks"].append({"id": a["id"], "kind": "image", "text": cap, "source": src_head, "level": 0,
                                     "page": a.get("page"), "verified": verified,
                                     "image_path": str((asset_dir or Path(".")) / a["file"]),
                                     "figure_text": a.get("figure_text")})
                if cap:
                    ch["blocks"].append({"id": f"{a['id']}-cap", "kind": "caption", "text": cap,
                                         "source": src_head, "level": 0, "page": a.get("page"),
                                         "verified": verified, "image_path": None})
                for i, note in enumerate(notes, 1):
                    ch["blocks"].append({"id": f"{a['id']}-n{i}", "kind": "list_item", "text": note,
                                         "source": src_notes[i - 1] if i <= len(src_notes) else "", "level": 1,
                                         "page": a.get("page"), "verified": verified, "image_path": None})
    known_ids = {b["id"] for c in chunks for b in c["blocks"]}
    for asset in assets or []:
        if asset.get("anchor_block_id") in known_ids:
            continue
        chapter_no = int(asset.get("chapter", 0) or 0)
        ch = chapters.setdefault(chapter_no, {"number": chapter_no, "title": "", "blocks": []})
        cap_id = asset.get("caption_block_id") or ""
        cap_src = sources.get(cap_id, str(asset.get("caption") or ""))
        cap, notes = split_caption(translated(cap_id) or str(asset.get("caption") or ""))
        ch["blocks"].append({"id": asset["id"], "kind": "image", "text": cap, "source": cap_src,
                             "level": 0, "page": asset.get("page"), "verified": True,
                             "image_path": str((asset_dir or Path(".")) / asset["file"])})
        if cap:
            ch["blocks"].append({"id": f"{asset['id']}-cap", "kind": "caption", "text": cap,
                                 "source": cap_src, "level": 0, "page": asset.get("page"),
                                 "verified": True, "image_path": None})
        for i, note in enumerate(notes, 1):
            ch["blocks"].append({"id": f"{asset['id']}-n{i}", "kind": "list_item", "text": note,
                                 "source": "", "level": 1, "page": asset.get("page"),
                                 "verified": True, "image_path": None})
    if drop_title_heading:
        drop_duplicate_title_headings(chapters.values())
    t = json.loads(job["settings_json"] or "{}").get("translation", {})
    return {"title": job["title"], "language": job["target_language"],
            "source_language": t.get("source_language", "auto"),
            "status": "reviewed" if complete else "draft_unverified", "source_sha256": job["source_sha256"],
            "generator": "Translate Any Book", "chapters": [chapters[k] for k in sorted(chapters)]}


def _align_final_assets(ledger: Ledger, job_id: str, assets: list[dict], blocks: list[dict],
                        enabled: bool) -> dict:
    """Apply reviewed per-job corrections after crop replacement and validate final note anchors."""
    by_id = {str(b.get("id")): b for b in blocks}
    sidecar = ledger.path.parent.parent / "jobs" / job_id / "caption-corrections.yaml"
    corrections = {}
    report = {"enabled": bool(enabled), "sidecar": str(sidecar), "applied": [], "unresolved": [],
              "final_assets": []}
    if enabled and sidecar.is_file():
        try:
            data = yaml.safe_load(sidecar.read_text(encoding="utf-8")) or {}
            corrections = data.get("assets", {}) if isinstance(data, dict) else {}
            if not isinstance(corrections, dict):
                raise ValueError("'assets' must be a mapping")
        except (OSError, ValueError, yaml.YAMLError) as exc:
            report["unresolved"].append({"sidecar": str(sidecar), "detail": f"could not read corrections: {exc}"})
            corrections = {}
    elif enabled:
        report["sidecar"] = None

    active_ids = {str(a.get("id")) for a in assets}
    for asset_id in corrections:
        if str(asset_id) not in active_ids:
            report["unresolved"].append({"asset_id": str(asset_id), "detail": "correction references no final asset"})

    for asset in assets:
        asset_id = str(asset.get("id") or "")
        correction = corrections.get(asset_id) if enabled else None
        if correction is not None and not isinstance(correction, dict):
            report["unresolved"].append({"asset_id": asset_id, "detail": "correction must be a mapping"})
            correction = None
        if correction:
            valid = True
            unknown_fields = set(correction) - {"caption_block_id", "anchor_block_id"}
            if unknown_fields:
                report["unresolved"].append({"asset_id": asset_id,
                                             "detail": f"unsupported correction field(s): "
                                             f"{', '.join(sorted(unknown_fields))}"})
                valid = False
            for field in ("caption_block_id", "anchor_block_id"):
                value = correction.get(field)
                if value is not None and str(value) not in by_id:
                    report["unresolved"].append({"asset_id": asset_id,
                                                 "detail": f"{field} references unknown source block {value}"})
                    valid = False
            if valid:
                for field in ("caption_block_id", "anchor_block_id"):
                    if field in correction:
                        asset[field] = correction[field]
                if asset.get("caption_block_id"):
                    asset["caption"] = by_id[str(asset["caption_block_id"])].get("text") or asset.get("caption")
                report["applied"].append(asset_id)

        cap_id = str(asset.get("caption_block_id") or "")
        anchor_id = str(asset.get("anchor_block_id") or "")
        if cap_id and cap_id not in by_id:
            report["unresolved"].append({"asset_id": asset_id,
                                         "detail": f"caption block {cap_id} is absent from the job"})
        if anchor_id and anchor_id not in by_id:
            report["unresolved"].append({"asset_id": asset_id,
                                         "detail": f"anchor block {anchor_id} is absent from the job"})
        report["final_assets"].append({
            "id": asset_id, "file": asset.get("file"), "page": asset.get("page"), "bbox": asset.get("bbox"),
            "anchor_block_id": asset.get("anchor_block_id"), "caption_block_id": asset.get("caption_block_id"),
        })
    return report


def _retain_unproven_assets(assets: list[dict], crop_report: dict, asset_dir: Path) -> tuple[list[dict], dict]:
    """Only omit duplicate pixels at the same placement and caption."""
    findings = crop_report.get("findings") or []
    same_as = {str(f.get("asset_id")): str(f.get("same_as"))
               for f in findings if f.get("kind") == "duplicate" and f.get("same_as")}
    by_id = {str(a.get("id")): a for a in assets}
    omitted, retained = [], []
    for asset in assets:
        if not (asset.get("excluded") or asset.get("drop")):
            retained.append(asset)
            continue
        aid = str(asset.get("id") or "")
        peer_id = same_as.get(aid)
        peer = by_id.get(peer_id) if peer_id else None
        same_placement = ("chapter", "page", "anchor_block_id", "caption_block_id", "caption")
        proven = False
        if (asset.get("excluded_reason") == "duplicate" and peer and peer is not asset
                and not peer.get("excluded") and not peer.get("drop")
                and asset.get("file") and peer.get("file")
                and all(asset.get(key) == peer.get(key) for key in same_placement)):
            original = asset_dir / str(asset["file"])
            equivalent = asset_dir / str(peer["file"])
            proven = (original.is_file() and equivalent.is_file()
                      and sha256_file(original) == sha256_file(equivalent))
        if proven:
            omitted.append({"asset_id": aid, "equivalent_asset_id": peer_id,
                            "detail": "duplicate omitted; equivalent final asset is retained"})
            continue
        asset["retained_despite_crop_finding"] = True
        asset["retained_crop_finding"] = asset.get("excluded_reason") or asset.get("drop")
        asset.pop("excluded", None)
        asset.pop("drop", None)
        retained.append(asset)
    return retained, {"omitted_proven_duplicates": omitted,
                      "retained_flagged_assets": [
                          {"asset_id": str(a.get("id")), "reason": a.get("retained_crop_finding")}
                          for a in retained if a.get("retained_despite_crop_finding")
                      ]}


def _candidate_path(target: Path, generated: bytes) -> Path:
    suffix = target.suffix
    stem = target.name[:-len(suffix)] if suffix else target.name
    candidate = target.with_name(f"{stem}.new{suffix}")
    if not candidate.exists() or candidate.read_bytes() == generated:
        return candidate
    digest = hashlib.sha256(generated).hexdigest()[:10]
    candidate = target.with_name(f"{stem}.new-{digest}{suffix}")
    n = 2
    while candidate.exists() and candidate.read_bytes() != generated:
        candidate = target.with_name(f"{stem}.new-{digest}-{n}{suffix}")
        n += 1
    return candidate


def _preserve_existing_export(final: Path, staging: Path, manifest: dict, enabled: bool) -> None:
    """Keep edited/untracked output files and leave a generated candidate beside any conflict."""
    report = {"conflicts": [], "carried_forward": [], "enabled": bool(enabled)}
    if not final.is_dir():
        manifest["preserved_user_content"] = report
        atomic_write_json(staging / "manifest.json", manifest)
        return
    generated = set((manifest.get("generated_hashes") or {}).keys())
    old_hashes = {}
    try:
        old_manifest = json.loads((final / "manifest.json").read_text(encoding="utf-8"))
        old_hashes = old_manifest.get("generated_hashes") or {}
    except (OSError, ValueError, TypeError):
        pass
    old_files = [p for p in final.rglob("*") if p.is_file()]
    # Preserve user-created files first so a conflict candidate can never overwrite them.
    for old in old_files:
        rel = old.relative_to(final).as_posix()
        if rel == "manifest.json" or rel in generated:
            continue
        if rel in old_hashes and sha256_file(old) == old_hashes[rel]:
            continue
        target = staging / Path(rel)
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(old, target)
            report["carried_forward"].append(rel)
    for old in old_files:
        rel = old.relative_to(final).as_posix()
        if rel == "manifest.json" or rel not in generated:
            continue
        target = staging / Path(rel)
        if not target.exists():
            continue
        old_digest = sha256_file(old)
        prior_generated = old_hashes.get(rel)
        is_edited = prior_generated is None or old_digest != prior_generated
        if not is_edited:
            continue
        generated_bytes = target.read_bytes()
        candidate = _candidate_path(target, generated_bytes) if enabled else None
        if enabled and candidate is not None and not candidate.exists():
            candidate.parent.mkdir(parents=True, exist_ok=True)
            candidate.write_bytes(generated_bytes)
        shutil.copy2(old, target)
        report["conflicts"].append({
            "path": rel, "candidate": candidate.relative_to(staging).as_posix() if candidate else None,
            "reason": "existing file differs from its last generated hash" if prior_generated
                      else "no previous generated hash; preserved conservatively",
            "preserved_visible": bool(enabled),
        })
    manifest["preserved_user_content"] = report
    atomic_write_json(staging / "manifest.json", manifest)


def export_job(ledger: Ledger, job_id: str, out_root: Path, allow_unverified: bool = False,
               formats: list[str] | None = None, split: str = "book", bilingual: bool = False,
               with_figures: bool = True, document=None, layout_fix: bool = True,
               highlight: bool = True, audit_emphasis: bool = True, figure_audit: bool = True,
               typography: bool = True, crop_ai: dict | None = None, layout_ai: dict | None = None,
               visual_ai: dict | None = None, table_ai: dict | None = None,
                review_tables: bool = True, render_colspan: bool = True,
                cloud_document_transfer: bool = False,
                summary: bool = False, summary_ai: object | None = None,
                caption_alignment: bool = True, preserve_user_edits: bool = True,
                polish_report: dict | None = None) -> dict:
    """Whole-book gate + atomic Markdown/Obsidian export. Unverified chunks are exported only when allowed and are
    clearly marked."""
    job = ledger.job(job_id)
    try:
        extraction_cfg = json.loads(job.get("settings_json") or "{}").get("extraction", {})
    except (TypeError, ValueError):
        extraction_cfg = {}
    chunks = ledger.chunks(job_id)
    settings_data = json.loads(job.get("settings_json") or "{}")
    export_settings = settings_data.get("export") or {}
    counts = ledger.counts(job_id)
    complete = all(c["state"] in DONE_STATES for c in chunks)
    if not complete and not allow_unverified:
        raise RuntimeError(f"book gate failed: {counts}. Resolve with `tab review {job_id}` or export with "
                           "--allow-unverified (output will be marked DRAFT).")
    status = "reviewed" if complete else "draft_unverified"
    if polish_report and (polish_report.get("rejected_count") or polish_report.get("unreviewed_count")
                          or polish_report.get("rejected") or polish_report.get("unreviewed")):
        status = "enrichment_incomplete"
    slug = safe_slug(job["title"] or job_id)
    final = contained(out_root, slug)
    if final.exists():
        # another book (or another chapter selection) with the same title must never be overwritten
        try:
            owner = json.loads((final / "manifest.json").read_text(encoding="utf-8")).get("job")
        except (OSError, ValueError):
            owner = None
        if owner != job_id:
            slug = f"{slug} - {job_id}"
            final = contained(out_root, slug)
    staging = contained(out_root, f".staging-{slug}-{uuid.uuid4().hex[:6]}")
    staging.mkdir(parents=True)
    src = Path(job["source_path"] or "")
    source_box_count = None
    source_doc = document
    if source_doc is None and (layout_fix or export_settings.get("finished_note_audit", True)) and src.exists():
        try:
            from .prepare import prepare_document
            job_settings = json.loads(job.get("settings_json") or "{}")
            source_doc = prepare_document(src, job_settings.get("extraction", {}), ocr=False)
        except Exception as e:  # noqa: BLE001 - box auditing must not block a text export
            ledger.event(job_id, "box_count_unavailable", error=str(e)[:300])
    source_blocks = getattr(source_doc, "blocks", None)
    if source_blocks is not None:
        source_box_count = sum(
            1 for block in source_blocks
            if (block.get("kind") if isinstance(block, dict) else getattr(block, "kind", None)) == "box"
            and int((block.get("level", 0) if isinstance(block, dict)
                     else getattr(block, "level", 0)) or 0) == 0
        )
    saved_settings = json.loads(job.get("settings_json") or "{}")
    if (source_box_count == 0 and src.suffix.lower() == ".pdf"
            and (saved_settings.get("extraction") or {}).get("repair_text") is False):
        source_box_count = None
    assets: list[dict] = []
    crop_report: dict = {}
    asset_retention_report: dict = {}
    caption_alignment_report: dict = {}
    table_reports = list(getattr(document, "table_repair_reports", None) or [])
    table_review_reports: list[dict] = []
    if with_figures and src.suffix.lower() in (".pdf", ".epub") and src.exists():
        try:
            from . import assets as asset_mod
            from .extraction import extract
            doc = source_doc or extract(src)
            assets = asset_mod.extract_assets(src, doc, staging / "assets")
            job_chapters = {c["chapter"] for c in chunks}
            out_of_scope = [a for a in assets if a.get("chapter") not in job_chapters]
            assets = [a for a in assets if a.get("chapter") in job_chapters]
            if src.suffix.lower() == ".pdf":
                from .figure_repair import repair_assets
                assets, _frep = repair_assets(
                    src, doc, assets, staging / "assets",
                    layout_detector=extraction_cfg.get("layout_detector"),
                )
            from .crop_team import run_crop_team
            crep = run_crop_team(src, assets, staging / "assets", ai=crop_ai)
            crop_report = {"checked": crep["checked"], "counts": crep["counts"], "applied": crep["applied"],
                           "ai_error": crep["ai_error"], "findings": crep.get("findings", []),
                           "out_of_scope_assets": [a.get("id") for a in out_of_scope]}
            ocr_cfg = extraction_cfg.get("ocr") or {}
            if ocr_cfg.get("figure_text"):
                figure_text_report = {"enabled": True, "read": 0, "warnings": []}
                if ocr_cfg.get("model"):
                    from . import ocr_engines, ocr_quality
                    try:
                        local_provider = ocr_engines._LocalOllamaProvider(
                            ocr_cfg.get("endpoint", "http://127.0.0.1:11434"))
                    except Exception as exc:
                        local_provider = None
                        figure_text_report["warnings"].append(str(exc))
                    if local_provider:
                        for asset in assets:
                            if asset.get("excluded") or asset.get("drop") or not asset.get("file"):
                                continue
                            image_path = staging / "assets" / asset["file"]
                            try:
                                found = ocr_quality.figure_text(
                                    image_path, local_provider, ocr_cfg["model"],
                                    120,
                                )
                                if found.get("text"):
                                    asset["figure_text"] = found["text"]
                                    figure_text_report["read"] += 1
                            except Exception as exc:
                                figure_text_report["warnings"].append(
                                    f"{asset.get('id')}: {type(exc).__name__}: {exc}")
                else:
                    figure_text_report["warnings"].append(
                        "Set extraction.ocr.model to a local Ollama vision model to read figure text")
                crop_report["figure_text"] = figure_text_report
            assets, asset_retention_report = _retain_unproven_assets(assets, crop_report, staging / "assets")
            source_blocks = [b for c in chunks for b in c["blocks"]]
            caption_alignment_report = _align_final_assets(
                ledger, job_id, assets, source_blocks, enabled=caption_alignment)
        except Exception as e:  # noqa: BLE001 - figures must never block the text export
            ledger.event(job_id, "assets_failed", error=str(e)[:300])
            if not caption_alignment_report:
                caption_alignment_report = {"enabled": bool(caption_alignment), "unresolved": [
                    {"detail": f"final asset/caption alignment could not be completed: {str(e)[:250]}"}]}
    if review_tables and table_ai and src.suffix.lower() == ".pdf" and src.exists() and document is not None:
        try:
            from .tables import review_suspect_tables
            table_review_reports = review_suspect_tables(
                document, str(src), table_ai["provider"],
                cache_path=str(out_root / ".table-review-cache.json"),
                model=table_ai.get("model") or "default",
                timeout=int(table_ai.get("timeout") or 600),
                provider_id=str(table_ai.get("provider_id") or ""),
                cloud_document_transfer=cloud_document_transfer,
            )
        except Exception as e:  # optional vision review must not block a safe text export
            ledger.event(job_id, "table_review_failed", error=str(e)[:300])
            table_review_reports = [{"rule": "vision_table_review_failed", "detail": str(e)[:300]}]
    anchors: dict[str, list[dict]] = {}
    for a in assets:
        anchors.setdefault(a.get("anchor_block_id") or "", []).append(a)
    if assets:
        from .assets import place_assets
        by_chapter: dict[int, list[dict]] = {}
        for asset in assets:
            by_chapter.setdefault(int(asset.get("chapter", 0) or 0), []).append(asset)
        ranks: dict[str, int] = {}
        for chapter_no, entries in by_chapter.items():
            anchor_ids = list(dict.fromkeys(str(a.get("anchor_block_id") or "") for a in entries))
            placed = place_assets([f"<!-- src:{anchor} -->" for anchor in anchor_ids], entries, chapter_no)
            for position, line in enumerate(placed):
                match = re.search(r"!\[\[assets/([^\]]+)\]\]", line)
                if match:
                    ranks[match.group(1)] = position
        for entries in anchors.values():
            entries.sort(key=lambda a: ranks.get(str(a.get("file") or ""), 10**9))
    # A caption that belongs to a placed figure is written under that figure, not a second time on its own.
    placed_captions = {a.get("caption_block_id") for a in assets if a.get("caption_block_id")}
    # Book-wide maps keyed by block id: figure anchors and their captions may live in different chunks.
    book_tr: dict[str, str] = {}
    book_src: dict[str, str] = {}
    for c in chunks:
        book_tr.update(c["translation"] or {})
        for b in c["blocks"]:
            book_src[b["id"]] = b["text"]

    def translated(block_id: str) -> str:
        source = book_src.get(block_id, "")
        return book_tr.get(block_id) or (f"[UNTRANSLATED] {source}" if source else "")

    def source_quote(text: str) -> str:
        return "\n".join(f"> *{line}*" for line in (text or "").split("\n") if line.strip())

    export_book = None
    summary_result = None
    summary_sections = []
    summaries_before: dict[tuple[int, str], list[str]] = {}
    summaries_after: dict[tuple[int, str], list[str]] = {}
    if summary:
        from .enrich import attach_summaries, summarize_sections, summary_section_report
        export_book = build_book(ledger, job_id, assets, staging / "assets")
        summary_provider = summary_ai.get("provider") if isinstance(summary_ai, dict) else summary_ai
        summary_result = summarize_sections(export_book, summary_provider)
        summary_sections = summary_section_report(export_book, summary_result,
                                                  provider_available=summary_provider is not None)
        if any(s["status"] in ("failed_no_provider", "rejected_or_failed") for s in summary_sections):
            status = "enrichment_incomplete"
            export_book["status"] = status
        attach_summaries(export_book, summary_result)
        for ch in export_book.get("chapters", []):
            for block in ch.get("blocks", []):
                if block.get("kind") != "summary":
                    continue
                dest = summaries_after if block.get("after_anchor") else summaries_before
                dest.setdefault((ch.get("number"), block.get("anchor_id")), []).append(block["text"])

    def summary_callout(text: str) -> str:
        title, *body = (text or "Summary").splitlines()
        return "> [!summary] " + title + ("\n" + "\n".join("> " + line for line in body) if body else "")

    chapters: dict[int, list[str]] = {}
    for c in chunks:
        lines = chapters.setdefault(c["chapter"], [])
        if c["state"] not in DONE_STATES:
            lines.append(f"> [!warning] Not verified ({c['state']}): chunk {c['id']}. Compare with the source.\n")
        for b in c["blocks"]:
            text = translated(b["id"])
            for summary_text in summaries_before.get((c["chapter"], b["id"]), []):
                lines.append(summary_callout(summary_text))
            placed_here = b["kind"] == "caption" and b["id"] in placed_captions
            if not placed_here:                 # a placed caption is written under its figure below
                if b["kind"] == "heading":
                    lines.append("#" * max(1, min(6, b.get("level") or 1)) + " " + text.replace("\n", " "))
                elif b["kind"] == "box":
                    if (b.get("level") or 0) == 0:
                        lines.append("> [!note] " + text.replace("\n", " "))
                    else:
                        lines.append("> " + text.replace("\n", "\n> "))
                elif b["kind"] == "list_item":
                    indent = "  " * max(0, (b.get("level") or 1) - 1)
                    lines.append(indent + (text if _ORDERED.match(text) else "- " + text))
                elif b["kind"] == "code":
                    from .exporters import _fence
                    fence = _fence(text)
                    lines.append(f"{fence}\n{text}\n{fence}")
                elif b["kind"] == "table":
                    from .exporters import _table_cells
                    rows = [_table_cells(r) for r in text.splitlines() if r.strip()]
                    if render_colspan:
                        from .tables import render_colspan as _render_colspan
                        rows = _render_colspan(rows)
                    for a in anchors.get(b["id"], []):
                        if a.get("cell"):
                            r, col = a["cell"]
                            if r < len(rows):
                                while len(rows[r]) <= col:
                                    rows[r].append("")
                                # "\|" keeps the Obsidian size separator from ending the table cell
                                rows[r][col] = (rows[r][col] + " ![[assets/" + a["file"] + "\\|220]]").strip()
                    if rows:
                        ncol = max(len(r) for r in rows)
                        rows = [r + [""] * (ncol - len(r)) for r in rows]
                        md = ["| " + " | ".join(rows[0]) + " |", "|" + " --- |" * ncol] + \
                             ["| " + " | ".join(r) + " |" for r in rows[1:]]
                        lines.append("\n".join(md))
                elif b["kind"] == "caption":
                    head, notes = split_caption(text)
                    lines.append(f"*{head}*" + "".join(f"\n- {n}" for n in notes))
                else:
                    lines.append(text)
                if bilingual and b["kind"] != "heading" and (b["text"] or "").strip():
                    lines.append(source_quote(b["text"]))
            source_marker = f"<!-- src:{b['id']}" + (f" p{b['page']}" if b.get("page") else "") + " -->"
            lines.append("> " + source_marker if b["kind"] == "box" else source_marker)
            for summary_text in summaries_after.get((c["chapter"], b["id"]), []):
                lines.append(summary_callout(summary_text))
            for a in anchors.get(b["id"], []):
                if a.get("cell") and b["kind"] == "table":
                    continue                                   # already rendered inside its cell
                cap_id = a.get("caption_block_id") or ""
                cap = translated(cap_id) or str(a.get("caption") or "")
                head, notes = split_caption(cap)
                lines.append(f"![[assets/{a['file']}]]" + (f"\n*{head}*" if head else "")
                             + "".join(f"\n- {n}" for n in notes))
                if a.get("figure_text"):
                    from .ocr_quality import render_figure_text
                    callout = render_figure_text(a["figure_text"])
                    if callout:
                        lines.append(callout)
                if bilingual:
                    src_head, src_notes = split_caption(book_src.get(cap_id, str(a.get("caption") or "")))
                    if src_head.strip():
                        lines.append(source_quote(src_head))
                    if src_notes:
                        lines.append("\n".join(f"> *{n}*" for n in src_notes))
    for asset in assets:
        if asset.get("anchor_block_id") in book_src:
            continue
        lines = chapters.setdefault(int(asset.get("chapter", 0) or 0), [])
        cap = translated(asset.get("caption_block_id") or "") or str(asset.get("caption") or "")
        head, notes = split_caption(cap)
        lines.append(f"![[assets/{asset['file']}]]" + (f"\n*{head}*" if head else "")
                     + "".join(f"\n- {note}" for note in notes))
        lines.append(f"<!-- src:{asset.get('id', 'asset')} (unanchored picture placed at chapter end) -->")
    index = [f"# {job['title']}", "", f"- Source SHA-256: `{job['source_sha256']}`",
             f"- Target language: `{job['target_language']}`", f"- Status: **{status}**",
             "- Translated with Translate Any Book. Machine translation: compare important passages with the source.",
             "", "## Chapters", ""]
    typography_changes = []
    all_chapters = sorted(chapters)
    for ch in all_chapters:
        name = f"{ch:03d}.md"
        chapter_body = re.sub(r"\n{3,}", "\n\n", "\n\n".join(chapters[ch])).strip()
        if typography:
            from .enrich import chapter_navigation, repair_typography
            chapter_body, changes = repair_typography(chapter_body)
            typography_changes.extend({"chapter": ch, **change} for change in changes)
            pos = all_chapters.index(ch)
            chapter_title = next((line.lstrip("# ").strip() for line in chapter_body.splitlines()
                                  if line.startswith("#")), f"Chapter {ch}")
            chapter_body = chapter_navigation(
                chapter_title, ch, chapter_body,
                all_chapters[pos - 1] if pos else None,
                all_chapters[pos + 1] if pos + 1 < len(all_chapters) else None,
            )
        atomic_write_text(staging / name, _join_note_blocks([chapter_body]))
        index.append(f"- [[{name[:-3]}]]")
    atomic_write_text(staging / "00 - Index.md", "\n".join(index) + "\n")
    manifest = {"job": job_id, "title": job["title"], "source_sha256": job["source_sha256"], "status": status,
                "counts": counts, "usage": ledger.usage_totals(job_id), "prompt_version": prompts.PROMPT_VERSION,
                "findings": {"total": len(ledger.findings(job_id)),
                             "unresolved": len([f for f in ledger.findings(job_id) if f["status"] in ("open", "human")])},
                "created": time.time()}
    if document is not None and getattr(document, "format", "") == "epub":
        sup_chars = set("⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ᵃᵇᶜᵈᵉᶠᵍʰⁱʲᵏˡᵐⁿᵒᵖʳˢᵗᵘᵛʷˣʸᶻᴬᴮᴰᴱᴳᴴᴵᴶᴷᴸᴹᴺᴼᴾᴿᵀᵁⱽᵂ")
        translated_superscripts = sum(
            char in sup_chars
            for chunk in chunks
            for text in (chunk.get("translation") or {}).values()
            for char in text
        )
        manifest["superscripts"] = {
            "source_marks": int(getattr(document, "superscript_count", 0) or 0),
            "exported_marks": translated_superscripts,
            "preserved": translated_superscripts >= int(getattr(document, "superscript_count", 0) or 0),
        }
    manifest["assets"] = len(assets)
    if assets:
        manifest["asset_manifest"] = [
            {key: asset.get(key) for key in
             ("id", "chapter", "file", "kind", "anchor_block_id", "caption_block_id", "page", "cell")}
            for asset in assets
        ]
        manifest["asset_inventory"] = [
            {k: a.get(k) for k in ("id", "file", "kind", "page", "bbox", "chapter", "caption_block_id",
                                   "anchor_block_id", "excluded", "excluded_reason", "fixed_from")}
            for a in assets
        ]
    if table_reports or table_review_reports:
        manifest["table_repairs"] = table_reports
        manifest["table_reviews"] = table_review_reports
    if crop_report:
        manifest["crop_team"] = crop_report
    if typography:
        manifest["typography"] = {"chapters": len(chapters), "changes": typography_changes}
    if asset_retention_report:
        manifest["asset_retention"] = asset_retention_report
    if caption_alignment_report:
        manifest["caption_alignment"] = caption_alignment_report
    if summary_result is not None:
        accepted = [item for item in summary_sections if item["status"] == "accepted"]
        skipped = [item for item in summary_sections if item["status"] == "skipped_short"]
        failed = [item for item in summary_sections
                  if item["status"] in ("failed_no_provider", "rejected_or_failed")]
        manifest["summaries"] = {
            "attempted": len(summary_result),
            "accepted": sum(bool(points) for points in summary_result.values()),
            "rejected": [title for title, points in summary_result.items() if not points],
            "skipped": skipped,
            "failed": failed,
            "provenance": accepted,
        }
        if summary_ai is None:
            manifest["summaries"]["note"] = "no local or privacy-approved reviewer route was available"
    if polish_report is not None:
        manifest["whole_book_polish"] = polish_report
    extra = [f for f in (formats or []) if f != "obsidian"]
    if extra:
        from . import exporters
        if export_book is None:
            export_book = build_book(ledger, job_id, assets, staging / "assets")
        if status != "reviewed":
            export_book["status"] = status
        book = export_book
        written = exporters.export(book, staging / "formats", extra, split=split, bilingual=bilingual,
                                   render_colspan=render_colspan)
        manifest["formats"] = {f: [str(p.relative_to(staging)) for p in written if p.suffix.lstrip(".") in
                                   (f, "md" if f == "markdown" else f)] for f in extra}
    atomic_write_json(staging / "manifest.json", manifest)
    # Text guard: polishing steps below (highlight, layout fixes, optional AI layout/visual fixers) may change how a
    # note looks, never which words it contains. A note that lost any word is restored to its unpolished version.
    notes = sorted(staging.glob("[0-9][0-9][0-9]*.md"))
    unpolished = {n: n.read_text(encoding="utf-8") for n in notes}
    if highlight:
        from .checks import _pack
        from .enrich import emphasize
        pack = _pack(job["target_language"] or "generic")
        for note in sorted(staging.glob("[0-9][0-9][0-9]*.md")):
            atomic_write_text(note, emphasize(note.read_text(encoding="utf-8"), pack))
    if layout_fix or (highlight and audit_emphasis) or export_settings.get("finished_note_audit", True):
        from .layout_team import run_layout_team
        try:
            emphasis_audit_fn = None
            if highlight and audit_emphasis:
                from .checks import _pack
                from .enrich import audit_emphasis as audit_emphasis_text
                pack = _pack(job["target_language"] or "generic")

                def emphasis_audit_fn(text, _note):
                    findings = []
                    for line_no, line in enumerate(text.splitlines(), 1):
                        for item in audit_emphasis_text(line, pack):
                            findings.append({"rule_id": f"EMPH-{item['rule']}", "line": line_no,
                                             "detail": item["detail"]})
                    return findings

            import inspect
            supported = inspect.signature(run_layout_team).parameters
            layout_kwargs = {}
            if "ai" in supported:
                layout_kwargs["ai"] = layout_ai if layout_fix else None
            if "fix" in supported:
                layout_kwargs["fix"] = layout_fix
            if "source_box_count" in supported:
                layout_kwargs["source_box_count"] = source_box_count
            if "finished_audit" in supported:
                layout_kwargs["finished_audit"] = export_settings.get("finished_note_audit", True)
            if highlight and audit_emphasis and "extra_audit" in supported:
                layout_kwargs["extra_audit"] = emphasis_audit_fn
            lrep = run_layout_team(staging, **layout_kwargs)
            manifest["layout"] = dict(lrep.get("totals") or {})
            manifest["box_count"] = dict(lrep.get("box_count") or {})
            atomic_write_json(staging / "manifest.json", manifest)
        except Exception as e:  # noqa: BLE001 - layout polish must never lose the export
            ledger.event(job_id, "layout_failed", error=str(e)[:300])
    if visual_ai:
        from .layout_visual import run_visual_check
        try:
            vrep = run_visual_check(staging, ai=visual_ai)
            manifest["visual_check"] = {k: v for k, v in vrep.items() if isinstance(v, (int, str, bool))}
            atomic_write_json(staging / "manifest.json", manifest)
        except Exception as e:  # noqa: BLE001 - an optional check must never lose the export
            ledger.event(job_id, "visual_check_failed", error=str(e)[:300])
    if figure_audit:
        try:
            from .figure_repair import audit_figure_inventory
            manifest["figure_audit"] = audit_figure_inventory(
                document, assets, staging, with_figures=with_figures,
            )
            atomic_write_json(staging / "manifest.json", manifest)
        except Exception as e:  # noqa: BLE001 - an inventory issue must not discard the export
            manifest["figure_audit"] = {"error": str(e)[:300]}
            ledger.event(job_id, "figure_audit_failed", error=str(e)[:300])
    restored = []
    for n, text in unpolished.items():
        if n.exists() and _word_counts(text) - _word_counts(n.read_text(encoding="utf-8")):
            atomic_write_text(n, text)
            restored.append(n.name)
    # Final check: every word of every exported translation must be in the notes.
    exported = {b["id"] for c in chunks for b in c["blocks"]}
    expected = sum((_word_counts(book_tr.get(bid) or "") for bid in exported), Counter())
    present = sum((_word_counts(n.read_text(encoding="utf-8")) for n in notes if n.exists()), Counter())
    missing = expected - present
    manifest["text_guard"] = {"restored_notes": restored, "missing_words": sum(missing.values()),
                              "missing_examples": sorted(missing)[:20]}
    output_checks = None
    if export_settings.get("output_checks", True):
        trans_settings = settings_data.get("translation") or {}
        output_checks = _audit_output_blocks(
            chunks, notes, job["target_language"] or "id",
            trans_settings.get("source_language", "auto") or "auto",
        )
        manifest["output_checks"] = output_checks
    asset_recheck = None
    if export_settings.get("crop_recheck", True) and assets:
        from .layout_team import audit_export_assets
        asset_recheck = audit_export_assets(staging, manifest.get("asset_inventory") or [])
        manifest["asset_recheck"] = asset_recheck
        report_lines = ["# Exported asset recheck", "",
                        f"- Assets checked: {asset_recheck['checked_assets']}",
                        f"- Findings: {asset_recheck['unresolved']}", ""]
        for finding in asset_recheck["findings"]:
            report_lines.append(f"- {finding['rule_id']}: {finding.get('asset') or finding.get('asset_id')}: "
                                f"{finding['detail']}")
        if not asset_recheck["findings"]:
            report_lines.append("No missing, unplaced, or stale recut assets found.")
        atomic_write_text(staging / "00 - Asset audit.md", "\n".join(report_lines) + "\n")
    asset_gaps = sum(1 for f in (asset_recheck or {}).get("findings", [])
                     if f["rule_id"] in ("ASSET001", "ASSET002"))
    gate_findings = (output_checks or {}).get("unresolved", 0) + sum(missing.values()) + asset_gaps
    if gate_findings:
        status = "unverified"
        manifest["status"] = status
        index_path = staging / "00 - Index.md"
        if index_path.exists():
            index_text = index_path.read_text(encoding="utf-8")
            index_text = index_text.replace("Status: **reviewed**", "Status: **unverified**")
            if "Completion gate: unresolved exported text checks" not in index_text:
                index_text += "\n> [!warning] Completion gate: unresolved exported text checks. "
                index_text += "Compare the audit report with the source before treating this as complete.\n"
            atomic_write_text(index_path, index_text)
        manifest["completion_gate"] = {"passed": False, "unresolved": gate_findings}
    else:
        manifest["completion_gate"] = {"passed": complete, "unresolved": 0}
    manifest["generated_hashes"] = {
        p.relative_to(staging).as_posix(): sha256_file(p)
        for p in staging.rglob("*") if p.is_file() and p.name != "manifest.json"
    }
    atomic_write_json(staging / "manifest.json", manifest)
    if restored or missing:
        ledger.event(job_id, "text_guard", restored=restored, missing_words=sum(missing.values()))
    _preserve_existing_export(final, staging, manifest, enabled=preserve_user_edits)
    preserved = manifest.get("preserved_user_content") or {}
    if preserved.get("conflicts") or preserved.get("carried_forward"):
        ledger.event(job_id, "export_user_content_preserved",
                     conflicts=preserved.get("conflicts", []),
                     carried_forward=preserved.get("carried_forward", []))
    backup = None
    if final.exists():   # preserve every previous output; never prune user data from older exports
        backup = contained(out_root, f".previous-{slug}-{int(time.time())}-{uuid.uuid4().hex[:6]}")
        os.replace(final, backup)
    try:
        os.replace(staging, final)
    except BaseException:
        # installing the new export failed (folder locked, antivirus, permissions): never leave the user without
        # the export they already had - put the previous version back instead of a hidden .previous-* folder.
        if backup is not None and not final.exists():
            try:
                os.replace(backup, final)
            except OSError as e:
                ledger.event(job_id, "export_restore_failed", error=str(e)[:300], backup=str(backup))
        raise
    if backup is not None and backup.exists():
        # Keep a single visible archive folder while preserving each complete prior version.
        archive = contained(out_root, f".previous-{slug}")
        try:
            archive.mkdir(parents=True, exist_ok=True)
            archived_version = contained(archive, f"version-{int(time.time())}-{uuid.uuid4().hex[:6]}")
            os.replace(backup, archived_version)
        except OSError as e:
            # The export is already installed; leave the complete backup at its flat path if archive compaction
            # fails, and make the recovery location explicit rather than risking user data.
            ledger.event(job_id, "export_archive_pending", error=str(e)[:300], backup=str(backup))
    ledger.event(job_id, "exported", path=str(final), status=status)
    return {"path": str(final), "status": status, "manifest": manifest}
