"""Forker: a new card from another one, with its history; its first session continues the original's conversation.
Run: python3 -m unittest discover -s tests"""
import json, os, sys, tempfile, threading, unittest, urllib.request

TMP = tempfile.mkdtemp(prefix="atelier-fork-")
os.environ["ATELIER_ENV_FILE"] = os.devnull
os.environ["DATA"] = os.path.join(TMP, "board.db")
os.environ["ATELIER_AUTH"] = "none"
os.environ.setdefault("ATELIER_MACHINE", "testmac")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server as S  # noqa: E402
import dispatcher as D  # noqa: E402


class Board:
    def __init__(self):
        S.db()
        self.srv = S.ThreadingHTTPServer(("127.0.0.1", 0), S.H)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/api/"

    def __call__(self, method, path, body=None, raw=None):
        req = urllib.request.Request(self.url + path, method=method, data=raw if raw is not None else
                                     json.dumps(body).encode() if body is not None else None,
                                     headers={"X-Atelier": "1", "Content-Type": "application/json"})
        with urllib.request.urlopen(req) as r:
            data = r.read()
            return json.loads(data) if data else None


B = Board()


class ForkCard(unittest.TestCase):
    def test_fork_copies_history(self):
        o = B("POST", "cards", {"title": "Première tâche", "project": "atelier", "labels": ["ui"], "model": "opus"})
        B("POST", f"cards/{o['id']}/comments", {"who": "agent", "kind": "note", "text": "plan"})
        B("POST", f"cards/{o['id']}/comments", {"text": "un retour"})
        B("POST", f"cards/{o['id']}/files?path=shot.png", raw=b"png")
        B("PATCH", f"cards/{o['id']}", {"session": {"claude_id": "11111111-2222-3333-4444-555555555555",
                                                    "cwd": "/Users/x/dev/atelier", "machine": "macA"}})
        f = B("POST", f"cards/{o['id']}/fork", {"title": "Suite", "column": "todo"})
        self.assertNotEqual(f["id"], o["id"])
        self.assertEqual((f["title"], f["project"], f["labels"], f["column"]), ("Suite", "atelier", ["ui"], "todo"))
        self.assertEqual(f["fork"]["from"], o["id"])
        self.assertEqual(f["model"], "opus")
        self.assertEqual(f["fork"]["claude_id"], "11111111-2222-3333-4444-555555555555")
        self.assertEqual(f["fork"]["cwd"], "/Users/x/dev/atelier")
        self.assertEqual([m["text"] for m in f["comments"]], ["plan", "un retour"])
        self.assertTrue(all(m["delivered"] and m["forked"] == o["id"] for m in f["comments"]))
        self.assertEqual([x["name"] for x in f["files"]], ["shot.png"])
        self.assertEqual(f["session"], {})
        st = B("GET", "state")
        self.assertIn(f["id"], next(c for c in st["cards"] if c["id"] == o["id"])["forks"])

    def test_empty_title_keeps_original(self):
        o = B("POST", "cards", {"title": "Garder ce titre"})
        f = B("POST", f"cards/{o['id']}/fork", {})
        self.assertEqual((f["title"], f["column"]), ("Garder ce titre", "backlog"))
        self.assertEqual(f["fork"]["claude_id"], "")


class ForkLaunch(unittest.TestCase):
    def setUp(self):
        self.dev = os.path.realpath(tempfile.mkdtemp(prefix="dev-"))
        os.makedirs(os.path.join(self.dev, "atelier"))
        self.home = tempfile.mkdtemp(prefix="claude-home-")
        self.src = "11111111-2222-3333-4444-555555555555"
        conv = os.path.join(self.home, "projects", D.project_dir_name(os.path.join(self.dev, "atelier")))
        os.makedirs(conv)
        open(os.path.join(conv, self.src + ".jsonl"), "w").close()
        self.cmds, self.calls = [], []
        self.saved = D.DEV, D.claude_homes, D.tmux, D.open_window, D.api, D.LAUNCHER, D.MSGS
        D.DEV, D.LAUNCHER, D.MSGS = self.dev, "tmux", tempfile.mkdtemp(prefix="msgs-")
        D.claude_homes = lambda: [self.home]
        D.tmux = lambda *a: self.cmds.append(a)
        D.open_window = lambda *a: None
        D.api = lambda *a: self.calls.append(a)

    def tearDown(self):
        D.DEV, D.claude_homes, D.tmux, D.open_window, D.api, D.LAUNCHER, D.MSGS = self.saved

    def card(self, **fork):
        return {"id": "abcdef12", "title": "Suite", "project": "atelier", "session": {"status": "starting"},
                "fork": {"from": "0123abcd", "claude_id": self.src, "cwd": os.path.join(self.dev, "atelier"), **fork}}

    def test_first_session_forks_the_conversation(self):
        D.launch(self.card())
        command = self.cmds[0][-1]
        args = command.split(D.RUN, 1)[1].split()
        self.assertEqual(args[0], "abcdef12")
        self.assertEqual(args[1], os.path.join(self.dev, "atelier"))
        self.assertEqual(args[-1], self.src)  # FORK_FROM
        with open(args[-2]) as f:
            self.assertEqual(f.read(), "/board-task abcdef12")
        new = args[3]
        self.assertNotEqual(new, self.src)
        patch = self.calls[0][2]["session"]
        self.assertEqual(patch["claude_id"], new)
        self.assertIn("started", patch)

    def test_conversation_missing_starts_fresh_with_a_note(self):
        D.launch(self.card(claude_id="99999999-2222-3333-4444-555555555555"))
        args = self.cmds[0][-1].split(D.RUN, 1)[1].split()
        self.assertEqual(len(args), 4)  # a plain new session on /board-task
        self.assertTrue(any(c[0] == "POST" and "introuvable" in c[2]["text"] for c in self.calls))

    def test_feedback_resumes_the_forks_own_conversation(self):
        c = self.card()
        own = "22222222-2222-3333-4444-555555555555"
        c["session"] = {"claude_id": own, "cwd": os.path.join(self.dev, "atelier")}
        D.launch(c, resume_text="un retour")
        args = self.cmds[0][-1].split(D.RUN, 1)[1].split()
        self.assertEqual((args[3], len(args)), (own, 5))

    def test_folder_outside_dev_is_not_used(self):
        self.assertIsNone(D.fork_source(self.card(cwd="/etc")))


if __name__ == "__main__":
    unittest.main()
