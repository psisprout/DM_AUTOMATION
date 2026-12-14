"""Pulse response: main cursor, ISI, reflections and coherent crosstalk on channels whose
answer is known in closed form."""

from __future__ import annotations

import math
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt import pulse as P  # noqa: E402

UI = 125e-12  # 8 Gb/s
F = np.arange(1, 4001) * 10e6  # 10 MHz .. 40 GHz
EDGE = 0.2 * UI  # a real edge: an ideal one cut at the file's top rings (Gibbs)


def line(ron: float, z0: float = 40.0, odt: float = 60.0, delay_ui: float = 3.3):
    """Receiver voltage over the source EMF of a lossless line between Ron and ODT."""
    w = 2 * np.pi * F
    gs, gl = (ron - z0) / (ron + z0), (odt - z0) / (odt + z0)
    e = np.exp(-1j * w * delay_ui * UI)
    return z0 / (z0 + ron) * (1 + gl) * e / (1 - gs * gl * e * e)


class Pulse(unittest.TestCase):
    def test_butterworth(self):
        h = P.butterworth4(np.array([0.0, 4e9, 40e9]), 4e9)
        self.assertAlmostEqual(abs(h[0]), 1.0)
        self.assertAlmostEqual(abs(h[1]), 1 / math.sqrt(2), places=6)
        self.assertLess(abs(h[2]), 1e-3)

    def test_grid(self):
        g = P.make_grid(F, UI)
        self.assertEqual(g.os % 2, 0)
        self.assertAlmostEqual(g.dt * g.os, UI)
        self.assertAlmostEqual(g.df, 1 / (g.m * UI))
        self.assertGreaterEqual(g.freq[-1], F[-1] * 0.99)

    def test_a_flat_channel(self):
        m = P.bit_metrics(F, np.ones(len(F), dtype=complex), UI, ramp_s=EDGE)
        self.assertAlmostEqual(m.h0, 1.0, delta=0.005)
        self.assertLess(m.isi, 0.005)

    def test_matched_driver(self):
        """Ron = Z0: the divider 1/2, the ODT step 1.2, and no echo."""
        m = P.bit_metrics(F, line(40.0), UI, ramp_s=EDGE)
        self.assertAlmostEqual(m.h0, 0.6, delta=0.006)
        self.assertLess(m.isi, 0.006)
        self.assertAlmostEqual(m.t0 / UI, 3.3, delta=0.2)

    def test_mismatched_driver_echo(self):
        """Ron 60: h0 = 0.4 * 1.2 and the first echo 0.2 * 0.2 of it, two trips later."""
        m = P.bit_metrics(F, line(60.0), UI, ramp_s=EDGE)
        self.assertAlmostEqual(m.h0, 0.48, delta=0.005)
        echo = 0.48 * 0.04
        self.assertGreater(m.isi, echo * 0.95)
        self.assertLess(m.isi, echo * 1.4)  # plus the later, smaller echoes and the cut

    def test_crosstalk_and_reflection(self):
        thru = line(40.0)
        m = P.bit_metrics(F, thru, UI, xt=0.05 * thru,
                          refl_tx=0.2 * np.exp(-2j * np.pi * F * 6.6 * UI), ramp_s=EDGE)
        # the same shape: every crosstalk cursor is 5 % of the victim's
        self.assertAlmostEqual(m.xt0, 0.05 * (m.h0 + m.isi), places=5)
        self.assertGreaterEqual(m.xt + 1e-12, m.xt0)
        # a single delayed echo: its cursors add up to the echo's height
        self.assertAlmostEqual(m.refl_tx, 0.2, delta=0.01)
        self.assertTrue(math.isnan(m.refl_rx))
        self.assertAlmostEqual(m.eye, m.h0 - m.isi - m.xt0)

    def test_coherent_sum_cancels(self):
        """Two aggressors of opposite sign: their coherent sum is nothing, unlike a power sum."""
        thru = line(40.0)
        a = 0.03 * thru
        m = P.bit_metrics(F, thru, UI, xt=a - a, ramp_s=EDGE)
        self.assertLess(m.xt, 1e-9)
        m2 = P.bit_metrics(F, thru, UI, xt=a + a, ramp_s=EDGE)
        one = P.bit_metrics(F, thru, UI, xt=a, ramp_s=EDGE)
        self.assertAlmostEqual(m2.xt0, 2 * one.xt0, places=6)

    def test_receiver_spreads_the_pulse(self):
        """A receiver filter spreads the pulse into its neighbours (a 4th-order Butterworth
        also overshoots, so h0 alone may rise); a narrow one takes from h0."""
        sharp = P.bit_metrics(F, line(40.0), UI, ramp_s=EDGE)
        rx = P.bit_metrics(F, line(40.0), UI, ramp_s=EDGE, fr=0.75 / UI)
        self.assertGreater(rx.isi, sharp.isi + 0.03)
        narrow = P.bit_metrics(F, line(40.0), UI, ramp_s=EDGE, fr=0.5 / UI)
        self.assertLess(narrow.h0, sharp.h0)

    def test_cut_is_reported(self):
        """A file that stops where the pulse is still strong: the level at its top is kept,
        even where the top falls on a zero of the sinc (40 GHz x 125 ps = 5)."""
        flat = np.ones(len(F), dtype=complex)
        self.assertGreater(P.bit_metrics(F, flat, UI).cut, 0.05)
        f = F[F <= 8e9]
        self.assertGreater(P.bit_metrics(f, flat[:len(f)], UI).cut, 0.2)
        self.assertLess(P.bit_metrics(F, flat, UI, fr=0.75 / UI).cut, 0.01)
        self.assertLess(P.bit_metrics(F, flat, UI, ramp_s=0.3 * UI).cut, 0.02)


if __name__ == "__main__":
    unittest.main()
