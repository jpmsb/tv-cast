#!/bin/sh
# Rebuilds doubletake, the AirPlay 2 sender, with the tvcast patch. Needs git, Go, gcc and fdk-aac-devel for AAC-ELD.
# Code and license of doubletake: LGPL-3.0-or-later.
set -e
cd "$(dirname "$0")"
REV=$(cat .rev | head -1)
T=$(mktemp -d)
git clone -q https://github.com/alchemy/doubletake.git "$T/src"
HERE="$PWD"
cd "$T/src"
git checkout -q "$REV"
git apply "$HERE/tvcast.patch"
CGO_ENABLED=1 go build -trimpath -tags fdk_aac -ldflags="-s -w" -o "$HERE/doubletake" ./cmd/doubletake
rm -rf "$T"; echo ok
