"""The plot page in a real browser (skipped without node + Playwright): cursors move with
the mouse (a line or its label dragged, Alt+click for a new one, the arrow keys a sample
at a time, Delete; a drag elsewhere still zooms), and a plot's curves download as CSV."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np  # noqa: E402

from chanxt import sbr, tdr  # noqa: E402
from tests.test_report_js import NODE  # noqa: E402
from tests import test_sbr as T  # noqa: E402  (the module: its test classes stay there)

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const pg = await b.newPage({ viewport: { width: 1400, height: 1000 } });
  const errs = [], out = {};
  pg.on('pageerror', e => errs.push(e.message));
  await pg.goto('file://' + process.argv[2]);
  await pg.waitForFunction(() => { const el = document.querySelector('.cx-plot');
                                   return el && el._fullLayout && el._fullLayout.xaxis; });
  const geom = () => pg.evaluate(() => {
    const el = document.querySelector('.cx-plot'), fl = el._fullLayout;
    const r = el.querySelector('.main-svg').getBoundingClientRect();
    return { x0: r.left + fl.xaxis._offset, w: fl.xaxis._length, y0: r.top + fl.yaxis._offset,
             h: fl.yaxis._length, range: fl.xaxis.range.slice() };
  });
  const state = () => pg.evaluate(() => {
    const el = document.querySelector('.cx-plot'), tab = el.parentElement.querySelector('.cx-ctab');
    return { labels: (el._fullLayout.annotations || []).map(a => a.text),
             widths: (el._fullLayout.shapes || []).map(s => s.line.width),
             cells: Array.from(tab.querySelectorAll('tr')).slice(1).map(r => Array.from(r.cells).map(c => c.textContent)),
             near: el.classList.contains('cx-near') };
  });
  let g = await geom();
  const px = v => g.x0 + (v - g.range[0]) / (g.range[1] - g.range[0]) * g.w;
  const y = g.y0 + g.h * 0.6;
  // Alt+press, hold and move: a new cursor follows the pointer, the table too
  await pg.keyboard.down('Alt'); await pg.mouse.move(px(0.4), y); await pg.mouse.down();
  await pg.keyboard.up('Alt');
  await pg.mouse.move(px(0.5), y, { steps: 6 });
  out.mid = await state();
  await pg.mouse.up();
  out.added = await state();
  // the line itself, 3 px off, to 0.7 ns
  await pg.mouse.move(px(0.5) + 3, y); await pg.mouse.down();
  await pg.mouse.move(px(0.7) + 3, y, { steps: 8 }); await pg.mouse.up();
  out.dragged = await state();
  await pg.mouse.move(px(0.7) + 2, y);
  out.hover = (await state()).near;
  await pg.keyboard.press('ArrowRight'); out.right = (await state()).labels;
  await pg.keyboard.press('Shift+ArrowLeft'); out.left10 = (await state()).labels;
  // by its label: the grab point stays under the pointer
  const at = await pg.evaluate(() => document.querySelector('.cx-plot')._fullLayout.annotations[0].x);
  await pg.mouse.move(px(at) + 15, g.y0 - 8); await pg.mouse.down();
  await pg.mouse.move(px(0.3) + 15, g.y0 - 8, { steps: 5 }); await pg.mouse.up();
  out.label = (await state()).labels;
  // a drag elsewhere zooms and lets the cursor go: the keys do nothing then
  await pg.mouse.move(px(1.0), y); await pg.mouse.down();
  await pg.mouse.move(px(1.3), y, { steps: 5 }); await pg.mouse.up();
  await pg.waitForTimeout(300);
  out.zoom = [g.range, (await geom()).range];
  await pg.keyboard.press('ArrowRight'); out.free = await state();
  // click on it, Delete
  await pg.mouse.dblclick(g.x0 + g.w / 2, y); await pg.waitForTimeout(300);
  g = await geom();
  const c = await pg.evaluate(() => document.querySelector('.cx-plot')._fullLayout.shapes.slice(-1)[0].x0);
  await pg.mouse.click(px(c) + 1, y);
  await pg.keyboard.press('Delete');
  out.deleted = await state();
  console.log(JSON.stringify({ errs, out }));
  await b.close();
})();
"""


