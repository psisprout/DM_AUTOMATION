"""Pulse responses of a channel, and what an eye reads off them.

A single bit (0 -> 1 -> 0, one unit interval ``T`` wide, linear-ramp edges) is
sent through a transfer function ``H(f)`` and sampled every ``T``:

* ``h0``    the main cursor, sampled at ``t0``: the phase within a UI of the peak where
            the peak-distortion eye ``h(t0) - sum_{k != 0} |h(t0 + kT)|`` is largest
            (the eye's centre; the plain peak can sit on ringing at a pulse's corner);
* ``ISI``   ``sum_{k != 0} |h(t0 + kT)|``: the most the other bits can take
            off the eye (peak distortion);
* a crosstalk or reflection pulse ``x(t)``: its peak distortion
  ``sum_k |x(phi + kT)|``, at the victim's sampling phase and at its worst phase.

With every aggressor driven by the same data (the PDA patterns where the other
bits toggle with or against the victim), crosstalk adds as voltages, so its
pulse is that of ``sum_a H_xa(f)`` - the coherent sum - not a power sum.

``H`` is put on a uniform grid from DC (magnitude and unwrapped phase
interpolated; DC is the first point's magnitude, real), multiplied by the
pulse's spectrum ``T sinc(f T)``, the edge ``sinc(f t_ramp)`` and, if given, a
4th-order Butterworth receiver at ``f_r``, tapered over the top tenth of the
file's band, zero-padded and inverse transformed.  The time step is ``T / os``
exactly, so cursors fall on samples.

Whatever the pulse still holds at the file's top frequency is cut off and rings;
``PulseMetrics.cut`` is the pulse's level there over its DC level (its envelope, so
a zero of the sinc does not hide it): a lossy channel is far below 1 %; a short,
flat one with ideal edges and no receiver filter is not.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np

#: cursors looked at before the main one
PRE_UI = 4
#: cursors after the main one: 4 one-way delays (two round trips) and this many more UI
POST_EXTRA_UI = 16
#: the top share of the file's band that is tapered (Hann) to keep the truncation from ringing
TAPER = 0.1


def butterworth4(f: np.ndarray, fr: float) -> np.ndarray:
    """4th-order Butterworth low-pass at ``fr`` (complex, 1 at DC)."""
    s = 1j * np.asarray(f, dtype=float) / fr
    poles = np.exp(1j * np.pi * (2 * np.arange(1, 5) + 3) / 8.0)
    return 1.0 / np.prod(s[:, None] - poles[None, :], axis=1)


@dataclass
class Grid:
    ui: float  # unit interval, s
    os: int  # samples per UI
    m: int  # UI in the time window
    n: int  # samples in the window (os * m)
    df: float  # frequency step of the uniform grid
    n_data: int  # uniform points inside the file's band

    @property
    def dt(self) -> float:
        return self.ui / self.os

    @property
    def freq(self) -> np.ndarray:
        return np.arange(self.n // 2 + 1) * self.df


def make_grid(freq: np.ndarray, ui: float, os_min: int = 32, m_min: int = 64,
              m_max: int = 8192) -> Grid:
    """A time window of ``m`` UI at ``os`` samples per UI.  The window is as long as the
    file's frequency step resolves (so nothing wraps around), the step fine enough
    to hold the file's top frequency."""
    freq = np.asarray(freq, dtype=float)
    fmax = float(freq[-1])
    os = max(os_min, int(math.ceil(2.0 * fmax * ui)))
    os += os % 2
    step = float(np.median(np.diff(freq))) if len(freq) > 1 else fmax
    m = int(math.ceil(1.0 / (step * ui))) if step > 0 else m_min
    m = min(max(m, m_min), m_max)
    n = os * m
    df = 1.0 / (m * ui)
    n_data = min(int(math.floor(fmax / df)) + 1, n // 2 + 1)
    return Grid(ui=ui, os=os, m=m, n=n, df=df, n_data=n_data)


def to_uniform(freq: np.ndarray, h: np.ndarray, fu: np.ndarray) -> np.ndarray:
    """``h`` on the uniform grid ``fu`` (inside the file's band): magnitude and unwrapped
    phase interpolated, DC the first point's magnitude with its phase snapped to 0 or pi."""
    freq = np.asarray(freq, dtype=float)
    h = np.asarray(h, dtype=complex)
    mag = np.abs(h)
    ph = np.unwrap(np.angle(h))
    if freq[0] > 0:
        ph_dc = round(ph[0] / math.pi) * math.pi
        freq = np.concatenate(([0.0], freq))
        mag = np.concatenate(([mag[0]], mag))
        ph = np.concatenate(([ph_dc], ph))
    return np.interp(fu, freq, mag) * np.exp(1j * np.interp(fu, freq, ph))


def pulse(freq: np.ndarray, h: np.ndarray, grid: Grid, ramp_s: float = 0.0,
          fr: float = 0.0) -> np.ndarray:
    """The response to a 1 UI pulse of height 1, sampled at ``grid.dt`` over the window
    (the pulse is centred on t = 0; negative times wrap to the window's end)."""
    fu = grid.freq
    fd = fu[:grid.n_data]
    x = np.zeros(len(fu), dtype=complex)
    spec = to_uniform(freq, h, fd) * np.sinc(fd * grid.ui)
    if ramp_s > 0:
        spec = spec * np.sinc(fd * ramp_s)
    if fr > 0:
        spec = spec * butterworth4(fd, fr)
    fmax = float(freq[-1])
    edge = (1.0 - TAPER) * fmax
    top = fd > edge
    if np.any(top):
        spec[top] *= 0.5 * (1.0 + np.cos(np.pi * (fd[top] - edge) / (TAPER * fmax)))
    x[:grid.n_data] = spec
    # p(t) = integral H(f) T sinc(fT) e^{j2pi ft} df  ->  irfft * T / dt
    return np.fft.irfft(x, grid.n) * grid.os


def post_ui(t0: float, ui: float, m: int) -> int:
    """Cursors after the main one: two round trips of a channel ``t0`` long, and some."""
    k = int(math.ceil(4.0 * max(t0, 0.0) / ui)) + POST_EXTRA_UI
    return max(1, min(k, m - PRE_UI - 1))


def peak_distortion(x: np.ndarray, os: int, center: int, k_lo: int, k_hi: int,
                    skip_center: bool = False) -> Tuple[float, float]:
    """``sum_k |x(t + kT)|`` for k in [k_lo, k_hi], over every phase t within half a UI of
    ``center``: (worst phase, at ``center``).  ``skip_center`` leaves k = 0 out."""
    n = len(x)
    ks = np.arange(k_lo, k_hi + 1)
    if skip_center:
        ks = ks[ks != 0]
    offs = np.arange(-(os // 2), os - os // 2)
    idx = (center + ks[:, None] * os + offs[None, :]) % n
    sums = np.abs(x[idx]).sum(axis=0)
    return float(sums.max()), float(sums[os // 2])


def _sinc_envelope(x: np.ndarray) -> np.ndarray:
    """The envelope of |sinc(x)|: 1 near 0, 1 / (pi x) beyond - not its zeros."""
    x = np.abs(np.asarray(x, dtype=float))
    with np.errstate(divide="ignore"):
        return np.minimum(1.0, 1.0 / (math.pi * x))


def cut_level(freq: np.ndarray, h: np.ndarray, ui: float, ramp_s: float = 0.0,
              fr: float = 0.0) -> float:
    """How much of the pulse's spectrum is left where the file stops, over its DC level:
    the largest envelope over the top tenth of the band (so neither a zero of the sinc nor
    a notch of the channel hides it)."""
    freq = np.asarray(freq, dtype=float)
    top = freq >= (1.0 - TAPER) * freq[-1]
    f = freq[top]
    lvl = np.abs(np.asarray(h)[top]) * _sinc_envelope(f * ui)
    if ramp_s > 0:
        lvl = lvl * _sinc_envelope(f * ramp_s)
    if fr > 0:
        lvl = lvl * np.abs(butterworth4(f, fr))
    dc = abs(to_uniform(freq, h, np.array([0.0]))[0])
    return float(np.max(lvl) / dc) if dc > 0 and len(lvl) else float("nan")


@dataclass
class PulseMetrics:
    h0: float = float("nan")  # main cursor (per unit of source swing)
    t0: float = float("nan")  # when it is sampled (s, from the pulse's centre)
    isi: float = float("nan")  # sum of |h_k|, k != 0
    xt: float = float("nan")  # coherent crosstalk, worst phase
    xt0: float = float("nan")  # coherent crosstalk at the victim's sampling phase
    refl_tx: float = float("nan")  # reflection at the driver, worst phase
    refl_rx: float = float("nan")  # reflection at the receiver, worst phase
    post: int = 0  # cursors summed after the main one
    cut: float = float("nan")  # the pulse's level at the file's top frequency over DC

    @property
    def eye(self) -> float:
        """Inner eye height of the peak-distortion pattern, per unit of swing:
        ``h0 - ISI - XT`` (crosstalk at the sampling phase)."""
        return self.h0 - self.isi - self.xt0


def bit_metrics(freq: np.ndarray, thru: np.ndarray, ui: float, xt: Optional[np.ndarray] = None,
                refl_tx: Optional[np.ndarray] = None, refl_rx: Optional[np.ndarray] = None,
                ramp_s: float = 0.0, fr: float = 0.0, grid: Optional[Grid] = None) -> PulseMetrics:
    """What one bit's eye reads off its pulse responses: ``thru`` its own transfer to the
    receiver, ``xt`` the coherent sum of the aggressors' transfers to it, ``refl_*`` the
    reflection looking into the channel at its driver and its receiver."""
    g = grid or make_grid(freq, ui)
    out = PulseMetrics()
    p = pulse(freq, thru, g, ramp_s, fr)
    i_pk = int(np.argmax(p))
    if not p[i_pk] > 0:
        return out
    t_pk = i_pk * g.dt if i_pk <= g.n // 2 else (i_pk - g.n) * g.dt
    post = post_ui(t_pk, ui, g.m)
    # sample at the eye's centre: the phase within a UI of the peak with the largest
    # peak-distortion eye
    ks = np.arange(-PRE_UI, post + 1)
    ks = ks[ks != 0]
    cand = np.arange(i_pk - g.os, i_pk + g.os + 1)
    isi_c = np.abs(p[(cand[:, None] + ks[None, :] * g.os) % g.n]).sum(axis=1)
    j = int(np.argmax(p[cand % g.n] - isi_c))
    i0 = int(cand[j] % g.n)
    out.h0, out.isi, out.post = float(p[i0]), float(isi_c[j]), post
    out.t0 = i0 * g.dt if i0 <= g.n // 2 else (i0 - g.n) * g.dt
    out.cut = cut_level(freq, thru, ui, ramp_s, fr)
    if xt is not None:
        out.xt, out.xt0 = peak_distortion(pulse(freq, xt, g, ramp_s, fr), g.os, i0, -PRE_UI, post)
    # a reflection starts at the port (t = 0) and lasts as long as the thru's echoes
    if refl_tx is not None:
        out.refl_tx, _ = peak_distortion(pulse(freq, refl_tx, g, ramp_s, fr), g.os, 0,
                                         -PRE_UI, post)
    if refl_rx is not None:
        out.refl_rx, _ = peak_distortion(pulse(freq, refl_rx, g, ramp_s, fr), g.os, 0,
                                         -PRE_UI, post)
    return out
