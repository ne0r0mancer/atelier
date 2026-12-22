#!/usr/bin/env python3
"""Atelier: a kanban where each "To do" card is picked up by a Claude session. Stdlib only.

GET    /api/changelog             -> {version, text, releases}   (CHANGELOG.md, for Réglages › Nouveautés)
GET    /api/state                 -> {version, cards, settings, dispatchers, projects}
POST   /api/cards                 {title, details?, name?, project?, column?, claude?, model?} -> card
PATCH  /api/cards/<id>            {title?, name?, details?, project?, column?, needs_you?, session?, release?}
                                  name: the card's short name on the board (a few words). A dispatcher fills it in
                                  for long titles; "" keeps the card without one (and stops the automatic naming)
                                  release: the version tag a release put on the card ("v0.3.9"; "" removes it)
                                  norelease: true for a card with nothing to ship (research, an answer)
                                  pinned: true pins the card (stored as when), false unpins it
                                  model: the Claude model for its sessions (opus, sonnet, a full id); "" = the board's default
DELETE /api/cards/<id>
DELETE /api/machines/<id>         forget a machine
POST   /api/cards/<id>/comments   {text, who?, kind?, files?} -> card   (kind: note | question | done | reply;
                                   files: names of the card's attachments the message shows)
POST   /api/cards/<id>/move       {to} -> card   move a card in progress to another Mac (to "" cancels a pending move):
                                  its dispatcher stops the session and leaves the branch and the Claude conversation
                                  in the card's .handoff/ folder, the other Mac's dispatcher picks them up and resumes
POST   /api/cards/<id>/fork   {title?, details?, column?} -> the new card: a fork of card <id> with its history (project,
                                  labels, Claude command, model, attachments, thread). Its first session continues the original's
                                  Claude conversation (claude --resume --fork-session, dispatcher.py) on the Mac that holds
                                  it, and its agent branches off atelier/<id>. card.fork = {from, title, claude_id, cwd,
                                  machine}; the original lists it in card.forks
POST   /api/claim                 {host} -> oldest "todo" card for that machine (or for any machine) moved to "doing" (atomic), or 204
PUT    /api/settings              {paused?, max_parallel?, close_on_done?, integrations?, launchers?: {machine: launcher},
                                   claudes?: [command], claude_default?: command, model_default?: model, projects?: [name]}
                                  (model_default: the model new sessions start on, "" = Claude Code's own default)
                                  (close_on_done, true by default: the dispatcher closes a session once its card is Done)
                                  (projects: the projects you created; the page lists them and those with cards)
POST   /api/backup                back up the database now -> settings
POST   /api/update/check          check for a new release now -> {version, latest, checked, error}
POST   /api/update                update every Mac to the latest release (their dispatchers run `atelier update`)
POST   /api/labels/rename      {from, to} -> rename (or, with an empty "to", remove) a label on every card
POST   /api/projects/rename    {from, to} -> {cards, settings}: rename a project on every card and in settings.projects;
                                  an empty "to" deletes it (its cards become "Sans projet"). The ~/dev folder is untouched.
POST   /api/releases              {cards: [id], bump?: patch|minor|major, version?: "x.y.z"} -> [release card], one per
                                  project, in To do (version: exact semver, one project only, above the current one):
                                  an agent merges the cards' branches, publishes, then tags each card (PATCH release)
POST   /api/heartbeat             {host, label, projects, running, version, auth} (from each machine's dispatcher;
                                  auth: its Claude login {ok, cmd, expires, paused})
                                  -> {settings, version}
POST   /api/cards/<id>/files?path=REL[&who=agent]   raw body -> card + saved (its stored name)   attach a file (REL may be "dir/sub/f.png")
GET    /api/cards/<id>/files/<name>                  the file (a folder comes as a .zip)
DELETE /api/cards/<id>/files/<name>                  remove an attachment (.handoff: the move package)

Who wrote what comes from the Tailscale-User-Name header that `tailscale serve` sets;
agents send who="agent" explicitly.
"""
import io, ipaddress, json, mimetypes, os, re, shutil, sqlite3, subprocess, threading, time, urllib.request, uuid, zipfile


def _load_env(path=os.environ.get("ATELIER_ENV_FILE") or os.path.expanduser("~/.config/atelier/env")):
    """KEY=value lines from the Atelier config file; the real environment wins."""
    try:
        for line in open(path):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


_load_env()
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, unquote, urlparse

HERE = os.environ.get("ATELIER_ROOT") or os.path.dirname(os.path.abspath(__file__))  # the Mac app sets it
DATA = os.path.expanduser(os.environ.get("DATA") or os.environ.get("ATELIER_DATA") or os.path.join(HERE, "data", "board.db"))
# The cards live in SQLite. A *.json path (older setups) means the .db next to it; that JSON file,
# if still there, is imported on first start.
DB = os.path.splitext(DATA)[0] + ".db" if DATA.endswith(".json") else DATA
LEGACY = os.path.splitext(DB)[0] + ".json"
BACKUP_DIR = os.environ.get("ATELIER_BACKUP_DIR") or "~/Backups/Atelier"
PUBLIC = os.environ.get("ATELIER_PUBLIC") or os.path.join(HERE, "public")


def read_version():
    """This server's version: the VERSION file next to it (semver, see CHANGELOG.md), read at start."""
    try:
        with open(os.environ.get("ATELIER_VERSION_FILE") or os.path.join(HERE, "VERSION")) as f:
            return f.read().strip()[:40] or "?"
    except OSError:
        return "?"


VERSION = read_version()
FILES = os.path.join(os.path.dirname(DATA), "files")  # attachments: files/<card id>/<name>
MAX_UPLOAD = int(float(os.environ.get("ATELIER_MAX_UPLOAD_MB") or 200) * 1_000_000)
LOCK = threading.Lock()
COLUMNS = ("backlog", "todo", "doing", "done")
MACHINE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
LAUNCHERS = ("agterm", "terminal", "iterm", "tmux")  # where a machine opens agent sessions (dispatcher.py)
CLAUDE_CMD = re.compile(r"[A-Za-z0-9._/~-]{1,80}")  # the command that starts Claude Code: claude, claude-2, a path


def claude_cmd(x):
    """A Claude command as given, or "" (the default) when empty or unsafe."""
    x = str(x or "").strip()
    return x if CLAUDE_CMD.fullmatch(x) else ""


MODEL = re.compile(r"[A-Za-z0-9._-]{1,60}")  # a Claude model: an alias (opus, sonnet, haiku, fable) or a full id


def model_name(x):
    """A Claude model as given, or "" (the default) when empty or unsafe."""
    x = str(x or "").strip()
    return x if MODEL.fullmatch(x) else ""
