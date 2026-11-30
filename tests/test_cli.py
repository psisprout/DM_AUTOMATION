"""CLI(스크립트 단독) 테스트: 가이드 3장 규약 — 마지막 줄 JSON, 종료 코드, needs_user_input."""
import json
import os
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "current_profile.py"


def run(*args, expect=0):
    p = subprocess.run([sys.executable, str(CLI), *map(str, args), "--json"], capture_output=True, text=True,
                       cwd=str(ROOT / "scripts"), env=dict(os.environ), stdin=subprocess.DEVNULL)
    last = [ln for ln in p.stdout.splitlines() if ln.strip()][-1]
    out = json.loads(last)
    assert p.returncode == expect, (p.returncode, out, p.stderr[-2000:])
    return out


def mA(s):
    v, u = s.split()
    return float(v) * {"A": 1e3, "mA": 1, "uA": 1e-3, "nA": 1e-6}[u]


@pytest.fixture
def files(tmp_path):
    k = np.arange(2000)
    t = k * 1e-6
    idle = np.full_like(t, 1e-3)
    burst = np.where((k > 500) & (k < 800), 0.2, 0.0)
    (tmp_path / "idle.csv").write_text("Time (s),Current (A)\n" + "".join(f"{a:.9e},{b:.9e}\n" for a, b in zip(t, idle)))
    (tmp_path / "burst.txt").write_text("time[ms]\tI[mA]\n" + "".join(f"{a * 1e3:.6f}\t{b * 1e3:.6f}\n" for a, b in zip(t, burst)))
    meas = np.where((k > 600) & (k < 900), 0.2, 0.0) + 1e-3
    (tmp_path / "meas.csv").write_text("t (s),i (A)\n" + "".join(f"{a:.9e},{b:.9e}\n" for a, b in zip(t, meas)))
    return tmp_path


def test_full_workflow(files, tmp_path):
    r = run("load", f"--path={files / 'idle.csv'}", "--name=idle")
    assert r["names"] == ["idle"] and mA(r["profiles"][0]["mean"]) == pytest.approx(1.0)
    r = run("load", f"--path={files / 'burst.txt'}", "--name=burst")
    assert r["profiles"][0]["current_unit"] == "mA" and r["profiles"][0]["time_unit"] == "ms"
    r = run("transform", "--name=burst", "--time-scale=2", "--time-shift=-1ms")
    bt = r["result_name"]
    assert bt == "burst_ts2_sh" and r["profile"]["t_start"] == "-1 ms"
    r = run("combine", "--names", "idle", bt, "--weights=1,1")
    s = r["result_name"]
    assert s == "idle+burst_ts2_sh"
    r = run("analyze", f"--name={s}", "--window=0.5ms", "--supply-voltage=3.8V")
    ai = r["active_idle"]
    assert mA(ai["active_mean"]) == pytest.approx(201, rel=1e-3)
    # idle 구간 3.4 ms 중 1.4 ms만 1 mA (나머지는 범위 밖 0 A) + burst 경사의 threshold 아래 부분
    assert 0.40 < mA(ai["idle_mean"]) < 0.45
    r = run("load", f"--path={files / 'meas.csv'}", "--name=meas")
    r = run("align", "--ref=meas", "--targets", "burst")
    assert r["results"][0]["shift"] == "+100 us"
    r = run("combine", "--names", "meas", "burst_aligned", "--weights=1,-1", "--outside=crop")
    diff = run("analyze", f"--name={r['result_name']}")
    assert mA(diff["basic"]["mean"]) == pytest.approx(1.0, rel=1e-3)
    out = tmp_path / "out.csv"
    r = run("export", f"--name={s}", f"--output={out}", "--time-unit=ms", "--current-unit=mA")
    assert r["created"] == [str(out)]
    r2 = run("load", f"--path={out}", "--name=reloaded")
    assert r2["profiles"][0]["mean"] == run("analyze", f"--name={s}")["basic"]["mean"]
    pwl = tmp_path / "out.pwl"
    run("export", f"--name={s}", f"--output={pwl}")
    r3 = run("load", f"--path={pwl}", "--name=re_pwl")
    assert r3["profiles"][0]["points"] == r2["profiles"][0]["points"]
    lst = run("list")
    assert lst["count"] >= 6
    run("delete", "--names", "reloaded", "re_pwl")
    assert run("list")["count"] == lst["count"] - 2


