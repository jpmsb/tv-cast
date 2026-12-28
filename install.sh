#!/bin/sh
# Installs or updates TV Cast in your user folder. Never needs root.
if [ "$(id -u)" = 0 ]; then echo "Run this without sudo: TV Cast lives in your user folder." >&2; exit 1; fi
command -v python3 >/dev/null || { echo "Python 3.11 or newer is needed." >&2; exit 1; }
python3 -c 'import sys; sys.exit(sys.version_info < (3, 11))' || { echo "Python 3.11 or newer is needed." >&2; exit 1; }
exec python3 -B "$(dirname "$0")/app/installer.py" "$@"
