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
6. offers to start the setup wizard (`tab setup`).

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
