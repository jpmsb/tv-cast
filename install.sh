#!/bin/sh
# Installs or updates TV Cast in your user folder. Run it as your user, not as root.
if [ "$(id -u)" = 0 ]; then echo "Run this without sudo: TV Cast lives in your user folder." >&2; exit 1; fi
# The packages of the system are only seen by its own Python, not by one from pyenv, conda or a virtual environment.
for P in /usr/bin/python3 python3; do
    if "$P" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then exec "$P" -B "$(dirname "$0")/app/installer.py" "$@"; fi
done
echo "Python 3.11 or newer is needed." >&2
exit 1
