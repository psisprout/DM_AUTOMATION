"""Engine tests: parsing, terminations, metrics, scenarios, selection, export."""

from __future__ import annotations

import csv
import json
import os
import re
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import export, touchstone  # noqa: E402
from chanxt.analysis import Analysis, Key, label  # noqa: E402
from chanxt.cli import main as cli_main  # noqa: E402
from chanxt.project import (  # noqa: E402
    NAME_RULES,
    DIR_IN,
    DIR_OUT,
    ModelSpec,
    ROLE_SIGNAL,
    ROLE_TERM,
    PortMap,
    Project,
    Scenario,
    TermRule,
    auto_name_rule,
    auto_regex,
    default_scenario,
    is_untouched_default,
    refresh_auto_scenarios,
    parse_names,
    positional_locations,
    positional_nets,
)
from chanxt.select import (  # noqa: E402
    FilterSpec,
    breakdown,
    default_spec,
    matrix,
    run_filter,
)
from chanxt.terminate import load_gamma, reduce_power  # noqa: E402
from chanxt.touchstone import Network, read_touchstone, write_touchstone, y_to_s  # noqa: E402
from chanxt.units import name_matcher, natural_key, parse_freq_list, parse_si  # noqa: E402
from chanxt.workflow import add_model  # noqa: E402
from tests import make_fixtures as fx  # noqa: E402


def project_for(nets: dict, preset: bool = True, terms=None) -> Project:
    p = Project()
    for alias, net in nets.items():
        add_model(p, net, alias)
    if preset:
        fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
    if terms == []:  # no loads at all: every termination port left at Z0
        for port in p.port_names():
            if p.role_of_port(port) == ROLE_TERM:
                p.set_port_load(port, TermRule(type="z0"))
    return p


class UnitsTests(unittest.TestCase):
    def test_si_values(self):
        self.assertEqual(parse_si("40"), 40.0)
        self.assertAlmostEqual(parse_si("1p"), 1e-12)
        self.assertAlmostEqual(parse_si("2.2nH"), 2.2e-9)
        self.assertAlmostEqual(parse_si("1meg"), 1e6)
        self.assertAlmostEqual(parse_si("3m"), 3e-3)
        with self.assertRaises(ValueError):
            parse_si("abc")

    def test_frequency_lists(self):
        self.assertEqual(parse_freq_list("2.5, 5 GHz; 800MHz"), [2.5e9, 5e9, 8e8])
        self.assertEqual(parse_freq_list(""), [])
        with self.assertRaises(ValueError):
            parse_freq_list("5 parsecs")

    def test_natural_sort_and_globs(self):
        self.assertEqual(sorted(["DQ10", "DQ2", "DQ1"], key=natural_key), ["DQ1", "DQ2", "DQ10"])
        m = name_matcher("DQ1, RDQS*")
        self.assertTrue(m("dq1") and m("RDQS0_t"))
        self.assertFalse(m("DQ10"))
        self.assertTrue(name_matcher("re:^DQ\\d$")("DQ7"))
        self.assertTrue(name_matcher("")("anything"))


class TouchstoneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _net(self, n, npts=5):
        rng = np.random.default_rng(n)
        s = (rng.normal(size=(npts, n, n)) + 1j * rng.normal(size=(npts, n, n))) * 0.1
        return Network(np.linspace(1e8, 1e9, npts), s, np.full(n, 50.0),
                       [f"N{i}_SoC" for i in range(n)])

    def test_round_trip_keeps_values_and_names(self):
        for n, fmt in ((2, "RI"), (3, "MA"), (6, "DB")):
            net = self._net(n)
            path = write_touchstone(net, os.path.join(self.tmp.name, f"x.s{n}p"), fmt)
            back = read_touchstone(path)
            np.testing.assert_allclose(back.s, net.s, rtol=1e-9, atol=1e-12)
            self.assertEqual(back.port_names, net.port_names)
            self.assertTrue(back.names_from_file)

    def test_chunked_parsing_matches(self):
        net = self._net(5, npts=40)
        path = write_touchstone(net, os.path.join(self.tmp.name, "y.s5p"))
        old = touchstone._CHUNK_LINES
        touchstone._CHUNK_LINES = 7  # force many chunks with records split across them
        try:
            back = read_touchstone(path)
        finally:
            touchstone._CHUNK_LINES = old
        np.testing.assert_allclose(back.s, net.s, rtol=1e-9, atol=1e-12)

    def test_unnamed_ports_and_bad_data(self):
        net = self._net(3)
        path = write_touchstone(net, os.path.join(self.tmp.name, "z.s3p"), names=False)
        back = read_touchstone(path)
        self.assertEqual(back.port_names, ["P1", "P2", "P3"])
        self.assertFalse(back.names_from_file)
        with open(path) as fh:
            text = fh.read()
        bad = os.path.join(self.tmp.name, "bad.s3p")
        with open(bad, "w") as fh:
            fh.write(text.replace(text.splitlines()[-1].split()[0], "oops", 1))
        with self.assertRaisesRegex(touchstone.TouchstoneError, "oops"):
            read_touchstone(bad)

    def test_y_to_s_of_a_series_resistor(self):
        # 50 ohm in series between two 50 ohm ports: S21 = 2/3, S11 = 1/3
        g = 1 / 50.0
        y = np.array([[[g, -g], [-g, g]]], dtype=complex)
        s = y_to_s(y, np.array([50.0, 50.0]))
        np.testing.assert_allclose(s[0], [[1 / 3, 2 / 3], [2 / 3, 1 / 3]], atol=1e-12)


