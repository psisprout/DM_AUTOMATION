"""Eye correlation: the statistics, the weighting, the eye table and the whole flow."""

from __future__ import annotations

import csv
import json
import math
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import cli  # noqa: E402
from chanxt import correlate as C  # noqa: E402
from chanxt.analysis import Analysis, Key  # noqa: E402
from chanxt.project import Project, TermRule  # noqa: E402
from chanxt.workflow import add_model  # noqa: E402
from tests import make_fixtures as fx  # noqa: E402

BYTE = ["DQ0", "DQ1", "DQ2", "DQ3", "DQ4", "DQ5", "DQ6", "DQ7", "DMI0"]


def fixture_project(vtf: bool = True):
    """revA / revB of the LP5-like channel, WRITE / READ, VTF on with Ron / ODT || C."""
    a, _ = fx.channel(1.0)
    b, _ = fx.channel(0.6)
    p = Project()
    add_model(p, a, "revA")
    add_model(p, b, "revB")
    fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
    for s in p.scenarios:
        s.vtf = vtf
        s.vtf_tx = TermRule(type="rc_parallel", r=40.0, c=0.8e-12)
        s.vtf_rx = TermRule(type="rc_parallel", r=60.0, c=0.6e-12)
    nets = {"revA": a, "revB": b}
    return p, nets, Analysis(p, nets).build()


class Statistics(unittest.TestCase):
    def test_pearson_spearman_and_ties(self):
        x = np.arange(10.0)
        self.assertAlmostEqual(C.pearson(x, 3 * x - 2), 1.0)
        self.assertAlmostEqual(C.pearson(x, -x), -1.0)
        self.assertTrue(math.isnan(C.pearson([1, 2], [3, 4])))
        self.assertTrue(math.isnan(C.pearson([1, 1, 1], [1, 2, 3])))
        np.testing.assert_allclose(C.ranks([10, 20, 20, 30]), [1, 2.5, 2.5, 4])
        # monotonic but not linear: rho = 1, r < 1
        self.assertAlmostEqual(C.spearman(x, np.exp(x)), 1.0)
        self.assertLess(C.pearson(x, np.exp(x)), 0.9)

    def test_fisher_interval(self):
        lo, hi = C.fisher_ci(0.5, 18)
        self.assertAlmostEqual(lo, 0.043, places=2)
        self.assertAlmostEqual(hi, 0.787, places=2)
        lo2, hi2 = C.fisher_ci(0.5, 200)
        self.assertLess(hi2 - lo2, hi - lo)
        self.assertTrue(math.isnan(C.fisher_ci(0.5, 3)[0]))

    def test_within_groups_removes_what_a_group_shares(self):
        rng = np.random.default_rng(0)
        x = rng.normal(size=30)
        groups = ["a"] * 10 + ["b"] * 10 + ["c"] * 10
        offset = {"a": 0.0, "b": -50.0, "c": 50.0}
        # each group's own level swamps the trend across all points ...
        y = 2 * x + np.array([offset[g] for g in groups])
        xg = x + np.array([{"a": 0.0, "b": 3.0, "c": -3.0}[g] for g in groups])
        self.assertLess(C.pearson(xg, y), 0)
        # ... inside the groups the trend is exact
        r, n, g = C.within_groups(xg, y, groups)
        self.assertAlmostEqual(r, 1.0)
        self.assertEqual((n, g), (30, 3))
        # groups of one and unnamed points do not count
        r, n, g = C.within_groups([1, 2, 3, 4], [1, 2, 3, 4], ["a", "a", "b", ""])
        self.assertEqual((n, g), (2, 1))

    def test_multi_fit(self):
        rng = np.random.default_rng(1)
        x = rng.normal(size=(20, 3))
        y = 3 + 2 * x[:, 0] - x[:, 1] + 0.5 * x[:, 2]
        out, fitted = C.multi_fit(x, y, ["a", "b", "c"])
        self.assertAlmostEqual(out["intercept"], 3)
        for name, want in zip("abc", (2, -1, 0.5)):
            self.assertAlmostEqual(out["coef"][name], want)
            self.assertLess(out["vif"][name], 2.0)
        self.assertAlmostEqual(out["r2"], 1.0)
        self.assertAlmostEqual(out["q2"], 1.0)
        np.testing.assert_allclose(fitted, y)
        # beta: coefficient times spread of the metric over spread of the target
        self.assertAlmostEqual(out["beta"]["a"], 2 * np.std(x[:, 0]) / np.std(y))
        # with noise, leave-one-out is below the in-sample R^2
        out, _ = C.multi_fit(x, y + rng.normal(scale=1.0, size=20), ["a", "b", "c"])
        self.assertLess(out["q2"], out["r2"])
        # two columns that move together inflate their VIF
        xc = x.copy()
        xc[:, 1] = xc[:, 0] + 1e-3 * rng.normal(size=20)
        out, _ = C.multi_fit(xc, y, ["a", "b", "c"])
        self.assertGreater(out["vif"]["a"], 100)
        # a constant column is left out, and too few points give no fit
        xk = x.copy()
        xk[:, 2] = 7.0
        out, _ = C.multi_fit(xk, y, ["a", "b", "c"])
        self.assertEqual(out["terms"], ["a", "b"])
        self.assertIn("constant", out["note"])
        out, fitted = C.multi_fit(x[:4], y[:4], ["a", "b", "c"])
        self.assertIsNone(fitted)
        self.assertIn("at least 5", out["note"])


