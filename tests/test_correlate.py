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
        self.assertAlmostEqual(b.nyq["IL-PSXT"], b.nyq["IL"] - b.nyq["PSXT"])
        # weighted reading, worked out here independently (rectangle rule on the bins)
        f = self.a.models["revA"].freq
        fb = 8e9
        ft = 0.2365 / 30e-12
        w = np.sinc(f / fb) ** 2 / (1 + (f / ft) ** 4) / (1 + (f / (0.75 * fb)) ** 8)
        edges = np.concatenate(([0.0], (f[1:] + f[:-1]) / 2, [f[-1]]))
        p = 10 ** (self.a.curve("revA", ps) / 10)
        want = 10 * np.log10(np.sum(w * p * np.diff(edges)) / np.sum(w * np.diff(edges)))
        self.assertAlmostEqual(b.wtd["PSXT"], want, places=3)
        self.assertGreater(b.coverage, 0.99)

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
        self.assertTrue(any("best" in line for line in C.summary_lines(res)))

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
            bits, stats = C.write_csv(res, os.path.join(tmp, "eye.csv"))
            self.assertEqual(stats, os.path.join(tmp, "eye_stats.csv"))
            with open(bits, encoding="utf-8-sig") as fh:
                table = list(csv.reader(fh))
            self.assertEqual(len(table), 37)
            for col in ("eye_ps", "eye_mv", "VTF-IL@RX nyq dB", "VTF-PSXT@RX wtd dB",
                        "fit eye_ps (wtd)", "residual eye_mv (nyq)"):
                self.assertIn(col, table[0])
            with open(stats, encoding="utf-8-sig") as fh:
                st = list(csv.DictReader(fh))
            kinds = {r["kind"] for r in st}
            self.assertEqual(kinds, {"single", "fit", "metric_vs_metric"})
            single = [r for r in st if r["kind"] == "single"]
            self.assertEqual(len(single), 2 * 2 * 2 * 4)  # scenario x target x method x metric
            html = C.write_html(res, os.path.join(tmp, "eye.html"), "Eye test", meta=["Models: x"])
            with open(html, encoding="utf-8") as fh:
                page = fh.read()
            self.assertIn("<title>Eye test</title>", page)
            self.assertIn("Plotly", page)
            blob = page.split('<script type="application/json" id="data">', 1)[1].split("</script>", 1)[0]
            data = json.loads(blob)
            self.assertEqual(len(data["bits"]), 36)
            self.assertEqual(set(data["targets"]), {"eye_ps", "eye_mv"})
            self.assertIn("Models: x", data["meta"])
            self.assertNotIn("NaN", blob)

    def test_q2_display(self):
        self.assertEqual(C.fmt_q2(-5.0), "< -1")
        self.assertEqual(C.fmt_q2(0.5), "+0.50")
        self.assertEqual(C.fmt_q2(float("nan")), "-")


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


if __name__ == "__main__":
    unittest.main()