class TerminationTests(unittest.TestCase):
    """Reduced networks against an independent nodal (Y-matrix) solve."""

    @classmethod
    def setUpClass(cls):
        cls.net, cls.yp = fx.channel(1.0, nets=["DQ0", "DQ1", "DQ2"], power="VDDQ", nc=None)
        cls.names = cls.net.port_names

    def _reference(self, keep, loads):
        """|S|^2 of the kept ports with ``loads`` = {port: admittance(F,) or 'short'}."""
        y = self.yp.copy()
        shorted = [p for p, v in loads.items() if isinstance(v, str)]
        for p, v in loads.items():
            if not isinstance(v, str):
                y[:, p, p] += v
        live = [i for i in range(y.shape[-1]) if i not in shorted]
        y = y[:, live][:, :, live]
        keep_live = [live.index(k) for k in keep]
        yr = fx.kron(y, keep_live)
        s = y_to_s(yr, np.full(len(keep), fx.Z0))
        return np.abs(s) ** 2

    def _ours(self, keep, loads_terms):
        loaded = list(loads_terms)
        gam = np.stack([load_gamma(t, self.net.freq, fx.Z0) for t in loads_terms.values()], axis=1) \
            if loaded else np.zeros((self.net.npoints, 0))
        return reduce_power(self.net.s, keep, loaded, gam)

    def test_short_open_r_c_and_rc(self):
        n = self.net.nports
        w = 2 * np.pi * self.net.freq
        power = [i for i, nm in enumerate(self.names) if nm.startswith("VDDQ")]
        dq2 = [i for i, nm in enumerate(self.names) if nm.startswith("DQ2")]
        keep = [i for i in range(n) if i not in power + dq2]
        cases = [
            ({p: "short" for p in power}, {p: TermRule(type="short") for p in power}),
            ({p: np.zeros_like(w, dtype=complex) for p in power},
             {p: TermRule(type="open") for p in power}),
            ({p: np.full_like(w, 1 / 40.0, dtype=complex) for p in power},
             {p: TermRule(type="r", r=40.0) for p in power}),
            ({p: 1j * w * 2e-12 for p in power}, {p: TermRule(type="c", c=2e-12) for p in power}),
            ({p: 1 / (10 + 1 / (1j * w * 5e-12)) for p in power},
             {p: TermRule(type="rc_series", r=10, c=5e-12) for p in power}),
            ({p: 1 / 30.0 + 1j * w * 1e-12 for p in power},
             {p: TermRule(type="rc_parallel", r=30, c=1e-12) for p in power}),
        ]
        for ref_loads, terms in cases:
            # DQ2 stays at the reference: a 50 ohm load in the nodal picture
            ref_loads = dict(ref_loads)
            ref_loads.update({p: np.full_like(w, 1 / fx.Z0, dtype=complex) for p in dq2})
            ours = self._ours(keep, terms)
            ref = self._reference(keep, ref_loads)
            np.testing.assert_allclose(ours, ref, rtol=2e-4, atol=1e-9,
                                       err_msg=str(next(iter(terms.values())).type))

    def test_inductor_and_nothing_loaded(self):
        n = self.net.nports
        w = 2 * np.pi * self.net.freq
        keep = list(range(1, n))
        ours = self._ours(keep, {0: TermRule(type="l", l=1e-9)})
        ref = self._reference(keep, {0: 1 / (1j * w * 1e-9)})
        np.testing.assert_allclose(ours, ref, rtol=2e-4, atol=1e-9)
        plain = self._ours(list(range(n)), {})
        np.testing.assert_allclose(plain, np.abs(self.net.s) ** 2, rtol=1e-6)

    def test_open_capacitor_at_dc(self):
        g = load_gamma(TermRule(type="c", c=1e-12), np.array([0.0, 1e9]), 50.0)
        self.assertAlmostEqual(g[0], 1.0)
        g = load_gamma(TermRule(type="short"), np.array([1e9]), 50.0)
        self.assertAlmostEqual(g[0], -1.0)