class Weighting(unittest.TestCase):
    def test_weight_shape(self):
        fb = 8e9
        w = C.weight([0.0, fb / 2, fb, 2 * fb], fb)
        self.assertAlmostEqual(w[0], 1.0)
        self.assertAlmostEqual(w[1], (2 / math.pi) ** 2)
        self.assertAlmostEqual(w[2], 0.0)
        self.assertAlmostEqual(w[3], 0.0)
        # filters only take away
        wf = C.weight([fb / 2], fb, ft=10e9, fr=6e9)
        self.assertLess(wf[0], w[1])
        # without filters the whole weight is fb / 2
        self.assertAlmostEqual(C.weight_total(fb) / (fb / 2), 1.0, places=3)
        # a linear ramp of r UI: (2/fb) ∫ sinc²(f/fb) sinc²(r f/fb) df = 1 - r/3 exactly
        for r in (0.1, 0.2, 0.5):
            self.assertAlmostEqual(2 / fb * C.weight_total(fb, tr=r / fb), 1 - r / 3, places=5)
        np.testing.assert_allclose(C.weight([0.0, fb / 2, 5 * fb], fb, tr=0.2 / fb),
                                   [1.0, np.sinc(0.5) ** 2 * np.sinc(0.1) ** 2, 0.0], atol=1e-15)

    def test_bin_widths_and_average(self):
        f = np.array([10e6, 20e6, 40e6, 80e6])
        d = C.bin_widths(f)
        self.assertAlmostEqual(d.sum(), f[-1])  # DC to the top
        self.assertAlmostEqual(d[0], 15e6)
        # a flat curve stays itself whatever the weight
        self.assertAlmostEqual(C.weighted_db(f, np.full(4, 0.01), np.array([1, 0.2, 3, 0.1])), -20.0)

    def test_rise_time_definitions(self):
        st = C.EyeSettings(rise_ps=30, rise_def="20-80")
        self.assertAlmostEqual(st.rise_2080_s(), 30e-12)
        st.rise_def = "10-90"
        self.assertAlmostEqual(st.rise_2080_s() / 30e-12, 0.65672, places=5)
        st = C.EyeSettings(rise_ps=50.0, rise_def="0-100")
        self.assertAlmostEqual(st.rise_2080_s(), 30e-12)
        # in UI: a fraction of each net's own unit interval
        st = C.EyeSettings(rise_ui=0.2, rise_unit="UI", rise_def="0-100", rise_ps=99.0)
        self.assertAlmostEqual(st.rise_s(7.0), 0.2 / 7e9)
        self.assertAlmostEqual(st.rise_2080_s(7.0), 0.6 * 0.2 / 7e9)
        self.assertAlmostEqual(st.rise_2080_s(3.5), 2 * st.rise_2080_s(7.0))
        self.assertEqual(st.rise_2080_s(0.0), 0.0)
        self.assertEqual(st.describe_edge(), "0.2 UI (0-100 %) of each net's own rate")
        # a 0-100 % edge is weighted as the ramp itself, not through its 20-80 % time
        self.assertEqual(st.edge_def, "0-100")
        self.assertAlmostEqual(st.edge_s(7.0), 0.2 / 7e9)
        self.assertEqual(st.tx_filter(7.0), (0.0, st.edge_s(7.0)))
        self.assertIn("sinc²(f·t_r)", st.describe_weight([7.0, 3.5]))
        self.assertIn("7 Gb/s 28.57 ps", st.describe_weight([7.0, 3.5]))
        self.assertIn("3.5 Gb/s 57.14 ps", st.describe_weight([7.0, 3.5]))
        self.assertEqual(st.tx_filter(0.0), (0.0, 0.0))
        # 20-80 % (and 10-90 %) keep IEEE 802.3's corner
        st = C.EyeSettings(rise_ps=30, rise_def="20-80")
        self.assertEqual(st.edge_def, "20-80")
        self.assertEqual(st.tx_filter(), (C.FT_FACTOR / 30e-12, 0.0))
        st.rise_def = "10-90"
        self.assertAlmostEqual(st.tx_filter()[0], C.FT_FACTOR / (30e-12 * C.G2080_PER_1090))
        self.assertIn("f_t = 0.2365", st.describe_weight())
        self.assertFalse(C.EyeSettings(rise_ui=0.2).has_rise())  # unit ps, 0 ps
        self.assertEqual(C.EyeSettings(rise_ps=30.0).describe_edge(), "30 ps (20-80 %)")
        # older projects (no unit) and nonsense
        self.assertEqual(C.EyeSettings.from_dict({"rise_ps": 17.1}).rise_unit, "ps")
        self.assertEqual(C.EyeSettings.from_dict({"rise_unit": "ns"}).rise_unit, "ps")
        self.assertEqual(C.EyeSettings.from_dict({"basis": "nope", "rise_def": "5-95"}).basis, "vtf")


class EyeTable(unittest.TestCase):
    def test_loose_headers_units_and_separators(self):
        text = ("﻿# eye from the SPICE run\n"
                "Bit;Scenario;Eye Width (ps);EH [mV];Byte\n"
                "DQ0;WRITE;45.2ps;61;B0\n"
                "DQ1;WRITE;;58\n"
                "DQ2;WRITE;n/a;\n"
                ";WRITE;40;50\n")
        rows = C.parse_eye_csv(text)
        self.assertEqual([r.net for r in rows], ["DQ0", "DQ1"])
        self.assertEqual(rows[0].values, {"eye_ps": 45.2, "eye_mv": 61.0})
        self.assertEqual(rows[0].byte, "B0")
        self.assertEqual(rows[1].values, {"eye_mv": 58.0})
        self.assertEqual(rows[0].line, 2)

    def test_tabs_and_errors(self):
        rows = C.parse_eye_csv("net\teye_ps\nDQ3\t50\n")
        self.assertEqual(rows[0].values["eye_ps"], 50.0)
        with self.assertRaisesRegex(ValueError, "no net column"):
            C.parse_eye_csv("x,eye_ps\nDQ0,1\n")
        with self.assertRaisesRegex(ValueError, "no eye column"):
            C.parse_eye_csv("net,margin\nDQ0,1\n")
        with self.assertRaisesRegex(ValueError, "no row"):
            C.parse_eye_csv("net,eye_ps\nDQ0,\n")

    def test_korean_excel_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "eye.csv")
            with open(path, "w", encoding="cp949") as fh:
                fh.write("net,eye_ps,비고\nDQ0,47,워스트\n")
            self.assertEqual(C.read_eye_csv(path)[0].values["eye_ps"], 47.0)

    def test_guess_bytes(self):
        got = C.guess_bytes(["DQ0", "DQ7", "DQ8", "DQ15", "DMI1", "RDQS0_t", "CA0", "LP5X_DQ3_A",
                             "CK_t"])
        self.assertEqual(got["DQ0"], "0")
        self.assertEqual(got["DQ7"], "0")
        self.assertEqual(got["DQ8"], "1")
        self.assertEqual(got["DQ15"], "1")
        self.assertEqual(got["DMI1"], "1")
        self.assertEqual(got["RDQS0_t"], "0")
        self.assertEqual(got["LP5X_DQ3_A"], "A0")
        self.assertEqual(got["CA0"], "")
        self.assertEqual(got["CK_t"], "")


class Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.p, cls.nets, cls.a = fixture_project()
        cls.st = C.EyeSettings(basis="vtf", rise_ps=30.0, rx_bw=0.75)

    def rows(self, func, scenarios=("WRITE", "READ"), models=("revA", "revB")):
        """Eye rows whose value is ``func(bit)`` of the bit's own metrics."""
        probe = C.correlate(self.a, [C.EyeRow(0, n, s, m, values={"eye_ps": 0.0})
                                     for m in models for s in scenarios for n in BYTE], self.st)
        return [C.EyeRow(i + 2, b.net, b.scenario, b.model, values={"eye_ps": func(b)})
                for i, b in enumerate(probe.bits)]

    def test_metrics_are_the_analysis_curves(self):
        res = C.correlate(self.a, [C.EyeRow(2, "DQ3", "WRITE", "revA", values={"eye_ps": 50})], self.st)
        self.assertEqual(res.messages, [])
        b = res.bits[0]
        self.assertEqual((b.tx, b.rx, b.byte), ("SoC", "DRAM", "0"))
        nyq = self.p.nyquist_hz("DQ3")
        il = Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")
        rl = Key("WRITE", "VTF_RL", "SoC", "DQ3")
        ps = Key("WRITE", "PS_VTF", "DRAM", "DQ3")
        self.assertAlmostEqual(b.nyq["IL"], self.a.value_at("revA", il, nyq))
        self.assertAlmostEqual(b.nyq["RL"], self.a.value_at("revA", rl, nyq))
        self.assertAlmostEqual(b.nyq["PSXT"], self.a.value_at("revA", ps, nyq))
        # weighted reading, worked out here independently (rectangle rule on the bins)
        f = self.a.models["revA"].freq
        fb = 8e9
        ft = 0.2365 / 30e-12
        w = np.sinc(f / fb) ** 2 / (1 + (f / ft) ** 4) / (1 + (f / (0.75 * fb)) ** 8)
        df = np.diff(np.concatenate(([0.0], (f[1:] + f[:-1]) / 2, [f[-1]])))
        p = 10 ** (self.a.curve("revA", il) / 10)
        self.assertAlmostEqual(b.wtd["IL"], 10 * np.log10(np.sum(w * p * df) / np.sum(w * df)),
                               places=3)
        # PSXT @wtd is the ICN: (2 / fb) sum W |PSXT|^2 df - every aggressor at the same rate here
        p = 10 ** (self.a.curve("revA", ps) / 10)
        self.assertAlmostEqual(b.wtd["PSXT"], 10 * np.log10(2 / fb * np.sum(w * p * df)), places=3)
        self.assertGreater(b.coverage, 0.99)
        # the aggressors: every other net the scenario drives, their parts adding up
        driven = sorted(self.a.models["revA"].roles["WRITE"])  # CA / CS / CK / WCK too
        self.assertIn("CA0", driven)
        self.assertEqual(sorted(x.aggr for x in b.xt), [n for n in driven if n != "DQ3"])
        self.assertAlmostEqual(sum(x.share_icn for x in b.xt), 1.0)
        self.assertAlmostEqual(sum(x.share_nyq for x in b.xt), 1.0)
        self.assertEqual(b.xt, sorted(b.xt, key=lambda x: -x.share_icn))
        self.assertAlmostEqual(10 * math.log10(sum(10 ** (x.icn_db / 10) for x in b.xt)),
                               b.wtd["PSXT"])
        xt4 = Key("WRITE", "XT_VTF", "DRAM", "DQ3", "DQ4", "SoC")
        part = [x for x in b.xt if x.aggr == "DQ4"][0]
        self.assertAlmostEqual(part.nyq_db, self.a.value_at("revA", xt4, nyq))
        self.assertEqual(part.xtype, "FEXT")

    def test_s_parameter_basis(self):
        st = C.EyeSettings(basis="s")
        res = C.correlate(self.a, [C.EyeRow(2, "DQ3", "READ", "revB", values={"eye_ps": 50})], st)
        b = res.bits[0]
        self.assertEqual((b.tx, b.rx), ("DRAM", "SoC"))
        key = Key("READ", "IL", "SoC", "DQ3", "", "DRAM")
        self.assertAlmostEqual(b.nyq["IL"], self.a.value_at("revB", key, self.p.nyquist_hz("DQ3")))
        self.assertEqual(C.metric_label("s", "PSXT"), "PSXT@RX")
        self.assertEqual(C.metric_label("vtf", "RL"), "VTF-RL@TX")

    def test_a_linear_eye_is_found(self):
        rng = np.random.default_rng(5)
        rows = self.rows(lambda b: 40 + 6 * b.wtd["IL"] - 1.2 * b.wtd["PSXT"] + 0.4 * b.wtd["RL"])
        res = C.correlate(self.a, rows, self.st)
        self.assertEqual(len(res.bits), 36)
        self.assertEqual(res.scenarios(), ["WRITE", "READ"])
        for scen in ("WRITE", "READ"):
            fit = res.fit(scen, "eye_ps", "wtd")
            self.assertAlmostEqual(fit.r2, 1.0, places=6)
            self.assertAlmostEqual(fit.coef["IL"], 6.0, places=3)
            self.assertAlmostEqual(fit.coef["PSXT"], -1.2, places=3)
            self.assertAlmostEqual(fit.coef["RL"], 0.4, places=3)
            for b in res.bits:
                if b.scenario == scen:
                    self.assertAlmostEqual(b.pred["wtd|eye_ps"], b.eye["eye_ps"], places=4)
            # bytes are per model: revA's byte 0 and revB's byte 0
            s = res.stat(scen, "eye_ps", "wtd", "PSXT")
            self.assertEqual((s.n, s.bytes), (18, 2))
        # one metric alone
        rows = self.rows(lambda b: 100 - 2.0 * b.nyq["PSXT"] + rng.normal(scale=1e-3))
        res = C.correlate(self.a, rows, self.st)
        s = res.stat("WRITE", "eye_ps", "nyq", "PSXT")
        self.assertLess(s.r, -0.999)
        self.assertAlmostEqual(s.slope, -2.0, places=2)
        self.assertLessEqual(s.r_lo, s.r)
        self.assertGreaterEqual(s.r_hi, s.r)
        best = res.best("WRITE", "eye_ps")
        self.assertGreater(abs(best.r), 0.999)
        rk = res.ranking("WRITE", "eye_ps")
        self.assertEqual(rk.top, "nyq|PSXT")
        self.assertEqual(rk.mech_top, "crosstalk")
        self.assertTrue(any("the eye follows VTF-PSXT@RX @Nyq" in line
                            for line in C.summary_lines(res)))

    def test_rows_that_do_not_match_are_reported(self):
        rows = [
            C.EyeRow(2, "dq3_dram", "write", "REVA", values={"eye_ps": 50}),  # spelled loosely
            C.EyeRow(3, "DQ4", "", "revA", values={"eye_ps": 50}),  # no scenario, two in project
            C.EyeRow(4, "DQ5", "WRITE", "", values={"eye_ps": 50}),  # no model, two analysed
            C.EyeRow(5, "DQ6", "IDLE", "revA", values={"eye_ps": 50}),
            C.EyeRow(6, "XX9", "WRITE", "revA", values={"eye_ps": 50}),
            C.EyeRow(7, "DQ3", "WRITE", "revA", values={"eye_ps": 51}),  # repeats line 2
        ]
        res = C.correlate(self.a, rows, self.st)
        self.assertEqual([(b.net, b.eye["eye_ps"]) for b in res.bits], [("DQ3", 51)])
        text = "\n".join(res.messages)
        for what in ("several scenarios", "pick the model", "not in the project",
                     "not driven in WRITE", "repeats line 2"):
            self.assertIn(what, text)
        # the model for rows without one
        st = C.EyeSettings(model="revB")
        res = C.correlate(self.a, [C.EyeRow(2, "DQ5", "WRITE", "", values={"eye_ps": 50})], st)
        self.assertEqual(res.bits[0].model, "revB")

    def test_several_models_together(self):
        # a SPICE file names the models its own way: "lp5_revA_x16", "B" ...
        self.assertEqual(C.match_model("lp5_revA_x16", ["revA", "revB"]), ("revA", []))
        self.assertEqual(C.match_model("REV-B", ["lp5_revA", "lp5_revB"]), ("lp5_revB", []))
        self.assertEqual(C.match_model("rev", ["revA", "revB"]), (None, ["revA", "revB"]))
        self.assertEqual(C.match_model("revC", ["revA", "revB"]), (None, []))
        rows = [C.EyeRow(r.line, r.net, r.scenario, f"lp5_{r.model}_x16", values=r.values)
                for r in self.rows(lambda b: 50 + b.nyq["IL"])]
        rows.append(C.EyeRow(99, "DQ3", "WRITE", "rev", values={"eye_ps": 50}))
        rows.append(C.EyeRow(100, "DQ3", "WRITE", "revC", values={"eye_ps": 50}))
        res = C.correlate(self.a, rows, self.st)
        self.assertEqual(C.bits_per_model(res), [("revA", 18), ("revB", 18)])
        self.assertEqual(C.matched_line(res, len(rows)),
                         "36 bit(s) matched of 38 row(s) - 2 models analysed together: "
                         "revA 18, revB 18.")
        text = "\n".join(res.messages)
        self.assertIn("fits several models (revA, revB)", text)
        self.assertIn("not analysed (analysed: revA, revB)", text)
        # one correlation over both models' bits
        self.assertEqual(res.stat("WRITE", "eye_ps", "nyq", "IL").n, 18)
        res = C.correlate(self.a, self.rows(lambda b: 50, models=("revA",)), self.st)
        self.assertEqual(C.matched_line(res, 18), "18 bit(s) matched of 18 row(s) - model revA.")

    def test_vtf_off_and_coverage_notes(self):
        p, nets, a = fixture_project(vtf=False)
        res = C.correlate(a, [C.EyeRow(2, "DQ3", "WRITE", "revA", values={"eye_ps": 50})],
                          C.EyeSettings())
        self.assertFalse(res.bits)
        self.assertIn("VTF is off", "\n".join(res.messages))
        # a bit rate far above the file's 20 GHz: most of the weight is outside
        p, nets, a = fixture_project()
        p.default_gbps = 60.0
        res = C.correlate(a, [C.EyeRow(2, "DQ3", "WRITE", "revA", values={"eye_ps": 50})],
                          C.EyeSettings(rise_ps=0))
        self.assertIn("past the file's top frequency", "\n".join(res.messages))
        self.assertIn("no transmitter filter", "\n".join(res.messages))

    def test_outputs(self):
        rows = self.rows(lambda b: 40 + 6 * b.wtd["IL"] - 1.2 * b.wtd["PSXT"])
        for r in rows:
            r.values["eye_mv"] = 80 + r.values["eye_ps"] / 2
        res = C.correlate(self.a, rows, self.st)
        with tempfile.TemporaryDirectory() as tmp:
            bits, xt, stats = C.write_csv(res, os.path.join(tmp, "eye.csv"))
            self.assertEqual(stats, os.path.join(tmp, "eye_stats.csv"))
            self.assertEqual(xt, os.path.join(tmp, "eye_xt.csv"))
            with open(bits, encoding="utf-8-sig") as fh:
                table = list(csv.reader(fh))
            self.assertEqual(len(table), 37)
            for col in ("eye_ps", "eye_mv", "VTF-IL@RX nyq dB", "VTF-RL@TX wtd dB",
                        "VTF-PSXT@RX wtd dB", "top aggressor (ICN share)", "fit eye_ps (wtd)",
                        "residual eye_mv (nyq)"):
                self.assertIn(col, table[0])
            self.assertFalse([c for c in table[0] if "pr" in c.split() or "RL@RX" in c])
            with open(xt, encoding="utf-8-sig") as fh:
                parts = list(csv.DictReader(fh))
            self.assertEqual(len(parts), sum(len(b.xt) for b in res.bits))
            self.assertEqual(len(parts), 36 * 18)  # every bit, the 18 other nets driven
            one = [r for r in parts if (r["model"], r["scenario"], r["victim"]) ==
                   ("revA", "WRITE", "DQ3")]
            self.assertAlmostEqual(float(one[-1]["cumulative_icn_pct"]), 100.0, places=1)
            self.assertEqual([int(r["rank"]) for r in one], list(range(1, 19)))
            with open(stats, encoding="utf-8-sig") as fh:
                st = list(csv.DictReader(fh))
            kinds = {r["kind"] for r in st}
            self.assertEqual(kinds, {"verdict", "mechanism", "single", "fit", "metric_vs_metric"})
            single = [r for r in st if r["kind"] == "single"]
            self.assertEqual(len(single), 2 * 2 * 2 * 3)  # scenario x target x reading x metric
            self.assertEqual(len([r for r in st if r["kind"] == "verdict"]), 2 * 2)
            ranks = sorted(int(r["rank"]) for r in single
                           if (r["scenario"], r["target"]) == ("WRITE", "eye_ps"))
            self.assertEqual(ranks, list(range(1, 7)))
            dr2 = [r for r in st if r["kind"] == "fit" and r["dr2_unique"] != ""]
            self.assertEqual(len(dr2), 2 * 2 * 2 * 3)
            html = C.write_html(res, os.path.join(tmp, "eye.html"), "Eye test", meta=["Models: x"])
            with open(html, encoding="utf-8") as fh:
                page = fh.read()
            self.assertIn("<title>Eye test</title>", page)
            self.assertIn("Plotly", page)
            blob = page.split('<script type="application/json" id="data">', 1)[1].split("</script>", 1)[0]
            data = json.loads(blob)
            self.assertEqual(len(data["bits"]), 36)
            self.assertEqual(set(data["targets"]), {"eye_ps", "eye_mv"})
            self.assertEqual(len(data["rankings"]), 4)
            self.assertTrue(data["rankings"][0]["text"])
            self.assertEqual(data["metrics"], ["IL", "RL", "PSXT"])
            self.assertEqual(len(data["bits"][0]["xt"]), 18)
            self.assertIn("Who makes the crosstalk", page)
            self.assertIn('id="pickq"', page)  # highlight bits by name
            self.assertIn('id="clickmode"', page)  # pin the values of a point
            self.assertIn("Models: x", data["meta"])
            self.assertNotIn("NaN", blob)

    def test_edge_in_ui_follows_each_nets_rate(self):
        p, _, a = fixture_project()
        p.net_gbps["DQ0"] = 4.0  # DQ0 at half the rate
        st = C.EyeSettings(basis="vtf", rise_ui=0.2, rise_unit="UI", rise_def="0-100", rx_bw=0.75)
        rows = [C.EyeRow(2, "DQ0", "WRITE", "revA", values={"eye_ps": 50}),
                C.EyeRow(3, "DQ1", "WRITE", "revA", values={"eye_ps": 50})]
        res = C.correlate(a, rows, st)
        dq0, dq1 = res.bits
        # 0.2 UI as entered: the ramp of each net's own UI
        self.assertAlmostEqual(dq0.edge_ps, 0.2 / 4e9 * 1e12)  # 50 ps
        self.assertAlmostEqual(dq1.edge_ps, 0.2 / 8e9 * 1e12)  # 25 ps
        # the weighting uses each net's own edge: sinc²(f/fb) sinc²(0.2 f/fb), the receiver
        f = a.models["revA"].freq
        il = C.metric_keys("vtf", "WRITE", "DQ0", dq0.tx, dq0.rx)["IL"]
        w = np.sinc(f / 4e9) ** 2 * np.sinc(0.2 * f / 4e9) ** 2 / (1 + (f / (0.75 * 4e9)) ** 8)
        np.testing.assert_allclose(C.weight(f, 4e9, fr=0.75 * 4e9, tr=50e-12), w, rtol=1e-12)
        self.assertAlmostEqual(dq0.wtd["IL"], C.weighted_db(f, a.power("revA", il), w))
        # an aggressor at another rate: its own data spectrum and edge, the victim's receiver
        x = [x for x in dq1.xt if x.aggr == "DQ0"][0]
        self.assertEqual(x.gbps, 4.0)
        self.assertEqual((x.ft, x.tr), (0.0, 50e-12))
        k = Key("WRITE", "XT_VTF", dq1.rx, "DQ1", "DQ0", dq1.tx)
        want = C.icn_power(f, a.power("revA", k), 4e9, 0.0, 0.75 * 8e9, 50e-12)
        self.assertAlmostEqual(x.icn_db, 10 * math.log10(want))
        same = C.icn_power(f, a.power("revA", k), 8e9, 0.0, 0.75 * 8e9, 25e-12)
        self.assertNotAlmostEqual(x.icn_db, 10 * math.log10(same), places=2)
        # the same 0.2 UI in ps would be one edge for both
        st_ps = C.EyeSettings(basis="vtf", rise_ps=25.0, rise_def="0-100")
        res = C.correlate(a, rows, st_ps)
        self.assertEqual({round(b.edge_ps, 9) for b in res.bits}, {25.0})
        header, table = C.bit_table(res)
        self.assertEqual(table[0][header.index("driver_edge_0-100_ps")], 25.0)
        # given as 20-80 %, the IEEE corner and its column
        res = C.correlate(a, rows, C.EyeSettings(basis="vtf", rise_ps=15.0, rise_def="20-80"))
        self.assertEqual(res.bits[1].xt[0].tr, 0.0)
        self.assertAlmostEqual(res.bits[1].xt[0].ft, C.FT_FACTOR / 15e-12)
        header, table = C.bit_table(res)
        self.assertEqual(table[0][header.index("driver_edge_20-80_ps")], 15.0)

    def test_values_without_eye_data(self):
        st = C.EyeSettings(basis="vtf", rise_ps=30.0, victims="DQ1*, DM*")
        res = C.extract_values(self.a, st)
        self.assertEqual(len(res.bits), 2 * 2 * 2)  # model x scenario x (DQ1, DMI0)
        self.assertEqual({b.net for b in res.bits}, {"DQ1", "DMI0"})
        # the filter narrows the victims, not the aggressors: CA / CS / CK / WCK stay
        b = res.bits[0]
        self.assertEqual(len(b.xt), 18)
        self.assertTrue({"DQ0", "CA0", "CS0", "CK_t", "WCK0_t"} <= {x.aggr for x in b.xt})
        self.assertFalse(res.stats)
        with tempfile.TemporaryDirectory() as tmp:
            written = C.write_csv(res, os.path.join(tmp, "v.csv"))
            self.assertEqual(written, (os.path.join(tmp, "v.csv"), os.path.join(tmp, "v_xt.csv")))
            # the report works with no eye data: the crosstalk section and the bits only
            data = C.report_data(res)
            self.assertEqual(data["targets"], {})
            self.assertEqual(data["rankings"], [])
            with open(C.write_html(res, os.path.join(tmp, "v.html")), encoding="utf-8") as fh:
                self.assertIn("Who makes the crosstalk", fh.read())
        # the aggressor curves of the report: the analysis' XT curves on a thinned grid
        f = self.a.models[b.model].freq
        grid = res.freqs[b.model]
        self.assertLessEqual(len(grid), C.SPEC_PTS)
        self.assertEqual((grid[0], grid[-1]), (f[0], f[-1]))
        idx = np.searchsorted(f, grid)
        for x in b.xt:
            key = next(k for k in self.a.slot(b.model, b.scenario, "XT_VTF", b.rx, b.net)
                       if k.aggr == x.aggr)
            np.testing.assert_allclose(x.curve, self.a.curve(b.model, key)[idx], atol=1e-6)
        data = C.report_data(res)
        one = data["bits"][0]
        self.assertEqual(len(one["sx"]), len(one["xt"]))
        self.assertEqual(len(one["sx"][0]), len(data["freq"][b.model]))
        # the same values as with eye data
        eye = C.correlate(self.a, [C.EyeRow(2, b.net, b.scenario, b.model, values={"eye_ps": 1})],
                          st)
        self.assertEqual(eye.bits[0].wtd, b.wtd)
        # rows outside the filter are skipped, and said so
        res = C.correlate(self.a, [C.EyeRow(2, "DQ3", "WRITE", "revA", values={"eye_ps": 1})], st)
        self.assertFalse(res.bits)
        self.assertIn("outside the victim filter", "\n".join(res.messages))
        self.assertIn("matches the filter",
                      "\n".join(C.extract_values(self.a, C.EyeSettings(victims="NOPE*")).messages))

    def test_ranking_names_the_mechanism(self):
        rng = np.random.default_rng(3)
        # the eye made of the ICN alone
        rows = self.rows(lambda b: 60 - 2.5 * b.wtd["PSXT"] + rng.normal(scale=0.05))
        res = C.correlate(self.a, rows, self.st)
        for scen in ("WRITE", "READ"):
            rk = res.ranking(scen, "eye_ps")
            self.assertEqual(rk.n, 18)
            self.assertEqual(rk.top, "wtd|PSXT")
            self.assertEqual(len(rk.order), 6)
            self.assertEqual((rk.mech_top, rk.mech_verdict), ("crosstalk", "clear"))
            self.assertIn(rk.verdict, ("clear", "lead"))
            self.assertLess(rk.p_chance, 0.01)
            self.assertAlmostEqual(sum(rk.win.values()), 1.0)
            self.assertAlmostEqual(sum(rk.mech_win.values()), 1.0)
            self.assertEqual(res.stat_by_id(scen, "eye_ps", "wtd|PSXT").win, rk.win["wtd|PSXT"])
            f = res.fit(scen, "eye_ps", "wtd")
            self.assertEqual(max(f.dr2, key=f.dr2.get), "PSXT")
        text = "\n".join(C.verdict_lines(res))
        self.assertIn("VTF-PSXT@RX @wtd", text)
        self.assertIn("-> crosstalk (clear)", text)

    def test_ranking_says_when_nothing_follows(self):
        rng = np.random.default_rng(1)
        rows = self.rows(lambda b: 50 + rng.normal())
        res = C.correlate(self.a, rows, self.st)
        self.assertEqual({rk.verdict for rk in res.rankings}, {"none"})
        for rk in res.rankings:
            s = res.stat_by_id(rk.scenario, rk.target, rk.top)
            self.assertTrue(s.r_lo <= 0 <= s.r_hi or rk.p_chance > C.P_CHANCE or s.score <= 0)
            self.assertIn("no reading follows", C.ranking_lines(res, rk)[0])

    def test_ranking_sees_a_model_offset(self):
        """revB's eye 5 ps wider, nothing else: every reading that differs between the models
        follows it, so the verdict names no mechanism."""
        rng = np.random.default_rng(1)
        rows = self.rows(lambda b: 55 + (5 if b.model == "revB" else 0) + rng.normal(scale=1.0))
        res = C.correlate(self.a, rows, self.st)
        for rk in res.rankings:
            top = res.stat_by_id(rk.scenario, rk.target, rk.top)
            self.assertGreater(abs(top.r), 0.8)
            self.assertEqual((rk.verdict, rk.mech_verdict), ("models", "models"))
            self.assertTrue(top.between_models_only)
            self.assertIn("follows the model, not the bits", C.ranking_lines(res, rk)[0])
        # one model alone: no such test
        s = C.Stat("WRITE", "eye_ps", "nyq", "IL", 9, 0.9, 0.5, 0.98, 0.9, 1, 0, 0.9, 9, 1)
        self.assertFalse(s.between_models_only)

    def test_ranking_needs_bits(self):
        rows = self.rows(lambda b: 50 + b.nyq["IL"], scenarios=("WRITE",), models=("revA",))[:4]
        res = C.correlate(self.a, rows, self.st)
        rk = res.ranking("WRITE", "eye_ps")
        self.assertEqual(rk.verdict, "few")
        self.assertEqual(rk.win, {})
        self.assertIn("are needed", C.ranking_lines(res, rk)[0])

    def test_q2_display(self):
        self.assertEqual(C.fmt_q2(-5.0), "< -1")
        self.assertEqual(C.fmt_q2(0.5), "+0.50")
        self.assertEqual(C.fmt_q2(float("nan")), "-")


