#!/bin/sh
# Translate Any Book (TAB) installer for Linux and macOS.
# Everything stays in this folder. Nothing is installed system-wide.

DRY_RUN=0
NO_WIZARD=0
REPAIR=0

usage() {
    cat <<'EOF'
Translate Any Book (TAB) installer

Usage: ./install.sh [options]

Options:
  --dry-run    Show what would happen, change nothing
  --no-wizard  Do not offer the setup wizard
  --repair     Reinstall the TAB package and its dependencies
  -h, --help   Show this help
EOF
}

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --no-wizard) NO_WIZARD=1 ;;
        --repair) REPAIR=1 ;;
        -h|--help) usage; exit 0 ;;
        *)
            echo "Unknown option: $arg" >&2
            usage >&2
            exit 2
            ;;
    esac
done

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR" || { echo "ERROR: cannot enter $SCRIPT_DIR" >&2; exit 1; }

VENV_DIR="$SCRIPT_DIR/.venv"
VENV_PYTHON="$VENV_DIR/bin/python"
VENV_CONFIG="$VENV_DIR/pyvenv.cfg"

printf '\n'
printf '============================================================\n'
printf '  Translate Any Book (TAB) - Installer for Linux/macOS\n'
printf '============================================================\n\n'
printf 'This sets up TAB in a private folder next to this script.\n'
printf 'Nothing is installed system-wide, and your PATH is not changed.\n\n'

if [ "$DRY_RUN" -eq 1 ]; then
    printf 'DRY RUN: nothing will be created, changed or installed.\n\n'
fi
if [ "$REPAIR" -eq 1 ]; then
    printf 'Repair mode: the TAB package and its dependencies will be reinstalled.\n\n'
fi

# ---------------------------------------------------------------- Python -----
printf '==> Looking for Python 3.10 or newer\n'
PYTHON=""
for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
        if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
            PYTHON="$candidate"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    printf '\nERROR: Python 3.10 or newer was not found.\n\n' >&2
    printf 'Please install Python first:\n' >&2
    printf '  - macOS: https://www.python.org/downloads/ (or: brew install python)\n' >&2
    printf '  - Linux: use your package manager, e.g. sudo apt install python3 python3-venv\n' >&2
    printf '\nThen run ./install.sh again.\n' >&2
    exit 1
fi
printf 'Found Python: %s (%s)\n' "$PYTHON" "$("$PYTHON" -c 'import sys; print("%d.%d.%d" % sys.version_info[:3])')"

# ------------------------------------------------------------------ venv -----
printf '\n==> Checking the private Python environment (.venv)\n'
if [ -e "$VENV_DIR" ]; then
    if [ ! -f "$VENV_CONFIG" ] || [ ! -x "$VENV_PYTHON" ]; then
        BROKEN="$SCRIPT_DIR/.venv.broken-$(date +%Y%m%d-%H%M%S)"
        n=1
        while [ -e "$BROKEN" ]; do
            BROKEN="$SCRIPT_DIR/.venv.broken-$(date +%Y%m%d-%H%M%S)-$n"
            n=$((n + 1))
        done
        if [ "$DRY_RUN" -eq 1 ]; then
            printf '[dry-run] Would rename the incomplete .venv to %s\n' "$(basename "$BROKEN")"
        else
            printf 'Existing .venv is incomplete - renaming it to %s\n' "$(basename "$BROKEN")"
            mv "$VENV_DIR" "$BROKEN"
        fi
        VENV_EXISTS=0
    else
        VENV_EXISTS=1
    fi
else
    VENV_EXISTS=0
fi

if [ "$VENV_EXISTS" -eq 1 ]; then
    printf 'Existing .venv found - reusing it.\n'
else
    if [ "$DRY_RUN" -eq 1 ]; then
        printf '[dry-run] Would create a new .venv with %s\n' "$PYTHON"
    else
        printf 'Creating .venv ...\n'
        if ! "$PYTHON" -m venv "$VENV_DIR"; then
            printf '\nERROR: the virtual environment could not be created.\n' >&2
            printf 'On Debian/Ubuntu you may need: sudo apt install python3-venv\n' >&2
            exit 1
        fi
    fi
