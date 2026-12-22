"""The plot page's cursors move with the mouse: a line or its label dragged, Alt+click
for a new one, the arrow keys a sample at a time, Delete; a drag elsewhere still zooms
(run in a real browser; skipped without node + Playwright)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import sbr  # noqa: E402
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