class NamingTests(unittest.TestCase):
    def test_auto_rule_and_alias(self):
        names = [f"DQ{i}_SoC" for i in range(4)] + [f"DQ{i}_DRAM" for i in range(4)]
        self.assertEqual(auto_name_rule(names), "NET_LOC")
        names = [f"U1_DQ{i}" for i in range(4)] + [f"U2_DQ{i}" for i in range(4)]
        self.assertEqual(auto_name_rule(names), "LOC_NET")
        maps = parse_names(names, NAME_RULES["LOC_NET"], {"u1": "SoC", "U2": "DRAM"})
        self.assertEqual((maps[0].net, maps[0].loc), ("DQ0", "SoC"))
        self.assertEqual((maps[5].net, maps[5].loc), ("DQ1", "DRAM"))
        self.assertEqual(auto_name_rule([f"P{i}" for i in range(1, 9)]), "NET")

    def test_side_found_among_pin_tokens(self):
        """A repeated token is the side wherever it sits; a changing pin token is dropped."""
        layouts = {
            "<side>_<x>_<net>": [f"U1_A{i}_DQ{i}" for i in range(6)] + ["U1_C1_WCK0_t"]
            + [f"U1100_B{i + 3}_DQ{i}" for i in range(6)] + ["U1100_D2_WCK0_t"],
            "<net>_<side>_<x>": [f"DQ{i}_U1_A{i}" for i in range(6)]
            + [f"DQ{i}_U1100_B{i}" for i in range(6)],
            "<x>_<net>_<side>": [f"A{i}_DQ{i}.U1" for i in range(6)]
            + [f"B{i}_DQ{i}.U1100" for i in range(6)],
            "<net>_<side>": [f"WCK{i}_t_U{s}" for s in (1, 2, 3) for i in range(4)],
            # side, then a pin, then a tail that never changes
            "<net>_<side>_<x>_<x>": [f"{n}_bga_{p}_t1" for n, p in
                                     (("sa0", "n30"), ("sa1", "m2"), ("ck_t", "a7"), ("dq0", "b11"))]
            + [f"{n}_die1_{p}_t1" for n, p in
               (("sa0", "1310"), ("sa1", "1402"), ("ck_t", "988"), ("dq0", "77"))],
        }
        for want, names in layouts.items():
            found, regex = auto_regex(names)
            self.assertEqual(found, want)
            maps = parse_names(names, regex, {})
            self.assertEqual({m.loc for m in maps} - {"U1", "U1100", "U2", "U3", "bga", "die1"}, set(), want)
            self.assertTrue(all(m.net.startswith(("DQ", "WCK", "sa", "ck_t", "dq0")) for m in maps), want)
            self.assertTrue(all(m.loc for m in maps), want)
        maps = parse_names(layouts["<side>_<x>_<net>"], auto_regex(layouts["<side>_<x>_<net>"])[1], {})
        self.assertEqual((maps[6].net, maps[6].loc), ("WCK0_t", "U1"))
        self.assertEqual(auto_regex([f"P{i}" for i in range(1, 9)])[0], "<net> only")
        names = layouts["<net>_<side>_<x>_<x>"]
        maps = parse_names(names, auto_regex(names)[1], {})
        self.assertEqual([(m.net, m.loc) for m in maps[:3]], [("sa0", "bga"), ("sa1", "bga"), ("ck_t", "bga")])
        self.assertEqual((maps[4].net, maps[4].loc), ("sa0", "die1"))

    def test_positional_helpers(self):
        self.assertEqual(positional_locations(4, "halves", "A", "B"), ["A", "A", "B", "B"])
        self.assertEqual(positional_locations(4, "alternate", "A", "B"), ["A", "B", "A", "B"])
        self.assertEqual(positional_nets(4, "halves", ["x", "y"]), ["x", "y", "x", "y"])
        self.assertEqual(positional_nets(4, "alternate", ["x", "y"]), ["x", "x", "y", "y"])
        with self.assertRaises(ValueError):
            positional_nets(4, "halves", ["x", "y", "z"])


class AnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net, _ = fx.channel(1.0)
        cls.p = project_for({"A": cls.net})
        cls.a = Analysis(cls.p, {"A": cls.net}).build()
        cls.idx = {nm: i for i, nm in enumerate(cls.net.port_names)}

    def test_power_and_nc_are_terminated_not_analysed(self):
        nets = {k.victim for k in self.a.keys("A")}
        self.assertNotIn("VDDQ", nets)
        self.assertNotIn("NC1", nets)
        self.assertIn("DQ0", nets)

    def test_items_index_the_right_entries(self):
        # With POWER shorted and NC open the network differs from the raw file,
        # so rebuild without loads to compare against raw S directly.
        p = project_for({"A": self.net}, terms=[])
        a = Analysis(p, {"A": self.net}).build()
        s2 = np.abs(self.net.s) ** 2
        i = self.idx

        def db(x):  # the tool floors curves at -300 dB
            return np.maximum(10 * np.log10(np.maximum(x, 1e-300)), -300.0)

        checks = [
            (Key("WRITE", "IL", "DRAM", "DQ3", "", "SoC"), s2[:, i["DQ3_DRAM"], i["DQ3_SoC"]]),
            (Key("WRITE", "RL", "SoC", "DQ3"), s2[:, i["DQ3_SoC"], i["DQ3_SoC"]]),
            (Key("WRITE", "XT", "DRAM", "DQ3", "DQ2", "SoC"), s2[:, i["DQ3_DRAM"], i["DQ2_SoC"]]),
            (Key("WRITE", "XT", "DRAM", "DQ3", "RDQS0_t", "DRAM"),
             s2[:, i["DQ3_DRAM"], i["RDQS0_t_DRAM"]]),
            (Key("READ", "XT", "SoC", "DQ3", "CA0", "SoC"), s2[:, i["DQ3_SoC"], i["CA0_SoC"]]),
        ]
        for key, ref in checks:
            np.testing.assert_allclose(a.curve("A", key), db(ref), atol=1e-4, err_msg=str(key))
        # WRITE PSXT of DQ3 at DRAM: every other net from where it is driven
        others = [n for n in fx.LP5_NETS if n != "DQ3"]  # VDDQ and NC1 are terminations
        ps = sum(s2[:, i["DQ3_DRAM"], i[f"{n}_{'DRAM' if n.startswith('RDQS') else 'SoC'}"]]
                 for n in others)
        np.testing.assert_allclose(a.curve("A", Key("WRITE", "PSXT", "DRAM", "DQ3")), db(ps), atol=1e-4)
        self.assertFalse([k for k in a.keys("A") if not k.scen])  # no scenario-free curves

    def test_scenarios_classify_next_and_fext_by_driver_location(self):
        a = self.a
        # WRITE: DQ3 received at DRAM; controller-driven nets are FEXT, RDQS is NEXT
        w = {k.aggr: a.xtype(k) for k in a.slot("A", "WRITE", "XT", "DRAM", "DQ3")}
        self.assertEqual(w["DQ2"], "FEXT")
        self.assertEqual(w["CA0"], "FEXT")
        self.assertEqual(w["WCK0_t"], "FEXT")
        self.assertEqual(w["RDQS0_t"], "NEXT")
        # READ: DQ3 received at SoC; DRAM-driven DQ/RDQS are FEXT, CA/CK/WCK are NEXT
        r = {k.aggr: a.xtype(k) for k in a.slot("A", "READ", "XT", "SoC", "DQ3")}
        self.assertEqual(r["DQ2"], "FEXT")
        self.assertEqual(r["RDQS0_c"], "FEXT")
        self.assertEqual(r["CA1"], "NEXT")
        self.assertEqual(r["CK_t"], "NEXT")
        self.assertEqual(r["WCK0_c"], "NEXT")
        self.assertEqual(a.slot("A", "WRITE", "XT", "SoC", "DQ3"), [])

    def test_scenario_sums_are_consistent(self):
        a = self.a

        def p(key):
            return 10 ** (a.curve("A", key) / 10)

        xts = a.slot("A", "WRITE", "XT", "DRAM", "DQ3")
        total = sum(p(k) for k in xts)
        # atol: curves are floored at -300 dB, so sums of floored terms differ there
        tol = dict(rtol=1e-5, atol=1e-25)
        np.testing.assert_allclose(p(Key("WRITE", "PSXT", "DRAM", "DQ3")), total, **tol)
        nxt = sum(p(k) for k in xts if a.xtype(k) == "NEXT")
        np.testing.assert_allclose(p(Key("WRITE", "PSXT_TYPE", "DRAM", "DQ3", "NEXT")), nxt, **tol)

    def test_value_at_interpolates_the_db_curve(self):
        key = Key("WRITE", "IL", "DRAM", "DQ3", "", "SoC")
        f = self.net.freq
        c = self.a.curve("A", key)
        mid = (f[10] + f[11]) / 2
        self.assertAlmostEqual(self.a.value_at("A", key, mid), (c[10] + c[11]) / 2, places=6)
        self.assertAlmostEqual(self.a.value_at("A", key, f[10]), c[10], places=6)
        self.assertTrue(np.isnan(self.a.value_at("A", key, 1e12)))
        self.assertAlmostEqual(self.a.nyquist_hz(key), 4e9)
        self.assertAlmostEqual(self.a.nyquist_hz(Key("WRITE", "RL", "SoC", "CA0")), 1e9)

    def test_every_other_signal_net_is_an_aggressor(self):
        aggr = {k.aggr for k in self.a.slot("A", "WRITE", "XT", "DRAM", "DQ3")}
        self.assertEqual(aggr, set(fx.LP5_NETS) - {"DQ3"})

    def test_terminated_ports_need_no_side(self):
        net, _ = fx.channel(1.0, nets=["DQ0", "DQ1"], power="VDDQ", nc=None)
        p = Project()
        add_model(p, net, "m")
        spec = p.models[0]
        for pm in spec.ports:
            if pm.net == "VDDQ":
                pm.loc = ""  # a rail whose name carries no side
        a = Analysis(p, {"m": net}).build()
        self.assertFalse(any("no net" in m for m in a.messages), a.messages)
        terms = a._base_terms(a.models["m"])
        self.assertEqual([terms[i].type for i, pm in enumerate(spec.ports) if pm.net == "VDDQ"],
                         ["short", "short"])

    def test_sides_only_label_the_crosstalk(self):
        """Without SoC/DRAM in the names the values are the same; XT is just not split."""
        net, _ = fx.channel(1.0, nets=["DQ0", "DQ1", "DQ2"], power=None, nc=None)
        dirs = {n: (DIR_IN if n.endswith("_SoC") else DIR_OUT) for n in net.port_names}

        def build(with_sides):
            p = Project()
            add_model(p, net, "m")
            if not with_sides:
                for pm in p.models[0].ports:
                    pm.loc = ""
                p.sync_locations()
            p.scenarios = [Scenario("W", dict(dirs))]
            return p, Analysis(p, {"m": net}).build()

        p1, a1 = build(True)
        p2, a2 = build(False)
        self.assertEqual(p2.locations, [])
        np.testing.assert_allclose(a2.curve("m", Key("W", "PSXT", "DQ1_DRAM", "DQ1")),
                                   a1.curve("m", Key("W", "PSXT", "DRAM", "DQ1")), atol=1e-9)
        np.testing.assert_allclose(a2.curve("m", Key("W", "IL", "DQ1_DRAM", "DQ1", "", "DQ1_SoC")),
                                   a1.curve("m", Key("W", "IL", "DRAM", "DQ1", "", "SoC")), atol=1e-9)
        self.assertEqual({a1.xtype(k) for k in a1.slot("m", "W", "XT", "DRAM", "DQ1")}, {"FEXT"})
        self.assertEqual({a2.xtype(k) for k in a2.slot("m", "W", "XT", "DQ1_DRAM", "DQ1")}, {"XT"})
        keys = run_filter(a2, FilterSpec(models=["m"], scens=["W"], kinds=["PSXT", "XT"], locs=[],
                                         a_mode="all"))
        self.assertEqual(len([k for k in keys if k.kind == "XT"]), 6)

    def test_labels(self):
        self.assertEqual(label(Key("READ", "IL", "SoC", "DQ3", "", "DRAM")), "READ IL | DQ3 DRAM→SoC")
        self.assertEqual(label(Key("WRITE", "PSXT_TYPE", "DRAM", "DQ3", "NEXT")), "WRITE PSNEXT@DRAM | DQ3")
        self.assertEqual(self.a.label(Key("WRITE", "XT", "DRAM", "DQ3", "RDQS0_t", "DRAM")),
                         "WRITE XT@DRAM | DQ3 ← RDQS0_t (NEXT)")


