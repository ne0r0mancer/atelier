"""The board tells the page which Mac it is opened on (state.here), so « Parler » is off for a card on another Mac.
Run: python3 -m unittest discover -s tests"""
import os, sys, tempfile, unittest

os.environ.setdefault("ATELIER_DATA", os.path.join(tempfile.mkdtemp(), "board.db"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import server as S  # noqa: E402


class Req:
    here = S.H.here

    def __init__(self, xff=None, addr="127.0.0.1"):
        self.headers = {"X-Forwarded-For": xff} if xff else {}
        self.client_address = (addr, 1234)


D = {"dispatchers": {"mini": {"ips": ["100.64.0.1", "fd7a::1"]}, "book": {"ips": ["100.64.0.2"]}, "old": {}}}


class HereTest(unittest.TestCase):
    def setUp(self):
        self.own = S._OWN[:]
        S._OWN[:] = [["100.64.0.1"]]  # the board runs on "mini"

    def tearDown(self):
        S._OWN[:] = self.own

    def test_tailnet_caller(self):
        self.assertEqual(Req("100.64.0.2").here(D), "book")
        self.assertEqual(Req("fd7a::1, 10.0.0.1").here(D), "mini")

    def test_loopback_is_the_boards_mac(self):
        self.assertEqual(Req().here(D), "mini")

    def test_unknown_caller(self):  # a phone: no machine, the button stays on
        self.assertEqual(Req("100.64.0.9").here(D), "")


class TailnetIpTest(unittest.TestCase):  # the mini reported ["The", "Tailscale", "GUI", "failed"]
    def test_only_tailnet_addresses(self):
        self.assertTrue(S.tailnet_ip("100.111.149.92"))
        self.assertTrue(S.tailnet_ip("fd7a:115c:a1e0::d501:955e"))
        for x in ("The", "GUI", "192.168.1.2", "127.0.0.1", ""):
            self.assertFalse(S.tailnet_ip(x))


if __name__ == "__main__":
    unittest.main()
