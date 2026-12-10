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

# 공통: 패널 구성 요약 ("창: 패널[신호,…] …")
HEAD = r"""
const { chromium } = require('playwright');
const layout = (p) => p.evaluate(() => window.__cp.layout().map((w) => w.name + (w.active ? '*' : '') + ': ' +
  w.panels.map((q) => q.name + '[' + q.refs.join(',') + ']').join(' ')).join(' | '));
"""

SCRIPT = HEAD + r"""
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 760 } });
  const errs = [];
  p.on('pageerror', e => errs.push(String(e)));
  p.on('console', m => { if (m.type() === 'error') errs.push(m.text()); });
  await p.goto('file://' + process.argv[2]);
  await p.waitForFunction(() => window.__cpReady === true);
  await p.waitForTimeout(200);
  const R = { start: await layout(p) };
  // 휠 확대
  R.r0 = await p.locator('#range').textContent();
  const box = await p.locator('canvas.over').first().boundingBox();
  await p.mouse.move(box.x + box.width * 0.4, box.y + box.height * 0.5);
  for (let k = 0; k < 5; k++) await p.mouse.wheel(0, -300);
  await p.waitForTimeout(150);
  R.r1 = await p.locator('#range').textContent();
  // 마우스 위치 값이 이름 칸에 나옴
  R.vals = await p.locator('.srow .sval').allInnerTexts();
  // A/B 커서
  await p.mouse.move(box.x + box.width * 0.2, box.y + 60); await p.keyboard.press('a');
  await p.mouse.move(box.x + box.width * 0.8, box.y + 60); await p.keyboard.press('b');
  await p.waitForTimeout(100);
  R.cur = await p.locator('#tblCur').innerText();
  // 첫 신호 숨기기 → 보이는 구간 표에서 빠짐
  await p.locator('.srow').first().locator('.eye').click();
  await p.waitForTimeout(100);
  R.view = await p.locator('#tblView').innerText();
  await p.locator('.srow').first().locator('.eye').click();
  // 이동평균 창 길이
  await p.fill('#maWin', '20us'); await p.press('#maWin', 'Enter'); await p.waitForTimeout(150);
  R.ma = { title: await p.locator('#maTitle').textContent(), tbl: await p.locator('#tblMA').innerText(),
           on: await p.locator('#chkMA').isChecked() };
  // 같은 패널 안에서 순서 바꾸기: idle을 burst 위로 끌기
  await p.locator('.srow:has-text("idle")').dragTo(p.locator('.srow:has-text("burst")'), { targetPosition: { x: 40, y: 3 } });
  await p.waitForTimeout(100);
  R.order = await layout(p);
  // Y축 범위 (지금 패널)
  await p.fill('#ay0', '0'); await p.fill('#ay1', '0.2A'); await p.click('#btnAxApply'); await p.waitForTimeout(150);
  R.ay1 = await p.inputValue('#ay1');
  // 측정 커서
  await p.click('[data-tool=measure]'); await p.mouse.click(box.x + box.width * 0.6, box.y + 60); await p.waitForTimeout(100);
  R.meas = await p.evaluate(() => document.getElementById('btnClearCur').hidden === false);
  await p.click('[data-tool=zoom]');
  // 신호마다 패널 / 한 패널로 (Esc 두 번 = 커서 지우기, 선택 풀기 → 모든 신호에 적용)
  await p.keyboard.press('Escape'); await p.keyboard.press('Escape');
  await p.click('#btnSplit'); await p.waitForTimeout(100);
  R.split = await layout(p);
  await p.click('#btnMerge'); await p.waitForTimeout(100);
  R.merge = await layout(p);
  await p.click('#btnSplit'); await p.waitForTimeout(100);
  // 다른 패널로 옮기기(그냥 끌기)와 복사(Ctrl 누른 채 놓기)
  await p.locator('.panel').nth(1).locator('.srow').first().dragTo(p.locator('.panel').nth(0).locator('.pplot'));
  await p.waitForTimeout(100);
  R.move = await layout(p);
  await p.keyboard.press('Control+z'); await p.waitForTimeout(100);
  R.undo = await layout(p);
  const src = await p.locator('.panel').nth(1).locator('.srow').first().boundingBox();
  const dst = await p.locator('.panel').nth(0).locator('.pplot').boundingBox();
  await p.mouse.move(src.x + 40, src.y + 10); await p.mouse.down();
  await p.mouse.move(dst.x + 100, dst.y + 40, { steps: 6 });
  await p.keyboard.down('Control');
  await p.mouse.move(dst.x + 110, dst.y + 50, { steps: 2 });
  await p.mouse.up(); await p.keyboard.up('Control');
  await p.waitForTimeout(100);
  R.copy = await layout(p);
  // 신호 목록에서 두 개 골라 '새 패널' 칸으로 끌기
  await p.click('.tsig:has-text("burst")');
  await p.click('.tsig:has-text("idle")', { modifiers: ['Control'] });
  R.tsel = await p.evaluate(() => window.__cp.tsel());
  await p.locator('.tsig.sel').first().dragTo(p.locator('.winview:not([hidden]) .dz').first());
  await p.waitForTimeout(100);
  R.tree = await layout(p);
  // 패널 이름 바꾸기 (더블클릭)
  await p.locator('.panel').nth(0).locator('.pname').dblclick();
  await p.keyboard.press('Control+a'); await p.keyboard.type('메인'); await p.keyboard.press('Enter');
  await p.waitForTimeout(100);
  // 신호를 '+' 탭으로 끌면 새 창
  await p.click('.tsig:has-text("idle")');
  await p.locator('.tsig:has-text("idle")').dragTo(p.locator('#btnAddWin'));
  await p.waitForTimeout(150);
  R.win = await layout(p);
  R.errs = errs;
  console.log(JSON.stringify(R));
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
    p = subprocess.run([NODE, str(js), str(out)], capture_output=True, text=True, timeout=180, cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr[-2000:]
    res = json.loads(p.stdout.strip().splitlines()[-1])
    assert res["errs"] == []
    assert res["start"] == "창 1*: 패널 1[burst,idle]"          # 처음엔 한 패널에 겹쳐서
    assert res["r0"] != res["r1"]                               # 휠 확대가 구간을 바꿈
    assert len(res["vals"]) == 2 and all(v.strip() for v in res["vals"])
    assert "A–B 평균" in res["cur"] and "burst" in res["cur"]
    assert "burst" not in res["view"] and "idle" in res["view"]   # 숨긴 신호는 표에서 빠짐
    assert res["ma"]["on"] and res["ma"]["title"] == "이동평균 (창 20 us)" and "idle" in res["ma"]["tbl"]
    assert res["order"] == "창 1*: 패널 1[idle,burst]"
    assert res["ay1"] == "200mA" and res["meas"]
    assert res["split"] == "창 1*: 패널 1[idle] 패널 2[burst]"
    assert res["merge"] == "창 1*: 패널 1[idle,burst]"
    assert res["move"] == "창 1*: 패널 1[idle,burst]"           # 옮겨서 빈 패널은 정리됨
    assert res["undo"] == "창 1*: 패널 1[idle] 패널 2[burst]"
    assert res["copy"] == "창 1*: 패널 1[idle,burst] 패널 2[burst]"
    assert res["tsel"] == ["burst", "idle"]
    assert res["tree"] == "창 1*: 패널 1[idle,burst] 패널 2[burst] 패널 3[burst,idle]"
    assert res["win"] == "창 1: 메인[idle,burst] 패널 2[burst] 패널 3[burst,idle] | 창 2*: 패널 1[idle]"


OPEN_SCRIPT = HEAD + r"""
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 800 } });
  const errs = [];
  p.on('pageerror', e => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]);
  await p.waitForFunction(() => window.__cpReady === true);
  await p.setInputFiles('#fileIn', process.argv.slice(3));
  await p.waitForTimeout(500);
  const R = { layout: await layout(p), tree: await p.evaluate(() => window.__cp.tree()),
              names: await p.evaluate(() => window.__cp.signals()), view: await p.locator('#tblView').innerText(),
              msg: await p.locator('#loadMsg').textContent() };
  // 파일 닫기 → 되돌리기
  await p.locator('.frow').first().hover();
  await p.locator('.frow .tx').first().click(); await p.waitForTimeout(100);
  R.closed = await layout(p);
  await p.keyboard.press('Control+z'); await p.waitForTimeout(100);
  R.reopened = await layout(p);
  R.errs = errs;
  console.log(JSON.stringify(R));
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
    assert p.returncode == 0, p.stderr[-2000:]
    res = json.loads(p.stdout.strip().splitlines()[-1])
    assert res["errs"] == []
    assert res["names"] == ["meas:CH1", "meas:CH2", "ads", "n:Iload"], res["msg"]
    assert [f["name"] for f in res["tree"]] == ["meas.csv", "ads.txt", "n.sp"]
    assert res["layout"] == "창 1*: meas[meas:CH1,meas:CH2] ads[ads] n[n:Iload]"   # 파일마다 패널 하나
    assert "meas:CH2\t4 mA" in res["view"] and "ads\t1.5 mA" in res["view"]
    assert res["closed"] == "창 1*: ads[ads] n[n:Iload]"
    assert res["reopened"] == res["layout"]


