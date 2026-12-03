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
        self.assertEqual(m["defaults"], {"C": "0.001p", "R": "1T", "V": "0"})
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
        self.assertEqual(cli.main(["terminate", self.deck, "--gui", "html",
                                   "-o", out]), 0)
        with open(out) as fh:
            self.assertIn('id="apply"', fh.read())
        self.assertEqual(cli.main(["terminate", self.deck, "--gui",
                                   "html"]), 2)
        # the window saves a .inc, not a page
        self.assertEqual(cli.main(["terminate", self.deck, "--gui",
                                   "-o", out]), 2)

    def test_inc_text_groups_and_numbers(self):
        m = self.model()
        idx = dict((inst["name"], i) for i, inst in enumerate(m["instances"]))
        terms = {(idx["XIO_0"], "mid0"): {"kind": "C", "value": "0.001p",
                                          "to": "0"},
                 (idx["XIO_1"], "aa_early"): {"kind": "R", "value": "50",
                                              "to": "vtt"},
                 (idx["XIO_1"], "zz_late"): {"kind": "R", "value": "50",
                                             "to": "0"}}
        text, count = termgui.inc_text(m, terms, stamp="now")
        self.assertEqual(count, 3)
        lines = [l for l in text.splitlines() if l[:1] in "RC"]
        # deck order (XIO_1 before XIO_0), port order inside; Rterm_1 is
        # the deck's own, so R numbering starts at 2
        self.assertEqual([l.split()[:4] for l in lines],
                         [["Rterm_2", "zz_late", "0", "50"],
                          ["Rterm_3", "aa_early", "vtt", "50"],
                          ["Cterm_1", "mid0", "0", "0.001p"]])
        self.assertIn("$ XIO_1 port 1 (d.sp:3)", lines[0])
        self.assertIn("*--- XIO_1  (2 node(s))", text)
        self.assertEqual(termgui.inc_text(m, {})[1], 0)

    def test_voltage_source(self):
        m = self.model()
        idx = dict((inst["name"], i) for i, inst in enumerate(m["instances"]))
        terms = {(idx["XIO_0"], "mid0"): {"kind": "V", "value": "0.6",
                                          "to": "0"},
                 (idx["XIO_0"], "zz_first"): {"kind": "V", "value": "0",
                                              "to": "0"}}
        text, count = termgui.inc_text(m, terms)
        lines = [l.split()[:4] for l in text.splitlines() if l[:1] == "V"]
        self.assertEqual(lines, [["Vterm_1", "zz_first", "0", "0"],
                                 ["Vterm_2", "mid0", "0", "0.6"]])

    def test_search_rules_match_the_channel_tool(self):
        m, _ = termgui.name_matcher("DQ1*")
        self.assertTrue(m("dq10") and m("DQ1") and not m("xdq1"))
        m, _ = termgui.name_matcher("txd0, rxd0")
        self.assertTrue(m("txd0") and m("RXD0") and not m("txd01"))
        for pat in ("re:^ball", "/^ball/"):
            m, _ = termgui.name_matcher(pat)
            self.assertTrue(m("ball_dq0") and not m("xball"))
        self.assertEqual(termgui.name_matcher("")[0], None)
        m, err = termgui.name_matcher("re:[")
        self.assertIsNone(m)
        self.assertTrue(err)


if __name__ == "__main__":
    unittest.main()
