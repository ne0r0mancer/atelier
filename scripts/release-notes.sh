#!/usr/bin/env bash
# The CHANGELOG.md entry of one version, without its heading: the notes of its GitHub release.
#   scripts/release-notes.sh 0.3.0
set -euo pipefail
V="${1:?usage: scripts/release-notes.sh x.y.z}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
awk -v v="$V" '
  /^## / { if (on) exit; on = ($2 == v) ; next }
  on' "$ROOT/CHANGELOG.md" | sed -e '/./,$!d' | sed -e ':a' -e '/^\n*$/{$d;N;ba' -e '}'
