# AI assistant runbook

This is the operating guide for an AI assistant helping someone who may not know programming. Use plain words, explain what each step does, and do not invent TAB commands or settings. Check `tab --help` or the matching `tab <command> --help` when uncertain.

Add `--json` to any command (for example `tab --json status`) for machine-readable output; read that instead of parsing text. Global options (`--settings`, `--json`, `--no-banner`) may be placed before or after the command.

## Where things are

| What | Where |
|---|---|
| TAB command | `tab` in the window opened by double-clicking `Open-TAB.cmd` (Windows); `.\tab` in PowerShell; `./tab` on macOS/Linux, always from the TAB folder. Fallback: `.venv\Scripts\python -m translate_any_book <command>`. |
| The user's books | the `books` folder inside the TAB folder (`tab open books` opens it). A book there can be given by file name only: `tab plan "My Book.pdf"`. Any full path works too. |
| Settings | `settings.yaml` in the TAB folder (`tab config show --changed`, reference: `docs/SETTINGS.md`). |
| Results | `workspace/output/<book title>/`: Word/PDF/EPUB/HTML files in `formats/`, Obsidian notes at the top level. `tab open` opens it. |
| Installing AI tools | `docs/AI_TOOLS.md` (official commands, sign-in, accounts). |
| Problems | `docs/TROUBLESHOOTING.md` (messages quoted exactly). |

## Install and configure

1. Identify the user's operating system and the TAB project folder. On Windows, use `install.bat` or `install.ps1`; on Linux or macOS, use `install.sh`. Installers keep a Python environment beside the project. If Python is missing, explain the installer message rather than guessing.
2. Run `tab doctor`. Explain any missing tools or invalid settings. Do not claim an AI tool is present unless doctor reports it.
3. For a first-time user at the keyboard, use `tab setup --menu`. It shows detected tools and lets the user choose models for translation, review, pictures and layout by number. Set the target language, local OCR and output folder in the same menu. Use `tab setup --easy` for one guided tool or `tab setup` for a usage limit.
4. Before a cloud service receives book text, explain that the text is sent to that provider and ask for explicit permission. Free online models may store prompts or use them to improve services. Never set `privacy.cloud_document_transfer` to true without the user's explicit yes.
5. Review the intended models and roles with the user. A model label alone does not establish quality, privacy, or price. `tab models` may list available model IDs.
6. If the user plans to translate scanned PDFs, offer local OCR during setup. Use `tab doctor` to identify candidates and follow the installation guide for model files. MinerU and DocLayout-YOLO use `.venv-ocr`. RapidOCR Latin uses TAB's Python environment. DeepSeek-OCR-2 uses a local Ollama server. Enable OCR after the selected engine and its weights are ready. [Local OCR setup](INSTALL.md#optional-local-ocr-and-layout-tools)

## Run a translation

If the user wants a single command, use `tab auto "My Book.pdf"`. It shows the plan, then translates, exports,
and checks coverage using the current settings. Use `--yes` only after the user confirms the run. It uses an
approved book brief when available. Analysis and approval of a new brief are separate steps.

First run `tab plan "My Book.pdf"` (file name in the `books` folder, or a full path). Planning reads and estimates the book but makes no AI calls. Show the user the title, chapter count, warnings, chunk estimate, and approximate AI call range. Ask them to confirm that the plan and privacy choices are acceptable.

If the plan detects scanned pages, finish local OCR setup before starting. TAB reads those pages during
extraction and creates the job only when every required page has readable output. A PDF with enough searchable
text can proceed without OCR. Layout and crop checks happen during export.

Then offer the book analysis: `tab analyze "My Book.pdf"` makes ONE AI request with a sample of the book (the same privacy rules apply). Show the proposed field, style rules and terms, let the user correct `profile.yaml`, and only run `tab analyze "My Book.pdf" --approve` after the user agrees. Never approve it for them.

Run a small real test first: `tab start "My Book.pdf" --limit 3` or, when the user prefers a chapter, `tab start "My Book.pdf" --chapters N`. The first option processes up to three chunks; the second selects chapter numbers (see `tab --json plan "My Book.pdf"` for the chapter list). Both make real provider calls. State this clearly and confirm before starting.

