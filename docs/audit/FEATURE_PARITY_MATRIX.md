# Feature parity: legacy predecessor → Translate Any Book

Every legacy module (`msb/*.py`, root `*.py`) and every team in legacy `TEAMS.md`, mapped to TAB.
Status: ✅ covered (equal or better) · 🟡 partial · ❌ missing → task · ⛔ intentionally not ported (reason given).

## Core translation
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| extract.py | EPUB/PDF → chapters of blocks | extraction.py (+ txt, md, html, docx) | ✅ |
| translate.py, go_review.py, team_review.py | writer + reviewer + flags | pipeline.py (2 independent reviewers, judge, bounded repair, ledger) | ✅ |
| checks.py, clinical_guard.py | local number/negation/unit checks | checks.py + language packs (any language pair) | ✅ |
| llm.py | OpenCode Go client | providers.py (11 CLI tools + 4 HTTP kinds) | ✅ |
| arbitrate (consultant) | 2-model tribunal for leftovers | judge step | ✅ |
| cmd_verify / cmd_fix / cmd_status | re-check, fix, status | `tab review/retry/status`, dashboard | ✅ |
| luna_check.py | cheap sample second opinion | `tab audit` (language audit, sampled) | ✅ |
| cmd_polish (language editor) | sample 60 paragraphs/book, polish | enrich.polish_sample (accepted only if checks find nothing new) | ✅ module, CLI pending |
| merge.py (`gabung`) | several books on one subject → one | merge.py + `tab merge` | ✅ |
| coverage.py | every source sentence present in notes | enrich.coverage_report + `tab coverage`: source→extraction (same language) and extraction→translation (presence + numbers) | ✅ better (legacy-style cross-language matching was a bug, fixed) |
| summary.py | "Summary" box per long section | enrich.summarize_sections (numbers must exist in the section) | ✅ module, export option pending |
| export.emphasize | ==highlight== doses/frequencies, **bold** warnings | enrich.emphasize, units + warning words per language pack, `export.highlight` | ✅ |

## PDF text repair
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| continuation.py, cmd_sambung | rejoin sentences cut by columns/pages | pdf_repair.py + column-aware order | ✅ |
| rejoin.py, pulih_rejoin.py | OCR-layer (raster page) PDFs; restore wrongly dropped headers | text_repair.py | ✅ |
| pulih_kalimat.py | recover missing source sentences by PDF position | text_repair.py | ✅ |
| lists.py, butir_level.py | picture bullets merged into one paragraph; nested bullet levels | text_repair.py | ✅ |
| boxsplit.py, boxbutir.py, epub_box.py | boxes: body text swallowed, drawn-circle bullets, EPUB boxes flattened | `text_repair.py` + EPUB markup extraction → level-0 title/level-1 member blocks; visible HTML/EPUB/PDF, bordered/shaded Word and TXT, Markdown/Obsidian callouts; LAY011 + source-vs-note count in layout/coverage reports | ✅ |
| label_body.py | body text misread as figure labels | text_repair.py | ✅ |
| pdffix.py | symbol fonts read as letters | text_repair.map_symbol_text | ✅ |
| textfix.py | local text team (glued words, stray lines) | text_repair.py (ungluing only with evidence from the same book; shape-only split corrupted "within") | ✅ safer |
| watermark (user) | stamp removal | watermark.py + header/footer report | ✅ |

