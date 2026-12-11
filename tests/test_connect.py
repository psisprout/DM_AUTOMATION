"""Connecting networks (package + board): math, grids, impedance, project round trip."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt.analysis import Analysis  # noqa: E402
from chanxt.connect import auto_pairs, join, match_pairs, net_groups, net_keys, renormalize, resample  # noqa: E402
from chanxt.project import Project  # noqa: E402
from chanxt.touchstone import Network, read_touchstone, s_to_z, write_touchstone, y_to_s, z_to_s  # noqa: E402
from chanxt.workflow import add_combined, add_model, load_networks, users_of  # noqa: E402
from tests import make_fixtures as fx  # noqa: E402


def rc_y(freq, n, seed):
    """A passive n-node RLC-ish admittance matrix (F, n, n)."""
    rng = np.random.default_rng(seed)
    w = 2 * np.pi * freq
    y = np.zeros((len(freq), n, n), dtype=complex)

    def branch(a, b, adm):
        y[:, a, a] += adm
        if b is None:
            return
        y[:, b, b] += adm
        y[:, a, b] -= adm
        y[:, b, a] -= adm

    for i in range(n):
        branch(i, None, 1 / 500.0 + 1j * w * rng.uniform(0.05, 0.3) * 1e-12)
        for j in range(i + 1, n):
            r, l_ = rng.uniform(0.5, 5), rng.uniform(0.1, 1.0) * 1e-9
            branch(i, j, 1 / (r + 1j * w * l_) * (0.2 if (j - i) > 1 else 1.0))
    return y


def net_from_y(freq, y, names, z0=50.0):
    zz = np.full(len(names), z0)
    return Network(freq=freq, s=y_to_s(y, zz), z0=zz, port_names=list(names))


class Math(unittest.TestCase):
    def setUp(self):
        self.f = np.linspace(1e8, 10e9, 61)
        self.ya = rc_y(self.f, 4, 1)
        self.yb = rc_y(self.f, 3, 2)

    def nodal(self, f, ya, yb, pairs):
        """Merge nodes of A and B (pairs of (a node, b node)), keep the rest."""
        na, nb = ya.shape[-1], yb.shape[-1]
        y = np.zeros((len(f), na + nb, na + nb), dtype=complex)
        y[:, :na, :na] = ya
        y[:, na:, na:] = yb
        # incidence: node k -> merged node
        merged = {}
        for a, b in pairs:
            merged[na + b] = a
        cols = [k for k in range(na + nb) if k not in merged]
        m = np.zeros((na + nb, len(cols)))
        for k in range(na + nb):
            m[k, cols.index(merged.get(k, k))] = 1.0
        ym = m.T @ y @ m
        internal = [cols.index(a) for a, _ in pairs]
        keep = [i for i in range(len(cols)) if i not in internal]
        return fx.kron(ym, keep)

    def test_roundtrip_and_renormalize(self):
        net = net_from_y(self.f, self.ya, list("abcd"))
        z = s_to_z(net.s, net.z0)
        np.testing.assert_allclose(z, np.linalg.inv(self.ya), rtol=1e-8, atol=1e-8)
        np.testing.assert_allclose(z_to_s(z, net.z0), net.s, atol=1e-10)
        r = renormalize(net, 30.0)
        np.testing.assert_allclose(r.s, y_to_s(self.ya, np.full(4, 30.0)), atol=1e-10)
        self.assertIs(renormalize(net, 50.0), net)

    def test_join_matches_nodal_merge(self):
        a = net_from_y(self.f, self.ya, ["A0", "A1", "A2", "A3"])
        b = net_from_y(self.f, self.yb, ["B0", "B1", "B2"])
        pairs = [(2, 0), (3, 1)]
        joined, rep = join([a, b], ["pkg", "brd"], [(0, 2, 1, 0), (0, 3, 1, 1)])
        self.assertEqual(joined.port_names, ["A0", "A1", "B2"])
        ref = y_to_s(self.nodal(self.f, self.ya, self.yb, pairs), np.full(3, 50.0))
        np.testing.assert_allclose(joined.s, ref, atol=1e-9)
        self.assertEqual(rep.lines(), [])
        # connecting in the other direction (b, a) gives the same network
        j2, _ = join([a, b], ["pkg", "brd"], [(1, 0, 0, 2), (1, 1, 0, 3)])
        np.testing.assert_allclose(j2.s, joined.s, atol=1e-12)

    def test_three_networks_in_a_chain(self):
        yc = rc_y(self.f, 2, 3)
        a = net_from_y(self.f, self.ya, ["A0", "A1", "A2", "A3"])
        b = net_from_y(self.f, self.yb, ["B0", "B1", "B2"])
        c = net_from_y(self.f, yc, ["C0", "C1"])
        joined, _ = join([a, b, c], ["a", "b", "c"], [(0, 3, 1, 0), (1, 2, 2, 0)])
        # two steps: (a + b) then + c
        ab, _ = join([a, b], ["a", "b"], [(0, 3, 1, 0)])
        abc, _ = join([ab, c], ["ab", "c"], [(0, ab.port_names.index("B2"), 1, 0)])
        self.assertEqual(joined.port_names, abc.port_names)
        np.testing.assert_allclose(joined.s, abc.s, atol=1e-9)

    def test_other_grid_and_impedance(self):
        a = net_from_y(self.f, self.ya, ["A0", "A1", "A2", "A3"])
        fb = np.linspace(0.5e8, 12e9, 400)  # wider and finer
        b = net_from_y(fb, rc_y(fb, 3, 2), ["B0", "B1", "B2"], z0=40.0)
        joined, rep = join([a, b], ["pkg", "brd"], [(0, 2, 1, 0), (0, 3, 1, 1)])
        ref = y_to_s(self.nodal(self.f, self.ya, self.yb, [(2, 0), (3, 1)]), np.full(3, 50.0))
        self.assertTrue(np.allclose(joined.freq, self.f))
        self.assertLess(np.abs(joined.s - ref).max(), 2e-3)
        self.assertEqual(rep.freq_interpolated, ["brd"])
        self.assertEqual(rep.renormalized, ["brd"])
        # a narrower second file trims the first file's points
        fc = np.linspace(2e9, 8e9, 50)
        c = net_from_y(fc, rc_y(fc, 3, 2), ["B0", "B1", "B2"])
        j2, rep2 = join([a, c], ["pkg", "brd"], [(0, 2, 1, 0)])
        self.assertGreaterEqual(j2.freq[0], 2e9)
        self.assertLessEqual(j2.freq[-1], 8e9)
        self.assertGreater(rep2.dropped_points, 0)

    def test_resample_keeps_phase(self):
        a = net_from_y(self.f, self.ya, list("abcd"))
        back = resample(resample(a, np.linspace(1e8, 10e9, 241)), self.f)
        self.assertLess(np.abs(back.s - a.s).max(), 2e-3)

    def test_errors_and_names(self):
        a = net_from_y(self.f, self.ya, ["X", "A1", "A2", "A3"])
        b = net_from_y(self.f, self.yb, ["X", "B1", "B2"])
        with self.assertRaises(ValueError):
            join([a, b], ["a", "b"], [(0, 1, 1, 1), (0, 1, 1, 2)])  # A1 twice
        joined, rep = join([a, b], ["a", "b"], [(0, 1, 1, 1)])
        self.assertIn("X~a", joined.port_names)
        self.assertIn("X~b", joined.port_names)
        self.assertTrue(rep.renamed)

    def test_auto_pairs(self):
        pkg = [("DQ0_bga", "DQ0", "bga"), ("DQ0_die", "DQ0", "die"), ("DQ1_bga", "DQ1", "bga"),
               ("VSS_bga_1", "VSS", "bga"), ("VSS_bga_2", "VSS", "bga")]
        brd = [("DQ1_U1", "DQ1", "U1"), ("DQ0_U1", "DQ0", "U1"), ("DQ0_U2", "DQ0", "U2"),
               ("VSS_U1_a", "VSS", "U1"), ("VSS_U1_b", "VSS", "U1")]
        self.assertEqual(auto_pairs(pkg, "bga", brd, "U1"),
                         [("DQ0_bga", "DQ0_U1"), ("DQ1_bga", "DQ1_U1"),
                          ("VSS_bga_1", "VSS_U1_a"), ("VSS_bga_2", "VSS_U1_b")])


class SimilarNames(unittest.TestCase):
    def pairs(self, a, b):
        pa = [(n, n, "x") for n in a]
        pb = [(n, n, "y") for n in b]
        return {x: (y, sc, tie) for x, y, sc, tie in match_pairs(pa, "x", pb, "y")}

    def test_differential_spellings(self):
        # swck/swckb - wck_t/wck_c - wck_p/wck_n - pwck/nwck are the same pair
        pkg = ["swck0", "swckb0", "pwck1", "nwck1", "wck2_t", "wck2_c", "sdqs_t0", "sdqs_c0"]
        brd = ["lp5x_wck0_t", "lp5x_wck0_n", "WCK1_T", "WCK1_C", "wck2_p", "wck2_n",
               "lp5x_dqs0_t", "lp5x_dqs0_c"]
        got = self.pairs(pkg, brd)
        self.assertEqual({k: v[0] for k, v in got.items()}, dict(zip(pkg, brd)))
        self.assertTrue(all(0.6 < v[1] < 1.0 and not v[2] for v in got.values()))
        k = net_keys(["swck0", "swckb0"])
        self.assertEqual((k["swck0"].pol, k["swckb0"].pol, k["swckb0"].index), ("+", "-", 0))

    def test_prefixes_channels_and_synonyms(self):
        got = self.pairs(["sdq0", "sdq15", "cha_dq3", "chb_dq3", "clk", "clk_b", "sreset_n", "cs0"],
                         ["lp5x_dq15", "lp5x_dq0", "DQ3_B", "DQ3_A", "ck_t", "ck_c", "lp5x_reset_n",
                          "cs0_n"])
        self.assertEqual(got["sdq0"][0], "lp5x_dq0")
        self.assertEqual(got["sdq15"][0], "lp5x_dq15")
        self.assertEqual(got["cha_dq3"][0], "DQ3_A")
        self.assertEqual(got["chb_dq3"][0], "DQ3_B")
        self.assertEqual(got["clk"][0], "ck_t")
        self.assertEqual(got["clk_b"][0], "ck_c")
        self.assertEqual(got["sreset_n"][0], "lp5x_reset_n")  # 5 of lp5x is not an index
        self.assertEqual(got["cs0"][0], "cs0_n")  # a lone _n is active low, not a leg

    def test_look_alikes_stay_apart(self):
        got = self.pairs(["dq7", "ck0", "ca1", "dq3", "wck0_t", "dqs1"],
                         ["dqs7_t", "cke0", "cab1", "dq4", "wck0_c", "dqs1_c"])
        self.assertEqual(got, {})

    def test_exact_first(self):
        got = self.pairs(["DQ0", "sdq0"], ["dq0", "lp5x_dq0"])
        self.assertEqual(got["DQ0"], ("dq0", 1.0, False))
        self.assertEqual(got["sdq0"][0], "lp5x_dq0")
        # exact only when asked
        pa = [("sdq0", "sdq0", "x")]
        pb = [("lp5x_dq0", "lp5x_dq0", "y")]
        self.assertEqual(auto_pairs(pa, "x", pb, "y"), [])
        self.assertEqual(auto_pairs(pa, "x", pb, "y", similar=True), [("sdq0", "lp5x_dq0")])

    def test_ties_are_flagged(self):
        got = self.pairs(["dq3"], ["DQ3_A", "DQ3_B"])
        self.assertTrue(got["dq3"][2])


class NetGroups(unittest.TestCase):
    """Net group / channel of a net name, for the report's filters and plot splits."""

    def test_groups_and_channels(self):
        want = {
            "LP5X_DQ0_A": ("DQ", "A"), "LP5X_DM0_B": ("DM", "B"), "LP5X_DQS0_T_A": ("DQS", "A"),
            "LP5X_WCK0_C_A": ("WCK", "A"), "LP5X_CA3_A": ("CA", "A"), "LP5X_CK_T_A": ("CK", "A"),
            "CHA_DQ3": ("DQ", "A"), "CHB_DQ3": ("DQ", "B"), "CH1_DM0": ("DM", "1"), "DQ12_CH2": ("DQ", "2"),
            "swck0": ("WCK", ""), "swckb0": ("WCK", ""), "pwck1": ("WCK", ""), "nwck1": ("WCK", ""),
            "DQ3": ("DQ", ""), "RDQS0_t": ("RDQS", ""), "RESET_n": ("RESET", ""),
        }
        got = net_groups(list(want))
        for name, g in want.items():
            self.assertEqual(got[name], g, name)


