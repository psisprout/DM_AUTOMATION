"""Single bit response: an ideal line, a direct Fourier sum, superposition, the outputs."""

from __future__ import annotations

import base64
import csv
import json
import os
import re
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import sbr  # noqa: E402
from chanxt.analysis import Analysis, Key  # noqa: E402
from chanxt.project import DIR_IN, DIR_OUT, Project, Scenario, TermRule  # noqa: E402
from chanxt.touchstone import Network  # noqa: E402
from chanxt.workflow import add_model  # noqa: E402
from tests import make_fixtures as fx  # noqa: E402
from tests.test_tdr import line_s  # noqa: E402

QUIET = dict(log=lambda *_: None)


def ideal_lines(td=300e-12):
    """Net A: a matched 50 ohm line of delay ``td``; net B the same, uncoupled."""
    f = np.linspace(10e6, 40e9, 4000)
    s = np.zeros((len(f), 4, 4), dtype=complex)
    s[:, 0:2, 0:2] = line_s(f, 50.0, td)
    s[:, 2:4, 2:4] = line_s(f, 50.0, td)
    return Network(freq=f, s=s, z0=np.full(4, 50.0), port_names=["A_SoC", "A_DRAM", "B_SoC", "B_DRAM"])


def by_port(curves):
    return {(c.model, c.net, c.loc): c for c in curves}


RN_PORTS = ["A_SoC", "A_DRAM", "B_SoC", "B_DRAM", "C_SoC", "C_DRAM", "VSS_X"]


def resistive_net():
    """Three nets of 8 ohm with 300 ohm coupling at both ends and a VSS port (shorted
    by default): S-parameters that do not change with frequency, which the stand-in
    simulator of tests/spice_lite.py can solve."""
    ix = {n: i for i, n in enumerate(RN_PORTS)}
    y = np.eye(7) / 5000.0

    def r(a, b, ohm):
        i, j = ix[a], ix[b]
        y[i, i] += 1 / ohm
        y[j, j] += 1 / ohm
        y[i, j] -= 1 / ohm
        y[j, i] -= 1 / ohm

    for n in "ABC":
        r(f"{n}_SoC", f"{n}_DRAM", 8.0)
        r(f"{n}_DRAM", "VSS_X", 3000.0)
    for a, b in (("A", "B"), ("B", "C")):
        r(f"{a}_SoC", f"{b}_SoC", 300.0)
        r(f"{a}_DRAM", f"{b}_DRAM", 300.0)
    s = np.linalg.solve((np.eye(7) + 50.0 * y).T, (np.eye(7) - 50.0 * y).T).T
    f = np.linspace(10e6, 40e9, 400)
    return Network(freq=f, s=np.tile(s, (len(f), 1, 1)).astype(complex), z0=np.full(7, 50.0),
                   port_names=list(RN_PORTS))


def resistive_scenario():
    """SoC drives, DRAM receives on 60 ohm || 0.5 pF; B has its own driver, R || C."""
    sc = Scenario("W", ports={n: (DIR_IN if n.endswith("SoC") else DIR_OUT) for n in RN_PORTS[:6]})
    sc.vtf_tx = TermRule(type="r", r=40.0)
    sc.vtf_rx = TermRule(type="rc_parallel", r=60.0, c=0.5e-12)
    sc.set_vtf_net("B", "tx", TermRule(type="rc_parallel", r=34.0, c=0.4e-12))
    return sc


