"""VTF: against a nodal solve of the same channel with real sources and loads."""

from __future__ import annotations

import json
import os
import tempfile
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt.analysis import Analysis, Key  # noqa: E402
from chanxt.project import DIR_IN, DIR_OUT, ROLE_TERM, Project, TermRule  # noqa: E402
from chanxt.touchstone import Network  # noqa: E402
from chanxt.workflow import add_model  # noqa: E402
from tests import make_fixtures as fx  # noqa: E402


class VTF(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        net, yp = fx.channel()
        cls.net, cls.yp = net, yp
        p = cls.p = Project()
        add_model(p, net, "ch")
        fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
        cls.scen = p.scenario("WRITE")
        cls.scen.vtf = True
        cls.scen.vtf_tx = TermRule(type="r", r=40.0)
        cls.scen.vtf_rx = TermRule(type="rc_parallel", r=60.0, c=0.6e-12)
        cls.a = Analysis(p, {"ch": net}).build()

    def nodal(self, driven):
        """Port voltages for 1 V behind Ron at ``driven``, everything loaded as in the scenario."""
        p, net, scen = self.p, self.net, self.scen
        w = 2 * np.pi * net.freq
        n = net.nports
        yl = np.zeros((len(w), n), dtype=complex)
        for i, name in enumerate(net.port_names):
            if p.role_of_port(name, "ch") == ROLE_TERM:
                t = p.load_of_port(name, "ch").type
                yl[:, i] = {"short": 1e9, "open": 0.0, "z0": 1 / 50.0}[t]
            else:
                d = p.dir_of(scen, name, "ch")
                if d == DIR_IN:
                    yl[:, i] = 1 / 40.0
                elif d == DIR_OUT:
                    yl[:, i] = 1 / 60.0 + 1j * w * 0.6e-12
                else:
                    yl[:, i] = 1 / 50.0
        k = net.port_names.index(driven)
        cur = np.zeros((len(w), n, 1), dtype=complex)
        cur[:, k, 0] = 1 / 40.0
        y = self.yp + yl[:, :, None] * np.eye(n)[None]
        return np.linalg.solve(y, cur)[:, :, 0]

    def db(self, v):
        return 20 * np.log10(np.maximum(np.abs(v), 1e-15))

    def test_vtf_and_crosstalk_match_the_nodal_solve(self):
        names = self.net.port_names
        v = self.nodal("DQ3_SoC")
        got = self.a.curve("ch", Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC"))
        np.testing.assert_allclose(got, self.db(v[:, names.index("DQ3_DRAM")]), atol=1e-3)
        # crosstalk VTF: DQ4 driven, seen at DQ3's receiver
        v4 = self.nodal("DQ4_SoC")
        got = self.a.curve("ch", Key("WRITE", "XT_VTF", "DRAM", "DQ3", "DQ4", "SoC"))
        np.testing.assert_allclose(got, self.db(v4[:, names.index("DQ3_DRAM")]), atol=1e-3)
        # low frequency: the resistive divider ODT / (Ron + ODT) of a short line
        vtf0 = self.a.curve("ch", Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC"))[0]
        self.assertAlmostEqual(10 ** (vtf0 / 20), 60 / 100, delta=0.03)

    def test_port_voltages_of_chosen_drivers(self):
        """Every port, the driver's own pin included, against the nodal solve."""
        names = self.net.port_names
        v, ports = self.a.vtf_voltages("ch", "WRITE", ["DQ3", "DQ4"])
        self.assertIn(("DQ3", "SoC"), ports)
        for j, drv in enumerate(["DQ3_SoC", "DQ4_SoC"]):
            want = self.nodal(drv)
            for k, (net, loc) in enumerate(ports):
                np.testing.assert_allclose(v[:, k, j], want[:, names.index(f"{net}_{loc}")],
                                           atol=1e-6, err_msg=f"{drv} -> {net}_{loc}")

    def test_complex_items_carry_the_phase(self):
        """The complex curves behind the items: the nodal voltages themselves, phase and all."""
        names = self.net.port_names
        il = Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")
        xt = Key("WRITE", "XT_VTF", "DRAM", "DQ3", "DQ4", "SoC")
        ps = Key("WRITE", "PS_VTF", "DRAM", "DQ3")
        rl = Key("WRITE", "VTF_RL", "SoC", "DQ3")
        cx = self.a.complex_items("ch", [il, xt, ps, rl])
        dq3 = names.index("DQ3_DRAM")
        np.testing.assert_allclose(cx[il][:, 0], self.nodal("DQ3_SoC")[:, dq3], atol=1e-6)
        np.testing.assert_allclose(cx[xt][:, 0], self.nodal("DQ4_SoC")[:, dq3], atol=1e-6)
        # one column per aggressor; their powers add up to the power sum
        self.assertGreater(cx[ps].shape[1], 1)
        np.testing.assert_allclose(np.sum(np.abs(cx[ps]) ** 2, axis=1), self.a.power("ch", ps),
                                   rtol=1e-5)
        np.testing.assert_allclose(np.abs(cx[rl][:, 0]) ** 2, self.a.power("ch", rl), rtol=1e-5)
        # the same for S-parameter items
        s_il = Key("WRITE", "IL", "DRAM", "DQ3", "", "SoC")
        s_ps = Key("WRITE", "PSXT", "DRAM", "DQ3")
        cs = self.a.complex_items("ch", [s_il, s_ps])
        np.testing.assert_allclose(np.abs(cs[s_il][:, 0]) ** 2, self.a.power("ch", s_il), rtol=1e-5)
        np.testing.assert_allclose(np.sum(np.abs(cs[s_ps]) ** 2, axis=1), self.a.power("ch", s_ps),
                                   rtol=1e-5)

    def test_power_sum_and_labels(self):
        a = self.a
        xts = a.slot("ch", "WRITE", "XT_VTF", "DRAM", "DQ3")
        self.assertTrue(xts)
        p = sum(10 ** (a.curve("ch", k) / 10) for k in xts)
        np.testing.assert_allclose(a.curve("ch", Key("WRITE", "PS_VTF", "DRAM", "DQ3")),
                                   10 * np.log10(p), atol=1e-3)
        self.assertEqual(a.label(Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")),
                         "WRITE VTF-IL | DQ3 SoC→DRAM")
        self.assertIn("VTF-XT@DRAM | DQ3 ← DQ4", a.label(xts[0]) + a.label(xts[-1]) + "".join(
            a.label(k) for k in xts))
        # only scenarios with VTF on get VTF items
        self.assertFalse(any(k.kind == "VTF" and k.scen == "READ" for k in a.keys("ch")))

    def test_driver_pad_capacitance(self):
        """Driver R || C: Ron from the source, C from the pad to ground (Norton: Vs/R in, 1/R + jwC)."""
        p, net, scen = self.p, self.net, self.scen
        old = scen.vtf_tx
        scen.vtf_tx = TermRule(type="rc_parallel", r=40.0, c=0.8e-12)
        try:
            a = Analysis(p, {"ch": net}).build()
        finally:
            scen.vtf_tx = old
        w = 2 * np.pi * net.freq
        n = net.nports
        names = net.port_names
        yl = np.zeros((len(w), n), dtype=complex)
        for i, name in enumerate(names):
            if p.role_of_port(name, "ch") == ROLE_TERM:
                yl[:, i] = {"short": 1e9, "open": 0.0, "z0": 1 / 50.0}[p.load_of_port(name, "ch").type]
            else:
                d = p.dir_of(scen, name, "ch")
                yl[:, i] = (1 / 40.0 + 1j * w * 0.8e-12 if d == DIR_IN else
                            1 / 60.0 + 1j * w * 0.6e-12 if d == DIR_OUT else 1 / 50.0)
        k = names.index("DQ3_SoC")
        cur = np.zeros((len(w), n, 1), dtype=complex)
        cur[:, k, 0] = 1 / 40.0
        v = np.linalg.solve(self.yp + yl[:, :, None] * np.eye(n)[None], cur)[:, :, 0]
        got = a.curve("ch", Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC"))
        np.testing.assert_allclose(got, self.db(v[:, names.index("DQ3_DRAM")]), atol=1e-3)
        # the pad C costs something at high frequency
        plain = self.a.curve("ch", Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC"))
        self.assertLess(got[-1], plain[-1] - 0.5)

    def loads(self, scen, tx_of, rx_of, w):
        """Load admittance per port: Ron / ODT per net as given, other ports as the scenario."""
        p, net = self.p, self.net
        yl = np.zeros((len(w), net.nports), dtype=complex)
        for i, name in enumerate(net.port_names):
            if p.role_of_port(name, "ch") == ROLE_TERM:
                yl[:, i] = {"short": 1e9, "open": 0.0, "z0": 1 / 50.0}[p.load_of_port(name, "ch").type]
                continue
            d = p.dir_of(scen, name, "ch")
            n_ = p.port_info(name, "ch")[0]
            yl[:, i] = tx_of(n_) if d == DIR_IN else rx_of(n_) if d == DIR_OUT else 1 / 50.0
        return yl

    def test_per_net_driver_and_receiver(self):
        p, net, scen = self.p, self.net, self.scen
        scen.set_vtf_net("DQ3", "tx", TermRule(type="r", r=34.0))
        scen.set_vtf_net("DQ3", "rx", TermRule(type="r", r=120.0))
        scen.set_vtf_net("DQ4", "rx", TermRule(type="r", r=80.0))
        try:
            a = Analysis(p, {"ch": net}).build()
        finally:
            scen.vtf_nets = {}
        w = 2 * np.pi * net.freq
        ron = {"DQ3": 34.0}
        odt = {"DQ3": 120.0, "DQ4": 80.0}
        yl = self.loads(scen, lambda n_: 1 / ron.get(n_, 40.0),
                        lambda n_: (1 / odt[n_] if n_ in odt else 1 / 60.0 + 1j * w * 0.6e-12), w)
        names = net.port_names
        for drive, r_src, key in (("DQ3_SoC", 34.0, Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")),
                                  ("DQ4_SoC", 40.0, Key("WRITE", "XT_VTF", "DRAM", "DQ3", "DQ4", "SoC"))):
            cur = np.zeros((len(w), net.nports, 1), dtype=complex)
            cur[:, names.index(drive), 0] = 1 / r_src
            v = np.linalg.solve(self.yp + yl[:, :, None] * np.eye(net.nports)[None], cur)[:, :, 0]
            np.testing.assert_allclose(a.curve("ch", key), self.db(v[:, names.index("DQ3_DRAM")]),
                                       atol=1e-3)
        # DC: 120 / (34 + 120)
        self.assertAlmostEqual(10 ** (a.curve("ch", Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC"))[0] / 20),
                               120 / 154, delta=0.03)

    def test_search_alias_names_the_side(self):
        from chanxt.export import search_alias

        k = Key("WRITE", "XT_VTF", "DRAM", "DQ3", "DQ4", "SoC")
        lab = self.a.label(k)
        got = search_alias(self.a, ["ch"], k)
        self.assertIn(lab.replace("\u2190", "<-"), got)
        self.assertIn("VTF-XT@rx | DQ3 <- DQ4", got)
        self.assertIn("VTF-RL@tx | DQ3", search_alias(self.a, ["ch"], Key("WRITE", "VTF_RL", "SoC", "DQ3")))
        self.assertIn("SoC->DRAM tx->rx",
                      search_alias(self.a, ["ch"], Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")))

    def test_vtf_rl_against_the_input_impedance(self):
        """VTF-RL = (Zin - R) / (Zin + R), Zin with every other port on its termination."""
        net, scen, a = self.net, self.scen, self.a
        w = 2 * np.pi * net.freq
        yl = self.loads(scen, lambda n_: 1 / 40.0, lambda n_: 1 / 60.0 + 1j * w * 0.6e-12, w)
        names = net.port_names
        for port, ref, key in (("DQ3_SoC", 40.0, Key("WRITE", "VTF_RL", "SoC", "DQ3")),
                               ("DQ3_DRAM", 60.0, Key("WRITE", "VTF_RL", "DRAM", "DQ3"))):
            k = names.index(port)
            y = self.yp + yl[:, :, None] * np.eye(net.nports)[None]
            y[:, k, k] -= yl[:, k]  # the port itself looks in, unloaded
            cur = np.zeros((len(w), net.nports, 1), dtype=complex)
            cur[:, k, 0] = 1.0
            zin = np.linalg.solve(y, cur)[:, k, 0]
            rl = (zin - ref) / (zin + ref)
            np.testing.assert_allclose(a.curve("ch", key), self.db(rl), atol=1e-3)
        self.assertEqual(a.label(Key("WRITE", "VTF_RL", "DRAM", "DQ3")), "WRITE VTF-RL@DRAM | DQ3")

    def test_saved_with_the_project(self):
        d = self.p.to_dict()
        q = Project.from_dict(d)
        s = q.scenario("WRITE")
        self.assertTrue(s.vtf)
        self.assertEqual((s.vtf_rx.type, s.vtf_rx.r, s.vtf_rx.c), ("rc_parallel", 60.0, 0.6e-12))
        self.assertFalse(q.scenario("READ").vtf)
        self.scen.set_vtf_net("CA0", "tx", TermRule(type="r", r=48.0))
        try:
            q = Project.from_dict(self.p.to_dict())
        finally:
            self.scen.vtf_nets = {}
        s = q.scenario("WRITE")
        self.assertEqual(s.vtf_tx_of("CA0").r, 48.0)
        self.assertEqual(s.vtf_tx_of("DQ0").r, 40.0)
        self.assertEqual(s.vtf_rx_of("CA0").type, "rc_parallel")


    def test_setup_file_into_another_project(self):
        self.scen.set_vtf_net("CA0", "tx", TermRule(type="r", r=48.0))
        self.scen.set_vtf_net("CA0", "rx", TermRule(type="r", r=80.0))
        self.scen.set_vtf_net("NOT_HERE", "rx", TermRule(type="r", r=99.0))
        try:
            with tempfile.TemporaryDirectory() as tmp:
                path = os.path.join(tmp, "vtf.json")
                self.p.save_vtf_setup(path)
                # another project: the same ports, its scenarios with no VTF, one named in other case
                q = Project.from_dict(self.p.to_dict())
                for s in q.scenarios:
                    s.vtf, s.vtf_tx, s.vtf_rx, s.vtf_nets = False, TermRule(type="r", r=1.0), \
                        TermRule(type="r", r=1.0), {}
                q.scenario("WRITE").name = "write"
                notes = q.load_vtf_setup(path)
                s = q.scenario("write")
                self.assertTrue(s.vtf)
                self.assertEqual((s.vtf_rx.type, s.vtf_rx.r, s.vtf_rx.c), ("rc_parallel", 60.0, 0.6e-12))
                self.assertEqual((s.vtf_tx_of("CA0").r, s.vtf_rx_of("CA0").r), (48.0, 80.0))
                self.assertNotIn("NOT_HERE", s.vtf_nets)
                self.assertIn("1 net(s) not in this project skipped: NOT_HERE", "\n".join(notes))
                self.assertFalse(q.scenario("READ").vtf)  # saved off, loaded off
                # one scenario's file goes to the current scenario when no name matches
                with open(path, "w", encoding="utf-8") as fh:
                    json.dump(self.p.vtf_setup(["WRITE"]), fh)
                r = Project.from_dict(self.p.to_dict())
                r.scenario("WRITE").name = "WR_A"
                r.scenario("WR_A").vtf = False
                with self.assertRaises(ValueError):
                    r.load_vtf_setup(path)
                notes = r.load_vtf_setup(path, current="WR_A")
                self.assertTrue(r.scenario("WR_A").vtf)
                self.assertIn("-> WR_A", notes[0])
                with self.assertRaises(ValueError):
                    r.apply_vtf_setup({"kind": "other"})
        finally:
            self.scen.vtf_nets = {}


if __name__ == "__main__":
    unittest.main()


class Terminated(unittest.TestCase):
    """Termination ports loaded and removed: against Kron reduction of the nodal Y."""

    def test_against_nodal_reduction(self):
        import tempfile

        from chanxt.touchstone import read_touchstone, y_to_s, write_touchstone
        from chanxt.workflow import terminated

        net, yp = fx.channel()
        p = Project()
        add_model(p, net, "ch")
        # by name VDDQ -> short and NC1 -> open; DQ7 made a termination with R || C
        for port in ("DQ7_SoC", "DQ7_DRAM"):
            p.set_port_role(port, ROLE_TERM)
            p.set_port_load(port, TermRule(type="rc_parallel", r=30.0, c=1e-12))
        out, info = terminated(p, "ch", net)
        names = net.port_names
        term = [i for i, n in enumerate(names) if p.role_of_port(n, "ch") == ROLE_TERM]
        keep = [i for i in range(len(names)) if i not in term]
        self.assertEqual(out.port_names, [names[i] for i in keep])
        self.assertIn(("DQ7_SoC", "R || C R=30 C=1p"), info["loads"])
        w = 2 * np.pi * net.freq
        yl = np.zeros((len(w), len(names)), dtype=complex)
        for i in term:
            t = p.load_of_port(names[i], "ch")
            yl[:, i] = {"short": 1e9, "open": 0.0}.get(t.type, 0) if t.type != "rc_parallel" \
                else 1 / t.r + 1j * w * t.c
        y = yp + yl[:, :, None] * np.eye(len(names))[None]
        ref = y_to_s(fx.kron(y, keep), np.full(len(keep), 50.0))
        np.testing.assert_allclose(out.s, ref, atol=1e-6)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, f"ch_term.s{out.nports}p")
            write_touchstone(out, path)
            back = read_touchstone(path)
            self.assertEqual(back.port_names, out.port_names)
            np.testing.assert_allclose(back.s, out.s, atol=1e-9)
        # a model's own setting counts
        p.set_port_role("DQ6_SoC", ROLE_TERM, "ch")
        out2, _ = terminated(p, "ch", net)
        self.assertNotIn("DQ6_SoC", out2.port_names)


class TerminatedMatchesAnalysis(unittest.TestCase):
    """Analysing the saved, terminated file gives the original's curves."""

    def test_every_curve_agrees(self):
        import tempfile

        from chanxt.touchstone import read_touchstone, write_touchstone
        from chanxt.workflow import check_terminated, terminated

        net, _ = fx.channel()
        p = Project()
        add_model(p, net, "ch")
        fx.lp5_scenarios(p, "SoC", "DRAM", gbps=8.0)
        w = p.scenario("WRITE")
        w.vtf = True
        w.vtf_rx = TermRule(type="rc_parallel", r=60.0, c=0.5e-12)
        w.set_vtf_net("CA0", "tx", TermRule(type="r", r=48.0))
        p.set_port_role("DQ7_SoC", ROLE_TERM, "ch")   # this model only
        p.set_port_role("DQ7_DRAM", ROLE_TERM, "ch")
        p.set_port_load("DQ7_SoC", TermRule(type="r", r=30.0), "ch")
        out, _ = terminated(p, "ch", net)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, f"ch_term.s{out.nports}p")
            write_touchstone(out, path)
            back = read_touchstone(path)
        chk = check_terminated(p, "ch", net, back)
        self.assertGreater(chk.curves, 500)
        self.assertEqual(chk.missing, [])
        self.assertLess(chk.max_db, 1e-3, chk.text())
        # and the check notices a wrong file: drop one load and the curves move
        p2 = Project.from_dict(p.to_dict())
        p2.set_port_load("NC1_DRAM", TermRule(type="short"))
        wrong, _ = terminated(p2, "ch", net)
        bad = check_terminated(p, "ch", net, wrong)
        self.assertGreater(bad.max_db, 0.01, bad.text())


class TerminatedMatrix(unittest.TestCase):
    """The whole saved matrix, phase included, against one-port-at-a-time termination."""

    def setUp(self):
        net, _ = fx.channel()
        p = Project()
        add_model(p, net, "ch")
        p.set_port_role("DQ7_SoC", ROLE_TERM)
        p.set_port_load("DQ7_SoC", TermRule(type="rc_series", r=20.0, c=2e-12))
        self.p, self.net = p, net

    def test_saved_matrix_agrees(self):
        import tempfile

        from chanxt.touchstone import read_touchstone, write_touchstone
        from chanxt.workflow import check_matrix, terminated

        out, _ = terminated(self.p, "ch", self.net)
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, f"t.s{out.nports}p")
            write_touchstone(out, path)
            back = read_touchstone(path)
        chk = check_matrix(self.p, "ch", self.net, back)
        self.assertTrue(chk.ok, chk.text())
        self.assertEqual(chk.entries, out.nports ** 2)
        self.assertLess(chk.max_abs, 1e-9)
        self.assertLess(chk.max_deg, 1e-4)

    def test_catches_what_the_curves_cannot(self):
        from chanxt.workflow import check_matrix, check_terminated, terminated

        out, _ = terminated(self.p, "ch", self.net)
        # same magnitudes, wrong phase: every curve agrees, the matrix does not
        conj = Network(freq=out.freq, s=out.s.conj(), z0=out.z0, port_names=out.port_names)
        self.assertLess(check_terminated(self.p, "ch", self.net, conj).max_db, 1e-3)
        m = check_matrix(self.p, "ch", self.net, conj)
        self.assertFalse(m.ok)
        self.assertGreater(m.max_deg, 1.0)
        # an element no curve uses: one receiver to another
        bad = out.s.copy()
        i, j = out.port_names.index("DQ0_DRAM"), out.port_names.index("DQ1_DRAM")
        bad[:, i, j] *= 1.5
        wrong = Network(freq=out.freq, s=bad, z0=out.z0, port_names=out.port_names)
        m = check_matrix(self.p, "ch", self.net, wrong)
        self.assertFalse(m.ok)
        self.assertIn("S(DQ0_DRAM, DQ1_DRAM)", m.where_abs)
