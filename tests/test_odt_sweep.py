import itertools

import numpy as np
import pytest
import yaml

from odt_sweep import channel as ch
from odt_sweep.cli import TEMPLATE, main
from odt_sweep.config import ConfigError, Corner, load, parse
from odt_sweep.engine import Engine, _choose


def config(tmp_path, packages=(4, 4), **over):
    path = tmp_path / "c.yaml"
    assert main(["init", "--packages", ",".join(map(str, packages)), "-o", str(path), "--force"]) == 0
    d = yaml.safe_load(path.read_text(encoding="utf-8"))
    d.update(over)
    return d


def write_touchstone(path, f, s, fmt="RI", unit="GHZ", per_line=4):
    scale = {"GHZ": 1e9, "MHZ": 1e6}[unit]
    n = s.shape[1]
    with open(path, "w") as fh:
        fh.write(f"! comment\n# {unit} S {fmt} R 50\n")
        for fi, m in zip(f, s):
            m = m.T if n == 2 else m
            v = m.reshape(-1)
            pairs = {"RI": lambda x: (x.real, x.imag), "MA": lambda x: (abs(x), np.degrees(np.angle(x))),
                     "DB": lambda x: (20 * np.log10(abs(x)), np.degrees(np.angle(x)))}[fmt]
            tok = [f"{a:.15g} {b:.15g}" for a, b in map(pairs, v)]
            lines = [" ".join(tok[i:i + per_line]) for i in range(0, len(tok), per_line)]
            fh.write(f"{fi / scale:.15g} " + "\n  ".join(lines) + " ! tail\n")


# ---- 물리 검증 -----------------------------------------------------------
def ideal_node(engine):
    """모든 포트가 저항 0으로 한 점에 묶인 채널 (Y 행렬이 존재하지 않는 경우)."""
    n = engine.s.shape[1]
    engine.s = np.broadcast_to(2 / n - np.eye(n), engine.s.shape).astype(complex)
    return engine


def test_single_pole_matches_analytic_eye(tmp_path):
    # 한 점에 R, C만 있으면 아이 높이 = A * (1 - 2 exp(-UI/tau))
    d = config(tmp_path, (2, 2), rise_time_ps=0, samples_per_ui=64, modes=["write"])
    d["write"].update(tx={"r": 40, "c_pf": 1.0}, rx={"r": 60, "c_pf": 0.7})
    d["nt_odt"]["conditions"] = {"r": [240], "c_pf": 0.6}
    cfg = parse(d)
    e = Engine(cfg)
    e.f = np.fft.rfftfreq(e.nt_time, e.ui / e.os)  # 전 대역 사용
    e.jw = 2j * np.pi * e.f
    e.pulse = cfg.vddq * e.os * np.sinc(e.f * e.ui) * np.exp(-1j * np.pi * e.f * e.ui)
    e.s = np.zeros((len(e.f), 5, 5), complex)
    state = ideal_node(e).evaluate((0,) * 4).states[0]
    g = 1 / 40 + 1 / 60 + 3 / 240
    a, tau = 0.5 / 40 / g, (1.0 + 0.7 + 3 * 0.6) * 1e-12 / g
    assert state.height == pytest.approx(a * (1 - 2 * np.exp(-e.ui / tau)), rel=0.02)
    assert state.vref == pytest.approx(a / 2, rel=0.02)


@pytest.mark.parametrize("mode", ["write", "read"])
def test_transfer_matches_direct_nodal_solution(tmp_path, mode):
    cfg = parse(config(tmp_path, (3, 1)))
    e, corner, nt = Engine(cfg), Corner("X", 1.1, 0.9, 0.95, 1.2), (0, 2, 5, 3)
    pick = slice(3, None, 37)
    eye = np.eye(5)
    y_ch = np.linalg.solve(eye + e.s[pick], eye - e.s[pick]) / 50
    base = np.stack([np.full(len(e.f), 0.02, complex)]
                    + [e._y(cfg.nt[k], corner.dram_r, corner.dram_c) for k in nt], -1)
    z = e.loaded_z(base)
    side = cfg.modes[mode]
    for rank, (i, tx), (j, rx) in itertools.product(range(4), enumerate(side.tx), enumerate(side.rx)):
        soc, dram = (tx, rx) if mode == "write" else (rx, tx)
        load_y = base[pick].copy()
        load_y[:, 0] = soc.g / 1.1 + e.jw[pick] * soc.c * 0.9
        load_y[:, rank + 1] = dram.g / 0.95 + e.jw[pick] * dram.c * 1.2
        src, obs = (0, rank + 1) if mode == "write" else (rank + 1, 0)
        cur = np.zeros((5, 1))
        cur[src] = tx.g / (1.1 if mode == "write" else 0.95)
        want = np.linalg.solve(y_ch + load_y[:, :, None] * eye, cur)[:, obs, 0]
        got = e.transfer(mode, rank, z, base, corner)[i, j][pick]
        np.testing.assert_allclose(got, want, rtol=1e-6)


