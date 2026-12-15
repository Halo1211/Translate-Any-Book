# Changelog

This project follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [0.1.4]

- Configure models by role, target language, local OCR and the output folder using `tab setup --menu`.
- Check local OCR before starting scanned or mixed PDF jobs. Text PDFs still work without OCR.
- Improve EPUB export fidelity, including image placement and captions.
- Keep Indonesian as the default. Verify accented Spanish text and Japanese characters in Markdown and PDF exports.

## [0.1.3]

- Pick an installed Ollama model by number in the short setup.
- Follow a short scanned-PDF guide link after setup. The full setup still shows local OCR installation commands.
- Open the result folder directly from the instructions shown after a successful automatic run.

## [0.1.2]

- The installer now offers a short setup that asks for a language and one AI tool. It shows the suggested model before saving and asks for consent if the selected tool runs online.
- Run `tab setup --easy` to open the short setup again. It shows how to place a book, start the automatic workflow, and open the result.
- Reinstalling TAB keeps your settings and skips the first-run questions.

## [0.1.1]

- Run `tab auto` to plan, translate, export, and check a book in one command. The existing confirmation and review gates still apply.
- Set an OCR engine and enable DocLayout-YOLO during setup. Use separate, explicit model names for translation, review, picture crops, and note layout.
- Follow beginner guides in English and Indonesian, with a complete OpenCode example, updated screenshots, and workflow diagrams.

## [0.1.0]

- Read scanned pages locally with MinerU, DeepSeek-OCR-2 through Ollama, or RapidOCR. Fallback recovers unread pages and reports each engine used.
- Preserve boxes, superscripts, captions, and table cells. Recover borderless tables with explicit column spacing and join verified page continuations.
- Use `tab audit-book` and `tab coverage` to check the source, translation, and exported notes. Re-export preserves edited notes and creates reviewable candidates.
- Use `tab upgrade` to reuse verified translations after extraction changes, `tab polish` to review language, and `tab corpus-run` to process groups of books.
- Disable MinerU telemetry before startup. Verify that Ollama models run locally, and require local weights for DocLayout-YOLO and RapidOCR inference.
- The synthetic PDF passed a local three-chunk translation, export, book audit, and 100% extraction and translation coverage. The GPU layout check returned eight regions.

## [0.1.0a1] - First alpha

### Added

- Whole-book extraction, translation, independent review, bounded repair, and resumable job records.
- Automatic number, negation, and unit checks.
- PDF text repair for reading order, broken sentences, lists, callout boxes, symbols, and watermarks.
- Figure extraction and repair, image crop review, table helper modules, and optional local layout detection.
- Layout checks and reports during export.
- Obsidian, Markdown, DOCX, PDF, EPUB, HTML, and TXT export, including book or chapter splits and bilingual output.
- Review, retry, status, language audit, coverage, merge, and local dashboard commands.
- Book analysis by a lead AI before translating (`tab analyze`, used only after `--approve`) and learning from
  corrected terms (`tab lessons`, confirmed terms carry over to later books in the same language).
- PDF tables: ruled tables are recognised as tables, and a table continued on the next page becomes one table
  (a repeated header is removed); used only when no word of the table area would be lost.
- Export text check: layout tidying may change how text looks, never which words it contains; a note that would
  lose a word is kept untidied, and `tab export` reports any translated word missing from the notes.
- Reviewers check every sentence for omissions; in the economy review modes a part with fewer sentences than its
  original is always reviewed.
- Beginner-friendly use: a `books` folder (books are found by file name), `tab open` to open the result folder,
  `Open-TAB.cmd` (a ready TAB window on Windows), plain-language `tab plan` and `tab doctor`.
- Documentation for complete beginners: illustrated guide from installing an AI tool to opening the result,
  AI tool install guide from official sources, troubleshooting by exact message, generated settings reference,
  colour flowcharts, Indonesian quick guide, and tests that keep the documentation in sync with the program.
- CLI adapters and HTTP provider kinds, including local Ollama.
- Local-by-default document transfer and telemetry settings; explicit cloud-transfer setting.
- OCR clean-up (model loops and chatter removed and reported) and an opt-in visual layout check (`export.visual_check`).
- Illustrated getting-started guide with real screenshots, and `python -m translate_any_book` as a fallback command.

### Hardened before the first release

- Privacy: `privacy.cloud_document_transfer` must be a real true/false (text such as "maybe" was read as yes); the
  vision and layout roles, `tab audit` and export helpers now obey it too.
- Coverage works for every input format (TXT, Markdown, HTML and DOCX crashed or reported nothing) and says
  "not checked" when the original file was moved.
- A crashed or force-closed run can be resumed at once (the job lock used to block it for 15 minutes).
- A wrong `--chapters` (for example `3-1`) or `--limit 0` no longer translates the whole book.
- Exports of two books, or two chapter selections, with the same title no longer overwrite each other; the previous
  export is kept until the new one is complete.
- Damaged, locked or empty books, a missing book or settings file, and wrong setting values give a clear message.
- Web dashboard refuses requests for other host names (DNS-rebinding guard).
- Book text is never passed as an argument to a `.cmd`/`.bat` program on Windows.
- Plain-text books: chapter lines ("Chapter 3", "Bab 2", ...) are detected.
- Python 3.10 and 3.11 compatibility (a 3.12-only f-string stopped `tab` from starting).

### Partial or not included

- Table-repair helpers exist, but PDF wiring is pending.
- OCR number cross-checking and figure-text reading exist as tested modules but are not called automatically yet.
- Sample polishing and section summaries exist as modules, but their CLI or export options are pending.
- The separate Catatan IPD mode is out of scope.
