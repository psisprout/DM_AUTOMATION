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
        self.assertEqual(sorted(k[1:] for k in cs), [("A", "DRAM"), ("B", "DRAM")])
        c = cs[("ln", "A", "DRAM")]
        self.assertAlmostEqual(c.time[-1], 10 * 125e-12, delta=5e-12)
        self.assertAlmostEqual(c.time[0], -sbr.PRE_UI * 125e-12, delta=5e-12)
        cs = self.run_bits(min_mv=0.5)
        self.assertEqual(sorted(k[1:] for k in cs), [("A", "DRAM"), ("A", "SoC")])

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

    def test_settings_round_trip_and_project(self):
        st = sbr.SbrSettings(scenario="WRITE", models=["ch"], bits={"DQ3": "010", "DQ4": "bad"},
                             gbps=6.4, rise_ui=0.3, swing=0.5, rx_bw=0.75, show_in=False,
                             window_ui=30, x_unit="ui", min_mv=1.0)
        d = sbr.SbrSettings.from_dict(json.loads(json.dumps(st.to_dict())))
        self.assertEqual(d.bits, {"DQ3": "010"})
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
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([path, "--sbr", "DQ3=011"]), 2)
                self.assertEqual(cli.main([path, "--sbr", "NOPE=010", "--sbr-scenario", "WRITE"]),
                                 2)


if __name__ == "__main__":
    unittest.main()
