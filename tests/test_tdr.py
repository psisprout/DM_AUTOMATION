"""TDR: built-in engine against lines of known impedance, the SPICE deck, the listing reader."""

from __future__ import annotations

import csv
import os
import re
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import tdr  # noqa: E402
from chanxt.project import Project, ROLE_TERM, TermRule  # noqa: E402
from chanxt.terminate import load_gamma, reduce_complex, reduce_power  # noqa: E402
from chanxt.touchstone import Network  # noqa: E402
from chanxt.workflow import add_model  # noqa: E402


def line_s(freq, z1, td, z0=50.0):
    """2-port S of a lossless line of impedance ``z1`` and delay ``td``."""
    th = 2 * np.pi * freq * td
    a, b = np.cos(th), 1j * z1 * np.sin(th)
    c, d = 1j * np.sin(th) / z1, np.cos(th)
    den = a + b / z0 + c * z0 + d
    s = np.empty((len(freq), 2, 2), dtype=complex)
    s[:, 0, 0] = (a + b / z0 - c * z0 - d) / den
    s[:, 1, 1] = (-a + b / z0 - c * z0 + d) / den
    s[:, 0, 1] = s[:, 1, 0] = 2 / den
    return s


def cascade_line(freq, sections, z0=50.0):
    """S of lossless sections [(z, td), ...] in series."""
    abcd = np.tile(np.eye(2, dtype=complex), (len(freq), 1, 1))
    for z1, td in sections:
        th = 2 * np.pi * freq * td
        m = np.empty((len(freq), 2, 2), dtype=complex)
        m[:, 0, 0] = np.cos(th)
        m[:, 0, 1] = 1j * z1 * np.sin(th)
        m[:, 1, 0] = 1j * np.sin(th) / z1
        m[:, 1, 1] = np.cos(th)
        abcd = abcd @ m
    a, b, c, d = abcd[:, 0, 0], abcd[:, 0, 1], abcd[:, 1, 0], abcd[:, 1, 1]
    den = a + b / z0 + c * z0 + d
    s = np.empty((len(freq), 2, 2), dtype=complex)
    s[:, 0, 0] = (a + b / z0 - c * z0 - d) / den
    s[:, 1, 1] = (-a + b / z0 - c * z0 + d) / den
    s[:, 0, 1] = s[:, 1, 0] = 2 / den
    return s


F = np.linspace(10e6, 40e9, 4000)


def two_lines():
    """A 4-port: net A = 40 ohm then 70 ohm line, net B = 50 ohm line, uncoupled."""
    s = np.zeros((len(F), 4, 4), dtype=complex)
    s[:, 0:2, 0:2] = cascade_line(F, [(40.0, 100e-12), (70.0, 100e-12)])
    s[:, 2:4, 2:4] = line_s(F, 50.0, 150e-12)
    names = ["A_SoC", "A_DRAM", "B_SoC", "B_DRAM"]
    return Network(freq=F, s=s, z0=np.full(4, 50.0), port_names=names)


