# Pictures and tables

How TAB keeps the pictures and tables of a book next to the right text. All of this runs on your computer; only
the optional **vision** checker uses an AI (and only when you set a `vision` route).

```mermaid
flowchart TD
    S["Optional setup: install OCR and layout models, then enable them in tab setup"]:::local
    A["📖 Book file"]:::io --> B["🧹 Extract text<br/>extraction.py · text_repair.py<br/>pdf_repair.py · watermark.py"]:::local
    S -. "sets the options" .-> B
    A --> C["🖼️ Cut out pictures and tables<br/>assets.py<br/>rendered from the page, so labels and arrows stay"]:::local
    B -- "page has no text and OCR approved" --> O["🔎 Local OCR<br/>MinerU · DeepSeek-OCR-2 · RapidOCR"]:::ai
    O --> Q["Compare the second read<br/>retain uncertain pages and flag numbers"]:::check --> B
    B --> R["Join continued tables<br/>preserve explicit cell boundaries and boxes"]:::local
    C --> D["🧩 Crop figures using PDF geometry<br/>and optional DocLayout-YOLO detections"]:::local
    D --> E["🔍 Crop checks<br/>duplicate · blank · strip · cut off<br/>crop_team.py"]:::check
    E -. "optional vision route" .-> V["🤖 Vision checker looks at contact sheets"]:::ai
    V -.-> E
    E --> F["🔗 Link each picture to its caption<br/>and to the paragraph it follows"]:::local
    R --> T["🤖 Text and captions translated and checked"]:::ai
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
| OCR of scanned pages | `ocr_engines.py` and `ocr_quality.py` | local OCR and optional second read |
| Table boundaries, joined rows and cell content | `extraction.py`, `tables.py`, `prepare.py` | optional local or consented vision review |
| Layout checks and safe fixes | `layout_team.py`, `layout_visual.py` | optional `layout` role |

Text inside pictures can be shown in a callout when `extraction.ocr.figure_text` is enabled. OCR disagreements
and suspected crop issues stay in the reports for review. [Feature parity matrix](../audit/FEATURE_PARITY_MATRIX.md)

Repeated source placements stay in the export. TAB omits a duplicate crop only when the retained file has
matching image bytes, placement and caption. A caption can also anchor the next figure, including when the
caption itself is displayed under the previous figure.
