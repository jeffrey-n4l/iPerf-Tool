#!/bin/bash
# Double-click to start the School Bandwidth Tester on a Mac.
# The first run sets everything up (about a minute); later runs start straight away.

APP_DIR="$(cd "$(dirname "$0")" && pwd)"
VENV="$HOME/.venvs/iperf-tool"

if ! command -v python3 >/dev/null 2>&1; then
    osascript -e 'display alert "Python 3 is not installed" message "Download it from python.org, install it, then double-click this file again."'
    exit 1
fi

if [ ! -x "$VENV/bin/python" ]; then
    echo "First run: setting up (this takes about a minute)..."
    python3 -m venv "$VENV" || { echo "Could not create the Python environment."; read -r -p "Press Enter to close."; exit 1; }
fi

# Install/refresh packages only when requirements.txt changes.
STAMP="$VENV/.requirements.stamp"
if [ ! -f "$STAMP" ] || ! cmp -s "$APP_DIR/requirements.txt" "$STAMP"; then
    echo "Installing required packages..."
    "$VENV/bin/pip" install -q --disable-pip-version-check -r "$APP_DIR/requirements.txt" \
        || { echo "Package install failed (check your internet connection)."; read -r -p "Press Enter to close."; exit 1; }
    cp "$APP_DIR/requirements.txt" "$STAMP"
fi

cd "$APP_DIR"
nohup "$VENV/bin/python" iperf_gui.py >/dev/null 2>"$VENV/last_error.log" &
echo "Bandwidth Tester started. You can close this Terminal window."
# Close this Terminal window automatically.
osascript -e 'tell application "Terminal" to close (every window whose name contains "Start Bandwidth Tester")' >/dev/null 2>&1 &
exit 0