def _embedded(path):
    import re
    txt = Path(path).read_text(encoding="utf-8")
    m = re.search(r'<script id="cp-data" type="application/json">(.*?)</script>', txt, re.S)
    return json.loads(m.group(1))


def test_plot_html(files, tmp_path):
    run("load", f"--path={files / 'idle.csv'}", "--name=idle")
    run("load", f"--path={files / 'meas.csv'}", "--name=meas")
    run("load", f"--path={files / 'burst.txt'}", "--name=burst")
    r = run("plot", "--names", "idle", "meas", "--title=</script><b>x")
    assert r["plot_path"].endswith(".html") and Path(r["plot_path"]).is_file()
    d = _embedded(r["plot_path"])
    assert [t["name"] for t in d["traces"]] == ["idle", "meas"] and d["title"] == "</script><b>x"
    assert all(t["visible"] for t in d["traces"]) and d["traces"][1]["points"] == 2000
    out = tmp_path / "all.html"
    r = run("plot", "--names", "meas", "--all-profiles", f"--output={out}", "--t-start=0.5ms", "--t-end=1ms", "--separate")
    d = _embedded(out)
    assert {t["name"]: t["visible"] for t in d["traces"]} == {"meas": True, "idle": False, "burst": False}
    assert d["view"] == pytest.approx([0.5e-3, 1e-3]) and d["mode"] == "stack" and d["ma"] is None
    out2 = tmp_path / "ma.html"
    r = run("plot", "--names", "meas", f"--output={out2}", "--moving-average=50us", "--ma-raw=hide")
    d = _embedded(out2)
    assert d["ma"] == pytest.approx(50e-6) and d["ma_raw"] == "hide" and "이동평균" in r["summary"]
    out3 = tmp_path / "y.html"
    run("plot", "--names", "meas", "idle", f"--output={out3}", "--y-min=-5mA", "--y-max=0.3")
    d = _embedded(out3)
    assert d["yrange"] == pytest.approx([-5e-3, 0.3]) and [t["name"] for t in d["traces"]] == ["meas", "idle"]
    r = run("plot", "--names", "meas", f"--output={tmp_path / 'z.html'}", "--y-min=0", expect=2)
    assert "y_max" in r["error"]
    r = run("plot", "--names", "meas", f"--output={out}", expect=2)
    assert r["needs_user_input"] and "overwrite" in r["error"]


def test_plot_png_still_available(files, tmp_path):
    pytest.importorskip("matplotlib")
    run("load", f"--path={files / 'meas.csv'}", "--name=meas")
    out = tmp_path / "p.png"
    run("plot", "--names", "meas", f"--output={out}")
    assert out.is_file() and out.read_bytes()[:4] == b"\x89PNG"


def test_viewer_decimation_keeps_spikes():
    import sys as _s
    _s.path.insert(0, str(ROOT / "scripts"))
    from cplib import viewer
    t = np.arange(3_000_000) * 1e-9
    i = np.zeros_like(t)
    i[1_234_567] = 5.0
    i[2_222_222] = -3.0
    tt, ii = viewer.decimate_minmax(t, i, 100_000)
    assert len(tt) <= 100_002 and ii.max() == 5.0 and ii.min() == -3.0 and np.all(np.diff(tt) > 0)


