"""Atelier.app: the board in a native window, with the board server and this Mac's dispatcher inside.

Settings live in ~/Library/Application Support/Atelier/settings.json (edited in the app: Atelier > Réglages),
cards in board.json next to it. Updates come through Sparkle (see build.sh and docs/plans/auto-update.md).
Nothing here reads ~/.config/atelier/env: the app and a script install (`atelier`) never mix their settings.
"""
import json, os, re, socket, subprocess, sys, threading, time, urllib.request

APP_NAME = "Atelier"
SUPPORT = os.path.expanduser("~/Library/Application Support/Atelier")
SETTINGS = os.path.join(SUPPORT, "settings.json")
LOG = os.path.expanduser("~/Library/Logs/Atelier.log")
# Inside the .app, PyInstaller puts data files in Contents/Resources (sys._MEIPASS points at Contents/Frameworks).
ROOT = os.path.normpath(os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
                                     "..", "Resources")) if getattr(sys, "frozen", False) \
    else os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def computer_name():
    try:
        return subprocess.run(["scutil", "--get", "ComputerName"], capture_output=True, text=True, timeout=5).stdout.strip()
    except Exception:
        return socket.gethostname().split(".")[0]


def defaults():
    host = re.sub(r"[^a-z0-9-]+", "-", socket.gethostname().split(".")[0].lower()).strip("-")[:40] or "mac"
    return {"run_board": True, "port": 8904, "board_url": "", "run_agents": True,
            "machine": host, "label": computer_name() or host, "projects": os.path.expanduser("~/dev"),
            "claude": "claude", "feed_url": "", "auto_update": True}


def load_settings():
    s = defaults()
    try:
        with open(SETTINGS) as f:
            s.update(json.load(f))
        s["_saved"] = True
    except (OSError, ValueError):
        s["_saved"] = False
    return s


def save_settings(s):
    os.makedirs(SUPPORT, exist_ok=True)
    clean = {k: v for k, v in s.items() if not k.startswith("_")}
    tmp = SETTINGS + ".tmp"
    with open(tmp, "w") as f:
        json.dump(clean, f, indent=2)
    os.replace(tmp, SETTINGS)


def board_url(s):
    return f"http://127.0.0.1:{int(s['port'])}" if s["run_board"] else s["board_url"].rstrip("/")


def port_free(port):
    with socket.socket() as so:
        so.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            so.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def app_version():
    try:
        with open(os.path.join(ROOT, "VERSION")) as f:
            return f.read().strip()
    except OSError:
        return "?"


