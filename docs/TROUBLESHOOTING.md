# Troubleshooting

Find the message you see (or the problem you have) below. Messages are quoted exactly as TAB prints them, so you
can search this page for a few words of yours (**Ctrl + F**).

If nothing here helps, ask your AI assistant: open it in the TAB folder and say *"Read docs/AI_RUNBOOK.md and
docs/TROUBLESHOOTING.md, then help me with this message: …"* (paste the message).

## Installing

**"Python 3.10 or newer was not found on this computer."**
Install Python from <https://www.python.org/downloads/> (on Windows, tick "Add python.exe to PATH" if it is
offered), close the window and run the installer again.

**"Windows protected your PC" when double-clicking `install.bat`.**
Click **More info → Run anyway**. Windows shows this for every script downloaded from the internet. You can open
`install.bat` and `install.ps1` in Notepad first to see what they do.

**The installer stopped with an error, or TAB stopped working after an update.**
Run the installer again with the repair option: in PowerShell in the TAB folder,
`powershell -ExecutionPolicy Bypass -File install.ps1 -Repair` (🍎🐧 `sh install.sh --repair`).

## Starting TAB

**"'tab' is not recognized…"** or **"The term 'tab' is not recognized…"**

- Use the TAB window: double-click **`Open-TAB.cmd`** in the TAB folder and type the command there.
- In PowerShell, type `.\tab` instead of `tab` (PowerShell does not run programs from the current folder by name).
- 🍎🐧 Type `./tab` in a terminal opened in the TAB folder.
- If `Open-TAB.cmd` is missing, the installation did not finish: run `install.bat` again.

**The `tab` window opens and closes immediately.**
You double-clicked `tab.cmd`. Double-click **`Open-TAB.cmd`** instead.

**"Settings problem: the settings file … does not exist."**
The name after `--settings` is wrong, or you have not run `tab setup` yet. Run `tab setup` in the TAB window.

## AI tools

**`tab doctor` says *not found* for a tool I installed.**
Close every terminal and the TAB window, then open the TAB window again (a newly installed program is only
visible in windows opened afterwards). Check that the tool works on its own: `codex --version`, `claude --version`…
If that also fails, install the tool again ([AI_TOOLS.md](AI_TOOLS.md)).

**`tab doctor` says Ollama is *not running*.**
Ollama is installed but its background service is off. Open the Ollama app (or run `ollama serve`), then check
again.

**"The job is stopped (translator: …)"** mentioning *login*, *401*, *403*, *unauthorized* or *api key*.
The AI tool is not signed in any more. Open it once (`codex`, `claude`, `opencode`…), sign in, close it, then type
`tab resume`.

**"The job is stopped (…)"** mentioning *quota*, *usage limit*, *credit* or *billing*.
Your AI account has reached its limit for now. Wait until it resets (often a few hours), or use another tool
(`tab setup`), then `tab resume`. Nothing is lost.

**Translation is very slow, or "rate limit" / "too many requests" appears.**
The AI service is busy or limits how fast you may send requests. TAB waits and retries by itself. To send fewer
requests at the same time, choose a slower speed: `tab config set translation.profile economy`.

## Translating

**"Book file not found: …"**
Put the book in the **`books`** folder inside the TAB folder (`tab open books` opens it) and type only its name,
in quotes if it has spaces: `tab plan "My Book.pdf"`. Or give the full path:
`tab plan "books/My Book.pdf"`.

**"Cannot read …: the file looks damaged, password/DRM-protected, or is not really a … file"**
TAB cannot open the file. Check that it opens in a normal reader. Copy-protected (DRM) e-books cannot be read.
If you have the same book in another format (PDF ↔ EPUB), try that one.

**"No text found in …"**
The file contains only pictures of pages (a scanned book). TAB can read those with an AI model that understands
pictures, running on your computer with Ollama: see `tab config explain extraction.ocr`.

**"Cannot start - fix these first …" with "uses cloud provider … but privacy.cloud_document_transfer is false"**
You chose an online AI tool but did not allow sending book text online. Run `tab setup` again and answer `y` to
the privacy question, or choose a tool that runs on your computer (Ollama).

**"another TAB window is still working on this job."**
A second TAB window is already translating this book. Let it finish, or stop it with `tab pause`, then
`tab resume`. (After a crash or power cut this message does not appear: just type `tab resume`.)

**"The analysis would send a sample of the book to … but sending book text online is not allowed"**
`tab analyze` uses the same privacy rule as translating. Allow online AI in `tab setup`, or use a local AI.

**The book analysis proposed a wrong term.**
Open the `profile.yaml` file whose path `tab analyze` showed (with Notepad), correct the term, save, and run
`tab analyze "My Book.pdf" --approve`. A wrong *learned* term: `tab lessons --forget "<term>"`.

**"budget cap reached"**
TAB stopped at the limit you set for AI requests or cost. Raise it, for example
`tab config set budget.max_ai_calls_per_book 2000`, then `tab resume`.

**`tab status` says *needs_human* / "Some parts need your decision".**
See [If TAB asks for your decision](GETTING_STARTED.md#if-tab-asks-for-your-decision).

**"--chapters …: … is not a valid range"**
Write chapter numbers with the smaller number first: `--chapters 2-4`, or a list: `--chapters 3,5`. `tab plan`
shows how many chapters the book has.

## Results

- **A scan shows junk or conflicting numbers.** Inspect the page and its OCR report. TAB can try a second
  engine and flags uncertain text or numbers for review.
- **MinerU reports a startup or telemetry error.** Check the OCR environment and install the standard model tier.
  TAB stops that MinerU attempt if it cannot disable telemetry. Check which engine the report names.
- **Layout or OCR model files are missing.** Install the weights during setup and retry.
  [Offline model setup](INSTALL.md#optional-local-ocr-and-layout-tools)
- **The book audit fails after export.** Run `tab audit-book` and read the listed gaps. Compare source regions,
  text, and assets before resolving the findings.

**I cannot find my translated book.**
Type `tab open`. The results are in the TAB folder under `workspace\output\<book title>`; Word, PDF and other files
are in its **`formats`** folder.

**"book gate failed" when exporting.**
Some pieces are not verified yet. Finish them (`tab status`, `tab review`), or export a clearly marked draft:
`tab export --allow-unverified`.

**A second export of the same book replaced the first one.**
That is intended: TAB keeps the newest export and one previous version (a hidden folder starting with
`.previous-`). Books with the *same title* but different content get separate folders.

**`tab coverage` says "NOT CHECKED".**
Either the original file was moved (put it back where it was), or the text is too short to compare (fewer than 8
words per sentence). The translation part of the report is still checked.

## Anything else

**"Unexpected error in `tab …`"**
Your work is saved. Run the same command again; if the error repeats, run it with details switched on and send the
output to the developers (remove anything private first):

```
set TAB_DEBUG=1
tab status
```

(🍎🐧 `TAB_DEBUG=1 ./tab status`; PowerShell: `$env:TAB_DEBUG=1`.) How to report a problem:
[CONTRIBUTING.md](../CONTRIBUTING.md). Never post your book's text or API keys in a public issue.
