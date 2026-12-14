# Feature parity with the predecessor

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
| cmd_polish (language editor) | sample or full-book language polish | `tab polish` and `tab polish --all`, both with check and semantic review guards | ✅ |
| merge.py (`gabung`) | several books on one subject → one | merge.py + `tab merge` | ✅ |
| coverage.py | every source sentence present in notes | enrich.coverage_report + `tab coverage`: source→extraction (same language) and extraction→translation (presence + numbers) | ✅ better (legacy-style cross-language matching was a bug, fixed) |
| summary.py | summary box per long section | Opt-in `export.summary` through `tab export`, with provenance and checked numbers | ✅ |
| export.emphasize | ==highlight== doses/frequencies, **bold** warnings | enrich.emphasize, units + warning words per language pack, `export.highlight` | ✅ |

## PDF text repair
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| continuation.py, cmd_sambung | rejoin sentences cut by columns/pages | Deterministic PDF repair and opt-in two-reviewer decisions in `tab start` and `tab upgrade` | 🟡 Existing translations are reused on exact source matches |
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
| cellimg.py | pictures inside table cells | assets.py `cell` and Obsidian cell rendering, covered by synthetic EPUB tests | ✅ |
| tata_letak.py, dl_detect.py | DocLayout-YOLO local layout detector | figure_repair.detect_layout hook (used when the optional package is installed) | ✅ optional |

## Tables
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| tables.py | tables split over a page break | PDF preparation joins consecutive tables with continuity evidence | ✅ |
| tabel_lepas.py, tabel_kolom.py, rebuild_tb.py | rebuild tables from PDF | PDF preparation checks explicit spacing and source words, and rebuilds suspect grids | 🟡 Tables without enough geometric evidence remain prose |
| tim_tabel.py, visual.py | vision reads a broken table using the original image | Export uses the configured vision role for suspect grids and verifies source text and numbers | ✅ optional |
| export.table_rows | colspan markers | Export renders colspan markers when `export.render_colspan` is enabled | ✅ |

## Layout team
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| layout_rules.py, audit_layout.py, layout_check.py, cek_teks.py, vault_audit.py | ID'd layout rules, vault audit | layout_team.py LAY001–LAY010, runs on every export, `00 - Layout report.md` | ✅ |
| tim_layout.py | AI structure fix with word-multiset guard | layout_team.ai_fix + `roles.layout` | ✅ |
| layout_visual.py, audit_visual.py | render note, vision model reads it | layout_visual.py (pymupdf Story render, sampled sections, cached vision review, report `00 - Visual check.md`), opt-in `export.visual_check` | ✅ |

## OCR
| Legacy | Purpose | TAB | Status |
|---|---|---|---|
| ocr_scan.py, ocr_epub.py | scan OCR | PDF OCR routes to MinerU, local Ollama vision, or RapidOCR | 🟡 Local PDF OCR is verified. EPUB is extracted from its text and assets. |
| ocr_clean.py | hallucination filter | ocr_quality.clean_ocr (loops, chatter, symbol runs; every removed line reported) wired into ocr.apply_ocr + ocr.py junk detection | ✅ |
| ocr_verify.py, ocr_patch.py | second OCR read and checked numeric corrections | PDF OCR cross-checks with RapidOCR when available. A correction requires a corroborating third read. | ✅ optional |
| ocr_figtext.py | text inside figures | Export uses local OCR and renders a callout when `extraction.ocr.figure_text` is enabled | ✅ optional |

## Book commands

| Command | Verified behavior |
|---|---|
| `tab audit-book` | Checks the exported notes, source inventory, and coverage. A synthetic export test matches a placed raster crop to its source PDF region. |
| `tab upgrade` | Carries exact verified translations forward, including reviewed continuations and lists with established item boundaries. Ambiguous text is retained for review. |
| `tab corpus-run` | Runs eligible books with bounded parallelism, then audits and exports them. Optional merge runs on groups that passed. |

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