CUR_SCRIPT = HEAD + r"""
(async () => {
  const b = await chromium.launch();
  const p = await b.newPage({ viewport: { width: 1300, height: 760 } });
  const errs = [];
  p.on('pageerror', e => errs.push(String(e)));
  await p.goto('file://' + process.argv[2]);
  await p.waitForFunction(() => window.__cpReady === true);
  const W = () => p.evaluate(() => window.__cp.layout()[0]);
  const put = async (id, v) => { await p.fill(id, v); await p.press(id, 'Enter'); await p.waitForTimeout(60); };
  const R = {};
  await put('#curA', '0.2ms'); await put('#curB', '0.5ms'); R.typed = await W();
  await put('#curD', '0.1ms'); R.dt = await W();
  R.info = await p.locator('#curInfo').textContent();
  await p.click('.curset .lk[data-k="A"]');                      // A 고정 → A 키로 안 움직임
  const box = await p.locator('canvas.over').first().boundingBox();
  await p.mouse.move(box.x + box.width * 0.7, box.y + 60); await p.keyboard.press('a'); await p.waitForTimeout(60);
  R.lockedKey = await W();
  const w = R.lockedKey, X = (t) => box.x + 58 + (t - w.x[0]) / (w.x[1] - w.x[0]) * (box.width - 70);
  await p.mouse.move(X(w.B), box.y + 80); await p.mouse.down();   // B 선을 끌어서 옮기기
  await p.mouse.move(X(w.B) + 60, box.y + 80, { steps: 5 }); await p.mouse.up();
  R.dragB = await W();
  await p.keyboard.press('ArrowRight'); R.arrow = await W();      // 고른 커서(B)를 1픽셀
  await p.mouse.move(X(w.A), box.y + 80); await p.mouse.down();   // 고정된 A는 끌어도 그대로
  await p.mouse.move(X(w.A) + 60, box.y + 80, { steps: 5 }); await p.mouse.up();
  R.dragA = await W();
  await p.click('#btnClearCur'); R.cleared = await W();          // 고정된 A는 남음
  await p.mouse.move(box.x + box.width * 0.2, box.y + 60);
  for (let k = 0; k < 6; k++) await p.mouse.wheel(0, -300);
  await p.waitForTimeout(80);
  await put('#curM', '1.9ms'); R.meas = await W();               // 화면 밖이면 그쪽으로 이동
  R.errs = errs;
  console.log(JSON.stringify(R));
  await b.close();
})();
"""


