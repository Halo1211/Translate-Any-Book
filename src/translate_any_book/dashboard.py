"""Local terminal and web dashboard for Translate Any Book.

The dashboard reads job data exclusively from the ledger object supplied by the
caller.  The web interface is deliberately bound to loopback and uses a
per-process token for its control endpoint.
"""
from __future__ import annotations

import hmac
import json
import os
import secrets
import shutil
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlsplit


_STATE_ORDER = (
    "pending",
    "translated",
    "reviewing",
    "repairing",
    "passed",
    "blocked",
    "approved",
)
_SPINNERS = "|/-\\"


def _verified(counts: dict) -> int:
    return int(counts.get("passed", 0) + counts.get("approved", 0))


def _total(counts: dict) -> int:
    return sum(int(value) for value in counts.values())


def _eta_seconds(counts: dict, tasks: list[dict]) -> float | None:
    """Estimate remaining seconds from completed work on at least 3 chunks."""
    by_chunk: dict[str, list[tuple[float, float]]] = {}
    for task in tasks:
        chunk_id = task.get("chunk_id")
        started = task.get("started")
        ended = task.get("ended")
        if chunk_id is None or started is None or ended is None:
            continue
        try:
            by_chunk.setdefault(str(chunk_id), []).append((float(started), float(ended)))
        except (TypeError, ValueError):
            continue

    if len(by_chunk) < 3:
        return None

    durations = []
    for timestamps in by_chunk.values():
        duration = max(end for _, end in timestamps) - min(start for start, _ in timestamps)
        if duration >= 0:
            durations.append(duration)
    if len(durations) < 3:
        return None

    remaining = max(_total(counts) - _verified(counts), 0)
    return remaining * (sum(durations) / len(durations))


