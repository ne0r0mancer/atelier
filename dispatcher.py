#!/usr/bin/env python3
"""Atelier dispatcher: one per machine that runs agents (launchd), no AI, no tokens while idle.

Every few seconds:
  - sends a heartbeat (this machine's id and name, projects under ATELIER_PROJECTS, running cards);
  - for each card in progress: mirrors the last terminal lines to the card, types the
    user's new comments into the Claude session, notices sessions that were closed;
  - moves a card in progress to another Mac when asked on the board (send_away here, receive there);
  - while not paused and under max_parallel: claims the oldest "To do" card and opens
    a terminal session running Claude on it (bin/run-card): an agterm tab, or tmux, alone or shown
    in Terminal.app / iTerm (the launcher, chosen per machine in Réglages).
Stop it: `atelier stop` (or the Pause switch on the board).
Settings come from the environment, or ~/.config/atelier/env (KEY=value lines):
  ATELIER_URL       the board, e.g. https://<host>.<tailnet>.ts.net/board   (default http://127.0.0.1:8904)
  ATELIER_MACHINE   this machine's id on the board (lowercase, dashes; default: from the host name)
  ATELIER_MACHINE_LABEL  its display name (default: the Mac's computer name)
  ATELIER_PROJECTS  the folder holding your projects (default ~/dev)
"""
import calendar, glob, io, ipaddress, json, os, pwd, re, shutil, socket, subprocess, sys, tarfile, tempfile, time, urllib.parse, urllib.request, uuid



def load_env(path=os.environ.get("ATELIER_ENV_FILE") or os.path.expanduser("~/.config/atelier/env")):
    """KEY=value lines from the config file; the real environment wins."""
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    except OSError:
        pass


load_env()


def computer_name():
    try:
        return subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return socket.gethostname().split(".")[0]


BASE = (os.environ.get("ATELIER_URL") or os.environ.get("BOARD_URL") or "http://127.0.0.1:8904").rstrip("/")
DEV = os.path.expanduser(os.path.expandvars(os.environ.get("ATELIER_PROJECTS") or os.environ.get("DEV_ROOT") or "~/dev"))
AGT = os.environ.get("AGTERMCTL") or shutil.which("agtermctl") or "/opt/homebrew/bin/agtermctl"
HERE = os.environ.get("ATELIER_ROOT") or os.path.dirname(os.path.abspath(__file__))  # the Mac app sets it
RUN = os.path.join(HERE, "bin", "run-card")
WORKSPACE = "Atelier"
# The command that starts Claude Code for a card (an alias or a second install, e.g. claude-2):
# the card's choice, else the board's default (Réglages), else ATELIER_CLAUDE, else claude.
CLAUDE_SAFE = re.compile(r"[A-Za-z0-9._/~-]{1,80}")
CLAUDE_DEFAULT = (os.environ.get("ATELIER_CLAUDE") or "claude").strip()
CLAUDE = CLAUDE_DEFAULT  # the board's default, set each tick
# The model a card's sessions run on (claude --model): the card's choice, else the board's default (Réglages),
# else none (Claude Code's own default). Aliases (opus, sonnet…) or full ids, plain characters only.
MODEL_SAFE = re.compile(r"[A-Za-z0-9._-]{1,60}")
MODEL = ""  # the board's default, set each tick
# Which machine this is. A card either names one, or leaves it open to whichever machine is free.
HOST = re.sub(r"[^a-z0-9-]+", "-", (os.environ.get("ATELIER_MACHINE") or os.environ.get("ATELIER_HOST")
                                   or socket.gethostname().split(".")[0]).lower()).strip("-")[:40] or "mac"
LABEL = (os.environ.get("ATELIER_MACHINE_LABEL") or computer_name() or HOST)[:40]
LANG = "en"  # the board's language (settings.lang), for what this dispatcher writes on cards; what it types to agents stays as is


def tr(en, fr):
    return fr if LANG == "fr" else en
TICK = 5
LIVE = ("starting", "running")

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


def smalt_version():
    """The installed Smalt's version ("" without Smalt, or when unreadable). From 0.1.41 Smalt opens
    smalt://session links, and sends one for a session on the paired Mac there (Talk to another Mac):
    the board offers « Parler » from this Mac for a card running on another one only then."""
    try:
        import plistlib
        with open("/Applications/Smalt.app/Contents/Info.plist", "rb") as f:
            v = str(plistlib.load(f).get("CFBundleShortVersionString") or "")
        return v if re.fullmatch(r"\d+(\.\d+){1,3}", v) else ""
    except Exception:
        return ""


IPS = []  # this Mac's Tailscale addresses, re-read every 10 minutes (refresh_ips)
_ips_at = 0.0


def refresh_ips():
    global _ips_at
    if time.time() - _ips_at > 600:
        _ips_at = time.time()
        IPS[:] = tailscale_ips()
OPEN = LIVE + ("finished",)  # its tab may still be open: `board done` sets "finished" while Claude still runs


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/json", "X-Atelier": "1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
        return json.loads(raw) if raw else None


