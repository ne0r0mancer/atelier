"""The card's Claude model reaches run-card: the card's choice, else the board's default, else none.
Run: python3 -m unittest discover -s tests"""
import os, subprocess, sys, unittest

os.environ["ATELIER_ENV_FILE"] = os.devnull
os.environ.setdefault("ATELIER_MACHINE", "testmac")
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import dispatcher as D  # noqa: E402


class ModelTest(unittest.TestCase):
    def setUp(self):
        self.saved = D.MODEL

    def tearDown(self):
        D.MODEL = self.saved

    def test_card_model_wins(self):
        D.MODEL = "sonnet"
        self.assertIn("ATELIER_MODEL=opus ", D.board_env({"model": "opus"}))

    def test_board_default(self):
        D.MODEL = "sonnet"
        self.assertIn("ATELIER_MODEL=sonnet ", D.board_env({"model": ""}))

    def test_none(self):
        D.MODEL = ""
        self.assertNotIn("ATELIER_MODEL", D.board_env({}))

    def test_unsafe_model_ignored(self):
        D.MODEL = ""
        self.assertNotIn("ATELIER_MODEL", D.board_env({"model": "opus; rm -rf ~"}))

    def test_run_card_passes_model(self):
        """run-card turns ATELIER_MODEL into --model, and drops anything unsafe."""
        script = open(D.RUN).read().split("# Remote Control")[0].split("model=();")[1]
        for model, want in (("opus", "--model opus"), ("", ""), ("opus[1m]", ""), ("a;b", "")):
            out = subprocess.run(["zsh", "-c", "model=();" + script + 'print -r -- "${model[@]}"'],
                                 env={**os.environ, "ATELIER_MODEL": model}, capture_output=True, text=True).stdout.strip()
            self.assertEqual(out, want, model)


if __name__ == "__main__":
    unittest.main()
