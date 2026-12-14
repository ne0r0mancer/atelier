#!/usr/bin/env bash
# Release Atelier x.y.z from your Mac, in seconds: on main, once VERSION and the CHANGELOG.md entry are committed.
# Pushes main and the tag vx.y.z; GitHub Actions then builds and publishes the release (.github/workflows/release.yaml).
#   scripts/ship.sh 0.3.3        (or: atelier release)
set -euo pipefail
V="${1:?usage: scripts/ship.sh x.y.z}"
cd "$(dirname "$0")/.."
[[ "$V" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "version must be x.y.z" >&2; exit 1; }
[ "$(git rev-parse --abbrev-ref HEAD)" = main ] || { echo "ship from main" >&2; exit 1; }
[ -z "$(git status --porcelain --untracked-files=no)" ] || { echo "commit your changes first" >&2; exit 1; }
[ "$(cat VERSION)" = "$V" ] || { echo "VERSION says $(cat VERSION): set it to $V and commit" >&2; exit 1; }
[ -n "$(scripts/release-notes.sh "$V")" ] || { echo "add a '## $V — $(date +%F)' entry to CHANGELOG.md and commit" >&2; exit 1; }
git rev-parse -q --verify "refs/tags/v$V" >/dev/null && { echo "v$V is already tagged" >&2; exit 1; }
git push origin main
git tag -a "v$V" -m "Atelier $V" HEAD
git push origin "refs/tags/v$V"
echo "==> v$V pushed: GitHub builds and publishes it (about a minute)"
command -v gh >/dev/null && gh run watch --exit-status "$(gh run list --workflow release.yaml --limit 1 --json databaseId --jq '.[0].databaseId')" 2>/dev/null || true
echo "==> https://github.com/ne0r0mancer/atelier/releases/tag/v$V"