CSV_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const pg = await b.newPage({ viewport: { width: 1400, height: 1000 }, acceptDownloads: true });
  const errs = [], out = {};
  pg.on('pageerror', e => errs.push(e.message));
  await pg.goto('file://' + process.argv[2]);
  await pg.waitForFunction(() => window.chanxtPlots && document.querySelector('.cx-plot')._fullLayout);
  const ids = await pg.evaluate(() => window.chanxtPlots.state().panes.map(p => [p.id, p.title]));
  const id = t => ids.find(x => x[1] === t)[0];
  const csv = list => pg.evaluate(l => window.chanxtPlots.curvesCsv(l), list);
  out.all = await csv([id('All ports')]);
  out.one = await csv([id('B')]);
  out.blocks = await csv([id('B'), id('A')]);
  // a hidden curve is left out: the rest share their X
  await pg.evaluate(i => { window.chanxtPlots.state().panes.find(p => p.id === i).items[1].hidden = true; },
                    id('All ports'));
  out.hidden = await csv([id('All ports')]);
  // the X range shown: zoom the B plot
  const card = await pg.evaluateHandle(() => Array.from(document.querySelectorAll('.card'))
      .find(c => c.querySelector('.cx-ttl').value === 'B'));
  await card.evaluate(c => c.scrollIntoView());
  await pg.waitForFunction(c => c.querySelector('.cx-plot').dataset.drawn, card);
  await card.evaluate(c => Plotly.relayout(c.querySelector('.cx-plot'), { 'xaxis.range': [0.2, 0.4] }));
  out.zoom = await csv([id('B')]);
  // the button itself: a download named after the page and the plot
  const [dl] = await Promise.all([pg.waitForEvent('download'), card.evaluate(c => c.querySelector('.cx-csv').click())]);
  out.file = dl.suggestedFilename();
  const fs = require('fs');
  out.saved = fs.readFileSync(await dl.path(), 'utf8');
  console.log(JSON.stringify({ errs, out }));
  await b.close();
})();
"""


def _rows(text):
    return [line.split(",") for line in text.replace("\ufeff", "").strip("\r\n").split("\r\n")]


@unittest.skipUnless(NODE, "needs node and Playwright")
class CurvesCsv(unittest.TestCase):
    def test_plot_curves_to_csv(self):
        t1 = np.arange(0, 101) * 10e-12  # 0 - 1 ns, 10 ps
        t2 = np.arange(0, 41) * 25e-12  # SPICE: 0 - 1 ns, 25 ps
        z = lambda t, z1: 0.5 + 0.2 * np.tanh((t - 0.3e-9) / 50e-12) * (z1 - 50) / 50  # noqa: E731
        curves = [tdr.TdrCurve("m", "A", t1, z(t1, 40), 50.0), tdr.TdrCurve("m", "B", t1, z(t1, 60), 50.0),
                  tdr.TdrCurve("m", "A", t2, z(t2, 42), 50.0, "spice")]
        with tempfile.TemporaryDirectory() as tmp:
            page = os.path.join(tmp, "t.html")
            tdr.write_html(curves, page)
            js = os.path.join(tmp, "run.js")
            with open(js, "w", encoding="utf-8") as fh:
                fh.write(CSV_SCRIPT)
            run = subprocess.run([NODE, js, page], capture_output=True, text=True, timeout=120,
                                 cwd=os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(run.returncode, 0, run.stderr)
        res = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        o = res["out"]
        zb = curves[1].ohm
        # one curve: X and its column, every point, the page's values (0.01 steps)
        one = _rows(o["one"])
        self.assertEqual(one[0][0], "Time (ns)")
        self.assertEqual(len(one[0]), 2)
        self.assertIn("B (builtin)", one[0][1])
        self.assertEqual(len(one) - 1, len(t1))
        for i in (0, 37, 100):
            self.assertAlmostEqual(float(one[i + 1][0]), t1[i] * 1e9, places=5)
            self.assertAlmostEqual(float(one[i + 1][1]), zb[i], delta=0.006)
        # different X values: an X and a Y column per curve, blank past the shorter one's end
        al = _rows(o["all"])
        self.assertEqual(len(al[0]), 6)
        self.assertTrue(al[0][0].endswith(" | Time (ns)") and al[0][2].endswith(" | Time (ns)"))
        self.assertIn("(spice)", al[0][3])  # the plot's order: A, A (SPICE), B
        self.assertEqual(len(al) - 1, len(t1))
        self.assertAlmostEqual(float(al[2][2]), 0.025, places=6)
        self.assertEqual(al[-1][2:4], ["", ""])
        self.assertNotEqual(al[-1][4:], ["", ""])
        # the SPICE curve hidden: the two left share their X
        hd = _rows(o["hidden"])
        self.assertEqual(len(hd[0]), 3)
        self.assertEqual(hd[0][0], "Time (ns)")
        # two plots: a block each in the page's order, title and Y first
        bl = o["blocks"].strip("\r\n").split("\r\n\r\n")
        self.assertEqual(len(bl), 2)
        self.assertEqual(_rows(bl[0])[0], ["A", "Impedance (Ω)"])
        self.assertEqual(_rows(bl[1])[0], ["B", "Impedance (Ω)"])
        self.assertEqual(_rows(bl[1])[1:], one)
        # zoomed: only the points shown
        zm = _rows(o["zoom"])
        xs = [float(r[0]) for r in zm[1:]]
        self.assertEqual(len(xs), 21)
        self.assertAlmostEqual(min(xs), 0.2, places=5)
        self.assertAlmostEqual(max(xs), 0.4, places=5)
        # the button: a download of the same table, readable by Excel (BOM)
        self.assertEqual(o["file"], "TDR_B.csv")
        self.assertTrue(o["saved"].startswith("\ufeff"))
        self.assertEqual(_rows(o["saved"]), zm)


@unittest.skipUnless(NODE, "needs node and Playwright")
class CursorDrag(unittest.TestCase):
    def test_drag_add_keys_delete(self):
        T.IdealLine.setUpClass()
        st = sbr.SbrSettings(scenario="W", bits={"A": "010", "B": "101"})
        curves = sbr.run(T.IdealLine.a, st, **T.QUIET)
        with tempfile.TemporaryDirectory() as tmp:
            page = os.path.join(tmp, "s.html")
            sbr.write_html(curves, page, settings=st, project=T.IdealLine.p)
            js = os.path.join(tmp, "run.js")
            with open(js, "w", encoding="utf-8") as fh:
                fh.write(SCRIPT)
            run = subprocess.run([NODE, js, page], capture_output=True, text=True, timeout=120,
                                 cwd=os.path.dirname(os.path.abspath(__file__)))
        self.assertEqual(run.returncode, 0, run.stderr)
        res = json.loads(run.stdout.strip().splitlines()[-1])
        self.assertEqual(res["errs"], [])
        o = res["out"]
        val = lambda labels: float(labels[0].replace("<b>", "").replace("</b>", "").split(": ")[1])  # noqa: E731
        ui = 125e-3 / 32  # ns: the SBR time step at 8 Gb/s
        # while moving: one cursor, active (bold, wider), its table already at the new place
        self.assertEqual(len(o["mid"]["labels"]), 1)
        self.assertTrue(o["mid"]["labels"][0].startswith("<b>C1: "))
        self.assertAlmostEqual(val(o["mid"]["labels"]), 0.5, delta=0.01)
        self.assertEqual(o["mid"]["cells"], o["added"]["cells"])
        self.assertEqual(o["added"]["widths"][-1], 2)
        thru = {r[0]: float(r[1]) for r in o["added"]["cells"]}
        self.assertAlmostEqual(thru["B@DRAM (thru)"], 500.0, delta=5)  # B's 101: high at 0.5 ns
        self.assertAlmostEqual(val(o["dragged"]["labels"]), 0.7, delta=0.01)
        self.assertTrue(o["hover"])
        # the arrows: on a sample, then a sample on, then ten back
        r = val(o["right"])
        self.assertAlmostEqual(r / ui, round(r / ui), delta=1e-3)
        self.assertAlmostEqual(val(o["left10"]), r - 10 * ui, delta=1e-5)
        self.assertAlmostEqual(val(o["label"]), 0.3, delta=0.01)
        # the zoom box still works, and the cursor no longer listens to the keys
        self.assertLess(o["zoom"][1][1] - o["zoom"][1][0], 0.5 * (o["zoom"][0][1] - o["zoom"][0][0]))
        self.assertEqual(o["free"]["labels"], [o["label"][0].replace("<b>", "").replace("</b>", "")])
        self.assertEqual(o["deleted"]["labels"], [])
        self.assertEqual(o["deleted"]["cells"], [])


if __name__ == "__main__":
    unittest.main()
