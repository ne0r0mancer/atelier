#!/usr/bin/env bash
# Publish a version as a GitHub release of the repository.
# Run by GitHub Actions (.github/workflows/release.yaml) when scripts/ship.sh pushes the tag vX.Y.Z.
#
#   scripts/publish.sh x.y.z          needs the tag vX.Y.Z on GitHub, and GH_TOKEN (or gh logged in) that can write the repository
#   DRY_RUN=1 scripts/publish.sh x.y.z   build dist/ and print what would be published, publish nothing
#
# The release vX.Y.Z carries:
#   atelier-x.y.z.tar.gz      the code, for the one-line install and `atelier update` (no git, no access to the code repo)
#   atelier.tar.gz            the same, under a fixed name: …/releases/latest/download/atelier.tar.gz
#   install.sh                the one-line installer (…/releases/latest/download/install.sh)
#   SHA256SUMS                checked by install.sh and `atelier update` before anything is replaced
# with the CHANGELOG.md entry as its notes. No DMG: Atelier installs with the one-line script (docs/plans/auto-update.md,
# option A). The release is created on the tag vX.Y.Z, which must already be pushed.
set -euo pipefail
V="${1:?usage: scripts/publish.sh x.y.z}"
[[ "$V" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || { echo "version must be x.y.z" >&2; exit 1; }
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
REPO="${ATELIER_RELEASES_REPO:-ne0r0mancer/atelier}"
cd "$ROOT"

[ "$(cat VERSION)" = "$V" ] || { echo "VERSION says $(cat VERSION), not $V: bump it and commit" >&2; exit 1; }
NOTES="$(scripts/release-notes.sh "$V")"
[ -n "$NOTES" ] || { echo "no '## $V' entry in CHANGELOG.md" >&2; exit 1; }

OUT="$ROOT/dist" && rm -rf "$OUT" && mkdir -p "$OUT"
# the code at HEAD, as installed in ~/.atelier (.gitattributes export-ignore leaves out CI and app-build files)
git archive --format=tar.gz --prefix="atelier-$V/" -o "$OUT/atelier-$V.tar.gz" HEAD
cp "$OUT/atelier-$V.tar.gz" "$OUT/atelier.tar.gz"
cp install.sh "$OUT/"
(cd "$OUT" && shasum -a 256 "atelier-$V.tar.gz" atelier.tar.gz install.sh > SHA256SUMS)
printf '%s\n' "$NOTES" > "$OUT/notes.md"
cat >> "$OUT/notes.md" <<NOTES

---
**Install** (Mac): \`curl -fsSL https://github.com/$REPO/releases/latest/download/install.sh | bash\`
**Update**: \`atelier update\` (each Mac also checks every hour).
NOTES

if [ -n "${DRY_RUN:-}" ]; then
  echo "would publish v$V on $REPO:"; ls -l "$OUT"; echo; cat "$OUT/notes.md"; exit 0
fi

if gh release view "v$V" -R "$REPO" >/dev/null 2>&1; then
  echo "v$V is already on $REPO" >&2; exit 1
fi
gh release create "v$V" -R "$REPO" --verify-tag --title "Atelier $V" --notes-file "$OUT/notes.md" --latest \
  "$OUT/atelier-$V.tar.gz" "$OUT/atelier.tar.gz" "$OUT/install.sh" "$OUT/SHA256SUMS"
echo "==> https://github.com/$REPO/releases/tag/v$V"
# GitHub's /releases/latest redirect lags a minute or two: wait for it, so "released" means `atelier update` sees it
for _ in $(seq 1 36); do
  case "$(curl -fsSIL -o /dev/null -w '%{url_effective}' --max-time 10 "https://github.com/$REPO/releases/latest")" in
    */tag/v"$V") echo "==> live: installs and updates now get $V"; break ;;
  esac; sleep 5
done