class IdealLine(unittest.TestCase):
    """Ron = ODT = Z0: the receiver sees half the source's bit, ``td`` later."""

    @classmethod
    def setUpClass(cls):
        net = ideal_lines()
        p = cls.p = Project()
        add_model(p, net, "ln")
        sc = Scenario("W", ports={"A_SoC": DIR_IN, "A_DRAM": DIR_OUT,
                                  "B_SoC": DIR_IN, "B_DRAM": DIR_OUT})
        sc.vtf_tx = TermRule(type="r", r=50.0)
        sc.vtf_rx = TermRule(type="r", r=50.0)
        p.scenarios = [sc]
        p.default_gbps = 8.0
        cls.a = Analysis(p, {"ln": net}).build()

    def run_bits(self, **kw):
        st = sbr.SbrSettings(scenario="W", bits=kw.pop("bits", {"A": "010"}), **kw)
        return by_port(sbr.run(self.a, st, **QUIET))

    def at(self, c, t):
        return float(np.interp(t, c.time, c.volt))

    def test_thru_is_the_bit_delayed_and_halved(self):
        cs = self.run_bits()
        th, dr = cs[("ln", "A", "DRAM")], cs[("ln", "A", "SoC")]
        self.assertEqual((th.role, th.side, dr.role, dr.side), ("thru", "OUT", "driver", "IN"))
        ui, td = 125e-12, 300e-12
        h0, t0 = th.main_cursor()
        self.assertAlmostEqual(h0, 0.5, delta=0.008)
        self.assertTrue(td + 0.1 * ui <= t0 <= td + 0.9 * ui, t0)
        # 50 % points of the edges at td and td + UI, the top in between
        self.assertAlmostEqual(self.at(th, td), 0.25, delta=0.01)
        self.assertAlmostEqual(self.at(th, td + ui), 0.25, delta=0.01)
        self.assertAlmostEqual(self.at(th, td + ui / 2), 0.5, delta=0.008)
        self.assertAlmostEqual(self.at(th, td - ui), 0.0, delta=0.006)
        # the band stops at 5 x the rate: what is left of its ripple
        for k, v in th.cursors().items():
            self.assertLess(abs(v), 0.008, k)
        self.assertLess(th.isi(), 0.03)
        # the driver pin: the matched line takes the same half, at once
        self.assertAlmostEqual(self.at(dr, ui / 2), 0.5, delta=0.008)
        self.assertAlmostEqual(self.at(dr, td + ui / 2), 0.0, delta=0.006)
        # the other net is not coupled
        for loc, role in (("SoC", "NEXT"), ("DRAM", "FEXT")):
            c = cs[("ln", "B", loc)]
            self.assertEqual(c.role, role)
            self.assertLess(float(np.max(np.abs(c.volt))), 1e-6)

    def test_101_swing_and_edge(self):
        cs = self.run_bits(bits={"A": "101"}, swing=0.4, rise_ui=0.3)
        th = cs[("ln", "A", "DRAM")]
        self.assertAlmostEqual(th.base, 0.2, places=6)
        h0, t0 = th.main_cursor()
        self.assertAlmostEqual(h0, -0.2, delta=0.004)
        self.assertAlmostEqual(self.at(th, 300e-12 + 62.5e-12), 0.0, delta=0.004)
        self.assertAlmostEqual(self.at(th, 0.0), 0.2, delta=0.003)
        # a 0-100 % edge of 0.3 UI: the 101 bit's falling edge is 10 % down
        # 0.4 x 0.3 UI after it starts (at td - 0.15 UI)
        self.assertAlmostEqual(self.at(th, 300e-12 - 0.15 * 125e-12 + 0.04 * 0.3 * 125e-12 / 0.04 * 0.1),
                               0.2 - 0.02, delta=0.005)
        # no edge at all: the band's own edge, with its Gibbs overshoot
        cs = self.run_bits(bits={"A": "101"}, swing=0.4, rise_ui=0.0)
        h0, _ = cs[("ln", "A", "DRAM")].main_cursor()
        self.assertTrue(-0.2 * 1.10 < h0 < -0.2, h0)

    def test_window_and_filters(self):
        cs = self.run_bits(window_ui=10, show_in=False)
        self.assertEqual(sorted(k[1:] for k in cs), [("A", "DRAM"), ("A", "src"), ("B", "DRAM")])
        c = cs[("ln", "A", "DRAM")]
        self.assertAlmostEqual(c.time[-1], 10 * 125e-12, delta=5e-12)
        self.assertAlmostEqual(c.time[0], -sbr.PRE_UI * 125e-12, delta=5e-12)
        cs = self.run_bits(min_mv=0.5)
        self.assertEqual(sorted(k[1:] for k in cs), [("A", "DRAM"), ("A", "SoC"), ("A", "src")])
        cs = self.run_bits(min_mv=0.5, show_src=False)
        self.assertEqual(sorted(k[1:] for k in cs), [("A", "DRAM"), ("A", "SoC")])

    def test_input(self):
        """The input is the bit as put in (before Ron): the thru of the matched line is
        half of it, td later."""
        ui, td = 125e-12, 300e-12
        for bit, rise in (("010", 0.2), ("101", 0.3), ("010", 1.5)):
            cs = self.run_bits(bits={"A": bit}, swing=0.8, rise_ui=rise)
            src, th = cs[("ln", "A", "src")], cs[("ln", "A", "DRAM")]
            self.assertEqual((src.role, src.side, src.port, src.label),
                             ("input", "SRC", "A@src", "A@src (input)"))
            sg = 1 if bit == "010" else -1
            self.assertEqual(src.sign, sg)
            self.assertAlmostEqual(src.base, 0.0 if sg > 0 else 0.8)
            tr = rise * ui
            self.assertAlmostEqual(self.at(src, 0.0), 0.4, places=9)  # 50 % at t = 0 and UI
            self.assertAlmostEqual(self.at(src, ui), 0.4, places=9)
            top = 0.8 * min(1.0, 1.0 / rise)  # an edge longer than the UI: never the full swing
            self.assertAlmostEqual(self.at(src, ui / 2), top if sg > 0 else 0.8 - top, places=9)
            before = src.volt[src.time < -tr / 2]
            self.assertTrue(len(before) and np.all(np.abs(before - src.base) < 1e-12))
            np.testing.assert_allclose(src.time, th.time)
            # the matched line's receiver: half of the input, td later (band-limit ripple aside)
            t = np.linspace(-0.5 * ui, 2 * ui, 41)
            np.testing.assert_allclose(np.interp(t + td, th.time, th.volt),
                                       0.5 * np.interp(t, src.time, src.volt), atol=0.012)
        self.assertFalse(any(k[2] == "src" for k in self.run_bits(show_src=False)))
        # an ideal edge
        v = sbr.bit_wave(np.array([-1e-12, 0.0, 1e-12, 124e-12, 125e-12, 126e-12]), 1, 1.0, 125e-12, 0.0)
        np.testing.assert_allclose(v, [0, 0.5, 1, 1, 0.5, 0])

    def test_errors(self):
        with self.assertRaises(ValueError):
            sbr.run(self.a, sbr.SbrSettings(scenario="W", bits={}), **QUIET)
        with self.assertRaises(ValueError):
            sbr.run(self.a, sbr.SbrSettings(scenario="nope", bits={"A": "010"}), **QUIET)
        notes = []
        cs = sbr.run(self.a, sbr.SbrSettings(scenario="W", bits={"A": "010", "Z": "010"}),
                     log=notes.append)
        self.assertTrue(any("Z not driven" in n for n in notes))
        self.assertTrue(cs)


