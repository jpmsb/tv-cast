#!/bin/sh
# Prints the version to publish, made from the date in UTC, or nothing when what goes in the package is the same as in the last one.
# It compares with the last version instead of the last push, so a push that failed the tests is not forgotten.
set -e
cd "$(dirname "$0")/.."
LAST=$(git tag --list '20[0-9][0-9].*' --sort=-version:refname | head -1)
if [ -n "$LAST" ] && [ "$1" != again ]; then
    # an older commit, whose tests took longer than the ones of a newer commit
    if git merge-base --is-ancestor HEAD "$LAST"; then exit 0; fi
    if git diff --quiet "$LAST" HEAD -- app web locale kodi elementum airplay airplay-rx rtc install.sh uninstall.sh LICENSE .github/release.sh ':!*.md'; then exit 0; fi
fi
date -u +%Y.%m.%d.%H%M
