#!/bin/sh
# Builds tvcast-rtc, which sends the screen over WebRTC. Needs Go.
set -e
cd "$(dirname "$0")"
CGO_ENABLED=0 go build -trimpath -ldflags="-s -w" -o tvcast-rtc .