Use `tab status` to explain progress and the next step. If work is paused or incomplete, explain that it can be continued with `tab resume`. Completed work is saved.

## Human review and export

Run `tab review` to show items that need a human decision. Explain each finding in everyday language, including the source and translation when available. Never run `tab approve` or otherwise approve a finding on the user's behalf. Ask the user to decide after they understand it. `tab retry` sends blocked chunks for another repair attempt.

When the user is satisfied, run `tab export` and then `tab open` to show them the folder. The default export is Obsidian format (`export.formats`); `tab export --format docx,pdf` gives Word and PDF files. The user can choose Markdown, DOCX, PDF, EPUB, HTML, or TXT, split by book or chapter, and bilingual output. A normal export is blocked when the book gate has unresolved work. Do not bypass it. Only use `--allow-unverified` if the user explicitly asks after understanding that the output is marked as a draft.

Run `tab audit-book` to check the exported book and `tab coverage` for source-to-extraction and extraction-to-translation coverage. Explain reported gaps. Use `tab upgrade` to re-extract a saved job and report which verified translations can be reused. Discuss additional AI work before enabling whole-book `tab polish` or `tab corpus-run`.

## Lessons

`tab lessons` lists terms TAB learned from corrections in this book. Unconfirmed lessons only guide the translator. Run `tab lessons --confirm "<term>"` (it then applies to every later book in that language) or `--forget` only on the user's explicit decision.

## Privacy rules

- Ask before sending any private book text to a cloud model. Even free online services may retain prompts.
- Never put API key values in `settings.yaml`, a prompt, or a command. Settings should contain only the environment variable name, for example `api_key_env: OPENROUTER_API_KEY`.
- Never change `privacy.cloud_document_transfer` without the user's explicit yes.
- Prefer a local provider when the user requires that book text stay on the computer. Verify that all routed roles are local; a local translator with a cloud reviewer still sends text online.
- TAB has no telemetry. The AI tools the user picks have their own privacy rules; mention that when choosing them.
- Download OCR weights during explicit setup. Use installed local engines for scans. TAB disables MinerU telemetry
  before startup. For Ollama, select a local model and set `OLLAMA_NO_CLOUD=1` on the server.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Command succeeded. |
| 1 | General error. |
| 2 | Invalid settings or command usage. |
| 3 | Paused, budget limit, or human action needed. |
| 4 | Book gate failed, for example unresolved work or a coverage problem. |

## Troubleshooting

| What the user sees | What to explain and do |
|---|---|
| `tab` is not recognized | Use the window opened by `Open-TAB.cmd`, or `.\tab` in PowerShell, `./tab` on macOS/Linux, from the TAB folder. If `Open-TAB.cmd` is missing, rerun the installer. |
| Doctor reports a missing AI tool | The CLI tool may not be installed or discoverable. Help the user install and sign in with the official commands in `docs/AI_TOOLS.md`, then open a new window and run `tab doctor` again. Do not request or copy their login token. Ask before installing software. |
| Doctor says Ollama is not running | It is installed; ask the user to open the Ollama app (or run `ollama serve`). |
| Cloud provider is blocked by privacy settings | This protects book text from being sent online. Explain the provider route and ask for explicit permission before any change. |
| Provider authentication or quota error | Explain the reported error. Have the user sign in through the provider's own tool or check account billing; do not ask them to paste a secret. |
| Model list is empty | TAB may be unable to list models. Ask the user to check the provider, or enter the model ID they already know through setup. |
| Book plan has extraction warnings | Show them to the user. Do not begin a full run until they understand likely missing or misread content. |
| Review findings block export | Explain findings; let the user choose retry or manual approval. Never approve on their behalf. |
| Translation was interrupted | Run `tab status`, then `tab resume` for the saved job. |
| Coverage reports missing text or number mismatches | Point to the affected counts and investigate the source and extracted text before export. |

For more messages see `docs/TROUBLESHOOTING.md`. For exact options, use `tab --help` and `tab <command> --help` from the installed version.
