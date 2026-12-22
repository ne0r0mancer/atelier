"""agterm restarted: its tabs come back as empty shells. Those of finished cards are closed, a card in progress offers
to resume its conversation; a card started twice does not leave its first session behind.
Run: python3 -m unittest discover -s tests"""
import os, sys, tempfile, time, unittest
from unittest import mock

os.environ["ATELIER_ENV_FILE"] = os.devnull
os.environ.setdefault("ATELIER_MACHINE", "testmac")
os.environ.setdefault("ATELIER_DATA", os.path.join(tempfile.mkdtemp(), "board.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import dispatcher as D  # noqa: E402

CID = "11111111-2222-3333-4444-555555555555"
NOW = time.time()


def card(id="abcd1234", column="done", **kw):
    s = {"status": "running", "agterm": "tab1", "claude_id": CID, "started": NOW - 9000, **kw.pop("session", {})}
    return {"id": id, "title": "Une carte", "column": column, "comments": [], "session": s, **kw}


def tab(name="#abcd Une carte", bare=True):
    return {"name": name, "bare": bare}


class Restart(unittest.TestCase):
    def setUp(self):
        self.api, self.agt = mock.Mock(), mock.Mock(return_value="")
        self.launch, self.procs, self.started = mock.Mock(), "", NOW - 600
        for k, v in {"api": self.api, "agt": self.agt, "launch": self.launch, "log": mock.Mock(), "CLOSE_ON_DONE": True,
                     "processes": lambda: self.procs, "agterm_started": lambda: self.started}.items():
            p = mock.patch.object(D, k, v)
            p.start()
            self.addCleanup(p.stop)

    def closed(self):
        return [c.args[-1] for c in self.agt.call_args_list if c.args[:2] == ("session", "close")]

    def posts(self):
        return [c.args[2] for c in self.api.call_args_list if c.args[0] == "POST"]

    def tidy(self, cards, tabs):
        return D.tidy(cards, cards, tabs)

    def test_bare_shell(self):
        self.assertTrue(D.bare_shell({"realized": True}))
        self.assertTrue(D.bare_shell({"foreground": ["-zsh"]}))
        self.assertTrue(D.bare_shell({"foreground": ["/bin/zsh", "-l"]}))
        self.assertFalse(D.bare_shell({"foreground": ["/bin/zsh", "-l", "/x/run-card", "abcd1234"]}))
        self.assertFalse(D.bare_shell({"foreground": ["claude", "--resume"]}))
        self.assertFalse(D.bare_shell({"realized": False}))

    def test_done_and_archived_tabs_close_without_a_question(self):
        for c in (card(), card(column="doing", archived=1), card(needs_you=True, session={"status": "closed"})):
            self.agt.reset_mock()
            self.assertEqual(self.tidy([c], {"tab1": tab()}), {c["id"]})
            self.assertEqual(self.closed(), ["tab1"])
        self.assertEqual(self.posts(), [])

    def test_doing_offers_to_resume_once(self):
        c, tabs = card(column="doing"), {"tab1": tab()}
        self.tidy([c], tabs)
        self.assertEqual((self.closed(), tabs), (["tab1"], {}))
        self.assertEqual([p["kind"] for p in self.posts()], ["question"])
        c["session"]["status"] = "closed"
        self.tidy([c], {"tab1": tab()})
        self.assertEqual(len(self.posts()), 1)

    def test_left_alone(self):
        for why, c, t in (("Claude runs", card(), tab(bare=False)),
                          ("quit by hand since", card(column="doing", session={"opened": NOW - 60}), tab()),
                          ("backlog", card(column="backlog"), tab()),
                          ("moving", card(column="doing", session={"move": {"status": "packing"}}), tab())):
            with self.subTest(why):
                self.assertEqual(self.tidy([c], {"tab1": t}), set())
                self.assertEqual(self.closed(), [])
        self.procs = f"claude --resume {CID}"
        self.assertEqual(self.tidy([card()], {"tab1": tab()}), set())
        self.procs, self.started = "", NOW - 5  # agterm is still restoring
        self.assertEqual(self.tidy([card()], {"tab1": tab()}), set())
        self.assertEqual(self.closed(), [])

    def test_renamed_tab_stays(self):
        self.tidy([card(column="doing")], {"tab1": tab("paste fix")})
        self.assertEqual((self.closed(), len(self.posts())), ([], 1))

    def test_close_on_done_off(self):
        with mock.patch.object(D, "CLOSE_ON_DONE", False):
            self.tidy([card()], {"tab1": tab(), "old": tab()})
        self.assertEqual(self.closed(), [])

    def test_leftover_tab_of_a_card_started_twice(self):
        done = card(session={"status": "closed", "agterm": "gone"})
        self.tidy([done], {"old": tab(), "mine": tab("#ffff autre chose"), "busy": tab(bare=False)})
        self.assertEqual(self.closed(), ["old"])
        self.agt.reset_mock()
        self.tidy([{**done, "column": "doing"}], {"old": tab()})
        self.tidy([done, card(id="abcd9999", session={"agterm": "x"})], {"old": tab()})  # two cards #abcd: whose?
        self.assertEqual(self.closed(), [])

    def test_resume_button(self):
        D.tend(card(column="doing", session={"status": "closed", "resume": 5}), {"agterm": {}})
        self.assertIn("abcd1234", self.launch.call_args.kwargs["resume_text"])
        self.assertEqual(self.api.call_args.args[2]["session"], {"resume_done": 5})

    def test_comment_is_never_typed_into_an_empty_shell(self):
        c = card(column="doing", comments=[{"id": "m1", "who": "moi", "text": "continue"}])
        D.tend(c, {"agterm": {"tab1": tab()}})
        self.assertEqual([x.args[1] for x in self.agt.call_args_list], ["close"])
        self.assertIn("continue", self.launch.call_args.kwargs["resume_text"])


class StartedTwice(unittest.TestCase):
    def test_launch_closes_the_former_session(self):
        for host, want in ((D.HOST, 1), ("othermac", 0)):
            c = card(column="doing", session={"agterm": None, "claude_id": None,
                                              "prev": {"agterm": "tab0", "machine": host}})
            with mock.patch.object(D, "stop_session") as stop, mock.patch.object(D, "api"), \
                    mock.patch.object(D, "log"), mock.patch.object(D, "active_session", return_value=None), \
                    mock.patch.object(D, "agt", return_value='{"result": {"id": "tab1"}}'):
                D.launch(c)
            self.assertEqual(stop.call_count, want)


if __name__ == "__main__":
    unittest.main()
