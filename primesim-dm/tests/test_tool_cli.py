import io
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from primesim_dm import tool_cli, tools

DECK = """\
.subckt pkg die ball
R1 die ball 1
.ends
XA pad_a ball_a pkg
XB pad_a ball_b pkg
XC pad_a stub pkg
"""


class TestScript(unittest.TestCase):
    """The scripts' contract, as the in-house guide (section 2) sets it."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.deck = os.path.join(self.dir, "top.sp")
        with open(self.deck, "w") as fh:
            fh.write(DECK)
        tools._CACHE.clear()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def call(self, script, *argv):
        saved = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = io.StringIO(), io.StringIO()
        try:
            code = tool_cli.main(script, list(argv) + ["--json"])
            out, err = sys.stdout.getvalue(), sys.stderr.getvalue()
        finally:
            sys.stdout, sys.stderr = saved
        self.assertIn("[primesim-dm]", err)            # progress: stderr
        lines = out.splitlines()
        self.assertEqual(len(lines), 1)                 # one line of JSON
        result = json.loads(lines[-1])
        if code == 0:
            self.assertEqual(result["status"], "ok")
            for key in ("summary", "created", "modified"):
                self.assertIn(key, result)
        else:
            self.assertEqual(code, 2)
            self.assertEqual(result["status"], "error")
            self.assertIn("needs_user_input", result)
            self.assertTrue(result["error"])
        return code, result

    def test_four_tools(self):
        self.assertEqual(sorted(tool_cli.SCRIPTS),
                         ["check_dm_deck_errors", "check_dm_si_fanout",
                          "draw_dm_deck_graph", "make_dm_termination"])

    def test_si_fanout(self):
        code, r = self.call("check_dm_si_fanout", "--deck", self.deck)
        self.assertEqual(code, 0)
        self.assertEqual(r["too_many"], 1)
        self.assertEqual((r["created"], r["modified"]), ([], []))
        self.assertIn(self.deck, r["summary"])
        where = r["nets"][0]["where"]
        self.assertTrue(os.path.isabs(where.rsplit(":", 1)[0]), where)

    def test_needs_the_user_for_a_bad_path(self):
        code, r = self.call("check_dm_deck_errors", "--deck", "top.sp")
        self.assertTrue(r["needs_user_input"])
        self.assertIn("절대경로", r["error"])
        code, r = self.call("check_dm_deck_errors",
                            "--deck", os.path.join(self.dir, "none.sp"))
        self.assertTrue(r["needs_user_input"])

    def test_output_rules(self):
        out = os.path.join(self.dir, "term.inc")
        code, r = self.call("make_dm_termination", "--deck", self.deck,
                            "--output", out)
        self.assertEqual(code, 0)
        self.assertEqual((r["created"], r["modified"]), ([out], []))
        self.assertEqual((r["count"], r["output"]), (3, out))
        with open(out) as fh:
            body = [l.split() for l in fh if l[:1] in "RC"]
        self.assertEqual(body[0][:4], ["Cterm_1", "ball_a", "0", "0.001p"])
        # there now: refused without --overwrite, and the user is asked
        code, r = self.call("make_dm_termination", "--deck", self.deck,
                            "--output", out)
        self.assertTrue(r["needs_user_input"])
        self.assertIn("이미 같은 이름", r["error"])
        code, r = self.call("make_dm_termination", "--deck", self.deck,
                            "--output", out, "--overwrite", "--kind", "R",
                            "--value", "50", "--to", "vtt")
        self.assertEqual(code, 0)
        self.assertEqual((r["created"], r["modified"]), ([], [out]))
        with open(out) as fh:
            body = [l.split() for l in fh if l[:1] in "RC"]
        self.assertEqual(body[0][:4], ["Rterm_1", "ball_a", "vtt", "50"])
        with open(self.deck) as fh:
            self.assertEqual(fh.read(), DECK)          # the deck is untouched

    def test_output_folder_must_exist(self):
        out = os.path.join(self.dir, "no", "such", "term.inc")
        code, r = self.call("make_dm_termination", "--deck", self.deck,
                            "--output", out)
        self.assertTrue(r["needs_user_input"])
        self.assertIn("저장할 폴더가 없습니다", r["error"])
        self.assertFalse(os.path.exists(os.path.dirname(out)))

    def test_output_extension(self):
        code, r = self.call("draw_dm_deck_graph", "--deck", self.deck,
                            "--output", os.path.join(self.dir, "g.svg"))
        self.assertTrue(r["needs_user_input"])
        out = os.path.join(self.dir, "g.html")
        code, r = self.call("draw_dm_deck_graph", "--deck", self.deck,
                            "--output", out)
        self.assertEqual(code, 0)
        self.assertEqual(r["created"], [out])
        self.assertTrue(os.path.isfile(out))

    def test_incomplete_deck_is_not_terminated(self):
        with open(self.deck, "a") as fh:
            fh.write(".include 'gone.inc'\nXD pad_a q nosuch\n")
        tools._CACHE.clear()
        code, r = self.call("make_dm_termination", "--deck", self.deck,
                            "--output", os.path.join(self.dir, "t.inc"))
        self.assertTrue(r["needs_user_input"])
        self.assertIn("gone.inc", r["error"])
        code, r = self.call("check_dm_deck_errors", "--deck", self.deck)
        self.assertEqual(r["missing_includes"],
                         [{"include": "gone.inc", "from": self.deck,
                           "line": 7}])
        self.assertTrue(all(os.path.isabs(f["where"].rsplit(":", 1)[0])
                            for f in r["findings"] if f["where"]))

    def test_results_stay_small(self):
        lines = [".subckt io a b\n.ends\n"]
        lines += ["X%d n%d m%d io\n" % (i, i, i) for i in range(300)]
        with open(self.deck, "w") as fh:
            fh.write("".join(lines))
        tools._CACHE.clear()
        code, r = self.call("check_dm_si_fanout", "--deck", self.deck)
        self.assertEqual(len(r["nets"]), tool_cli.DEFAULT_LIMIT)
        self.assertEqual(r["not_shown"], 600 - tool_cli.DEFAULT_LIMIT)
        self.assertLess(len(json.dumps(r, ensure_ascii=False)), 6000)

    def test_each_script_takes_only_its_own_options(self):
        with self.assertRaises(SystemExit):
            tool_cli.build_parser("check_dm_deck_errors").parse_args(
                ["--deck", self.deck, "--output", "/tmp/x"])
        args = tool_cli.build_parser("make_dm_termination").parse_args(
            ["--deck", self.deck, "--output", "/tmp/x", "--kind", "R"])
        self.assertEqual((args.command, args.kind), ("terminate", "R"))

    def test_timeout_still_answers(self):
        if not hasattr(tool_cli.signal, "SIGALRM"):
            self.skipTest("no SIGALRM here")
        real = tool_cli.run

        def slow(args):
            import time
            time.sleep(3)
            return real(args)
        tool_cli.run = slow
        try:
            code, r = self.call("check_dm_deck_errors", "--deck", self.deck,
                                "--timeout", "1")
        finally:
            tool_cli.run = real
        self.assertFalse(r["needs_user_input"])
        self.assertIn("1초", r["error"])

    def test_no_time_limit_by_default(self):
        args = tool_cli.build_parser("check_dm_deck_errors").parse_args(
            ["--deck", self.deck])
        self.assertEqual(args.timeout, 0)



if __name__ == "__main__":
    unittest.main()
