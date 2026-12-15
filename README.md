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
  <img alt="Release 0.1.4" src="https://img.shields.io/badge/release-0.1.4-blue.svg">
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
  <img src="docs/images/06-dashboard.png" alt="The local progress page" width="45%">
</p>

## How it works

```mermaid
flowchart TD
    S["Open tab setup --menu<br/>Choose language, models, OCR and output folder"] --> B["Put a copy of the book in the books folder"]
    B --> A["Run tab auto"]
    A --> P["Read the plan and confirm"]
    P --> Q{"Pages need OCR?"}
    Q -- Yes --> O["Read the scanned pages locally before creating a job"]
    Q -- No --> T["Translate and check each part"]
    O --> V{"All required pages readable?"}
    V -- Yes --> T
    V -- No --> W["Fix the local engine, models or page quality"] --> A
    T --> R{"All parts verified?"}
    R -- "Needs your decision" --> H["Run tab review"]
    H -- "After resolving the issue, run tab auto again" --> A
    R -- Yes --> E["Place pictures, export, and check the finished book"]
    E --> C{"Audit and coverage passed?"}
    C -- Yes --> F["Run tab open to see the result"]
    C -- "Findings reported" --> G["Read the audit or coverage report"]
```

The translator writes the new text and the reviewer checks it against the original. OCR reads text from
pictures of pages. Set it up before starting a scanned or mixed PDF. If you want the AI to propose a glossary or
writing style first, use the optional book brief. [Illustrated guide](docs/GETTING_STARTED.md)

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

1. Install an AI tool and sign in, or set up Ollama for local processing. [AI tool guide](docs/AI_TOOLS.md)
2. Download **Source code (zip)** from the [latest release](https://github.com/Halo1211/Translate-Any-Book/releases/latest)
   and unzip it. On Windows, double-click `install.bat`, then `Open-TAB.cmd`. On macOS or Linux, open a terminal
   in the folder and run `sh install.sh`. [Installation guide](docs/INSTALL.md)
3. Put a copy of your book in the `books` folder. On Windows, type these commands in the TAB window. On macOS
   or Linux, put `./` before each `tab`.

```text
tab setup --menu
tab auto "My Book.pdf"
tab open
```

Replace `My Book.pdf` with your file name. Run the last command after TAB reports that the checks passed.
Indonesian is the default target. English (`en`), Spanish (`es`), and Japanese (`ja`) are also available.
For scanned or mixed PDFs, install and enable local OCR before translating. [Scanned PDF setup](docs/INSTALL.md#optional-local-ocr-and-layout-tools)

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

Version **0.1.4** adds an interactive setup menu for models, language, OCR and output folders. Use `tab setup --menu` to make changes and `tab auto` to get started. Review important translations with
the appropriate subject expert.

## License

[MIT](LICENSE). Translate only books you have the right to use. TAB does not change who owns a book or its
translation.