class Builtin(unittest.TestCase):
    def setUp(self):
        self.net = two_lines()
        self.p = Project()
        add_model(self.p, self.net, "ch")
        self.nets = {"ch": self.net}

    def curve(self, port, **kw):
        st = tdr.TdrSettings(ports=[port], rise_ps=20, stop_ns=1.2, **kw)
        (c,) = tdr.run_builtin(self.p, self.nets, st, ["ch"], log=lambda *_: None)
        return c

    def z_at(self, c, t):
        return float(np.interp(t, c.time, c.ohm))

    def test_impedance_profile(self):
        c = self.curve("A_SoC")
        # round trip: 40 ohm for 0..200 ps, 70 ohm for 200..400 ps, then 50 ohm (Z0 load)
        self.assertAlmostEqual(self.z_at(c, 100e-12), 40.0, delta=1.0)
        self.assertAlmostEqual(self.z_at(c, 300e-12), 70.0, delta=2.5)
        self.assertAlmostEqual(self.z_at(c, 0.9e-9), 50.0, delta=2.0)
        self.assertAlmostEqual(self.z_at(c, -60e-12), 50.0, delta=0.5)  # on the lead-in line

    def test_lead_in_line(self):
        """An ideal Z0 line before the port: edge at -2 x lead, flat Z0, then the port at 0."""
        c = self.curve("A_SoC", lead_ps=80)
        self.assertLess(c.time[0], -160e-12)
        self.assertLess(self.z_at(c, -200e-12), 5.0)  # before the incident edge
        for t in (-120e-12, -80e-12, -40e-12):
            self.assertAlmostEqual(self.z_at(c, t), 50.0, delta=0.5)
        self.assertAlmostEqual(self.z_at(c, 100e-12), 40.0, delta=1.0)  # the port's profile, as before
        self.assertAlmostEqual(self.z_at(c, 300e-12), 70.0, delta=2.5)
        # no lead: the profile does not move
        c0 = self.curve("A_SoC", lead_ps=0)
        self.assertAlmostEqual(self.z_at(c0, 100e-12), 40.0, delta=1.0)
        self.assertAlmostEqual(self.z_at(c0, 300e-12), 70.0, delta=2.5)

    def test_other_ports_open_and_term_loads(self):
        c = self.curve("B_SoC", others="open")
        self.assertGreater(self.z_at(c, 0.6e-9), 500)  # far end open after 2 x 150 ps
        # a termination port uses its load: short the far end of B
        self.p.set_port_role("B_DRAM", ROLE_TERM)
        self.p.set_port_load("B_DRAM", TermRule(type="short"))
        c = self.curve("B_SoC")
        self.assertLess(self.z_at(c, 0.6e-9), 5)
        self.assertAlmostEqual(self.z_at(c, 150e-12), 50.0, delta=1.0)

    def test_source_impedance_setting(self):
        c = self.curve("B_SoC", z0=40.0)
        self.assertAlmostEqual(self.z_at(c, 150e-12), 50.0, delta=1.0)  # still reads the line
        self.assertEqual(c.z0, 40.0)

    def test_reduce_complex_matches_power(self):
        g = np.stack([load_gamma(TermRule(type="r", r=30.0), F, 50.0),
                      load_gamma(TermRule(type="open"), F, 50.0)], axis=1)
        cplx = reduce_complex(self.net.s, [0, 2], [1, 3], g)
        pw = reduce_power(self.net.s, [0, 2], [1, 3], g)
        np.testing.assert_allclose(np.abs(cplx) ** 2, pw, rtol=1e-4, atol=1e-6)


def fake_listing(deck, curves, settings, wrap=2):
    """An HSPICE-style .lis with the .print columns split over tables."""
    shift = tdr.edge_time(settings)
    probes = list(deck.probes.items())
    out = [" ****** HSPICE -- fake listing", "  ******  transient analysis tnom=  25.000 temp=  25.000 ******"]
    t = curves[0].time + shift
    for i in range(0, len(probes), wrap):
        chunk = probes[i:i + wrap]
        out += ["x", "", "             time    " + "    ".join("voltage" for _ in chunk),
                "                     " + "    ".join(p for p, _ in chunk)]
        for j in range(0, len(t), 3):
            vals = []
            for _, port in chunk:
                c = next(c for c in curves if c.port == port)
                vals.append(f"{c.volt[j] * 1e3:.4f}m")
            out.append(f"  {t[j] * 1e12:.5f}p " + " ".join(vals))
        out.append("y")
    out.append("          ***** job concluded")
    return "\n".join(out) + "\n"


