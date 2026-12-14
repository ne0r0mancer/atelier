#!/bin/bash
# Once per machine that builds Atelier.app (a laptop or a CI runner): the Python venv and Sparkle.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="${ATELIER_BUILD_PYTHON:-$(command -v python3.12 || echo /opt/homebrew/bin/python3.12)}"
SPARKLE_VERSION=2.10.0
SPARKLE_SHA256=c2bf58aa8387266ac179357b1415d6f2635f044da8be41042af32425dae6da0c

if [ ! -x "$HERE/.venv/bin/python" ]; then
  "$PY" -m venv "$HERE/.venv"
fi
"$HERE/.venv/bin/python" -m pip install -q --upgrade pip
"$HERE/.venv/bin/python" -m pip install -q -r "$HERE/requirements.txt"

if [ ! -d "$HERE/vendor/sparkle/Sparkle.framework" ]; then
  mkdir -p "$HERE/vendor/sparkle"
  tgz="$HERE/vendor/Sparkle-$SPARKLE_VERSION.tar.xz"
  [ -f "$tgz" ] || curl -fsSL -o "$tgz" "https://github.com/sparkle-project/Sparkle/releases/download/$SPARKLE_VERSION/Sparkle-$SPARKLE_VERSION.tar.xz"
  echo "$SPARKLE_SHA256  $tgz" | shasum -a 256 -c - >/dev/null || { echo "Sparkle archive checksum mismatch" >&2; rm -f "$tgz"; exit 1; }
  tar -xf "$tgz" -C "$HERE/vendor/sparkle"
fi
echo "ready: $HERE/.venv ($("$HERE/.venv/bin/python" --version)), Sparkle $SPARKLE_VERSION"