class Workflow(unittest.TestCase):
    def test_project_round_trip(self):
        f = np.linspace(1e8, 10e9, 41)
        nets_ = ["DQ0", "DQ1"]
        pkg = net_from_y(f, rc_y(f, 4, 5), [f"{n}_{s}" for s in ("die", "bga") for n in nets_])
        brd = net_from_y(f, rc_y(f, 4, 6), [f"{n}_{s}" for s in ("ball", "dram") for n in nets_])
        with tempfile.TemporaryDirectory() as tmp:
            for net, nm in ((pkg, "pkg.s4p"), (brd, "brd.s4p")):
                net.path = os.path.join(tmp, nm)
                write_touchstone(net, net.path)
            p = Project()
            networks = {}
            for net, alias in ((pkg, "pkg"), (brd, "brd")):
                add_model(p, net, alias)
                networks[alias] = net
            links = [["pkg", f"{n}_bga", "brd", f"{n}_ball"] for n in nets_]
            spec, net, _ = add_combined(p, networks, "pkg+brd", ["pkg", "brd"], links)
            self.assertEqual(net.port_names, ["DQ0_die", "DQ1_die", "DQ0_dram", "DQ1_dram"])
            self.assertEqual(users_of(p, "pkg"), ["pkg+brd"])
            for m in p.models[:2]:
                m.analyse = False
            self.assertEqual(p.port_names(), net.port_names)
            path = os.path.join(tmp, "proj.json")
            p.save(path)
            q = Project.load(path)
            self.assertEqual(q.models[2].parts, ["pkg", "brd"])
            self.assertEqual(q.models[2].links, links)
            self.assertFalse(q.models[0].analyse)
            problems = []
            loaded = load_networks(q, log=lambda *_: None, problems=problems)
            self.assertEqual(problems, [])
            np.testing.assert_allclose(loaded["pkg+brd"].s, net.s, atol=1e-6)
            q.scenarios = []
            from chanxt.project import default_scenario
            q.scenarios.append(default_scenario(q))
            a = Analysis(q, loaded).build()
            self.assertEqual(list(a.models), ["pkg+brd"])
            self.assertTrue(any(k.kind == "IL" for k in a.keys("pkg+brd")))


