# Installing Translate Any Book

TAB installs **inside its own folder**. Nothing is installed system-wide, and your `PATH` and PowerShell execution
policy are never changed. Removing TAB is as simple as running the uninstaller (or deleting the folder).

## Requirements

| | |
|---|---|
| Computer | Windows 10/11, macOS or Linux |
| Python | 3.10 or newer (TAB is tested with 3.12) |
| AI tool | at least one, signed in: see [AI_TOOLS.md](AI_TOOLS.md) |
| Disk | about 300 MB for TAB, plus room for your books and results |
| Internet | to install, and for online AI tools (not needed with Ollama once the model is downloaded) |

### Python

Check whether Python is already installed: open a terminal and type `py --version` (Windows) or
`python3 --version` (macOS/Linux). If you see `Python 3.10` or higher, you are ready.

Otherwise download it from <https://www.python.org/downloads/>:

- **Windows:** run the installer. If it offers **"Add python.exe to PATH"**, tick it. (TAB also finds Python through
  the `py` launcher, so this is not strictly required.)
- **macOS:** the installer from python.org, or `brew install python`.
- **Linux:** usually already installed; otherwise use your distribution's package manager (for example
  `sudo apt install python3 python3-venv`).

## 1. Get TAB

**Easiest:** open <https://github.com/Halo1211/Translate-Any-Book>, click **Code → Download ZIP**, and unpack the ZIP
into a folder you will find again, for example `C:\Books\Translate-Any-Book` or `~/Translate-Any-Book`.

**With Git:**

```
git clone https://github.com/Halo1211/Translate-Any-Book.git
```

## 2. Run the installer

| Computer | What to do |
|---|---|
| Windows | Double-click **`install.bat`**. If Windows asks whether to run it, choose *More info → Run anyway* (the file is a plain text script you can open in Notepad first). |
| Windows (PowerShell) | `powershell -ExecutionPolicy Bypass -File install.ps1` (the bypass applies to this one command only) |
| macOS / Linux | open a terminal in the TAB folder and run `sh install.sh` |

The installer:

1. finds Python 3.10+;
2. creates a private Python environment (`.venv`) in the TAB folder;
3. installs TAB and its libraries into it;
4. creates the `tab` command (`tab.cmd` on Windows, `./tab` on macOS/Linux) and, on Windows, **`Open-TAB.cmd`**: double-click it to open a window where `tab` works;
5. runs `tab doctor` to check your computer and AI tools;
6. offers to open the setup menu (`tab setup --menu`).

This is a real run on Windows (the setup wizard was skipped with `-NoWizard`):

![The Windows installer: Python found, environment created, TAB installed, tab doctor](images/00-install.png)

### Installer options

| Windows (`install.ps1` / `install.bat`) | macOS / Linux (`install.sh`) | Effect |
|---|---|---|
| `-DryRun` | `--dry-run` | show what would happen; change nothing |
| `-NoWizard` | `--no-wizard` | do not offer the setup wizard at the end |
| `-Repair` | `--repair` | reinstall TAB and its libraries (fixes a damaged installation) |

The installers are safe to run again. A damaged `.venv` is renamed to `.venv.broken-<time>`, never deleted.

## 3. Using the `tab` command

- Windows: **double-click `Open-TAB.cmd`** in the TAB folder and type commands such as `tab doctor` there.
  In PowerShell (opened in the TAB folder) type `.\tab doctor` instead.
- macOS/Linux: open a terminal in the TAB folder and type `./tab doctor`.

![The TAB window opened by Open-TAB.cmd](images/00-open-tab.png)

If `tab` is not found, use the always-available fallback from the TAB folder:
`.venv\Scripts\python -m translate_any_book doctor` (Windows) or `.venv/bin/python -m translate_any_book doctor`.

## Optional local OCR and layout tools

The installer and setup wizard show where to find OCR instructions. After setup, use `tab auto "My Book.pdf"`
to run the book workflow with your current settings.

