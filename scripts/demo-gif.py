#!/usr/bin/env python3
"""Record the README demo GIF on a made-up board (no real data, no real agents).

Starts server.py on a throwaway database, fills it with invented projects and cards, then plays a
scripted scene in headless Chromium while it records: a card is written, dragged to To do, an
"agent" (this script, through the API) works on it, asks a question, gets the answer typed on the
card, and moves it to Done. ffmpeg turns the recording into docs/demo.gif.

    python3 scripts/demo-gif.py [--out docs/demo.gif] [--keep]   # needs playwright + ffmpeg
"""
import argparse, json, os, shutil, socket, subprocess, sys, tempfile, threading, time, urllib.request

from playwright.sync_api import sync_playwright

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H = 1280, 760
HOST = "studio-mac"


def free_port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


class Board:
    def __init__(self, port):
        self.base = f"http://127.0.0.1:{port}"

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + "/api/" + path, method=method,
                                     data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json", "X-Atelier": "1"})
        with urllib.request.urlopen(req) as r:
            t = r.read()
            return json.loads(t) if t else None

    def heartbeat(self):
        return self.call("POST", "heartbeat", {"host": HOST, "label": "Studio", "launchers": ["agterm"], "launcher": "agterm",
                                               "projects": ["lumen", "recipes-api", "portfolio"], "version": "demo"})

    def add(self, title, project, column="backlog", **kw):
        return self.call("POST", "cards", {"title": title, "project": project, "column": column, **kw})

    def comment(self, cid, text, kind="note", who="agent"):
        return self.call("POST", f"cards/{cid}/comments", {"text": text, "kind": kind, "who": who})

    def patch(self, cid, body):
        return self.call("PATCH", f"cards/{cid}", body)


def seed(b):
    """The rest of the board: a few invented cards in every column, so the scene happens on a lived-in board."""
    b.add("Dark mode for the settings screen", "lumen")
    b.add("Export recipes as PDF", "recipes-api", labels=["idea"])
    b.add("Compress the hero images", "portfolio")
    d = b.add("Rate limit the public search endpoint", "recipes-api", column="todo")
    b.call("POST", "claim", {"host": HOST})  # takes the oldest To do card: the one above
    b.patch(d["id"], {"name": "Rate limit search", "session": {"status": "running", "started": int(time.time()) - 540,
                                                               "now": {"text": "Running the test suite", "busy": "Testing… (2m 10s)"},
                                                               "tail": "$ pytest tests/test_search.py\n........................ 24 passed in 3.1s",
                                                               "tail_at": int(time.time())}})
    b.comment(d["id"], "Found it: search has no limit at all. Adding a token bucket per IP, 30 requests a minute.")
    for t, p, rep in (("Fix the login redirect loop on Safari", "lumen", "Fixed: the session cookie lacked SameSite=Lax.\n- **Branch** `atelier/3f2a`, one commit, tests pass."),
                      ("Add an RSS feed to the blog", "portfolio", "The feed is at `/feed.xml`.\n- **Checked** in NetNewsWire, 12 posts.")):
        c = b.add(t, p, column="todo")
        b.call("POST", "claim", {"host": HOST})
        b.comment(c["id"], rep, "done")
        b.patch(c["id"], {"column": "done", "session": {"status": "closed"}})


def tail(lines):
    return "\n".join(lines)


POS = [W * 0.6, H * 0.55]


def glide(page, x, y, steps=14):
    """Move the pointer to (x, y) the way a hand would, not in one jump."""
    x0, y0 = POS
    for i in range(1, steps + 1):
        k = i / steps; k = k * k * (3 - 2 * k)
        page.mouse.move(x0 + (x - x0) * k, y0 + (y - y0) * k)
        page.wait_for_timeout(18)
    POS[:] = [x, y]


def click(page, loc):
    r = loc.bounding_box()
    glide(page, r["x"] + min(r["width"] / 2, 60), r["y"] + r["height"] / 2)
    page.mouse.down(); page.mouse.up()


