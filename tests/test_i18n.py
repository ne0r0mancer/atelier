"""The board in English by default, in French on demand: every text of the page has its French in public/i18n-fr.js,
and the server and the dispatcher write in the board's language.
Run: python3 -m unittest discover -s tests"""
import json, os, re, sys, tempfile, unittest

ROOT = os.path.join(os.path.dirname(__file__), "..")
os.environ["ATELIER_ENV_FILE"] = os.devnull
os.environ.setdefault("ATELIER_MACHINE", "testmac")
os.environ["ATELIER_DATA"] = os.path.join(tempfile.mkdtemp(), "board.db")
sys.path.insert(0, ROOT)
import dispatcher as D  # noqa: E402
import server as S  # noqa: E402

PAGE = open(os.path.join(ROOT, "public", "index.html"), encoding="utf-8").read()
JS = PAGE[PAGE.index("const COLS = ["):PAGE.rindex("</script>")]
_fr = open(os.path.join(ROOT, "public", "i18n-fr.js"), encoding="utf-8").read()
FR = json.loads(_fr[_fr.index("window.FR = ") + 12:_fr.rindex("}") + 1])
ACCENTS = re.compile(r"[àâçéèêëîïôûùüÿœ«»]", re.I)
SAME = {"Backlog", "To do", "Done", "Pause", "Agents", "Archives", "Machines", "Release ", "agent · question", "{0} working"}


def skip_str(s, i):
    q = s[i]; i += 1
    while s[i] != q:
        i += 2 if s[i] == "\\" else 1
    return i + 1


def skip_tpl(s, i):  # s[i] is a backtick -> index after the closing one, and the template's texts
    i += 1; texts, buf = [], ""
    while s[i] != "`":
        if s[i] == "\\":
            buf += s[i + 1]; i += 2
        elif s.startswith("${", i):
            texts.append(buf); buf = ""; depth, i = 0, i + 2
            while depth or s[i] != "}":
                if s[i] in "'\"":
                    i = skip_str(s, i); continue
                if s[i] == "`":
                    i = skip_tpl(s, i)[0]; continue
                depth += {"{": 1, "}": -1}.get(s[i], 0); i += 1
            i += 1
        else:
            buf += s[i]; i += 1
    return i + 1, texts + [buf]


def keys():
    """The key of every T`…` and T('…') in the page."""
    out = []
    for m in re.finditer(r"\bT(`|\(')", JS):
        i = m.end() - 1
        if m.group(1) == "`":
            texts = skip_tpl(JS, i)[1]
            out.append("".join(t + ("{%d}" % n if n < len(texts) - 1 else "") for n, t in enumerate(texts)))
        else:
            j = skip_str(JS, i)
            out.append(re.sub(r"\\(.)", r"\1", JS[i + 1:j - 1]))
    return out


class PageTest(unittest.TestCase):
    def test_every_text_has_its_french(self):
        ks = keys()
        self.assertGreater(len(ks), 300)
        missing = sorted({k for k in ks if k not in FR and k not in SAME and re.search(r"[a-z]{3}", k)})
        self.assertEqual(missing, [], "add them to public/i18n-fr.js")

    def test_page_is_written_in_english(self):
        """French only in i18n-fr.js: none in the markup, nor in the strings of the script (comments aside)."""
        markup = PAGE[PAGE.index("<body>"):PAGE.index("const COLS = [")]
        self.assertEqual(ACCENTS.findall(markup.replace("Français", "")), [])  # the language picker says it in French
        code = "\n".join(re.sub(r"(^|\s)//.*$", "", line) for line in JS.splitlines() if not line.lstrip().startswith(("//", "/*", "*")))
        self.assertEqual([x for x in code.splitlines() if ACCENTS.search(x)], [])

    def test_placeholders_match(self):
        for k, v in FR.items():
            for n in re.findall(r"\{(\d)\}", v):
                self.assertLess(int(n), 6, (k, v))
            for n in re.findall(r"\{(\d)\}", k):
                self.assertIn("{%s}" % n, v + "{1}{2}{3}", (k, v))  # French may drop a plural suffix, never a value

    def test_english_by_default(self):
        self.assertIn('<html lang="en">', PAGE)
        self.assertIn("localStorage.getItem('atelier.lang') === 'fr' ? 'fr' : 'en'", PAGE)


class ServerTest(unittest.TestCase):
    def tearDown(self):
        S.LANG[0] = "en"

    def test_language_follows_the_board(self):
        d = S.load()
        self.assertEqual(S.LANG[0], "en")
        self.assertEqual(S.tr("no card", "aucune carte"), "no card")
        d["settings"]["lang"] = "fr"
        S.save(d)
        S.load()
        self.assertEqual(S.tr("no card", "aucune carte"), "aucune carte")
        d["settings"]["lang"] = "en"
        S.save(d)


class DispatcherTest(unittest.TestCase):
    def tearDown(self):
        D.LANG = "en"

    def test_notes_in_the_board_language(self):
        self.assertIn("logged out", D.paused_text())
        D.LANG = "fr"
        self.assertIn("déconnecté", D.paused_text())

    def test_agent_prompts_stay_as_they_are(self):
        """What is typed to agents is for the skill, not the person: it does not change with the language."""
        D.LANG = "en"
        self.assertIn("Retour de", D.retry_text({"id": "abc"}, False, [{"who": "moi", "text": "ok"}]))


if __name__ == "__main__":
    unittest.main()
