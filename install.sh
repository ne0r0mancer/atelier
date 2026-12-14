#!/bin/bash
# Atelier: install the board and the agents on this Mac, in one go.
#
#   curl -fsSL https://github.com/ne0r0mancer/atelier/releases/latest/download/install.sh | bash
#
# Options, as environment variables in front of `bash`:
#   ATELIER_PROJECTS=~/code   the folder that holds your projects (default ~/dev)
#   ATELIER_DIR=~/.atelier    where Atelier itself goes
#   ATELIER_REPO=…            install from this git URL instead of the latest release (developers)
#   ATELIER_PORT=8904         the board's port
# Run it again to update. Nothing is sent anywhere: the board listens on 127.0.0.1 only.
set -euo pipefail
T0=$(date +%s)

REPO="${ATELIER_REPO:-}"
RELEASES="${ATELIER_RELEASES_REPO:-ne0r0mancer/atelier}"
RELEASES_URL="${ATELIER_RELEASES_URL:-https://github.com/$RELEASES}"   # tests point it at a local server
DIR="${ATELIER_DIR:-$HOME/.atelier}"
PROJECTS="${ATELIER_PROJECTS:-$HOME/dev}"
PORT="${ATELIER_PORT:-8904}"

ok()   { printf '  \033[32m✓\033[0m %s\n' "$*"; }
step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
die()  { printf '\n  \033[31m✗\033[0m %s\n\n' "$*" >&2; exit 1; }

step "1/4  Checking this Mac"
[ "$(uname -s)" = Darwin ] || die "Atelier runs on macOS."
command -v git >/dev/null && command -v python3 >/dev/null \
  || die "git and Python 3 are needed: run  xcode-select --install  then run this again."
ok "git, Python 3"
command -v claude >/dev/null || [ -x "$HOME/.local/bin/claude" ] \
  || die "Claude Code is needed: https://claude.com/claude-code (install it, sign in, then run this again)."
ok "Claude Code"
command -v agtermctl >/dev/null || [ -x /opt/homebrew/bin/agtermctl ] || [ -x /usr/local/bin/agtermctl ] \
  || die "agterm is needed (each agent gets its own tab): https://github.com/umputun/agterm, then in agterm: Help > Install Command Line Tool."
ok "agterm"
if curl -fsS --max-time 2 "http://127.0.0.1:$PORT/api/state" >/dev/null 2>&1 && [ ! -f "$DIR/server.py" ]; then
  die "Something already answers on port $PORT. Pick another: ATELIER_PORT=8905 in front of bash."
fi

step "2/4  Getting Atelier"
if [ -d "$DIR/.git" ]; then
  git -C "$DIR" pull -q --ff-only && ok "updated $DIR (git)"
elif [ -n "$REPO" ] && [ ! -d "$DIR" ]; then
  git clone -q "$REPO" "$DIR" && ok "downloaded to $DIR (git)"
else
  # the latest release: the code archive, checked against SHA256SUMS; data/ (your cards) is kept on a reinstall
  url="$(curl -fsSIL -o /dev/null -w '%{url_effective}' "$RELEASES_URL/releases/latest")" \
    || die "can't reach $RELEASES_URL/releases"
  case "$url" in */tag/v*) V="${url##*/tag/v}" ;; *) die "no release yet on $RELEASES_URL/releases" ;; esac
  TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
  base="$RELEASES_URL/releases/download/v$V"
  curl -fsSL -o "$TMP/atelier.tar.gz" "$base/atelier-$V.tar.gz" && curl -fsSL -o "$TMP/SHA256SUMS" "$base/SHA256SUMS" \
    || die "download failed: $base"
  want="$(awk -v f="atelier-$V.tar.gz" '$2 == f {print $1}' "$TMP/SHA256SUMS")"
  [ -n "$want" ] && [ "$want" = "$(shasum -a 256 "$TMP/atelier.tar.gz" | awk '{print $1}')" ] \
    || die "the download doesn't match its checksum: nothing installed"
  tar -xzf "$TMP/atelier.tar.gz" -C "$TMP"
  mkdir -p "$DIR"
  rsync -a --checksum --delete --exclude /data/ --exclude /.previous/ "$TMP/atelier-$V/" "$DIR/"
  ok "Atelier $V in $DIR"
fi
ok "version $(cat "$DIR/VERSION")"

step "3/4  Settings and background jobs"
mkdir -p "$PROJECTS"
if [ -f "$HOME/.config/atelier/env" ]; then
  ok "keeping your settings (~/.config/atelier/env)"
else
  "$DIR/bin/atelier" init --projects "$PROJECTS" --port "$PORT" >/dev/null
  ok "projects folder: $PROJECTS"
fi
"$DIR/bin/atelier" install-board >/dev/null && ok "board (starts with the Mac)"
"$DIR/bin/atelier" install-agent >/dev/null && ok "agents (starts with the Mac), 'atelier' and 'board' commands, Claude skill"

step "4/4  Opening the board"
# the board answers (a shared board refuses 127.0.0.1 with 403: still up)
up() { [ "$(curl -s -o /dev/null -w '%{http_code}' --max-time 1 "http://127.0.0.1:$PORT/api/state")" != 000 ]; }
for _ in $(seq 1 30); do up && break; sleep 0.5; done
up || die "the board did not start: see ~/Library/Logs/${ATELIER_JOB_PREFIX:-com.atelier}.board.log"
URL="$("$DIR/bin/atelier" url)"
ok "board answering"
[ -n "${ATELIER_NO_OPEN:-}" ] || open -a Safari "$URL/" 2>/dev/null || open "$URL/"

cat <<EOF

  Done in $(( $(date +%s) - T0 )) s. Your board:  $URL/
  To keep it in your Dock like an app, open it in Safari, then File > Add to Dock (Fichier > Ajouter au Dock).
  Lost it? atelier open

  Put a card in "To do": an agent starts on it within seconds.
  Updates install themselves (checked every hour). By hand: atelier update (atelier version, atelier rollback)
  Other Macs: atelier share puts the board on your Tailscale network, then Réglages > Connecter une machine.
  Later: atelier status | atelier stop | atelier uninstall
  (open a new terminal first, or use $DIR/bin/atelier)

EOF