def sets_project():
    """pkg_, board_ and full_ ch0 / ch1 (each its own coupling), WRITE / READ, VTF on."""
    p, nets = Project(), {}
    for seg, ks in {"pkg": (0.3, 0.9), "board": (1.0, 0.4), "full": (0.8, 0.7)}.items():
        for ch, k in enumerate(ks):
            n, _ = fx.channel(k)
            add_model(p, n, f"{seg}_ch{ch}")
            nets[f"{seg}_ch{ch}"] = n
    fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
    for s in p.scenarios:
        s.vtf = True
        s.vtf_tx = TermRule(type="rc_parallel", r=40.0, c=0.8e-12)
        s.vtf_rx = TermRule(type="rc_parallel", r=60.0, c=0.6e-12)
    return p, nets, Analysis(p, nets).build()


class Sets(unittest.TestCase):
    """Eye rows naming ch0 / ch1 while pkg_, board_ and full_ ch0 / ch1 are analysed."""

    @classmethod
    def setUpClass(cls):
        cls.p, cls.nets, cls.a = sets_project()
        cls.st = C.EyeSettings(basis="vtf", rise_ps=30.0, rx_bw=0.75)

    def rows(self, func, scenarios=("WRITE", "READ")):
        """Rows naming ch0 / ch1, the eye ``func`` of the board set's bit."""
        probe = C.correlate(self.a, [C.EyeRow(0, n, s, f"ch{c}", values={"eye_ps": 0.0})
                                     for c in range(2) for s in scenarios for n in BYTE], self.st)
        board = [b for b in probe.bits if b.group == "board"]
        return [C.EyeRow(i + 2, b.net, b.scenario, b.unit, values={"eye_ps": func(b)})
                for i, b in enumerate(board)]

    def test_names(self):
        self.assertEqual(C.set_label("pkg_ch0", "ch0"), "pkg")
        self.assertEqual(C.set_label("SoC_PKG_ch0_ext", "CH-0"), "SoC_PKG_ext")
        self.assertEqual(C.set_label("pkg.ch0.x", "ch0"), "pkg.x")
        self.assertEqual(C.set_label("pkg_ch10", "ch1"), "")
        # a number does not run on: ch1 is not in ch10
        self.assertEqual(C.match_model("ch1", ["a_ch1", "a_ch10"]), ("a_ch1", []))
        models = ["pkg_ch0", "pkg_ch1", "full_ch0", "full_ch1"]
        self.assertEqual(C.model_sets(["ch0", "ch1", "ch0"], models),
                         (["pkg", "full"], {"ch0": {"pkg": "pkg_ch0", "full": "full_ch0"},
                                            "ch1": {"pkg": "pkg_ch1", "full": "full_ch1"}}))
        # most rows name one model: a name that fits several is a mistake, not sets
        self.assertEqual(C.model_sets(["revA", "revB", "rev"], ["revA", "revB"]), ([], {}))
        self.assertEqual(C.model_sets(["ch0"], ["pkg_ch0", "pkg_ch1"]), ([], {}))

    def test_each_set_on_its_own_and_compared(self):
        rows = self.rows(lambda b: 40 - 2 * b.wtd["PSXT"])
        res = C.correlate(self.a, rows, self.st)
        self.assertEqual(res.groups, ["pkg", "board", "full"])
        self.assertEqual(C.matched_line(res, len(rows)),
                         "36 row(s) matched of 36 - 3 sets, each correlated on its own and "
                         "compared: pkg 36 bits (2 models), board 36 bits (2 models), "
                         "full 36 bits (2 models).")
        self.assertEqual(res.scenarios()[:3], ["WRITE · pkg", "WRITE · board", "WRITE · full"])
        self.assertEqual(res.view_parts("READ · full"), ("READ", "full"))
        # every set: its own models together, the same eye values
        for g in res.groups:
            st = res.stat(f"WRITE{C.VIEW_SEP}{g}", "eye_ps", "wtd", "PSXT")
            self.assertEqual((st.n, st.models), (18, 2))
        self.assertAlmostEqual(res.stat("WRITE · board", "eye_ps", "wtd", "PSXT").r, -1.0, places=6)
        same = {(b.unit, b.scenario, b.net): b.eye["eye_ps"] for b in res.bits if b.group == "board"}
        for b in res.bits:
            self.assertEqual(b.eye["eye_ps"], same[(b.unit, b.scenario, b.net)])
            self.assertEqual(b.model, f"{b.group}_{b.unit}")
        # the comparison: board, and surely
        self.assertEqual(len(res.compares), 2)
        cmp = res.compare("WRITE", "eye_ps")
        self.assertEqual((cmp.n, cmp.top, cmp.verdict), (18, "board", "clear"))
        self.assertEqual(cmp.best["board"], "wtd|PSXT")
        self.assertAlmostEqual(cmp.win["board"], 1.0)
        self.assertAlmostEqual(sum(cmp.win.values()), 1.0)
        self.assertAlmostEqual(sum(cmp.cand_win["wtd|PSXT"].values()), 1.0)
        self.assertEqual(max(cmp.cand_win["wtd|PSXT"], key=cmp.cand_win["wtd|PSXT"].get), "board")
        text = C.compare_lines(res, cmp)
        self.assertTrue(text[0].startswith("WRITE - Eye width (ps) - sets pkg, board, full: the "
                                           "eye follows board most"), text[0])
        self.assertIn("each set's best (its own verdict): board VTF-PSXT@RX @wtd r -1.00 (clear)",
                      text[1])
        summary = C.summary_lines(res)
        self.assertEqual(summary[0], text[0])
        self.assertIn("WRITE · pkg - Eye width (ps) (18 bits), Pearson r per reading:", summary)

    def test_outputs(self):
        rows = self.rows(lambda b: 40 - 2 * b.wtd["PSXT"], scenarios=("WRITE",))
        rows.append(C.EyeRow(99, "DQ0", "READ", "full_ch1", values={"eye_ps": 50.0}))
        res = C.correlate(self.a, rows, self.st)
        one = [b for b in res.bits if b.row == 99]
        self.assertEqual([(b.model, b.group, b.unit) for b in one], [("full_ch1", "full", "ch1")])
        with tempfile.TemporaryDirectory() as tmp:
            bits, xt, stats = C.write_csv(res, os.path.join(tmp, "eye.csv"))
            with open(bits, encoding="utf-8-sig") as fh:
                table = list(csv.DictReader(fh))
            self.assertEqual(len(table), 3 * 18 + 1)
            self.assertEqual({(r["set"], r["row_model"]) for r in table if r["model"] == "pkg_ch1"},
                             {("pkg", "ch1")})
            with open(xt, encoding="utf-8-sig") as fh:
                self.assertEqual(next(csv.reader(fh))[:3], ["model", "set", "scenario"])
            with open(stats, encoding="utf-8-sig") as fh:
                st = list(csv.DictReader(fh))
            cmp = [r for r in st if r["kind"] == "set_compare"]
            self.assertEqual([(r["scenario"], r["set"], r["rank"]) for r in cmp][:1],
                             [("WRITE", "pkg", "3")])
            top = [r for r in cmp if r["rank"] == "1"]
            self.assertEqual([(r["set"], r["metric"]) for r in top], [("board", "VTF-PSXT@RX @wtd")])
            self.assertTrue(top[0]["note"].startswith("clear"))
            self.assertEqual({r["set"] for r in st if r["kind"] == "single"}, {"pkg", "board", "full"})
            self.assertEqual({r["scenario"] for r in st if r["kind"] == "single"}, {"WRITE", "READ"})
            html = C.write_html(res, os.path.join(tmp, "eye.html"))
            with open(html, encoding="utf-8") as fh:
                page = fh.read()
            data = json.loads(page.split('<script type="application/json" id="data">', 1)[1]
                              .split("</script>", 1)[0])
            self.assertEqual(data["groups"], ["pkg", "board", "full"])
            self.assertEqual(data["views"]["WRITE · board"], ["WRITE", "board"])
            self.assertEqual(data["compares"][0]["top"], "board")
            self.assertEqual({b["unit"] for b in data["bits"]}, {"ch0", "ch1"})
            self.assertIn('id="grp"', page)
            self.assertIn("Which set the eye follows", page)