if __name__ == "__main__":
    unittest.main()


class DiagramAndMapping(unittest.TestCase):
    def setUp(self):
        from chanxt.project import default_scenario

        f = np.linspace(1e8, 1e10, 11)
        nets_ = ["DQ0", "DQ1", "DQS0_t", "DQS0_c"]
        pkg_names = [f"{n}_{s}" for s in ("die", "bga") for n in nets_] + [
            f"VSS_bga_{i}" for i in range(1, 41)] + ["NC1_bga"]
        brd_names = [f"{n}_{s}" for s in ("ball", "dram") for n in nets_] + [
            f"VSS_ball_{i}" for i in range(1, 41)]
        self.pkg = net_from_y(f, rc_y(f, len(pkg_names), 1), pkg_names)
        self.brd = net_from_y(f, rc_y(f, len(brd_names), 2), brd_names)
        self.p = Project()
        self.N = {"pkg": self.pkg, "brd": self.brd}
        for a, n in self.N.items():
            add_model(self.p, n, a)
        self.nets_ = nets_
        self.default_scenario = default_scenario

    def test_numbered_power_balls_do_not_break_side_detection(self):
        from chanxt.diagram import ports_of

        got = dict((n, (net, side)) for n, net, side in ports_of(self.p, "pkg", self.N))
        self.assertEqual(got["DQ0_die"], ("DQ0", "die"))
        self.assertEqual(got["DQS0_t_bga"], ("DQS0_t", "bga"))
        self.assertEqual(got["VSS_bga_17"], ("VSS", "bga"))  # re-read: a real side in it
        brd = dict((n, (net, side)) for n, net, side in ports_of(self.p, "brd", self.N))
        pairs = match_pairs([(n, *brd[n]) for n in brd], "ball",
                            [(n, *got[n]) for n in got], "bga", similar=False)
        self.assertEqual(len(pairs), 4 + 40)  # VSS balls pair in file order too

    def test_diagram(self):
        from chanxt import diagram

        links = [["pkg", f"{n}_bga", "brd", f"{n}_ball"] for n in self.nets_ if n != "DQ1"]
        spec, net, _ = add_combined(self.p, self.N, "ch", ["pkg", "brd"], links)
        for m in self.p.models[:2]:
            m.analyse = False
        self.p.scenarios = [self.default_scenario(self.p)]
        d = diagram.for_model(self.p, self.N, "ch", self.p.scenarios[0])
        by = {(p.part, p.name): p for p in d.ports}
        # DQ0 runs die -> bga -> ball -> dram on one row
        row = {by[(0, "DQ0_die")].y, by[(0, "DQ0_bga")].y, by[(1, "DQ0_ball")].y, by[(1, "DQ0_dram")].y}
        self.assertEqual(len(row), 1)
        self.assertEqual(by[(0, "DQ0_die")].edge, "L")
        self.assertEqual(by[(1, "DQ0_dram")].edge, "R")
        # DQ1 was not connected: both inner ends are red, on the same row
        self.assertEqual(by[(0, "DQ1_bga")].status, "dangling")
        self.assertEqual(by[(1, "DQ1_ball")].status, "dangling")
        self.assertEqual(by[(0, "DQ1_bga")].y, by[(1, "DQ1_ball")].y)
        # unconnected power balls face the board: red, shorted (their default load)
        self.assertEqual(by[(0, "VSS_bga_3")].status, "dangling")
        self.assertIn("Short", by[(0, "VSS_bga_3")].text)
        self.assertEqual(by[(0, "NC1_bga")].text, "not connected → Open")
        # the outer ends say what the scenario does with them
        self.assertIn(by[(0, "DQ0_die")].text, ("IN", "OUT"))
        self.assertEqual(d.counts["connections"], 3)
        svg = diagram.to_svg(d)
        self.assertTrue(svg.startswith("<svg") and "not connected" in svg)
        # a single model: its own ports, sides left and right, no wires
        one = diagram.for_model(self.p, self.N, "brd")
        self.assertEqual((len(one.boxes), len(one.wires)), (1, 0))
        self.assertEqual({p.edge for p in one.ports if p.name.endswith("_dram")}, {"R"})
        self.assertEqual({p.edge for p in one.ports if p.name.endswith("_ball")}, {"L"})