`tab doctor` reports the engines and models it can find. Install model files as a separate setup step so
inference can run offline.

| Engine | Local setup |
|---|---|
| MinerU | Create a separate Python environment named `.venv-ocr`. Install MinerU there and run `mineru-models-download --tier standard` from that environment. TAB starts its local server with telemetry disabled and stops servers it started. |
| DeepSeek-OCR-2 | Start Ollama with `OLLAMA_NO_CLOUD=1`. Install the model with `ollama pull hf.co/sabafallah/DeepSeek-OCR-2-GGUF:Q4_K_M`. Use the full model name in `extraction.ocr.model`. |
| RapidOCR | Install `rapidocr==3.7.0` and `onnxruntime` in TAB's Python environment. Put the English PP-OCRv4 recognizer and dictionary in the package's `models` folder. This version bundles the detector and classifier. [Recognizer](https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.7.0/onnx/PP-OCRv4/rec/en_PP-OCRv4_rec_infer.onnx) · [Dictionary](https://www.modelscope.cn/models/RapidAI/RapidOCR/resolve/v3.7.0/paddle/PP-OCRv4/rec/en_PP-OCRv4_rec_infer/en_dict.txt) |
| DocLayout-YOLO | Install `doclayout-yolo` in `.venv-ocr` and put the DocStructBench weights in that environment's `models` folder. Enable `extraction.layout_detector.enabled` to use it for PDF crops. [Official weights](https://huggingface.co/juliozhao/DocLayout-YOLO-DocStructBench/blob/6ca187770140c08d9541a362670ad64b0f7f817f/doclayout_yolo_docstructbench_imgsz1024.pt) |

Run `tab plan "My Book.pdf"` to see whether the PDF has pages that need OCR. PDFs with enough searchable
text can proceed directly. For scanned or mixed PDFs, install a local engine, its dependencies and models
before running the translation. Add `--ocr-engine rapidocr` (or `mineru`, `ollama`, or `auto`) to `tab setup`.
For Ollama, also use `--ocr-model` with the installed model's full ID. Run `tab doctor` to check availability.

Run `tab auto "My Book.pdf"` and confirm the plan. TAB extracts the required scanned pages with the local OCR
engine before creating a job or calling the translator. If OCR is disabled, an engine or model is missing,
or any required page remains unreadable, TAB stops and shows what to fix. Run the same command after resolving
the issue. Model installation is a separate setup step.

Add `--doclayout` at setup to enable the optional PDF crop detector. Final layout and image crop checks run
during export, using the text already extracted for the job.

## What is in the TAB folder

| Folder or file | What it is |
|---|---|
| `books/` | **put your books here**; `tab plan "My Book.pdf"` finds them by name |
| `workspace/output/<book title>/` | **your translated books** (`formats/` holds Word, PDF, EPUB, HTML…); `tab open` opens it |
| `workspace/books/` | the approved analysis (`profile.yaml`) and learned terms (`lessons.yaml`) of each book |
| `workspace/lessons/` | terms you confirmed for all books, per language |
| `workspace/` (rest) | the job database and work files, so translations can be resumed |
| `settings.yaml` | your choices from `tab setup` |
| `Open-TAB.cmd`, `tab.cmd`, `tab` | starters for the `tab` command |
| `.venv/` | TAB's private Python environment |

## Updating

Download the new ZIP (or run `git pull`) into the same folder, then run the installer again with `-Repair`
(`--repair`). Your `settings.yaml`, `workspace/` and books are kept.

## Uninstalling

| Windows | macOS / Linux |
|---|---|
| `powershell -ExecutionPolicy Bypass -File uninstall.ps1` | `sh uninstall.sh` |

The uninstaller removes only `.venv` and the starters (`tab`, `tab.cmd`, `Open-TAB.cmd`). **It never deletes** `settings.yaml`, `workspace/`, your
books or your translations; delete the folder yourself if you want those gone too.