def _duration(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 60:
        return f"{seconds}s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes}m {seconds}s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m"


def _eta_label(counts: dict, tasks: list[dict]) -> str:
    seconds = _eta_seconds(counts, tasks)
    return "unknown" if seconds is None else f"{_duration(seconds)} (estimate)"


class _EventTail:
    """Maintain an incremental, per-job tail of the ten newest seen events."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._after: dict[str, int] = {}
        self._tails: dict[str, list[dict]] = {}

    def get(self, ledger, job_id: str) -> list[dict]:
        with self._lock:
            after = self._after.get(job_id, 0)
            fresh = ledger.events(job_id, after, 500)
            if fresh:
                self._after[job_id] = max(
                    (int(event.get("seq", after)) for event in fresh),
                    default=after,
                )
                tail = (self._tails.get(job_id, []) + fresh)[-10:]
                self._tails[job_id] = tail
            return list(self._tails.get(job_id, []))


def _job_snapshot(ledger, job: dict, event_tail: _EventTail, task_limit: int) -> dict:
    job_id = job["id"]
    return {
        "job": job,
        "counts": ledger.counts(job_id),
        "usage": ledger.usage_totals(job_id),
        "tasks": ledger.tasks(job_id, task_limit),
        "events": event_tail.get(ledger, job_id),
        "findings_open": len(ledger.findings(job_id, status="human")),
    }


def _snapshot(ledger, event_tail: _EventTail, task_limit: int) -> dict:
    return {
        "jobs": [
            _job_snapshot(ledger, job, event_tail, task_limit)
            for job in ledger.jobs()
        ]
    }


def _paint(text: str, code: str, enabled: bool) -> str:
    return f"\033[{code}m{text}\033[0m" if enabled else text


def _elapsed(task: dict, now: float) -> str:
    started = task.get("started")
    if started is None:
        return "unknown"
    ended = task.get("ended")
    end = now if ended is None else ended
    try:
        return _duration(max(0.0, float(end) - float(started)))
    except (TypeError, ValueError):
        return "unknown"


def _terminal_text(snapshot: dict, color: bool, spinner: int, now: float) -> str:
    lines: list[str] = []
    jobs = snapshot["jobs"]
    if not jobs:
        return "Translate Any Book\nNo jobs."

    lines.append(_paint("Translate Any Book", "1;33", color))
    for index, item in enumerate(jobs):
        if index:
            lines.append("")
        job = item["job"]
        counts = item["counts"]
        usage = item["usage"]
        tasks = item["tasks"]
        job_id = str(job.get("id", ""))
        title = str(job.get("title") or job_id)
        state = str(job.get("state") or "unknown")
        lines.append(
            f"{_paint(title, '1;33', color)}  {job_id}  "
            f"{_paint(state, '1;35', color)}"
        )

        verified = _verified(counts)
        total = _total(counts)
        columns = shutil.get_terminal_size((100, 24)).columns
        width = max(10, min(30, columns - 45))
        filled = int(width * verified / total) if total else 0
        bar = "#" * filled + "-" * (width - filled)
        percent = f"{100.0 * verified / total:.1f}%" if total else "--%"
        lines.append(f"Progress: [{_paint(bar, '36', color)}] {verified}/{total} ({percent})")
        lines.append(f"ETA: {_eta_label(counts, tasks)}")

        states = list(_STATE_ORDER)
        states.extend(sorted(set(counts) - set(states)))
        count_text = "  ".join(f"{name}={int(counts.get(name, 0))}" for name in states)
        lines.append(f"Counts: {count_text}")
        if counts.get("blocked", 0):
            lines.append(
                _paint(
                    f"Needs you: {int(counts['blocked'])} blocked chunk(s).",
                    "1;35",
                    color,
                )
            )

        unknown = int(usage.get("cost_unknown_calls", 0) or 0)
        unknown_text = f" cost_unknown_calls={unknown}"
        if unknown:
            unknown_text += " (unknown)"
        lines.append(
            "Usage: "
            f"calls={int(usage.get('calls', 0) or 0)} "
            f"tokens_in={int(usage.get('input_tokens', 0) or 0)} "
            f"tokens_out={int(usage.get('output_tokens', 0) or 0)} "
            f"cost_usd=${float(usage.get('cost_usd', 0.0) or 0.0):.6f}"
            f"{unknown_text}"
        )

        lines.append("Recent tasks (8):")
        if not tasks:
            lines.append("  (none)")
        for task in tasks[:8]:
            running = task.get("state") == "running"
            spin = f" {_SPINNERS[spinner % len(_SPINNERS)]}" if running else ""
            provider = str(task.get("provider") or "unknown")
            model = str(task.get("model") or "unknown")
            lines.append(
                f" {spin} {task.get('role') or 'unknown'}  {provider}/{model}  "
                f"state={task.get('state') or 'unknown'}  "
                f"chunk_id={task.get('chunk_id') or 'unknown'}  "
                f"elapsed={_elapsed(task, now)}"
            )
            if task.get("error"):
                lines.append(f"    error={task['error']}")

        lines.append("Recent events (10):")
        events = item["events"]
        if not events:
            lines.append("  (none)")
        for event in events[-10:]:
            data = json.dumps(event.get("data", {}), ensure_ascii=False, sort_keys=True)
            lines.append(f"  #{event.get('seq', '?')} {event.get('type', 'unknown')} {data}")
        lines.append(f"Findings open (human): {item['findings_open']}")

    return "\n".join(lines)


def _color_enabled(stream) -> bool:
    if "NO_COLOR" in os.environ:
        return False
    try:
        return bool(stream.isatty())
    except (AttributeError, OSError):
        return False


def _run_terminal(args, ledger) -> int:
    event_tail = _EventTail()
    spinner = 0
    while True:
        snapshot = _snapshot(ledger, event_tail, task_limit=8)
        if args.json:
            text = json.dumps(snapshot, ensure_ascii=False)
            sys.stdout.write(text + "\n")
        else:
            color = _color_enabled(sys.stdout)
            if color:
                sys.stdout.write("\033[2J\033[H")
            text = _terminal_text(snapshot, color, spinner, time.time())
            sys.stdout.write(text + "\n")
        sys.stdout.flush()
        if args.once:
            return 0
        spinner += 1
        time.sleep(2.0)


def _html_page(token: str, show_logo: bool) -> str:
    logo = (
        '<img class="logo" src="/logo.png" alt="Translate Any Book logo">'
        if show_logo
        else ""
    )
    page = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Translate Any Book</title>
<style>
:root {
  color-scheme: dark;
  --space: #070913; --panel: #111426; --text: #f2f1ff; --muted: #aaa8c7;
  --gold: #f6c85f; --magenta: #ff4fd8; --violet: #9b7bff; --cyan: #55dce8;
}
* { box-sizing: border-box; }
body {
  margin: 0; min-height: 100vh; color: var(--text); font: 15px/1.5 system-ui, sans-serif;
  background: radial-gradient(circle at 15% 10%, #271442 0, transparent 32rem),
              radial-gradient(circle at 85% 20%, #092b38 0, transparent 30rem), var(--space);
}
header, main { width: min(1180px, 94vw); margin: auto; }
header { display: flex; align-items: center; gap: 1rem; padding: 1.5rem 0; }
h1 { margin: 0; color: var(--gold); font-size: clamp(1.65rem, 4vw, 2.5rem); }
.logo { width: 64px; height: 64px; object-fit: contain; }
#status { color: var(--muted); margin: 0 0 1rem; }
#jobs { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 25rem), 1fr)); gap: 1rem; }
.job { background: color-mix(in srgb, var(--panel) 94%, transparent); border: 1px solid #383052;
       border-radius: 1rem; padding: 1rem; box-shadow: 0 1rem 3rem #0007; }
.job h2 { color: var(--gold); margin: 0; overflow-wrap: anywhere; }
.job-id, .muted { color: var(--muted); overflow-wrap: anywhere; }
.state { color: var(--magenta); font-weight: 700; }
progress { width: 100%; height: 1rem; accent-color: var(--cyan); }
.counts { display: flex; flex-wrap: wrap; gap: .35rem .8rem; color: var(--cyan); }
.needs { border-left: 3px solid var(--magenta); padding: .4rem .7rem; color: #ffd7f5; }
.controls { display: flex; flex-wrap: wrap; gap: .6rem; margin: .8rem 0; }
button { border: 1px solid var(--violet); border-radius: .5rem; padding: .55rem .85rem;
         background: #241b45; color: var(--text); font: inherit; cursor: pointer; }
button:hover { background: #352765; }
button:focus-visible, a:focus-visible { outline: 3px solid var(--cyan); outline-offset: 3px; }
button:disabled { cursor: wait; opacity: .6; }
h3 { color: var(--violet); margin: 1rem 0 .35rem; }
ul { list-style: none; margin: 0; padding: 0; }
li { border-top: 1px solid #292840; padding: .45rem 0; overflow-wrap: anywhere; }
.error { color: #ff9bcf; white-space: pre-wrap; }
.spinner { display: inline-block; color: var(--cyan); animation: spin 1s linear infinite; }
@keyframes spin { to { transform: rotate(360deg); } }
@media (prefers-reduced-motion: reduce) { .spinner { animation: none; } }
@media (max-width: 520px) { .job { padding: .75rem; } header { padding-top: 1rem; } }
</style>
</head>
<body>
<header>__LOGO__<h1>Translate Any Book</h1></header>
<main>
<p id="status" role="status" aria-live="polite">Loading dashboard…</p>
<div id="jobs" aria-label="Translation jobs"></div>
</main>
<script>
"use strict";
const TOKEN = __TOKEN__;
const jobsRoot = document.getElementById("jobs");
const status = document.getElementById("status");

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text === null || text === undefined ? "" : String(text);
  return element;
}
function verified(counts) { return Number(counts.passed || 0) + Number(counts.approved || 0); }
function total(counts) { return Object.values(counts).reduce((sum, value) => sum + Number(value), 0); }
function duration(seconds) {
  seconds = Math.max(0, Math.round(seconds));
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes}m ${seconds % 60}s`;
  return `${Math.floor(minutes / 60)}h ${minutes % 60}m`;
}
function etaLabel(counts, tasks) {
  const chunks = new Map();
  for (const task of tasks) {
    if (task.chunk_id === null || task.started === null || task.ended === null) continue;
    if (!chunks.has(String(task.chunk_id))) chunks.set(String(task.chunk_id), []);
    chunks.get(String(task.chunk_id)).push([Number(task.started), Number(task.ended)]);
  }
  if (chunks.size < 3) return "unknown";
  const durations = [];
  for (const timestamps of chunks.values()) {
    durations.push(Math.max(...timestamps.map(pair => pair[1])) - Math.min(...timestamps.map(pair => pair[0])));
  }
  if (durations.length < 3 || durations.some(value => value < 0 || !Number.isFinite(value))) return "unknown";
  const average = durations.reduce((sum, value) => sum + value, 0) / durations.length;
  const remaining = Math.max(total(counts) - verified(counts), 0);
  return `${duration(remaining * average)} (estimate)`;
}
function elapsed(task) {
  if (task.started === null) return "unknown";
  const end = task.ended === null ? Date.now() / 1000 : Number(task.ended);
  return duration(Math.max(0, end - Number(task.started)));
}
async function control(job, action, button) {
  button.disabled = true;
  try {
    const response = await fetch(`/api/job/${encodeURIComponent(job.id)}/${action}`, {
      method: "POST", headers: {"X-TAB-Token": TOKEN}
    });
    let data = {};
    try { data = await response.json(); } catch (error) { /* body may be empty */ }
    if (!response.ok) throw new Error(data.error || `Control request failed (${response.status})`);
    await refresh(false);
    if (data.message) status.textContent = data.message;
  } catch (error) {
    status.textContent = error.message;
  } finally {
    button.disabled = false;
  }
}
function render(data) {
  const cards = [];
  data.jobs.forEach((item, index) => {
    const job = item.job, counts = item.counts, usage = item.usage;
    const card = node("section", "job");
    card.setAttribute("aria-labelledby", `job-title-${index}`);
    const heading = node("h2", "", job.title || job.id);
    heading.id = `job-title-${index}`;
    card.append(heading, node("div", "job-id", job.id), node("div", "state", job.state || "unknown"));

    const done = verified(counts), all = total(counts);
    const progress = node("progress");
    progress.max = all || 1; progress.value = done;
    progress.setAttribute("aria-label", `${done} of ${all} chunks verified`);
    card.append(progress, node("div", "", `${done}/${all} verified (${all ? (100 * done / all).toFixed(1) + "%" : "--%"})`));
    card.append(node("div", "muted", `ETA: ${etaLabel(counts, item.tasks)}`));

    const countList = node("div", "counts");
    countList.setAttribute("aria-label", "Chunk counts by state");
    for (const [state, count] of Object.entries(counts)) countList.append(node("span", "", `${state}=${count}`));
    card.append(countList);
    if (Number(counts.blocked || 0)) card.append(node("p", "needs", `Needs you: ${counts.blocked} blocked chunk(s).`));

    const unknown = Number(usage.cost_unknown_calls || 0);
    card.append(node("p", "", `Usage: calls=${usage.calls || 0} tokens_in=${usage.input_tokens || 0} tokens_out=${usage.output_tokens || 0} cost_usd=$${Number(usage.cost_usd || 0).toFixed(6)} cost_unknown_calls=${unknown}${unknown ? " (unknown)" : ""}`));
    card.append(node("p", "", `Findings open (human): ${item.findings_open}`));

    const controls = node("div", "controls");
    for (const [action, label] of [["pause", "Pause"], ["resume-request", "How to resume"]]) {
      const button = node("button", "", label);
      button.type = "button";
      button.setAttribute("aria-label", `${label}: ${job.title || job.id}`);
      button.addEventListener("click", () => control(job, action, button));
      controls.append(button);
    }
    card.append(controls);

    card.append(node("h3", "", "Recent tasks (8)"));
    const taskList = node("ul");
    for (const task of item.tasks.slice(0, 8)) {
      const row = node("li");
      if (task.state === "running") {
        const spinner = node("span", "spinner", "◐");
        spinner.setAttribute("aria-hidden", "true");
        row.append(spinner, document.createTextNode(" "));
      }
      row.append(document.createTextNode(`${task.role || "unknown"} · ${task.provider || "unknown"}/${task.model || "unknown"} · ${task.state || "unknown"} · chunk_id=${task.chunk_id || "unknown"} · elapsed=${elapsed(task)}`));
      if (task.error) row.append(node("div", "error", `error=${task.error}`));
      taskList.append(row);
    }
    if (!item.tasks.length) taskList.append(node("li", "muted", "No tasks."));
    card.append(taskList);

    card.append(node("h3", "", "Recent events (10)"));
    const eventList = node("ul");
    for (const event of item.events.slice(-10)) {
      eventList.append(node("li", "", `#${event.seq} ${event.type} ${JSON.stringify(event.data || {})}`));
    }
    if (!item.events.length) eventList.append(node("li", "muted", "No events."));
    card.append(eventList);
    cards.push(card);
  });
  if (!cards.length) cards.push(node("p", "muted", "No jobs."));
  jobsRoot.replaceChildren(...cards);
  status.textContent = `Updated ${new Date().toLocaleTimeString()}`;
}
async function refresh(schedule = true) {
  try {
    const response = await fetch("/api/state", {cache: "no-store"});
    if (!response.ok) throw new Error(`Dashboard request failed (${response.status})`);
    render(await response.json());
  } catch (error) {
    status.textContent = error.message;
  } finally {
    if (schedule) window.setTimeout(() => refresh(true), 2000);
  }
}
refresh(true);
</script>
</body>
</html>
"""
    return page.replace("__LOGO__", logo).replace("__TOKEN__", json.dumps(token))


def _handler_class(ledger, settings, token: str, event_tail: _EventTail):
    logo_path = settings.workspace.parent / "branding" / "logo.png"

    class DashboardHandler(BaseHTTPRequestHandler):
        server_version = "TABDashboard/1.0"

        def log_message(self, format, *args):
            return

        def _bytes(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, value) -> None:
            body = json.dumps(value, ensure_ascii=False).encode("utf-8")
            self._bytes(status, body, "application/json; charset=utf-8")

        def _not_found(self) -> None:
            self._json(404, {"error": "not found"})

        def _local_host(self) -> bool:
            """DNS-rebinding guard: a page from another site that resolves its name to 127.0.0.1 still sends its
            own name in the Host header. Only the dashboard's own loopback names are answered."""
            host = (self.headers.get("Host") or "").strip().lower()
            name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
            if name in ("127.0.0.1", "localhost", "[::1]"):
                return True
            self._json(403, {"error": "forbidden host"})
            return False

        def do_GET(self) -> None:
            if not self._local_host():
                return
            path = urlsplit(self.path).path
            if path == "/":
                html = _html_page(token, logo_path.is_file()).encode("utf-8")
                self._bytes(200, html, "text/html; charset=utf-8")
            elif path == "/api/state":
                self._json(200, _snapshot(ledger, event_tail, task_limit=100000))
            elif path == "/logo.png" and logo_path.is_file():
                try:
                    body = logo_path.read_bytes()
                except OSError:
                    self._not_found()
                else:
                    self._bytes(200, body, "image/png")
            else:
                self._not_found()

        def do_POST(self) -> None:
            if not self._local_host():
                return
            path = urlsplit(self.path).path
            parts = path.split("/")
            if len(parts) != 5 or parts[:3] != ["", "api", "job"]:
                self._not_found()
                return
            job_id = unquote(parts[3])
            action = parts[4]
            if not job_id or action not in ("pause", "resume-request"):
                self._not_found()
                return

            supplied = self.headers.get("X-TAB-Token", "")
            if not hmac.compare_digest(supplied.encode("utf-8"), token.encode("ascii")):
                self._json(403, {"error": "forbidden"})
                return
            job = ledger.job(job_id)
            if job is None:
                self._not_found()
                return
            current = job["state"]

            if action == "pause":
                if current not in ("running", "planned", "partial"):
                    self._json(409, {"error": f"Job is {current}; nothing to pause."})
                    return
                ledger.set_job_state(job_id, "pause_requested")
                self._json(200, {"ok": True, "job_id": job_id, "state": "pause_requested"})
                return

            # The dashboard has no scheduler, so it cannot restart stopped work. It must not fake a state change
            # either: that used to turn a finished ('translated') job back into 'partial' and never restarted it.
            if current == "running":
                message = "This job is already running."
            elif current in ("planned", "paused", "pause_requested", "partial", "needs_human"):
                message = f"Stopped work is restarted from a terminal with: tab resume {job_id}"
            else:
                self._json(409, {"error": f"Job is {current}; there is no unfinished work to resume."})
                return
            self._json(200, {"ok": True, "job_id": job_id, "state": current,
                             "resume_command": f"tab resume {job_id}", "message": message})

    return DashboardHandler


def _run_web(args, settings, ledger) -> int:
    token = secrets.token_urlsafe(32)
    event_tail = _EventTail()
    handler = _handler_class(ledger, settings, token, event_tail)
    server = ThreadingHTTPServer(("127.0.0.1", args.port), handler)
    try:
        host, port = server.server_address[:2]
        print(f"Translate Any Book dashboard: http://{host}:{port}/", file=sys.stderr, flush=True)
        server.serve_forever()
        return 0
    finally:
        server.server_close()


def run_dashboard(args, settings, ledger_factory) -> int:
    """Run the terminal dashboard or the loopback-only web dashboard."""
    ledger = ledger_factory(settings)
    try:
        if args.web:
            return _run_web(args, settings, ledger)
        return _run_terminal(args, ledger)
    except KeyboardInterrupt:
        return 0
