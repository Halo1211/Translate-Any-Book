# Translate Any Book (TAB) - Installation Notes

These installer scripts set up TAB **inside this folder only**. Nothing is
installed system-wide, and your `PATH` / `ExecutionPolicy` settings are never
changed.

## Quick start

- **Windows:** double-click `install.bat`.
- **macOS / Linux:** open a terminal in this folder and run `./install.sh`.

## What each script does

| File | What it does |
| --- | --- |
| `install.bat` | Windows double-click entry point. Starts `install.ps1` in one PowerShell process with `-ExecutionPolicy Bypass` (see the REM comment inside: the bypass is for that single process only and does NOT change the computer's ExecutionPolicy). Keeps the window open with `pause` so you can read messages. |
| `install.ps1` | The Windows installer. 1) Finds Python 3.10+ (`py -3` first, then `python`); if none, prints instructions (https://www.python.org/downloads/, tick *Add Python to PATH*) and exits with code 1. 2) Creates a private `.venv` next to this script. 3) Upgrades pip. 4) Runs `pip install -e .` quietly (errors are shown). 5) Writes `tab.cmd`. 6) Runs `tab doctor`. 7) Asks "Run the setup wizard now? [Y/n]" and runs `tab setup` when accepted. |
| `install.sh` | Same steps for Linux/macOS using `python3` (falls back to `python`), `.venv/bin/python`, and a `./tab` wrapper script (made executable). |
| `uninstall.ps1` | Windows uninstaller. Removes `.venv`, `tab.cmd` and old `.venv.broken-*` folders. Prints what was kept. |
| `uninstall.sh` | Linux/macOS uninstaller. Removes `.venv`, `tab` and old `.venv.broken-*` folders. Prints what was kept. |

## Flags

`install.ps1` (also accepted through `install.bat`, e.g. `install.bat -DryRun`):

- `-DryRun` - print what would happen; change nothing.
- `-NoWizard` - skip the "Run the setup wizard now?" question.
- `-Repair` - reinstall the TAB package and its dependencies
  (`pip install -e . --upgrade --force-reinstall`).

`install.sh`:

- `--dry-run` - print what would happen; change nothing.
- `--no-wizard` - skip the setup wizard question.
- `--repair` - reinstall the TAB package and its dependencies.
- `-h`, `--help` - show usage.

## Everyday use

- Windows: run `tab` from a command prompt opened in this folder (it uses `tab.cmd`).
- macOS/Linux: run `./tab` from this folder.

## Safe to re-run

Both installers are idempotent: running them again reuses an existing healthy
`.venv`. If `.venv` exists but is incomplete (no `pyvenv.cfg` or no Python
executable), it is **renamed** to `.venv.broken-<timestamp>` instead of being
deleted. The uninstallers clean those up later.

## What is NEVER touched

- `workspace/`
- `settings.yaml`
- any book or translated output
- your global Python installation, `PATH`, or `ExecutionPolicy`

The uninstallers only remove the private environment and the `tab` launcher.

## Verification outputs

Run in this folder (Windows 10/11, Windows PowerShell 5.1, Python 3.12.10):

### 1. Windows installer dry run (must exit 0)

```
> powershell -NoProfile -ExecutionPolicy Bypass -File install.ps1 -DryRun

============================================================
  Translate Any Book (TAB) - Installer for Windows
============================================================

This sets up TAB in a private folder next to this script.
Nothing is installed system-wide, and your PATH is not changed.

DRY RUN: nothing will be created, changed or installed.

==> Looking for Python 3.10 or newer
Found Python 3.12.10 (using: py -3)

==> Checking the private Python environment (.venv)
[dry-run] Would create a new .venv with the detected Python

==> Updating pip
[dry-run] Would run: .venv\Scripts\python.exe -m pip install --upgrade pip

==> Installing Translate Any Book
[dry-run] Would run: .venv\Scripts\python.exe -m pip install -e .

==> Creating the tab command (tab.cmd)
[dry-run] Would write tab.cmd in the project folder

==> Checking the installation (tab doctor)
[dry-run] Would run: tab doctor

==> Setup wizard
[dry-run] Would ask "Run the setup wizard now? [Y/n]" and run: tab setup

Dry run finished - no changes were made.
EXITCODE=0
```

### 2. Shell syntax checks (no output, exit 0)

```
> bash -n install.sh
bash -n install.sh EXITCODE=0

> sh -n uninstall.sh
sh -n uninstall.sh EXITCODE=0
```

### 3. PowerShell parse checks (must print nothing)

The check uses the parser directly. Note that PowerShell 5.1 requires `$e` to
exist before `[ref]$e` can be used, so the standard `$e = $null` initialization
is included (without it PowerShell reports
`[ref] cannot be applied to a variable that does not exist`).

```
> powershell -NoProfile -Command "$e=$null; $null=[System.Management.Automation.Language.Parser]::ParseFile('install.ps1',[ref]$null,[ref]$e); $e"
(no output)  EXITCODE=0

> powershell -NoProfile -Command "$e=$null; $null=[System.Management.Automation.Language.Parser]::ParseFile('uninstall.ps1',[ref]$null,[ref]$e); $e"
(no output)  EXITCODE=0
```

### 4. Extra checks performed

```
> bash install.sh --dry-run --no-wizard
(dry run prints the planned steps; EXITCODE=0)

> cmd /c ".\install.bat -DryRun"
(Dry run finished - no changes were made.; EXITCODE=0)

Sandboxed uninstall tests (fake .venv/tab/workspace/settings.yaml):
  sh uninstall EXITCODE=0
    .venv removed:      True
    tab removed:        True
    broken removed:     True
    workspace KEPT:     True
    settings.yaml KEPT: True
  ps uninstall EXITCODE=0
    .venv removed:      True
    tab.cmd removed:    True
    workspace KEPT:     True
    settings.yaml KEPT: True
```
