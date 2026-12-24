import csv
import os
import re
import sys
import tempfile
import time
import unittest
from dataclasses import fields, replace

import numpy as np

from eyesweep import ads, cli, freq, waves
from eyesweep.config import PRBS, PRBS_ORDERS, VA_CUSTOM, VA_PRBS, Config, parse_list
from eyesweep.deck import deck_text, delay, stop_time
from eyesweep.eye import evaluate, widest
from eyesweep.pattern import lane_bits, prbs, seeds, slots, used_bits
from eyesweep.report import setup_text
from eyesweep.runner import Runner, load_waves, read_outputs

FAKE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_spice.py")


def fake_config(folder, style="hspice", **kw):
    base = dict(work_dir=folder, command=f'"{sys.executable}" "{FAKE}" {{deck}} {style}', s2_um="5,25",
                l2_mm="5,40", pattern=VA_CUSTOM, custom_bits="0010111011000101", samples_per_ui=32)
    base.update(kw)
    return Config(**base)


def ideal(cfg, length, swing=0.4, skew=None):
    """Trapezoid edges, no loss: the eye width is known in closed form."""
    t = np.arange(0, stop_time(cfg, length), cfg.ui / cfg.samples_per_ui)
    out = []
    for i, bits in enumerate(lane_bits(cfg)):
        k = np.flatnonzero(np.diff(bits)) + 1
        x = np.ravel(np.column_stack([k * cfg.ui, k * cfg.ui + cfg.ramp]))
        y = np.ravel(np.column_stack([bits[k - 1], bits[k]])) * swing
        out.append(np.interp(t - delay(cfg, length) - (skew[i] if skew else 0), x, y))
    return t, np.array(out).T


class Settings(unittest.TestCase):
    def test_lists(self):
        self.assertEqual(parse_list("5:25:5"), [5, 10, 15, 20, 25])
        self.assertEqual(parse_list("5:6:0.5, 200, 5"), [5, 5.5, 6, 200])
        for bad in ("", "a", "5:1:1", "1:2", "1:2:0"):
            with self.assertRaises(ValueError):
                parse_list(bad)

    def test_defaults_and_vref(self):
        cfg = Config()
        self.assertEqual(cfg.problems(), [])
        self.assertEqual(len(cfg.cases()), 40)
        self.assertEqual(len(cfg.vrefs()), 501)
        self.assertAlmostEqual(cfg.vrefs()[-1], 0.5)

    def test_problems(self):
        for kw in ({"ramp_ps": 400.0}, {"s2_um": "0"}, {"command": "x {nope}"}, {"tx_r": 0.0},
                   {"pattern": VA_CUSTOM, "custom_bits": "000"}):
            self.assertTrue(Config(**kw).problems(), kw)

    def test_file(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "a.json")
            cfg = Config(vddq=1.1, s2_um="7")
            cfg.save(path)
            self.assertEqual(Config.load(path), cfg)
            with open(path, "w") as fh:
                fh.write('{"rise_ps": 40}')  # an older file: 10-90 %
            self.assertAlmostEqual(Config.load(path).ramp_ps, 50.0)


