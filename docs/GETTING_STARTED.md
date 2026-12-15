# Getting started: translate your first book

This guide assumes you have **never used a terminal or an AI tool before**. Follow the steps in order. Each step
says exactly what to click or type, and shows a real picture of what you should see.

> **Prefer to let an AI do it?** If you already use an AI assistant (Claude Code, Codex, OpenCode, Hermes Agent…),
> you can skip most of this: open it in the TAB folder and paste one of the prompts in
> [Let your AI do it for you](#let-your-ai-do-it-for-you).

Installation takes a few minutes on many computers. Translating can take longer, depending on the book and the AI tool.

The pictures were made on Windows. Notes for **macOS** and **Linux** are marked 🍎🐧.

## Your first book in one run

1. Follow Steps 1–6 to install the app, pick an AI tool, and put a copy of the book in the `books` folder.
   You can follow the installer even if you have never written Python.
2. Run `tab plan "My Book.pdf"` using your file's name. If some or all pages are reported as scanned, set up
   local OCR to read text from those pictures. [Scanned PDF setup](INSTALL.md#optional-local-ocr-and-layout-tools)
3. Run `tab auto "My Book.pdf"` and confirm. On macOS and Linux, use `./tab` from the TAB folder.
   TAB reads required scanned pages before starting the job. If OCR stops, fix the issue shown and run the same command again.
4. When the checks pass, enter `tab open` to find your translation. If TAB asks for a decision, run
   `tab review`. After resolving the findings, run the same automatic command again to reuse progress.

Steps 7–11 show the individual commands for readers who want more control. The optional book brief in Step 7
is where you can approve preferred words and style before translating.

---

## Contents

1. [What you need](#what-you-need)
2. [Two things to know first](#two-things-to-know-first)
3. [Step 1 — Install an AI tool](#step-1--install-an-ai-tool)
4. [Step 2 — Install Translate Any Book](#step-2--install-translate-any-book)
5. [Step 3 — Open the TAB window](#step-3--open-the-tab-window)
6. [Step 4 — Check your computer](#step-4--check-your-computer)
7. [Step 5 — Choose your AI and language](#step-5--choose-your-ai-and-language)
8. [Step 6 — Put your book in the books folder](#step-6--put-your-book-in-the-books-folder)
9. [Step 7 — Let the lead AI study your book](#step-7--let-the-lead-ai-study-your-book)
10. [Step 8 — A small test first](#step-8--a-small-test-first)
11. [Step 9 — Translate the whole book](#step-9--translate-the-whole-book)
12. [Step 10 — Get your translated book](#step-10--get-your-translated-book)
13. [Step 11 — Check that nothing is missing](#step-11--check-that-nothing-is-missing)
14. [If TAB asks for your decision](#if-tab-asks-for-your-decision)
15. [TAB learns from its corrections](#tab-learns-from-its-corrections)
16. [Let your AI do it for you](#let-your-ai-do-it-for-you)
17. [Words used in this guide](#words-used-in-this-guide)

---

## What you need

| | |
|---|---|
| A computer | Windows 10 or 11, macOS, or Linux |
| An internet connection | to install, and while translating with an online AI |
| An AI account | for example a **ChatGPT Plus** or **Claude Pro** subscription. No subscription? See the free options in [AI_TOOLS.md](AI_TOOLS.md). |
| Your book | a file: **PDF, EPUB, DOCX (Word), HTML, Markdown or TXT** |

Translating a book uses your AI account's usage just as chatting with it would. TAB shows an estimate **before**
anything is sent, and you can set a limit.

## Two things to know first

**1. The terminal.** A terminal is a window where you type commands instead of clicking. You will only need to
*copy and paste* commands from this guide.

| To open it on… | Do this |
|---|---|
| Windows | Press the **Windows key**, type `PowerShell`, press **Enter**. |
| 🍎 macOS | Press **Cmd + Space**, type `Terminal`, press **Enter**. |
| 🐧 Linux | Press **Ctrl + Alt + T**. |

**2. Copy and paste.** Select a command in this guide and copy it (**Ctrl + C**, 🍎 **Cmd + C**). In the
terminal, paste it with **Ctrl + V** (or right-click; 🍎 **Cmd + V**), then press **Enter**. Wait until the
terminal is ready again (the line with `>` or `$` comes back) before typing the next command.

---

## Step 1 — Install an AI tool

TAB uses an AI tool that you install and sign in to **once**. Pick the row that matches the account you already
have, open the terminal, paste the command and press **Enter**:

| You have… | Install | Then sign in by typing |
|---|---|---|
| ChatGPT Plus / Pro / Business | **Codex** — Windows: `powershell -ExecutionPolicy ByPass -c "irm https://chatgpt.com/codex/install.ps1 \| iex"` · 🍎🐧 `curl -fsSL https://chatgpt.com/codex/install.sh \| sh` | `codex` → choose **Sign in with ChatGPT** |
| Claude Pro / Max / Team | **Claude Code** — Windows: `irm https://claude.ai/install.ps1 \| iex` · 🍎🐧 `curl -fsSL https://claude.ai/install.sh \| bash` | `claude` → follow the browser |
| no subscription | **OpenCode** (free models) or **Ollama** (runs on your computer) | see [AI_TOOLS.md](AI_TOOLS.md) |

A browser window opens to sign in. When you are signed in, close the AI tool by typing `/exit` (or pressing
**Ctrl + C**). You never need to open it again: TAB uses it in the background.

**Check:** close the terminal, open a **new** one, and type the tool's name with `--version`, for example
`codex --version`. A version number means it worked:

![Each AI tool answers with its version number](images/00-tool-versions.png)

> All tools, other systems and every option: [AI_TOOLS.md](AI_TOOLS.md). Tip: a second AI tool from a different
> company makes the checking stronger, but one is enough to start.

## Step 2 — Install Translate Any Book

**2a. Python.** Python is what runs TAB. You only need to install it once. Type `py --version` on Windows or
`python3 --version` on macOS or Linux. If the command fails or shows an older version than 3.10, install Python
3.10 or newer. On Windows, tick **Add python.exe to PATH** if offered. [Download Python](https://www.python.org/downloads/)

**2b. Download TAB.** Open the [latest release](https://github.com/Halo1211/Translate-Any-Book/releases/latest)
and download **Source code (zip)**. In **Downloads**, right-click the ZIP and choose **Extract All…** Move the extracted
folder somewhere easy to find, for example `C:\Books\Translate-Any-Book` (🍎 your *Documents* folder).

**2c. Run the installer.** Open the extracted folder and **double-click `install.bat`**. If Windows shows a blue
"Windows protected your PC" box, click **More info → Run anyway**. A window opens and installs TAB. It takes one
or two minutes and looks like this:

![The installer finds Python, installs TAB and checks the computer](images/00-install.png)

🍎🐧 Open a terminal in the folder (🍎 right-click the folder → *New Terminal at Folder*) and type `sh install.sh`.

Everything stays **inside this folder**. Nothing else on your computer is changed. Details and uninstalling:
[INSTALL.md](INSTALL.md).

## Step 3 — Open the TAB window

In the TAB folder, **double-click `Open-TAB.cmd`**. A window opens that is ready for TAB commands:

![The TAB window is ready for commands](images/00-open-tab.png)

From now on, **type every `tab …` command of this guide in this window**. Close it whenever you like; double-click
`Open-TAB.cmd` again next time.

🍎🐧 Open a terminal in the TAB folder and type `./tab` instead of `tab` (for example `./tab doctor`).
In Windows PowerShell, type `.\tab` instead of `tab`.

## Step 4 — Check your computer

Type:

```
tab doctor
```

![tab doctor shows the computer and which AI tools were found](images/01-doctor.png)

Look at the list **AI tools on this computer**. The tool you installed in step 1 should say **found**. If it
says *not found*, close the window, sign in to the tool again (step 1) and open the TAB window again.

## Step 5 — Choose your AI and language

If setup opened at the end of installation, you can finish it there. To reopen the menu, run `tab setup --menu`.
Pick a role, then pick a detected tool and model by number. Choose a translator and reviewer. Picture checking
and layout editing are optional. Set your target language, local OCR and output folder in the same menu, then
choose **Review and save** and confirm. Indonesian is the default. For English, Spanish or Japanese, enter
`en`, `es` or `ja`. TAB asks for consent before enabling online document transfer.

For a saved usage limit or a second reviewer, use the full setup below. For a guided choice of one tool, use
`tab setup --easy`.

Type:

```
tab setup
```

TAB asks a few simple questions. **Press Enter to accept the suggested answer** (shown after *Press Enter for …*):

1. **Which language** to translate into. Indonesian is suggested; type any other language, such as `Japanese`.
2. **Which AI tools** to use, and which one **translates** and which one **checks**.
3. **Is it a medical book?** Answer `y` for medicine, nursing, pharmacy or dentistry: TAB then takes extra care
   with doses and units.
4. **Speed.** The suggestion fits your computer.
5. **Privacy.** To translate with an online AI, TAB must send pieces of your book to that company. TAB only does
   this after you answer `y`. If you answer no, nothing is sent and TAB only uses AI on your own computer:

![Without your permission, nothing is sent to an online AI](images/02b-privacy-guard.png)

At the end, TAB shows what it saved:

![The setup summary: language, translator, checker, privacy choice and next steps](images/02-setup.png)

Start by choosing a translator and a reviewer. Use `tab models` to find the model names available through your
tools. Add a picture reviewer for illustrated books and a layout editor for notes with complex structure.
A second reviewer and a referee are optional. [Choosing models and a complete setup command](MODEL_ROUTING.md#choose-models-by-role)

You can run `tab setup` again at any time to change your choices.

## Step 6 — Put your book in the books folder

In the TAB folder there is a folder called **`books`**. **Copy your book file into it** (drag and drop, or
copy-paste in File Explorer). Type `tab open books` to open that folder.

Then ask TAB for a plan, using **only the file name** (in quotes if it contains spaces):

```
tab plan "My Book.pdf"
```

![tab plan: the size of the book and how many AI requests it will take; no AI is used](images/03-plan.png)

The plan is free: **no AI is used and nothing is sent anywhere**. It tells you how big the book is and roughly how
many AI requests the translation will need. Lines starting with `!` are notes: here TAB found a line printed on
every page ("Downloaded from …") and removed it, so it is not translated.

> Your book can also stay where it is: give its full path instead, for example
> `tab plan "books/My Book.pdf"`.

## Step 7 — Let the lead AI study your book

Every book is different: a cookbook, a novel and a medical textbook need different words and a different style.
Before translating, let the **lead AI** read a sample of your book (the chapter titles and a few passages):

```
tab analyze "My Book.pdf"
```

It proposes, for this book only: what kind of book it is, a few style rules, the important terms with the
translation to use **every time**, and names or abbreviations that must stay as they are. This is one AI request.
Nothing is used yet: **read it first**. If a term is wrong, open the file whose name TAB shows
(`profile.yaml`, with Notepad) and change it. When you are happy:

```
tab analyze "My Book.pdf" --approve
```

From now on every piece of this book is translated and checked with these terms and rules. `tab plan` shows
whether the analysis is approved. (You can skip this step; TAB then works without a book brief.)

## Step 8 — A small test first

Translate only the first 3 pieces, to see the quality before doing the whole book:

```
tab start "My Book.pdf" --limit 3
```

Or translate one chapter (chapter 2 here): `tab start "My Book.pdf" --chapters 2`.

Then look at the progress:

```
tab status
```

![tab status: pieces translated and checked, AI requests used](images/05-status.png)

*Verified* means the piece passed TAB's automatic checks (numbers, units, "do not", "at least"…) **and** the AI
checker. To read the test, export it now ([step 10](#step-10--get-your-translated-book)) and come back.

## Step 9 — Translate the whole book

When you like the test, start the whole book:

```
tab start "My Book.pdf"
```

A long book can take hours. That is fine:

- **You can stop at any time** (close the window or press **Ctrl + C**). Nothing is lost.
- **To continue**, type `tab resume`. TAB continues exactly where it stopped, even after a restart or a crash.
- **To watch the progress** in your browser, open a second TAB window and type `tab dashboard --web`, then open the
  address it shows (it starts with `http://127.0.0.1`). This page is only visible on your own computer.

![The progress page in the browser](images/06-dashboard.png)

## Step 10 — Get your translated book

When `tab status` says everything is verified, write the result in the formats you want:

```
tab export --format docx,pdf
```

| Format | Opens with |
|---|---|
| `docx` | Microsoft Word, LibreOffice, Google Docs |
| `pdf` | any PDF reader |
| `epub` | e-book readers (Apple Books, Kobo, Calibre…) |
| `html` | any web browser |
| `obsidian` | the free note app Obsidian (one note per chapter, with pictures) |
| `markdown`, `txt` | any text editor |

Add `--split chapter` for one file per chapter, and `--bilingual` to show the original text under every
paragraph. To get the same formats every time without typing them:
`tab config set export.formats "[docx, pdf]"`.

![tab export: which files were written](images/08-export.png)

**Where is my book?** Type:

```
tab open
```

The folder with your translated book opens. It is inside the TAB folder, in **`workspace\output\<book title>`**:

![The output folder: Word, PDF, EPUB and HTML files in the formats folder](images/12-output-folder.png)

- **`formats`** — your translated book as Word, PDF, EPUB, HTML… files. **This is what most people want.**
- **`001.md`, `002.md`…** — the same chapters as notes for Obsidian (open the whole folder as an Obsidian vault).
- **`assets`** — the pictures of the book.
- **`00 - Layout report.md`** — what TAB tidied in the layout. Tidying only changes how the text looks, never
  which words it contains: before saving, TAB checks that every translated word is in the notes
  (`tab export` says *every translated word is in the notes*).

This is a page of a real exported PDF. Pictures stay next to their text, with translated captions:

![A page of the translated PDF with a picture and its caption](images/10-result-pdf.png)

## Step 11 — Check that nothing is missing

If the plan reports a scanned page, follow the [local OCR setup](INSTALL.md#optional-local-ocr-and-layout-tools).
Review pages marked as unreadable or uncertain, including any numbers flagged by the OCR cross-check.

Run `tab audit-book` after export for a report on notes, figures, boxes, and source coverage. Use
`tab upgrade` when revisiting a saved job with improved extraction. Use `tab polish` for language editing
and `tab corpus-run` for a folder of books after enabling the matching options.

```
tab coverage
```

![tab coverage: every sentence of the original was found and translated](images/07-coverage.png)

- **Extraction 100%** — every sentence of your original file was read.
- **Translation 100%** — every piece was translated, and all its numbers are the same as in the original.

---

## If TAB asks for your decision

Sometimes a piece still has a problem after TAB has tried to repair it twice (for example a number that does not
match). TAB then **stops that piece and asks you** instead of guessing. `tab status` tells you when this happens.

```
tab review
```

You see the original sentence, the translation and what is wrong. Then choose:

- `tab retry` — let the AI try again, or
- `tab approve <job> <piece>` — accept it yourself, after reading it (the exact command is shown by `tab review`).

Pieces that you have not decided on are marked clearly if you export anyway (`tab export --allow-unverified`).

## TAB learns from its corrections

When a checker finds a wrongly translated term (for example *brain* translated with the wrong word) and the repair
passes, TAB remembers the correct term and gives it to the translator for **the rest of the book**, so the same
mistake does not come back. See what it learned:

```
tab lessons
```

A lesson you **confirm** is also used for **every later book** in the same language:
`tab lessons --confirm "brain"`. A wrong lesson can be removed: `tab lessons --forget "brain"`. Lessons you have
not confirmed only guide the translator; they never block your book.

## Changing settings later

Every setting has a short explanation, in English or Indonesian:

```
tab config explain export.formats --language id
```

![A setting explained in Indonesian](images/09-config-explain.png)

All settings: [SETTINGS.md](SETTINGS.md). Something does not work? See [TROUBLESHOOTING.md](TROUBLESHOOTING.md).

---

## Let your AI do it for you

Open your AI tool **in the TAB folder** (for example: open the TAB window, type `codex` or `claude`) and paste one
of these prompts. The AI reads TAB's instructions for AI assistants ([AI_RUNBOOK.md](AI_RUNBOOK.md)) and does the
steps with you. It must ask you before any text of your book is sent to an online service.

> Please set up Translate Any Book for me. Read `docs/AI_RUNBOOK.md` first, then run `tab doctor` and help me
> with `tab setup` in simple words. Ask me before allowing any online AI to receive text from my book.

> I want to translate my book into Indonesian. It is in the `books` folder: `My Book.pdf`. Read
> `docs/AI_RUNBOOK.md`, run `tab plan`, explain the estimate, then do a small test with `--limit 3` and show me
> the result before translating everything.

> My translation stopped and asks for a decision. Read `docs/AI_RUNBOOK.md`, run `tab status` and `tab review`,
> and explain each problem to me in simple words. Do not approve anything for me.

> Export my finished book as Word and PDF, one file per chapter, run `tab coverage`, tell me the result and open
> the folder with `tab open`.

## Words used in this guide

| Word | Meaning |
|---|---|
| **AI tool** | A program such as Codex or Claude Code that lets TAB use an AI model with your account. |
| **Terminal** | A window where you type commands. |
| **Piece** | TAB translates a book in small pieces, so that each one can be checked carefully. |
| **Verified** | A piece that passed the automatic checks and the AI checker. |
| **Export** | Writing the translated book as files you can open (Word, PDF…). |
| **Online / local** | Online AI runs at a company's servers (your text is sent there). Local AI (Ollama) runs on your own computer. |
| **Job** | One book being translated into one language. `tab status` shows its name, such as `job-1a2b3c4d5e`. |

---

*These pictures are real captures of TAB translating the small example book in `examples/synthetic`. They can
be re-made with `python scripts/capture_guide_screens.py --settings <settings.yaml>`.*