def test_errors_are_user_input(files, tmp_path):
    r = run("load", "--path=/no/such/file.csv", expect=2)
    assert r["status"] == "error" and r["needs_user_input"] is True
    run("load", f"--path={files / 'idle.csv'}", "--name=idle")
    r = run("load", f"--path={files / 'idle.csv'}", "--name=idle", expect=2)
    assert "이미" in r["error"]
    r = run("analyze", "--name=nothing", expect=2)
    assert "idle" in r["error"]
    r = run("export", "--name=idle", f"--output={tmp_path / 'nodir' / 'x.csv'}", expect=2)
    assert "폴더가 없습니다" in r["error"]
    r = run("transform", "--name=idle", expect=2)
    assert "바꿀 내용" in r["error"]
    r = run("transform", "--name=idle", "--repeat=3", "--repeat-period=0.5ms", expect=2)
    assert "repeat_period" in r["error"]


def test_hspice_export_roundtrip(files, tmp_path):
    run("load", f"--path={files / 'meas.csv'}", "--name=meas")
    inc = tmp_path / "load.inc"
    r = run("export", "--name=meas", f"--output={inc}")
    assert r["format"] == "hspice" and r["subckt"] == "CP_meas" and "X1" in r["summary"]
    txt = inc.read_text()
    assert ".SUBCKT CP_meas P N" in txt and "I1 P N PWL(" in txt and txt.rstrip().endswith(".ENDS")
    back = run("load", f"--path={inc}", "--name=back")
    assert back["profiles"][0]["points"] == 2000
    assert back["profiles"][0]["mean"] == run("analyze", "--name=meas")["basic"]["mean"]


def test_workspace_defaults_to_current_dir(files, tmp_path):
    env = {k: v for k, v in os.environ.items() if k != "CP_WORKSPACE"}
    work = tmp_path / "proj"
    work.mkdir()
    p = subprocess.run([sys.executable, str(CLI), "load", f"--path={files / 'idle.csv'}", "--json"], cwd=str(work),
                       env=env, capture_output=True, text=True)
    out = json.loads(p.stdout.strip().splitlines()[-1])
    assert out["workspace"] == str((work / "cp_workspace").resolve())
    assert (work / "cp_workspace" / "idle.npz").is_file()
    env["CP_WORKSPACE"] = "ws_rel"           # 상대경로는 현재 폴더 기준
    p = subprocess.run([sys.executable, str(CLI), "list", "--json"], cwd=str(work), env=env, capture_output=True,
                       text=True)
    assert json.loads(p.stdout.strip().splitlines()[-1])["workspace"] == str((work / "ws_rel").resolve())


def test_keep_points_scale_and_export_preserve_points(tmp_path):
    t = [0, 1, 2, 3, 4, 5, 4.5, 5, 6, 7, 8, 7.5, 8, 9, 10]
    i = [1, 1, 1, 1, 1, 99, 2, 2, 2, 2, 99, 3, 3, 3, 3]
    src = tmp_path / "bt.csv"
    src.write_text("TIME (us),I (mA)\n" + "".join(f"{a},{b}\n" for a, b in zip(t, i)))
    r = run("load", f"--path={src}", "--name=raw", "--keep-points")
    assert r["profiles"][0]["points"] == 15 and "원본 점 그대로" in r["profiles"][0]["sampling"]
    assert run("load", f"--path={src}", "--name=clean")["profiles"][0]["points"] == 13
    r = run("transform", "--name=raw", "--current-scale=2", "--time-shift=1us")
    assert r["profile"]["points"] == 15 and any("그대로 유지" in n for n in r["notes"])
    out = tmp_path / "scaled.csv"
    r = run("export", f"--name={r['result_name']}", f"--output={out}", "--time-unit=us", "--current-unit=mA",
            "--no-history")
    rows = [ln.split(",") for ln in out.read_text().splitlines()[1:]]
    assert [float(x[0]) for x in rows] == pytest.approx([a + 1 for a in t])
    assert [float(x[1]) for x in rows] == pytest.approx([2 * b for b in i])
    assert "원본 점 그대로" in r["summary"]
    a_raw = run("analyze", "--name=raw")
    assert a_raw["basic"]["mean"] == run("analyze", "--name=clean")["basic"]["mean"]
    assert any("임시 사본" in n for n in a_raw["notes"])
    r = run("transform", "--name=raw", "--t-start=1us", "--t-end=9us")
    assert any("임시 사본" in n for n in r["notes"])
    r = run("combine", "--names", "raw", "clean", "--weights=1,-1")
    assert mA(run("analyze", f"--name={r['result_name']}")["basic"]["max"]) == pytest.approx(0)


