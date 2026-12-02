import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from primesim_dm import check, cli, deck, termgui  # noqa: E402

DECK = """* t
Rterm_1 x0 0 1k
XIO_1  pad1 zz_late aa_early mid1 io
XPKG_1 ball1 pad1 pkg
XIO_0  pad0 zz_first aa_second mid0 io
"""


class TestTermGui(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.deck = os.path.join(self.dir, "d.sp")
        with open(self.deck, "w") as fh:
            fh.write(DECK)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def model(self):
        dk = deck.read([self.deck])
        floating = check.Checker(dk).floating_nets()
        return termgui.model(dk, floating, source=self.deck)

    def test_instances_in_deck_order_nodes_by_port(self):
        m = self.model()
        self.assertEqual([i["name"] for i in m["instances"]],
                         ["Rterm_1", "XIO_1", "XPKG_1", "XIO_0"])
        xio1 = m["instances"][1]
        self.assertEqual([(n["net"], n["port"]) for n in xio1["nodes"]],
                         [("zz_late", 1), ("aa_early", 2), ("mid1", 3)])
        self.assertEqual(xio1["sub"], "io")
        self.assertEqual(xio1["where"], "d.sp:3")

    def test_taken_names_and_defaults(self):
        m = self.model()
        self.assertIn("rterm_1", m["taken"])
        self.assertEqual(m["defaults"], {"C": "0.001p", "R": "1T"})
        self.assertEqual(m["deck"], self.deck)

    def test_page_is_whole_and_safe(self):
        m = self.model()
        m["instances"][0]["nodes"][0]["net"] = "</script><b>"
        page = termgui.render(m)
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertNotIn("</script><b>", page)
        state = page.split("window.TERM = ", 1)[1].split(";</script>", 1)[0]
        self.assertEqual(json.loads(state)["instances"][0]["nodes"][0]["net"],
                         "</script><b>")

    def test_cli_writes_the_page(self):
        out = os.path.join(self.dir, "term.html")
        self.assertEqual(cli.main(["terminate", self.deck, "--gui",
                                   "-o", out]), 0)
        with open(out) as fh:
            self.assertIn('id="apply"', fh.read())
        self.assertEqual(cli.main(["terminate", self.deck, "--gui"]), 2)


if __name__ == "__main__":
    unittest.main()