fi

# ------------------------------------------------------------------- pip -----
printf '\n==> Updating pip\n'
if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] Would run: .venv/bin/python -m pip install --upgrade pip\n'
else
    if ! "$VENV_PYTHON" -m pip install --upgrade pip --quiet; then
        printf '\nERROR: pip could not be updated. Check your internet connection and try again.\n' >&2
        exit 1
    fi
fi

printf '\n==> Installing Translate Any Book\n'
if [ "$DRY_RUN" -eq 1 ]; then
    if [ "$REPAIR" -eq 1 ]; then
        printf '[dry-run] Would run: .venv/bin/python -m pip install -e . --upgrade --force-reinstall\n'
    else
        printf '[dry-run] Would run: .venv/bin/python -m pip install -e .\n'
    fi
else
    INSTALL_OK=0
    if [ "$REPAIR" -eq 1 ]; then
        "$VENV_PYTHON" -m pip install -e . --quiet --upgrade --force-reinstall || INSTALL_OK=1
    else
        "$VENV_PYTHON" -m pip install -e . --quiet || INSTALL_OK=1
    fi
    if [ "$INSTALL_OK" -ne 0 ]; then
        printf '\nERROR: the installation failed. The error message from pip is shown above.\n' >&2
        printf 'Check your internet connection, then run ./install.sh again.\n' >&2
        exit 1
    fi
fi

# --------------------------------------------------------------- ./tab -------
printf '\n==> Creating the tab command (./tab)\n'
if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] Would write ./tab and make it executable\n'
else
    if ! cat > "$SCRIPT_DIR/tab" <<'TAB_WRAPPER'
#!/bin/sh
# Run Translate Any Book with this folder's private Python environment.
HERE=$(CDPATH= cd "$(dirname "$0")" && pwd)
exec "$HERE/.venv/bin/python" -m translate_any_book.cli "$@"
TAB_WRAPPER
    then
        printf '\nERROR: ./tab could not be created in %s.\n' "$SCRIPT_DIR" >&2
        printf 'Is there a folder named "tab" in this folder? Move or rename it, then run ./install.sh again.\n' >&2
        exit 1
    fi
    if ! chmod +x "$SCRIPT_DIR/tab"; then
        printf '\nERROR: ./tab was written but could not be made executable.\n' >&2
        printf 'Check the permissions of %s, then run ./install.sh again.\n' "$SCRIPT_DIR" >&2
        exit 1
    fi
    printf 'Created ./tab\n'
fi

# ---------------------------------------------------------------- doctor -----
printf '\n==> Checking the installation (tab doctor)\n'
if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] Would run: tab doctor\n'
else
    if ! "$VENV_PYTHON" -m translate_any_book.cli doctor; then
        printf '\nThe doctor reported problems (see above).\n'
    fi
fi

# ---------------------------------------------------------------- wizard -----
printf '\nFor scanned books, see docs/INSTALL.md#optional-local-ocr-and-layout-tools.\n'
printf 'OCR engines and model downloads are optional setup steps.\n'
printf '\n==> Setup wizard\n'
if [ "$NO_WIZARD" -eq 1 ]; then
    printf 'Skipped (--no-wizard). You can run it later with: ./tab setup --menu\n'
elif [ -f settings.yaml ]; then
    printf 'Existing settings kept. To change them, run: ./tab setup\n'
elif [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] Would ask "Run the setup wizard now? [Y/n]" and run: tab setup --menu\n'
else
    printf 'Run the setup wizard now? [Y/n] '
    answer=""
    read answer || answer=n
    case "$answer" in
        [Nn]*) printf 'Skipped. You can run it later with: ./tab setup --menu\n' ;;
        *) "$VENV_PYTHON" -m translate_any_book.cli setup --menu ;;
    esac
fi

printf '\n'
if [ "$DRY_RUN" -eq 1 ]; then
    printf 'Dry run finished - no changes were made.\n'
else
    printf 'Done.\n'
    printf 'After setup: ./tab auto "My Book.pdf" runs the whole workflow.\n'
    printf 'To start TAB, run ./tab in this folder.\n'
fi
exit 0