def test_eye_height_is_the_true_worst_pattern(tmp_path):
    # 가능한 모든 비트열을 시간 영역에서 더해 직접 구한 값과 비교
    e = Engine(parse(config(tmp_path, (1,), window_ui=16, samples_per_ui=8)))
    side = e.cfg.modes["write"]
    sbr = np.zeros(e.nt_time)
    rng = np.random.default_rng(1)
    for k, amp in enumerate([0.05, 0.4, -0.06, 0.05, 0.03]):
        sbr[k * 8:k * 8 + 8] = amp * (1 + 0.1 * rng.random(8))
    e.pulse = np.fft.rfft(sbr)[:len(e.f)]
    e.f = np.fft.rfftfreq(e.nt_time)
    e.pulse = np.fft.rfft(sbr)
    h, w, vref, _ = e.eye(np.ones((1, 1, len(e.f))), side)
    best = -1.0
    for p in range(8):
        cur = sbr[p::8][:5]
        v = {b: [np.dot(bits, cur) for bits in itertools.product((0, 1), repeat=5) if bits[1] == b] for b in (0, 1)}
        if min(v[1]) - max(v[0]) > best:
            best, mid = min(v[1]) - max(v[0]), (min(v[1]) + max(v[0])) / 2
    assert h[0, 0] == pytest.approx(best)
    assert vref[0, 0] == pytest.approx(mid)


def test_dfe_removes_only_up_to_its_limit(tmp_path):
    d = config(tmp_path, (1,), window_ui=16, samples_per_ui=8)
    d["write"]["dfe_max_mv"] = [20]
    e = Engine(parse(d))
    sbr = np.zeros(e.nt_time)
    sbr[8:16], sbr[16:24], sbr[24:32] = 0.3, 0.05, 0.01
    e.f, e.pulse = np.fft.rfftfreq(e.nt_time), np.fft.rfft(sbr)
    h = e.eye(np.ones((1, 1, len(e.f))), e.cfg.modes["write"])[0]
    assert h[0, 0] == pytest.approx(0.3 - (0.05 - 0.02) - 0.01)


def test_mask_margin_is_consistent_with_height_and_width(tmp_path):
    d = config(tmp_path, (2, 2))
    e = Engine(parse(d))
    for r in e.run()[::7]:
        for s in r.states:
            side = e.cfg.modes[s.mode]
            assert (s.margin >= 0) == (s.height >= side.mask_h and s.width >= side.mask_w)


# ---- 탐색 규칙 -----------------------------------------------------------
def test_nt_odt_is_shared_and_ranked_by_worst_state(tmp_path):
    res = Engine(parse(config(tmp_path, (2, 2)))).run()
    assert len(res) == 49
    worst = [min(s.margin for s in r.states) for r in res]
    assert worst == sorted(worst, reverse=True)
    assert {(s.mode, s.rank) for s in res[0].states} == set(itertools.product(("write", "read"), range(4)))


def test_shared_soc_setting_vs_per_rank_dram_setting(tmp_path):
    states = Engine(parse(config(tmp_path, (2, 2)))).evaluate((0, 0, 3, 3)).states
    assert len({s.tx for s in states if s.mode == "write"}) == 1
    assert len({s.rx for s in states if s.mode == "read"}) == 1


def test_choose_matches_brute_force():
    m = np.random.default_rng(0).random((3, 4, 5))
    for tp, rp in itertools.product((True, False), repeat=2):
        got = min(m[t][ij] for t, ij in enumerate(_choose(m, tp, rp)))
        want = max(min(m[t, a[t if tp else 0], b[t if rp else 0]] for t in range(3))
                   for a in itertools.product(range(4), repeat=3 if tp else 1)
                   for b in itertools.product(range(5), repeat=3 if rp else 1))
        assert got == pytest.approx(want)


def test_target_ranks_own_nt_odt_is_ignored(tmp_path):
    e = Engine(parse(config(tmp_path, (2, 2), targets=[0])))
    a, b = e.evaluate((0, 1, 2, 2)).states, e.evaluate((5, 1, 2, 2)).states
    assert [s.margin for s in a] == pytest.approx([s.margin for s in b])


def test_refine_never_worse_and_rank_mode_finds_the_best(tmp_path):
    d = config(tmp_path, (2, 1))
    d["nt_odt"]["conditions"]["r"] = [False, 240, 80]
    coarse = Engine(parse(d)).run()[0].margin()
    d["nt_odt"]["refine_top"] = 2
    fine = Engine(parse(d)).run()[0].margin()
    d["nt_odt"].update(refine_top=0, mode="rank")
    full = Engine(parse(d)).run()[0].margin()
    assert coarse <= fine <= full + 1e-12