class Pattern(unittest.TestCase):
    def test_slots(self):
        self.assertEqual(slots(4), ["VVAAA", "VAVAA", "VAAVA", "VAAAV"])

    def test_prbs(self):
        for order in PRBS_ORDERS:
            seq = prbs(order)
            n = len(seq)
            words = {tuple((seq + seq)[i:i + order]) for i in range(n)}
            self.assertEqual((n, len(words)), (2 ** order - 1, 2 ** order - 1))

    def test_prbs_with_a_seed_per_lane(self):
        for order in PRBS_ORDERS:
            cfg = Config(prbs_order=order, skip_bits=3)
            bits, n = lane_bits(cfg), 2 ** order - 1
            self.assertEqual((bits.shape, len(set(seeds(cfg)))), ((8, n), 8))
            self.assertEqual(int(used_bits(cfg).sum()), n - 3)
            for lane, seed in enumerate(seeds(cfg)):  # the same PRBS, started at the seed
                self.assertEqual("".join(map(str, bits[lane, :order])), seed)
                self.assertIn("".join(map(str, bits[lane])), "".join(map(str, prbs(order) * 2)))
            for a in range(6):  # each lane's edge meets every pair of edges beside it
                three = np.concatenate([bits[a:a + 3], np.roll(bits[a:a + 3], -1, axis=1)])
                self.assertEqual(np.unique(three, axis=1).shape[1], 64)

    def test_old_settings_keep_their_pattern(self):
        with tempfile.TemporaryDirectory() as d:
            for old, new in (("prbs7", (VA_PRBS, 7)), ("prbs9", (VA_PRBS, 9)), ("custom", (VA_CUSTOM, 7))):
                path = os.path.join(d, "old.json")
                with open(path, "w") as fh:
                    fh.write('{"pattern": "%s", "custom_bits": "01"}' % old)
                cfg = Config.load(path)
                self.assertEqual((cfg.pattern, cfg.prbs_order), new)

    def test_each_lane_once_against_all(self):
        cfg = Config(pattern=VA_PRBS)
        bits, n = lane_bits(cfg), 127
        self.assertEqual(bits.shape, (8, 9 * 127))
        for lane in range(8):
            part = bits[:, (lane + 1) * n:(lane + 2) * n]
            for other in range(8):
                same = (part[lane] == part[other]).all()
                self.assertEqual(same, other == lane)
                if other != lane:
                    self.assertTrue((part[lane] != part[other]).all())


class Deck(unittest.TestCase):
    def test_deck(self):
        text = deck_text(Config(), 15.0, 20.0)
        flat = re.sub(r"\n\+", "", text)
        self.assertIn("LAYER=(metal,10u) LAYER=(diel,50u) LAYER=(metal,10u)", text)
        self.assertIn("ORIGIN=(17u,30u)", text)  # section 1 pitch 12 + 5, plane 10 + below 20
        self.assertIn("ORIGIN=(245u,30u)", text)  # section 2 lane 8: 7 * (20 + 15)
        w1 = re.search(r"^W1 .*", flat, re.M).group(0).split()
        w2 = re.search(r"^W2 .*", flat, re.M).group(0).split()
        self.assertEqual(w1[1:10], [f"in{i}" for i in range(1, 9)] + ["0"])
        self.assertEqual(w1[10:18], w2[1:9])
        self.assertEqual(w1[-3:], ["FSMODEL=sec1", "N=8", "L=5m"])
        self.assertEqual(w2[-3:], ["FSMODEL=sec2", "N=8", "L=20m"])
        self.assertIn("Rrx8 out8 0 50", text)
        self.assertLess(max(map(len, text.splitlines())), 160)


    def test_other_direction(self):
        flat = re.sub(r"\n\+", "", deck_text(Config(direction="fan-out at OUT"), 15.0, 20.0))
        w1 = re.search(r"^W1 .*", flat, re.M).group(0).split()
        w2 = re.search(r"^W2 .*", flat, re.M).group(0).split()
        self.assertEqual((w2[1], w2[10], w1[1], w1[10]), ("in1", "mid1", "mid1", "out1"))
        self.assertEqual(w1[-3:], ["FSMODEL=sec1", "N=8", "L=5m"])  # still the fan-out
        self.assertEqual(w2[-3:], ["FSMODEL=sec2", "N=8", "L=20m"])
        self.assertIn("Rtx1 src1 in1", flat)
        self.assertIn("Rrx1 out1 0", flat)

    def test_no_fanout(self):
        cfg = Config(l1_mm=0.0, w1_um=0.0, direction="fan-out at OUT")
        self.assertEqual(cfg.problems(), [])
        text = deck_text(cfg, 15.0, 20.0)
        flat = re.sub(r"\n\+", "", text)
        w2 = re.search(r"^W2 .*", flat, re.M).group(0).split()
        self.assertEqual((w2[1], w2[8], w2[10], w2[17]), ("in1", "in8", "out1", "out8"))
        self.assertNotRegex(text, r"sec1|mid|W1")
        self.assertEqual(text, deck_text(Config(l1_mm=0.0), 15.0, 20.0))  # nothing left to turn round
        self.assertAlmostEqual(delay(cfg, 20.0), delay(Config(l1_mm=5.0), 15.0))
        self.assertTrue(Config(l1_mm=-1.0).problems())