def configure_env(s):
    """What server.py and dispatcher.py read, set before they are imported."""
    env = {
        "ATELIER_ROOT": ROOT,
        "ATELIER_ENV_FILE": os.path.join(SUPPORT, "env-unused"),  # never ~/.config/atelier/env
        "ATELIER_URL": board_url(s),
        "ATELIER_PORT": str(int(s["port"])),
        "ATELIER_DATA": os.path.join(SUPPORT, "board.json"),
        "ATELIER_AUTH": "none",
        "ALLOWED_LOGINS": "",
        "ATELIER_MACHINE": s["machine"],
        "ATELIER_MACHINE_LABEL": s["label"],
        "ATELIER_PROJECTS": os.path.expanduser(s["projects"]),
        "ATELIER_CLAUDE": s.get("claude") or "claude",
        "PATH": ":".join([os.path.expanduser("~/.local/bin"), "/opt/homebrew/bin", "/usr/local/bin",
                          "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
    }
    os.environ.update(env)


def start_services(s):
    errors = []
    if s["run_board"]:
        if not port_free(int(s["port"])):
            errors.append(f"Le port {s['port']} est déjà pris : choisis-en un autre dans les réglages.")
        else:
            import server
            threading.Thread(target=server.main, name="board", daemon=True).start()
    url = board_url(s)
    for _ in range(40):
        try:
            urllib.request.urlopen(url + "/api/state", timeout=1).read()
            break
        except Exception:
            time.sleep(0.25)
    else:
        errors.append(f"Le board ne répond pas sur {url}.")
    if s["run_agents"] and not errors:
        import dispatcher
        threading.Thread(target=dispatcher.main, name="dispatcher", daemon=True).start()
    return errors


# ---------------------------------------------------------------- settings window

SETTINGS_HTML = r"""<!doctype html><html lang="fr"><head><meta charset="utf-8"><style>
:root{--bg:#f4f1ec;--surface:#fffdf9;--text:#1a1a18;--muted:#6f6a64;--border:#ddd8d0;--accent:#c44b2b}
@media (prefers-color-scheme:dark){:root{--bg:#16150f;--surface:#201f19;--text:#ece7dd;--muted:#a19a90;--border:#36342c;--accent:#e0694a}}
body{margin:0;padding:22px 26px;background:var(--bg);color:var(--text);font:14px/1.5 -apple-system,system-ui,sans-serif}
h1{font:600 20px/1.2 -apple-system,system-ui;margin:0 0 4px}.sub{color:var(--muted);margin:0 0 18px}
fieldset{border:1px solid var(--border);border-radius:10px;background:var(--surface);margin:0 0 14px;padding:12px 14px}
legend{font-weight:600;padding:0 4px}label{display:block;margin:8px 0 2px}
input[type=text],input[type=number]{width:100%;box-sizing:border-box;padding:6px 8px;border:1px solid var(--border);border-radius:6px;background:var(--bg);color:var(--text);font:inherit}
.row{display:flex;gap:8px;align-items:center;margin:6px 0}.hint{color:var(--muted);font-size:12px}
.err{color:var(--accent);margin:8px 0}button{font:600 14px -apple-system,system-ui;padding:8px 16px;border-radius:8px;border:0;background:var(--accent);color:#fff;cursor:pointer}
</style></head><body>
<h1>Réglages d'Atelier</h1><p class="sub">Version <span id="ver"></span>. Enregistrer relance l'app.</p>
<div class="err" id="err"></div>
<fieldset><legend>Board</legend>
<div class="row"><input type="radio" name="b" id="b_here"><label for="b_here" style="margin:0">Le board tourne sur ce Mac</label></div>
<label for="port">Port</label><input type="number" id="port" min="1024" max="65535">
<div class="row"><input type="radio" name="b" id="b_remote"><label for="b_remote" style="margin:0">Se connecter à un board existant</label></div>
<label for="board_url">URL du board</label><input type="text" id="board_url" placeholder="https://mon-mac.tailnet.ts.net/board">
</fieldset>
<fieldset><legend>Agents sur ce Mac</legend>
<div class="row"><input type="checkbox" id="run_agents"><label for="run_agents" style="margin:0">Lancer des agents Claude sur ce Mac</label></div>
<label for="label">Nom de la machine</label><input type="text" id="label">
<label for="machine">Identifiant</label><input type="text" id="machine"><div class="hint">minuscules, chiffres, tirets</div>
<label for="projects">Dossier des projets</label><input type="text" id="projects">
<label for="claude">Commande Claude</label><input type="text" id="claude"><div class="hint">claude, ou un autre (ex. claude-2)</div>
</fieldset>
<fieldset><legend>Mises à jour</legend>
<div class="row"><input type="checkbox" id="auto_update"><label for="auto_update" style="margin:0">Installer les mises à jour automatiquement</label></div>
<label for="feed_url">Flux (laisser vide pour le flux officiel)</label><input type="text" id="feed_url">
</fieldset>
<button id="save">Enregistrer et relancer</button>
<script>
const ids=["port","board_url","label","machine","projects","claude","feed_url"];
window.addEventListener("pywebviewready",async()=>{
  const s=await pywebview.api.get();document.getElementById("ver").textContent=s._version;
  ids.forEach(k=>document.getElementById(k).value=s[k]);
  document.getElementById(s.run_board?"b_here":"b_remote").checked=true;
  document.getElementById("run_agents").checked=s.run_agents;document.getElementById("auto_update").checked=s.auto_update;
  document.getElementById("err").textContent=s._errors||"";
  document.getElementById("save").onclick=async()=>{
    const o={};ids.forEach(k=>o[k]=document.getElementById(k).value.trim());
    o.port=parseInt(o.port||"8904");o.run_board=document.getElementById("b_here").checked;
    o.run_agents=document.getElementById("run_agents").checked;o.auto_update=document.getElementById("auto_update").checked;
    const r=await pywebview.api.save(o);document.getElementById("err").textContent=r||"";
  };
});
</script></body></html>"""


class SettingsApi:
    def __init__(self, s, errors):
        self.s, self.errors = s, errors

    def get(self):
        return {**self.s, "_version": app_version(), "_errors": " ".join(self.errors)}

    def save(self, o):
        s = {**defaults(), **{k: v for k, v in self.s.items() if not k.startswith("_")}}
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,39}", o.get("machine", "")):
            return "Identifiant : minuscules, chiffres et tirets."
        if not re.fullmatch(r"[A-Za-z0-9._/~-]+", o.get("claude", "")):
            return "Commande Claude : un seul mot (ex. claude ou claude-2)."
        if not o.get("run_board") and not re.match(r"https?://", o.get("board_url", "")):
            return "Donne l'URL du board (http:// ou https://)."
        if o.get("run_board") and int(o["port"]) != int(self.s["port"]) and not port_free(int(o["port"])):
            return f"Le port {o['port']} est déjà pris."
        for k in ("run_board", "port", "board_url", "run_agents", "machine", "label", "projects", "claude", "feed_url", "auto_update"):
            s[k] = o.get(k, s[k])
        save_settings(s)
        relaunch()
        return ""


def relaunch():
    bundle = bundle_path()
    if bundle:
        subprocess.Popen(["/bin/sh", "-c", f'sleep 1; open -n "{bundle}"'])
    os._exit(0)


def bundle_path():
    if not getattr(sys, "frozen", False):
        return None
    p = os.path.abspath(sys.executable)
    while p != "/" and not p.endswith(".app"):
        p = os.path.dirname(p)
    return p if p.endswith(".app") else None


# ---------------------------------------------------------------- Sparkle

_updater = {}


def start_sparkle(s):
    """Sparkle's standard updater, driven from Python through PyObjC. Only inside the signed .app."""
    if not getattr(sys, "frozen", False):
        return
    try:
        import objc
        from Foundation import NSBundle, NSObject
        fw = os.path.join(NSBundle.mainBundle().privateFrameworksPath(), "Sparkle.framework")
        objc.loadBundle("Sparkle", globals(), bundle_path=fw)
        Controller = objc.lookUpClass("SPUStandardUpdaterController")

        class UpdaterDelegate(NSObject):
            # SPUUpdaterDelegate: the feed from the settings, else SUFeedURL from Info.plist (nil)
            @objc.signature(b"@@:@")
            def feedURLStringForUpdater_(self, updater):
                return s.get("feed_url") or None

        delegate = UpdaterDelegate.alloc().init()
        ctrl = Controller.alloc().initWithStartingUpdater_updaterDelegate_userDriverDelegate_(False, delegate, None)
        updater = ctrl.updater()
        updater.setAutomaticallyChecksForUpdates_(True)
        updater.setAutomaticallyDownloadsUpdates_(bool(s.get("auto_update", True)))
        updater.setUpdateCheckInterval_(3600)
        res = updater.startUpdater_(None)
        ok, err = res if isinstance(res, tuple) else (res, None)
        _updater.update(ctrl=ctrl, delegate=delegate, updater=updater)
        log("sparkle started" if ok else f"sparkle failed to start: {err}", "feed:", s.get("feed_url") or "(Info.plist)")
        updater.checkForUpdatesInBackground()
    except Exception as e:
        log("sparkle:", e)


def check_for_updates():
    ctrl = _updater.get("ctrl")
    if ctrl:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(ctrl.checkForUpdates_, None)


# ---------------------------------------------------------------- main

def log(*a):
    print(time.strftime("%H:%M:%S"), *a, flush=True)


def main():
    os.makedirs(SUPPORT, exist_ok=True)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    if getattr(sys, "frozen", False):
        sys.stdout = sys.stderr = open(LOG, "a", buffering=1)
    log("Atelier", app_version(), "starting, resources at", ROOT)
    import webview
    from webview.menu import Menu, MenuAction

    # Télécharger on a card's file: without this WKWebView drops it (pywebview turns downloads off by default).
    webview.settings["ALLOW_DOWNLOADS"] = True

    s = load_settings()
    configure_env(s)
    errors = start_services(s) if s["_saved"] else []
    if "/AppTranslocation/" in (bundle_path() or ""):
        # Launched in place from a download: macOS runs a read-only copy, and updates can't replace it.
        errors.append("Atelier tourne depuis le dossier de téléchargement : glisse-le dans Applications avec le Finder, "
                      "puis relance-le, sinon les mises à jour ne peuvent pas s'installer.")
    first_run = not s["_saved"]
    if first_run and s["run_board"] and not port_free(int(s["port"])):
        for p in range(int(s["port"]) + 1, int(s["port"]) + 50):
            if port_free(p):
                s["port"] = p
                break

    api = SettingsApi(s, errors)

    def open_settings():
        webview.create_window("Réglages", html=SETTINGS_HTML, js_api=api, width=520, height=720)

    if first_run or errors:
        if first_run:
            errors.append("Bienvenue. Vérifie ces réglages puis enregistre : Atelier démarre.")
        webview.create_window("Atelier", html=SETTINGS_HTML, js_api=api, width=520, height=760)
    else:
        webview.create_window("Atelier", board_url(s), width=1280, height=820, min_size=(420, 500))

    menu = [Menu("Atelier", [MenuAction("Réglages…", open_settings),
                             MenuAction("Rechercher des mises à jour…", check_for_updates)])]

    def on_start():
        from PyObjCTools import AppHelper
        AppHelper.callAfter(start_sparkle, s)

    webview.start(on_start, menu=menu, private_mode=False,
                  storage_path=os.path.join(SUPPORT, "webview"))


if __name__ == "__main__":
    main()
