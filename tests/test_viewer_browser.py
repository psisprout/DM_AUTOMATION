"""HTML 그래프를 실제 브라우저(headless Chromium)로 열어 동작 확인. node + playwright가 없으면 건너뜀."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(
    not NODE or subprocess.run([NODE or "node", "-e", "require('playwright')"], capture_output=True).returncode != 0,
    reason="node + playwright 없음")

SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 700 } });
  const errs = [];
  p.on('pageerror', e => errs.push(String(e)));
  p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await p.goto('file://' + process.argv[2]);
  await p.waitForFunction(() => window.__cpReady === true);
  await p.waitForTimeout(200);
  const r0 = await p.locator('#range').textContent();
  const box = await p.locator('#cv').boundingBox();
  await p.mouse.move(box.x + box.width * 0.4, box.y + box.height * 0.5);
  for (let k = 0; k < 5; k++) await p.mouse.wheel(0, -300);
  await p.waitForTimeout(150);
  const r1 = await p.locator('#range').textContent();
  await p.mouse.move(box.x + 200, box.y + 300); await p.keyboard.press('a');
  await p.mouse.move(box.x + 500, box.y + 300); await p.keyboard.press('b');
  await p.waitForTimeout(100);
  const cur = await p.locator('#tblCur').innerText();
  await p.click('#legend li:nth-child(1)');
  await p.waitForTimeout(100);
  const view = await p.locator('#tblView').innerText();
  await p.fill('#maWin', '20us'); await p.press('#maWin', 'Enter'); await p.waitForTimeout(150);
  const ma = { title: await p.locator('#maTitle').textContent(), tbl: await p.locator('#tblMA').innerText(),
               on: await p.locator('#chkMA').isChecked() };
  await p.click('#legend li:nth-child(2) .ctl button:nth-child(2)');
  const order = await p.locator('#legend li .nm').allInnerTexts();
  await p.fill('#ay0', '0'); await p.fill('#ay1', '0.2A'); await p.click('#btnAxApply'); await p.waitForTimeout(150);
  const ay1 = await p.inputValue('#ay1');
  await p.click('[data-tool=measure]'); await p.mouse.click(box.x + 400, box.y + 300); await p.waitForTimeout(100);
  const meas = await p.evaluate(() => document.getElementById('btnClearCur').hidden === false);
  console.log(JSON.stringify({ errs, r0, r1, cur, view, ma, order, ay1, meas }));
  await b.close();
})();
"""


def test_viewer_in_browser(tmp_path):
    from cplib import viewer
    from cplib.common import Profile
    t = np.arange(200_000) * 1e-8
    a = Profile("burst", t, np.where((t % 1e-4) < 2e-5, 0.15, 0.002))
    c = Profile("idle", t, np.full_like(t, 0.001))
    out = tmp_path / "v.html"
    viewer.write_html([a, c], out, ma=5e-6)
    js = tmp_path / "t.js"
    js.write_text(SCRIPT)
    p = subprocess.run([NODE, str(js), str(out)], capture_output=True, text=True, timeout=120, cwd=str(tmp_path))
    res = json.loads(p.stdout.strip().splitlines()[-1])
    assert res["errs"] == []
    assert res["r0"] != res["r1"]                       # 휠 확대가 구간을 바꿈
    assert "A–B 평균" in res["cur"] and "burst" in res["cur"]
    assert "burst" not in res["view"] and "idle" in res["view"]   # 첫 파형을 끄면 표에서 빠짐
    assert res["order"] == ["idle", "burst"] and res["ay1"] == "200mA" and res["meas"]
    assert res["ma"]["on"] and res["ma"]["title"] == "이동평균 (창 20 us)" and "idle" in res["ma"]["tbl"]


OPEN_SCRIPT = r"""
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 800 } });
  const errs = [];
  p.on('pageerror', e => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]);
  await p.waitForFunction(() => window.__cpReady === true);
  await p.setInputFiles('#fileIn', process.argv.slice(3));
  await p.waitForTimeout(500);
  const names = await p.locator('#legend li .nm').allInnerTexts();
  const view = await p.locator('#tblView').innerText();
  console.log(JSON.stringify({ errs, names, view, msg: await p.locator('#loadMsg').textContent() }));
  await b.close();
})();
"""


def test_viewer_file_open(tmp_path):
    from cplib import viewer
    out = tmp_path / "empty.html"
    viewer.write_html([], out, "전류 파형 뷰어")
    csv = tmp_path / "meas.csv"
    csv.write_text("Time (us),CH1 (mA),CH2 (mA)\n0,1,2\n1,3,4\n2,5,6\n")
    ads = tmp_path / "ads.txt"
    ads.write_text("time\tI_Probe1.i\n0.0 sec\t1.0 mA\n10.0 psec\t2.0 mA\n")
    pwl = tmp_path / "n.sp"
    pwl.write_text("Iload a 0 PWL(\n+ 0n 1m\n+ 10n 3m $ c\n+ ) TD=5n\n")
    js = tmp_path / "o.js"
    js.write_text(OPEN_SCRIPT)
    p = subprocess.run([NODE, str(js), str(out), str(csv), str(ads), str(pwl)], capture_output=True, text=True,
                       timeout=120, cwd=str(tmp_path))
    res = json.loads(p.stdout.strip().splitlines()[-1])
    assert res["errs"] == []
    assert res["names"] == ["meas:CH1", "meas:CH2", "ads", "n:Iload"], res["msg"]
    assert "meas:CH2\t4 mA" in res["view"] and "ads\t1.5 mA" in res["view"]