# Who may use the board. Cards start Claude sessions on your machines, so this is not optional:
#   ATELIER_AUTH=none       no check: only for a board bound to 127.0.0.1 (the default compose file)
#   ATELIER_AUTH=tailscale  behind `tailscale serve`: only the Tailscale logins in ALLOWED_LOGINS
#                           (comma-separated); an empty list lets nobody in.
AUTH = os.environ.get("ATELIER_AUTH", "none").strip().lower()
ALLOWED = {x.strip().lower() for x in os.environ.get("ALLOWED_LOGINS", "").split(",") if x.strip()}
# Host names the board answers to: loopback, plus the host of ATELIER_URL (your ts.net name).
# Anything else is refused, in every mode (DNS rebinding: a page whose name points at this Mac).
LOOPBACK = {"127.0.0.1", "localhost", "[::1]"}
# the board's tailnet address once shared (atelier share), shown in Réglages > Connecter une machine
SHARED_URL = (os.environ.get("ATELIER_URL") or "").rstrip("/") if AUTH == "tailscale" else ""
PUBLIC_HOST = (urlparse(os.environ.get("ATELIER_URL") or "").hostname or "").lower()


SCHEMA = """
CREATE TABLE IF NOT EXISTS cards (id TEXT PRIMARY KEY, col TEXT, updated INTEGER, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""
META = ("settings", "dispatchers", "projects")
BACKUP_NAME = re.compile(r"atelier-\d{4}-\d{2}-\d{2}-\d{6}\.db")
BACKUP_EVERY = {"day": 86400, "week": 7 * 86400}
_db = None
_snap = {}  # what the database holds, as stored: save() writes only what changed since load()


def dumps(v):
    return json.dumps(v, ensure_ascii=False, separators=(",", ":"))


def db():
    """The board's SQLite database (one connection, always used under LOCK). Created on first use,
    filled from the old JSON file when there is one (kept, renamed *.migrated)."""
    global _db
    if _db is None:
        os.makedirs(os.path.dirname(DB) or ".", exist_ok=True)
        con = sqlite3.connect(DB, check_same_thread=False, isolation_level=None)
        con.executescript(SCHEMA)
        empty = not con.execute("SELECT 1 FROM cards LIMIT 1").fetchone() and not con.execute("SELECT 1 FROM meta LIMIT 1").fetchone()
        if empty and os.path.isfile(LEGACY):
            with open(LEGACY) as f:
                old = json.load(f)
            with con:
                con.execute("BEGIN")
                for c in old.get("cards", []):
                    con.execute("INSERT OR REPLACE INTO cards VALUES (?,?,?,?)", (c["id"], c.get("column"), c.get("updated", 0), dumps(c)))
                for k in META:
                    if k in old:
                        con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, dumps(old[k])))
            os.replace(LEGACY, LEGACY + ".migrated")
            print(f"Migrated {len(old.get('cards', []))} cards from {LEGACY} to {DB}", flush=True)
        _db = con
    return _db


LANG = ["en"]  # the board's language (settings.lang: "en" or "fr"), as of the last load()


def tr(en, fr):
    """A text for the person using the board, in its language."""
    return fr if LANG[0] == "fr" else en


def load():
    global _snap
    con = db()
    meta = {k: v for k, v in con.execute("SELECT key, value FROM meta")}
    rows = con.execute("SELECT id, body FROM cards ORDER BY rowid").fetchall()
    _snap = {"cards": dict(rows), **meta}
    d = {k: json.loads(v) for k, v in meta.items() if k in META}
    d["cards"] = [json.loads(b) for _, b in rows]
    d.setdefault("settings", {"paused": False, "max_parallel": 10})
    d["settings"].setdefault("integrations", {"smalt": False})
    d["settings"].setdefault("close_on_done", True)
    b = d["settings"].setdefault("backup", {})
    for k, v in (("enabled", False), ("every", "day"), ("dir", ""), ("keep", 7)):
        b.setdefault(k, v)
    b["default_dir"] = BACKUP_DIR
    d.setdefault("dispatchers", {})
    d.setdefault("projects", [])
    LANG[0] = "fr" if d["settings"].get("lang") == "fr" else "en"
    return d


def save(d):
    """Write the cards and settings that changed since load(), in one transaction."""
    con, old = db(), _snap.get("cards", {})
    d["settings"].get("backup", {}).pop("default_dir", None)
    with con:
        con.execute("BEGIN")
        seen = set()
        for c in d["cards"]:
            seen.add(c["id"])
            body = dumps(c)
            if old.get(c["id"]) != body:
                con.execute("INSERT INTO cards VALUES (?,?,?,?) ON CONFLICT(id) DO UPDATE SET col=excluded.col, "
                            "updated=excluded.updated, body=excluded.body", (c["id"], c.get("column"), c.get("updated", 0), body))
        for cid in set(old) - seen:
            con.execute("DELETE FROM cards WHERE id=?", (cid,))
        for k in META:
            v = dumps(d.get(k))
            if _snap.get(k) != v:
                con.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (k, v))
    d["settings"].get("backup", {})["default_dir"] = BACKUP_DIR
    _snap.update({"cards": {c["id"]: dumps(c) for c in d["cards"]}, **{k: dumps(d.get(k)) for k in META}})


def backup_now(d):
    """Copy the database into the backup folder (SQLite online backup) and keep the newest N copies.
    Only files named atelier-YYYY-MM-DD-HHMMSS.db are ever deleted. Called under LOCK; saves d."""
    b = d["settings"]["backup"]
    folder = os.path.expanduser(b.get("dir") or BACKUP_DIR)
    try:
        if not os.path.isabs(folder):
            raise ValueError(tr("the folder must be an absolute path", "le dossier doit être un chemin absolu"))
        os.makedirs(folder, exist_ok=True)
        name = time.strftime("atelier-%Y-%m-%d-%H%M%S.db")
        dest = sqlite3.connect(os.path.join(folder, name + ".tmp"))
        try:
            db().backup(dest)
        finally:
            dest.close()
        os.replace(os.path.join(folder, name + ".tmp"), os.path.join(folder, name))
        files = os.listdir(folder)
        old = sorted(f for f in files if BACKUP_NAME.fullmatch(f))[:-max(1, int(b.get("keep") or 7))]
        old += [f for f in files if f.endswith(".db.tmp") and BACKUP_NAME.fullmatch(f[:-4]) and f != name + ".tmp"]
        for f in old:  # older copies, and any copy left half-written by a crash
            os.remove(os.path.join(folder, f))
        b.update(last=now(), last_file=os.path.join(folder, name), error="")
        b.pop("failed", None)
    except Exception as e:
        b.update(error=f"{type(e).__name__}: {e}"[:300], failed=now())
    save(d)
    return b


# The latest release, checked every 10 minutes, so the board can offer the update (Mettre à jour: every Mac updates).
RELEASES_URL = os.environ.get("ATELIER_RELEASES_URL") or "https://github.com/" + (os.environ.get("ATELIER_RELEASES_REPO") or "ne0r0mancer/atelier")
LATEST = ""
LATEST_CHECKED = [0, ""]  # [when the last check ended, its error ("" when it worked)]


def check_latest():
    """Ask the releases repo for its latest version now (HEAD on /releases/latest follows the redirect to the tag).
    Returns the error, or "" when it worked."""
    global LATEST
    err = ""
    try:
        req = urllib.request.Request(RELEASES_URL + "/releases/latest", method="HEAD", headers={"User-Agent": "atelier"})
        with urllib.request.urlopen(req, timeout=15) as r:
            m = re.search(r"/tag/v(\d+\.\d+\.\d+)$", r.geturl())
            if m:
                LATEST = m.group(1)
            else:
                err = tr("no release published", "aucune release publiée")
    except Exception as e:
        err = f"{type(e).__name__}: {e}"[:200]
        try:  # a python.org Python without its certificates (CERTIFICATE_VERIFY_FAILED): ask curl, it uses the system's
            out = subprocess.run(["curl", "-fsSIL", "-o", "/dev/null", "-w", "%{url_effective}", "--max-time", "15",
                                  RELEASES_URL + "/releases/latest"], capture_output=True, text=True, timeout=20).stdout
            m = re.search(r"/tag/v(\d+\.\d+\.\d+)$", out.strip())
            if m:
                LATEST, err = m.group(1), ""
        except Exception:
            pass
    LATEST_CHECKED[:] = [now(), err]
    return err


def latest_loop():
    while True:
        check_latest()
        time.sleep(600)


def backup_loop():
    """Automatic backups (off by default): every day or week, checked every 10 minutes.
    After a failure it waits an hour before trying again."""
    while True:
        try:
            with LOCK:
                d = load()
                b = d["settings"]["backup"]
                due = (b.get("last") or 0) + BACKUP_EVERY.get(b.get("every"), 86400)
                if b.get("enabled") and now() >= due and now() - (b.get("failed") or 0) >= 3600:
                    backup_now(d)
        except Exception as e:
            print("backup:", e, flush=True)
        time.sleep(600)


def now():
    return int(time.time())


def clean(s, n):
    return str(s or "").strip()[:n]


def labels(v):
    out = []
    for x in v if isinstance(v, list) else []:
        x = clean(x, 30)
        if x and x.lower() not in [o.lower() for o in out]:
            out.append(x)
    return out[:10]


BUMPS = {"patch": "1.2.3 → 1.2.4", "minor": "1.2.3 → 1.3.0", "major": "1.2.3 → 2.0.0"}  # what each bump does
SEMVER = re.compile(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
                    r"(?:-((?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*)(?:\.(?:0|[1-9]\d*|\d*[A-Za-z-][0-9A-Za-z-]*))*))?"
                    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?")  # semver.org 2.0.0, without a leading v


def semver_key(v):
    """Sort key for a semver string: precedence per semver.org (a pre-release sorts below its release)."""
    m = SEMVER.fullmatch(v)
    pre = [(0, int(x), "") if x.isdigit() else (1, 0, x) for x in m.group(4).split(".")] if m.group(4) else None
    return tuple(map(int, m.groups()[:3])), (1,) if pre is None else (0, pre)


def bumped(cur, bump):
    a, b, c = map(int, cur.split("."))
    return {"major": f"{a + 1}.0.0", "minor": f"{a}.{b + 1}.0", "patch": f"{a}.{b}.{c + 1}"}[bump]


def login_info(a):
    """A dispatcher's Claude login (heartbeat "auth"): ok True / False / None (unknown), the command it checked,
    and the cards it holds on the login screen."""
    a = a if isinstance(a, dict) else {}
    ok = a.get("ok")
    return {"ok": ok if isinstance(ok, bool) else None,
            "cmd": a.get("cmd") if CLAUDE_CMD.fullmatch(str(a.get("cmd") or "")) else "",
            "expires": clean(a.get("expires"), 40),
            "paused": [x for x in (a.get("paused") or [])[:50] if isinstance(x, str) and re.fullmatch(r"[0-9a-f]{6,32}", x)]
            if isinstance(a.get("paused"), list) else []}


def tailscale_ips():
    """This Mac's Tailscale addresses ([] without Tailscale): how the board tells which Mac a browser is on."""
    for t in ("tailscale", "/usr/local/bin/tailscale", "/opt/homebrew/bin/tailscale",
              "/Applications/Tailscale.app/Contents/MacOS/Tailscale"):
        try:
            out = subprocess.run([t, "ip"], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            continue
        ips = [x for x in out.stdout.split() if tailnet_ip(x)] if out.returncode == 0 else []
        if ips:  # the App Store app's CLI can print "The Tailscale GUI failed to start" with status 0 under launchd
            return ips[:4]
    try:  # no working CLI: the tailnet addresses on this Mac's interfaces
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return list(dict.fromkeys(x.split("%")[0] for x in re.findall(r"inet6? (\S+)", out) if tailnet_ip(x.split("%")[0])))[:4]


def tailnet_ip(x):
    """A Tailscale address: 100.64.0.0/10 or fd7a:115c:a1e0::/48."""
    try:
        a = ipaddress.ip_address(x)
    except ValueError:
        return False
    return a in ipaddress.ip_network("100.64.0.0/10") or a in ipaddress.ip_network("fd7a:115c:a1e0::/48")


_OWN = []


def OWN_IPS():
    """The board's own Tailscale addresses, read once (kept empty in Docker: no Tailscale there)."""
    if not _OWN:
        _OWN.append(tailscale_ips())
    return _OWN[0]


def current_versions(d):
    """{project: "x.y.z"}: the highest version any machine reports for each project. Git is the source of truth:
    each dispatcher reads the project's VERSION file and its vX.Y.Z tags, local and on origin."""
    out = {}
    for x in d["dispatchers"].values():
        for p, v in (x.get("versions") or {}).items():
            if SEMVER.fullmatch(v) and (p not in out or semver_key(v) > semver_key(out[p])):
                out[p] = v
    return out


def new_card(d, title, details, project, col, who, host=None, claude=None, labs=None, model=None):
    """A new card, added to d["cards"] (not saved)."""
    c = {"id": uuid.uuid4().hex[:8], "title": title,
         "details": (details or "")[:12000], "project": clean(project, 80),
         "host": host if host and host in d["dispatchers"] else "",
         "claude": claude_cmd(claude), "model": model_name(model), "labels": labels(labs),
         "column": col, "needs_you": False, "session": {}, "comments": [],
         "who": who, "created": now(), "updated": now(), "moved": now(),
         "history": [{"col": col, "at": now()}]}
    d["cards"].append(c)
    return c


def safe_rel(rel):
    """A relative path made of plain segments ("dir/sub/f.png"), or None."""
    parts = [x.strip() for x in str(rel or "").replace("\\", "/").split("/") if x.strip()]
    if not parts or len(parts) > 12 or any(x in (".", "..") or x.startswith(".") and len(parts) == 1 or "\0" in x or len(x) > 120 for x in parts):
        return None
    return "/".join(parts)


def card_dir(cid):
    return os.path.join(FILES, cid)


TEXT = {".md", ".markdown", ".txt", ".text", ".log", ".csv", ".tsv", ".yml", ".yaml", ".toml", ".ini", ".cfg", ".conf",
        ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx", ".swift", ".kt", ".java", ".go", ".rs", ".rb", ".php", ".c", ".h", ".cpp", ".m",
        ".sh", ".zsh", ".fish", ".sql", ".css", ".scss", ".xml", ".diff", ".patch", ".srt", ".vtt", ".tex", ".rst", ".org"}
IMAGE = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".heic", ".heif", ".avif", ".bmp", ".svg")