def agt(*args):
    env = {k: v for k, v in os.environ.items() if not k.startswith("AGTERM_")}
    env["HOME"] = pwd.getpwuid(os.getuid()).pw_dir  # agterm's socket is in the real home
    r = subprocess.run([AGT, *args], capture_output=True, text=True, timeout=15, env=env)
    if r.returncode:
        raise RuntimeError(f"agtermctl {args[:2]}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout



def session_name(card, limit=32):
    """The card's session name, the same on the agterm tab, in Claude and on Smalt's pill (`board show` prints it):
    "#" + 4 characters of the id + the title's first words, cut at a word, never mid-word."""
    words, out = re.sub(r"[^\w\-]", " ", card.get("title") or "").replace("_", " ").split(), ""
    for w in words:
        if len(out) + len(w) + 1 > limit:
            break
        out = f"{out} {w}".strip()
    return f"#{card['id'][:4]} {out or (words[0][:limit] if words else card['id'][:8])}"

def board_env(card=None):
    """Prefix that hands the agent this dispatcher's board URL, so its `board` CLI talks to the board
    that gave it the card (not whatever ~/.config/atelier/env says), and the Claude command to run.
    Only plain characters reach agterm's command line."""
    env = f"ATELIER_URL={BASE} " if re.fullmatch(r"https?://[A-Za-z0-9.:/_-]+", BASE) else ""
    cmd = str((card or {}).get("claude") or "")
    cmd = cmd if CLAUDE_SAFE.fullmatch(cmd) else CLAUDE
    if CLAUDE_SAFE.fullmatch(cmd) and cmd != "claude":
        env += f"ATELIER_CLAUDE={cmd} "
    model = card_model(card or {})
    if model:
        env += f"ATELIER_MODEL={model} "
    return f"/usr/bin/env {env}" if env else ""


SHELLS = {"zsh", "bash", "fish", "sh", "login"}


def bare_shell(tab):
    """Nothing runs in this agterm tab but its shell (agterm then gives no foreground command)."""
    fg = tab.get("foreground")
    if tab.get("realized") is False:  # not started yet: agterm may still run something in it
        return False
    return not fg or (os.path.basename(fg[0]).lstrip("-") in SHELLS and all(a.startswith("-") for a in fg[1:]))


def agterm_sessions():
    """The live sessions in the Atelier workspace (the only ones we ever type into): id -> {name, bare}."""
    tabs = {}
    windows = json.loads(agt("window", "list", "--json")).get("result", {}).get("windows", [])
    for w in [w for w in windows if w.get("open")] or [{"id": "active"}]:
        try:
            tree = json.loads(agt("tree", "--json", "--window", w["id"])).get("result", {}).get("tree", {})
        except Exception:
            continue
        for ws in tree.get("workspaces", []):
            if ws.get("name") != WORKSPACE:
                continue
            for s in ws.get("sessions", []):
                tabs[s["id"].lower()] = {"name": s.get("name") or "", "bare": bare_shell(s)}
    return tabs


def active_session():
    try:
        tree = json.loads(agt("tree", "--json")).get("result", {}).get("tree", {})
        for ws in tree.get("workspaces", []):
            for s in ws.get("sessions", []):
                if s.get("active"):
                    return s["id"]
    except Exception:
        pass
    return None


# Where agent sessions run. "agterm": a tab in agterm. The others need no agterm: the session lives in
# tmux (which lets us read the screen and type into it, like agtermctl), and "terminal" / "iterm"
# also open a Terminal.app / iTerm window attached to it; "tmux" stays in the background
# (`tmux attach -t atelier-<card>` to look). Chosen per machine in Réglages, or ATELIER_LAUNCHER.
LAUNCHERS = ("agterm", "terminal", "iterm", "tmux")
TMUX = os.environ.get("ATELIER_TMUX") or shutil.which("tmux") or next(
    (p for p in ("/opt/homebrew/bin/tmux", "/usr/local/bin/tmux") if os.access(p, os.X_OK)), "/opt/homebrew/bin/tmux")
TMUX_PREFIX = "atelier-"
KEYS = {"\n": "Enter", "\x1b": "Escape", "\x1b[B": "Down"}  # what tend() types, as tmux key names
LAUNCHER = "agterm"  # this tick's choice (set in tick)


def tmux(*args):
    env = {k: v for k, v in os.environ.items() if k not in ("TMUX", "TMUX_PANE")}
    r = subprocess.run([TMUX, *args], capture_output=True, text=True, timeout=15, env=env)
    if r.returncode:
        raise RuntimeError(f"tmux {args[0]}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def tmux_sessions():
    """Names of our tmux sessions (atelier-<card>); none when no tmux server is running."""
    try:
        out = tmux("list-sessions", "-F", "#{session_name}")
    except RuntimeError as e:
        if "no server running" in str(e) or "error connecting" in str(e):
            return set()
        raise
    return {n.strip().lower() for n in out.splitlines() if n.startswith(TMUX_PREFIX)}


def available_launchers():
    out = ["agterm"] if os.access(AGT, os.X_OK) else []
    if os.access(TMUX, os.X_OK):
        out.append("terminal")
        if os.path.isdir("/Applications/iTerm.app"):
            out.append("iterm")
        out.append("tmux")
    return out


def pick_launcher(settings):
    """This machine's launcher: Réglages, else ATELIER_LAUNCHER, else the first one installed."""
    avail = available_launchers()
    for want in ((settings.get("launchers") or {}).get(HOST), os.environ.get("ATELIER_LAUNCHER")):
        if want in avail:
            return want
        if want and getattr(pick_launcher, "warned", None) != want:  # once, not every tick
            pick_launcher.warned = want
            log(f"launcher {want} is not installed here, using {(avail or ['agterm'])[0]}")
    return (avail or ["agterm"])[0]


def family(s):
    """Which terminal holds a card's session: 'tmux' (terminal, iterm, tmux) or 'agterm'."""
    return "tmux" if s.get("tmux") else "agterm"


def sid_of(s):
    return (s.get("tmux") or s.get("agterm") or "").lower()


def term_text(s, lines=60):
    """The session's screen: its last `lines` lines, or everything (lines=None)."""
    if family(s) == "agterm":
        return agt("session", "text", "--target", sid_of(s), *(["--lines", str(lines)] if lines else ["--all"]))
    out = tmux("capture-pane", "-p", "-J", "-t", f"={sid_of(s)}:", "-S", f"-{lines}" if lines else "-")
    rows = out.rstrip("\n ").splitlines()
    return "\n".join(rows[-lines:] if lines else rows)


def term_type(s, text):
    if family(s) == "agterm":
        return agt("session", "type", "--target", sid_of(s), text)
    target = f"={sid_of(s)}:"
    if text in KEYS:
        return tmux("send-keys", "-t", target, KEYS[text])
    body, enter = (text[:-1], True) if text.endswith("\n") else (text, False)
    if body:
        tmux("send-keys", "-t", target, "-l", "--", body)
    if enter:
        time.sleep(0.3)  # let Claude Code take the text in before Enter
        tmux("send-keys", "-t", target, "Enter")


def open_window(kind, name):
    """A Terminal.app or iTerm window attached to the tmux session (the session runs without it)."""
    if kind not in ("terminal", "iterm") or not re.fullmatch(r"[a-z0-9-]+", name) or not re.fullmatch(r"[\w./-]+", TMUX):
        return
    cmd = f"{TMUX} attach -t ={name}"
    script = (f'tell application "Terminal" to do script "{cmd}"' if kind == "terminal" else
              f'tell application "iTerm" to create window with default profile command "{cmd}"')
    try:  # the first time, macOS asks whether the dispatcher may control Terminal / iTerm
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)
        err = r.stderr.strip() if r.returncode else ""
    except subprocess.TimeoutExpired:
        err = "no answer (is macOS asking for permission?)"
    if err:  # the session runs anyway; "Parler" on the card tries the window again
        log(f"could not open a {kind} window for {name}:", err)


def term_focus(s):
    """Bring the card's session in front of the user (the "Parler" button)."""
    if family(s) == "agterm":
        agt("session", "select", "--target", sid_of(s))
        subprocess.run(["open", "-a", "agterm"], timeout=10)
        return
    kind = s.get("launcher")
    if kind not in ("terminal", "iterm"):
        return  # background tmux: nothing to show
    if not tmux("list-clients", "-t", f"={sid_of(s)}").strip():
        open_window(kind, sid_of(s))
    subprocess.run(["open", "-a", "Terminal" if kind == "terminal" else "iTerm"], timeout=10)


WORKTREE = re.compile(r"-atelier-[0-9a-f]{8}$")


def projects():
    try:
        return sorted(n for n in os.listdir(DEV)  # not the cards' worktrees (<repo>-atelier-<card id>)
                      if not n.startswith(".") and not WORKTREE.search(n) and os.path.isdir(os.path.join(DEV, n)))
    except OSError:
        return []


FINAL = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")  # a release version, no -rc or +build
_versions = [0, {}, ()]  # read at, {project: version}, the board's release tags then (a new one: read again now)
_remote_tags = {}  # repo: (checked at, ["v1.2.3", …]): the tags on its origin, read at most every 10 minutes


def remote_tags(repo):
    """The vX.Y.Z tags on the repo's origin, so a release published from another Mac counts here too, before this
    checkout fetches. Read-only (git ls-remote), never prompts; [] when offline or without origin."""
    at, tags = _remote_tags.get(repo, (0, []))
    if time.time() - at < 600:
        return tags
    try:
        r = subprocess.run(["git", "-C", repo, "ls-remote", "--tags", "--refs", "origin", "v[0-9]*"],
                           capture_output=True, text=True, timeout=15,
                           env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_SSH_COMMAND": "ssh -o BatchMode=yes"})
        tags = [ln.split("refs/tags/", 1)[1] for ln in r.stdout.splitlines() if "refs/tags/" in ln] if r.returncode == 0 else tags
    except (OSError, subprocess.TimeoutExpired):
        pass
    _remote_tags[repo] = (time.time(), tags)
    return tags


def project_versions(cards, every=()):
    """{project: "x.y.z"}: the current version of each project with Done cards not released yet, so the board can
    offer the next one. The highest of its VERSION file and its vX.Y.Z tags, local or on origin. Read at most once
    a minute (origin every 10, and right after a release lands on the board)."""
    shipped = tuple(sorted({(c.get("project") or "", c["release"]) for c in every or cards if c.get("release")}))
    if shipped != _versions[2]:
        _versions[0] = 0
        _remote_tags.clear()
    if time.time() - _versions[0] < 60:
        return _versions[1]
    out = {}
    for p in {c.get("project") for c in cards if c["column"] == "done" and not c.get("release") and c.get("project")}:
        repo, found = os.path.join(DEV, p), []
        try:
            found.append(open(os.path.join(repo, "VERSION")).read().strip())
        except OSError:
            pass
        r = subprocess.run(["git", "-C", repo, "tag", "-l", "v[0-9]*"], capture_output=True, text=True)
        found += r.stdout.split() if r.returncode == 0 else []
        found += remote_tags(repo) if r.returncode == 0 else []
        vs = [tuple(map(int, m.groups())) for m in (FINAL.fullmatch(v) for v in found) if m]
        if vs:
            out[p] = ".".join(map(str, max(vs)))
    _versions[:] = [time.time(), out, shipped]
    return out


MSGS = os.path.expanduser("~/.cache/atelier")


def launch(card, resume_text=None, cwd=None):
    """New session (agterm tab or tmux) running Claude on the card; with resume_text, reopen the card's own
    Claude conversation (fixed session id) and hand it the user's feedback. cwd: a folder under ~/dev to use."""
    if not re.fullmatch(r"[0-9a-f]{6,32}", card["id"]):
        raise ValueError("bad card id")
    s = card.get("session") or {}
    want_cwd = cwd
    proj = card.get("project") or ""
    ok = re.fullmatch(r"[\w.-]+", proj) and not proj.startswith(".") and os.path.isdir(os.path.join(DEV, proj))
    cwd = os.path.join(DEV, proj) if ok else DEV
    if resume_text and s.get("cwd"):  # the session's own folder, only if it is a plain folder under ~/dev
        real, dev = os.path.realpath(s["cwd"]), os.path.realpath(DEV)
        if re.fullmatch(r"[\w./-]+", real) and (real == dev or real.startswith(dev + "/")) and os.path.isdir(real):
            cwd = real
    if want_cwd:
        cwd = want_cwd
    prev = s.get("prev") or {}
    if not resume_text and prev.get("machine") == HOST and sid_of(prev):
        stop_session(prev)  # started again from To do: its former session would stay open, with no card to close it
    claude_id = s.get("claude_id") if resume_text else str(uuid.uuid4())
    if not re.fullmatch(r"[0-9a-f-]{36}", claude_id or ""):
        raise ValueError("no Claude session id to resume")
    extra = ""
    fork = None if resume_text or want_cwd else fork_source(card)
    if fork:  # a fork's first session: a copy of the original's conversation, in the folder it ran in
        cwd, src = fork
        resume_text = f"/board-task {card['id']}"
    if resume_text:  # the text goes through a file, never through a command line
        os.makedirs(MSGS, exist_ok=True)
        msg = os.path.join(MSGS, f"{card['id']}.msg")
        with open(msg, "w") as f:
            f.write(resume_text)
        extra = f" {msg}" + (f" {src}" if fork else "")
    # One name everywhere (agterm tab, Claude session, Smalt pill): "#734d Pièces jointes sur les cartes".
    # Only safe characters reach agterm's command line: the words travel joined by "_" (run-card turns them back).
    name = session_name(card)
    command = f"{board_env(card)}{RUN} {card['id']} {cwd} {name[6:].replace(' ', '_')} {claude_id}{extra}"
    kind = LAUNCHER
    if kind == "agterm":
        prev = active_session()
        out = agt("session", "new", "--json", "--cwd", cwd, "--workspace-name", WORKSPACE,
                  "--create-workspace", "--name", name, "--command", command)
        sid = json.loads(out).get("result", {}).get("id")
        if prev:  # session new focuses the new tab: give the user their tab back
            try:
                agt("session", "select", "--target", prev)
            except Exception:
                pass
        where = {"agterm": sid, "tmux": ""}
    else:
        sid = TMUX_PREFIX + card["id"][:8]
        tmux("new-session", "-d", "-s", sid, "-c", cwd, "-x", "200", "-y", "50", command)
        open_window(kind, sid)
        where = {"agterm": "", "tmux": sid}
    patch = {"session": {"status": "running", "launcher": kind, **where, "cwd": cwd, "claude_id": claude_id,
                         "tail": "", "remote": "", "prev": None, "opened": int(time.time()), **({"started": int(time.time())} if fork or not resume_text else {})}}
    if resume_text:
        patch["column"] = "doing"
    api("PATCH", f"/api/cards/{card['id']}", patch)
    if (card.get("fork") or {}).get("claude_id") and not fork and not want_cwd and not s.get("claude_id"):
        note(card["id"], tr(f"Conversation of #{card['fork'].get('from', '')[:4]} not found on this Mac: "
                            "new session, the agent starts from the copied thread.",
                            f"Conversation de #{card['fork'].get('from', '')[:4]} introuvable sur ce Mac : "
                            "nouvelle session, l’agent part du fil copié."))
    log("forked from " + fork[1] if fork else "resumed" if resume_text else "launched",
        card["id"], card["title"], "in", cwd, "->", sid)


def fork_source(card):
    """(folder, Claude session id) of the conversation a forked card continues, when this Mac holds it: the original
    card's session id and the folder it ran in, a plain folder under ~/dev. None otherwise (the new session then
    starts from the copied thread)."""
    f = card.get("fork") or {}
    src, cwd = f.get("claude_id") or "", f.get("cwd") or ""
    if (card.get("session") or {}).get("claude_id") or not re.fullmatch(r"[0-9a-f-]{36}", src) or not cwd:
        return None  # once the fork has its own conversation, feedback resumes that one
    real, dev = os.path.realpath(cwd), os.path.realpath(DEV)
    if not (re.fullmatch(r"[\w./-]+", real) and (real == dev or real.startswith(dev + "/")) and os.path.isdir(real)):
        return None
    convs = [os.path.join(h, "projects", project_dir_name(real), src + ".jsonl") for h in claude_homes()]
    return (real, src) if any(os.path.isfile(x) for x in convs) else None


CHROME = re.compile(r"^[\s─━│┃╭╮╰╯┌┐└┘├┤┬┴┼═║▔▁]*$|[█░]{4,}|auto mode|shift\+tab|esc to interrupt|^\s*❯\s*$|\(\d+s · .*tokens")


def readable(text):
    """Claude Code's screen without the TUI chrome: no box lines, status bar, empty prompt or spinner."""
    out = []
    for line in text.splitlines():
        line = line.rstrip()
        if CHROME.search(line):
            continue
        line = re.sub(r"[─━]{3,}.*$", "", line).rstrip()  # titled rule: "──── card title ─"
        if not line and (not out or not out[-1]):
            continue
        out.append(line)
    return "\n".join(out).strip()


OPTION = re.compile(r"^\s*(?:❯\s*)?(\d)\.\s+(.+?)\s*$")
FOOT = re.compile(r"esc to (cancel|exit)", re.I)  # a dialog's last line: "Enter to confirm · Esc to cancel", "Esc to exit · …"


def find_prompt(raw):
    """A question Claude is waiting on (folder trust, permission dialog), with its answers."""
    if "Yes, I trust this folder" in raw and "Enter to confirm" in raw:
        return {"kind": "trust", "text": tr("Claude asks whether you trust this folder (once per project).",
                                            "Claude demande si tu fais confiance à ce dossier (une fois par projet)."),
                "options": [["trust-yes", tr("Yes, trust it", "Oui, faire confiance")], ["trust-no", tr("No, quit", "Non, quitter")]]}
    lines = raw.splitlines()
    tail = lines[-25:]
    if not any(FOOT.search(l) for l in tail):
        return None
    m = cursor_menu(tail)
    if m:
        return m
    foot = max(i for i, l in enumerate(tail) if FOOT.search(l))
    blocks, cur = [], []
    for i, l in enumerate(tail[:foot]):
        m = OPTION.match(l)
        if m:
            cur.append((i, m.group(1), m.group(2)[:120]))
        elif cur and l.strip():
            blocks.append(cur); cur = []
    if cur:
        blocks.append(cur)
    if not blocks:
        return None
    block = blocks[-1]  # the dialog's own options: last numbered block above the footer
    if [b[1] for b in block] != [str(n) for n in range(1, len(block) + 1)]:
        return None
    first = block[0][0]
    q = [x.strip() for x in tail[max(0, first - 6):first] if x.strip() and not CHROME.search(x)]
    question = " ".join(q[-3:])
    opts = [[b[1], b[2]] for b in block]
    if len(opts) < 2:
        return None
    return {"kind": "choice", "text": question[:400] or tr("Claude is waiting for your answer.", "Claude attend ta réponse."), "options": opts[:6]}


CURSOR = re.compile(r"^(\s*)❯\s+(\S.*?)\s*$")
NOT_OPTION = re.compile(r"guide$|https?://|enter to confirm|esc to (cancel|exit)", re.I)


def menu_rows(tail):
    """An unnumbered dialog menu (Claude's "Adding a new directory": ❯ No, exit / Yes, add it):
    [(line, text, selected)] for the rows lined up with the ❯ row, just above the footer. None if not one."""
    foot = max(i for i, l in enumerate(tail) if FOOT.search(l))
    sel = next((i for i in range(foot - 1, -1, -1) if CURSOR.match(tail[i])), None)
    if sel is None or OPTION.match(tail[sel]):
        return None  # no cursor, or a numbered menu: find_prompt's own parser reads those
    col = len(CURSOR.match(tail[sel]).group(1)) + 2  # where an option's text starts

    def row(i):
        line = tail[i].rstrip()
        if i == sel:
            return CURSOR.match(line).group(2)
        text = line[col:]
        if len(line) > col and not line[:col].strip() and not text[0].isspace() and not NOT_OPTION.search(text):
            return text.strip()
        return None

    rows = [(sel, row(sel), True)]
    i = sel - 1
    while i >= 0 and row(i):
        rows.insert(0, (i, row(i), False)); i -= 1
    i = sel + 1
    while i < foot and row(i):
        rows.append((i, row(i), False)); i += 1
    return rows if len(rows) >= 2 else None


def cursor_menu(tail):
    rows = menu_rows(tail)
    if not rows:
        return None
    opts = [[f"m{n}", r[1][:120]] for n, r in enumerate(rows)][:6]
    first = rows[0][0]
    body = [x.strip() for x in tail[:first] if x.strip() and not CHROME.search(x)]
    if any("Adding a new directory" in x for x in body):
        k = next(i for i, x in enumerate(body) if "Adding a new directory" in x)
        path = body[k + 1] if k + 1 < len(body) and body[k + 1].startswith(("/", "~")) else ""
        text = tr("Claude asks for access to a folder for this session", "Claude demande l'accès à un dossier pour cette session") + (
            tr(f": {path}", f" : {path}") if path else ".")
    else:
        text = " ".join(body[-3:])[:400] or tr("Claude is waiting for your answer.", "Claude attend ta réponse.")
    return {"kind": "choice", "text": text, "options": opts}


def prompt_sig(p):
    return json.dumps([p.get("kind"), p.get("text"), p.get("options")], ensure_ascii=False, separators=(",", ":")) if p else ""


def keys_for(key, raw):
    """Keystrokes for an answer, read against the dialog as it is on screen right now."""
    if key == "trust-no":
        return ["\x1b"]  # Esc cancels: never relies on where the cursor is
    if key == "trust-yes":
        sel = next((l for l in raw.splitlines() if l.strip().startswith("❯")), "")
        if "Yes, I trust this folder" in sel:
            return ["\n"]
        if "No, exit" in sel:
            return ["\x1b[B", "\n"]
        return []
    if re.fullmatch(r"m\d", key):  # unnumbered menu: arrow from the ❯ row to the chosen one, then Enter
        lines = raw.splitlines()[-25:]
        rows = menu_rows(lines) if any(FOOT.search(l) for l in lines) else None
        want = int(key[1:])
        if not rows or want >= len(rows):
            return []
        at = next(n for n, r in enumerate(rows) if r[2])
        step = "\x1b[B" if want > at else "\x1b[A"
        return [step] * abs(want - at) + ["\n"]
    return [key] if re.fullmatch(r"\d", key) else []


SPIN = re.compile(r"^\s*[✢✶✻✽·✳*]\s+([A-ZÀ-Ý][\w’'é-]+…)\s*\((\d+[smh][^·)]*)")


def doing_now(raw):
    """One line for the card: the agent's last action, and whether it is thinking right now."""
    lines = [l.rstrip() for l in raw.splitlines()]
    act = ""
    for l in reversed(lines):
        t = l.strip()
        if t.startswith("⏺"):
            act = re.sub(r"\s+", " ", t[1:]).strip()
            break
    busy = next((m for m in (SPIN.match(l) for l in reversed(lines[-12:])) if m), None)
    if act and len(act) > 160:
        act = act[:157].rsplit(" ", 1)[0] + "…"
    return {"text": act, "busy": f"{busy.group(1)} {busy.group(2).strip()}" if busy else ""}


# Claude Code logged out (its login expired, or was never made on this Mac): every request answers with one of
# these, the session sits idle, and a comment typed into it gets the same error. Its own state, not normal output.
LOGGED_OUT = re.compile(r"Please run /login|Not logged in\b|Login reached its time limit|OAuth token (?:has )?expired"
                        r"|OAuth token (?:has been )?revoked|Invalid API key|authentication_error", re.I)
ANSWER = re.compile(r"^\s*[⏺●]\s*\S")  # Claude's own lines (an action, an answer, an error)


def logged_out(raw):
    """True when the screen shows Claude Code stuck on a login error: its last answer is one, and it is not
    working. The footer ("Not logged in · Run /login") alone counts only while Claude has answered nothing."""
    lines = [l.rstrip() for l in raw.splitlines()][-60:]
    if any(SPIN.match(l) for l in lines[-12:]):
        return False
    answers = [i for i, l in enumerate(lines) if ANSWER.match(l)]
    errors = [i for i, l in enumerate(lines) if LOGGED_OUT.search(l) and (ANSWER.match(l) or "API Error" in l)]
    if errors:
        return not any(i > errors[-1] and not LOGGED_OUT.search(lines[i]) for i in answers)
    return not answers and any(LOGGED_OUT.search(l) for l in lines[-8:])


def never_ran(raw_all):
    """No answer from Claude in the whole session but login errors: its first turn (/board-task) never ran."""
    return not any(ANSWER.match(l) and not LOGGED_OUT.search(l) for l in raw_all.splitlines())


AUTH = {}            # Claude command -> {"ok": True/False/None, "at", "expires"}: `<cmd> auth status`, cached
AUTH_EVERY = 120     # seconds between checks while logged in
AUTH_OUT_EVERY = 15  # while logged out, or a session shows the login screen: check often, to resume quickly
AUTH_WAIT = 45       # after a retry, give it this long before trying the next way
AUTH_TRIES = 3       # in place, then twice through a fresh `claude --resume`; then wait for a new login


def auth_state(cmd, max_age=None):
    """Is Claude logged in for this command (claude, claude-2…)? Asked through run-card, so it resolves the command
    exactly as the sessions do (PATH, ~/.zshrc alias, login shell). ok None: could not tell (never blocks)."""
    a = AUTH.get(cmd)
    if max_age is None:
        max_age = AUTH_OUT_EVERY if a and a["ok"] is False else AUTH_EVERY
    if a and time.time() - a["at"] < max_age:
        return a
    ok, exp = None, ""
    try:
        r = subprocess.run([RUN, "--auth"], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                           env={**os.environ, "ATELIER_CLAUDE": cmd})
        j = json.loads(r.stdout[r.stdout.index("{"):r.stdout.rindex("}") + 1])
        ok, exp = bool(j.get("loggedIn")), str(j.get("loginExpiresAt") or "")[:40]
        if ok and exp:
            try:
                ok = calendar.timegm(time.strptime(exp[:19], "%Y-%m-%dT%H:%M:%S")) > time.time()
            except ValueError:
                pass
    except Exception:
        pass
    if a and a["ok"] != ok:
        log(f"claude login ({cmd}):", {True: "ok", False: "LOGGED OUT", None: "unknown"}[ok])
    AUTH[cmd] = a = {"ok": ok, "at": time.time(), "expires": exp}
    return a


def card_model(card):
    m = str(card.get("model") or "")
    return m if MODEL_SAFE.fullmatch(m) else MODEL


def card_claude(card):
    cmd = str(card.get("claude") or "")
    return cmd if CLAUDE_SAFE.fullmatch(cmd) else CLAUDE


def paused_text():
    return tr(f"Paused: Claude is logged out on {LABEL}. Run /login in a session on this Mac, the card will resume on its own.",
              f"En pause : Claude est déconnecté sur {LABEL}. Lance /login dans une session sur ce Mac, la carte reprendra seule.")


def retry_text(card, first, pending):
    """What to type to get the card going again once Claude is logged in."""
    base = (f"/board-task {card['id']}" if first else
            f"La connexion à Claude est revenue : reprends la carte {card['id']} là où tu t'étais arrêté (skill board-task).")
    return "\n".join([base] + [f"Retour de {m['who']} sur la carte : {' '.join(said(card, m).split())}" for m in pending])


def recover(card, s, pending):
    """The session shows the login screen and Claude is logged in again: get it working. First in place (type the
    lost prompt again), then by restarting Claude on the same conversation. Returns the session patch."""
    n = s.get("auth_tries") or 0
    a = AUTH.get(card_claude(card)) or {}
    if n and a.get("expires") and a.get("expires") != s.get("auth_exp"):
        n = 0  # a new login since the last try: start over
    if n >= AUTH_TRIES or time.time() - (s.get("auth_try_at") or 0) < AUTH_WAIT:
        return {}
    first = never_ran(term_text(s, None))
    text = retry_text(card, first, pending)
    patch = {"auth_tries": n + 1, "auth_try_at": int(time.time()), "auth_exp": a.get("expires") or ""}
    if n == 0:
        for line in text.split("\n"):
            term_type(s, line + "\n")
            time.sleep(0.5)
        log("login back: retried in place", card["id"])
    else:  # the session did not pick the login up: a fresh Claude process on the same conversation
        stop_session(s)
        if first:
            launch(card)
        else:
            launch(card, resume_text=text)
        log("login back: restarted", card["id"])
    if pending:
        patch["_delivered"] = [m["id"] for m in pending]
    return patch


SMALT_ON = False  # the Smalt integration (board settings); off: no voice features at all
CLOSE_ON_DONE = True  # board setting close_on_done: close a card's session once the card is Done
DONE_GRACE = 30  # seconds after the card went to Done before its session may be closed
IDLE_FOR = 20  # and its screen must not have changed for this long


def finished(card, s):
    """A Done card whose session has gone quiet: Claude is not working, nothing is on screen for you, no voice
    conversation was asked for since. Its tab can close; a comment on the card resumes the same conversation."""
    if card["column"] != "done" or s.get("status") not in OPEN or card.get("needs_you"):
        return False
    t = time.time()
    done_at = max([m.get("at") or 0 for m in card.get("comments", []) if m.get("kind") == "done"]
                  + [h.get("at") or 0 for h in card.get("history", []) if h.get("col") == "done"] + [0])
    talk = (s.get("talk") or 0) / 1000  # "Parler" pressed (ms): you talk with it, leave it open
    return (bool(done_at) and t - done_at >= DONE_GRACE and t - (s.get("tail_at") or 0) >= IDLE_FOR
            and not (s.get("now") or {}).get("busy") and not s.get("prompt") and talk < done_at)


def said(card, m):
    """A comment as typed into the session, with the attachments it points at."""
    files = m.get("files") or []
    if not files:
        return m["text"]
    refs = f"📎 {', '.join(files)} (pièce{'s' if len(files) > 1 else ''} jointe{'s' if len(files) > 1 else ''} du message : board show {card['id']} les télécharge)"
    return f"{m['text']} {refs}" if m["text"] else refs


RESTART_GRACE = 30  # seconds after agterm started before its restored tabs are looked at
START_GRACE = 60    # seconds a new session has to get Claude running


def processes():
    """The command line of every process on this Mac."""
    return subprocess.run(["ps", "-axww", "-o", "command="], capture_output=True, text=True, errors="replace",
                          timeout=10, check=True).stdout


def agterm_started():
    """When the running agterm app started (epoch), 0 when it can't be told."""
    out = subprocess.run(["ps", "-axww", "-o", "lstart=,comm="], capture_output=True, text=True, errors="replace",
                         timeout=10, check=True, env={**os.environ, "LC_ALL": "C"}).stdout
    at = [time.mktime(time.strptime(" ".join(l.split()[:5]), "%a %b %d %H:%M:%S %Y"))
          for l in out.splitlines() if l.rstrip().endswith("/agterm.app/Contents/MacOS/agterm")]
    return min(at) if at else 0


def claude_gone(card, tab, procs):
    """The card's agterm tab is an empty shell: no command in it, and no process of the card anywhere."""
    cid = (card.get("session") or {}).get("claude_id")
    return bool(tab.get("bare")) and f"run-card {card['id']}" not in procs and not (cid and cid in procs)


def waiting(card):
    """You asked the card's session for something it has not had yet: a comment, "Talk", "Resume"."""
    s = card.get("session") or {}
    return (any(not m.get("agent") and not m.get("delivered") for m in card.get("comments", []))
            or bool(SMALT_ON and s.get("talk") and s.get("talk") != s.get("talk_done"))
            or bool(s.get("resume") and s.get("resume") != s.get("resume_done")))


def close_tab(sid, tabs):
    try:
        agt("session", "close", "--target", sid)
        tabs.pop(sid, None)
        return True
    except Exception as e:
        log("close tab", sid, e)
        return False


def tidy(cards, every, tabs):
    """agterm restores its tabs when it restarts, but not the Claude that ran in them: empty shells. Close those of
    Done and archived cards (also the ones no card points at any more: a card started twice), and for a card in
    progress, close the shell and offer to resume the conversation. A tab you renamed is yours: never closed.
    Returns the ids of the cards it dealt with."""
    seen = set()
    if not any(t["bare"] for t in tabs.values()):
        return seen
    started, procs = agterm_started(), processes()
    if not started or time.time() - started < RESTART_GRACE:
        return seen
    for c in cards:
        s = c.get("session") or {}
        sid = sid_of(s)
        tab = tabs.get(sid) if family(s) == "agterm" else None
        opened = s.get("opened") or s.get("started") or s.get("claimed") or 0
        # Opened since agterm started: you quit Claude yourself, the shell is yours.
        if not tab or opened >= started or not claude_gone(c, tab, procs) or waiting(c) \
                or (s.get("move") or {}).get("status") in MOVING:
            continue
        over = c["column"] == "done" or bool(c.get("archived"))
        if not (over and CLOSE_ON_DONE) and (over or c["column"] != "doing"):
            continue
        seen.add(c["id"])
        if s.get("status") in OPEN:  # marked closed first: a tab that vanishes while "running" would read as a crash
            api("PATCH", f"/api/cards/{c['id']}", {"session": {"status": "closed", "prompt": None, "now": None}})
            if not over:
                api("POST", f"/api/cards/{c['id']}/comments", {"who": "agent", "kind": "question", "text": tr(
                    "agterm restarted and Claude stopped with it. Press **Resume** on the card, or write a comment, "
                    "to carry on with the same conversation.",
                    "agterm a redémarré et Claude s’est arrêté avec lui. Appuie sur **Reprendre** sur la carte, ou "
                    "écris un commentaire, pour continuer la même conversation.")})
        if tab["name"].startswith(f"#{c['id'][:4]} ") and close_tab(sid, tabs):
            log("closed empty tab of", c["id"], "(finished)" if over else "(stopped with agterm)")
    if not CLOSE_ON_DONE:
        return seen
    current = {sid_of(c.get("session") or {}) for c in every}
    for sid, tab in list(tabs.items()):
        m = re.match(r"#([0-9a-f]{4}) ", tab["name"])
        owners = [c for c in every if m and c["id"].startswith(m.group(1))]
        if sid in current or len(owners) != 1 or not claude_gone(owners[0], tab, procs):
            continue
        if (owners[0]["column"] == "done" or owners[0].get("archived")) and close_tab(sid, tabs):
            log("closed leftover tab of", owners[0]["id"])
    return seen


def tend(card, live):
    s = card.get("session") or {}
    sid = sid_of(s)
    live_ids = live.get(family(s))
    if not sid or live_ids is None:  # no session, or its terminal can't be reached right now
        return
    if family(s) == "agterm" and sid in live_ids and waiting(card) \
            and time.time() - (s.get("opened") or s.get("started") or 0) > START_GRACE \
            and claude_gone(card, live_ids[sid], processes()):
        # Claude is no longer in the tab: what you wrote would run as a shell command. Reopen the conversation instead.
        if s.get("claude_id"):
            if not live_ids[sid]["name"].startswith(f"#{card['id'][:4]} "):
                live_ids.pop(sid)  # a tab you renamed stays open, the conversation reopens in a new one
            elif not close_tab(sid, live_ids):
                return
    if sid not in live_ids:
        pending = [m for m in card.get("comments", []) if not m.get("agent") and not m.get("delivered")]
        if SMALT_ON and s.get("talk") and s.get("talk") != s.get("talk_done") and s.get("claude_id"):
            launch(card, resume_text="/smalt")  # reopen the conversation straight into voice
            api("PATCH", f"/api/cards/{card['id']}", {"session": {"talk_done": s["talk"]}})
            return
        if pending and s.get("claude_id"):  # tab closed, the user wrote: reopen the same conversation
            text = "\n".join(f"Retour de {m['who']} sur la carte : {said(card, m)}" for m in pending)
            launch(card, resume_text=text + "\n\n(Reprise de la carte " + card["id"] + " avec le skill board-task.)")
            api("PATCH", f"/api/cards/{card['id']}", {"delivered": [m["id"] for m in pending],
                                                      "session": {"resume_done": s.get("resume")}})
            return
        if s.get("resume") and s.get("resume") != s.get("resume_done") and s.get("claude_id"):  # "Resume" on the card
            launch(card, resume_text=f"La session s'était arrêtée : reprends la carte {card['id']} là où tu en étais "
                                     "(skill board-task).")
            api("PATCH", f"/api/cards/{card['id']}", {"needs_you": False, "session": {"resume_done": s["resume"]}})
            return
        if s.get("status") in OPEN and card["column"] == "done":  # finished, then its tab was closed: fine
            api("PATCH", f"/api/cards/{card['id']}", {"session": {"status": "closed"}})
        elif s.get("status") in LIVE:
            api("PATCH", f"/api/cards/{card['id']}", {"session": {"status": "closed"}})
            api("POST", f"/api/cards/{card['id']}/comments",
                {"who": "agent", "kind": "question",
                 "text": tr("The session closed before it was finished. Press **Resume** to carry on with the same conversation, "
                            "or move the card back to To do to start over.",
                            "La session s'est fermée avant d'avoir fini. Appuie sur **Reprendre** pour continuer la même "
                            "conversation, ou remets la carte en To do pour repartir de zéro.")})
            log("session gone", card["id"])
        return
    patch = {}
    out = None  # unknown until the screen is read
    try:
        raw = term_text(s)
        tail = readable(raw)
        out = logged_out(raw)
        now_ = {"text": paused_text(), "busy": ""} if out else doing_now(raw)
        if now_ != (s.get("now") or {}):
            patch.setdefault("session", {})["now"] = now_
        prompt = find_prompt(raw)
        if (prompt or None) != (s.get("prompt") or None):
            patch.setdefault("session", {})["prompt"] = prompt
            if prompt:
                patch["needs_you"] = True
                log("prompt on", card["id"], prompt["kind"])
        if tail and tail != s.get("tail"):
            patch.setdefault("session", {}).update(tail=tail[-6000:], tail_at=int(time.time()))
    except Exception:
        pass
    if not s.get("remote"):  # Remote Control link, printed once at the top of the session
        try:
            m = re.search(r"https://claude\.ai/code/session_\w+", term_text(s, None))
            if m:
                patch.setdefault("session", {})["remote"] = m.group(0)
        except Exception:
            pass
    if out is not None and out != bool(s.get("auth_out")):
        patch.setdefault("session", {})["auth_out"] = int(time.time()) if out else 0
        log("login screen on" if out else "login screen gone from", card["id"])
    elif out is False and s.get("auth_tries") and time.time() - (s.get("auth_try_at") or 0) > 300:
        patch.setdefault("session", {})["auth_tries"] = 0  # back at work for a while: the next logout starts over
    if out:  # paused until Claude is logged in again; the user's comments wait (typed now, they'd get the same error)
        if auth_state(card_claude(card), AUTH_OUT_EVERY)["ok"] is not False:
            pending = [m for m in card.get("comments", []) if not m.get("agent") and not m.get("delivered")]
            r = recover(card, s, pending)
            delivered = r.pop("_delivered", None)
            if delivered:
                patch["delivered"] = delivered
            patch.setdefault("session", {}).update(r)
        if patch.get("session") == {}:
            del patch["session"]
        if patch:
            api("PATCH", f"/api/cards/{card['id']}", patch)
        return
    ans = s.get("answer") or {}
    if ans.get("at") and ans.get("at") != s.get("answer_done"):  # a button pressed on the card
        key = ans.get("key", "")
        now_raw = term_text(s)
        cur = find_prompt(now_raw)
        # Only answer the very dialog the user saw: same question, same options, a key it offers.
        if cur and prompt_sig(cur) == ans.get("sig") and key in [o[0] for o in cur["options"]]:
            for k in keys_for(key, now_raw):
                term_type(s, k)
                time.sleep(0.4)
            log("answered", card["id"], key)
        else:
            log("stale answer dropped", card["id"], key)
        patch.setdefault("session", {}).update(answer_done=ans["at"], prompt=None)
        patch["needs_you"] = False
    if SMALT_ON and s.get("talk") and s.get("talk") != s.get("talk_done"):  # "Parler" on the card: voice on
        term_type(s, "/smalt\n")
        try:  # and bring its tab or window to the front, so you see who you are talking to
            term_focus(s)
        except Exception:
            pass
        patch.setdefault("session", {})["talk_done"] = s["talk"]
        log("voice requested", card["id"])
    pending = [m for m in card.get("comments", []) if not m.get("agent") and not m.get("delivered")]
    if pending:
        for m in pending:
            text = " ".join(said(card, m).split())
            term_type(s, f"Retour de {m['who']} sur la carte : {text}\n")
        patch["delivered"] = [m["id"] for m in pending]
        if card["column"] == "done":  # feedback on a finished card: the same agent picks it up again
            patch["column"] = "doing"
            patch.setdefault("session", {})["status"] = "running"
        log("delivered", len(pending), "comment(s) to", card["id"])
    elif CLOSE_ON_DONE and finished(card, {**s, **patch.get("session", {})}) and "needs_you" not in patch:
        # Marked closed first: a tab that vanishes while "running" would read as a crash.
        api("PATCH", f"/api/cards/{card['id']}", {**patch, "session": {**patch.get("session", {}), "status": "closed"}})
        stop_session(s, interrupt=False)
        log("closed finished session", card["id"])
        return
    if patch:
        api("PATCH", f"/api/cards/{card['id']}", patch)


# Moving a card in progress to another Mac ("Déplacer vers…" on the board, POST /api/cards/<id>/move).
# The Mac running it (send_away) stops the session, commits what is not committed on the card's branch
# atelier/<id>, and leaves on the board, in the card's hidden .handoff/ folder: a git bundle of that branch,
# the Claude conversation (~/.claude/projects/<folder>/<session id>.jsonl) and info.json. The board then
# gives the card to the target Mac, whose dispatcher (receive) fetches the branch into a worktree there,
# puts the conversation where Claude looks for it (paths rewritten for this Mac) and resumes it.
# Nothing is pushed anywhere: the board carries it all.
HANDOFF = ".handoff"
MOVING = ("requested", "packing", "ready", "unpacking")
BUNDLE_MAX = 150_000_000  # a full bundle above this: send only the commits since the default branch
SAFE_PATH = re.compile(r"/[\w./-]+")


def git(*args, cwd, check=True, timeout=300):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=timeout)
    if check and r.returncode:
        raise RuntimeError(f"git {args[0]} : {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout.strip()


def git_ok(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, timeout=120).returncode == 0


def raw(method, path, data=None, timeout=600):
    req = urllib.request.Request(BASE + path, data=data, method=method,
                                 headers={"Content-Type": "application/octet-stream", "X-Atelier": "1"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def put_handoff(cid, name, data):
    raw("POST", f"/api/cards/{cid}/files?who=agent&path=" + urllib.parse.quote(f"{HANDOFF}/{name}"), data)


def get_handoff(cid, name):
    return raw("GET", f"/api/cards/{cid}/files/{HANDOFF}/{urllib.parse.quote(name)}")


def note(cid, text, kind="note"):
    api("POST", f"/api/cards/{cid}/comments", {"who": "agent", "kind": kind, "text": text})


def set_move(card, **kw):
    mv = {**((card.get("session") or {}).get("move") or {}), **kw}
    card.setdefault("session", {})["move"] = mv
    api("PATCH", f"/api/cards/{card['id']}", {"session": {"move": mv}})
    return mv


def worktree_of(repo, branch):
    """The checkout (worktree or the repo itself) that has refs/heads/<branch>, or None."""
    path = None
    for line in git("worktree", "list", "--porcelain", cwd=repo).splitlines():
        if line.startswith("worktree "):
            path = line[9:]
        elif line == f"branch refs/heads/{branch}":
            return path
    return None


def default_base(repo, branch):
    """Where the branch left the project's main line (to send only the commits after it)."""
    for ref in ("refs/remotes/origin/HEAD", "refs/heads/main", "refs/heads/master"):
        if git_ok("rev-parse", "--verify", "-q", ref, cwd=repo):
            base = git("merge-base", ref, branch, cwd=repo, check=False)
            if re.fullmatch(r"[0-9a-f]{40}", base or ""):
                return base
    return None


def claude_homes():
    """~/.claude and the other Claude config folders (~/.claude-2…), where conversations live."""
    home = os.path.expanduser("~")
    return [d for d in sorted(glob.glob(os.path.join(home, ".claude*"))) if os.path.isdir(os.path.join(d, "projects"))]


def project_dir_name(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)  # how Claude Code names a folder's conversations


def stop_session(s, interrupt=True):
    """Interrupt Claude (Esc) and close its tab or tmux session."""
    sid = sid_of(s)
    if not sid:
        return
    try:
        if interrupt:
            term_type(s, "\x1b")
            time.sleep(1.5)
    except Exception:
        pass
    try:
        if family(s) == "agterm":
            agt("session", "close", "--target", sid)
        else:
            tmux("kill-session", "-t", f"={sid}")
    except Exception as e:
        log("stop", sid, e)
    time.sleep(1)  # let Claude write the last lines of its conversation


def send_away(card, live):
    """On the Mac running the card: stop it, pack the branch and the conversation, hand the card over."""
    cid, s = card["id"], card.get("session") or {}
    mv = set_move(card, status="packing", error="")
    to, to_label = mv.get("to"), mv.get("to_label") or mv.get("to")
    log("moving", cid, "to", to)
    was_live = sid_of(s) in (live.get(family(s)) or set())
    stop_session(s)
    info = {"from": HOST, "from_label": LABEL, "home": os.path.expanduser("~"), "cwd": s.get("cwd") or "",
            "claude_id": s.get("claude_id") or "", "project": card.get("project") or "", "branch": "",
            "worktree": "", "wip": False, "interrupted": was_live, "warnings": []}
    try:
        with tempfile.TemporaryDirectory(prefix="atelier-move-") as tmp:
            # The code: branch atelier/<id> of the card's project, with a WIP commit for what is not committed.
            proj = info["project"]
            repo = os.path.join(DEV, proj) if proj and re.fullmatch(r"[\w.-]+", proj) else ""
            branch = f"atelier/{cid}"
            if repo and os.path.isdir(repo) and git_ok("rev-parse", "--git-dir", cwd=repo):
                if git_ok("rev-parse", "--verify", "-q", f"refs/heads/{branch}", cwd=repo):
                    wt = worktree_of(repo, branch)
                    if wt and git("status", "--porcelain", cwd=wt):
                        git("add", "-A", cwd=wt)
                        msg = f"WIP Atelier: card {cid} moved to {to_label}"
                        if not git_ok("commit", "--no-verify", "-q", "-m", msg, cwd=wt):
                            git("-c", "user.name=Atelier", "-c", "user.email=atelier@localhost",
                                "commit", "--no-verify", "-q", "-m", msg, cwd=wt)
                        info["wip"] = True
                    bundle = os.path.join(tmp, "branch.bundle")
                    git("bundle", "create", "-q", bundle, f"refs/heads/{branch}", cwd=repo)
                    if os.path.getsize(bundle) > BUNDLE_MAX and (base := default_base(repo, branch)):
                        git("bundle", "create", "-q", bundle, f"refs/heads/{branch}", f"^{base}", cwd=repo)
                    info.update(branch=branch, worktree=wt or "", commit=git("rev-parse", branch, cwd=repo))
                    put_handoff(cid, "branch.bundle", open(bundle, "rb").read())
                else:
                    dirty = git("status", "--porcelain", cwd=repo, check=False)
                    info["warnings"].append(tr(f"no branch {branch} in {proj}: the code was not carried over",
                                               f"pas de branche {branch} dans {proj} : le code n'a pas été transféré")
                                            + (tr(" (and the project folder has uncommitted changes here)",
                                                  " (et le dossier du projet a des changements non commités ici)") if dirty else ""))
            elif proj:
                info["warnings"].append(tr(f"{proj} is not a git repository here: the code was not carried over",
                                           f"{proj} n'est pas un dépôt git ici : le code n'a pas été transféré"))
            # The conversation, so the other Mac resumes the very same Claude session.
            conv = None
            if re.fullmatch(r"[0-9a-f-]{36}", info["claude_id"]):
                for home in claude_homes():
                    hits = glob.glob(os.path.join(home, "projects", "*", info["claude_id"] + ".jsonl"))
                    if hits:
                        conv = (home, max(hits, key=os.path.getmtime))
                        break
            if conv:
                home, jsonl = conv
                buf = io.BytesIO()
                with tarfile.open(fileobj=buf, mode="w:gz") as t:
                    t.add(jsonl, arcname=os.path.basename(jsonl))
                    extra = jsonl[:-6]  # <id>/: its subagents and saved tool results
                    if os.path.isdir(extra):
                        t.add(extra, arcname=os.path.basename(extra))
                put_handoff(cid, "conversation.tgz", buf.getvalue())
                info["claude_home"] = os.path.basename(home)
            else:
                info["warnings"].append(tr("Claude conversation not found here: the other Mac will start again from the card",
                                           "conversation Claude introuvable ici : l'autre Mac repartira de la carte"))
            put_handoff(cid, "info.json", json.dumps(info, ensure_ascii=False).encode())
    except Exception as e:
        log("move failed", cid, e)
        set_move(card, status="failed", error=f"{e}"[:300])
        note(cid, tr(f"The move to **{to_label}** failed here: {e}\nThe card stays on this Mac and resumes its session.",
                     f"Le déplacement vers **{to_label}** a échoué ici : {e}\nLa carte reste sur ce Mac et reprend sa session."), "question")
        if info["claude_id"]:
            launch(card, resume_text=f"Retour de Atelier sur la carte : le déplacement de la carte vers {to_label} a échoué ({e}). "
                                     f"Ta session a été interrompue : reprends où tu en étais, ici.\n\n(Reprise de la carte {cid} avec le skill board-task.)")
        return
    set_move(card, status="ready", packaged=True, from_label=LABEL)
    api("PATCH", f"/api/cards/{cid}", {"host": to, "session": {"status": "moving", "agterm": "", "tmux": "", "prompt": None,
                                                               "now": {}, "remote": ""}})
    what = [tr(f"branch `{info['branch']}`", f"branche `{info['branch']}`") + (tr(" (WIP commit added)", " (commit WIP ajouté)") if info["wip"] else "")] if info["branch"] else []
    what += [tr("Claude conversation", "conversation Claude")] if conv else []
    note(cid, tr(f"Moved from **{LABEL}** to **{to_label}**: session stopped here" + (", " + " and ".join(what) + " sent." if what else "."),
                 f"Déplacée de **{LABEL}** vers **{to_label}** : session arrêtée ici" + (", " + " et ".join(what) + " envoyées." if what else "."))
         + "".join(f"\n- {w}" for w in info["warnings"]))
    log("handed over", cid, "to", to)


def receive(card):
    """On the target Mac: fetch the branch into a worktree, put the conversation back, resume the session."""
    cid, s = card["id"], card.get("session") or {}
    mv = set_move(card, status="unpacking", error="")
    try:
        info = json.loads(get_handoff(cid, "info.json"))
        proj = card.get("project") or info.get("project") or ""
        repo = os.path.join(DEV, proj) if proj and re.fullmatch(r"[\w.-]+", proj) and not proj.startswith(".") else ""
        cwd = repo if repo and os.path.isdir(repo) else DEV
        if proj and cwd == DEV:
            raise RuntimeError(f"le projet {proj} n'existe pas dans {DEV} sur ce Mac")
        wt, branch = "", info.get("branch") or ""
        with tempfile.TemporaryDirectory(prefix="atelier-move-") as tmp:
            if branch:
                if not repo:
                    raise RuntimeError(tr("the card has no project any more: cannot place the branch", "la carte n'a plus de projet : impossible de placer la branche"))
                if branch != f"atelier/{cid}":
                    raise RuntimeError(tr("unexpected branch in the package", "branche inattendue dans le paquet"))
                if not git_ok("rev-parse", "--git-dir", cwd=repo):
                    raise RuntimeError(tr(f"{proj} is not a git repository on this Mac", f"{proj} n'est pas un dépôt git sur ce Mac"))
                bundle = os.path.join(tmp, "branch.bundle")
                with open(bundle, "wb") as f:
                    f.write(get_handoff(cid, "branch.bundle"))
                if not git_ok("bundle", "verify", "-q", bundle, cwd=repo):
                    git("fetch", "--all", "-q", cwd=repo, check=False)  # the commits it builds on may be newer here
                    git("bundle", "verify", "-q", bundle, cwd=repo)
                wt = worktree_of(repo, branch)
                if wt:  # the branch is already checked out here (the card came back): bring it forward
                    if git("status", "--porcelain", cwd=wt):
                        raise RuntimeError(tr(f"{wt} has uncommitted changes: not overwriting it", f"{wt} a des changements non commités : je ne l'écrase pas"))
                    git("fetch", "-q", bundle, f"refs/heads/{branch}", cwd=wt)
                    git("merge", "--ff-only", "-q", "FETCH_HEAD", cwd=wt)
                else:
                    name = os.path.basename(info.get("worktree") or "")
                    if not re.fullmatch(r"[\w.-]+", name) or name in (proj, "..", "."):
                        name = f"{proj}-atelier-{cid}"
                    wt = os.path.join(os.path.dirname(repo), name)
                    if os.path.exists(wt):
                        raise RuntimeError(tr(f"{wt} already exists on this Mac without the branch {branch}", f"{wt} existe déjà sur ce Mac sans la branche {branch}"))
                    git("fetch", "-q", bundle, f"+refs/heads/{branch}:refs/heads/{branch}", cwd=repo)
                    git("worktree", "add", "-q", wt, branch, cwd=repo)
                cwd_run = repo
            else:
                cwd_run = cwd
            if not SAFE_PATH.fullmatch(cwd_run):
                raise RuntimeError(f"chemin inattendu : {cwd_run}")
            # The conversation, where Claude looks for it when started in cwd_run, with this Mac's paths.
            resumed = False
            cl = info.get("claude_id") or ""
            if re.fullmatch(r"[0-9a-f-]{36}", cl):
                try:
                    data = get_handoff(cid, "conversation.tgz")
                except Exception:
                    data = None
                if data:
                    home = os.path.expanduser("~")
                    ch = info.get("claude_home") or ".claude"
                    ch = os.path.join(home, ch) if re.fullmatch(r"\.claude[\w.-]*", ch) and os.path.isdir(os.path.join(home, ch)) \
                        else os.path.join(home, ".claude")
                    dest = os.path.join(ch, "projects", project_dir_name(cwd_run))
                    os.makedirs(dest, exist_ok=True)
                    # The other Mac's paths -> this Mac's, in one pass (longest first: the worktree before the home).
                    swap = dict(sorted(((a, b) for a, b in ((info.get("worktree"), wt), (info.get("cwd"), cwd_run),
                                                            (info.get("home"), home)) if a and b and a != b),
                                       key=lambda x: -len(x[0])))
                    pat = re.compile("|".join(map(re.escape, swap))) if swap else None
                    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
                        for m in t.getmembers():
                            parts = m.name.split("/")
                            if not (m.isfile() or m.isdir()) or parts[0] not in (cl, cl + ".jsonl") or ".." in parts or m.name.startswith("/"):
                                continue
                            out = os.path.join(dest, *parts)
                            if m.isdir():
                                os.makedirs(out, exist_ok=True)
                                continue
                            os.makedirs(os.path.dirname(out), exist_ok=True)
                            body = t.extractfile(m).read()
                            if m.name.endswith(".jsonl"):
                                if pat:
                                    body = pat.sub(lambda m: swap[m.group(0)], body.decode("utf-8", "replace")).encode()
                            with open(out, "wb") as f:
                                f.write(body)
                    resumed = os.path.isfile(os.path.join(dest, cl + ".jsonl"))
            frm = info.get("from_label") or info.get("from") or "l'autre Mac"
            where = (f" La branche {branch} est maintenant dans le worktree {wt}"
                     + (" (un commit « WIP Atelier » y garde ce qui n'était pas commité : amende-le ou garde-le)" if info.get("wip") else "")
                     + " : continue le travail là, les chemins de l'autre Mac n'existent pas ici.") if branch else ""
            if resumed:
                card.setdefault("session", {})["claude_id"] = cl
                launch(card, cwd=cwd_run, resume_text=
                       f"Retour de Atelier sur la carte : la carte vient d'être déplacée de {frm} vers ce Mac ({LABEL})."
                       + (" Ta session y a été interrompue en pleine action : vérifie où tu en étais." if info.get("interrupted") else "")
                       + where + f"\n\n(Reprise de la carte {cid} avec le skill board-task.)")
            else:
                launch(card, cwd=cwd_run)
    except Exception as e:
        log("receive failed", cid, e)
        set_move(card, status="failed", error=f"{e}"[:300])
        api("PATCH", f"/api/cards/{cid}", {"session": {"status": "closed"}})
        note(cid, tr(f"The move to **{LABEL}** failed: {e}\nThe package stays on the board: pick a machine again in “Machine” to retry.",
                     f"Le déplacement vers **{LABEL}** a échoué : {e}\nLe paquet reste sur le board : choisis à nouveau une machine dans « Machine » pour réessayer."), "question")
        return
    set_move(card, status="done", at=int(time.time()), packaged=False)
    api("PATCH", f"/api/cards/{cid}", {"session": {"machine": HOST}, "needs_you": False})
    try:
        raw("DELETE", f"/api/cards/{cid}/files/{HANDOFF}")
    except Exception:
        pass
    note(cid, tr(f"Resumed on **{LABEL}**", f"Reprise sur **{LABEL}**") + (f", worktree `{os.path.basename(wt)}`" if wt else "")
         + (tr(", same Claude conversation.", ", même conversation Claude.") if resumed
            else tr(" with a new session (no conversation to resume).", " avec une nouvelle session (pas de conversation à reprendre).")))
    log("received", cid, "in", wt or cwd_run)


# Short names: a card's title is often a dictated sentence cut at 100 characters; on the board it gets a name of a
# few words ("Titre court des cartes"). One dispatcher (the first online one, by id) asks Claude (haiku, one call
# for up to 12 cards, in the background) for the names of the open cards that have none. A card whose "name" key
# exists, even empty (cleared by hand on the board), is left alone.
NAME_MAX = 48     # the name's length
LONG_TITLE = 64   # titles longer than this (or cut with "…") get a name
NAMING = {}       # the running call: proc, ids, out (file), at
NAME_TRIED = {}   # card id -> when its naming last failed (retried after an hour)


def needs_name(c):
    t = (c.get("title") or "").strip()
    return "name" not in c and not c.get("archived") and c.get("kind") != "release" \
        and (len(t) > LONG_TITLE or t.endswith("…")) and time.time() - NAME_TRIED.get(c["id"], 0) > 3600


def name_prompt(cards):
    items = [{"id": c["id"], "text": ((c.get("title") or "") + "\n" + (c.get("details") or ""))[:700].strip()} for c in cards]
    return ("Each item is a task written on a kanban card, often dictated. Give each one a short name that says at a "
            f"glance what it is about: 2 to 6 words, at most {NAME_MAX} characters, in the language of the text, "
            "a noun phrase (\"Titres courts des cartes\", \"Fix login on Safari\"), no quotes, no final period, "
            "no card number. Answer with JSON only, no code fence: an object {\"<id>\": \"<name>\"}.\n\n"
            + json.dumps(items, ensure_ascii=False))


def name_cards(st):
    """One step of the naming: collect a finished call's names, or start a new call."""
    if NAMING:
        proc = NAMING["proc"]
        if proc.poll() is None:
            if time.time() - NAMING["at"] > 180:
                proc.kill()
            return
        try:
            out = open(NAMING["out"]).read()
        finally:
            os.unlink(NAMING["out"])
        ids = NAMING.pop("ids")
        NAMING.clear()
        try:
            names = json.loads(out[out.index("{"):out.rindex("}") + 1])
        except ValueError:
            names = {}
        for cid in ids:
            n = re.sub(r"\s+", " ", str(names.get(cid) or "")).strip().strip("\"'«» .").strip()
            if not n or len(n) > NAME_MAX + 12:
                NAME_TRIED[cid] = time.time()
                continue
            try:
                api("PATCH", f"/api/cards/{cid}", {"name": n[:NAME_MAX + 12]})
                log("named", cid, n)
            except Exception as e:
                log("name", cid, e)
        return
    now_ = time.time()
    online = sorted(h for h, x in (st.get("dispatchers") or {}).items() if now_ - (x.get("at") or 0) < 60)
    exe = shutil.which(CLAUDE_DEFAULT, path=os.pathsep.join([os.environ.get("PATH", ""), os.path.expanduser("~/.local/bin"),
                                                            "/opt/homebrew/bin", "/usr/local/bin"]))
    if (online and online[0] != HOST) or not exe:
        return
    todo = [c for c in st["cards"] if needs_name(c)][:12]
    if not todo:
        return
    fd, out = tempfile.mkstemp(prefix="atelier-names-", suffix=".txt")
    os.close(fd)
    with open(out, "w") as f:
        proc = subprocess.Popen([exe, "-p", "--model", "haiku", "--no-session-persistence", "--tools", "",
                                 "--strict-mcp-config", "--system-prompt", "You name kanban cards. Reply with JSON only.",
                                 name_prompt(todo)],
                                stdout=f, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                                cwd=tempfile.gettempdir(), start_new_session=True)
    NAMING.update(proc=proc, ids=[c["id"] for c in todo], out=out, at=now_)
    for c in todo:
        NAME_TRIED[c["id"]] = now_  # not again before an hour if this call gives it nothing


def login_report(cards):
    """This Mac's Claude login for the board: {ok, cmd, expires, paused}. ok False when `claude auth status` says
    logged out, or when sessions stay on the login screen after every retry (logged in on paper, refused in fact)."""
    a = auth_state(CLAUDE)
    out = [c for c in cards if c["column"] == "doing" and (c.get("session") or {}).get("auth_out")
           and (c.get("session") or {}).get("status") in LIVE]
    stuck = [c for c in out if (c["session"].get("auth_tries") or 0) >= AUTH_TRIES]
    ok = False if a["ok"] is False or stuck else a["ok"]
    return {"ok": ok, "cmd": CLAUDE, "expires": a["expires"], "paused": [c["id"] for c in out]}


def tick():
    st = api("GET", "/api/state")
    settings = st["settings"]
    requested_update(settings)
    global SMALT_ON
    SMALT_ON = bool((settings.get("integrations") or {}).get("smalt"))
    global CLOSE_ON_DONE, LANG
    CLOSE_ON_DONE = settings.get("close_on_done", True) is not False
    LANG = "fr" if settings.get("lang") == "fr" else "en"
    # Ours: cards for this machine, and open cards whose session this machine started.
    cards = [c for c in st["cards"]
             if c.get("host") == HOST or (not c.get("host") and (c.get("session") or {}).get("machine") == HOST)]
    global LAUNCHER, CLAUDE, MODEL
    LAUNCHER = pick_launcher(settings)
    want = str(settings.get("claude_default") or "")
    CLAUDE = want if CLAUDE_SAFE.fullmatch(want) else CLAUDE_DEFAULT
    m = str(settings.get("model_default") or "")
    MODEL = m if MODEL_SAFE.fullmatch(m) else ""
    new_fam = "agterm" if LAUNCHER == "agterm" else "tmux"
    # Live sessions per terminal; None when it can't be reached (its cards are left alone this tick).
    live = {}
    for fam, list_sessions in (("agterm", agterm_sessions), ("tmux", tmux_sessions)):
        if fam != new_fam and not any(family(c.get("session") or {}) == fam and sid_of(c.get("session") or {})
                                      for c in cards):
            live[fam] = None  # not in use on this machine: don't even ask
            continue
        try:
            live[fam] = list_sessions()
        except Exception as e:
            live[fam] = None
            log(f"{fam} unreachable:", e)
    tidied = set()
    if live["agterm"]:
        try:
            tidied = tidy(cards, st["cards"], live["agterm"])
        except Exception as e:
            log("tidy:", e)
    for c in cards:
        if c["id"] in tidied:  # its session just changed on the board: next tick
            continue
        mv = (c.get("session") or {}).get("move") or {}
        if mv.get("status") in MOVING:  # "Déplacer vers…": this Mac sends it, or receives it, or waits
            try:
                if mv["status"] == "requested" and mv.get("from") == HOST and mv.get("to") != HOST:
                    mv["to_label"] = (st.get("dispatchers", {}).get(mv.get("to")) or {}).get("label") or mv.get("to")
                    send_away(c, live)
                elif mv["status"] == "ready" and mv.get("to") == HOST and c.get("host") == HOST:
                    receive(c)
            except Exception as e:
                log("move", c["id"], e)
            continue
        if c["column"] in ("doing", "done") and sid_of(c.get("session") or {}):
            fresh = any(not m.get("agent") and not m.get("delivered") for m in c.get("comments", [])) \
                or c["session"].get("talk") != c["session"].get("talk_done") \
                or c["session"].get("resume") != c["session"].get("resume_done")
            if c["column"] == "doing" or c["session"].get("status") in OPEN or fresh:
                try:
                    tend(c, live)
                except Exception as e:
                    log("tend", c["id"], e)
    try:
        name_cards(st)
    except Exception as e:
        log("names:", e)
    running = [c["id"] for c in cards if (c.get("session") or {}).get("status") in LIVE]
    auth = login_report(cards)
    api("POST", "/api/heartbeat", {"auth": auth, "host": HOST, "label": LABEL, "projects": projects(), "running": running,
                                   "smalt": os.path.isdir("/Applications/Smalt.app"), "smalt_version": smalt_version(),
                                   "version": VERSION, "ips": IPS,
                                   "launchers": available_launchers(), "launcher": LAUNCHER,
                                   "claude": CLAUDE_DEFAULT, "versions": project_versions(cards, st["cards"])})
    if live[new_fam] is None or settings.get("paused"):
        return
    if auth["ok"] is False:  # logged out: a new card would only open one more dead session
        return
    while len(running) < int(settings.get("max_parallel", 10)):
        card = api("POST", "/api/claim", {"host": HOST})
        if not card:
            break
        try:
            launch(card)
            running.append(card["id"])
        except Exception as e:
            log("launch failed", card["id"], e)
            api("PATCH", f"/api/cards/{card['id']}", {"column": "backlog", "session": {"status": "failed"}})
            api("POST", f"/api/cards/{card['id']}/comments",
                {"who": "agent", "kind": "question", "text": f"Impossible de lancer la session : {e}"})
            break


try:
    with open(os.path.join(HERE, "VERSION")) as _f:
        VERSION = _f.read().strip()[:40] or "?"
except OSError:
    VERSION = "?"
UPDATE_EVERY = int(os.environ.get("ATELIER_UPDATE_EVERY") or 3600)  # seconds; ATELIER_AUTO_UPDATE=0: never
_last_update = 0.0


def spawn_update(*args):
    """`atelier update` in its own session (it restarts this dispatcher when it installs a release)."""
    cli = os.path.join(HERE, "bin", "atelier")
    if not os.path.isfile(cli):   # the Mac app: Sparkle updates it
        return
    logf = open(os.path.expanduser("~/Library/Logs/atelier-update.log"), "a")
    subprocess.Popen([cli, "update", *args], stdout=logf, stderr=logf, stdin=subprocess.DEVNULL, start_new_session=True)


def auto_update():
    """Hourly: `atelier update --auto` (same major version only)."""
    global _last_update
    if os.environ.get("ATELIER_AUTO_UPDATE", "1") == "0" or time.time() - _last_update < UPDATE_EVERY:
        return
    _last_update = time.time()
    spawn_update("--auto")


_update_seen = int(time.time())  # "Mettre à jour" clicked on the board after this dispatcher started: update now


def requested_update(settings):
    global _update_seen
    at = int(settings.get("update_at") or 0)
    if at > _update_seen:
        _update_seen = at
        log("update requested on the board")
        spawn_update()


def main():
    log("dispatcher up on", HOST, "board", BASE, "version", VERSION)
    global _last_update
    _last_update = time.time() - UPDATE_EVERY + min(60, UPDATE_EVERY)  # first check a minute after start
    while True:
        auto_update()
        refresh_ips()
        try:
            tick()
        except Exception as e:
            log("tick:", e)
        time.sleep(TICK)


if __name__ == "__main__":
    main()