class JoinedPortMap(unittest.TestCase):
    """Package names and board names mix in a joined model: keep each part's map."""

    def setUp(self):
        f = np.linspace(1e8, 1e10, 11)
        self.bnets = ["DQ0", "DQ1", "DM0", "DM1", "WCK0_P", "WCK0_N"]
        pk = [f"sa{k}_die1_{1310 + k}_t1" for k in range(6)] + [f"sa{k}_bga_n{30 + k}_t1" for k in range(6)]
        bd = [f"U1_A{k}_{n}" for k, n in enumerate(self.bnets)] + [
            f"U1100_B{k}_{n}" for k, n in enumerate(self.bnets)]
        self.N = {"pkg": net_from_y(f, rc_y(f, 12, 1), pk), "brd": net_from_y(f, rc_y(f, 12, 2), bd)}
        self.p = Project()
        for a, n in self.N.items():
            add_model(self.p, n, a)
        self.links = [["pkg", f"sa{k}_bga_n{30 + k}_t1", "brd", f"U1_A{k}_{n}"]
                      for k, n in enumerate(self.bnets)]

    def test_sides_and_nets_come_from_the_parts(self):
        from chanxt.project import auto_parse, default_scenario

        spec, net, _ = add_combined(self.p, self.N, "ch", ["pkg", "brd"], self.links)
        # read again as one list, the mixed names give nonsense sides
        self.assertNotEqual({m.loc for m in auto_parse(net.port_names, {})}, {"die1", "U1100"})
        self.assertEqual({m.loc for m in spec.ports}, {"die1", "U1100"})
        got = dict(zip(net.port_names, spec.ports))
        # the package die port takes the board's net name, so both ends pair up
        self.assertEqual((got["sa2_die1_1312_t1"].net, got["sa2_die1_1312_t1"].loc), ("DM0", "die1"))
        self.assertEqual((got["U1100_B4_WCK0_P"].net, got["U1100_B4_WCK0_P"].loc), ("WCK0_P", "U1100"))
        for m in self.p.models[:2]:
            m.analyse = False
        self.p.sync_locations()
        self.p.scenarios = [default_scenario(self.p)]
        a = Analysis(self.p, dict(self.N, ch=net)).build()
        self.assertEqual({k.obs for k in a.keys("ch")}, {"die1", "U1100"})
        ils = sorted(a.label(k) for k in a.keys("ch") if k.kind == "IL")
        self.assertEqual(len(ils), 6)
        self.assertIn("DEFAULT IL | DQ0 die1→U1100", ils)

    def test_an_old_saved_map_is_redone_on_open(self):
        spec, net, _ = add_combined(self.p, self.N, "ch", ["pkg", "brd"], self.links)
        from chanxt.project import auto_parse

        spec.ports = auto_parse(net.port_names, {})  # what an earlier version saved
        with tempfile.TemporaryDirectory() as tmp:
            for a, n in self.N.items():
                n.path = os.path.join(tmp, f"{a}.s12p")
                write_touchstone(n, n.path)
                self.p.models[[m.alias for m in self.p.models].index(a)].path = n.path
            path = os.path.join(tmp, "p.json")
            self.p.save(path)
            q = Project.load(path)
            load_networks(q, log=lambda *_: None)
            self.assertEqual({m.loc for m in q.models[2].ports}, {"die1", "U1100"})


