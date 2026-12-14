"""Durable job ledger (SQLite, WAL). Single source of truth for scheduler, CLI status and dashboard."""
from __future__ import annotations

import json
import hashlib
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, title TEXT, source_path TEXT, source_sha256 TEXT, format TEXT,
  target_language TEXT, settings_json TEXT, state TEXT, created REAL, updated REAL,
  lease_owner TEXT, lease_until REAL);
CREATE TABLE IF NOT EXISTS chunks(
  job_id TEXT, id TEXT, seq INTEGER, chapter INTEGER, blocks_json TEXT, translation_json TEXT,
  state TEXT, revision INTEGER DEFAULT 0, repairs INTEGER DEFAULT 0, note TEXT,
  PRIMARY KEY(job_id, id));
CREATE TABLE IF NOT EXISTS tasks(
  id TEXT PRIMARY KEY, job_id TEXT, chunk_id TEXT, role TEXT, provider TEXT, model TEXT,
  state TEXT, attempt INTEGER, revision INTEGER, prompt_sha256 TEXT, error TEXT, usage_json TEXT,
  started REAL, ended REAL);
CREATE TABLE IF NOT EXISTS findings(
  id INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, chunk_id TEXT, block_id TEXT, revision INTEGER,
  source TEXT, reviewer TEXT, severity TEXT, problem TEXT, fix TEXT, status TEXT, decided_by TEXT,
  rationale TEXT, created REAL);
CREATE TABLE IF NOT EXISTS events(
  seq INTEGER PRIMARY KEY AUTOINCREMENT, job_id TEXT, ts REAL, type TEXT, data_json TEXT);