class Eye(unittest.TestCase):
    def test_widest(self):
        x = np.arange(6.0)
        self.assertEqual(widest(x, np.array([-1.0, 1, 1, -1, 1, -1])), (0.5, 2.5))
        self.assertEqual(widest(x, -np.ones(6)), (0.0, 0.0))

    def test_closed_form(self):
        cfg = Config(samples_per_ui=200)
        res = evaluate(cfg, 5.0, 20.0, *ideal(cfg, 20.0))
        # the edge crosses the 50 mV window around mid-swing in ramp * 50 / 400
        self.assertAlmostEqual(res.ew_ps, (cfg.ui - cfg.ramp * 50 / 400) * 1e12, delta=0.05)
        self.assertAlmostEqual(res.vref, 0.2, delta=1e-9)
        self.assertAlmostEqual(res.eh_mv, 400, delta=0.1)
        # off centre by 100 mV the opening shrinks by 2 * 100 / 400 of the ramp
        self.assertAlmostEqual(res.vref_curve_ps[300], (cfg.ui - cfg.ramp * 250 / 400) * 1e12, delta=0.05)
        self.assertEqual(res.vref_curve_ps[400], 0.0)

    def test_skew_counts_only_with_one_strobe(self):
        cfg = Config(samples_per_ui=200)
        res = evaluate(cfg, 5.0, 5.0, *ideal(cfg, 5.0, skew=[0] * 7 + [20e-12]))
        self.assertAlmostEqual(res.ew_ps - res.ew_common_ps, 20, delta=0.1)

    def test_bad_lane_is_found(self):
        cfg = Config()
        t, v = ideal(cfg, 5.0)
        v[:, 3] = 0.2 + (v[:, 3] - 0.2) * 0.3
        self.assertEqual(evaluate(cfg, 5.0, 5.0, t, v).lane, 3)

    def test_no_eye(self):
        cfg = Config()
        t, v = ideal(cfg, 5.0, swing=0.04)
        res = evaluate(cfg, 5.0, 5.0, t, v)
        self.assertEqual(res.ew_ps, 0)
        self.assertNotEqual(res.vref, res.vref)


class EndLines(unittest.TestCase):
    def mark(self, text):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "case.log"), "w") as fh:
                fh.write(text)
            return waves.end_mark(os.path.join(d, "case.log")), waves.error_line(d)

    def test_standing_advice_is_not_a_failure(self):
        for text in ("If PrimeSim terminated abnormally, send the\nerror messages and associated data to Synopsys.\n",
                     "PrimeSim failed runs: please send the\nerror messages and associated data to synopsys.\n"):
            self.assertEqual(self.mark(text + "loading netlist\n"), ("", ""))
            self.assertEqual(self.mark(text + "PrimeSim successfully completed\n"), ("ok", ""))
            self.assertEqual(self.mark(text + "Error: no model sec1\nPrimeSim terminated\n"),
                             ("failed", "Error: no model sec1"))