def to_thread(page):
    page.evaluate("const b = document.getElementById('sBody'); b.scrollTo({top: b.scrollHeight, behavior: 'smooth'})")


# Headless Chromium draws no pointer: a dot that follows the mouse, so the drag reads.
CURSOR = """
addEventListener('DOMContentLoaded', () => {
  const d = document.createElement('div');
  d.style.cssText = 'position:fixed;z-index:99999;width:18px;height:18px;margin:-9px 0 0 -9px;border-radius:50%;' +
    'background:rgba(20,20,20,.55);border:2px solid #fff;pointer-events:none;left:-40px;top:-40px;transition:transform .12s';
  document.body.appendChild(d);
  addEventListener('mousemove', e => { d.style.left = e.clientX + 'px'; d.style.top = e.clientY + 'px'; }, true);
  addEventListener('dragover', e => { d.style.left = e.clientX + 'px'; d.style.top = e.clientY + 'px'; }, true);
  addEventListener('mousedown', () => d.style.transform = 'scale(.75)', true);
  addEventListener('mouseup', () => d.style.transform = '', true);
  addEventListener('dragend', () => d.style.transform = '', true);
});
"""


def scene(page, b, cid_box):
    """The 20 seconds the GIF shows. `cid_box` gets the new card's id."""
    pause = page.wait_for_timeout
    pause(600)
    qa = page.locator("#qa")
    click(page, qa)
    qa.press_sequentially("Add a weekly summary email for new signups", delay=38)
    pause(300)
    page.locator("#qaProject").select_option("lumen")
    pause(350)
    click(page, page.locator("#qaSend"))
    pause(600)
    card = page.locator(".card", has_text="weekly summary email").first
    card.wait_for()
    cid = card.get_attribute("data-id"); cid_box.append(cid)
    # drag it from Backlog to To do, with a visible pointer
    todo = page.locator('.col-body[data-col="todo"]').first
    s, t = card.bounding_box(), todo.bounding_box()
    glide(page, s["x"] + s["width"] / 2, s["y"] + 20)
    page.mouse.down()
    glide(page, t["x"] + t["width"] / 2, t["y"] + 50, steps=20)
    page.mouse.up()
    pause(700)
    # the dispatcher claims it, the agent starts
    b.call("POST", "claim", {"host": HOST})
    b.patch(cid, {"name": "Weekly signup email", "details": "Every Monday morning: last week's signups, with their plan and country.", "session": {"status": "running", "started": int(time.time()), "launcher": "agterm",
                                                            "now": {"text": "Reading the mailer module", "busy": "Reading… (4s)"}}})
    moved = page.locator(f'.col-body[data-col="doing"] .card[data-id="{cid}"]')
    moved.wait_for()  # the page polls every few seconds
    pause(900)
    click(page, moved)
    page.locator("#sheet.open, #sheet[aria-hidden=false]").first.wait_for()
    pause(700)
    b.comment(cid, "Got it: a weekly email that lists the week's new signups. Plan: a job in `jobs/`, a template, and a test, on branch `atelier/" + cid[:4] + "`.")
    lines = ["⏺ Read(lumen/mailer.py)", "  ⎿  Read 182 lines", "⏺ Write(jobs/weekly_signups.py)", "  ⎿  Wrote 64 lines"]
    for i in range(1, len(lines) + 1):
        b.patch(cid, {"session": {"tail": tail(lines[:i]), "tail_at": int(time.time()),
                                  "now": {"text": "Writing the weekly job", "busy": "Writing… (%ds)" % (8 + 3 * i)}}})
        pause(450)
    b.comment(cid, "Who should get it: every admin, or only the account owner?", "question")
    b.patch(cid, {"session": {"now": {"text": "Waiting for your answer", "busy": ""}}})
    pause(500)
    to_thread(page)
    pause(1300)
    r = page.locator("#rText")
    click(page, r)
    r.press_sequentially("Only the owner", delay=45)
    pause(250)
    r.press("Enter")
    glide(page, W * 0.7, H * 0.25)
    pause(900)
    lines += ["⏺ Update(jobs/weekly_signups.py)", "  ⎿  Send to account.owner only", "⏺ Bash(pytest tests/test_weekly.py)", "  ⎿  6 passed in 0.8s"]
    b.patch(cid, {"needs_you": False, "session": {"now": {"text": "Updating the job", "busy": "Writing… (31s)"}}})
    pause(400)
    for i in range(5, len(lines) + 1):
        b.patch(cid, {"session": {"tail": tail(lines[:i]), "tail_at": int(time.time()),
                                  "now": {"text": "Running the tests", "busy": "Testing… (%ds)" % (30 + 2 * i)}}})
        pause(420)
    b.comment(cid, "The weekly email works: sent every Monday at 9:00 to the account owner.\n"
                   "- **Branch** `atelier/" + cid[:4] + "`, one commit, 6 tests pass.\n"
                   "- **Preview** with `make preview-weekly`.", "done")
    b.patch(cid, {"column": "done", "session": {"status": "closed", "now": {}}})
    pause(700)
    to_thread(page)
    pause(2000)
    page.keyboard.press("Escape")
    pause(1500)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "demo.gif"))
    ap.add_argument("--width", type=int, default=960)
    ap.add_argument("--fps", type=int, default=10)
    ap.add_argument("--keep", action="store_true", help="keep the work folder (video, frames)")
    a = ap.parse_args()
    work = tempfile.mkdtemp(prefix="atelier-demo-")
    port = free_port()
    env = {**os.environ, "ATELIER_DATA": os.path.join(work, "board.db"), "ATELIER_PORT": str(port), "ATELIER_AUTH": "none",
           "ATELIER_ENV_FILE": os.path.join(work, "none.env"), "ATELIER_BACKUP_DIR": os.path.join(work, "backups"),
           "ATELIER_RELEASES_URL": "http://127.0.0.1:9"}  # no "new version" banner
    srv = subprocess.Popen([sys.executable, os.path.join(ROOT, "server.py")], env=env, cwd=work,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    stop = threading.Event()
    try:
        b = Board(port)
        for _ in range(50):
            try:
                b.heartbeat(); break
            except Exception:
                time.sleep(0.1)
        seed(b)
        threading.Thread(target=lambda: [b.heartbeat() or stop.wait(4) for _ in iter(stop.is_set, True)], daemon=True).start()
        with sync_playwright() as p:
            br = p.chromium.launch()
            ctx = br.new_context(viewport={"width": W, "height": H}, device_scale_factor=1, color_scheme="light",
                                 record_video_dir=work, record_video_size={"width": W, "height": H})
            ctx.add_init_script(CURSOR)
            page = ctx.new_page()
            page.goto(b.base + "/")
            page.wait_for_selector(".card")
            page.wait_for_timeout(1500)
            t0 = time.time()
            scene(page, b, [])
            dur = time.time() - t0
            video = page.video.path()
            ctx.close(); br.close()
        start = max(0.0, os.path.getsize(video) and (float(subprocess.check_output(
            ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video]).strip()) - dur))
        pal = os.path.join(work, "pal.png")
        vf = f"fps={a.fps},scale={a.width}:-1:flags=lanczos"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", video, "-vf", vf + ",palettegen=stats_mode=diff:max_colors=96", pal], check=True)
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-ss", f"{start:.2f}", "-i", video, "-i", pal, "-lavfi",
                        vf + " [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=5:diff_mode=rectangle", a.out], check=True)
        print(f"{a.out}: {os.path.getsize(a.out) / 1e6:.2f} MB, {dur:.1f} s")
    finally:
        stop.set(); srv.terminate()
        if a.keep:
            print("work folder:", work)
        else:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    main()
