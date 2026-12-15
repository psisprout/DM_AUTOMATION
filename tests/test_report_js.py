"""The eye report computes its statistics again when channels are turned off: the same
numbers and words as Python, run in a real browser (skipped without node + Playwright)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import correlate as C  # noqa: E402
from tests.test_correlate import BYTE, fixture_project, sets_project  # noqa: E402

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const pg = await b.newPage();
  const errs = [];
  pg.on('pageerror', e => errs.push(e.message));
  await pg.goto('file://' + process.argv[2]);
  await pg.waitForFunction(() => window.chanxtEye);
  const R = await pg.evaluate((off) => {
    const E = window.chanxtEye, D = E.data;
    const chan = b => (D.groups.length ? (b.unit || b.model) : b.model);
    const R = E.run(D.bits.filter(b => off.indexOf(chan(b)) < 0));
    return JSON.parse(JSON.stringify(R, (k, v) => typeof v === 'number' && !isFinite(v) ? null : v));
  }, JSON.parse(process.argv[3]));
  console.log(JSON.stringify({ errs, R }));
  await b.close();
})();
"""


def _browser() -> str:
    node = shutil.which("node")
    if not node:
        return ""
    ok = subprocess.run([node, "-e", "require('playwright')"], capture_output=True)
    return node if ok.returncode == 0 else ""


NODE = _browser()


def _close(a, b, tol=1e-6) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= tol * max(1.0, abs(a), abs(b))


def _edge(win, lead_lo, p=None) -> bool:
    """A verdict on a threshold, which the resampling's own draws can tip either way."""
    near = lambda v, t, d: v is not None and abs(v - t) < d  # noqa: E731
    return (near(win, C.CLEAR_WIN, 0.06) or near(win, C.LEAD_WIN, 0.06) or near(lead_lo, 0.0, 0.01)
            or near(p, C.P_CHANCE, 0.02))


def _words(text: str) -> str:
    """A line without its numbers: the resampling's draws differ between Python and the page."""
    return re.sub(r"[-+]?\d+(\.\d+)?", "#", text)