def scan(c):
    """The card's attachments, read from disk (top-level entries; a folder counts its files)."""
    old = {f["name"]: f for f in c.get("files") or []}
    base, out = card_dir(c["id"]), []
    try:
        names = sorted(os.listdir(base), key=lambda n: os.path.getmtime(os.path.join(base, n)))
    except OSError:
        names = []
    for n in names:
        full = os.path.join(base, n)
        if n.startswith(".") or os.path.islink(full):
            continue
        if os.path.isdir(full):
            sizes = [os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(full) for f in fs]
            e = {"name": n, "dir": True, "size": sum(sizes), "count": len(sizes)}
        else:
            e = {"name": n, "size": os.path.getsize(full), "image": n.lower().endswith(IMAGE)}
        e["at"] = (old.get(n) or {}).get("at") or int(os.path.getmtime(full))
        e["who"] = (old.get(n) or {}).get("who") or ""
        out.append(e)
    c["files"] = out


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body=None):
        b = json.dumps(body, ensure_ascii=False).encode() if body is not None else b""
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if n > 200_000:
            raise ValueError("too big")
        return json.loads(self.rfile.read(n) or b"{}")

    def here(self, d):
        """The machine id of the Mac the browser is on, "" when unknown (a phone, a Mac without a dispatcher).
        `tailscale serve` passes the caller's tailnet address in X-Forwarded-For; each dispatcher reports its own.
        A direct call on 127.0.0.1 comes from the board's own Mac."""
        ip = (self.headers.get("X-Forwarded-For") or "").split(",")[0].strip() or self.client_address[0]
        ips = set(OWN_IPS()) if ip in ("127.0.0.1", "::1", "localhost") else {ip}
        return next((h for h, x in d["dispatchers"].items() if ips & set(x.get("ips") or [])), "")

    def who(self):
        n = unquote(self.headers.get("Tailscale-User-Name") or "").strip()
        if len(n) < 3:
            n = unquote(self.headers.get("Tailscale-User-Login") or "").split("@")[0]
        return n[:40] or "moi"

    def denied(self):
        # Another site open in your browser must not drive the board (a card starts an agent):
        # writes need the X-Atelier header, which a cross-site page can't send without a CORS
        # preflight we never grant; an Origin, when sent, must be the board's own.
        host = (self.headers.get("Host") or "").lower()
        origin = (self.headers.get("Origin") or "").lower()
        name = host.rsplit(":", 1)[0] if not host.startswith("[") else host.split("]")[0] + "]"
        if name not in LOOPBACK and (AUTH == "none" or name != PUBLIC_HOST):
            self.send(403, {"error": tr("host refused", "hôte refusé")})
            return True
        if origin and origin.split("://", 1)[-1] != host:
            self.send(403, {"error": tr("origin refused", "origine refusée")})
            return True
        if self.command not in ("GET", "HEAD") and self.headers.get("X-Atelier") != "1":
            self.send(403, {"error": tr("missing X-Atelier header", "en-tête X-Atelier manquant")})
            return True
        if AUTH == "none":
            return False
        login = unquote(self.headers.get("Tailscale-User-Login") or "").lower()
        if AUTH != "tailscale" or login not in ALLOWED:  # fail closed: unknown mode or login
            self.send(403, {"error": tr("for the owner only", "réservé au propriétaire")})
            return True
        return False

    def route(self):
        p = self.path.split("?")[0].rstrip("/")
        m = re.fullmatch(r"/api/cards/([0-9a-f]{6,32})(/comments)?", p)
        self.move = (re.fullmatch(r"/api/cards/([0-9a-f]{6,32})/move", p) or [None, None])[1]
        self.fork = (re.fullmatch(r"/api/cards/([0-9a-f]{6,32})/fork", p) or [None, None])[1]
        self.machine = (re.fullmatch(r"/api/machines/([a-z0-9-]{1,40})", p) or [None, None])[1]
        f = re.fullmatch(r"/api/cards/([0-9a-f]{6,32})/files(?:/(.+))?", p)
        self.files = (f.group(1), unquote(f.group(2) or "")) if f else None
        return p, (m.group(1) if m else None), bool(m and m.group(2))

    def static(self):
        """The page itself (public/), when the board runs without nginx."""
        rel = unquote(self.path.split("?")[0]).lstrip("/") or "index.html"
        full = os.path.realpath(os.path.join(PUBLIC, rel))
        if not full.startswith(os.path.realpath(PUBLIC) + os.sep) or not os.path.isfile(full):
            return self.send(404, {"error": "not found"})
        types = {".html": "text/html; charset=utf-8", ".json": "application/json", ".svg": "image/svg+xml",
                 ".png": "image/png", ".js": "text/javascript", ".css": "text/css"}
        with open(full, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", types.get(os.path.splitext(full)[1], "application/octet-stream"))
        self.send_header("Cache-Control", "no-cache")
        self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.denied():
            return
        if not self.path.startswith("/api/"):
            return self.static()
        p, _, _ = self.route()
        if p == "/api/state":
            with LOCK:
                d = load()
                return self.send(200, {"version": VERSION, "latest": LATEST, "latest_checked": LATEST_CHECKED[0], "releases": RELEASES_URL + "/releases", "shared_url": SHARED_URL, **d, "here": self.here(d),
                                       "versions": current_versions(d)})  # {project: current version}, for Livrer
        if p == "/api/changelog":  # Réglages › Nouveautés: what changed in each version, up to this one
            try:
                with open(os.environ.get("ATELIER_CHANGELOG_FILE") or os.path.join(HERE, "CHANGELOG.md"), encoding="utf-8") as f:
                    text = f.read(400_000)
            except OSError:
                text = ""
            return self.send(200, {"version": VERSION, "text": text, "releases": RELEASES_URL + "/releases"})
        if self.files and self.files[1]:
            return self.send_file(*self.files)
        self.send(404, {"error": "not found"})

    def send_file(self, cid, rel):
        rel = safe_rel(rel)
        base = os.path.realpath(card_dir(cid))
        full = os.path.realpath(os.path.join(base, rel or ""))
        if not rel or not full.startswith(base + os.sep) or not os.path.exists(full):
            return self.send(404, {"error": "not found"})
        name = os.path.basename(full)
        if os.path.isdir(full):  # a folder: zipped on the fly
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
                for r, _, fs in os.walk(full):
                    for f in fs:
                        z.write(os.path.join(r, f), os.path.relpath(os.path.join(r, f), os.path.dirname(full)))
            body, ctype, name, inline = buf.getvalue(), "application/zip", name + ".zip", False
        else:
            body = None
            ext = os.path.splitext(name)[1].lower()
            # Markdown, code, logs, CSV…: shown as UTF-8 text, never offered as a download nobody can open.
            ctype = "text/plain; charset=utf-8" if ext in TEXT else mimetypes.guess_type(name)[0] or "application/octet-stream"
            if ctype in ("text/html", "application/json", "image/svg+xml"):
                ctype += "; charset=utf-8"
            inline = ctype.startswith(("image/", "text/", "video/", "audio/", "application/json", "application/pdf"))
        if "dl=1" in (self.path.split("?", 1) + [""])[1].split("&"):  # the Télécharger button
            inline = False
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body) if body is not None else os.path.getsize(full)))
        self.send_header("Content-Disposition", f"{'inline' if inline else 'attachment'}; filename*=UTF-8''{quote(name)}")
        # Uploaded content never runs as a page of the board (an .html or .svg could carry script).
        # A PDF is the exception: Chrome refuses to show one under a sandbox policy, and its viewer runs no script of the file.
        self.send_header("Content-Security-Policy", "default-src 'none'; object-src 'self'" if ctype == "application/pdf" else
                         "sandbox; default-src 'none'; img-src 'self' data:; media-src 'self'; style-src 'unsafe-inline'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "private, max-age=3600")
        self.end_headers()
        if body is not None:
            self.wfile.write(body)
        else:
            with open(full, "rb") as f:
                shutil.copyfileobj(f, self.wfile)

    def upload(self, cid):
        q = parse_qs(urlparse(self.path).query)
        rel = safe_rel((q.get("path") or [""])[0])
        n = int(self.headers.get("Content-Length") or -1)
        if not rel:
            return self.send(400, {"error": tr("invalid file name", "nom de fichier invalide")})
        if n < 0 or n > MAX_UPLOAD:
            return self.send(413, {"error": tr(f"file too big (max {MAX_UPLOAD // 1_000_000} MB)", f"fichier trop gros (max {MAX_UPLOAD // 1_000_000} Mo)")})
        with LOCK:
            if not any(c["id"] == cid for c in load()["cards"]):
                return self.send(404, {"error": "not found"})
        base = card_dir(cid)
        if "/" not in rel:  # a single file never replaces another one (pasted screenshots share names)
            stem, ext = os.path.splitext(rel)
            i = 2
            while os.path.exists(os.path.join(base, rel)):
                rel = f"{stem} {i}{ext}"; i += 1
        full = os.path.join(base, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        tmp = os.path.join(base, f".up-{uuid.uuid4().hex[:8]}")
        try:
            with open(tmp, "wb") as f:
                left = n
                while left > 0:
                    chunk = self.rfile.read(min(left, 1 << 20))
                    if not chunk:
                        raise ValueError("upload cut short")
                    f.write(chunk); left -= len(chunk)
            os.replace(tmp, full)
        except Exception:
            try:
                os.remove(tmp)
            except OSError:
                pass
            return self.send(400, {"error": tr("upload cut short", "envoi interrompu")})
        who = "agent" if (q.get("who") or [""])[0] == "agent" else self.who()
        top = rel.split("/")[0]
        with LOCK:
            d = load()
            c = next((c for c in d["cards"] if c["id"] == cid), None)
            if not c:
                return self.send(404, {"error": "not found"})
            if not any(f["name"] == top for f in c.get("files") or []):
                c.setdefault("files", []).append({"name": top, "who": who, "at": now()})
            scan(c)
            c["updated"] = now()
            save(d)
            return self.send(201, {**c, "saved": top})  # saved: the name it got (a taken name gets " 2")

    def do_POST(self):
        if self.denied():
            return
        p, cid, comments = self.route()
        if self.files and not self.files[1]:
            return self.upload(self.files[0])
        try:
            b = self.body()
        except Exception:
            return self.send(400, {"error": "bad json"})
        if p == "/api/update/check":  # Vérifier les mises à jour: the network call stays outside the lock
            err = check_latest()
            return self.send(200, {"version": VERSION, "latest": LATEST, "checked": LATEST_CHECKED[0], "error": err})
        with LOCK:
            d = load()
            if self.move:
                return self.move_card(d, self.move, b)
            if self.fork:
                return self.fork_card(d, self.fork, b)
            if p == "/api/cards":
                full = clean(b.get("title"), 8000)
                if not full:
                    return self.send(400, {"error": tr("title required", "titre requis")})
                details = clean(b.get("details"), 8000)
                title = full
                if len(full) > 120:  # a dictated paragraph: short title, the whole text in the details
                    cut = full[:100].rsplit(" ", 1)[0]
                    title = cut + "…"
                    details = full + ("\n\n" + details if details else "")
                col = b.get("column") if b.get("column") in COLUMNS else "backlog"
                c = new_card(d, title, details, b.get("project"), col, self.who(), b.get("host"), b.get("claude"), b.get("labels"),
                             b.get("model"))
                if clean(b.get("name"), 60):
                    c["name"] = clean(b.get("name"), 60)
                save(d)
                return self.send(201, c)
            if cid and comments:
                c = next((c for c in d["cards"] if c["id"] == cid), None)
                if not c:
                    return self.send(404, {"error": "not found"})
                text = clean(b.get("text"), 8000)
                # Attachments the message points at (already uploaded to the card): shown in the message.
                have = {f["name"] for f in c.get("files") or []}
                refs = [n for n in dict.fromkeys(clean(x, 255) for x in (b.get("files") if isinstance(b.get("files"), list) else [])[:50]) if n in have]
                if not text and not refs:
                    return self.send(400, {"error": tr("text required", "texte requis")})
                kind = b.get("kind") if b.get("kind") in ("note", "question", "done", "reply") else "note"
                who = clean(b.get("who"), 40) or self.who()
                m = {"id": uuid.uuid4().hex[:8], "who": who, "agent": who == "agent",
                     "kind": kind, "text": text, "at": now(), "delivered": who == "agent"}
                if refs:
                    m["files"] = refs
                c["comments"].append(m)
                if kind == "question":
                    c["needs_you"] = True
                elif who != "agent":
                    c["needs_you"] = False
                c["updated"] = now()
                save(d)
                return self.send(201, c)
            if p == "/api/claim":
                if d["settings"].get("paused"):
                    return self.send(204)
                host = clean(b.get("host"), 40)
                todo = sorted((c for c in d["cards"] if c["column"] == "todo" and (c.get("host") or "") in ("", host)),
                              key=lambda c: c.get("moved", 0))
                if not todo:
                    return self.send(204)
                c = todo[0]
                c.setdefault("history", []).append({"col": "doing", "at": now()})
                old = c.get("session") or {}  # started before: its dispatcher closes that session first
                prev = {k: old[k] for k in ("agterm", "tmux", "machine") if old.get(k)}
                c.update(column="doing", moved=now(), updated=now(), needs_you=False,
                         session={"status": "starting", "claimed": now(), "machine": host,
                                  **({"prev": prev} if prev.get("agterm") or prev.get("tmux") else {})})
                save(d)
                return self.send(200, c)
            if p == "/api/update":  # Mettre à jour: every Mac's dispatcher runs `atelier update` on its next tick
                d["settings"]["update_at"] = now()
                save(d)
                return self.send(200, d["settings"])
            if p == "/api/backup":  # back up now, whatever the schedule
                backup_now(d)
                return self.send(200, d["settings"])
            if p == "/api/labels/rename":  # {from, to}: on every card; empty "to" removes the label
                src, dst = clean(b.get("from"), 30), clean(b.get("to"), 30)
                if not src:
                    return self.send(400, {"error": tr("from required", "from requis")})
                n = 0
                for c in d["cards"]:
                    ls = c.get("labels") or []
                    if any(x.lower() == src.lower() for x in ls):
                        c["labels"] = labels([dst if x.lower() == src.lower() else x for x in ls if dst or x.lower() != src.lower()])
                        n += 1
                save(d)
                return self.send(200, {"cards": n})
            if p == "/api/projects/rename":  # {from, to}: the project on every card and in settings; empty "to" deletes it
                src, dst = clean(b.get("from"), 80), clean(b.get("to"), 80).strip("/")
                if not src:
                    return self.send(400, {"error": tr("from required", "from requis")})
                if dst and ("/" in dst or dst.startswith(".")):
                    return self.send(400, {"error": tr("a folder name, without /", "un nom de dossier, sans /")})
                n = 0
                for c in d["cards"]:
                    if (c.get("project") or "") == src:
                        c.update(project=dst, updated=now())
                        n += 1
                ps = d["settings"].get("projects") or []
                d["settings"]["projects"] = sorted({x for x in ps if x != src} | ({dst} if dst and src in ps else set()), key=str.lower)
                save(d)
                return self.send(200, {"cards": n, "settings": d["settings"]})
            if p == "/api/releases":  # {cards, bump}: one release card per project, in To do
                bump = b.get("bump") if b.get("bump") in BUMPS else "patch"
                exact = clean(b.get("version"), 60).lstrip("v")
                if exact and not SEMVER.fullmatch(exact):
                    return self.send(400, {"error": tr(f"“{exact}” is not a semver version (x.y.z, e.g. 1.4.0 or 2.0.0-rc.1)",
                                                  f"« {exact} » n’est pas une version semver (x.y.z, ex. 1.4.0 ou 2.0.0-rc.1)")})
                ids = [x for x in b.get("cards") or [] if isinstance(x, str)][:100]
                picked = [c for c in d["cards"] if c["id"] in ids]
                busy = {x for r in d["cards"] if r.get("kind") == "release" and r["column"] != "done" and not r.get("archived")
                        for x in r.get("cards") or []}
                if not picked:
                    return self.send(400, {"error": tr("no card", "aucune carte")})
                for c in picked:
                    why = (tr("is not in Done", "n’est pas dans Done") if c["column"] != "done" else
                           tr(f"is already shipped ({c['release']})", f"est déjà livrée ({c['release']})") if c.get("release") else
                           tr("is a release", "est une release") if c.get("kind") == "release" else
                           tr("is marked no release", "est marquée sans release") if c.get("norelease") else
                           tr("has no project", "n’a pas de projet") if not c.get("project") else
                           tr("is already in a release in progress", "est déjà dans une release en cours") if c["id"] in busy else "")
                    if why:
                        return self.send(400, {"error": tr(f"“{c['title'][:60]}” {why}", f"« {c['title'][:60]} » {why}")})
                projs, cur = list(dict.fromkeys(c["project"] for c in picked)), current_versions(d)
                if exact and len(projs) > 1:
                    return self.send(400, {"error": tr("an exact version is for one project only", "une version précise ne vaut que pour un seul projet")})
                if exact and projs[0] in cur and semver_key(exact) <= semver_key(cur[projs[0]]):
                    return self.send(400, {"error": tr(f"{exact} does not come after {cur[projs[0]]}, the current version of {projs[0]}",
                                                  f"{exact} ne vient pas après {cur[projs[0]]}, la version actuelle de {projs[0]}")})
                out = []
                for proj in projs:
                    cs = [c for c in picked if c["project"] == proj]
                    hosts = {(c.get("session") or {}).get("machine") or c.get("host") or "" for c in cs}
                    host = hosts.pop() if len(hosts) == 1 else ""  # the branches live on the Mac that made them
                    n = len(cs)
                    v = exact or (bumped(cur[proj], bump) if proj in cur else "")
                    if LANG[0] == "fr":
                        how = ("choisie à la main" if exact else f"{bump} depuis {cur[proj]}") if v else f"{bump} ({BUMPS[bump]})"
                        details = (f"Livrer {'cette carte' if n == 1 else f'ces {n} cartes'} du projet {proj} "
                                   f"en une release. Version : {v or 'suivante'}, {how}.\n\n"
                                   + "\n".join(f"- #{c['id']} {c['title']} : branche `atelier/{c['id']}`" for c in cs)
                                   + "\n\nCette carte demande explicitement de merger ces branches dans main, de pousser, "
                                     "de publier la release et de poser son tag sur les cartes : suis la partie "
                                     "« Release card » du skill board-task.")
                    else:
                        how = ("picked by hand" if exact else f"{bump} from {cur[proj]}") if v else f"{bump} ({BUMPS[bump]})"
                        details = (f"Ship {'this card' if n == 1 else f'these {n} cards'} of the project {proj} "
                                   f"in one release. Version: {v or 'next'}, {how}.\n\n"
                                   + "\n".join(f"- #{c['id']} {c['title']}: branch `atelier/{c['id']}`" for c in cs)
                                   + "\n\nThis card explicitly asks to merge these branches into main, push, "
                                     "publish the release and put its tag on the cards: follow "
                                     "“Release card” in the board-task skill.")
                    r = new_card(d, f"Release {proj}{' ' + v if v else ''} · {n} {tr('card', 'carte')}{'s' if n > 1 else ''}", details,
                                 proj, "todo", self.who(), host, None, None)
                    r.update(kind="release", cards=[c["id"] for c in cs], bump=bump, version=v)
                    out.append(r)
                save(d)
                return self.send(201, out)
            if p == "/api/heartbeat":
                host = clean(b.get("host"), 40).lower()
                if not MACHINE_ID.fullmatch(host):
                    return self.send(400, {"error": "bad machine id"})
                d["dispatchers"][host] = {"at": now(), "label": clean(b.get("label"), 40) or host,
                                          "smalt": bool(b.get("smalt")),
                                          "smalt_version": b.get("smalt_version") if re.fullmatch(r"\d+(\.\d+){1,3}", str(b.get("smalt_version") or "")) else "",
                                          "ips": [clean(x, 45) for x in (b.get("ips") or [])[:4] if isinstance(x, str)],
                                          "version": clean(b.get("version"), 40),
                                          "launchers": [x for x in (b.get("launchers") or []) if x in LAUNCHERS],
                                          "launcher": b.get("launcher") if b.get("launcher") in LAUNCHERS else "",
                                          "claude": b.get("claude") if CLAUDE_CMD.fullmatch(str(b.get("claude") or "")) else "",
                                          "running": b.get("running") if isinstance(b.get("running"), list) else [],
                                          "auth": login_info(b.get("auth")),
                                          "projects": [clean(x, 80) for x in (b.get("projects") or [])[:300]],
                                          "versions": {clean(p, 80): v for p, v in (b.get("versions") or {}).items()
                                                       if isinstance(v, str) and SEMVER.fullmatch(v)} if isinstance(b.get("versions"), dict) else {}}
                d["projects"] = sorted({p for x in d["dispatchers"].values() for p in x.get("projects", [])})
                save(d)
                return self.send(200, {"settings": d["settings"], "version": VERSION})
        self.send(404, {"error": "not found"})

    def fork_card(self, d, cid, b):
        """A new card that starts where card <cid> is: same project, labels, Claude command, model and attachments, its thread
        copied (marked "forked", already delivered), and card.fork for the dispatcher, which continues the original's
        Claude conversation in a new one on the Mac that holds it (the original keeps its own)."""
        o = next((c for c in d["cards"] if c["id"] == cid), None)
        if not o:
            return self.send(404, {"error": "not found"})
        if o.get("kind") == "release":
            return self.send(400, {"error": tr("a release card cannot be forked", "une carte de release ne se forke pas")})
        title = clean(b.get("title"), 200) or o["title"]
        details = clean(b.get("details"), 8000)
        col = b.get("column") if b.get("column") in ("backlog", "todo") else "backlog"
        s = o.get("session") or {}
        machine = s.get("machine") or o.get("host") or ""
        c = new_card(d, title, details, o.get("project"), col, self.who(), machine or None, o.get("claude"), o.get("labels"),
                     o.get("model"))
        c["fork"] = {"from": o["id"], "title": o.get("name") or o["title"], "at": now(),
                     "claude_id": s.get("claude_id") or "", "cwd": s.get("cwd") or "", "machine": machine}
        c["comments"] = [{**m, "id": uuid.uuid4().hex[:8], "delivered": True, "forked": o["id"]} for m in o.get("comments") or []]
        src = card_dir(o["id"])
        if os.path.isdir(src):  # the attachments, minus a move's .handoff package
            shutil.copytree(src, card_dir(c["id"]), ignore=lambda _, names: [n for n in names if n.startswith(".")],
                            dirs_exist_ok=True)
            scan(c)
        o["forks"] = [*o.get("forks", []), c["id"]][-50:]
        save(d)
        return self.send(201, c)

    def move_card(self, d, cid, b):
        """Move a card in progress to another Mac (session.move, see dispatcher.py: send_away, receive).
        requested -> packing (the Mac running it) -> ready (package on the board, card.host = target)
        -> unpacking -> done (the target resumed it); failed at any step, with the error."""
        c = next((c for c in d["cards"] if c["id"] == cid), None)
        if not c:
            return self.send(404, {"error": "not found"})
        s = c.setdefault("session", {})
        mv = s.get("move") or {}
        to = clean(b.get("to"), 40)
        st = mv.get("status")
        if not to:  # cancel: only before the first Mac has started packing
            if st in ("packing", "unpacking") or (st in ("ready", "failed") and mv.get("packaged")):
                return self.send(409, {"error": tr("the move has already left: pick a machine to finish it", "le déplacement est déjà parti : choisis une machine pour le finir")})
            s.pop("move", None)
        elif to not in d["dispatchers"]:
            return self.send(400, {"error": tr("unknown machine", "machine inconnue")})
        elif st in ("packing", "unpacking"):
            return self.send(409, {"error": tr("move in progress", "déplacement en cours")})
        elif st in ("ready", "failed") and mv.get("packaged"):  # the package is on the board: (re)send it anywhere
            c["host"] = to
            mv.update(to=to, status="ready", at=now(), error="")
            s["move"] = mv
        else:
            src = s.get("machine") or c.get("host") or ""
            if c.get("column") != "doing" or not s.get("claude_id"):
                return self.send(400, {"error": tr("only a card in progress can change machine", "seule une carte en cours peut changer de machine")})
            if to == src:
                return self.send(400, {"error": tr("the card already runs on this machine", "la carte tourne déjà sur cette machine")})
            s["move"] = {"to": to, "from": src, "at": now(), "by": self.who(), "status": "requested"}
        c["updated"] = now()
        save(d)
        return self.send(200, c)

    def do_PATCH(self):
        if self.denied():
            return
        p, cid, _ = self.route()
        if not cid:
            return self.send(404, {"error": "not found"})
        try:
            b = self.body()
        except Exception:
            return self.send(400, {"error": "bad json"})
        with LOCK:
            d = load()
            c = next((c for c in d["cards"] if c["id"] == cid), None)
            if not c:
                return self.send(404, {"error": "not found"})
            if "host" in b and (b["host"] == "" or b["host"] in d["dispatchers"]):
                c["host"] = b["host"]
            if "claude" in b:
                c["claude"] = claude_cmd(b["claude"])
            if "model" in b:
                c["model"] = model_name(b["model"])
            for k, n in (("title", 200), ("name", 60), ("details", 8000), ("project", 80)):
                if k in b:
                    c[k] = clean(b[k], n)
            if b.get("column") in COLUMNS and b["column"] != c["column"]:
                c["column"] = b["column"]
                c["moved"] = now()
                c.setdefault("history", []).append({"col": b["column"], "at": now()})
                if b["column"] in ("backlog", "todo"):
                    c["needs_you"] = False
            if "labels" in b:
                c["labels"] = labels(b["labels"])
            if "release" in b:  # the version a release shipped the card in; "" takes it back
                tag = clean(b["release"], 40)
                if tag:  # released: when (a tag's date, for cards tagged afterwards), else now
                    at = b.get("released")
                    c.update(release=tag, released=int(at) if isinstance(at, (int, float)) and 0 < at <= now() else now())
                else:
                    c.pop("release", None)
                    c.pop("released", None)
            if "norelease" in b:
                if b["norelease"]:
                    c["norelease"] = True
                else:
                    c.pop("norelease", None)
            if "needs_you" in b:
                c["needs_you"] = bool(b["needs_you"])
            if "pinned" in b:  # pinned by you: always in view at the top of the board; the value is when
                if b["pinned"]:
                    c["pinned"] = c.get("pinned") or now()
                else:
                    c.pop("pinned", None)
            if "archived" in b:
                c["archived"] = now() if b["archived"] else 0
            if isinstance(b.get("session"), dict):
                c["session"] = {**c.get("session", {}), **b["session"]}
            if isinstance(b.get("delivered"), list):
                for m in c["comments"]:
                    if m["id"] in b["delivered"]:
                        m["delivered"] = True
            if set(b) != {"pinned"}:  # pinning is not a change to the task
                c["updated"] = now()
            save(d)
            return self.send(200, c)

    def do_PUT(self):
        if self.denied():
            return
        p, _, _ = self.route()
        if p != "/api/settings":
            return self.send(404, {"error": "not found"})
        try:
            b = self.body()
        except Exception:
            return self.send(400, {"error": "bad json"})
        with LOCK:
            d = load()
            if "paused" in b:
                d["settings"]["paused"] = bool(b["paused"])
            if "max_parallel" in b:
                d["settings"]["max_parallel"] = max(1, min(20, int(b["max_parallel"])))
            if "close_on_done" in b:
                d["settings"]["close_on_done"] = bool(b["close_on_done"])
            if b.get("lang") in ("en", "fr"):  # the board's language, for every device and the dispatchers' notes
                d["settings"]["lang"] = b["lang"]
                LANG[0] = b["lang"]
            if isinstance(b.get("integrations"), dict) and "smalt" in b["integrations"]:
                d["settings"]["integrations"]["smalt"] = bool(b["integrations"]["smalt"])
            if isinstance(b.get("launchers"), dict):  # {machine: launcher}; "" = automatic
                ls = d["settings"].setdefault("launchers", {})
                for host, kind in b["launchers"].items():
                    if not MACHINE_ID.fullmatch(str(host)):
                        continue
                    if kind in LAUNCHERS:
                        ls[host] = kind
                    elif not kind:
                        ls.pop(host, None)
            if isinstance(b.get("claudes"), list):  # the Claude commands offered on new cards
                cmds = []
                for x in b["claudes"][:10]:
                    x = str(x or "").strip()
                    if not CLAUDE_CMD.fullmatch(x):
                        return self.send(400, {"error": tr("invalid Claude command: letters, digits, . _ / ~ - only", "commande Claude invalide : lettres, chiffres, . _ / ~ - seulement")})
                    if x not in cmds:
                        cmds.append(x)
                d["settings"]["claudes"] = cmds
            if isinstance(b.get("projects"), list):  # the projects created by hand (Projets › + Projet)
                d["settings"]["projects"] = sorted({x for x in (clean(x, 80) for x in b["projects"][:300])
                                                    if x and "/" not in x and not x.startswith(".")}, key=str.lower)
            if "claude_default" in b:
                d["settings"]["claude_default"] = claude_cmd(b["claude_default"])
            if "model_default" in b:
                m = str(b["model_default"] or "").strip()
                if m and not MODEL.fullmatch(m):
                    return self.send(400, {"error": tr("invalid model: letters, digits, . _ - only", "modèle invalide : lettres, chiffres, . _ - seulement")})
                d["settings"]["model_default"] = m
            cmds = d["settings"].get("claudes") or []
            if cmds and d["settings"].get("claude_default") not in cmds:
                d["settings"]["claude_default"] = cmds[0]
            if isinstance(b.get("backup"), dict):
                bk, nb = d["settings"]["backup"], b["backup"]
                if "enabled" in nb:
                    bk["enabled"] = bool(nb["enabled"])
                    bk.pop("failed", None)
                if nb.get("every") in BACKUP_EVERY:
                    bk["every"] = nb["every"]
                if "dir" in nb:
                    bk["dir"] = clean(nb["dir"], 500)
                    bk.pop("failed", None)
                if str(nb.get("keep", "")).isdigit():
                    bk["keep"] = max(1, min(365, int(nb["keep"])))
            save(d)
            return self.send(200, d["settings"])

    def do_DELETE(self):
        if self.denied():
            return
        p, cid, _ = self.route()
        with LOCK:
            d = load()
            if self.files and self.files[1] == ".handoff":  # a move's package, once the target Mac has it
                shutil.rmtree(os.path.join(card_dir(self.files[0]), ".handoff"), ignore_errors=True)
                return self.send(204)
            if self.files:
                c = next((c for c in d["cards"] if c["id"] == self.files[0]), None)
                rel = safe_rel(self.files[1])
                if not c or not rel or "/" in rel:
                    return self.send(404, {"error": "not found"})
                full = os.path.join(card_dir(c["id"]), rel)
                if os.path.isdir(full) and not os.path.islink(full):
                    shutil.rmtree(full, ignore_errors=True)
                elif os.path.lexists(full):
                    os.remove(full)
                scan(c)
                c["updated"] = now()
                save(d)
                return self.send(200, c)
            if self.machine:  # forget a machine (it comes back by itself if its dispatcher still runs)
                if d["dispatchers"].pop(self.machine, None) is None:
                    return self.send(404, {"error": "not found"})
                save(d)
                return self.send(204)
            n = len(d["cards"])
            d["cards"] = [c for c in d["cards"] if c["id"] != cid]
            if len(d["cards"]) == n:
                return self.send(404, {"error": "not found"})
            save(d)
            if cid:
                shutil.rmtree(card_dir(cid), ignore_errors=True)
            return self.send(204)


def main():
    with LOCK:
        db()
    bind = os.environ.get("ATELIER_BIND", "127.0.0.1")
    port = int(os.environ.get("ATELIER_PORT") or os.environ.get("PORT") or "8904")
    if AUTH == "none" and bind not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("ATELIER_AUTH=none only on 127.0.0.1: set ATELIER_AUTH=tailscale to listen on " + bind)
    print(f"Atelier {VERSION} board on http://{bind}:{port} (auth: {AUTH})", flush=True)
    srv = ThreadingHTTPServer((bind, port), H)
    threading.Thread(target=backup_loop, daemon=True).start()
    threading.Thread(target=latest_loop, daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
