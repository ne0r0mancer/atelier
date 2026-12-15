"""« Talk » from another Mac opens smalt://session?claude=…&name=…&mac=… : the page's sessionName() must give the
name dispatcher.py's session_name() gives (the agent's voice_start name), and the dispatcher reports Smalt's version.
Run: python3 -m unittest discover -s tests"""
import json, os, re, shutil, subprocess, sys, tempfile, unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
os.environ["ATELIER_ENV_FILE"] = os.devnull
os.environ.setdefault("ATELIER_MACHINE", "testmac")
os.environ.setdefault("ATELIER_DATA", os.path.join(tempfile.mkdtemp(), "board.db"))
sys.path.insert(0, ROOT)
import dispatcher as D  # noqa: E402

with open(os.path.join(ROOT, "public", "index.html"), encoding="utf-8") as f:
    PAGE = f.read()
TITLES = ["when say we have atelier I want to be able to talk to the task via Smalt if installed ? we have deep link right ?",
          "Pièces jointes sur les cartes", "", "a_b-c d'été !", "Supercalifragilisticexpialidocious_extraordinarily_long"]


def js(expr):
    fns = [PAGE[i:PAGE.index("\n}\n", i) + 3] for i in [PAGE.index("function sessionName")]]
    link = PAGE[PAGE.index("const smaltLink = "):]
    fns.append(link[:link.index(";\n") + 2])
    out = subprocess.run(["node", "-e", "".join(fns) + f"console.log(JSON.stringify({expr}))"],
                         capture_output=True, text=True, check=True).stdout
    return json.loads(out)


@unittest.skipUnless(shutil.which("node"), "needs node")
class LinkTest(unittest.TestCase):
    def test_same_name_as_the_dispatcher(self):
        cards = [{"id": "22ef8938", "title": t} for t in TITLES]
        self.assertEqual(js(f"{json.dumps(cards)}.map(c => sessionName(c))"), [D.session_name(c) for c in cards])

    def test_link(self):  # spaces as %20: Smalt's URLComponents reads "+" as a plus
        c = {"id": "22ef8938", "title": "Talk here", "session": {"claude_id": "3f1c2b9a-1111-4222-8333-444455556666"}}
        self.assertEqual(js(f"smaltLink({json.dumps(c)}, 'macmini')"),
                         "smalt://session?claude=3f1c2b9a-1111-4222-8333-444455556666&name=%2322ef%20Talk%20here&mac=macmini")
        self.assertEqual(js("smaltLink({id: '22ef8938', title: 'x'}, 'macmini')"), "smalt://session?name=%2322ef%20x&mac=macmini")


class VersionTest(unittest.TestCase):
    def test_version_or_empty(self):
        v = D.smalt_version()
        self.assertTrue(v == "" or re.fullmatch(r"\d+(\.\d+){1,3}", v), v)


if __name__ == "__main__":
    unittest.main()