@unittest.skipUnless(NODE, "needs node and Playwright")
class ReportRecompute(unittest.TestCase):
    def browser(self, res, off=()):
        """The page's statistics of the bits of every channel but ``off``."""
        with tempfile.TemporaryDirectory() as tmp:
            page = C.write_html(res, os.path.join(tmp, "eye.html"))
            js = os.path.join(tmp, "run.js")
            with open(js, "w", encoding="utf-8") as fh:
                fh.write(SCRIPT)
            out = subprocess.run([NODE, js, page, json.dumps(list(off))], capture_output=True,
                                 text=True, timeout=300)
        self.assertEqual(out.returncode, 0, out.stderr)
        got = json.loads(out.stdout)
        self.assertEqual(got["errs"], [])
        return got["R"]

    def same(self, res, js):
        """Python's result (as the report holds it) and the page's agree."""
        py = C.report_data(res)
        self.assertEqual(len(py["stats"]), len(js["stats"]))
        for a, b in zip(py["stats"], js["stats"]):
            where = (a["scen"], a["target"], a["method"], a["metric"])
            self.assertEqual(where, (b["scen"], b["target"], b["method"], b["metric"]))
            for k in ("n", "r", "lo", "hi", "rho", "slope", "icpt", "rb", "nb", "g", "sd", "rim"):
                self.assertTrue(_close(a[k], b[k]), (where, k, a[k], b[k]))
            self.assertEqual(set(a["rm"]), set(b["rm"]))
            for m in a["rm"]:
                self.assertTrue(_close(a["rm"][m], b["rm"][m]), (where, m))
            if a["win"] is not None:
                self.assertLess(abs(a["win"] - b["win"]), 0.06, where)
        self.assertEqual(len(py["fits"]), len(js["fits"]))
        for a, b in zip(py["fits"], js["fits"]):
            where = (a["scen"], a["target"], a["method"])
            self.assertEqual((a["n"], a["terms"], a["note"]), (b["n"], b["terms"], b["note"]), where)
            # R² closely; the coefficients more loosely - the fixtures' fits are nearly degenerate
            # (many identical bits), where the coefficients are huge and cancel
            for k, tol in (("r2", 1e-5), ("r2a", 1e-5), ("icpt", 1e-3)):
                self.assertTrue(_close(a[k], b[k], tol), (where, k, a[k], b[k]))
            q = (a["q2"], b["q2"])  # far below 0 it reads "< -1" either way
            self.assertTrue(q[0] is None and q[1] is None or min(q) < -1 and max(q) < -1 or
                            abs(q[0] - q[1]) < 1e-4, (where, q))
            for k, tol in (("coef", 1e-3), ("beta", 1e-3), ("vif", 1e-3), ("dr2", 1e-5)):
                for t in a[k]:
                    self.assertTrue(_close(a[k][t], b[k].get(t), tol), (where, k, t, a[k][t], b[k].get(t)))
        for a, b in zip(py["collin"], js["collin"]):
            self.assertEqual((a["scen"], a["method"]), (b["scen"], b["method"]))
            self.assertTrue(all(_close(x, y) for x, y in zip(sum(a["m"], []), sum(b["m"], []))))
        self.assertEqual(len(py["rankings"]), len(js["rankings"]))
        for a, b in zip(py["rankings"], js["rankings"]):
            where = (a["scen"], a["target"])
            for k in ("n", "order", "top", "runner", "bestFit", "mechBest", "notes"):
                self.assertEqual(a[k], b[k], (where, k))
            mw = sorted(a["mechWin"].values(), reverse=True)
            if len(mw) < 2 or mw[0] - mw[1] > 0.12:  # the mechanisms' wins come from the draws too
                self.assertEqual(a["mechTop"], b["mechTop"], where)
            edge = _edge(a["win"].get(a["top"]), a["leadLo"], a["pChance"])
            if not edge:
                self.assertEqual(a["verdict"], b["verdict"], where)
                self.assertEqual(_words(a["text"][0]), _words(b["text"][0]))
            if not edge and not _edge(a["mechWin"].get(a["mechTop"]), None):
                self.assertEqual(a["mechVerdict"], b["mechVerdict"], where)
            self.assertEqual([_words(t) for t in a["text"][2:]], [_words(t) for t in b["text"][2:]])
        self.assertEqual(len(py["compares"]), len(js["compares"]))
        for a, b in zip(py["compares"], js["compares"]):
            for k in ("scen", "target", "groups", "n", "best", "top", "runner", "notes"):
                self.assertEqual(a[k], b[k], k)
            edge = _edge(a["win"].get(a["top"]), a["leadLo"])
            for g in a["r"]:
                for c in a["r"][g]:
                    self.assertTrue(_close(a["r"][g][c], b["r"][g][c]), (g, c))
            for g in a["win"]:
                self.assertLess(abs(a["win"][g] - b["win"][g]), 0.06, g)
            if not edge:
                self.assertEqual(a["verdict"], b["verdict"])
                self.assertEqual(_words(a["text"][0]), _words(b["text"][0]))

    def test_models_and_one_turned_off(self):
        p, nets, a = fixture_project()
        st = C.EyeSettings(basis="vtf", rise_ps=30.0, rx_bw=0.75)
        probe = C.correlate(a, [C.EyeRow(0, n, s, m, values={"eye_ps": 0.0})
                                for m in ("revA", "revB") for s in ("WRITE", "READ") for n in BYTE], st)
        noise = np.random.default_rng(7).normal(0.0, 0.4, len(probe.bits))
        rows = [C.EyeRow(i + 2, b.net, b.scenario, b.model,
                         values={"eye_ps": 40 + 6 * b.wtd["IL"] - 1.2 * b.wtd["PSXT"] + e,
                                 "eye_mv": 70 - 0.8 * b.nyq["PSXT"] - 2 * e})
                for i, (b, e) in enumerate(zip(probe.bits, noise))]
        res = C.correlate(a, rows, st)
        self.same(res, self.browser(res))
        # revB off in the page = Python without revB's rows
        only_a = C.correlate(a, [r for r in rows if r.model == "revA"], st)
        self.same(only_a, self.browser(res, off=["revB"]))

    def test_sets_and_a_channel_turned_off(self):
        p, nets, a = sets_project()
        st = C.EyeSettings(basis="vtf", rise_ps=30.0, rx_bw=0.75)
        probe = C.correlate(a, [C.EyeRow(0, n, s, f"ch{c}", values={"eye_ps": 0.0})
                                for c in range(2) for s in ("WRITE", "READ") for n in BYTE], st)
        board = [b for b in probe.bits if b.group == "board"]
        noise = np.random.default_rng(3).normal(0.0, 0.3, len(board))
        rows = [C.EyeRow(i + 2, b.net, b.scenario, b.unit,
                         values={"eye_ps": 40 - 2 * b.wtd["PSXT"] + e})
                for i, (b, e) in enumerate(zip(board, noise))]
        res = C.correlate(a, rows, st)
        self.assertEqual(res.groups, ["pkg", "board", "full"])
        self.same(res, self.browser(res))
        only_0 = C.correlate(a, [r for r in rows if r.model == "ch0"], st)
        self.same(only_0, self.browser(res, off=["ch1"]))


if __name__ == "__main__":
    unittest.main()
