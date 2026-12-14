#!/bin/sh
# Translate Any Book (TAB) uninstaller for Linux and macOS.
# Removes the private Python environment and the tab command.
# NEVER deletes workspace/, settings.yaml or any book.

SCRIPT_DIR=$(CDPATH= cd "$(dirname "$0")" && pwd)
cd "$SCRIPT_DIR" || { echo "ERROR: cannot enter $SCRIPT_DIR" >&2; exit 1; }

printf '\n'
printf '============================================================\n'
printf '  Translate Any Book (TAB) - Uninstaller\n'
printf '============================================================\n\n'
printf 'This removes the private Python environment and the tab command.\n'
printf 'Your books, settings and workspace are NEVER deleted.\n\n'

REMOVED=""

if [ -e "$SCRIPT_DIR/.venv" ]; then
    printf 'Removing .venv ...\n'
    rm -rf "$SCRIPT_DIR/.venv"
    REMOVED="$REMOVED .venv"
else
    printf '.venv was not found - nothing to remove.\n'
fi

if [ -e "$SCRIPT_DIR/tab" ]; then
    printf 'Removing tab ...\n'
    rm -f "$SCRIPT_DIR/tab"
    REMOVED="$REMOVED tab"
else
    printf 'tab was not found - nothing to remove.\n'
fi

# Old broken environments that the installer renamed aside.
for broken in "$SCRIPT_DIR"/.venv.broken-*; do
    [ -e "$broken" ] || continue
    printf 'Removing old broken environment %s ...\n' "$(basename "$broken")"
    rm -rf "$broken"
    REMOVED="$REMOVED $(basename "$broken")"
done

printf '\n'
if [ -n "$REMOVED" ]; then
    printf 'Removed:%s\n' "$REMOVED"
else
    printf 'Nothing needed to be removed.\n'
fi

printf '\nKept (never touched by this uninstaller):\n'
if [ -d "$SCRIPT_DIR/workspace" ]; then
    printf '  - workspace/\n'
fi
if [ -f "$SCRIPT_DIR/settings.yaml" ]; then
    printf '  - settings.yaml\n'
fi
printf '  - all books and translated output\n'
printf '\nUninstall finished.\n'
exit 0