class Channel(unittest.TestCase):
    """The coupled-ladder fixture under the LP5 WRITE scenario."""

    @classmethod
    def setUpClass(cls):
        net, _ = fx.channel()
        cls.net = net
        p = cls.p = Project()
        add_model(p, net, "ch")
        fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
        sc = p.scenario("WRITE")
        sc.vtf_tx = TermRule(type="r", r=40.0)
        sc.vtf_rx = TermRule(type="rc_parallel", r=60.0, c=0.6e-12)
        # the switch does not matter: SBR uses the VTF loads either way
        sc.vtf = False
        cls.a = Analysis(p, {"ch": net}).build()

    def run_bits(self, bits, **kw):
        return by_port(sbr.run(self.a, sbr.SbrSettings(scenario="WRITE", bits=bits, **kw), **QUIET))

    def test_voltages_are_the_vtf(self):
        p = Project.from_dict(self.p.to_dict())
        p.scenario("WRITE").vtf = True
        a = Analysis(p, {"ch": self.net}).build()
        v, ports = a.vtf_voltages("ch", "WRITE", ["DQ3", "DQ4"])
        il = Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")
        xt = Key("WRITE", "XT_VTF", "DRAM", "DQ3", "DQ4", "SoC")
        cx = a.complex_items("ch", [il, xt])
        k = ports.index(("DQ3", "DRAM"))
        np.testing.assert_allclose(v[:, k, 0], cx[il][:, 0], atol=1e-12)
        np.testing.assert_allclose(v[:, k, 1], cx[xt][:, 0], atol=1e-12)
        with self.assertRaises(ValueError):
            a.vtf_voltages("ch", "WRITE", ["VDDQ"])

    def direct(self, alias, scen, net_loc, bits, st, t):
        """The waveform by a plain Fourier sum over the file's own points (trapezoid, DC
        added), independent of the uniform grid and the FFT."""
        nets = list(bits)
        v, ports = self.a.vtf_voltages(alias, scen, nets)
        h = v[:, ports.index(net_loc), :]
        f = np.concatenate(([0.0], self.net.freq))
        h = np.vstack((sbr.dc_value(self.net.freq, h)[None], h))
        fmax = f[-1]
        taper = np.ones_like(f)
        top = f > 0.9 * fmax
        taper[top] = 0.5 * (1 + np.cos(np.pi * (f[top] - 0.9 * fmax) / (0.1 * fmax)))
        x = np.zeros(len(f), dtype=complex)
        base = 0.0
        for j, n in enumerate(nets):
            ui = 1e-9 / st.rate_of(self.p, n)
            b = ui * np.sinc(f * ui) * np.sinc(f * st.rise_ui * ui) * np.exp(-1j * np.pi * f * ui)
            sg = 1.0 if bits[n] == "010" else -1.0
            x += sg * st.swing * h[:, j] * b
            if sg < 0:
                base += st.swing * h[0, j].real
        x *= taper
        ph = np.exp(2j * np.pi * f[:, None] * t[None, :])
        trapezoid = getattr(np, "trapezoid", None) or np.trapz
        return base + 2 * trapezoid((x[:, None] * ph).real, f, axis=0)

    def test_against_a_direct_fourier_sum(self):
        bits = {"DQ3": "010", "DQ4": "101", "CA0": "010"}
        st = sbr.SbrSettings(scenario="WRITE", bits=bits, swing=0.5)
        cs = by_port(sbr.run(self.a, st, **QUIET))
        t = np.linspace(-0.1e-9, 1.2e-9, 27)
        for loc_net in [("DQ3", "DRAM"), ("DQ2", "DRAM"), ("DQ2", "SoC"), ("DQ4", "SoC"),
                        ("CA0", "DRAM")]:
            c = cs[("ch",) + loc_net]
            want = self.direct("ch", "WRITE", loc_net, bits, st, t)
            got = np.interp(t, c.time, c.volt)
            scale = float(np.max(np.abs(c.volt - c.base)))
            np.testing.assert_allclose(got, want, atol=0.01 * scale + 1e-5, err_msg=str(loc_net))

    def test_superposition_and_101(self):
        both = self.run_bits({"DQ3": "010", "DQ4": "101"})
        a = self.run_bits({"DQ3": "010"})
        b = self.run_bits({"DQ4": "101"})
        b010 = self.run_bits({"DQ4": "010"})
        for k, c in both.items():
            if c.role == "input":
                continue
            n = min(len(c.volt), len(a[k].volt), len(b[k].volt))
            np.testing.assert_allclose(c.volt[:n], a[k].volt[:n] + b[k].volt[:n], atol=1e-9)
            n = min(len(b[k].volt), len(b010[k].volt))
            np.testing.assert_allclose(b[k].volt[:n], b[k].base - b010[k].volt[:n], atol=1e-9)
        self.assertEqual(both[("ch", "DQ2", "SoC")].role, "NEXT")
        self.assertEqual(both[("ch", "DQ2", "DRAM")].role, "FEXT")
        self.assertEqual(both[("ch", "DQ4", "DRAM")].role, "thru")

    def test_area_is_dc_gain_times_ui(self):
        """The bit's area: H(0) x UI x swing, at every rate (CA0 runs at a quarter)."""
        bits = {"DQ3": "010", "CA0": "101"}
        cs = self.run_bits(bits, swing=0.8)
        v, ports = self.a.vtf_voltages("ch", "WRITE", ["DQ3", "CA0"])
        dc = sbr.dc_value(self.net.freq, v)
        for net, j, ui, sg in (("DQ3", 0, 125e-12, 1), ("CA0", 1, 500e-12, -1)):
            c = cs[("ch", net, "DRAM")]
            self.assertAlmostEqual(c.ui, ui, places=15)
            dt = c.time[1] - c.time[0]
            area = float(np.sum(c.volt - c.base) * dt)
            h_own = dc[ports.index((net, "DRAM")), j]
            # the other driver's crosstalk has (nearly) no area: DC coupling is nil
            self.assertAlmostEqual(area, sg * 0.8 * h_own * ui, delta=0.01 * 0.8 * h_own * ui)
        # CA0's flat top is about 4 of DQ3's UI wide
        ca = cs[("ch", "CA0", "DRAM")]
        low = (ca.volt - ca.base) < 0.5 * ca.main_cursor()[0]
        width = np.sum(low) * (ca.time[1] - ca.time[0])
        self.assertAlmostEqual(width, 500e-12, delta=40e-12)

    def test_rx_filter_only_at_receivers(self):
        plain = self.run_bits({"DQ3": "010"}, window_ui=24)
        rx = self.run_bits({"DQ3": "010"}, window_ui=24, rx_bw=0.75)
        th0, th1 = plain[("ch", "DQ3", "DRAM")], rx[("ch", "DQ3", "DRAM")]
        # slower edges, later (a Butterworth may overshoot, so the peak need not drop)
        self.assertLess(np.max(np.abs(np.diff(th1.volt))), 0.8 * np.max(np.abs(np.diff(th0.volt))))
        self.assertGreater(th1.main_cursor()[1], th0.main_cursor()[1])
        dt = th0.time[1] - th0.time[0]
        self.assertAlmostEqual(np.sum(th1.volt) * dt, np.sum(th0.volt) * dt, delta=1e-13)
        np.testing.assert_allclose(rx[("ch", "DQ3", "SoC")].volt, plain[("ch", "DQ3", "SoC")].volt)

    def test_breakdown(self):
        """The parts at a broken-down port add up to its waveform, and each is the run
        with only that driver sending its bit."""
        bits = {"DQ3": "010", "DQ2": "101", "DQ4": "101", "CA0": "010"}
        kw = dict(window_ui=24, rx_bw=0.75, swing=0.8)
        cs = self.run_bits(bits, split=["DQ3", "DQ1", "NOPE"], **kw)
        c = cs[("ch", "DQ3", "DRAM")]
        self.assertEqual([p.net for p in c.parts][0], "DQ3")
        self.assertTrue(c.parts[0].own and not any(p.own for p in c.parts[1:]))
        self.assertEqual(sorted(p.net for p in c.parts), sorted(bits))
        np.testing.assert_allclose(np.sum([p.volt for p in c.parts], axis=0), c.volt, atol=1e-12)
        self.assertAlmostEqual(sum(p.base for p in c.parts), c.base, places=12)
        peaks = [abs(p.peak(c.time)[0]) for p in c.parts[1:]]
        self.assertEqual(peaks, sorted(peaks, reverse=True))  # largest aggressor first
        for p in c.parts:
            alone = self.run_bits({p.net: p.bit}, **kw)[("ch", "DQ3", "DRAM")]
            self.assertAlmostEqual(p.base, alone.base, places=12)
            same = len(alone.time) == len(c.time) and np.allclose(alone.time, c.time, rtol=0,
                                                                     atol=1e-18)
            if same:  # a driver at DQ3's rate: the same time points, the same numbers
                np.testing.assert_allclose(p.volt, alone.volt, atol=1e-12, err_msg=p.net)
            else:  # CA0 alone runs on its own (2 Gb/s) grid
                got = np.interp(alone.time, c.time, p.volt)
                np.testing.assert_allclose(got, alone.volt, atol=1e-3 * 0.8, err_msg=p.net)
        # a quiet net's waveform: only aggressors; nets not asked for have no parts
        q = cs[("ch", "DQ1", "DRAM")]
        self.assertEqual(q.role, "FEXT")
        self.assertFalse(any(p.own for p in q.parts))
        self.assertFalse(cs[("ch", "DQ4", "DRAM")].parts)
        # the table: total = own + aggressors at the main cursor
        rows = [r for r in sbr.breakdown_rows(cs.values()) if r[1] == "DQ3" and r[2] == "DRAM"]
        by = {r[5] if r[5] != "aggressor" else r[6]: r for r in rows}
        self.assertEqual([r[5] for r in rows][:2], ["total", "own"])
        self.assertEqual(rows[-1][5], "aggressors")
        h0, t0 = c.main_cursor()
        self.assertAlmostEqual(by["total"][11], h0 * 1e3, places=9)
        self.assertAlmostEqual(by["total"][12], t0 * 1e12, places=6)
        self.assertAlmostEqual(by["own"][11] + by["aggressors"][11], by["total"][11], places=9)
        self.assertAlmostEqual(sum(by[n][11] for n in ("DQ2", "DQ4", "CA0")), by["aggressors"][11],
                               places=9)
        # receivers before driver pins; a quiet net has no "aggressors" row (its total is that)
        order = [(r[1], r[2]) for r in sbr.breakdown_rows(cs.values()) if r[5] == "total"]
        self.assertEqual(order, [("DQ1", "DRAM"), ("DQ3", "DRAM"), ("DQ1", "SoC"), ("DQ3", "SoC")])
        self.assertNotIn("aggressors", [r[5] for r in sbr.breakdown_rows([q])])
        # skipping quiet ports never drops a broken-down one
        cs = self.run_bits({"DQ3": "010"}, split=["CA2"], min_mv=1e6, window_ui=8)
        self.assertEqual(sorted(k[1] for k in cs), ["CA2", "CA2", "DQ3", "DQ3", "DQ3"])
        # outputs
        cs = self.run_bits(bits, split=["DQ3"], **kw)
        curves = list(cs.values())
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "w.csv")
            sbr.write_csv(curves, path)
            with open(path, encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
            head = rows[0]
            for name in ("DQ3@DRAM (thru)", "DQ3@DRAM ← DQ3 (own, 010)", "DQ3@DRAM ← DQ2 (101)",
                         "DQ3@DRAM ← aggressors (sum)"):
                self.assertIn(name, head)
            col = {n: head.index(n) for n in head}
            for r in rows[1::50]:
                total = float(r[col["DQ3@DRAM (thru)"]])
                parts = float(r[col["DQ3@DRAM ← DQ3 (own, 010)"]]) + float(
                    r[col["DQ3@DRAM ← aggressors (sum)"]])
                self.assertAlmostEqual(total, parts, delta=1e-3)
            path = os.path.join(tmp, "bd.csv")
            sbr.write_breakdown_csv(curves, path)
            with open(path, encoding="utf-8-sig") as fh:
                table = list(csv.DictReader(fh))
            self.assertEqual(table[0]["part"], "total")
            self.assertEqual(len(table), 2 * (1 + 4 + 1))  # DRAM and SoC: total, 4 parts, sum
            path = os.path.join(tmp, "s.html")
            sbr.write_html(curves, path, settings=sbr.SbrSettings(scenario="WRITE", bits=bits),
                           project=self.p)
            with open(path, encoding="utf-8") as fh:
                page = fh.read()
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>',
                                    page, re.S).group(1).replace("<\\/", "</"))
        titles = [p["title"] for p in data["panes"]]
        self.assertEqual(titles[1:3], ["Inputs: the driven nets' sources (before Ron)",
                                       "DQ3@DRAM (thru) = own + aggressors (largest 8)"])
        self.assertEqual(len(data["panes"][1]["items"]), 4)  # the four driven nets' inputs
        self.assertEqual(len(data["panes"][2]["items"]), 1 + 4 + 1)
        labels = {k["l"] for k in data["keys"]}
        self.assertIn("DQ3@DRAM ← DQ4 (101)", labels)
        self.assertIn("breakdown", {k["g"][0] for k in data["keys"]})

    def test_settings_round_trip_and_project(self):
        st = sbr.SbrSettings(scenario="WRITE", models=["ch"], bits={"DQ3": "010", "DQ4": "bad"},
                             gbps=6.4, rise_ui=0.3, swing=0.5, rx_bw=0.75, show_in=False,
                             window_ui=30, x_unit="ui", min_mv=1.0, split=["DQ3"])
        d = sbr.SbrSettings.from_dict(json.loads(json.dumps(st.to_dict())))
        self.assertEqual(d.bits, {"DQ3": "010"})
        self.assertEqual(d.split, ["DQ3"])
        self.assertEqual((d.gbps, d.rise_ui, d.swing, d.rx_bw, d.show_in, d.window_ui, d.x_unit),
                         (6.4, 0.3, 0.5, 0.75, False, 30.0, "ui"))
        self.assertEqual(sbr.SbrSettings.from_dict({"x_unit": "ps", "gbps": "x"}).x_unit, "ns")
        p = Project.from_dict(self.p.to_dict())
        p.sbr = d.to_dict()
        q = Project.from_dict(json.loads(json.dumps(p.to_dict())))
        self.assertEqual(q.sbr, d.to_dict())
        self.assertIn("6.4 Gb/s", d.describe(q))

    def test_outputs(self):
        bits = {"DQ3": "010", "DQ4": "101"}
        st = sbr.SbrSettings(scenario="WRITE", bits=bits, x_unit="ui")
        curves = sbr.run(self.a, st, **QUIET)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sbr.csv")
            sbr.write_csv(curves, path)
            with open(path, encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(rows[0][0], "time_ps")
            self.assertIn("DQ3@DRAM (thru)", rows[0])
            self.assertEqual(len(rows), len(curves[0].time) + 1)
            col = rows[0].index("DQ3@DRAM (thru)")
            c = by_port(curves)[("ch", "DQ3", "DRAM")]
            np.testing.assert_allclose([float(r[col]) for r in rows[1:]], c.volt * 1e3, rtol=1e-5)
            path = os.path.join(tmp, "table.csv")
            sbr.write_summary_csv(curves, path)
            with open(path, encoding="utf-8-sig") as fh:
                table = list(csv.DictReader(fh))
            self.assertEqual(len(table), len(curves))
            row = next(r for r in table if r["net"] == "DQ4" and r["loc"] == "DRAM")
            self.assertEqual(row["role"], "thru")
            self.assertLess(float(row["h0_mV"]), 0)  # a 101 bit swings down
            self.assertGreater(float(row["base_mV"]), 400)
            q = next(r for r in table if r["net"] == "DQ0" and r["loc"] == "DRAM")
            self.assertEqual(q["h0_mV"], "")
            path = os.path.join(tmp, "sbr.html")
            sbr.write_html(curves, path, settings=st, project=self.p)
            with open(path, encoding="utf-8") as fh:
                page = fh.read()
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>',
                                    page, re.S).group(1).replace("<\\/", "</"))
        self.assertEqual(data["xlabel"], "Time (UI)")
        self.assertEqual(data["facets"], ["Role", "Side", "Net group", "Channel"])
        ki = [k["id"] for k in data["keys"]].index("DQ4@DRAM")
        s = next(s for s in data["series"] if s[0] == ki)
        y = np.frombuffer(base64.b64decode(s[3]), dtype="<i2") / data["yq"]
        c = by_port(curves)[("ch", "DQ4", "DRAM")]
        np.testing.assert_allclose(y, c.volt[::max(1, int(np.ceil(len(c.time) / 4000)))] * 1e3,
                                   atol=1.0 / data["yq"])
        x = np.frombuffer(base64.b64decode(data["xs"][s[2]]), dtype="<f4")
        self.assertAlmostEqual(float(x[0]), -sbr.PRE_UI, places=4)
        titles = [p["title"] for p in data["panes"]]
        self.assertEqual(titles[0], "Driven nets at their receivers (thru)")
        self.assertEqual(len(data["panes"][0]["items"]), 2)
        self.assertIn("101: DQ4", data["meta"])