class Nested(unittest.TestCase):
    """pkg + brd = ch, then ch + dram = ch2: the parts' own settings carry through."""

    def setUp(self):
        from chanxt.project import ROLE_TERM, TermRule, default_scenario

        f = np.linspace(1e8, 1e10, 11)
        n = ["DQ0", "DQ1", "DQ2"]

        def mk(sides, seed):
            names = [f"{x}_{s}" for s in sides for x in n] + [f"NC_{sides[0]}"]
            return net_from_y(f, rc_y(f, len(names), seed), names)

        self.N = {"pkg": mk(("die", "bga"), 1), "brd": mk(("ball", "top"), 2), "dram": mk(("pad", "core"), 3)}
        p = self.p = Project()
        for a, net in self.N.items():
            add_model(p, net, a)
        _, self.N["ch"], _ = add_combined(p, self.N, "ch", ["pkg", "brd"],
                                          [["pkg", f"{x}_bga", "brd", f"{x}_ball"] for x in n])
        _, self.N["ch2"], _ = add_combined(p, self.N, "ch2", ["ch", "dram"],
                                           [["ch", f"{x}_top", "dram", f"{x}_pad"] for x in n])
        for m in p.models:
            m.analyse = m.alias == "ch2"
        p.sync_locations()
        p.scenarios = [default_scenario(p)]
        # settings made on the pieces
        p.set_port_role("DQ2_die", ROLE_TERM, "pkg")              # pkg only
        p.set_port_load("DQ2_die", TermRule(type="r", r=40.0), "pkg")
        p.set_port_load("NC_ball", TermRule(type="short"), "brd")  # a brd port that stays a port
        p.set_port_dir(p.scenarios[0], "DQ1_core", "", "dram")    # dram: DQ1 core not OUT
        self.ROLE_TERM = ROLE_TERM

    def test_settings_follow_the_chain(self):
        p = self.p
        self.assertEqual(p.origin_chain("ch2", "DQ2_die"), [("ch2", "DQ2_die"), ("ch", "DQ2_die"), ("pkg", "DQ2_die")])
        self.assertEqual(p.role_of_port("DQ2_die", "ch2"), self.ROLE_TERM)
        self.assertEqual(p.role_source("DQ2_die", "ch2"), "pkg")
        self.assertEqual(p.load_of_port("DQ2_die", "ch2").r, 40.0)
        self.assertEqual(p.role_of_port("DQ2_die", "brd"), "signal")  # other models untouched
        self.assertEqual(p.load_of_port("NC_ball", "ch2").type, "short")
        self.assertEqual(p.dir_of(p.scenarios[0], "DQ1_core", "ch2"), "")
        self.assertEqual(p.dir_source(p.scenarios[0], "DQ1_core", "ch2"), "dram")
        # the joined model's own setting wins; setting it back to the inherited value drops it
        p.set_port_role("DQ2_die", "signal", "ch2")
        self.assertEqual(p.role_of_port("DQ2_die", "ch2"), "signal")
        p.set_port_role("DQ2_die", self.ROLE_TERM, "ch2")
        self.assertNotIn("ch2", p.model_role)
        # the analysis uses them: DQ2 has no signal port at the die, DQ1 receives nowhere
        a = Analysis(p, self.N).build()
        ils = {k.victim for k in a.keys("ch2") if k.kind == "IL"}
        self.assertEqual(ils, {"DQ0"})

    def test_diagram_keeps_the_pieces(self):
        from chanxt import diagram

        d = diagram.for_model(self.p, self.N, "ch2", self.p.scenarios[0])
        self.assertEqual([b.title for b in d.boxes], ["pkg", "brd", "dram"])
        self.assertEqual([g.title for g in d.groups], ["ch"])
        self.assertEqual(d.counts["connections"], 6)  # 3 inside ch, 3 from ch to dram
        by = {(p.part, p.name): p for p in d.ports}
        self.assertEqual(len({by[(0, "DQ0_die")].y, by[(1, "DQ0_top")].y, by[(2, "DQ0_core")].y}), 1)
        self.assertEqual(by[(0, "DQ2_die")].text, "R R=40")
        self.assertEqual(by[(1, "NC_ball")].status, "dangling")  # faces pkg, not connected
        self.assertIn("Short", by[(1, "NC_ball")].text)
        self.assertIn("ch", diagram.to_svg(d))
        # a preview of ch + dram from the Connect dialog draws the same
        pv = diagram.for_model(self.p, self.N, "new", self.p.scenarios[0], parts=["ch", "dram"],
                               links=[["ch", f"{x}_top", "dram", f"{x}_pad"] for x in ("DQ0", "DQ1")])
        self.assertEqual([b.title for b in pv.boxes], ["pkg", "brd", "dram"])
        self.assertEqual(pv.counts["connections"], 5)


