# Pictures and tables

How TAB keeps the pictures and tables of a book next to the right text. All of this runs on your computer; only
the optional **vision** checker uses an AI (and only when you set a `vision` route).

```mermaid
flowchart TD
    A["📖 Book file"]:::io --> B["🧹 Extract text<br/>extraction.py · text_repair.py<br/>pdf_repair.py · watermark.py"]:::local
    A --> C["🖼️ Cut out pictures and tables<br/>assets.py<br/>rendered from the page, so labels and arrows stay"]:::local
    B -- "page has no text<br/>(scanned)" --> O["🔎 OCR with a local vision model<br/>ocr.py · Ollama on 127.0.0.1"]:::ai
    O --> B
    C --> D["🧩 Whole-page scans: split into single pictures,<br/>remove headers and page numbers<br/>figure_repair.py"]:::local
    D --> E["🔍 Crop checks<br/>duplicate · blank · strip · cut off<br/>crop_team.py"]:::check
    E -. "optional vision route" .-> V["🤖 Vision checker looks at contact sheets"]:::ai
    V -.-> E
    E --> F["🔗 Link each picture to its caption<br/>and to the paragraph it follows"]:::local
    B --> T["🤖 Text and captions translated and checked"]:::ai
    F --> X["📦 Export: picture placed after its paragraph,<br/>caption translated; excluded crops skipped"]:::io
    T --> X
    X --> L["📐 Layout checks on the notes<br/>layout_team.py · layout_visual.py<br/>(word count must stay identical)"]:::check

    classDef io fill:#1f6feb,stroke:#0b3d91,color:#fff
    classDef local fill:#6e7781,stroke:#424a53,color:#fff
    classDef ai fill:#8250df,stroke:#512a97,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
```

| Step | Code | AI? |
|---|---|---|
| Picture and table crops, caption links, de-duplication | `assets.py` | no |
| Whole-page scan splitting | `figure_repair.py:repair_assets` | no |
| Crop checks and fixes (crops grow or shrink; originals are never overwritten) | `crop_team.py:run_crop_team` | optional `vision` role |
| OCR of scanned pages | `ocr.py` (loopback model server only) | local vision model |
| Layout checks and safe fixes | `layout_team.py`, `layout_visual.py` | optional `layout` role |

**Not used automatically yet** (code and tests exist, see the
[feature parity matrix](../audit/FEATURE_PARITY_MATRIX.md)): rebuilding broken tables from the PDF
(`tables.py`) and the second-engine OCR cross-check and text-inside-pictures box (`ocr_quality.py`).