class ProjectAndCli(unittest.TestCase):
    def test_settings_round_trip_and_cli(self):
        if not os.path.exists(os.path.join(fx.DATA, "lp5_revA.s41p")):
            fx.main()
        from chanxt.workflow import load_networks
        from chanxt.touchstone import read_touchstone

        with tempfile.TemporaryDirectory() as tmp:
            p = Project()
            add_model(p, read_touchstone(os.path.join(fx.DATA, "lp5_revA.s41p")), "revA")
            p.models[0].path = os.path.join(fx.DATA, "lp5_revA.s41p")
            fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
            for s in p.scenarios:
                s.vtf = True
            eye = os.path.join(tmp, "eye.csv")
            with open(eye, "w", encoding="utf-8") as fh:
                fh.write("scenario,net,eye_ps\n")
                for i, n in enumerate(BYTE):
                    fh.write(f"WRITE,{n},{50 + i}\nREAD,{n},{48 + i % 3}\n")
            p.eye = C.EyeSettings(csv=eye, rise_ps=25, rise_def="10-90").to_dict()
            path = os.path.join(tmp, "proj.json")
            p.save(path)
            with open(path, encoding="utf-8") as fh:
                self.assertEqual(json.load(fh)["eye"]["csv"], "eye.csv")  # kept relative
            q = Project.load(path)
            self.assertEqual(q.eye["csv"], eye)
            self.assertEqual(C.EyeSettings.from_dict(q.eye).rise_def, "10-90")
            self.assertTrue(load_networks(q))

            out_html = os.path.join(tmp, "eye.html")
            out_csv = os.path.join(tmp, "bits.csv")
            code = cli.main([path, "--eye-html", out_html, "--eye-csv", out_csv, "--rx-bw", "0.5"])
            self.assertEqual(code, 0)
            self.assertTrue(os.path.exists(out_html))
            self.assertTrue(os.path.exists(os.path.join(tmp, "bits_stats.csv")))
            self.assertEqual(cli.main([path, "--eye", os.path.join(tmp, "missing.csv"),
                                       "--eye-csv", out_csv]), 2)
            # the edge in UI of each net's rate (8 Gb/s here: 0.2 UI = 25 ps, the ramp as entered)
            import contextlib
            import io

            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main([path, "--eye-csv", out_csv, "--rise-ui", "0.2",
                                 "--rise-def", "0-100"])
            self.assertEqual(code, 0)
            self.assertIn("driver edge: 0.2 UI (0-100 %) of each net's own rate", out.getvalue())
            with open(out_csv, encoding="utf-8-sig") as fh:
                bits = list(csv.DictReader(fh))
            self.assertEqual({float(b["driver_edge_0-100_ps"]) for b in bits}, {25.0})
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                cli.main([path, "--rise-ui", "0.2", "--rise-ps", "25"])
            # values only, no eye data needed
            vals = os.path.join(tmp, "vals.csv")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main([path, "--eye-values", vals, "--victims", "DQ0, DQ1"])
            self.assertEqual(code, 0)
            with open(vals, encoding="utf-8-sig") as fh:
                rows = list(csv.DictReader(fh))
            self.assertEqual(sorted({r["net"] for r in rows}), ["DQ0", "DQ1"])
            self.assertTrue(os.path.exists(os.path.join(tmp, "vals_xt.csv")))
            self.assertTrue(os.path.exists(os.path.join(tmp, "vals.html")))
            # a VTF setup file replaces the project's terminations for the run
            setup = os.path.join(tmp, "vtf.json")
            q = Project.load(path)
            q.scenario("WRITE").vtf_rx = TermRule(type="r", r=240.0)
            q.save_vtf_setup(setup)
            vals2 = os.path.join(tmp, "vals2.csv")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = cli.main([path, "--vtf-setup", setup, "--eye-values", vals2, "--victims", "DQ0"])
            self.assertEqual(code, 0)
            self.assertIn("VTF setup: WRITE: VTF on, driver", out.getvalue())
            def il(p_):
                with open(p_, encoding="utf-8-sig") as fh:
                    return {(r["scenario"], r["net"]): r for r in csv.DictReader(fh)}
            k, col = ("WRITE", "DQ0"), next(c for c in il(vals)[("WRITE", "DQ0")]
                                            if c.startswith("VTF-IL") and "nyq" in c.lower())
            self.assertNotEqual(il(vals)[k][col], il(vals2)[k][col])
            self.assertEqual(il(vals)[("READ", "DQ0")][col], il(vals2)[("READ", "DQ0")][col])
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(cli.main([path, "--vtf-setup", os.path.join(tmp, "none.json")]), 2)
            self.assertIn("wrote", out.getvalue())


if __name__ == "__main__":
    unittest.main()
