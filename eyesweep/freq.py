"""Frequency response of each case, and how it relates to the eye.

One more run per case (``<case>/freq``): a fast edge on one DQ at a time,
through the channel with the eye's TX and RX, and through the same channel
between 50 ohm.  The spectrum of the output's slope over that of the edge's slope is the frequency response.

The channel is linear, so the same responses give the eye's waveforms back.
That allows what a simulation cannot: the eye without crosstalk, or with only
the crosstalk below some frequency.
"""

from __future__ import annotations

import csv
import math
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import Config, case_name
from .deck import Edges, edges, freq_deck, freq_probes, freq_stop, stop_time
from .eye import CaseResult, contour, evaluate, widest
from .pattern import lane_bits
from .runner import Case, Kind, Runner, load_waves

FREQ = Kind("freq", freq_deck, freq_probes, freq_stop, lambda cfg, length: edges(cfg, length).step)

#: key, title, digits.  Worst DQ of the case; "Nyquist" is half the data rate.
METRICS = (
    ("loss", "Eye circuit: loss at Nyquist (dB)", 2),
    ("bw", "Eye circuit: -3 dB bandwidth (GHz)", 2),
    ("xt", "Eye circuit: crosstalk at Nyquist (dB)", 1),
    ("sxr", "Eye circuit: signal / crosstalk at Nyquist (dB)", 1),
    ("icn", "Eye circuit: integrated crosstalk (mV rms)", 2),
    ("il", "50 ohm: insertion loss at Nyquist (dB)", 2),
    ("rl", "50 ohm: worst S11 up to Nyquist (dB)", 1),
    ("next", "50 ohm: worst near-end crosstalk up to Nyquist (dB)", 1),
    ("fext", "50 ohm: worst far-end crosstalk up to Nyquist (dB)", 1),
)
SETTLED = 0.002  # part of an edge's effect that may still move in the last tenth of its slot


def db(x) -> np.ndarray:
    return 20 * np.log10(np.maximum(np.abs(x), 1e-6))


def power_sum(h: np.ndarray) -> np.ndarray:
    """frequency x lane: all other DQs onto each lane."""
    p = np.abs(h) ** 2
    return np.sqrt(np.maximum(p.sum(axis=2) - np.einsum("fii->fi", p), 0))


@dataclass
class FreqResult:
    space: float
    length: float
    f: np.ndarray  # Hz, for the curves
    through: np.ndarray  # frequency x lane, eye circuit, relative to DC
    cross: np.ndarray  # the same for all other DQs together
    s21: np.ndarray
    s11: np.ndarray
    near: np.ndarray  # near-end crosstalk, power sum
    far: np.ndarray
    lane: int = 0  # the eye's worst DQ
    metrics: Dict[str, float] = field(default_factory=dict)
    ew_ps: float = float("nan")  # of the eye simulation
    rebuilt_ps: float = 0.0  # the same from the frequency response
    alone_ps: float = 0.0  # without crosstalk
    band: List[Tuple[float, float]] = field(default_factory=list)  # crosstalk kept up to (Hz), eye width (ps)
    note: str = ""

    @property
    def eye_ps(self) -> float:
        return self.ew_ps if self.ew_ps == self.ew_ps else self.rebuilt_ps


@dataclass
class Spectra:
    f: np.ndarray
    p: Edges
    n: int  # FFT length
    eye: np.ndarray  # f x lane at OUT x driven lane
    sa: np.ndarray
    sb: np.ndarray
    left: float  # largest movement in the last tenth of a slot, relative to the largest swing


