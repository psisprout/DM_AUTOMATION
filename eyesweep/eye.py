"""The eye with known bits.

For every sampling phase the lowest "1" and the highest "0" over all bits are
the inner contour of the eye.  At a given Vref the eye is open where the lowest
1 is at least Vref + height/2 and the highest 0 at most Vref - height/2; the
eye width is the length of that stretch.  So the Vref sweep needs no
simulation.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Tuple

import numpy as np

from .deck import delay
from .pattern import lane_bits, used_bits


@dataclass
class CaseResult:
    space: float
    length: float
    ew_ps: float = 0.0  # min over lanes at the best Vref, each lane at its own phase
    ew_ui: float = 0.0
    vref: float = float("nan")  # best Vref, one for all lanes
    lane: int = 0  # the lane with that min
    eh_mv: float = 0.0  # min over lanes of each lane's tallest opening
    ew_common_ps: float = 0.0  # one strobe phase for all lanes (their skew counts), same Vref
    lane_ew_ps: List[float] = field(default_factory=list)
    lane_eh_mv: List[float] = field(default_factory=list)
    vref_curve_ps: List[float] = field(default_factory=list)  # min EW per swept Vref
    v_min: float = 0.0  # of the OUT waveforms, all lanes
    v_max: float = 0.0
    at_edge: bool = False  # best Vref is the first / last of the sweep


def contour(cfg, length: float, time: np.ndarray, volt: np.ndarray,
            bits: np.ndarray) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(phase, lowest 1, highest 0); phase counts from the 50 % point of the bit's own edge at IN."""
    ui = cfg.ui
    span = delay(cfg, length) + 4 * ui
    phase = np.arange(0.0, span, ui / cfg.samples_per_ui)
    use = np.flatnonzero(used_bits(cfg))
    start = use * ui + cfg.ramp / 2
    low, high = np.full(len(phase), np.inf), np.full(len(phase), -np.inf)
    ones = bits[use] == 1
    for part in range(0, len(use), 1024):
        t0, one = start[part:part + 1024], ones[part:part + 1024]
        v = np.interp((t0[:, None] + phase[None, :]).ravel(), time, volt).reshape(len(t0), -1)
        if one.any():
            low = np.minimum(low, v[one].min(axis=0))
        if not one.all():
            high = np.maximum(high, v[~one].max(axis=0))
    return phase, low, high


def widest(phase: np.ndarray, f: np.ndarray) -> Tuple[float, float]:
    """Start and end of the longest stretch with f >= 0, crossings interpolated."""
    pos = np.concatenate(([False], f >= 0, [False]))
    a = np.flatnonzero(~pos[:-1] & pos[1:])
    b = np.flatnonzero(pos[:-1] & ~pos[1:]) - 1
    if not len(a):
        return 0.0, 0.0
    left, right = phase[a].copy(), phase[b].copy()
    m = a > 0
    left[m] -= (phase[a[m]] - phase[a[m] - 1]) * f[a[m]] / (f[a[m]] - f[a[m] - 1])
    m = b < len(f) - 1
    right[m] += (phase[b[m] + 1] - phase[b[m]]) * f[b[m]] / (f[b[m]] - f[b[m] + 1])
    k = int(np.argmax(right - left))
    return float(left[k]), float(right[k])


def widths(phase, low, high, vrefs, half: float) -> np.ndarray:
    keep = np.flatnonzero(low - high >= 2 * half)
    if not len(keep):
        return np.zeros(len(vrefs))
    cut = slice(max(keep[0] - 1, 0), keep[-1] + 2)
    p, lo, hi = phase[cut], low[cut], high[cut]
    out = np.empty(len(vrefs))
    for i, v in enumerate(vrefs):
        a, b = widest(p, np.minimum(lo - v - half, v - half - hi))
        out[i] = b - a
    return out


