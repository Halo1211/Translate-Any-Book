# How TAB works, end to end

Colours: 🟦 your files · ⬜ work on your computer (no AI) · 🟪 AI · 🟨 checks · 🟥 your decision · 🟩 done.
Simple overview: [README](../../README.md#how-it-works). Other diagrams:
[review tribunal](REVIEW_TRIBUNAL_FLOWCHART.md) · [agent routing](AGENT_ROUTING_FLOWCHART.md) ·
[pictures](ASSET_PIPELINE_FLOWCHART.md) · [state and recovery](STATE_AND_RECOVERY.md).

## 1. From setup to a plan and the book brief

```mermaid
flowchart TD
    S1["⚙️ <b>tab setup --menu</b><br/>language · models per role · privacy · local OCR · output folder"]:::local
    S2{"🔒 Settings valid?<br/>online AI allowed<br/>for every role and fallback?"}:::check
    S3["Fix settings<br/>tab doctor · tab config explain"]:::human
    P1["📖 <b>tab auto</b> or <b>tab plan</b><br/>find the book"]:::io
    P2["🧹 Extract and tidy<br/>columns · boxes · joined tables<br/>pictures · page stamps"]:::local
    P3["✂️ Split into pieces<br/>never inside a paragraph<br/>estimate AI requests"]:::local
    P4["📋 Plan shown<br/>nothing sent anywhere"]:::ok
    A1["🧭 <b>tab analyze</b><br/>lead AI reads a sample:<br/>field · style · terms · names"]:::ai
    A2{"🙋 You read and edit<br/>profile.yaml"}:::human
    A3["✅ <b>--approve</b><br/>brief used for this book"]:::ok
    S4{"Confirm translation run?"}:::human
    S5{"Pages need OCR?"}:::check
    S6["Check local prerequisites and extract scanned pages"]:::local
    S7{"All required pages extracted?"}:::check
    S8["Create translation job"]:::ok
    S9["Fix OCR setup or unreadable pages and retry"]:::human

    S1 --> S2
    S2 -- "no" --> S3 --> S1
    S2 -- "yes" --> P1 --> P2 --> P3 --> P4
    P4 -- "optional brief" --> A1 --> A2 --> A3 --> S4
    P4 -- "automatic workflow or manual start" --> S4
    S4 -- "approved" --> S5
    S4 -- "declined" --> P4
    S5 -- "yes" --> S6 --> S7
    S5 -- "no" --> S8
    S7 -- "yes" --> S8
    S7 -- "no" --> S9 --> P4

    classDef io fill:#1f6feb,stroke:#0b3d91,color:#fff
    classDef local fill:#6e7781,stroke:#424a53,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
    classDef human fill:#cf222e,stroke:#82071e,color:#fff
    classDef ok fill:#1a7f37,stroke:#0f5323,color:#fff
```

## 2. Translating one piece

When an approved start includes scanned pages, TAB runs the selected local OCR engine before it creates
translation chunks. `tab upgrade` re-extracts a saved job and carries matching verified blocks forward.
`tab corpus-run` applies the start, audit, and export stages to a folder of eligible books.

```mermaid
flowchart TD
    T0["▶️ <b>tab auto</b> / <b>tab start</b> / <b>tab resume</b><br/>locks the job while it runs"]:::local
    T1["🤖 <b>Translator</b> AI<br/>with the book brief<br/>and learned terms"]:::ai
    LS["🧠 <b>Lesson saved</b><br/>corrected term used for<br/>the next pieces"]:::ok
    C1["📏 <b>Rule checks</b><br/>numbers · units · doses<br/>negations · at least / at most<br/>links · tables · glossary"]:::check
    C2["🧐 <b>Checker 1</b> AI"]:::ai
    C3["🧐 <b>Checker 2</b> AI<br/>optional, other company"]:::ai
    Q{"Any problem?"}:::check
    J["⚖️ <b>Judge</b> AI<br/>repair · dismiss · ask human"]:::ai
    R{"Repair attempts left?"}:::check
    F["🛠️ <b>Repair</b><br/>only the affected sentences"]:::ai
    OK["✅ <b>Verified</b>"]:::ok
    B["⛔ <b>Blocked</b><br/>waits for you"]:::human
    H{"🙋 <b>tab review</b>"}:::human

    T0 --> T1 --> C1 & C2 & C3 --> Q
    Q -- "no" --> OK
    Q -- "yes, judge configured" --> J
    Q -- "actionable finding, no judge" --> R
    J -- "dismiss" --> OK
    J -- "repair" --> R
    J -- "ask human" --> B
    R -- "yes" --> F --> C1
    F -. "term corrected<br/>and passed" .-> LS -.-> T1
    R -- "no" --> B
    B --> H
    H -- "tab approve" --> OK
    H -- "tab retry" --> F

    classDef local fill:#6e7781,stroke:#424a53,color:#fff
    classDef ai fill:#8250df,stroke:#512a97,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
    classDef human fill:#cf222e,stroke:#82071e,color:#fff
    classDef ok fill:#1a7f37,stroke:#0f5323,color:#fff
```

Without a judge, low-severity findings are only noted and all others go to repair. Every result is written to the
job database immediately, so nothing that is finished is ever done twice.

## 3. Stopping, limits and the result

Optional whole-book polish runs before export. The saved output retains the book audit and coverage reports,
including gaps in notes, crops, boxes, numbers, or source text.

```mermaid
flowchart TD
    W["🔄 Translating"]:::ai
    P["⏸️ <b>Paused</b><br/>Ctrl+C · tab pause · dashboard<br/>budget limit · AI quota or login"]:::human
    X["💥 Crash or power cut"]:::human
    D{"All pieces verified<br/>or approved?"}:::check
    N["🙋 <b>needs_human</b><br/>tab review"]:::human
    E["📦 Export<br/>optional image crop and layout checks<br/>write and audit the finished files"]:::io
    O["📁 <b>workspace/output/&lt;title&gt;</b><br/>formats/ Word · PDF · EPUB · HTML<br/>Obsidian notes · pictures"]:::io
    V["📊 Check coverage<br/>automatic after export in tab auto"]:::ok
    G["Draft export, clearly marked<br/>tab export --allow-unverified"]:::human

    W -- "stop" --> P -- "tab resume" --> W
    W -- "crash" --> X -- "tab resume<br/>(stale lock is taken over)" --> W
    W -- "finished" --> D
    D -- "yes" --> E --> O --> V
    D -- "no" --> N
    N -- "approve / retry" --> W
    N -. "only if you ask" .-> G

    classDef io fill:#1f6feb,stroke:#0b3d91,color:#fff
    classDef ai fill:#8250df,stroke:#512a97,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
    classDef human fill:#cf222e,stroke:#82071e,color:#fff
    classDef ok fill:#1a7f37,stroke:#0f5323,color:#fff
```
