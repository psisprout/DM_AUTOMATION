"""VTF: against a nodal solve of the same channel with real sources and loads."""

from __future__ import annotations

import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt.analysis import Analysis, Key  # noqa: E402
from chanxt.project import DIR_IN, DIR_OUT, ROLE_TERM, Project, TermRule  # noqa: E402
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

    def test_power_sum_and_labels(self):
        a = self.a
        xts = a.slot("ch", "WRITE", "XT_VTF", "DRAM", "DQ3")
        self.assertTrue(xts)
        p = sum(10 ** (a.curve("ch", k) / 10) for k in xts)
        np.testing.assert_allclose(a.curve("ch", Key("WRITE", "PS_VTF", "DRAM", "DQ3")),
                                   10 * np.log10(p), atol=1e-3)
        self.assertEqual(a.label(Key("WRITE", "VTF", "DRAM", "DQ3", "", "SoC")),
                         "WRITE VTF | DQ3 SoC→DRAM")
        self.assertIn("XT-VTF@DRAM | DQ3 ← DQ4", a.label(xts[0]) + a.label(xts[-1]) + "".join(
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

    def test_saved_with_the_project(self):
        d = self.p.to_dict()
        q = Project.from_dict(d)
        s = q.scenario("WRITE")
        self.assertTrue(s.vtf)
        self.assertEqual((s.vtf_rx.type, s.vtf_rx.r, s.vtf_rx.c), ("rc_parallel", 60.0, 0.6e-12))
        self.assertFalse(q.scenario("READ").vtf)


if __name__ == "__main__":
    unittest.main()