def test_viewer_cursor_input_and_lock(tmp_path):
    from cplib import viewer
    from cplib.common import Profile
    t = np.arange(200_000) * 1e-8
    a = Profile("burst", t, np.where((t % 1e-4) < 2e-5, 0.15, 0.002))
    out = tmp_path / "c.html"
    viewer.write_html([a], out)
    js = tmp_path / "c.js"
    js.write_text(CUR_SCRIPT)
    p = subprocess.run([NODE, str(js), str(out)], capture_output=True, text=True, timeout=120, cwd=str(tmp_path))
    assert p.returncode == 0, p.stderr[-2000:]
    r = json.loads(p.stdout.strip().splitlines()[-1])
    assert r["errs"] == []
    assert r["typed"]["A"] == pytest.approx(2e-4) and r["typed"]["B"] == pytest.approx(5e-4)
    assert r["dt"]["B"] == pytest.approx(3e-4) and "Δt 100 us" in r["info"]
    assert r["lockedKey"]["A"] == pytest.approx(2e-4) and r["lockedKey"]["lock"]["A"]
    assert r["dragB"]["B"] > 4.5e-4 and r["dragB"]["csel"] == "B"
    assert r["arrow"]["B"] > r["dragB"]["B"]
    assert r["dragA"]["A"] == pytest.approx(2e-4)
    assert r["cleared"]["A"] == pytest.approx(2e-4) and r["cleared"]["B"] is None
    assert r["meas"]["meas"] == pytest.approx(1.9e-3) and r["meas"]["x"][0] < 1.9e-3 < r["meas"]["x"][1]