def test_shift_and_add_zero_point(tmp_path):
    src = tmp_path / "current_list.txt"
    src.write_text("0 1.2m\n1n 1.5m\n2n 3m\n1.9n 2.8m\n4n 1m\n")          # 시간 역행 1곳 포함
    run("load", f"--path={src}", "--name=cl", "--keep-points")
    r = run("transform", "--name=cl", "--time-shift=5us", "--add-point=0,0")
    assert r["applied"] == ["시간 이동 +5 us", "(0 s, 0 A) 점을 맨 앞에 추가"] and r["profile"]["points"] == 6
    out = tmp_path / "o.pwl"
    run("export", f"--name={r['result_name']}", f"--output={out}")
    rows = [list(map(float, ln.split())) for ln in out.read_text().splitlines()]
    assert rows[0] == [0, 0]
    assert [x[0] for x in rows[1:]] == pytest.approx([5e-6, 5.001e-6, 5.002e-6, 5.0019e-6, 5.004e-6])
    assert [x[1] for x in rows[1:]] == pytest.approx([1.2e-3, 1.5e-3, 3e-3, 2.8e-3, 1e-3])
    r = run("transform", "--name=cl", "--add-point=0", expect=2)
    assert "'시각,전류'" in r["error"]


def test_export_like_source_keeps_netlist(tmp_path):
    src = tmp_path / "a.sp"
    src.write_text("* CPU load\n.SUBCKT CPU_LOAD VDD_CORE VSS_CORE\nRleak VDD_CORE VSS_CORE 10k\n"
                   "Icpu VDD_CORE VSS_CORE PWL(\n+ 0n 1.2m\n+ 1n 1.5m\n+ 2n 3m $ burst\n+ 4n 1m\n+ ) TD=0\n.ENDS CPU_LOAD\n")
    run("load", f"--path={src}", "--name=a", "--keep-points")
    run("transform", "--name=a", "--time-shift=5us", "--add-point=0,0", "--result-name=a2")
    out = tmp_path / "out.sp"
    run("export", "--name=a2", f"--output={out}", "--like-source")
    o, s = out.read_text().splitlines(), src.read_text().splitlines()
    assert o[:4] == s[:4] and o[-2:] == s[-2:] == ["+ ) TD=0", ".ENDS CPU_LOAD"]
    assert o[4:9] == ["+ 0 0", "+ 5u 1.2m", "+ 5.001u 1.5m", "+ 5.002u 3m", "+ 5.004u 1m"]
    inline = tmp_path / "b.inc"
    inline.write_text(".subckt gpu_ld p n\nigpu p n pwl (0, 0.001, 1e-09, 0.002)\n.ends\n")
    run("load", f"--path={inline}", "--name=b")
    run("transform", "--name=b", "--current-scale=2", "--result-name=b2")
    out2 = tmp_path / "b_out.inc"
    run("export", "--name=b2", f"--output={out2}", "--like-source")
    assert out2.read_text().splitlines() == [".subckt gpu_ld p n", "igpu p n pwl (0, 0.002, 1e-09, 0.004)", ".ends"]


def test_export_like_source_table(tmp_path):
    src = tmp_path / "c.csv"
    src.write_text("# meas 1\nTime (us),I (mA)\n0,1.2\n0.001,1.5\n0.002,3\n")
    run("load", f"--path={src}", "--name=c")
    run("transform", "--name=c", "--current-scale=2", "--result-name=c2")
    out = tmp_path / "c_out.csv"
    run("export", "--name=c2", f"--output={out}", "--like-source")
    assert out.read_text().splitlines() == ["# meas 1", "Time (us),I (mA)", "0,2.4", "0.001,3", "0.002,6"]
