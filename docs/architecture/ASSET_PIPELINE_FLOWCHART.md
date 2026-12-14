# Asset pipeline: planned TAB work and legacy comparison

Figures, tables-as-images, and OCR are **PLANNED** for TAB; they are not implemented in the checked-in TAB code. The comparison lane records the audited V17 behavior only, including its limitations. The planned lane is a target, not a claim about current capability.

```mermaid
flowchart LR
    subgraph TAB["TAB asset work - PLANNED"]
        A["PLANNED: book pages and embedded assets"]
        A --> B["PLANNED: detect figures and table regions"]
        B --> C["PLANNED: OCR scanned page images"]
        C --> D["PLANNED: preserve page order, captions and asset links"]
        D --> E["PLANNED: translate surrounding text and captions"]
        E --> F["PLANNED: validate table structure and asset coverage"]
        F --> G["PLANNED: export Markdown with resolved assets"]
    end
    subgraph LEGACY["LEGACY V17 behavior from audit"]
        H["PDF or EPUB extracted to book.json"]
        H --> I["PDF reading-order repair before translation"]
        I --> J["Local OCR only for eligible page_image blocks"]
        J --> K["If Ollama unreachable, log and continue with image"]
        K --> L["Audit may run pagecrop, figsplit and tabel_lepas"]
        L --> M["Figure retrofit and table crops"]
        M --> N["Visual table judgment or rebuild; cached checks"]
        N --> O["Export assets alongside notes"]
    end
    classDef ai fill:#5b2a86,color:#fff;
    classDef det fill:#1f4e5f,color:#fff;
    class J,N ai;
    class H,I,K,L,M,O det;
```

| Node | Code (file:function) | AI or deterministic | Costs tokens? |
|---|---|---|---|
| TAB asset detection and OCR | Not implemented in this snapshot | Planned | Not applicable |
| TAB page order, captions and asset links | Not implemented in this snapshot | Planned | Not applicable |
| TAB table validation and asset-aware export | Not implemented in this snapshot | Planned | Not applicable |
| Legacy extraction and PDF reading-order repair | `msb/extract.py:extract`, `msb/rejoin.py:run` (legacy audit refs `msb.py:164-180`) | Deterministic | No |
| Legacy eligible-page OCR | `msb.py:cmd_run` OCR stage (legacy audit refs `msb.py:118-153`) | AI, local Ollama | Yes, local inference |
| Legacy OCR unavailable behavior | `msb.py:cmd_run` OCR stage | Deterministic fallback: log and leave page as image | No extra call |
| Legacy pagecrop, figsplit and table rebuild | `msb.py:cmd_audit`, `msb/pagecrop.py`, `msb/figsplit.py`, `msb/tabel_lepas.py` | Deterministic image/layout operations | No |
| Legacy figure retrofit and table crops | `msb/figures.py`, `msb/tim_crop.py` | Mostly deterministic asset work | No |
| Legacy visual table check/rebuild | `msb/visual.py:check_table` | AI vision plus deterministic word checks | Yes |
| Legacy asset export | `msb/export.py:export_book` | Deterministic | No |