CREATE INDEX IF NOT EXISTS ix_chunks_state ON chunks(job_id, state);
CREATE INDEX IF NOT EXISTS ix_events_job ON events(job_id, seq);
CREATE TABLE IF NOT EXISTS review_cache(key TEXT PRIMARY KEY, result_json TEXT NOT NULL, created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS translation_memory(key TEXT NOT NULL, target_lang TEXT NOT NULL, translation_json TEXT NOT NULL,
  PRIMARY KEY(key,target_lang));
CREATE TABLE IF NOT EXISTS usage_counters(
  job_id TEXT PRIMARY KEY, calls INTEGER NOT NULL DEFAULT 0, input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0, cost_usd REAL NOT NULL DEFAULT 0,
  cost_unknown_calls INTEGER NOT NULL DEFAULT 0, review_calls_avoided INTEGER NOT NULL DEFAULT 0);
"""

CHUNK_STATES = ("pending", "translated", "reviewing", "repairing", "passed", "blocked", "approved")
DONE_STATES = ("passed", "approved")
_SCHEMA_LOCK = threading.RLock()


def _owner_pid_here(owner: str) -> int | None:
    """PID of a lease owner 'tab-<host>-<pid>-<rand>' (or 0.1.0a1 'tab-<pid>-<rand>') on THIS computer."""
    import socket
    parts = owner.split("-")
    if len(parts) < 3 or parts[0] != "tab":
        return None
    host, pid = (socket.gethostname(), parts[1]) if len(parts) == 3 else ("-".join(parts[1:-2]), parts[-2])
    return int(pid) if host == socket.gethostname() and pid.isdigit() else None


def owner_alive_here(owner: str) -> bool:
    pid = _owner_pid_here(owner)
    return pid is not None and pid_alive(pid)


def owner_is_gone(owner: str) -> bool:
    """True when a lease owner 'tab-<host>-<pid>-<rand>' ran on THIS computer and that process has ended
    (crash, closed window, power cut): the job can be resumed at once instead of after the lease expires."""
    import os
    import socket
    parts = owner.split("-")
    if len(parts) < 3 or parts[0] != "tab":
        return False
    if len(parts) == 3:        # 0.1.0a1 format 'tab-<pid>-<rand>': the workspace is on this computer
        host, pid = socket.gethostname(), parts[1]
    else:
        host, pid = "-".join(parts[1:-2]), parts[-2]
    if host != socket.gethostname() or not pid.isdigit():
        return False
    return not pid_alive(int(pid))


def pid_alive(pid: int) -> bool:
    import os
    if pid <= 0:
        return False
    if os.name == "nt":   # os.kill(pid, 0) would TERMINATE the process on Windows
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        k.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        k.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        k.CloseHandle.argtypes = (wintypes.HANDLE,)
        h = k.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return ctypes.get_last_error() == 5   # access denied: it exists (another user's process)
        try:
            code = wintypes.DWORD()
            k.GetExitCodeProcess(h, ctypes.byref(code))
            return code.value == 259   # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # A corpus run may open the same workspace ledger from several worker threads at once. SQLite's busy
        # timeout covers transactions, but PRAGMA journal_mode/DDL during simultaneous first opens can still race.
        with _SCHEMA_LOCK:
            self._db = sqlite3.connect(self.path, check_same_thread=False, timeout=30, isolation_level=None)
            self._db.row_factory = sqlite3.Row
            self._db.executescript(SCHEMA)
            self._db.execute("INSERT OR IGNORE INTO meta VALUES('schema_version','1')")
            self._initialize_usage_counters()

    def close(self):
        self._db.close()

    @contextmanager
    def tx(self):
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                self._db.execute("ROLLBACK")
                raise

    def _initialize_usage_counters(self):
        """One-time complete backfill for ledgers created before usage counters existed."""
        with self._lock:
            db = self._db
            db.execute("BEGIN IMMEDIATE")
            try:
                row = db.execute("SELECT value FROM meta WHERE key='usage_counters_version'").fetchone()
                if row and row["value"] == "1":
                    db.execute("COMMIT")
                    return
                totals: dict[str, dict] = {}

                def counter(job_id):
                    return totals.setdefault(job_id, {
                        "calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                        "cost_unknown_calls": 0, "review_calls_avoided": 0,
                    })

                for row in db.execute("SELECT job_id, provider, usage_json FROM tasks"):
                    if row["provider"] == "deterministic":
                        continue
                    total = counter(row["job_id"])
                    usage = json.loads(row["usage_json"] or "{}")
                    total["calls"] += 1
                    total["input_tokens"] += usage.get("input_tokens") or 0
                    total["output_tokens"] += usage.get("output_tokens") or 0
                    if usage.get("cost_usd") is None:
                        total["cost_unknown_calls"] += 1
                    else:
                        total["cost_usd"] += usage["cost_usd"]
                for row in db.execute("SELECT job_id, COUNT(*) AS n FROM events "
                                      "WHERE type='review_cache_hit' GROUP BY job_id"):
                    counter(row["job_id"])["review_calls_avoided"] = row["n"]
                db.execute("DELETE FROM usage_counters")
                db.executemany(
                    "INSERT INTO usage_counters(job_id,calls,input_tokens,output_tokens,cost_usd,"
                    "cost_unknown_calls,review_calls_avoided) VALUES(?,?,?,?,?,?,?)",
                    [(job_id, value["calls"], value["input_tokens"], value["output_tokens"],
                      value["cost_usd"], value["cost_unknown_calls"], value["review_calls_avoided"])
                     for job_id, value in totals.items()],
                )
                db.execute("INSERT OR REPLACE INTO meta(key,value) VALUES('usage_counters_version','1')")
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    @staticmethod
    def _adjust_usage_counter(db, job_id, provider, usage, direction):
        if provider == "deterministic":
            return
        usage = json.loads(usage or "{}") if isinstance(usage, str) else (usage or {})
        cost = usage.get("cost_usd")
        db.execute(
            "INSERT OR IGNORE INTO usage_counters(job_id) VALUES(?)",
            (job_id,),
        )
        db.execute(
            "UPDATE usage_counters SET calls=calls+?, input_tokens=input_tokens+?, "
            "output_tokens=output_tokens+?, cost_usd=cost_usd+?, "
            "cost_unknown_calls=cost_unknown_calls+? WHERE job_id=?",
            (direction, direction * (usage.get("input_tokens") or 0),
             direction * (usage.get("output_tokens") or 0),
             direction * (cost or 0), direction * (1 if cost is None else 0), job_id),
        )

    def q(self, sql, args=()):
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # ---------------------------------------------------------------- events
    def event(self, job_id: str, type_: str, **data):
        with self._lock:
            db = self._db
            if type_ == "review_cache_hit":
                db.execute("BEGIN IMMEDIATE")
                try:
                    db.execute("INSERT INTO events(job_id, ts, type, data_json) VALUES(?,?,?,?)",
                               (job_id, time.time(), type_, json.dumps(data, ensure_ascii=False)))
                    db.execute("INSERT OR IGNORE INTO usage_counters(job_id) VALUES(?)", (job_id,))
                    db.execute("UPDATE usage_counters SET review_calls_avoided=review_calls_avoided+1 "
                               "WHERE job_id=?", (job_id,))
                    db.execute("COMMIT")
                except BaseException:
                    db.execute("ROLLBACK")
                    raise
            else:
                db.execute("INSERT INTO events(job_id, ts, type, data_json) VALUES(?,?,?,?)",
                           (job_id, time.time(), type_, json.dumps(data, ensure_ascii=False)))

    def events(self, job_id: str, after: int = 0, limit: int = 500):
        rows = self.q("SELECT * FROM events WHERE job_id=? AND seq>? ORDER BY seq LIMIT ?", (job_id, after, limit))
        for r in rows:
            r["data"] = json.loads(r.pop("data_json") or "{}")
        return rows

    # ---------------------------------------------------------------- jobs
    @staticmethod
    def plan_sha(chunks) -> str:
        """Fingerprint of a chunk plan: which chunks, with which source blocks."""
        h = hashlib.sha256()
        for ch in chunks:
            h.update(ch["id"].encode("utf-8") + b"\0" + chunk_source(ch).encode("utf-8") + b"\0")
        return h.hexdigest()

    def create_job(self, doc, chunks, target_language: str, settings: dict, force_new: bool = False) -> str:
        """Idempotent: the same book, target language AND chunk plan resumes the existing job. A different plan
        (other --chapters, or a newer extraction) is a new job; unchanged chunks still come from translation
        memory. Regression 2026-12-14: identity ignored the plan, so `--chapters 12` after `--chapters 11`
        silently resumed the chapter-11 job and `--redo` did nothing.

        The lookup and the insertion run inside ONE write transaction: two processes that start the same unseen
        book at the same moment can no longer both create a job (which would translate - and bill - twice)."""
        want = None if force_new else self.plan_sha(chunks)
        job_id = "job-" + uuid.uuid4().hex[:10]
        now = time.time()
        with self.tx() as db:
            if want is not None:
                rows = db.execute("SELECT id FROM jobs WHERE source_sha256=? AND target_language=? AND "
                                  "state!='cancelled' ORDER BY created DESC",
                                  (doc.source_sha256, target_language)).fetchall()
                for row in rows:
                    if self.plan_sha(self.chunks(row["id"])) == want:
                        return row["id"]
            db.execute("INSERT INTO jobs VALUES(?,?,?,?,?,?,?,?,?,?,NULL,NULL)",
                       (job_id, doc.title, doc.source_path, doc.source_sha256, doc.format, target_language,
                        json.dumps(settings, ensure_ascii=False), "planned", now, now))
            for seq, ch in enumerate(chunks):
                key = hashlib.sha256(chunk_source(ch).encode("utf-8")).hexdigest()
                cached = db.execute("SELECT translation_json FROM translation_memory WHERE key=? AND target_lang=?",
                                    (key, target_language)).fetchone()
                db.execute("INSERT INTO chunks(job_id,id,seq,chapter,blocks_json,state) VALUES(?,?,?,?,?,?)",
                           (job_id, ch["id"], seq, ch["chapter"], json.dumps(ch["blocks"], ensure_ascii=False),
                            "translated" if cached else "pending"))
                if cached:
                    db.execute("UPDATE chunks SET translation_json=? WHERE job_id=? AND id=?",
                               (cached[0], job_id, ch["id"]))
        self.event(job_id, "job_created", title=doc.title, chunks=len(chunks), warnings=doc.warnings)
        return job_id

    def job(self, job_id: str) -> dict | None:
        r = self.q("SELECT * FROM jobs WHERE id=?", (job_id,))
        return r[0] if r else None

    def jobs(self):
        return self.q("SELECT * FROM jobs ORDER BY created DESC")

    def set_job_state(self, job_id: str, state: str, **info):
        with self.tx() as db:
            db.execute("UPDATE jobs SET state=?, updated=? WHERE id=?", (state, time.time(), job_id))
        self.event(job_id, "job_state", state=state, **info)

    def acquire_lease(self, job_id: str, owner: str, seconds: int) -> bool:
        """Exclusive run lease: prevents two schedulers working on the same job (split-brain)."""
        now = time.time()
        with self.tx() as db:
            r = db.execute("SELECT lease_owner, lease_until FROM jobs WHERE id=?", (job_id,)).fetchone()
            if r and r["lease_owner"] and r["lease_owner"] != owner:
                held = (r["lease_until"] or 0) > now
                if held and not owner_is_gone(r["lease_owner"]):
                    return False
                if not held and owner_alive_here(r["lease_owner"]):   # expired, but its process still works
                    return False
            db.execute("UPDATE jobs SET lease_owner=?, lease_until=? WHERE id=?", (owner, now + seconds, job_id))
        return True

    def renew_lease(self, job_id: str, owner: str, seconds: int):
        with self.tx() as db:
            db.execute("UPDATE jobs SET lease_until=? WHERE id=? AND lease_owner=?",
                       (time.time() + seconds, job_id, owner))

    def release_lease(self, job_id: str, owner: str):
        with self.tx() as db:
            db.execute("UPDATE jobs SET lease_owner=NULL, lease_until=NULL WHERE id=? AND lease_owner=?",
                       (job_id, owner))

    # ---------------------------------------------------------------- chunks
    def chunks(self, job_id: str, states: tuple | None = None):
        if states:
            marks = ",".join("?" * len(states))
            rows = self.q(f"SELECT * FROM chunks WHERE job_id=? AND state IN ({marks}) ORDER BY seq",
                          (job_id, *states))
        else:
            rows = self.q("SELECT * FROM chunks WHERE job_id=? ORDER BY seq", (job_id,))
        for r in rows:
            r["blocks"] = json.loads(r.pop("blocks_json"))
            r["translation"] = json.loads(r.pop("translation_json") or "null")
        return rows

    def update_chunk(self, job_id: str, chunk_id: str, **fields):
        if "translation" in fields:
            fields["translation_json"] = json.dumps(fields.pop("translation"), ensure_ascii=False)
        cols = ", ".join(f"{k}=?" for k in fields)
        with self.tx() as db:
            db.execute(f"UPDATE chunks SET {cols} WHERE job_id=? AND id=?", (*fields.values(), job_id, chunk_id))
        if "state" in fields:
            self.event(job_id, "chunk_state", chunk=chunk_id, state=fields["state"],
                       revision=fields.get("revision"))

    def counts(self, job_id: str) -> dict:
        rows = self.q("SELECT state, COUNT(*) n FROM chunks WHERE job_id=? GROUP BY state", (job_id,))
        return {r["state"]: r["n"] for r in rows}

    # ---------------------------------------------------------------- tasks
    def start_task(self, job_id, chunk_id, role, provider, model, attempt, revision, prompt_sha) -> str:
        tid = "t-" + uuid.uuid4().hex[:12]
        with self.tx() as db:
            db.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?,NULL,NULL,?,NULL)",
                       (tid, job_id, chunk_id, role, provider, model, "running", attempt, revision, prompt_sha,
                        time.time()))
            self._adjust_usage_counter(db, job_id, provider, {}, 1)
        self.event(job_id, "task_started", task=tid, chunk=chunk_id, role=role, provider=provider, model=model,
                   attempt=attempt)
        return tid

    def finish_task(self, job_id, tid, state, usage=None, error=None):
        with self.tx() as db:
            task = db.execute("SELECT provider, usage_json FROM tasks WHERE id=?", (tid,)).fetchone()
            if task:
                self._adjust_usage_counter(db, job_id, task["provider"], task["usage_json"], -1)
            db.execute("UPDATE tasks SET state=?, usage_json=?, error=?, ended=? WHERE id=?",
                       (state, json.dumps(usage or {}), error, time.time(), tid))
            if task:
                self._adjust_usage_counter(db, job_id, task["provider"], usage or {}, 1)
        self.event(job_id, "task_finished", task=tid, state=state, error=error, usage=usage or {})

    def tasks(self, job_id: str, limit: int = 1000):
        rows = self.q("SELECT * FROM tasks WHERE job_id=? ORDER BY started DESC LIMIT ?", (job_id, limit))
        for r in rows:
            r["usage"] = json.loads(r.pop("usage_json") or "{}")
        return rows

    def ai_calls(self, job_id: str) -> int:
        return self.q("SELECT COUNT(*) n FROM tasks WHERE job_id=? AND provider!='deterministic'", (job_id,))[0]["n"]

    def usage_totals(self, job_id: str) -> dict:
        rows = self.q(
            "SELECT calls, input_tokens, output_tokens, cost_usd, cost_unknown_calls, "
            "review_calls_avoided FROM usage_counters WHERE job_id=?",
            (job_id,),
        )
        if not rows:
            return {"calls": 0, "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0,
                    "cost_unknown_calls": 0, "review_calls_avoided": 0}
        total = rows[0]
        total["cost_usd"] = round(total["cost_usd"], 6)
        return total

    def get_review_cache(self, key):
        rows = self.q("SELECT result_json FROM review_cache WHERE key=?", (key,))
        return json.loads(rows[0]["result_json"]) if rows else None

    def put_review_cache(self, key, result):
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO review_cache VALUES(?,?,?)",
                       (key, json.dumps(result, ensure_ascii=False), time.time()))

    def save_translation_memory(self, key, target_lang, translation):
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO translation_memory VALUES(?,?,?)",
                       (key, target_lang, json.dumps(translation, ensure_ascii=False)))


    # ---------------------------------------------------------------- findings (append-only status changes)
    def add_finding(self, job_id, chunk_id, block_id, revision, source, reviewer, severity, problem, fix) -> int:
        with self.tx() as db:
            cur = db.execute("INSERT INTO findings(job_id,chunk_id,block_id,revision,source,reviewer,severity,"
                             "problem,fix,status,created) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                             (job_id, chunk_id, block_id, revision, source, reviewer, severity, problem, fix,
                              "open", time.time()))
            fid = cur.lastrowid
        self.event(job_id, "finding", id=fid, chunk=chunk_id, block=block_id, severity=severity, reviewer=reviewer)
        return fid

    def decide_finding(self, job_id, fid, status, decided_by, rationale=""):
        with self.tx() as db:
            db.execute("UPDATE findings SET status=?, decided_by=?, rationale=? WHERE id=?",
                       (status, decided_by, rationale, fid))
        self.event(job_id, "finding_decided", id=fid, status=status, by=decided_by)

    def findings(self, job_id: str, chunk_id: str | None = None, status: str | None = None):
        sql, args = "SELECT * FROM findings WHERE job_id=?", [job_id]
        if chunk_id:
            sql += " AND chunk_id=?"
            args.append(chunk_id)
        if status:
            sql += " AND status=?"
            args.append(status)
        return self.q(sql + " ORDER BY id", tuple(args))


def chunk_source(chunk):
    blocks = [b if isinstance(b, dict) else {"id": None, "text": str(b)} for b in chunk["blocks"]]
    return json.dumps([(b.get("id"), b.get("text", "")) for b in blocks],
                      ensure_ascii=False, separators=(",", ":"))