def evaluate(cfg, space: float, length: float, time: np.ndarray, volts: np.ndarray) -> CaseResult:
    """``volts`` is samples x lanes."""
    vrefs = np.array(cfg.vrefs())
    half = cfg.eye_height_mv * 1e-3 / 2
    bits = lane_bits(cfg)
    res = CaseResult(space, length, v_min=float(volts.min()), v_max=float(volts.max()))
    curves, lows, highs = [], [], []
    phase = np.zeros(0)
    for i in range(cfg.lanes):
        phase, low, high = contour(cfg, length, time, volts[:, i], bits[i])
        curves.append(widths(phase, low, high, vrefs, half))
        res.lane_eh_mv.append(max(0.0, float((low - high).max())) * 1e3)
        lows.append(low)
        highs.append(high)
    table = np.array(curves) * 1e12  # lanes x Vref
    worst = table.min(axis=0)
    res.vref_curve_ps = [float(x) for x in worst]
    res.eh_mv = min(res.lane_eh_mv)
    best = float(worst.max())
    if best <= 0:
        res.lane = int(np.argmin(res.lane_eh_mv))
        res.lane_ew_ps = [0.0] * cfg.lanes
        return res
    ties = np.flatnonzero(worst >= best - 1e-6)  # a flat top: take its middle
    k = int(ties[len(ties) // 2])
    res.ew_ps, res.ew_ui, res.vref = float(worst[k]), float(worst[k]) * 1e-12 / cfg.ui, float(vrefs[k])
    res.lane_ew_ps = [float(x) for x in table[:, k]]
    res.lane = int(np.flatnonzero(table[:, k] <= table[:, k].min() + 0.01)[0])  # equal lanes: the first
    res.at_edge = len(vrefs) > 1 and k in (0, len(vrefs) - 1)
    common = widths(phase, np.min(lows, axis=0), np.max(highs, axis=0), vrefs[k:k + 1], half)
    res.ew_common_ps = float(common[0]) * 1e12
    return res


@dataclass
class EyePicture:
    density: np.ndarray  # rows (top = v_max) x columns, 0..1
    v_min: float
    v_max: float
    mask: Tuple[float, float]  # open stretch at Vref, UI from the picture's middle
    vref: float


def picture(cfg, res: CaseResult, time, volts, lane: int, cols: int = 1600, rows: int = 1000) -> EyePicture:
    """Overlay of every counted bit of one lane, 2 UI wide, opening in the middle."""
    bits, ui = lane_bits(cfg)[lane], cfg.ui
    phase, low, high = contour(cfg, res.length, time, volts[:, lane], bits)
    half = cfg.eye_height_mv * 1e-3 / 2
    a = b = 0.0
    if res.vref == res.vref:
        a, b = widest(phase, np.minimum(low - res.vref - half, res.vref - half - high))
    mid = (a + b) / 2 if b > a else float(phase[int(np.argmax(low - high))])
    x = np.linspace(-1.0, 1.0, cols)  # UI
    t0 = np.flatnonzero(used_bits(cfg)) * ui + cfg.ramp / 2 + mid
    inside = volts[(time >= t0[0] - ui) & (time <= t0[-1] + ui), lane]
    pad = 0.06 * max(float(np.ptp(inside)), 1e-3)
    v0, v1 = float(inside.min()) - pad, float(inside.max()) + pad
    # every trace is a solid line: in each column it covers the rows from its
    # level there to its level in the next column, and one more for thickness
    edges = np.zeros((rows + 1) * cols)
    column = np.arange(cols)
    for part in range(0, len(t0), 256):
        v = np.interp((t0[part:part + 256, None] + x[None, :] * ui).ravel(), time, volts[:, lane])
        row = np.clip((v1 - v) / (v1 - v0) * rows, 0, rows - 1).astype(int).reshape(-1, cols)
        after = np.concatenate((row[:, 1:], row[:, -1:]), axis=1)
        first, last = np.minimum(row, after), np.minimum(np.maximum(row, after) + 2, rows)
        edges += np.bincount((first * cols + column).ravel(), minlength=len(edges))
        edges -= np.bincount((last * cols + column).ravel(), minlength=len(edges))
    dens = np.log1p(np.cumsum(edges.reshape(rows + 1, cols), axis=0)[:rows])
    return EyePicture(dens / max(dens.max(), 1e-9), v0, v1, ((a - mid) / ui, (b - mid) / ui), res.vref)
