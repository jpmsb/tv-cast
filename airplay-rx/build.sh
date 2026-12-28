#!/bin/sh
# Builds UxPlay, the AirPlay receiver. Needs git, cmake, g++ and the development files of libplist, OpenSSL, GStreamer and Avahi.
# Code and license of UxPlay: GPL-3.0. The arguments go to cmake. SOURCES keeps a copy of the sources in that folder.
set -e
cd "$(dirname "$0")"
HERE="$PWD"
T=$(mktemp -d)
trap 'rm -rf "$T"' EXIT
git clone -q https://github.com/FDH2/UxPlay.git "$T/src"
git -C "$T/src" checkout -q "$(cat .rev)"
cmake -S "$T/src" -B "$T/build" -DCMAKE_BUILD_TYPE=Release "$@"
cmake --build "$T/build" -j "$(nproc)"
install -m 755 "$T/build/uxplay" "$HERE/uxplay"
install -m 644 "$T/src/LICENSE" "$HERE/LICENSE.uxplay"
if [ -n "$SOURCES" ]; then mkdir -p "$SOURCES" && cp -r "$T/src/." "$SOURCES"; fi
