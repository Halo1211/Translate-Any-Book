# Getting started — step by step, with pictures

This guide is for people who have never used a terminal or an AI tool for something like this. Every picture
below is a real capture from a real run of Translate Any Book (TAB) on the small example book that ships with
it (`examples/synthetic/field_guide.pdf`, a made-up 3-page guide). Your screen will look the same, with your own
book and folders.

> **The easiest way:** you do not have to type any of this yourself. Open the AI assistant you already use
> (Claude Code, Codex, OpenCode, Hermes Agent, Gemini CLI, ...) in the TAB folder and paste one of the prompts
> in [Ask your AI](#ask-your-ai). It reads [`AI_RUNBOOK.md`](AI_RUNBOOK.md) and does each step with you,
> asking before anything leaves your computer.

---

## Step 1 — Install

| Your computer | What to do |
|---|---|
| Windows | Double-click `install.bat` (or run `install.ps1` in PowerShell). |
| macOS / Linux | Open a terminal in the TAB folder and run `sh install.sh`. |

The installer makes a private Python environment inside the TAB folder. It does not change the rest of your
computer.

## Step 2 — Check your computer: `tab doctor`

Open a terminal in the TAB folder and type:

```
tab doctor
```

![tab doctor shows the computer, the suggested speed setting and every AI tool it found](images/01-doctor.png)

What you see:

- **Hardware** and a **suggested speed setting** (only a suggestion).
- **AI tools found on this computer**: `[OK ]` means TAB found it. *verified* means TAB has been tested with that
  tool; *untested* tools may work but have not been checked yet.

You need at least one AI tool. If none is found, install one (for example Claude Code, Codex, OpenCode or
Ollama) and run `tab doctor` again.

## Step 3 — Choose your AI tools and language: `tab setup`

```
tab setup
```

The setup asks a few questions in plain words: which language to translate into (Indonesian is the default; any
language works), which AI translates, which AI checks, and how fast to work. Press **Enter** to accept the
recommended answer.

**Privacy first.** If you pick an online AI tool, TAB asks whether pieces of your book may be sent to that
company. If you do not say yes, nothing is saved and no book text is ever sent:

![Without your permission the setup refuses to send book text to online AI](images/02b-privacy-guard.png)

When you agree (or use only AI that runs on your own computer, such as Ollama), the settings are saved and TAB
tells you exactly what it will do:

![tab setup summary: language, translator, checker, privacy choice and next steps](images/02-setup.png)

> **Tip:** use a **different** AI company for the checker than for the translator. A second opinion from a
> different AI catches more mistakes.

## Step 4 — Look before you start: `tab plan`

```
tab plan "C:\Books\my-book.pdf"
```

![tab plan: chapters, pieces, estimated AI calls; no AI is used](images/03-plan.png)

`tab plan` reads the book and estimates the work. **It does not use any AI and costs nothing.** Notice the line
starting with `!`: TAB found a stamp printed on every page ("Downloaded from ...") and removed it so it is not
translated. Every removed line is listed like this, so nothing disappears silently.

## Step 5 — A small real test first

Translate only a few pieces (or one chapter) to see the quality and the real cost before doing the whole book:

```
tab start "C:\Books\my-book.pdf" --limit 3
tab start "C:\Books\my-book.pdf" --chapters 2
```

Then check the progress:

```
tab status
```

![tab status: pieces verified, AI calls, tokens and cost](images/05-status.png)

*verified* means the piece passed the automatic checks (numbers, units, "do not", "at least" ...) **and** the AI
checker(s). When the test looks good, run `tab start "C:\Books\my-book.pdf"` for the whole book. You can stop at
any time; running the same command again continues where it stopped.

## Step 6 — Watch it work: `tab dashboard`

```
tab dashboard --web
```

![The local web dashboard: progress bar, usage, recent tasks and events](images/06-dashboard.png)

It prints an address such as `http://127.0.0.1:8765/`; open it in your browser. The dashboard runs **only on your
own computer** (`127.0.0.1`); nobody else can see it. It shows progress, which AI did which task, and lets you pause.

## Step 7 — If TAB asks for your decision: `tab review`

When a piece still has a problem after the repair rounds, TAB stops that piece and asks you instead of guessing.

```
tab review
```

You will see the original sentence, the translation and what is wrong. Then either:

- `tab retry <job>` — let the AI try to repair it again (the job name is shown by `tab status`), or
- `tab approve <job> <piece>` — accept it yourself after checking it.

Your AI assistant can explain each finding in simple words, but it should never approve for you.

## Step 8 — Get your book: `tab export`

```
tab export --format obsidian,docx,pdf --split chapter
```

![tab export: which files were written, figures placed, layout check result](images/08-export.png)

Choose any of: `obsidian` (notes vault), `markdown`, `docx` (Word), `pdf`, `epub` (e-reader), `html`, `txt`.
`--split chapter` makes one file per chapter; add `--bilingual` to show the original under every paragraph. You
can also set your favourites once: `tab config set export.formats "[obsidian, docx, pdf]"`.

This is a real page of the exported PDF. The figure sits where it belongs, with its translated caption:

![A page of the exported PDF in Indonesian with the figure and its caption](images/10-result-pdf.png)

And the same chapter as a web page (HTML):

![The exported HTML chapter](images/11-result-html.png)

## Step 9 — Prove nothing was lost: `tab coverage`

```
tab coverage
```

![tab coverage: every source sentence found, every piece translated with the same numbers](images/07-coverage.png)

- **Extraction**: every sentence of the original file was read.
- **Translation**: every piece has a translation, and its numbers match the original.

## Changing settings later

Every setting has a short explanation in English or Indonesian:

```
tab config explain export.formats --language id
```

![tab config explain in Indonesian](images/09-config-explain.png)

Other useful commands: `tab config get <name>`, `tab config set <name> <value>`, `tab config show --changed`
(only what you changed), `tab config undo` (go back one change), `tab config preset free|cheap|quality|local|medical`.

---

## Ask your AI

Copy one of these into the AI assistant you already use, opened in the TAB folder:

> Please install Translate Any Book for me. Read `docs/AI_RUNBOOK.md` first, then run `tab doctor` and
> `tab setup` with me in simple language. Ask me before any online AI may receive text from my book.

> I want to translate this book into Indonesian: `C:\Books\my-book.pdf`. Read `docs/AI_RUNBOOK.md`, run
> `tab plan`, show me the estimate, then do a small test with `--limit 3` and show me the result before
> translating everything.

> My translation stopped and asks for a decision. Read `docs/AI_RUNBOOK.md`, run `tab status` and `tab review`,
> and explain each problem to me in simple words. Do not approve anything for me.

> Export my finished book as Word and PDF, one file per chapter, then run `tab coverage` and tell me the result.

## Good to know

- **Your book stays yours.** TAB keeps everything in its own folder and has no telemetry. Book text goes only to
  the AI tools you chose, and to online ones only after you agreed.
- **Free online models** may store what is sent to them. For private or copyrighted books prefer your own
  account or a model on your computer (`tab config preset local`).
- **Nothing is half-done in secret.** A book is exported as *reviewed* only when every piece passed; otherwise
  you must ask for a draft (`--allow-unverified`) and the unverified parts are clearly marked.
- These screenshots can be re-made from a real run with `python scripts/capture_guide_screens.py --settings
  <your settings.yaml>`.
