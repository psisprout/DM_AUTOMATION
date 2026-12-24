import csv
import sys
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pkg_rl as m

FREQ = np.logspace(4, 9, 41)
NAMES = ["BUMP_VDD_1", "BUMP_VDD_2", "VDD_C1", "VDD_C2", "BALL_VDD"]
# Star: each port reaches a common node through its own R + L; node has C to ground.
R = np.array([2e-3, 4e-3, 5e-3, 8e-3, 3e-3])
L = np.array([20e-12, 30e-12, 100e-12, 150e-12, 200e-12])


def star_s(freq, r, l, c=1e-12, z0=50.0):
    out = []
    for w in 2 * np.pi * freq:
        y = 1 / (r + 1j * w * l)
        ymat = np.diag(y) - np.outer(y, y) / (y.sum() + 1j * w * c)
        e = np.eye(len(r))
        q = np.diag(np.sqrt(np.broadcast_to(z0, len(r))))
        yn = q @ ymat @ q
        out.append(np.linalg.solve(e + yn, e - yn))
    return np.array(out)


def write(path, freq, s, names=NAMES, fmt="RI", unit="Hz", ref="50"):
    scale = m.UNITS[unit.upper()]
    with open(path, "w") as fh:
        for i, n in enumerate(names, 1):
            fh.write(f"! Port[{i}] = {n}\n")
        fh.write(f"# {unit} S {fmt} R {ref}\n")
        for f, mat in zip(freq, s):
            v = (mat.T if len(mat) == 2 else mat).ravel()
            a, b = {"RI": (v.real, v.imag), "MA": (abs(v), np.angle(v, deg=True)),
                    "DB": (20 * np.log10(abs(v)), np.angle(v, deg=True))}[fmt]
            pairs = [f"{x:.15g} {y:.15g}" for x, y in zip(a, b)]
            fh.write(f"{f / scale:.15g} " + "\n  ".join(" ".join(pairs[i:i + 4]) for i in range(0, len(pairs), 4)) + "\n")
    return path


def par(*z):
    return 1 / sum(1 / x for x in z)


@pytest.mark.parametrize("fmt,unit", [("RI", "Hz"), ("MA", "GHz"), ("DB", "MHz")])
def test_rl_matches_circuit(tmp_path, fmt, unit):
    net = m.read_touchstone(write(tmp_path / "a.s5p", FREQ, star_s(FREQ, R, L), fmt=fmt, unit=unit))
    jobs, notes = m.build_paths(m.guess_ports(net))
    assert not notes
    _, rows = m.analyse(net, jobs)
    w = 2 * np.pi * FREQ
    z = R[:, None] + 1j * w * L[:, None]
    zc = 1 / (1j * w * 1e-12)
    src = par(z[0], z[1])
    zd, zb = par(z[2], z[3], zc), par(z[4], zc)
    want = {("decap", "all", "all"): src + par(z[2], z[3], zc), ("decap", "all", "3:VDD_C1"): src + par(z[2], zc),
            ("decap", "all", "4:VDD_C2"): src + par(z[3], zc), ("ball", "all", "all"): src + zb,
            ("decap", "1:BUMP_VDD_1", "all"): z[0] + zd, ("decap", "2:BUMP_VDD_2", "all"): z[1] + zd,
            ("ball", "1:BUMP_VDD_1", "all"): z[0] + zb, ("ball", "2:BUMP_VDD_2", "all"): z[1] + zb}
    assert {r[1:4] for r in rows} == set(want)
    for _, kind, bump, target, r, l in rows:
        np.testing.assert_allclose(r, want[kind, bump, target].real, rtol=1e-5)
        np.testing.assert_allclose(l, want[kind, bump, target].imag / w, rtol=1e-5)


def test_each_matches_direct_and_mixed_reference(tmp_path):
    z0 = np.array([1.0, 1.0, 0.1, 50.0, 75.0])
    net = m.read_touchstone(write(tmp_path / "a.s5p", FREQ, star_s(FREQ, R, L, z0=z0), ref="1 1 0.1 50 75"))
    each = m.input_impedance(net, [0, 1], [2, 3, 4], each=True)
    for k, d in enumerate([2, 3, 4]):
        np.testing.assert_allclose(each[k], m.input_impedance(net, [0, 1], [d]), rtol=1e-7)
    w = 2 * np.pi * FREQ
    z = R[:, None] + 1j * w * L[:, None]
    np.testing.assert_allclose(each[2], par(z[0], z[1]) + par(z[4], 1 / (1j * w * 1e-12)), rtol=1e-6)


