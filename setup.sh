#!/bin/sh
# Shortcut for macOS/Linux. The real setup is install.py (also works on Windows).
cd "$(dirname "$0")" && exec python3 install.py "$@"
