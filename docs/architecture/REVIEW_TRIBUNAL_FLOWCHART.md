# Review tribunal rules

`tab retry` can revisit outstanding book findings. The independent reviewers recheck modified text, and findings
that require a human decision remain visible in `tab review`.

Colours: 🟪 AI · 🟨 checks and decisions · 🟥 your decision · 🟩 done · ⬜ bookkeeping.

Each chunk is checked deterministically and then sent to one or two independent reviewers. Reviewers do not see each other's verdicts. If a judge is configured and reviewer findings exist, the judge classifies findings; deterministic critical/high findings cannot be dismissed. Otherwise TAB applies its policy rules and either passes, repairs, or blocks the chunk for a person.

```mermaid
flowchart TD
    A["Translation exists"] --> B["Deterministic checks create findings"]
    B --> C["Independent reviewer calls; configured count"]
    C --> D{"Any findings from checks or reviewers"}
    D -- "No" --> PASS["Mark chunk passed"]
    D -- "Yes" --> E{"Judge route configured and any reviewer finding"}
    E -- "Yes" --> F["Judge returns repair, dismiss or human per finding"]
    E -- "No" --> G{"Finding severity low"}
    G -- "Yes" --> H["Mark noted by policy; do not repair"]
    G -- "No" --> I["Accept finding for repair by policy"]
    F --> L{"Judge verdict"}
    L -- "repair" --> REP["Accept for repair"]
    L -- "dismiss" --> K{"Deterministic check finding is critical or high"}
    K -- "Yes" --> HUM["Override dismiss to human"]
    K -- "No" --> DIS["Dismiss finding"]
    L -- "human or missing decision for reviewer finding" --> HUM
    L -- "Missing decision for checks finding" --> REP
    H --> M{"Any repair or human findings remain"}
    I --> M
    REP --> M
    DIS --> M
    HUM --> M
    M -- "No" --> PASS
    M -- "Repair findings; repair count below max_repair_iterations" --> N["Repair only affected blocks"]
    N --> O["Increment revision and repair count"]
    O --> B
    M -- "Human findings with no repair, or repair limit reached" --> BLOCK["Mark chunk blocked for human decision"]
    BLOCK --> REVIEW["tab review displays source, draft and findings"]
    REVIEW --> CHOOSE{"Human chooses"}
    CHOOSE -- "Approve" --> APPROVED["Mark chunk approved"]
    CHOOSE -- "Retry" --> RETRY["Reset repair count; return chunk to translated"]
    classDef ai fill:#8250df,stroke:#512a97,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
    classDef human fill:#cf222e,stroke:#82071e,color:#fff
    classDef ok fill:#1a7f37,stroke:#0f5323,color:#fff
    classDef local fill:#6e7781,stroke:#424a53,color:#fff
    class C,F,N ai
    class B,D,E,G,K,L,M check
    class HUM,BLOCK,REVIEW,CHOOSE human
    class PASS,APPROVED,DIS ok
    class A,H,I,REP,O,RETRY local
```

| Node | Code (file:function) | AI or deterministic | Costs tokens? |
|---|---|---|---|
| Deterministic findings | `checks.py:check_chunk`, `checks.py:check_block` | Deterministic | No |
| Independent reviewers | `pipeline.py:Engine.process_chunk`, `prompts.py:review` | AI | Yes |
| Judge activation and decisions | `pipeline.py:Engine.process_chunk`, `prompts.py:judge` | AI | Yes, if routed and reviewer findings exist |
| Judge verdict policy and severe-check override | `pipeline.py:Engine.process_chunk` | Deterministic policy around AI verdict | Judge call only |
| No-finding pass | `pipeline.py:Engine.process_chunk` | Deterministic | No |
| Low-severity note when no judge path is used | `pipeline.py:Engine.process_chunk` | Deterministic | No |
| Targeted repair and repeated checks/reviews | `pipeline.py:Engine.process_chunk`, `prompts.py:repair` | AI plus deterministic loop control | Yes |
| Blocked human review and approve/retry | `cli.py:cmd_review`, `cli.py:cmd_approve`, `cli.py:cmd_retry` | Human plus deterministic state updates | No |

**Exact policy notes:** with no judge path, low findings are marked `noted`; every other finding is accepted for repair. With a judge, `repair` is accepted, `dismiss` is dismissed except critical/high deterministic-check findings are converted to `human`, and other/missing verdicts become human except missing check verdicts default to repair. If no repair or human findings remain, the chunk passes. If human findings remain without a repair to perform, or the repair count has reached `max_repair_iterations`, the chunk is blocked. Where repair findings remain below the limit, TAB repairs those blocks and starts the checks/review cycle again.