class SaveFormat(unittest.TestCase):
    """A saved file follows the original's number format and frequency unit."""

    def option_line(self, path):
        with open(path) as fh:
            return next(line.strip() for line in fh if line.startswith("#"))

    def test_terminated_and_joined_follow_the_source(self):
        f = np.linspace(1e8, 1e10, 21)
        names = ["DQ0_SoC", "DQ1_SoC", "DQ0_DRAM", "DQ1_DRAM", "VSS_SoC"]
        base = net_from_y(f, rc_y(f, 5, 4), names)
        with tempfile.TemporaryDirectory() as tmp:
            out = {}
            for fmt, unit in (("MA", "GHZ"), ("DB", "MHZ"), ("RI", "HZ")):
                src = os.path.join(tmp, f"src_{fmt}.s5p")
                write_touchstone(base, src, fmt=fmt, freq_unit=unit)
                net = read_touchstone(src)
                self.assertEqual((net.data_format, net.freq_unit), (fmt, unit))
                p = Project()
                add_model(p, net, "m")
                from chanxt.workflow import terminated

                red, _ = terminated(p, "m", net)  # VSS_SoC shorted and removed
                path = os.path.join(tmp, f"term_{fmt}.s4p")
                write_touchstone(red, path)
                self.assertEqual(self.option_line(path), f"# {unit} S {fmt} R 50")
                back = read_touchstone(path)
                np.testing.assert_allclose(back.freq, red.freq, rtol=1e-11)
                np.testing.assert_allclose(back.s, red.s, atol=1e-9)
                out[fmt] = net
            # a joined model takes the first part's format
            joined, _ = join([out["DB"], out["MA"]], ["a", "b"], [(0, 2, 1, 0)])
            self.assertEqual((joined.data_format, joined.freq_unit), ("DB", "MHZ"))
            # asked for explicitly, another format still works
            path = os.path.join(tmp, "x.s5p")
            write_touchstone(out["MA"], path, fmt="RI", freq_unit="HZ")
            self.assertEqual(self.option_line(path), "# HZ S RI R 50")
