<p align="center">
  <img src="docs/images/logo.png" alt="Translate Any Book logo" width="150">
</p>

<h1 align="center">Translate Any Book</h1>

<p align="center">
  <b>Translate whole books with the AI you already have, and have every page checked.</b><br>
  Any book · any language · Claude Code, Codex, OpenCode, Hermes Agent, Ollama and more
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue.svg">
  <img alt="Windows, macOS, Linux" src="https://img.shields.io/badge/platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg">
  <img alt="Status: alpha" src="https://img.shields.io/badge/status-alpha-orange.svg">
</p>

<p align="center">
  <a href="docs/GETTING_STARTED.md"><b>Getting started (illustrated)</b></a> ·
  <a href="docs/AI_TOOLS.md">Install an AI tool</a> ·
  <a href="docs/TROUBLESHOOTING.md">Troubleshooting</a> ·
  <a href="docs/README.md">All documentation</a> ·
  <a href="docs/id/MULAI.md">Panduan Bahasa Indonesia</a>
</p>

---

Translate Any Book (**TAB**) turns a PDF, EPUB, Word, HTML, Markdown or text file into a translated book in the
language you choose (Indonesian by default). It does not need an AI of its own: it uses the AI tool you are already
signed in to, translates the book piece by piece, has **every piece checked by a second AI**, repairs what is
wrong, and writes the result as Word, PDF, EPUB, HTML, Obsidian notes, Markdown or plain text.

<p align="center">
  <img src="docs/images/10-result-pdf.png" alt="A page of a translated PDF with a picture and its translated caption" width="45%">
  &nbsp;
  <img src="docs/images/06-dashboard.png" alt="The local progress page" width="45%">
</p>

## How it works

```mermaid
flowchart TD
    A["📖 <b>Your book</b><br/>PDF · EPUB · Word<br/>HTML · Markdown · TXT"]:::io
    B["🧹 <b>Read &amp; tidy</b><br/>columns · boxes · joined tables<br/>pictures and captions"]:::step
    O["🔎 <b>Read scanned pages locally</b><br/>MinerU · DeepSeek-OCR-2 · RapidOCR"]:::step
    L["🧭 <b>Lead AI studies the book</b><br/>terms · style · names<br/>you approve it"]:::human
    C["✂️ <b>Split</b><br/>into small pieces"]:::step
    D["🤖 <b>Translate</b><br/>with your AI tool"]:::ai
    M["🧠 <b>Lessons</b><br/>corrected terms are<br/>remembered"]:::ai
    E{"🔍 <b>Check</b><br/>rules + AI checkers"}:::check
    F["🛠️ <b>Repair</b><br/>only what is wrong"]:::ai
    G["🙋 <b>You decide</b><br/>tab review"]:::human
    H["✅ <b>Verified</b>"]:::ok
    I["📦 <b>Export</b><br/>Word · PDF · EPUB<br/>HTML · Obsidian"]:::io
    J["📊 <b>Book audit and coverage</b><br/>text · numbers · figures · boxes"]:::check
    U["♻️ Upgrade extraction<br/>reuse verified translations"]:::step
    P["✍️ Optional language polish"]:::ai
    R["📚 Corpus run<br/>translate and audit multiple books"]:::step

    A --> B --> L --> C --> D --> E
    B -. "scan, after start approval" .-> O --> C
    E -- "OK" --> H
    E -- "problem" --> F --> E
    F -. "learns" .-> M -. "next pieces" .-> D
    E -- "still unsure<br/>after 2 repairs" --> G --> H
    H --> I --> J
    H -.-> P --> I
    R --> B
    U --> B

    classDef io fill:#1f6feb,stroke:#0b3d91,color:#fff
    classDef step fill:#6e7781,stroke:#424a53,color:#fff
    classDef ai fill:#8250df,stroke:#512a97,color:#fff
    classDef check fill:#bf8700,stroke:#7d4e00,color:#fff
    classDef human fill:#cf222e,stroke:#82071e,color:#fff
    classDef ok fill:#1a7f37,stroke:#0f5323,color:#fff
```

1. **Read and tidy.** TAB reads the book on your computer and repairs the layout: two-column pages, sentences
   broken across pages, lists, tables (also tables continued on the next page) and pictures. Lines printed on
   every page ("Downloaded from…") are removed.
2. **Study the book.** The lead AI reads a sample and proposes a brief for *this* book: its field, style rules,
   important terms and names to keep. You read it, change it if needed, and approve it (`tab analyze`).
3. **Translate.** The book is cut into small pieces (never inside a paragraph) and each one goes to the AI tool
   you chose, with the book brief.
4. **Check.** Every piece is checked by fixed rules (same numbers and units, no lost "do not", "at least", links)
   **and** by one or two AI checkers, ideally from another company. If they disagree, a judge AI decides.
5. **Repair and learn.** Only the wrong parts are sent back to be fixed, then checked again. A corrected term is
   remembered for the rest of the book (and, once you confirm it, for later books). If a problem is still there
   after two repairs, TAB stops that piece and asks **you**, instead of guessing.
6. **Export and audit.** The verified book is written in the formats you want. Layout tidying must preserve every
   word. `tab audit-book` checks the saved notes, crops, and source inventory. `tab coverage` compares the original
   with extraction and verified translation and reports gaps.

For scans, enable local OCR in [the installation guide](docs/INSTALL.md). Use `tab upgrade` when extraction improves,
`tab polish` for optional language editing, and `tab corpus-run` to translate, audit, and optionally merge a folder
of books.

