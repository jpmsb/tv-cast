#!/bin/sh
# Builds doubletake, the AirPlay 2 sender, with the changes of TV Cast. Needs git, Go and gcc. The fdk-aac library of the system is opened when the sound starts.
# Code and license of doubletake: LGPL-3.0-or-later. SOURCES keeps a copy of the sources in that folder.
set -e
cd "$(dirname "$0")"
HERE="$PWD"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
git clone -q https://github.com/alchemy/doubletake.git "$T/src"
cd "$T/src"
git checkout -q "$(cat "$HERE/.rev")"
git apply "$HERE/tvcast.patch"
CGO_ENABLED=1 go build -trimpath -tags fdk_aac -ldflags="-s -w" -o "$HERE/doubletake" ./cmd/doubletake
cat LICENSE COPYING.GPL > "$HERE/LICENSE.doubletake"
if [ -n "$SOURCES" ]; then mkdir -p "$SOURCES" && cp -r . "$SOURCES"; fi