def test_corner_takes_the_worst(tmp_path):
    slow = {"name": "SLOW", "soc_c": 1.3, "dram_c": 1.3}
    d = config(tmp_path, (2,), corners=[{"name": "TYP"}, slow])
    both = Engine(parse(d)).evaluate((2, 2))
    only = {n: Engine(parse({**d, "corners": [c]})).evaluate((2, 2)) for n, c in (("T", {"name": "T"}), ("S", slow))}
    assert both.margin() <= min(r.margin() for r in only.values()) + 1e-12


# ---- Touchstone ----------------------------------------------------------
@pytest.mark.parametrize("fmt,unit", [("RI", "GHZ"), ("MA", "MHZ"), ("DB", "GHZ")])
@pytest.mark.parametrize("n", [2, 3, 9])
def test_touchstone_formats(tmp_path, fmt, unit, n):
    rng = np.random.default_rng(n)
    f = np.array([1e7, 2e7, 5e7])
    s = rng.normal(size=(3, n, n)) + 1j * rng.normal(size=(3, n, n))
    write_touchstone(tmp_path / f"x.s{n}p", f, s, fmt, unit)
    f2, s2, z0 = ch.read_touchstone(tmp_path / f"x.s{n}p")
    np.testing.assert_allclose(f2, f)
    np.testing.assert_allclose(s2, s, atol=1e-9)
    assert z0 == 50


def test_touchstone_run_equals_synthetic_with_shuffled_ports(tmp_path):
    d = config(tmp_path, (2, 2))
    ref = Engine(parse(d)).evaluate((3, 3, 1, 1))
    f = np.arange(0, 32.05e9, 10e6)
    s = ch.synthetic([2, 2], d["channel"]["synthetic"], f)
    order = [4, 2, 0, 1, 3]  # 파일 포트 순서: 랭크3, 랭크1, SoC, 랭크0, 랭크2
    write_touchstone(tmp_path / "ch.s5p", f, s[:, order][:, :, order])
    d["channel"] = {"touchstone": "ch.s5p", "soc_port": 3, "rank_ports": [4, 2, 5, 1]}
    got = Engine(parse(d, tmp_path)).evaluate((3, 3, 1, 1))
    for a, b in zip(got.states, ref.states):
        assert (a.tx, a.rx) == (b.tx, b.rx)
        assert a.height == pytest.approx(b.height, rel=5e-3)


def test_unused_port_termination():
    # 50옴 3분기에서 한 포트를 50옴으로 종단하면 남은 2포트는 병렬 50옴 하나와 같다
    s = np.broadcast_to(2 / 3 - np.eye(3), (1, 3, 3)).astype(complex)
    got = ch.select_ports(s, 50.0, [0, 1], 50.0)[0]
    np.testing.assert_allclose(got, [[-1 / 3, 2 / 3], [2 / 3, -1 / 3]])


# ---- 입력 오류 -----------------------------------------------------------
@pytest.mark.parametrize("change,text", [
    ({"packages": [4, 0]}, "packages"),
    ({"targets": [8]}, "랭크 8"),
    ({"typo": 1}, "typo"),
    ({"write": {"tx": {"r": [40, 48], "c_pf": [1, 2, 3]}, "rx": {"r": 40, "c_pf": 1},
                "mask": {"height_mv": 50, "width_ui": 0.3}}}, "2개인데"),
    ({"write": {"tx": {"r": [False], "c_pf": 1}, "rx": {"r": 40, "c_pf": 1},
                "mask": {"height_mv": 50, "width_ui": 0.3}}}, "드라이버"),
    ({"nt_odt": {"conditions": {"r": [40, 48, 60, 80, 120, 240], "c_pf": 1}, "mode": "rank"}}, "max_combinations"),
    ({"channel": {"touchstone": "a.s9p", "rank_ports": [2, 3]}}, "포트"),
])
def test_bad_input_is_explained(tmp_path, change, text):
    with pytest.raises(ConfigError, match=text):
        parse({**config(tmp_path), **change})


def test_narrow_band_file_is_rejected(tmp_path):
    f = np.arange(0, 4e9, 50e6)
    write_touchstone(tmp_path / "ch.s3p", f, ch.synthetic([2], {}, f))
    d = config(tmp_path, (2,), channel={"touchstone": "ch.s3p"})
    with pytest.raises(ch.ChannelError, match="GHz"):
        Engine(parse(d, tmp_path))


def test_cli_end_to_end(tmp_path, capsys):
    path = tmp_path / "a.yaml"
    assert main(["init", "--packages", "2,2", "-o", str(path)]) == 0
    assert main(["init", "--packages", "2,2", "-o", str(path)]) == 1  # 덮어쓰기 방지
    assert main(["run", str(path)]) == 0
    assert "1위 조건" in capsys.readouterr().out
    rows = (tmp_path / "a.csv").read_text(encoding="utf-8-sig").splitlines()
    assert len(rows) == 1 + 49 * 8
    assert load(path).nt[0].name == "off"