Everything is saved as it happens: you can stop at any moment and continue later with `tab resume`.
The detailed diagrams (checking, recovery, pictures, AI routing) are in [docs/architecture](docs/architecture/END_TO_END_FLOWCHART.md).

## Why TAB

- **Checked, not just translated.** Every piece passes automatic checks (numbers, units, "do not", "at least / at
  most") and one or two independent AI reviewers. Problems are repaired and checked again; anything still unclear
  is shown to you instead of being guessed.
- **Coverage reports.** `tab coverage` reports missing source text, untranslated blocks, and number differences.
- **The book keeps its shape.** Two-column pages, broken sentences, lists, boxes, tables and pictures are repaired;
  pictures stay next to their text with translated captions; stamps printed on every page are removed.
- **Your AI, your choice.** Claude Code, Codex, OpenCode, Hermes Agent, Ollama (fully on your computer), or any
  OpenAI-compatible, Anthropic or Gemini API.
- **Private by default.** No telemetry. Book text goes only to the AI tools you choose, and to online ones only
  after you explicitly allow it. API keys are never stored by TAB.
- **Personal for every book, and it learns.** A lead AI studies each book first (you approve its brief), and
  terms corrected by the checkers are remembered so the same mistake does not come back.
- **Made for long books.** Work is saved continuously: stop at any time and continue later, even after a crash.
- **Made for everyone.** A guided setup, plain-language messages, and an illustrated guide that starts from zero.

## Quick start

1. **Install an AI tool** and sign in once, for example Codex (ChatGPT Plus) or Claude Code (Claude Pro):
   [AI_TOOLS.md](docs/AI_TOOLS.md).
2. **Install TAB:** download this repository (**Code → Download ZIP**), unpack it and double-click
   **`install.bat`** (🍎🐧 `sh install.sh`). Details: [INSTALL.md](docs/INSTALL.md).
3. **Open the TAB window** (double-click **`Open-TAB.cmd`**; 🍎🐧 use `./tab`) and type:

```
tab setup                          # choose your AI and the language
tab plan "My Book.pdf"             # free estimate, no AI used (put the book in the books folder)
tab analyze "My Book.pdf"          # the lead AI studies the book; read it, then: --approve
tab start "My Book.pdf" --limit 3  # small real test
tab start "My Book.pdf"            # the whole book (stop and continue any time with: tab resume)
tab export --format docx,pdf       # write the result
tab open                           # open the folder with your translated book
```

New to all of this? Follow the **[illustrated guide](docs/GETTING_STARTED.md)**: it explains every step from
installing an AI tool to opening your translated book, with real pictures.

**Or let your AI do it:** open your AI assistant in the TAB folder and say *"Read docs/AI_RUNBOOK.md and help me
translate my book with Translate Any Book. Ask me before sending any of its text online."*

## Supported AI tools

| Tool | How TAB uses it | Status |
|---|---|---|
| Claude Code | your Claude subscription | ✅ tested |
| OpenAI Codex CLI | your ChatGPT subscription | ✅ tested |
| OpenCode | free and paid models | ✅ tested |
| Hermes Agent (Nous Research) | your own provider keys | ✅ tested |
| Ollama | models on your own computer (nothing leaves it) | ✅ tested |
| Gemini CLI, Qwen Code, Aider, Goose, Crush, Cursor Agent CLI, GitHub Copilot CLI | their own accounts | adapters included, not tested yet |
| OpenAI-compatible APIs (OpenAI, OpenRouter, DeepSeek, Mistral, Groq, Together, Fireworks, xAI, LM Studio, vLLM, llama.cpp…), Anthropic API, Gemini API | API key in an environment variable | experimental |

Different tools can have different jobs: for example Codex translates, Claude Code checks, and a third model
decides disagreements. See [MODEL_ROUTING.md](docs/MODEL_ROUTING.md).

## Input and output

| Reads | Writes |
|---|---|
| PDF (incl. two-column layouts), EPUB, DOCX, HTML, Markdown, TXT; scanned pages with an optional local vision model | Word (DOCX), PDF, EPUB, HTML, Obsidian vault, Markdown, TXT; one file or one per chapter; optionally bilingual |

## Documentation

| | |
|---|---|
| [Getting started](docs/GETTING_STARTED.md) | illustrated, step by step, for complete beginners |
| [Installing AI tools](docs/AI_TOOLS.md) | Codex, Claude Code, OpenCode, Hermes Agent, Ollama: install and sign in |
| [Installing TAB](docs/INSTALL.md) | requirements, installer options, updating, uninstalling |
| [Troubleshooting](docs/TROUBLESHOOTING.md) | every common message and what to do |
| [Settings reference](docs/SETTINGS.md) | all settings with explanations (generated from the program) |
| [Choosing models](docs/MODEL_ROUTING.md) | which AI does which job; presets |
| [AI runbook](docs/AI_RUNBOOK.md) | instructions for AI assistants that operate TAB for a user |
| [Security](SECURITY.md) · [Contributing](CONTRIBUTING.md) · [Changelog](CHANGELOG.md) | |

## Status

The first stable release is **0.1.0**. Its local smoke test covers three OCR engines, GPU layout detection, and
Indonesian translation of the synthetic example through export and coverage. Review important translations with
the appropriate subject expert.

## License

[MIT](LICENSE). Translate only books you have the right to use. TAB does not change who owns a book or its
translation.