def test_two_port_order_and_noise(tmp_path):
    p = tmp_path / "a.s2p"
    p.write_text("# GHz S RI R 50\n1 .1 0 .2 0 .3 0 .4 0\n2 .1 0 .2 0 .3 0 .4 0\n1 2 .3 4 .5\n")
    net = m.read_touchstone(p)
    assert net.s.shape == (2, 2, 2)
    np.testing.assert_allclose(net.s[0], [[.1, .3], [.2, .4]])


def test_version_2(tmp_path):
    p = tmp_path / "a.ts"
    p.write_text("[Version] 2.0\n# MHz S RI\n[Number of Ports] 2\n[Two-Port Data Order] 12_21\n"
                 "[Reference] 1\n 50\n[Network Data]\n1 .1 0 .2 0 .3 0 .4 0\n[End]\n")
    net = m.read_touchstone(p)
    np.testing.assert_allclose(net.s[0], [[.1, .2], [.3, .4]])
    assert list(net.z0) == [1, 50]


@pytest.mark.parametrize("name,type_,net", [
    ("BUMP_VDD_CPU_1", "bump", "VDD_CPU"), ("VDD_CPU_C12", "decap", "VDD_CPU"), ("BALL.VDD", "ball", "VDD"),
    ("DECAP_C4_VDD", "decap", "VDD"), ("U1_VDD", "", "U1_VDD"), ("BUMP_BALL_VDD", "", "VDD")])
def test_guess(name, type_, net):
    p = m.guess_port(1, name)
    assert (p.type, p.net) == (type_, net)


def test_compare_end_to_end(tmp_path, capsys):
    a = write(tmp_path / "a.s5p", FREQ, star_s(FREQ, R, L))
    b = write(tmp_path / "b.s5p", FREQ, star_s(FREQ, R * 1.1, L * 1.2))
    pm = tmp_path / "ports.csv"
    assert m.main(["ports", str(a), "-o", str(pm)]) == 0
    assert m.main(["ports", str(a), "-o", str(pm)]) == 1  # never clobbers an edited map
    out = tmp_path / "out"
    assert m.main(["compare", str(a), str(b), "--ports", str(pm), "--freqs", "1M,5G", "-o", str(out)]) == 0
    rows = list(csv.DictReader(open(out / "summary.csv", encoding="utf-8-sig")))
    assert len(rows) == 16
    assert float(rows[0]["dR_% b"]) == pytest.approx(10, abs=0.1)
    assert float(rows[0]["dL_% b"]) == pytest.approx(20, abs=0.1)
    assert rows[1]["R_mOhm a"] == ""  # outside the simulated range: blank, not extrapolated
    assert "__DATA__" not in (out / "report.html").read_text(encoding="utf-8")


def test_mismatch_and_errors(tmp_path, capsys):
    s = star_s(FREQ, R, L)
    a = write(tmp_path / "a.s5p", FREQ, s)
    b = write(tmp_path / "b.s5p", FREQ, s, names=NAMES[::-1])
    c = write(tmp_path / "c.s4p", FREQ, s[:, :4, :4], names=NAMES[:4])
    d = write(tmp_path / "d.s5p", FREQ, s, names=["x"] * 5)
    t = tmp_path / "t.s5p"
    t.write_text("\n".join(a.read_text().splitlines()[:-1]))
    out = ["-o", str(tmp_path / "o")]
    for files, text in [((a, b), "port name"), ((a, c), "4 ports"), ((d,), "lack a valid type"), ((t,), "truncated"),
                        ((tmp_path / "none.s5p",), "cannot read")]:
        assert m.main(["compare", *map(str, files), *out]) == 1
        assert text in capsys.readouterr().err
    assert m.main(["compare", str(a), str(b), "--ignore-names", *out]) == 0


def test_disconnected_path_is_flagged(tmp_path, capsys):
    r = R.copy()
    r[4] = 1e6
    a = write(tmp_path / "a.s5p", FREQ, star_s(FREQ, r, L))
    assert m.main(["compare", str(a), "-o", str(tmp_path / "o")]) == 0
    assert "bump-to-ball [all -> all] looks disconnected" in capsys.readouterr().err