class Running(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        for name, value in (("POLL_S", 0.1), ("GRACE_S", 0.5), ("FAIL_S", 0.5)):
            old = getattr(Runner, name)
            setattr(Runner, name, value)
            self.addCleanup(setattr, Runner, name, old)

    def go(self, cfg, **kw):
        seen = []
        results = Runner(cfg, lambda c, s, t, r: seen.append((c, s, t)), lambda *_: None, **kw).run()
        return results, seen

    def test_both_listing_styles_agree(self):
        a, _ = self.go(fake_config(os.path.join(self.tmp.name, "a")))
        b, _ = self.go(fake_config(os.path.join(self.tmp.name, "b"), "primesim"))
        self.assertEqual(len(a), 4)
        for case in a:
            self.assertAlmostEqual(a[case].ew_ps, b[case].ew_ps, delta=0.01)
        self.assertGreater(a[(25, 40)].ew_ps, a[(5, 40)].ew_ps)

    def test_only_changed_decks_run_again(self):
        cfg = fake_config(self.tmp.name)
        self.go(cfg)
        cfg.eye_height_mv = 20.0
        cfg.command = "/nonexistent"
        _, seen = self.go(cfg)
        self.assertEqual({s for _, s, _ in seen}, {"stored"})
        cfg.rx_r = 60.0
        results, seen = self.go(cfg)
        self.assertEqual(results, {})
        self.assertIn("failed", {s for _, s, _ in seen})
        self.assertIsNone(load_waves(cfg, (5, 5)))

    def test_directions_do_not_overwrite_each_other(self):
        cfg = fake_config(self.tmp.name, s2_um="5", l2_mm="5")
        self.go(cfg)
        cfg.direction = "fan-out at OUT"
        self.assertIsNone(load_waves(cfg, (5, 5)))
        self.go(cfg)
        self.assertIsNotNone(load_waves(cfg, (5, 5)))
        cfg.l1_mm = 0.0
        self.assertIsNone(load_waves(cfg, (5, 5)))
        self.assertEqual(len(self.go(cfg)[0]), 1)
        cfg.direction, cfg.l1_mm = "fan-out at IN", 5.0
        self.assertIsNotNone(load_waves(cfg, (5, 5)))

    def test_missing_command_keeps_old_results(self):
        cfg = fake_config(self.tmp.name, s2_um="5", l2_mm="5")
        self.go(cfg)
        cfg.command = "no_such_simulator -i {deck}"
        results, seen = self.go(cfg, force=True)
        self.assertEqual(results, {})
        self.assertIn("'no_such_simulator' was not found", seen[-1][2])
        self.assertIsNotNone(load_waves(cfg, (5, 5)))

    def late(self, folder, seconds):
        """A submitter: returns at once, the end line comes first and the table later."""
        path = os.path.join(self.tmp.name, "late.py")
        with open(path, "w") as fh:
            fh.write("import subprocess, sys, time\n"
                     "if len(sys.argv) < 4:\n"
                     "    subprocess.Popen([sys.executable] + sys.argv + ['job'], start_new_session=True)\n"
                     "else:\n"
                     "    open('case.log', 'w').write('PrimeSim successfully completed\\n')\n"
                     f"    time.sleep({seconds})\n"
                     "    subprocess.call([sys.executable, sys.argv[1], sys.argv[2], 'hspice'])\n")
        return fake_config(folder, command=f'"{sys.executable}" "{path}" "{FAKE}" {{deck}}', s2_um="5", l2_mm="5")

    def test_data_later_than_the_end_line(self):
        Runner.GRACE_S = 20.0
        results, seen = self.go(self.late(os.path.join(self.tmp.name, "w"), 1))
        self.assertEqual(len(results), 1)
        self.assertNotIn("failed", [s for _, s, _ in seen])

    def test_next_run_reads_data_that_came_too_late(self):
        cfg = self.late(os.path.join(self.tmp.name, "w"), 3)
        results, seen = self.go(cfg)
        self.assertEqual((results, seen[-1][1]), ({}, "failed"))
        time.sleep(4)
        cfg.command, cfg.target_ew_ps = "no_such_simulator", 200.0
        self.assertEqual(len(self.go(cfg)[0]), 1)

    def test_read_names_the_changed_setting(self):
        cfg = fake_config(self.tmp.name, s2_um="5", l2_mm="5")
        self.go(cfg)
        cfg.target_ew_ps, cfg.eye_height_mv, cfg.vref_stop = 111.0, 40.0, 0.6
        self.assertEqual(len(self.go(cfg, simulate=False)[0]), 1)
        cfg.rx_r = 61.0
        _, seen = self.go(cfg, simulate=False)
        self.assertIn("Rrx1 out1 0 61", seen[-1][2])

    def test_failure_shows_the_error(self):
        results, seen = self.go(fake_config(self.tmp.name, "abort", s2_um="5", l2_mm="5"))
        self.assertEqual(results, {})
        self.assertIn("bad thing", seen[-1][2])

    def test_cut_short_listing_is_not_a_result(self):
        cfg = fake_config(self.tmp.name, "primesim", s2_um="5", l2_mm="5")
        self.go(cfg)
        folder = os.path.join(self.tmp.name, "s5um_l5mm")
        os.remove(os.path.join(folder, "waves.npz"))
        path = os.path.join(folder, "case.pt0")
        with open(path) as fh:
            lines = fh.readlines()
        with open(path, "w") as fh:
            fh.writelines(lines[:len(lines) // 2])
        results, seen = self.go(cfg, simulate=False)
        self.assertEqual(results, {})
        self.assertIn("stops at", seen[-1][2])

    def test_setup_text_has_every_setting(self):
        base = Config(pattern=VA_CUSTOM, custom_bits="0101")
        for f in fields(Config):
            if f.name == "prbs_order":
                self.assertNotEqual(setup_text(Config()), setup_text(Config(prbs_order=9)))
                continue
            old = getattr(base, f.name)
            new = {"pattern": PRBS, "planes": "pec", "direction": "fan-out at OUT", "custom_bits": "0110",
                   "s2_um": "7", "l2_mm": "7"}.get(f.name, old + "x" if isinstance(old, str) else old + 1)
            self.assertNotEqual(setup_text(base), setup_text(replace(base, **{f.name: new})), f.name)

    def test_cli_writes_the_tables(self):
        cfg = fake_config(self.tmp.name, target_ew_ps=100.0)
        path = os.path.join(self.tmp.name, "s.json")
        cfg.save(path)
        self.assertEqual(cli.main([path]), 0)
        with open(os.path.join(self.tmp.name, "summary.csv"), encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual([(r["space_um"], r["length_mm"]) for r in rows],
                         [("5", "5"), ("5", "40"), ("25", "5"), ("25", "40")])
        self.assertIn(rows[0]["result"], ("PASS", "FAIL"))
        with open(os.path.join(self.tmp.name, "report.html"), encoding="utf-8") as fh:
            self.assertNotIn("/*DATA*/null", fh.read())


class Frequency(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.old = Runner.POLL_S
        Runner.POLL_S = 0.1
        cls.cfg = fake_config(cls.tmp.name, "primesim", lanes=4)
        cls.eyes = Runner(cls.cfg, lambda *_: None, lambda *_: None).run()
        cls.got = freq.FreqRunner(cls.cfg, lambda *_: None, lambda *_: None).run()

    @classmethod
    def tearDownClass(cls):
        Runner.POLL_S = cls.old
        cls.tmp.cleanup()

    def test_eye_comes_back_from_the_frequency_response(self):
        self.assertEqual(len(self.got), 4)
        for case, r in self.got.items():
            self.assertEqual(r.ew_ps, self.eyes[case].ew_ps)
            self.assertAlmostEqual(r.rebuilt_ps, r.ew_ps, delta=1.0)
            self.assertGreater(r.alone_ps, r.rebuilt_ps)  # crosstalk only costs
            self.assertAlmostEqual(r.band[-1][1], r.rebuilt_ps, delta=2.0)
            self.assertAlmostEqual(r.band[0][1], r.alone_ps, delta=2.0)
            self.assertEqual(r.note, "")

    def test_known_response(self):
        r = self.got[(5, 40)]  # the toy: one pole, S21 = 1 at DC, and an echo of 0.1 at IN
        tau = 25e-12 + 1.5e-9 * 45e-3
        pole = 1 / np.sqrt(1 + (2 * np.pi * r.f * tau) ** 2)
        good = r.f < 7.2e9
        for curve in (r.through, r.s21):
            self.assertLess(np.abs(curve[good, 1] - pole[good]).max(), 0.02)
        self.assertLess(np.abs(r.s11[good, 1] - 0.2).max(), 0.01)
        self.assertAlmostEqual(r.metrics["bw"], 1 / (2 * np.pi * tau) / 1e9, delta=0.1)

    def test_stored_apart_from_the_eye(self):
        self.assertIsNotNone(load_waves(self.cfg, (5, 5)))
        again = freq.FreqRunner(self.cfg, lambda *_: None, lambda *_: None, simulate=False).run()
        self.assertEqual(again[(5, 5)].metrics, self.got[(5, 5)].metrics)
        path = freq.write_csv(self.cfg, self.got, self.tmp.name)
        with open(path, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual((len(rows[0]), rows[1][:2]), (len(rows[1]), ["5", "5"]))
        self.assertLess(freq.link(self.got, "icn"), 0)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "freq_curves", "s5um_l5mm.csv")))

    def test_probes_spread_over_files(self):
        folder = freq.FREQ.folder(self.cfg, (5, 5))
        with open(os.path.join(folder, "case.pt0")) as fh:
            rows = [x.split() for x in fh]
        try:
            for n, (a, b) in enumerate(((1, 5), (5, 9), (9, 13))):
                with open(os.path.join(folder, f"case.pt{n}"), "w") as fh:
                    fh.writelines(" ".join([x[0]] + x[a:b]) + "\n" for x in rows)
            got, why = read_outputs(self.cfg, (5, 5), freq.FREQ)
            self.assertEqual((why, got[1].shape[1]), ("", 12))
        finally:
            for n in (1, 2):
                os.remove(os.path.join(folder, f"case.pt{n}"))


def ads_file(cfg, case, path, late=37e-12, style="csv", gain=1.0, digits=9):
    """The stored waveforms written the way ADS might: later, on uneven steps."""
    t, v = load_waves(cfg, case)
    grid = np.sort(np.concatenate((t, t[1:-1:5] + 0.3e-12)))
    cols = [np.interp(grid - late, t, v[:, i]) * gain for i in range(cfg.lanes)]
    names = [f"TRAN.out{i + 1}" for i in range(cfg.lanes)]
    with open(path, "w") as fh:
        if style == "csv":
            fh.write("time," + ",".join(names) + "\n")
            np.savetxt(fh, np.column_stack([grid] + cols), delimiter=",", fmt="%.9e")
        elif style == "units":
            fh.write("time\t" + "\t".join(names) + "\n")
            for row in zip(grid, *cols):
                fh.write(f"{row[0] * 1e9:.{digits}g} nsec\t"
                         + "\t".join(f"{x * 1e3:.7g} mV" for x in row[1:]) + "\n")
        else:  # one block per output
            for name, col in zip(names, cols):
                fh.write(f"time {name}\n")
                np.savetxt(fh, np.column_stack([grid, col]), fmt="%.9e")
                fh.write("\n")


class Ads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.cfg = fake_config(cls.tmp.name, l2_mm="40")
        old, Runner.POLL_S = Runner.POLL_S, 0.1
        try:
            Runner(cls.cfg, lambda *_: None, lambda *_: None).run()
        finally:
            Runner.POLL_S = old
        cls.folder = ads.export(cls.cfg)
        cls.path = os.path.join(cls.folder, "s5um_l40mm.csv")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_export(self):
        with open(os.path.join(self.folder, "bitseq.txt")) as fh:
            rows = [line.split() for line in fh]
        bits = lane_bits(self.cfg)
        self.assertEqual([r[1].strip('"') for r in rows], ["".join(map(str, b)) for b in bits])
        pwl = np.loadtxt(os.path.join(self.folder, "dq3_pwl.csv"), delimiter=",", skiprows=1)
        mid = (np.arange(bits.shape[1]) + 0.7) * self.cfg.ui
        np.testing.assert_allclose(np.interp(mid, pwl[:, 0], pwl[:, 1]), bits[3] * self.cfg.vddq, atol=1e-6)
        with open(os.path.join(self.folder, "ads_setup.txt"), encoding="utf-8-sig") as fh:
            text = fh.read()
        for part in ("H[1] = 30 um, H[2] = 20 um", "H[1] = 20 um, H[2] = 30 um", "s25um_l40mm.csv"):
            self.assertIn(part, text)

    def test_same_waveforms_match_in_every_layout(self):
        for style in ("csv", "units", "blocks"):
            ads_file(self.cfg, (5.0, 40.0), self.path, style=style)
            r = ads.compare(self.cfg, (5.0, 40.0), self.path)
            self.assertEqual(r.problem, "", style)
            self.assertAlmostEqual(r.delay_ps, 37, delta=0.3)
            self.assertLess(abs(r.ew_diff_ps), 0.6)
            self.assertLess(r.rms_mv, 1.0)
            self.assertEqual(r.hspice.lane, r.ads.lane)
            self.assertTrue(r.match(self.cfg))

    def test_a_different_channel_is_noticed(self):
        ads_file(self.cfg, (25.0, 40.0), self.path)
        r = ads.compare(self.cfg, (5.0, 40.0), self.path)
        self.assertFalse(r.match(self.cfg))
        self.assertGreater(r.ew_diff_ps, 0)

    def test_unusable_files_say_why(self):
        ads_file(self.cfg, (5.0, 40.0), self.path, style="units", digits=3)
        self.assertIn("more digits", ads.compare(self.cfg, (5.0, 40.0), self.path).problem)
        ads_file(self.cfg, (5.0, 40.0), self.path)
        with open(self.path) as fh:
            lines = fh.readlines()
        with open(self.path, "w") as fh:
            fh.writelines(lines[:len(lines) // 2])
        self.assertIn("ends at", ads.compare(self.cfg, (5.0, 40.0), self.path).problem)
        with open(self.path, "w") as fh:
            fh.writelines(",".join(x.strip().split(",")[:4]) + "\n" for x in lines)
        self.assertIn("no column for out4", ads.compare(self.cfg, (5.0, 40.0), self.path).problem)
        self.assertIn("no HSPICE result", ads.compare(self.cfg, (7.0, 40.0), self.path).problem)


class Window(unittest.TestCase):
    def test_run_from_the_window(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        try:
            from eyesweep.gui import MainWindow, QtGui, QtWidgets
        except ImportError as exc:
            self.skipTest(str(exc))
        app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            win = MainWindow()
            self.assertEqual(win.config(), Config())
            win.set_config(fake_config(folder))
            old, Runner.POLL_S = Runner.POLL_S, 0.1
            try:
                win.start()
                end = time.time() + 60
                while win.thread is not None and time.time() < end:
                    app.processEvents()
                    time.sleep(0.02)
            finally:
                Runner.POLL_S = old
            self.assertEqual(len(win.results), 4)
            self.assertTrue(win.btn_report.isEnabled())
            win.matrix.selectAll()
            win._draw_selected()
            while win.eye_queue:
                app.processEvents()
            self.assertEqual(len(win.eye_views), 4)
            self.assertTrue(all(v.pic is not None for v in win.eye_views.values()))
            self.assertEqual(len({v.v_range for v in win.eye_views.values()}), 1)
            report = os.path.join(folder, "report.html")
            os.remove(report)
            win.start(simulate=False)
            win.stop()
            end = time.time() + 20
            while win.thread is not None and time.time() < end:
                app.processEvents()
            self.assertTrue(win.btn_read.isEnabled())
            self.assertFalse(os.path.exists(report))
            win.start(simulate=False)
            while win.thread is not None and time.time() < end:
                app.processEvents()
            self.assertTrue(os.path.exists(report))
            win.start_freq()
            end = time.time() + 60
            while win.thread is not None and time.time() < end:
                app.processEvents()
                time.sleep(0.01)
            self.assertEqual((len(win.freq_results), win.freq_table.rowCount(), len(win.results)), (4, 4, 4))
            self.assertTrue(all(p.series for p in win.freq_plots))
            self.assertTrue(win.btn_run.isEnabled() and win.btn_freq.isEnabled())
            out = os.path.join(folder, "mine")
            win.fields["rx_r"].setText("77")  # not what the results were made with
            QtWidgets.QFileDialog.getSaveFileName = staticmethod(lambda *a: (out, ""))
            win.metric.setCurrentIndex(2)
            win._save_table()
            with open(out, encoding="utf-8-sig") as fh:
                rows = list(csv.reader(fh))
            self.assertEqual(rows[0], ["Best Vref (V)", "space 5 um", "space 25 um"])
            self.assertEqual(float(rows[2][1]), round(win.results[(5.0, 40.0)].vref, 3))
            win._save_setup()
            with open(out, encoding="utf-8") as fh:
                self.assertRegex(fh.read(), r"RX R to VSS \(LTT\) +50 ohm")
            win.fields["rx_r"].setText("50")
            win.matrix.selectAll()
            grid = os.path.join(folder, "eyes.html")
            QtGui.QDesktopServices.openUrl = lambda *_: True
            win.save_grid(win._selected(), grid)
            end = time.time() + 60
            while not win.btn_grid.isEnabled() and time.time() < end:
                app.processEvents()
                time.sleep(0.02)
            with open(grid, encoding="utf-8") as fh:
                page = fh.read()
            self.assertEqual(page.count('"big": '), 4)
            self.assertIn('"spaces": ["5", "25"], "lengths": ["5", "40"]', page)
            ads_file(win.config(), (5.0, 40.0), os.path.join(ads.export(win.config()), "s5um_l40mm.csv"))
            win._ads_compare()
            end = time.time() + 60
            while not win.btn_compare.isEnabled() and time.time() < end:
                app.processEvents()
                time.sleep(0.02)
            self.assertEqual(win.ads_table.item(0, 2).text(), "match")
            win.close()


if __name__ == "__main__":
    unittest.main()