def spectra(cfg: Config, length: float, time: np.ndarray, volts: np.ndarray) -> Spectra:
    p, lanes = edges(cfg, length), cfg.lanes
    count = int(round((p.slot - cfg.ui) / p.step))
    n = 2 ** math.ceil(math.log2(2 * count))
    f = np.fft.rfftfreq(n, p.step)
    grid = np.arange(count) * p.step
    source = np.fft.rfft(np.diff(np.interp(grid, [0, p.rise], [0, 1]), prepend=0), n)
    use = f <= 0.8 / p.rise  # the edge has no energy at 1 / rise
    out = np.zeros((int(use.sum()), 3 * lanes, lanes), dtype=complex)
    left = 0.0
    for k in range(lanes):
        t = p.start(k, cfg.ui) + grid
        v = np.stack([np.interp(t, time, volts[:, c]) for c in range(3 * lanes)], axis=1).astype(float)
        v -= v[0]
        left = max(left, float(np.ptp(v[-(count // 10):], axis=0).max() / max(np.abs(v).max(), 1e-12)))
        out[:, :, k] = (np.fft.rfft(np.diff(v, axis=0, prepend=np.zeros((1, 3 * lanes))), n, axis=0)[use].T / source[use]).T
    eye, sa, sb = out[:, :lanes], 2 * out[:, lanes:2 * lanes], 2 * out[:, 2 * lanes:]
    return Spectra(f[use], p, n, eye, sa - np.eye(lanes), sb, left)


def steps(cfg: Config, s: Spectra) -> Tuple[np.ndarray, int]:
    """What each OUT gains per time step (UI / (per_ui / 2)) after a 0 to 1 source edge, and where t = 0 is."""
    x = s.f * s.p.rise
    taper = np.where(x < 0.6, 1.0, np.cos(np.clip((x - 0.6) / 0.2, 0, 1) * math.pi / 2) ** 2)
    edge = np.sinc(s.f * cfg.ramp) * np.exp(-1j * math.pi * s.f * cfg.ramp) * taper
    full = np.zeros((s.n // 2 + 1,) + s.eye.shape[1:], dtype=complex)
    full[:len(s.f)] = s.eye * edge[:, None, None]
    before = s.n // 8  # room for what the band limit puts before t = 0
    level = np.cumsum(np.roll(np.fft.irfft(full, s.n, axis=0), before, axis=0), axis=0)[::2]
    return np.diff(level, axis=0, prepend=np.zeros((1,) + level.shape[1:])), before // 2


class Rebuilt:
    """The eye run's OUT waveforms from the frequency response, own signal and crosstalk apart."""

    def __init__(self, cfg: Config, length: float, s: Spectra) -> None:
        bits, per_ui, lanes = lane_bits(cfg).astype(int), s.p.per_ui // 2, cfg.lanes
        gain, before = steps(cfg, s)
        size = math.ceil(stop_time(cfg, length) / cfg.ui * per_ui)  # as long as the eye run
        self.n = 2 ** math.ceil(math.log2(size + len(gain)))
        self.dt = cfg.ui / per_ui
        self.time = np.arange(size) * self.dt
        self.cut = slice(before, before + size)
        self.bits, self.vddq = bits, cfg.vddq
        dc = gain.sum(axis=0) * cfg.vddq
        jumps = np.zeros((lanes, self.n))
        jumps[:, np.arange(1, bits.shape[1]) * per_ui] = np.diff(bits, axis=1) * cfg.vddq
        drive = [np.fft.rfft(e) for e in jumps]
        self.own = np.empty((size, lanes))
        self.other = np.empty((size, lanes))
        self._cross, self._start = [], []
        for i in range(lanes):
            cross, start = np.zeros(self.n // 2 + 1, dtype=complex), 0.0
            for j in range(lanes):
                y = drive[j] * np.fft.rfft(gain[:, i, j], self.n)
                if i == j:
                    self.own[:, i] = self._wave(y, dc[i, i] * bits[i, 0])
                else:
                    cross += y
                    start += dc[i, j] * bits[j, 0]
            self.other[:, i] = self._wave(cross, start)
            self._cross.append(cross)
            self._start.append(start)

    def _wave(self, spectrum: np.ndarray, start: float) -> np.ndarray:
        return start + np.cumsum(np.fft.irfft(spectrum, self.n))[self.cut]

    def other_below(self, lane: int, limit: float) -> np.ndarray:
        """Crosstalk with a soft edge around ``limit`` (Hz), so that the cut itself rings little."""
        f = np.fft.rfftfreq(self.n, self.dt)
        keep = np.cos(np.clip((f / limit - 0.75) / 0.5, 0, 1) * math.pi / 2) ** 2
        return self._wave(self._cross[lane] * keep, self._start[lane])


def width_at(cfg: Config, length: float, time, volt, lane: int, vref: float) -> float:
    phase, low, high = contour(cfg, length, time, volt, lane_bits(cfg)[lane])
    half = cfg.eye_height_mv * 1e-3 / 2
    a, b = widest(phase, np.minimum(low - vref - half, vref - half - high))
    return (b - a) * 1e12


def analyse(cfg: Config, case: Case, time: np.ndarray, volts: np.ndarray,
            eye: Optional[CaseResult] = None) -> FreqResult:
    s = spectra(cfg, case[1], time, volts)
    nyquist = cfg.data_rate_mtps * 1e6 / 2
    diag = lambda h: np.einsum("fii->fi", h)
    dc = np.abs(diag(s.eye)[0])
    through, cross = diag(s.eye) / dc, power_sum(s.eye) / dc
    s21, s11, near, far = diag(s.sb), diag(s.sa), power_sum(s.sa), power_sum(s.sb)

    built = Rebuilt(cfg, case[1], s)
    whole = evaluate(cfg, case[0], case[1], built.time, built.own + built.other)
    alone = evaluate(cfg, case[0], case[1], built.time, built.own)
    lane = eye.lane if eye is not None else whole.lane
    band = []
    if whole.vref == whole.vref:
        for part in (0.25, 0.5, 0.75, 1, 1.25, 1.5, 2, 2.5, 3, 4, 5, 6):
            v = built.own[:, lane] + built.other_below(lane, part * nyquist)
            band.append((part * nyquist, width_at(cfg, case[1], built.time, v, lane, whole.vref)))
        band.insert(0, (0.0, width_at(cfg, case[1], built.time, built.own[:, lane], lane, whole.vref)))

    at = lambda h: np.array([np.interp(nyquist, s.f, np.abs(h[:, i])) for i in range(cfg.lanes)])
    low = s.f <= nyquist
    down = [np.flatnonzero(np.abs(through[:, i]) < 10 ** -0.15) for i in range(cfg.lanes)]
    density = cfg.vddq ** 2 * cfg.ui / 2 * (np.sinc(s.f * cfg.ui) * np.sinc(s.f * cfg.ramp)) ** 2  # random bits
    noise = np.sqrt((density[:, None] * power_sum(s.eye) ** 2).sum(axis=0) * (s.f[1] - s.f[0]))
    metrics = {
        "loss": float(-db(at(through)).min()),
        "bw": min(float(s.f[d[0]]) if len(d) else float(s.f[-1]) for d in down) / 1e9,
        "xt": float(db(at(cross)).max()),
        "sxr": float((db(at(through)) - db(at(cross))).min()),
        "icn": float(noise.max()) * 1e3,
        "il": float(-db(at(s21)).min()),
        "rl": float(db(s11[low]).max()),
        "next": float(db(near[low]).max()),
        "fext": float(db(far[low]).max()),
    }
    show = np.linspace(0, min(8 * nyquist, s.f[-1]), 400)
    pick = lambda h: np.stack([np.interp(show, s.f, np.abs(h[:, i])) for i in range(cfg.lanes)], axis=1)
    notes = []
    if s.left > SETTLED:
        notes.append(f"{s.left * 100:.2g} % of the step still moves at the end of its slot")
    res = FreqResult(case[0], case[1], show, pick(through), pick(cross), pick(s21), pick(s11), pick(near), pick(far),
                     lane, metrics, eye.ew_ps if eye is not None else float("nan"), whole.ew_ps, alone.ew_ps, band)
    if eye is not None and abs(res.rebuilt_ps - res.ew_ps) > 0.03 * cfg.ui * 1e12:
        notes.append(f"rebuilt eye width differs by {res.rebuilt_ps - res.ew_ps:+.1f} ps from the simulated one")
    res.note = "; ".join(notes)
    return res


class FreqRunner(Runner):
    KIND = FREQ

    def _evaluate(self, case: Case, got, state: str) -> None:
        stored = load_waves(self.cfg, case)
        eye = evaluate(self.cfg, case[0], case[1], *stored) if stored is not None else None
        res = analyse(self.cfg, case, got[0], got[1], eye)
        self.results[case] = res
        self.log(f"{case_name(*case)}: loss {res.metrics['loss']:.1f} dB, crosstalk {res.metrics['xt']:.1f} dB at "
                 f"Nyquist" + (f" - {res.note}" if res.note else ""))
        self.on_case(case, state, res.note, res)


def link(results: Dict[Case, FreqResult], key: str) -> float:
    """Correlation (-1 .. 1) of a metric with the eye width over the cases; nan if it cannot be told."""
    x = np.array([r.metrics[key] for r in results.values()])
    y = np.array([r.eye_ps for r in results.values()])
    if len(x) < 4 or np.ptp(x) < 1e-9 or np.ptp(y) < 1e-9:
        return float("nan")
    return float(np.corrcoef(x, y)[0, 1])


HEAD = ("Space (µm)", "Length (mm)", "Eye width (ps)", "Rebuilt (ps)", "No crosstalk (ps)", "Lost to crosstalk (ps)",
        "Lost to ISI (ps)", "Worst DQ")


def table(cfg: Config, results: Dict[Case, FreqResult]) -> List[List[str]]:
    """Heading and one row per case.  The two losses add up to UI - rebuilt eye width."""
    rows = [list(HEAD) + [t for _, t, _ in METRICS] + ["Note"]]
    for case in cfg.cases():
        r = results.get(case)
        if r is None:
            continue
        rows.append([f"{r.space:g}", f"{r.length:g}", f"{r.ew_ps:.1f}" if r.ew_ps == r.ew_ps else "not run",
                     f"{r.rebuilt_ps:.1f}", f"{r.alone_ps:.1f}", f"{r.alone_ps - r.rebuilt_ps:.1f}",
                     f"{cfg.ui * 1e12 - r.alone_ps:.1f}", f"DQ{r.lane}"]
                    + [f"{r.metrics[k]:.{d}f}" for k, _, d in METRICS] + [r.note])
    return rows


def write_csv(cfg: Config, results: Dict[Case, FreqResult], folder: str) -> str:
    """freq_summary.csv, and freq_curves/<case>.csv (dB, the eye's worst DQ)."""
    path = os.path.join(folder, "freq_summary.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerows(table(cfg, results))
        w.writerow([])
        w.writerow(["Correlation with the eye width", "r"])
        for key, title, _ in METRICS:
            r = link(results, key)
            w.writerow([title, f"{r:.3f}" if r == r else ""])
    curves = os.path.join(folder, "freq_curves")
    os.makedirs(curves, exist_ok=True)
    for case, r in results.items():
        with open(os.path.join(curves, case_name(*case) + ".csv"), "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(["freq_GHz", "eye_circuit_through_dB", "eye_circuit_crosstalk_dB", "S21_dB", "S11_dB",
                        "NEXT_powersum_dB", "FEXT_powersum_dB"])
            cols = [db(x[:, r.lane]) for x in (r.through, r.cross, r.s21, r.s11, r.near, r.far)]
            for k, f in enumerate(r.f):
                w.writerow([f"{f / 1e9:.5g}"] + [f"{c[k]:.3f}" for c in cols])
    return path
