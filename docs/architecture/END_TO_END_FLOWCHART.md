# Translate Any Book end-to-end flow

This is the current TAB flow represented by the checked-in implementation. Installation and the setup wizard are boundaries only in this snapshot: the package metadata and wizard module are not present here. The runtime translates text blocks, checks them, routes review decisions, and exports Markdown.

```mermaid
flowchart TD
    A["Install TAB package"] --> B["tab setup command"]
    B --> C["Setup wizard handoff; wizard implementation not in snapshot"]
    C --> D["Configure language, profile, providers and role routes"]
    D --> E["tab config validate --for-run"]
    E --> F{"Required routes valid and primary-route privacy allowed"}
    F -- "No" --> G["Fix settings; do not start"]
    G --> D
    F -- "Yes" --> H["tab plan: extract blocks, plan chunks, estimate calls"]
    H --> I["tab start: revalidate settings and create or reuse job"]
    I --> J{"Confirm estimated budget before start"}
    J -- "No" --> K["Return without starting"]
    J -- "Yes" --> L["Acquire exclusive lease; mark job running"]
    L --> M["Pick pending or recoverable chunks"]
    M --> N["Translator AI creates translations"]
    N --> O["Deterministic checks: missing text, numbers, tables, length and markup"]
    O --> P["Reviewer 1 and optional reviewer 2 run independently"]
    P --> Q{"No deterministic or reviewer findings"}
    Q -- "Yes" --> R["Mark chunk passed"]
    Q -- "No" --> S{"Judge configured and any reviewer finding"}
    S -- "Yes" --> T["Judge assigns repair, dismiss or human"]
    S -- "No" --> U["Policy: low severity noted; other findings sent to repair"]
    T --> V{"Actionable repair findings"}
    U --> V
    V -- "Yes, under repair limit" --> W["Targeted translator repair of affected blocks"]
    W --> O
    V -- "No repair and no human" --> R
    V -- "Human needed or repair limit reached" --> X["Mark chunk blocked"]
    X --> Y["tab review shows source, draft and findings"]
    Y --> Z{"Human action"}
    Z -- "tab approve" --> AA["Mark chunk approved"]
    Z -- "tab retry" --> AB["Reset repairs and return chunk to translated"]
    AB --> AC["tab resume"]
    AC --> L
    AA --> AC
    R --> AD
    AD --> AE{"All chunks passed or approved"}
    AE -- "Yes" --> AF["Job state translated"]
    AE -- "No; blocked chunks" --> AG["Job state needs_human"]
    AE -- "No; work remains" --> AH["Job state partial"]
    L -. "tab pause or dashboard pause" .-> AI["pause_requested, then paused at scheduler boundary"]
    L -. "tab cancel" .-> AJ["cancel_requested, then cancelled"]
    L -. "Call-count or USD budget cap" .-> AK["Pause worker; preserve completed work"]
    AI --> AC
    AK --> AL["tab resume after budget/config decision"]
    AL --> L
    AF --> AM{"Whole-book export gate"}
    AG --> AM
    AH --> AM
    AM -- "Every chunk done or allow-unverified" --> AN["Write into staging directory"]
    AM -- "Gate fails" --> AO["Resolve via tab review/retry, or explicitly allow unverified"]
    AO --> AM
    AN --> AP["Replace previous output and staging with os.replace"]
    AP --> AQ["Markdown / Obsidian export"]
    classDef ai fill:#5b2a86,color:#fff;
    classDef det fill:#1f4e5f,color:#fff;
    class N,P,T,W ai;
    class A,B,C,D,E,F,G,H,I,J,K,L,M,O,Q,R,S,U,V,X,Y,Z,AA,AB,AC,AD,AE,AF,AG,AH,AI,AJ,AK,AL,AM,AN,AO,AP,AQ det;
```

| Node | Code (file:function) | AI or deterministic | Costs tokens? |
|---|---|---|---|
| Install package | Not present in this snapshot | Planned / external | No |
| `tab setup` handoff | `cli.py:cmd_setup` → `.wizard.run_wizard` (wizard module absent) | CLI handoff; implementation unavailable here | Not established |
| Configure and validate for run | `config.py:load`, `config.py:validate` | Deterministic | No |
| Privacy gate | `config.py:validate(for_run=True)`, `providers.py:is_local_kind` | Deterministic; checks primary routes for required roles and judge, not fallback routes | No |
| Plan and estimate | `cli.py:cmd_plan`, `cli.py:_prepare`, `pipeline.py:plan_chunks`, `pipeline.py:estimate` | Deterministic; plan explicitly makes no AI calls; extraction implementation is absent from this snapshot | No |
| Start, confirmation, job creation | `cli.py:cmd_start`, `ledger.py:create_job` | Deterministic | No |
| Lease and scheduler | `pipeline.py:Engine.run`, `ledger.py:acquire_lease`, `ledger.py:renew_lease` | Deterministic | No |
| Translation | `pipeline.py:Engine._translate`, `prompts.py:translate` | AI | Yes |
| Deterministic checks | `pipeline.py:Engine.process_chunk`, `checks.py:check_chunk` | Deterministic | No |
| Independent reviewers | `pipeline.py:Engine.process_chunk`, `prompts.py:review` | AI | Yes |
| Judge and verdict handling | `pipeline.py:Engine.process_chunk`, `prompts.py:judge` | AI judge plus deterministic policy | Yes, when configured and called |
| Targeted repair loop | `pipeline.py:Engine.process_chunk`, `prompts.py:repair` | AI repair plus deterministic routing | Yes |
| Human review, approve and retry | `cli.py:cmd_review`, `cli.py:cmd_approve`, `cli.py:cmd_retry` | Human plus deterministic state updates | No |
| Pause, resume, cancel and dashboard controls | `cli.py:cmd_pause`, `cli.py:cmd_resume`, `cli.py:cmd_cancel`, `dashboard.py:DashboardHandler.do_POST` | Deterministic | No |
| Runtime budget pause | `pipeline.py:Engine._budget_gate`, `pipeline.py:Engine.call` | Deterministic | No |
| Whole-book gate and atomic export | `pipeline.py:export_job`, `cli.py:cmd_export` | Deterministic | No |
