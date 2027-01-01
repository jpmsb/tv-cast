#!/bin/sh
# Prints what changed for the users since the last version: the new features and the fixes, from the titles of the commits.
cd "$(dirname "$0")/.."
LAST=$(git tag --list '20[0-9][0-9].*' --sort=-version:refname | head -1)
if [ -z "$LAST" ]; then echo "First version."; exit; fi
git log --reverse --format='- %s' "$LAST..HEAD" | grep -E '^- :[a-z0-9_+-]+: (feat|fix|perf)\b' || echo "Internal changes only."
