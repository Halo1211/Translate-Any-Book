# Predecessor flowchart (historical)

For the current workflow, including OCR, verified translation reuse, and book audit, see the
[end-to-end diagram](END_TO_END_FLOWCHART.md).

> Historical reference only: how the private predecessor project worked, kept to show what TAB replaced. For how TAB works, see [END_TO_END_FLOWCHART.md](END_TO_END_FLOWCHART.md).

This is the **LEGACY** V17 book flow described by `legacy_audit.md`, not the current Translate Any Book pipeline. It shows the audited order, including the cost guard, per-chunk review, post-translation audit, and merge step.

```mermaid
flowchart TD
    A["LEGACY: msb.py run"] --> B["Discover and order EPUB or PDF books"]
    B --> C["Acquire work/run.lock; load merged config and glossary"]
    C --> D["Extract to work book.json"]
    D --> E["PDF reading-order repair with rejoin"]
    E --> F{"split ratio greater than 0.08"}
    F -- "Yes" --> X["Stop with ProviderError before translation"]
    F -- "No" --> G["Local OCR for eligible page-image blocks"]
    G --> H["Filter chapters and plan/cache chunks"]
    H --> I{"Stale cache and untranslated thresholds exceeded without approval"}
    I -- "Yes" --> Y["Stop at cost guard"]
    I -- "No" --> J["Parallel prefetch missing chunks"]
    J --> K["Writer translates chunk"]
    K --> L["Deterministic checks create local flags"]
    L --> M{"Review mode selects this unit"}
    M -- "No" --> O{"Another chunk"}
    M -- "Yes" --> N["Reviewer rewrites selected units"]
    N --> P["Accept rewrite only when local problem count does not rise"]
    P --> Q{"Up to 3 review rounds; flags cleared by 2 approvals"}
    Q -- "Another review round" --> N
    Q -- "Rounds complete; retain remaining flags" --> O
    O -- "Yes" --> K
    O -- "No" --> R["Incremental chapter export; then final export"]
    R --> S["Set complete_draft before automatic audit"]
    S --> T["Audit: extraction, PDF assets, missing translations, fix rounds"]
    T --> U["Arbitration, language audit, list/table repairs, text fixes"]
    U --> V["Figure retrofit, table crops and visual table checks"]
    V --> W["Re-export, deterministic verification and audit note"]
    W --> Z{"All books in folder complete"}
    Z -- "Yes" --> AA["Merge team for folder"]
    Z -- "No" --> AB["End this book run"]
    classDef ai fill:#5b2a86,color:#fff;
    classDef det fill:#1f4e5f,color:#fff;
    class G,K,N,U,V,AA ai;
    class A,B,C,D,E,F,H,I,J,L,M,O,P,Q,R,S,T,W,X,Y,Z,AB det;
```

| Node | Code (file:function) | AI or deterministic | Costs tokens? |
|---|---|---|---|
| Discover and order; lock; config | `msb.py:books`; `msb.py:66-102,289-294` (legacy audit refs) | Deterministic | No |
| Extract and PDF reading-order repair | `msb/extract.py:38-57`; `msb/rejoin.py:run` | Deterministic | No |
| Reading-order stop gate | `msb/rejoin.py:split_ratio` | Deterministic | No |
| Local OCR | `msb.py:118-153` (OCR stage in legacy audit) | AI, local | Yes, local inference |
| Chapter filtering, chunking and cache | `msb.py:183-187`; `msb/translate.py:55-65,241-243` | Deterministic | No |
| Cost guard and parallel prefetch | `msb.py:188-202,247-284` | Deterministic | No |
| Writer translation | `msb/translate.py:translate_chunk` | AI | Yes |
| Local checks and flags | `msb/checks.py:check` | Deterministic | No |
| Review selection, rewrites and approval rounds | `msb/translate.py:translate_chunk` | AI plus deterministic acceptance rules | Yes |
| Incremental/final export | `msb/export.py:16-19,908-935` (legacy audit refs) | Deterministic | No |
| Post-translation audit and fixes | `msb.py:cmd_audit`, `msb.py:cmd_fix` | Mixed: deterministic and AI fix/review calls | Conditional |
| Arbitration and language audit | `msb/translate.py:175-210`; `msb.py:1004-1094` | AI | Yes |
| Figure/table work and visual checks | `msb.py:1146-1217`; `msb/visual.py:74-95` | Mixed: deterministic image operations and AI judgement | Conditional |
| Verification and audit note | `msb.py:cmd_verify`, `msb.py:cmd_audit` | Deterministic | No |
| Folder merge | `msb/merge.py:TOPICS,WRITE` | AI plus deterministic number guards | Yes |