class MultiDropTests(unittest.TestCase):
    """DQ0..2 go SoC -> DRAM0 and DRAM1; a scenario writes to rank 0 only."""

    @classmethod
    def setUpClass(cls):
        cls.net, cls.yp = fx.channel(1.0, branch=["DQ0", "DQ1", "DQ2"], power=None, nc=None,
                                     nets=["DQ0", "DQ1", "DQ2"])
        p = Project()
        add_model(p, cls.net, "md")
        p.locations = ["SoC", "DRAM0", "DRAM1"]
        both = {n: (DIR_IN if n.endswith("_SoC") else DIR_OUT) for n in cls.net.port_names}
        rank0 = {n: d for n, d in both.items() if not n.endswith("_DRAM1")}
        p.scenarios = [
            Scenario("WR_BOTH", both),
            # rank 0 only: the DRAM1 drop is neither IN nor OUT and takes the idle load
            Scenario("WR_R0", rank0, idle=TermRule(type="open")),
        ]
        cls.p = p
        cls.a = Analysis(p, {"md": cls.net}).build()

    def test_multi_drop_labels(self):
        key = Key("WR_BOTH", "XT", "DRAM1", "DQ1", "DQ0", "SoC")
        self.assertIn(key, set(self.a.keys("md")))
        self.assertEqual(self.a.label(key), "WR_BOTH XT@DRAM1 | DQ1 ← DQ0@SoC (FEXT)")

    def test_several_out_ports(self):
        keys = set(self.a.keys("md"))
        for drop in ("DRAM0", "DRAM1"):
            self.assertIn(Key("WR_BOTH", "PSXT", drop, "DQ1"), keys)
            self.assertIn(Key("WR_BOTH", "IL", drop, "DQ1", "", "SoC"), keys)

    def test_idle_rank_is_opened_in_its_scenario(self):
        keys = set(self.a.keys("md"))
        self.assertNotIn(Key("WR_R0", "PSXT", "DRAM1", "DQ1"), keys)
        il_both = self.a.curve("md", Key("WR_BOTH", "IL", "DRAM0", "DQ1", "", "SoC"))
        il_r0 = self.a.curve("md", Key("WR_R0", "IL", "DRAM0", "DQ1", "", "SoC"))
        self.assertGreater(np.max(np.abs(il_both - il_r0)), 0.1)
        # independent check: open the DRAM1 ports in the nodal picture
        names = self.net.port_names
        drop = [i for i, nm in enumerate(names) if nm.endswith("_DRAM1")]
        keep = [i for i in range(len(names)) if i not in drop]
        yr = fx.kron(self.yp, keep)
        s = y_to_s(yr, np.full(len(keep), fx.Z0))
        kn = [names[i] for i in keep]
        ref = 20 * np.log10(np.abs(s[:, kn.index("DQ1_DRAM0"), kn.index("DQ1_SoC")]))
        np.testing.assert_allclose(il_r0, ref, atol=1e-3)


