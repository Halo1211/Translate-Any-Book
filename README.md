# Translate Any Book (TAB)

TAB translates whole books with AI tools you already use. It can translate into Indonesian by default or another language you choose. It keeps the book, work records, and exports in your local workspace.

## Why TAB checks translations

Each passage can be checked by two independent AI reviewers, alongside automatic checks for numbers, negation, and units. Unresolved passages block a normal export. You can inspect findings, retry a passage, or explicitly export a marked draft. Work is saved as it goes so you can resume it later. The web dashboard listens only on your own computer. TAB has no telemetry: it never reports anything about you or your books to anyone. API keys belong in environment variables; settings store only the variable names.

## What TAB does with a book

| Step | What happens |
|---|---|
| Read | PDF, EPUB, DOCX, HTML, Markdown and TXT. Two-column pages are read in the right order, sentences cut by columns or page breaks are joined, lists, boxes and symbol fonts are repaired. Scanned pages can be read by a vision model on your own computer (Ollama). |
| Clean | Stamps printed on every page (for example "Downloaded from ...") are removed so they are not translated; every removed line is listed. |
| Translate | In small pieces, by the AI you choose. Terms you want to keep and a glossary are respected. |
| Check | Automatic checks for numbers, units, negation ("do not") and limits ("at least", "no more than") on every piece, plus one or two independent AI reviewers. Problems are repaired and checked again. |
| Figures and tables | Pictures and tables are cut out of the book and placed next to the text they belong to, with their translated captions; pictures that sit inside table cells stay in their row. A crop team removes duplicates and junk and fixes cut-off crops (optionally with a vision AI). |
| Layout | A layout team checks every note for broken lists, empty or doubled headings and similar problems and fixes what is safe without changing a single word. |
| Prove | `tab coverage` proves that every sentence of the original was read and every piece was translated with the same numbers. |
| Export | Obsidian, Markdown, Word, PDF, EPUB, HTML or TXT; one file or one per chapter; optionally bilingual. Several translated books on one subject can be merged with `tab merge`. |

## AI tools

Status is taken from TAB's provider profiles. “Verified” means the adapter is marked verified in the code; “untested” means it has not been verified there.

| Tool or provider | Kind | Status |
|---|---|---|
| Claude Code | CLI | Verified |
| OpenAI Codex CLI | CLI | Verified |
| OpenCode | CLI | Verified |
| Hermes Agent | CLI | Verified |
| Gemini CLI | CLI | Untested |
| Qwen Code | CLI | Untested |
| Aider | CLI | Untested |
| Goose | CLI | Untested |
| Crush | CLI | Untested |
| Cursor Agent CLI | CLI | Untested |
| GitHub Copilot CLI | CLI | Untested |
| Ollama | Local HTTP | Verified |
| OpenAI-compatible services (including OpenAI, OpenRouter, LM Studio, vLLM, llama.cpp, LocalAI, DeepSeek, Mistral, Groq, Together, Fireworks, xAI, and OpenCode Go) | HTTP | Experimental |
| Anthropic API | HTTP | Experimental |
| Google Gemini API | HTTP | Experimental |

Some listed services are online services. Review privacy and billing before sending a book to them.

## Output formats

TAB can export Obsidian notes, Markdown, DOCX, PDF, EPUB, HTML, and TXT. Choose one file for a book or separate files per chapter. Bilingual export places the original under each translated block.

## Install

Use the installer for your computer: `install.ps1` on Windows PowerShell, `install.bat` to start the Windows installer by double-clicking, or `install.sh` on Linux and macOS. The installers create a private Python environment in the project folder.

## Quick start

1. Install TAB with the matching installer above.
2. Open a terminal in the TAB folder and run `tab doctor` to check the setup.
3. Run `tab setup` and choose the tools, models, and target language with care.
4. Run `tab plan "path/to/your-book.pdf"` to inspect the book and estimate work. Planning does not call AI.
5. Try a small real run with `tab start "path/to/your-book.pdf" --limit 3` (or one chapter: `--chapters 2`), then check `tab status` and `tab review`.
6. Write the result in the formats you want, for example `tab export --format obsidian,docx,pdf --split chapter`, and run `tab coverage` to confirm nothing was lost.

On Windows, use `tab` in the project folder as shown by the installer; on Linux or macOS, use `./tab` from that folder if it is not on your PATH. For the illustrated guide, see [Getting Started](docs/GETTING_STARTED.md).

## Ask your AI to do it

Copy a prompt below into the AI assistant you use. Keep your book private unless you understand where its text will be sent.

> Help me install Translate Any Book on this computer. Read `docs/AI_RUNBOOK.md` first, then guide me through `tab doctor` and `tab setup` in plain language. Ask before allowing any online model to receive my book.

> Help me translate this book into [language]. Read `docs/AI_RUNBOOK.md`, inspect the book, run `tab plan`, and show me the estimate. Ask before starting the small test or sending book text to an online provider.

> Help me understand the findings for my TAB job. Read `docs/AI_RUNBOOK.md`, run `tab status` and `tab review`, explain each finding simply, and ask me what to do. Do not approve findings for me.

## License

MIT — see [LICENSE](LICENSE).
