"""Claude logged out: the dispatcher pauses the card, holds comments, and brings the session back after /login.
Run: python3 -m unittest discover -s tests"""
import os, sys, time, unittest

os.environ["ATELIER_ENV_FILE"] = os.devnull
os.environ.setdefault("ATELIER_MACHINE", "testmac")
os.environ.setdefault("ATELIER_MACHINE_LABEL", "Mac test")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import dispatcher as D  # noqa: E402

STUCK = """\
 ▐▛███▜▌   Claude Code
   ~/dev/atelier
❯ /board-task fa82f009
⏺ Login reached its time limit · Please run /login
✻ Sautéed for 0s · done 9:55 AM
❯ Retour de B V sur la carte : I logged in in the other session and it doesn't retry
⏺ Login reached its time limit · Please run /login
✻ Cogitated for 0s · done 9:55 AM
────────────────────────────────────────
❯
────────────────────────────────────────
  Not logged in · Run /login
"""

WORKED_THEN_STUCK = """\
❯ /board-task fa82f009
⏺ Read(dispatcher.py)
  ⎿  Read 400 lines
⏺ Bash(git status)
  ⎿  API Error: 401 {"type":"error","error":{"type":"authentication_error","message":"OAuth token has expired. Please obtain a new token or refresh your existing token."}} · Please run /login
"""

BACK_AT_WORK = STUCK.replace("────────────────────────────────────────\n❯\n", """\
❯ La connexion à Claude est revenue : reprends la carte fa82f009
⏺ Je reprends : je relis la carte.
✶ Thinking… (3s · ↓ 120 tokens)
────────────────────────────────────────
❯
""", 1)

NORMAL = """\
❯ /board-task 1234abcd
⏺ I'll fix the login message in the README: it says "Please run /login" when logged out.
⏺ Update(README.md)
"""


class Screen(unittest.TestCase):
    def test_stuck_screen(self):
        self.assertTrue(D.logged_out(STUCK))
        self.assertTrue(D.never_ran(STUCK))

    def test_error_after_work(self):
        self.assertTrue(D.logged_out(WORKED_THEN_STUCK))
        self.assertFalse(D.never_ran(WORKED_THEN_STUCK))

    def test_back_at_work(self):
        self.assertFalse(D.logged_out(BACK_AT_WORK))

    def test_normal_output_mentioning_login(self):
        self.assertFalse(D.logged_out(NORMAL))

    def test_footer_only_at_start(self):
        self.assertTrue(D.logged_out("❯ \n  Not logged in · Run /login\n"))


class Tend(unittest.TestCase):
    """tend() on a fake session: the screen comes from `screen`, what is typed lands in `typed`."""

    def setUp(self):
        self.screen, self.typed, self.patches, self.launched, self.auth = STUCK, [], [], [], False
        self.saved = {k: getattr(D, k) for k in ("term_text", "term_type", "api", "auth_state", "launch", "stop_session")}
        D.term_text = lambda s, lines=60: self.screen
        D.term_type = lambda s, text: self.typed.append(text)
        D.api = lambda method, path, body=None: self.patches.append(body) if method == "PATCH" else None
        D.auth_state = lambda cmd, max_age=None: {"ok": self.auth, "at": time.time(), "expires": "2027-01-01T00:00:00Z"}
        D.launch = lambda card, resume_text=None, cwd=None: self.launched.append(resume_text)
        D.stop_session = lambda s, interrupt=True: None
        D.time.sleep = lambda x: None

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(D, k, v)
        D.time.sleep = time.sleep

    def card(self, **session):
        return {"id": "fa82f009", "title": "t", "column": "doing", "comments": [
            {"id": "c1", "who": "B V", "text": "tu es là ?"}],
            "session": {"status": "running", "agterm": "abc", "remote": "x", **session}}

    def merged(self):
        out = {}
        for p in self.patches:
            out.setdefault("session", {}).update(p.get("session", {}))
            out.update({k: v for k, v in p.items() if k != "session"})
        return out

    def test_logged_out_pauses_and_holds_comments(self):
        D.tend(self.card(), {"agterm": {"abc": {"name": "", "bare": False}}})
        p = self.merged()
        self.assertTrue(p["session"]["auth_out"])
        self.assertIn("Paused", p["session"]["now"]["text"])
        self.assertNotIn("needs_you", p)       # no "besoin de toi" per card: the banner says it once per Mac
        self.assertNotIn("delivered", p)       # the comment waits for the login
        self.assertEqual(self.typed, [])

    def test_login_back_retries_in_place(self):
        self.auth = True
        D.tend(self.card(auth_out=1), {"agterm": {"abc": {"name": "", "bare": False}}})
        self.assertEqual(self.typed, ["/board-task fa82f009\n", "Retour de B V sur la carte : tu es là ?\n"])
        p = self.merged()
        self.assertEqual(p["delivered"], ["c1"])
        self.assertEqual(p["session"]["auth_tries"], 1)

    def test_still_stuck_restarts_with_resume(self):
        self.auth, self.screen = True, WORKED_THEN_STUCK
        D.tend(self.card(auth_out=1, auth_tries=1, auth_try_at=1, auth_exp="2027-01-01T00:00:00Z"), {"agterm": {"abc": {"name": "", "bare": False}}})
        self.assertEqual(self.typed, [])
        self.assertEqual(len(self.launched), 1)
        self.assertTrue(self.launched[0].startswith("La connexion à Claude est revenue"))

    def test_waits_between_tries(self):
        self.auth = True
        D.tend(self.card(auth_out=1, auth_tries=1, auth_try_at=int(time.time())), {"agterm": {"abc": {"name": "", "bare": False}}})
        self.assertEqual((self.typed, self.launched), ([], []))

    def test_back_at_work_clears_pause(self):
        self.screen = BACK_AT_WORK
        D.tend(self.card(auth_out=1, auth_tries=1, auth_try_at=int(time.time())), {"agterm": {"abc": {"name": "", "bare": False}}})
        p = self.merged()
        self.assertEqual(p["session"]["auth_out"], 0)
        self.assertEqual(p["delivered"], ["c1"])  # back to normal: held comments go in


class Report(unittest.TestCase):
    def test_no_claim_while_logged_out(self):
        saved = D.auth_state
        try:
            D.auth_state = lambda cmd, max_age=None: {"ok": True, "at": 0, "expires": ""}
            stuck = [{"id": "a1b2c3d4", "column": "doing",
                      "session": {"status": "running", "auth_out": 1, "auth_tries": D.AUTH_TRIES}}]
            self.assertIs(D.login_report(stuck)["ok"], False)  # logged in on paper, refused in fact
            self.assertIs(D.login_report([])["ok"], True)
            D.auth_state = lambda cmd, max_age=None: {"ok": False, "at": 0, "expires": ""}
            self.assertIs(D.login_report([])["ok"], False)
        finally:
            D.auth_state = saved


if __name__ == "__main__":
    unittest.main()