class ProjectFileTests(unittest.TestCase):
    def test_json_round_trip(self):
        net, _ = fx.channel(1.0, nets=["DQ0", "DQ1"], power=None, nc=None)
        with tempfile.TemporaryDirectory() as tmp:
            snp = write_touchstone(net, os.path.join(tmp, "m.s4p"))
            p = project_for({"m": read_touchstone(snp)})
            p.net_gbps["DQ1"] = 2.0
            p.set_port_role("DQ1_DRAM", ROLE_TERM)
            p.set_port_load("DQ1_DRAM", TermRule(type="rc_parallel", r=40, c=1e-12))
            p.scenarios[0].idle = TermRule(type="r", r=48.0)
            p.set_port_dir(p.scenarios[1], "DQ0_SoC", DIR_OUT)
            p.presets["mine"] = FilterSpec(kinds=["IL"]).to_dict()
            path = os.path.join(tmp, "proj.json")
            p.save(path)
            with open(path) as fh:
                raw = json.load(fh)
            self.assertEqual(raw["models"][0]["path"], "m.s4p")  # stored relative
            q = Project.load(path)
            self.assertEqual(q.to_dict(), p.to_dict())
            self.assertEqual(q.models[0].path, os.path.join(tmp, "m.s4p"))
            t = q.load_of_port("DQ1_DRAM")
            self.assertEqual((t.type, t.r, t.c), ("rc_parallel", 40.0, 1e-12))
            self.assertEqual((q.scenarios[0].idle.type, q.scenarios[0].idle.r), ("r", 48.0))
            self.assertEqual(q.role_of_port("DQ1_DRAM"), ROLE_TERM)
            self.assertEqual(q.scenarios[1].ports["DQ0_SoC"], DIR_OUT)

    def _two_port_project(self):
        p = Project()
        m = ModelSpec(path="", alias="m")
        m.port_names = ["DQ0_SoC", "DQ0_DRAM", "DQ7_SoC", "DQ7_DRAM", "VDDQ_SoC", "NC1_DRAM", "VDD_CORE"]
        m.ports = [PortMap("DQ0", "SoC"), PortMap("DQ0", "DRAM"), PortMap("DQ7", "SoC"),
                   PortMap("DQ7", "DRAM"), PortMap("VDDQ", "SoC"), PortMap("NC1", "DRAM"),
                   PortMap("VDD", "CORE")]
        p.models.append(m)
        p.sync_locations()
        return p

    def test_port_roles_and_loads(self):
        p = self._two_port_project()
        self.assertEqual(p.role_of_port("DQ0_SoC"), ROLE_SIGNAL)
        self.assertEqual(p.role_of_port("VDDQ_SoC"), ROLE_TERM)
        self.assertEqual(p.load_of_port("VDDQ_SoC").type, "short")
        self.assertEqual(p.load_of_port("NC1_DRAM").type, "open")
        self.assertEqual(p.locations, ["SoC", "DRAM"])  # a rail's CORE token is not a side
        p.set_port_role("DQ7_DRAM", ROLE_TERM)
        self.assertEqual(p.port_role, {"DQ7_DRAM": ROLE_TERM})
        self.assertEqual(p.load_of_port("DQ7_DRAM").type, "z0")
        p.set_port_load("DQ7_DRAM", TermRule(type="r", r=40.0))
        self.assertEqual(p.load_of_port("DQ7_DRAM").r, 40.0)
        p.clear_port_load("DQ7_DRAM")
        self.assertEqual(p.load_of_port("DQ7_DRAM").type, "z0")
        p.set_port_role("DQ7_DRAM", ROLE_SIGNAL)  # back to the default: nothing stored
        self.assertEqual(p.port_role, {})
        self.assertEqual(sorted(p.signal_nets()), ["DQ0", "DQ7"])
        self.assertEqual(p.port_info("DQ7_DRAM"), ("DQ7", "DRAM"))

    def test_scenario_ports(self):
        p = self._two_port_project()
        s = default_scenario(p)
        self.assertTrue(is_untouched_default(p, s))
        self.assertEqual(s.ports, {"DQ0_SoC": DIR_IN, "DQ0_DRAM": DIR_OUT,
                                   "DQ7_SoC": DIR_IN, "DQ7_DRAM": DIR_OUT})
        p.scenarios = [s]
        p.set_port_role("DQ7_DRAM", ROLE_TERM)
        refresh_auto_scenarios(p)  # untouched: follows the roles
        self.assertNotIn("DQ7_DRAM", s.ports)
        p.set_port_dir(s, "DQ0_SoC", DIR_OUT)
        p.set_port_dir(s, "DQ0_DRAM", DIR_IN)
        p.set_port_dir(s, "DQ7_SoC", "")
        self.assertFalse(s.auto)
        refresh_auto_scenarios(p)  # edited: left alone
        self.assertEqual(s.ports, {"DQ0_SoC": DIR_OUT, "DQ0_DRAM": DIR_IN})



class SelectTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        a_net, _ = fx.channel(1.0)
        b_net, _ = fx.channel(0.6)
        cls.p = project_for({"revA": a_net, "revB": b_net})
        cls.a = Analysis(cls.p, {"revA": a_net, "revB": b_net}).build()

    def _spec(self, **kw):
        spec = default_spec(self.a)
        for k, v in kw.items():
            setattr(spec, k, v)
        return spec

    def test_default_has_no_per_aggressor_curves(self):
        keys = run_filter(self.a, default_spec(self.a))
        self.assertTrue(keys)
        self.assertFalse(any(k.kind == "XT" for k in keys))

    def test_worst_k_threshold_and_patterns(self):
        spec = self._spec(kinds=["XT"], scens=["WRITE"], v_pattern="DQ3", a_mode="topk", a_k=2)
        keys = run_filter(self.a, spec)
        self.assertEqual(len(keys), 2)
        self.assertEqual({k.aggr for k in keys}, {"DQ2", "DQ4"})
        spec.a_mode = "all"
        n_all = len(run_filter(self.a, spec))
        spec.a_mode, spec.a_threshold = "threshold", -45.0
        thr = run_filter(self.a, spec)
        self.assertTrue(0 < len(thr) < n_all)
        spec.a_mode = "none"
        self.assertEqual(run_filter(self.a, spec), [])
        spec.a_mode, spec.a_pattern = "all", "CA*"
        self.assertTrue(all(k.aggr.startswith("CA") for k in run_filter(self.a, spec)))

    def test_manual_add_and_remove(self):
        spec = self._spec(kinds=["IL"], v_pattern="DQ0")
        keys = run_filter(self.a, spec)
        self.assertEqual(len(keys), 2)  # WRITE + READ
        extra = Key("WRITE", "XT", "DRAM", "DQ0", "DQ1", "SoC")
        spec.add_key(extra)
        spec.remove_key(keys[0])
        out = run_filter(self.a, spec)
        self.assertIn(extra, out)
        self.assertNotIn(keys[0], out)
        again = FilterSpec.from_dict(json.loads(json.dumps(spec.to_dict())))
        self.assertEqual(run_filter(self.a, again), out)

    def test_matrix_and_breakdown(self):
        mx = matrix(self.a, "revA", "READ", "XT", "SoC")
        self.assertEqual(len(mx.victims), 11)  # received at SoC in READ: DQ0-7, DMI0, RDQS0_t/c
        r, c = mx.victims.index("DQ3"), mx.aggressors.index("DQ2")
        self.assertEqual(mx.keys[r][c], Key("READ", "XT", "SoC", "DQ3", "DQ2", "DRAM"))
        self.assertIsNone(mx.keys[r][mx.aggressors.index("DQ3")])
        rows, total, f = breakdown(self.a, "revA", "WRITE", "DQ3", "DRAM")
        self.assertAlmostEqual(sum(x.share for x in rows), 1.0, places=9)
        self.assertAlmostEqual(rows[-1].cumulative, 1.0, places=9)
        self.assertEqual({rows[0].name, rows[1].name}, {"DQ2", "DQ4"})
        self.assertAlmostEqual(f, 4e9)
        psxt = self.a.value_at_nyquist("revA", Key("WRITE", "PSXT", "DRAM", "DQ3"))
        self.assertAlmostEqual(total, psxt, delta=0.05)


class ExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        a_net, _ = fx.channel(1.0)
        b_net, _ = fx.channel(0.6)
        cls.paths = [write_touchstone(a_net, os.path.join(cls.tmp.name, "revA.s41p")),
                     write_touchstone(b_net, os.path.join(cls.tmp.name, "revB.s41p"))]
        p = project_for({"revA": read_touchstone(cls.paths[0]), "revB": read_touchstone(cls.paths[1])})
        cls.p = p
        cls.a = Analysis(p, {m.alias: read_touchstone(m.path) for m in p.models}).build()
        cls.keys = run_filter(cls.a, FilterSpec(
            models=["revA", "revB"], scens=["WRITE", "READ"], kinds=["IL", "PSXT"], locs=["SoC", "DRAM"],
            v_pattern="DQ[0-1]"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_extract_and_csv(self):
        header, rows = export.extract_table(self.a, self.keys, ["revA", "revB"], [2e9, 4e9, 1e12])
        self.assertEqual(len(rows), 2 * len(self.keys))
        self.assertEqual(header[-3:], ["dB@2GHz", "dB@4GHz", "dB@1000GHz"])
        path = export.write_csv(os.path.join(self.tmp.name, "v.csv"), header, rows)
        with open(path, encoding="utf-8-sig") as fh:
            back = list(csv.reader(fh))
        self.assertEqual(back[0], header)
        self.assertEqual(back[1][-1], "")  # out of range -> blank
        nyq = header.index("dB@nyquist")
        self.assertEqual(float(back[1][nyq]), round(self.a.value_at_nyquist(back[1][0], self.keys[0]), 3))

    def test_html_contains_data_and_plotly(self):
        path = export.write_html(os.path.join(self.tmp.name, "r.html"), self.a, self.keys,
                                 ["revA", "revB"], ["metric", "model"], title="T <1>")
        with open(path, encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn("<title>T &lt;1&gt;</title>", page)
        self.assertIn("plotly.js v2", page)
        # clean view for screenshots: a button, Esc / C, and the same for printing
        self.assertIn('id="cleanview"', page)
        self.assertIn("body.cx-clean .bar", page)
        self.assertIn("@media print", page)
        # cursors: per plot and for the selected plots, saved with the layout, CSV export
        for bit in ('id="sel-cadd"', 'id="sel-cexp"', 'class="cx-cur"', "cursors: p.cursors.slice()",
                    "function hookCursorDrag", "_cursors.csv", "body.cx-clean .cx-cvt", "openCursorTables",
                    # sheets, plots moved / copied between them, traces moved / copied between plots
                    'id="tabs"', 'id="sel-copyto"', 'id="sel-moveto"', "function sendPanes", "function sendTraces",
                    'class="cx-bcopy"', 'class="cx-bmove"', "sheets: S.sheets.map",
                    # make plots from the listed curves, chips "only this", model name parts
                    'id="mk-go"', 'id="mk-color"', "function makePlots", "Model part ", "dblclick",
                    # picks (search, pick, ... add / remove all at once), model names
                    'id="pick-add"', 'id="pick-in"', 'id="pick-out"', 'id="mk-src"', 'id="mnames"', "mnames: S.mnames"):
            self.assertIn(bit, page)
        m = re.search(r'<script type="application/json" id="data">(.*?)</script>', page, re.S)
        data = json.loads(m.group(1))
        self.assertEqual([x["alias"] for x in data["models"]], ["revA", "revB"])
        self.assertEqual(data["facets"], ["Scenario", "Metric", "Observed at", "Net group", "Channel"])
        self.assertTrue(all(len(k["g"]) == 5 for k in data["keys"]))
        # the windows it opens with: (IL, PSXT) x (WRITE, READ) x 2 models
        self.assertEqual(len(data["panes"]), 8)
        self.assertEqual(sum(len(p["items"]) for p in data["panes"]), 2 * len(self.keys))
        # every curve of both models is in the page, not just the selection
        n_all = len(set(self.a.keys("revA")) | set(self.a.keys("revB")))
        self.assertEqual(len(data["keys"]), n_all)
        self.assertGreater(n_all, len(self.keys))
        self.assertEqual(len(data["series"]), len(self.a.keys("revA")) + len(self.a.keys("revB")))
        ids = {d["id"] for d in data["keys"]}
        for p in data["panes"]:
            for sid in p["items"]:
                self.assertIn(sid.split("|", 1)[1], ids)
        # y is int16 of dB x 100, x float32 GHz: decode and compare
        import base64
        k, m, xi, b64 = data["series"][0]
        key = next(kk for kk in self.a.keys(data["models"][m]["alias"])
                   if export.key_id(kk) == data["keys"][k]["id"])
        y = np.frombuffer(base64.b64decode(b64), dtype="<i2") / 100.0
        ref = self.a.curve(data["models"][m]["alias"], key)
        np.testing.assert_allclose(y, ref, atol=0.006)
        x = np.frombuffer(base64.b64decode(data["xs"][xi]), dtype="<f4")
        self.assertEqual(len(x), len(y))
        # only the selection, when asked
        small = export.build_report(self.a, self.keys, ["revA", "revB"], include_all=False)
        self.assertEqual(len(small["keys"]), len(self.keys))

    def test_cli(self):
        proj = os.path.join(self.tmp.name, "p.json")
        self.p.presets["dq"] = FilterSpec(
            models=["revA", "revB"], scens=["WRITE"], kinds=["PSXT", "XT"], locs=["DRAM"],
            v_pattern="DQ3", a_mode="topk", a_k=2).to_dict()
        self.p.save(proj)
        html = os.path.join(self.tmp.name, "cli.html")
        out = os.path.join(self.tmp.name, "cli.csv")
        import contextlib
        import io

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli_main([proj, "--preset", "dq", "--html", html, "--csv", out,
                             "--freqs", "1, 2 GHz", "--split", "metric", "--list"])
        self.assertEqual(code, 0, buf.getvalue())
        self.assertIn("3 curve(s) selected", buf.getvalue())
        self.assertTrue(os.path.getsize(html) > 1_000_000)
        with open(out, encoding="utf-8-sig") as fh:
            self.assertEqual(len(list(csv.reader(fh))), 1 + 3 * 2)
        with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli_main([proj, "--preset", "nope"]), 2)


if __name__ == "__main__":
    unittest.main()
