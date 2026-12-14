# State and recovery

Use `tab upgrade` when a saved job needs newer extraction. It reuses matching verified blocks and preserves the
old job. Re-export keeps user-edited notes and writes a separate candidate when generated content changes.

In short: **everything is saved as it happens.** Stop with Ctrl+C, `tab pause` or the dashboard, or lose power: `tab resume` continues exactly where it stopped, and nothing finished is done (or paid for) twice.

TAB keeps job and chunk progress in a SQLite ledger so completed work can be resumed. A lease prevents two schedulers from working the same job at once; a repeated job request for the same source hash and target language reuses the existing non-cancelled job. Export is written to a staging directory and moved into place only after files are complete. This state diagram shows deterministic state transitions; AI calls are separate ledger tasks.

### One piece (chunk)

```mermaid
stateDiagram-v2
    [*] --> pending
    pending --> translated: translator result saved
    translated --> reviewing: checks and reviewers start
    reviewing --> passed: no unresolved findings
    reviewing --> repairing: targeted repair needed
    repairing --> translated: repaired revision saved
    reviewing --> blocked: human needed or repair limit
    blocked --> approved: tab approve
    blocked --> translated: tab retry resets repair count
    passed --> [*]
    approved --> [*]
    classDef done fill:#1a7f37,color:#fff
    classDef wait fill:#cf222e,color:#fff
    class passed,approved done
    class blocked wait
```

### The whole book (job)

```mermaid
stateDiagram-v2
    [*] --> planned
    planned --> running: start acquires lease
    planned --> pause_requested: tab pause
    partial --> running: resume
    partial --> pause_requested: tab pause
    paused --> running: resume
    needs_human --> running: retry or resume
    running --> pause_requested: tab pause or dashboard
    pause_requested --> paused: scheduler stops
    running --> cancel_requested: tab cancel
    cancel_requested --> cancelled: scheduler stops
    running --> paused: call or USD budget cap
    running --> partial: unfinished chunks remain
    running --> needs_human: blocked chunks remain
    running --> translated: every chunk is done
    classDef done fill:#1a7f37,color:#fff
    classDef wait fill:#cf222e,color:#fff
    class translated done
    class needs_human,paused wait
```

| Node | Code (file:function) | AI or deterministic | Costs tokens? |
|---|---|---|---|
| Chunk states and completed-state definition | `ledger.py:CHUNK_STATES`, `ledger.py:DONE_STATES` | Deterministic | No |
| Job states and transitions | `pipeline.py:Engine.run`, `cli.py:cmd_pause`, `cli.py:cmd_cancel`, `cli.py:cmd_resume` | Deterministic | No |
| Durable SQLite ledger and event log | `ledger.py:Ledger` | Deterministic | No |
| Idempotent job creation by source hash and target language | `ledger.py:Ledger.create_job` | Deterministic | No |
| Exclusive lease, renewal and release | `ledger.py:Ledger.acquire_lease`, `ledger.py:Ledger.renew_lease`, `ledger.py:Ledger.release_lease` | Deterministic | No |
| Chunk and task checkpoints | `ledger.py:Ledger.update_chunk`, `ledger.py:Ledger.start_task`, `ledger.py:Ledger.finish_task` | Deterministic | No |
| Pause, resume and cancel controls | `cli.py:cmd_pause`, `cli.py:cmd_resume`, `cli.py:cmd_cancel`; `dashboard.py:DashboardHandler.do_POST` | Deterministic | No |
| Budget pause | `pipeline.py:Engine._budget_gate`, `pipeline.py:Engine.run` | Deterministic | No |
| Atomic staged export | `pipeline.py:export_job`, `safeio.py:atomic_write_text`, `safeio.py:atomic_write_json` | Deterministic; uses `os.replace` for output swap | No |

The lease is stored on the job row with an owner and expiry; it is renewed as chunk futures complete and released when the scheduler exits. Chunk checkpoints and task usage are stored in SQLite. Atomic export stages a full directory, moves any existing output to a timestamped backup, and then uses `os.replace` to put the staging directory at the final path.