## Figures (crop team)
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| figures.py, gambar_auto.py | whole-figure crops, caption pairing | assets.py | ✅ |
| figraster.py, figsplit.py, pagecrop.py | books whose pages are one raster image | figure_repair.py | ✅ |
| gambar_lepas.py | pictures no figure block covers | figure_repair.py | ✅ |
| kolomsplit.py, pisah_halaman.py | two figures cut as one; whole-page grabs | figure_repair.py | ✅ |
| stripcut.py, trimtab.py, headclip.py | thumb tabs, header bands, page-number strips | figure_repair.py | ✅ |
| gambar_teks.py, blokdekor.py | crops that are really text / decorations | figure_repair.py + crop_team (text → shrink) | ✅ |
| figfix.py, recrop.py | widen crops cut at an edge | crop_team.grow_crop (grows until background, original kept) | ✅ |
| tim_crop.py, tim_satu.py, cek_gambar.py, dedupe_note.py | vision crop review, duplicates | crop_team.py + `roles.vision` (codex/opencode/ollama/OpenAI/Anthropic/Gemini), cached per crop; duplicates need pixel evidence (hash-only flagged 59 different ECGs) | ✅ better |
| cellimg.py | pictures inside table cells (ECG strips) | assets.py `cell` + rendered inside the Obsidian table cell (predecessor book: 9/9 strips in the right row) | ✅ |
| tata_letak.py, dl_detect.py | DocLayout-YOLO local layout detector | figure_repair.detect_layout hook (used when the optional package is installed) | ✅ optional |

## Tables
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| tables.py | tables split over a page break | tables.py (module, tests) | 🟡 module ready, PDF wiring pending |
| tabel_lepas.py, tabel_kolom.py, rebuild_tb.py | tables not recognised / wrong columns / broken → rebuild from PDF | tables.py (module, tests) + table image attached | 🟡 module ready, PDF wiring pending |
| tim_tabel.py, visual.py | vision reads broken table from the original image | tables.review_table_with_ai (numbers must match) | 🟡 module ready, wiring pending |
| export.table_rows | colspan "← same" | tables.py helper | 🟡 module ready |

## Layout team
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| layout_rules.py, audit_layout.py, layout_check.py, cek_teks.py, vault_audit.py | ID'd layout rules, vault audit | layout_team.py LAY001–LAY010, runs on every export, `00 - Layout report.md` | ✅ |
| tim_layout.py | AI structure fix with word-multiset guard | layout_team.ai_fix + `roles.layout` | ✅ |
| layout_visual.py, audit_visual.py | render note, vision model reads it | layout_visual.py (pymupdf Story render, sampled sections, cached vision review, report `00 - Visual check.md`), opt-in `export.visual_check` | ✅ |

## OCR
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| ocr_scan.py, ocr_epub.py | MinerU scan OCR | ocr.py (local Ollama vision, loopback only) | ✅ different engine |
| ocr_clean.py | hallucination filter | ocr_quality.clean_ocr (loops, chatter, symbol runs; every removed line reported) wired into ocr.apply_ocr + ocr.py junk detection | ✅ |
| ocr_verify.py, ocr_patch.py | cross-check with 2nd engine, patch lost numbers | ocr_quality.cross_check (optional RapidOCR) + patch_numbers (applies only when 2nd engine and a 3rd read agree, otherwise human review) | 🟡 module + tests; not yet called automatically (needs an optional 2nd OCR engine) |
| ocr_figtext.py | text inside figures ("Text in picture" box) | ocr_quality.figure_text + render_figure_text | 🟡 module + tests; not yet called automatically |

## Orchestration (replaced)
| Legacy | TAB | Status |
|---|---|---|
| workflow.py, pipeline.py (root), agent_budget.py, context_guard.py | ledger.py (SQLite WAL, leases, resume), dashboard | ✅ |
| doctor.py | `tab doctor` + hardware detection | ✅ |
| auto_sol.py, consultation.py | judge with explicit settings; no consent-free paid escalation | ⛔ security (G2 audit: consent-free paid escalation) |

## Separate "Catatan IPD" mode (not book translation)
| Legacy | Purpose | Status |
|---|---|---|
| catatan_codex.py, catatan_qc.py, ipd_registry.py, sources.py, gambar.py, render_page.py, fetch_guideline.py | write disease notes from several local sources + guidelines | ⛔ out of scope — user decided 2026-12-14: not ported |
| web.py | web bridge for sandboxed agents | ⛔ security (SSRF, G2 audit) |
