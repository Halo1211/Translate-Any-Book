# Changelog

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.0a1] - First alpha

### Added

- Whole-book extraction, translation, independent review, bounded repair, and resumable job records.
- Automatic number, negation, and unit checks.
- PDF text repair for reading order, broken sentences, lists, callout boxes, symbols, and watermarks.
- Figure extraction and repair, image crop review, table helper modules, and optional local layout detection.
- Layout checks and reports during export.
- Obsidian, Markdown, DOCX, PDF, EPUB, HTML, and TXT export, including book or chapter splits and bilingual output.
- Review, retry, status, language audit, coverage, merge, and local dashboard commands.
- CLI adapters and HTTP provider kinds, including local Ollama.
- Local-by-default document transfer and telemetry settings; explicit cloud-transfer setting.

### Partial or not included

- Table-repair helpers exist, but PDF wiring is pending.
- OCR hallucination filtering is partial; OCR cross-checking, figure text recognition, and visual layout review are not included.
- Sample polishing and section summaries exist as modules, but their CLI or export options are pending.
- The separate Catatan IPD mode is out of scope.