class Spice(unittest.TestCase):
    """The PrimeSim deck: its netlist, run by a stand-in simulator, against the built-in engine."""

    @classmethod
    def setUpClass(cls):
        from chanxt.touchstone import write_touchstone

        cls.tmp = tempfile.TemporaryDirectory()
        net = resistive_net()
        snp = os.path.join(cls.tmp.name, "rn.s7p")
        write_touchstone(net, snp)
        p = cls.p = Project()
        add_model(p, net, "rn").path = snp
        p.scenarios = [resistive_scenario()]
        p.default_gbps = 8.0
        cls.a = Analysis(p, {"rn": net}).build()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def settings(self, sub, **kw):
        kw.setdefault("bits", {"A": "010", "B": "101"})
        kw.setdefault("work_dir", os.path.join(self.tmp.name, sub))
        return sbr.SbrSettings(scenario="W", swing=0.5, rise_ui=0.25, engine="spice", **kw)

    def simulate(self, st):
        from tests import spice_lite

        decks = sbr.write_decks(self.a, st, **QUIET)
        for d in decks:
            spice_lite.run_deck(d.path)
        return decks

    def test_bit_pwl(self):
        pts = sbr.bit_pwl(1, 0.5, 100e-12, 20e-12, 300e-12)
        np.testing.assert_allclose(pts, [(0, 0), (290e-12, 0), (310e-12, 0.5), (390e-12, 0.5),
                                         (410e-12, 0)], atol=1e-18)
        self.assertEqual([v for _, v in sbr.bit_pwl(-1, 0.5, 100e-12, 20e-12, 300e-12)],
                         [0.5, 0.5, 0.0, 0.0, 0.5])
        # an edge longer than the UI never reaches the full swing
        pts = sbr.bit_pwl(1, 1.0, 100e-12, 200e-12, 300e-12)
        self.assertAlmostEqual(max(v for _, v in pts), 0.5)
        self.assertAlmostEqual(pts[1][0], 200e-12)
        # as long as the UI: a triangle
        self.assertEqual(len(sbr.bit_pwl(1, 1.0, 100e-12, 100e-12, 300e-12)), 4)

    def test_deck(self):
        st = self.settings("deck", window_ui=16)
        decks = sbr.write_decks(self.a, st, **QUIET)
        self.assertEqual(len(decks), 1)
        d = decks[0]
        self.assertEqual(d.path, os.path.join(st.work_dir, "rn", "sbr", "sbr.sp"))
        text = d.text
        self.assertIn("S1 n1 n2 n3 n4 n5 n6 0 mname=chan", text)  # VSS shorted
        self.assertIn("rn.s7p'", text)
        self.assertIn("V1 src1 0 PWL(0 0 ", text)
        self.assertIn("Rd1 src1 n1 40", text)
        # B's own driver: Ron from the source, C from the pad (the VTF's R || C)
        self.assertIn("Rd2 src2 n3 34\nCd2 n3 0 4e-13", text)
        self.assertIn("Rq5 n5 0 40", text)  # C is quiet: its Ron to ground
        self.assertIn("Ro6 n6 0 60\nCo6 n6 0 5e-13", text)
        self.assertEqual(len(d.probes), 8)
        self.assertEqual(re.findall(r"^\.print tran (.*)$", text, re.M)[0].split(),
                         [f"v(sbr{k})" for k in range(1, 9)])
        # the inputs first: a probe on each driven net's source, before its Ron
        self.assertEqual([(p.net, p.role) for p in list(d.probes.values())[:2]],
                         [("A", "input"), ("B", "input")])
        self.assertIn("Esbr1 sbr1 0 src1 0 1", text)
        self.assertIn("Esbr2 sbr2 0 src2 0 1", text)
        self.assertAlmostEqual(d.stop - d.shift, 16 * 125e-12, delta=1e-15)
        back = sbr.deck_from_file(d.path)
        self.assertEqual(back.model, "rn")
        self.assertEqual(back.probes, d.probes)
        self.assertEqual(back.bits, "A=010 B=101")
        for k in ("shift", "stop", "step", "pre"):
            self.assertAlmostEqual(getattr(back, k), getattr(d, k), delta=1e-21, msg=k)
        self.assertEqual(sbr.load_deck_dir(st.work_dir), [d.path])
        # only the receivers
        d = sbr.write_decks(self.a, self.settings("deck2", show_in=False), **QUIET)[0]
        self.assertEqual({p.side for p in d.probes.values()}, {"OUT", "SRC"})
        d = sbr.write_decks(self.a, self.settings("deck3", show_in=False, show_src=False),
                            **QUIET)[0]
        self.assertEqual({p.side for p in d.probes.values()}, {"OUT"})

    def test_against_the_builtin_engine(self):
        st = self.settings("run")
        self.simulate(st)
        notes = []
        sp = by_port(sbr.read_dir(st.work_dir, st, log=notes.append))
        self.assertTrue(notes and "8 of 8" in notes[0], notes)
        bi = by_port(sbr.run(self.a, st, **QUIET))
        self.assertEqual(set(sp), set(bi))
        for k, c in sp.items():
            b = bi[k]
            self.assertEqual((c.role, c.side, c.sign, c.source, b.source),
                             (b.role, b.side, b.sign, "spice", "builtin"))
            # the operating point is the built-in's level before the bit
            self.assertAlmostEqual(c.base, b.base, delta=1e-6, msg=str(k))
            # the same time points (the built-in's step), the same waveform but for
            # the built-in's band limit at the sharp corners of the bit
            np.testing.assert_allclose(c.time, b.time[:len(c.time)], atol=1e-18)
            np.testing.assert_allclose(c.volt, b.volt[:len(c.volt)], atol=0.012 * st.swing,
                                       err_msg=str(k))
        self.assertGreater(abs(sp[("rn", "C", "DRAM")].peak()[0]), 0.02)  # real crosstalk
        # the simulator's own source is the built-in engine's input, point for point
        for net in ("A", "B"):
            np.testing.assert_allclose(sp[("rn", net, "src")].volt,
                                       bi[("rn", net, "src")].volt[:len(sp[("rn", net, "src")].volt)],
                                       atol=1e-8, err_msg=net)
        h0s, h0b = sp[("rn", "B", "DRAM")].main_cursor()[0], bi[("rn", "B", "DRAM")].main_cursor()[0]
        self.assertAlmostEqual(h0s, h0b, delta=0.003)
        # with the RX filter (applied to the listing) the band limit is gone: a close match
        st.rx_bw = 0.75
        sp = by_port(sbr.read_dir(st.work_dir, st, **QUIET))
        bi = by_port(sbr.run(self.a, st, **QUIET))
        for k in (("rn", "A", "DRAM"), ("rn", "B", "DRAM"), ("rn", "C", "DRAM")):
            n = len(sp[k].volt)
            np.testing.assert_allclose(sp[k].volt, bi[k].volt[:n], atol=2e-4, err_msg=str(k))
        # the driver pins are not filtered
        np.testing.assert_allclose(sp[("rn", "A", "SoC")].volt,
                                   by_port(sbr.read_dir(st.work_dir, self.settings("run"),
                                                        **QUIET))[("rn", "A", "SoC")].volt)

    def test_a_run_still_going_and_the_outputs(self):
        st = self.settings("part", window_ui=12)
        d = self.simulate(st)[0]
        pt0 = os.path.splitext(d.path)[0] + ".pt0"
        log = os.path.splitext(d.path)[0] + ".log"
        with open(pt0) as fh:
            rows = fh.read().splitlines()
        with open(pt0, "w") as fh:
            fh.write("\n".join(rows[:len(rows) // 2]) + "\n")
        os.remove(log)
        status = sbr.read_deck_status(d, st)
        self.assertEqual(len(status.curves), 8)
        self.assertFalse(status.done or status.complete or status.failed)
        with open(pt0, "w") as fh:
            fh.write("\n".join(rows) + "\n")
        status = sbr.read_deck_status(d, st)
        self.assertTrue(status.complete and status.done)
        # both engines in the outputs
        curves = status.curves + sbr.run(self.a, st, **QUIET)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "sbr.csv")
            sbr.write_csv(curves, path)
            with open(path, encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
            self.assertIn("rn|A@DRAM (thru)", rows[0])
            self.assertIn("rn (SPICE)|A@DRAM (thru)", rows[0])
            a, b = rows[0].index("rn|A@DRAM (thru)"), rows[0].index("rn (SPICE)|A@DRAM (thru)")
            mid = len(rows) // 3
            self.assertAlmostEqual(float(rows[mid][a]), float(rows[mid][b]), delta=6.0)
            path = os.path.join(tmp, "t.csv")
            sbr.write_summary_csv(curves, path)
            with open(path, encoding="utf-8-sig") as fh:
                table = list(csv.DictReader(fh))
            self.assertEqual(sorted({r["engine"] for r in table}), ["builtin", "spice"])
            path = os.path.join(tmp, "sbr.html")
            sbr.write_html(curves, path, settings=st, project=self.p)
            with open(path, encoding="utf-8") as fh:
                page = fh.read()
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>',
                                    page, re.S).group(1).replace("<\\/", "</"))
        self.assertEqual([m["alias"] for m in data["models"]], ["rn (SPICE)", "rn"])
        self.assertIn("SPICE", data["meta"])

    def test_settings_and_errors(self):
        st = self.settings("x", cpu=8, step_ps=2.5, timeout_min=30.0, command="sim {deck}")
        d = sbr.SbrSettings.from_dict(json.loads(json.dumps(st.to_dict())))
        self.assertEqual((d.engine, d.cpu, d.step_ps, d.timeout_min, d.command, d.work_dir),
                         ("spice", 8, 2.5, 30.0, "sim {deck}", st.work_dir))
        self.assertEqual(sbr.SbrSettings.from_dict({"engine": "hspice", "cpu": "x"}).engine,
                         "builtin")
        dk = sbr.write_decks(self.a, self.settings("step", step_ps=2.5, window_ui=4), **QUIET)[0]
        self.assertIn(".tran 2.5e-12 ", dk.text)
        with self.assertRaises(ValueError):
            sbr.write_decks(self.a, self.settings("", work_dir=""), **QUIET)
        with self.assertRaises(ValueError):
            sbr.write_decks(self.a, self.settings("y", show_in=False, show_out=False,
                                                  show_src=False), **QUIET)
        with self.assertRaises(ValueError):
            sbr.write_decks(self.a, self.settings("z", bits={"Q": "010"}), **QUIET)
        self.assertIsNone(sbr.deck_from_file(os.path.join(self.tmp.name, "none.sp")))


class Cli(unittest.TestCase):
    def test_sbr_options(self):
        import contextlib
        import io

        from chanxt import cli
        from chanxt.touchstone import read_touchstone

        src = os.path.join(fx.DATA, "lp5_revA.s41p")
        if not os.path.exists(src):
            fx.main()
        with tempfile.TemporaryDirectory() as tmp:
            p = Project()
            add_model(p, read_touchstone(src), "revA")
            p.models[0].path = src
            fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
            p.sbr = sbr.SbrSettings(scenario="READ", bits={"DQ1": "010"}, rise_ui=0.25).to_dict()
            path = os.path.join(tmp, "proj.json")
            p.save(path)
            out = {k: os.path.join(tmp, f"sbr.{k}") for k in ("html", "csv", "table")}
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([path, "--sbr", "DQ3=010; DQ4=101", "--sbr-scenario", "WRITE",
                                 "--sbr-html", out["html"], "--sbr-csv", out["csv"],
                                 "--sbr-table", out["table"]])
            self.assertEqual(code, 0, buf.getvalue())
            text = buf.getvalue()
            self.assertIn("revA DQ3@DRAM: h0", text)
            self.assertIn("revA DQ4@DRAM: h0 -", text)
            self.assertIn("edges 0-100 % 0.25 UI", text)  # the project's settings underneath
            for f in out.values():
                self.assertTrue(os.path.getsize(f) > 0, f)
            # patterns, and a breakdown
            bd = os.path.join(tmp, "bd.csv")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([path, "--sbr", "DQ3=010, DQ*=101", "--sbr-scenario", "WRITE",
                                 "--sbr-split", "DQ3", "--sbr-breakdown", bd])
            self.assertEqual(code, 0, buf.getvalue())
            text = buf.getvalue()
            self.assertIn("010: DQ3; 101: DQ0, DQ1, DQ2, DQ4", text)
            self.assertIn("breakdown revA DQ3@DRAM (thru) at", text)
            self.assertIn("own DQ3 010:", text)
            self.assertIn("aggressors :", text)
            with open(bd, encoding="utf-8-sig") as fh:
                parts = [r["driver"] for r in csv.DictReader(fh) if r["part"] == "aggressor"]
            self.assertEqual(len(parts), 2 * 7)  # DQ0-2, DQ4-7 at both ends
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([path, "--sbr-breakdown", bd]), 2)  # nothing split
                self.assertEqual(cli.main([path, "--sbr", "DQ3=011"]), 2)
                self.assertEqual(cli.main([path, "--sbr", "NOPE=010", "--sbr-scenario", "WRITE"]),
                                 2)

    def test_spice_decks_and_read(self):
        import contextlib
        import io

        from chanxt import cli
        from chanxt.touchstone import write_touchstone
        from tests import spice_lite

        with tempfile.TemporaryDirectory() as tmp:
            net = resistive_net()
            snp = os.path.join(tmp, "rn.s7p")
            write_touchstone(net, snp)
            p = Project()
            add_model(p, net, "rn").path = snp
            p.scenarios = [resistive_scenario()]
            p.default_gbps = 8.0
            path = os.path.join(tmp, "proj.json")
            p.save(path)
            run = os.path.join(tmp, "run")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([path, "--sbr", "A=010", "--sbr-decks", run])
            self.assertEqual(code, 0, buf.getvalue())
            self.assertIn("wrote 1 deck(s)", buf.getvalue())
            deck = os.path.join(run, "rn", "sbr", "sbr.sp")
            spice_lite.run_deck(deck)
            html = os.path.join(tmp, "spice.html")
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = cli.main([path, "--sbr-read", run, "--sbr-html", html])
            self.assertEqual(code, 0, buf.getvalue())
            self.assertIn("rn A@DRAM: h0", buf.getvalue())
            self.assertIn("7 of 7 waveform(s) (A=010)", buf.getvalue())
            self.assertTrue(os.path.getsize(html) > 1000)
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([path, "--sbr-read", os.path.join(tmp, "none")]), 2)


if __name__ == "__main__":
    unittest.main()