class Spice(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.net = two_lines()
        self.p = Project()
        add_model(self.p, self.net, "ch")
        self.p.set_port_role("B_DRAM", ROLE_TERM)
        self.p.set_port_load("B_DRAM", TermRule(type="short"))
        self.nets = {"ch": self.net}
        self.st = tdr.TdrSettings(ports=["A_SoC", "A_DRAM", "B_SoC"], rise_ps=20, stop_ns=1.0,
                                  engine="spice", work_dir=self.tmp.name)

    def test_deck_has_one_step_per_channel_copy(self):
        (deck,) = tdr.write_decks(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        text = deck.text
        s_elems = re.findall(r"^S(\d+) ", text, re.M)
        sources = re.findall(r"^V(\d+) ", text, re.M)
        self.assertEqual(s_elems, ["1", "2", "3"])
        self.assertEqual(sources, ["1", "2", "3"])  # exactly one step in each copy
        self.assertEqual(text.count(".model chan S tstonefile="), 1)
        # every copy has its own nodes; nothing ties two copies together
        for k in (1, 2, 3):
            others = {int(x) for x in re.findall(r"\bc(\d+)_\d+\b", self._copy(text, k))}
            self.assertEqual(others, {k})
        # the shorted termination port goes to ground in the S element
        self.assertRegex(text, re.compile(r"^S1 c1_1 c1_2 c1_3 0 mname=chan$", re.M))
        self.assertIn("Rt1_2 c1_2 0 50", text)  # other signal port at Z0
        self.assertIn("Rsrc1 src1 in1 50", text)
        self.assertIn("Tlead1 in1 0 c1_1 0 Z0=50 TD=1e-10", text)
        self.assertIn("Etdr1 tdr1 0 in1 0 1", text)
        self.assertIn(".print tran v(tdr1) v(tdr2) v(tdr3)", text)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "ch", "ch.s4p")))
        again = tdr.deck_from_file(deck.path)
        self.assertEqual(again.probes, deck.probes)
        self.assertAlmostEqual(again.shift, tdr.edge_time(self.st), delta=1e-15)
        self.assertAlmostEqual(again.stop, tdr.run_end(self.st), delta=1e-15)
        # without a lead-in the source drives the port directly
        self.st.lead_ps = 0
        (deck,) = tdr.write_decks(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        self.assertIn("Rsrc1 src1 c1_1 50", deck.text)
        self.assertNotIn("Tlead", deck.text)
        self.assertEqual(again.model, "ch")

    def _copy(self, text, k):
        start = text.index(f"* copy {k}:")
        nxt = text.find("* copy ", start + 5)
        end = nxt if nxt > 0 else text.index(".tran")
        return text[start:end]

    def test_ports_per_deck(self):
        self.st.ports_per_deck = 2
        decks = tdr.write_decks(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        self.assertEqual([len(d.probes) for d in decks], [2, 1])
        self.assertNotEqual(os.path.dirname(decks[0].path), os.path.dirname(decks[1].path))

    def test_read_listing(self):
        (deck,) = tdr.write_decks(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        ref = tdr.run_builtin(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        folder = os.path.dirname(deck.path)
        curves, files, done = tdr.read_deck_results(deck, self.st)
        self.assertEqual((curves, done), ([], False))
        with open(os.path.join(folder, "tdr.lis"), "w") as fh:
            fh.write(fake_listing(deck, ref, self.st))
        curves, files, done = tdr.read_deck_results(deck, self.st)
        self.assertTrue(done)
        self.assertEqual([c.port for c in curves], ["A_SoC", "A_DRAM", "B_SoC"])
        for c, r in zip(curves, ref):
            self.assertEqual(c.source, "spice")
            z = np.interp(r.time[::3], c.time, c.ohm)
            np.testing.assert_allclose(z, r.ohm[::3], atol=0.05)

    def test_primesim_pt0(self):
        """PrimeSim prints to <deck>.pt0 as a plain table; a repeated header starts a new part."""
        (deck,) = tdr.write_decks(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        folder = os.path.dirname(deck.path)
        with open(os.path.join(folder, "tdr.pt0"), "w") as fh:
            fh.write("time v(tdr1) v(tdr2)\n")
            for i in range(100):
                fh.write(f"{i * 1e-11:.6e} 5.0e-01 4.0e-01\n")
            fh.write("time v(tdr3)\n")  # the next group of probes
            for i in range(100):
                fh.write(f"{i * 1e-11:.6e} 600.0m\n")
        with open(os.path.join(folder, "tdr.log"), "w") as fh:
            fh.write("PrimeSim successfully completed at Thu Dec 10 09:12:33 2026\n")
        with open(os.path.join(folder, "tdr.tr0"), "wb") as fh:
            fh.write(bytes(range(256)) * 100)  # a binary waveform: not read
        st = tdr.read_deck_status(deck, self.st)
        self.assertTrue(st.done)
        self.assertEqual([c.port for c in st.curves], ["A_SoC", "A_DRAM", "B_SoC"])
        self.assertAlmostEqual(float(st.curves[2].volt[50]), 0.6)
        self.assertNotIn("tdr.tr0", [n for n, *_ in st.seen])

    def test_not_done_until_really_done(self):
        """Mid-run lines are not a finish line, and a .pt0 with every probe but
        rows short of the .tran end is not done; reaching the end is."""
        (deck,) = tdr.write_decks(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        folder = os.path.dirname(deck.path)
        end = tdr.run_end(self.st)
        step = self.st.step_ps * 1e-12

        def pt0(t_last):
            with open(os.path.join(folder, "tdr.pt0"), "w") as fh:
                fh.write("time " + " ".join(f"v({p})" for p in deck.probes) + "\n")
                for t in np.arange(0.0, t_last + step / 2, step):
                    fh.write(f"{t:.9e} " + " ".join("0.5" for _ in deck.probes) + "\n")

        with open(os.path.join(folder, "tdr.log"), "w") as fh:
            fh.write("License checked out successfully\n"
                     "PrimeSim loading netlist completed\n"
                     "DC operating point analysis completed\n"
                     "transient analysis completed 40%\n")
        pt0(end / 2)
        st = tdr.read_deck_status(deck, self.st)
        self.assertEqual(len(st.curves), len(deck.probes))
        self.assertFalse(st.done)
        self.assertFalse(st.complete)
        self.assertFalse(st.failed)
        pt0(end)
        st = tdr.read_deck_status(deck, self.st)
        self.assertTrue(st.complete)
        self.assertTrue(st.done)
        # the failure line
        pt0(end / 3)
        with open(os.path.join(folder, "tdr.log"), "a") as fh:
            fh.write("PrimeSim terminated abnormally at Thu Dec 10 09:12:33 2026\n")
        st = tdr.read_deck_status(deck, self.st)
        self.assertTrue(st.failed)
        self.assertFalse(st.done)

    def test_finish_lines(self):
        for line in ["License checked out successfully", "PrimeSim loading netlist completed",
                     "DC operating point analysis completed", "simulation completed"]:
            self.assertIsNone(tdr._END_OK.search(line), line)
        for line in ["PrimeSim successfully completed at Thu Dec 10 09:12:33 2026",
                     "  ***** job concluded"]:
            self.assertIsNotNone(tdr._END_OK.search(line), line)
        for line in ["  ***** job aborted", "PrimeSim terminated at Thu Dec 10"]:
            self.assertIsNotNone(tdr._END_FAIL.search(line), line)

    def test_spice_numbers_and_csv(self):
        self.assertEqual(tdr.spice_number("499.9m"), 0.4999)
        self.assertAlmostEqual(tdr.spice_number("1.5x"), 1.5e6)
        self.assertAlmostEqual(tdr.spice_number("2.0meg"), 2e6)
        self.assertEqual(tdr.spice_number("0."), 0.0)
        self.assertIsNone(tdr.spice_number("voltage"))
        cols = tdr.parse_print_tables("time,v(tdr1),v(tdr2)\n0,0.5,0.5\n1e-12,0.6,0.4\n")
        self.assertEqual(sorted(cols), ["tdr1", "tdr2"])
        np.testing.assert_allclose(cols["tdr2"][1], [0.5, 0.4])

    def test_html_and_csv(self):
        ref = tdr.run_builtin(self.p, self.nets, self.st, ["ch"], log=lambda *_: None)
        h = os.path.join(self.tmp.name, "tdr.html")
        tdr.write_html(ref, h, settings=self.st)
        with open(h, encoding="utf-8") as fh:
            page = fh.read()
        self.assertIn('"l":"A_SoC (builtin)"', page)
        self.assertIn('"title":"All ports"', page)
        self.assertNotIn("__DATA__", page)
        c = os.path.join(self.tmp.name, "tdr.csv")
        tdr.write_csv(ref, c, long=True)
        with open(c, encoding="utf-8-sig") as fh:
            self.assertTrue(fh.readline().startswith("model,port,engine,time_ps"))
        # wide: time, every curve's impedance, then its voltage, on the curves' own times
        tdr.write_csv(ref, c)
        with open(c, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        ports = [x.port for x in ref]
        self.assertEqual(rows[0], ["time_ps"] + [f"{p} Z (Ω)" for p in ports] + [f"{p} V" for p in ports])
        self.assertEqual(len(rows) - 1, len(ref[0].time))
        for i in (0, len(ref[0].time) // 3, len(ref[0].time) - 1):
            r = rows[i + 1]
            self.assertAlmostEqual(float(r[0]), ref[0].time[i] * 1e12, places=3)
            for k, x in enumerate(ref):
                self.assertAlmostEqual(float(r[1 + k]), x.ohm[i], places=3)
                self.assertAlmostEqual(float(r[1 + len(ref) + k]), x.volt[i], places=5)
        # two engines on different time steps: the names carry them, blank past an end
        a = ref[0]
        sp = tdr.TdrCurve(a.model, a.port, a.time[::2][:40], a.volt[::2][:40], a.z0, "spice")
        tdr.write_csv([a, sp], c)
        with open(c, encoding="utf-8-sig") as fh:
            rows = list(csv.reader(fh))
        self.assertEqual(rows[0][1:3], [f"ch|{a.port} Z (Ω)", f"ch (SPICE)|{a.port} Z (Ω)"])
        self.assertEqual(len(rows) - 1, len(a.time))  # the finer step
        self.assertEqual(rows[1][2], f"{sp.ohm[0]:.4f}")
        self.assertEqual(rows[-1][2], "")


if __name__ == "__main__":
    unittest.main()
