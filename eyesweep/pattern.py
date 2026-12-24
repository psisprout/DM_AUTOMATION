"""What each lane sends.

PRBS: one period of the same sequence on every lane, each from its own seed.

V/A rotation: ``V`` is the user's pattern and ``A`` its inverse.  One slot is a whole
pattern; slot 0 is V on every lane, then in slot k+1 lane k alone sends V
while every other lane sends A, so each lane once switches against all others::

            T0 T1 T2 T3 ...
    DQ0     V  V  A  A
    DQ1     V  A  V  A
    DQ2     V  A  A  V
"""

from __future__ import annotations

from functools import lru_cache
from typing import List, Tuple

import numpy as np

from .config import PRBS, VA_CUSTOM, VA_PRBS


TAPS = {7: (7, 6), 9: (9, 5), 10: (10, 7), 11: (11, 9), 13: (13, 12, 2, 1), 15: (15, 14)}


@lru_cache(maxsize=None)
def prbs(order: int) -> Tuple[int, ...]:
    """One period, 2^order - 1 bits."""
    state, out = [1] * order, []
    for _ in range(2 ** order - 1):
        out.append(state[-1])
        state = [sum(state[t - 1] for t in TAPS[order]) & 1] + state[:-1]
    return tuple(out)


@lru_cache(maxsize=None)
def shifts(order: int, lanes: int) -> Tuple[int, ...]:
    """Where in the period each lane starts, which is what its seed decides.

    Evenly spread, then moved on until every combination of two bits in a row on a
    lane and the two lanes before it occurs.  Seeds taken blindly can make one lane
    the XOR of two others, and then some crosstalk cases never happen.
    """
    seq = np.array(prbs(order), dtype=np.int64)
    pair = 2 * seq + np.roll(seq, -1)
    out: List[int] = []
    for lane in range(lanes):
        first = lane * len(seq) // lanes
        for at in range(first, first + len(seq)):
            near = [np.roll(pair, -k) for k in out[-2:] + [at]]
            code = sum(x << (2 * i) for i, x in enumerate(near))
            if at % len(seq) not in out and len(np.unique(code)) == 4 ** len(near):
                break
        out.append(at % len(seq))
    return tuple(out)


def seeds(cfg) -> List[str]:
    """Per lane the first ``order`` bits it sends: the register's start, last stage first."""
    seq = prbs(cfg.prbs_order) * 2
    return ["".join(map(str, seq[k:k + cfg.prbs_order])) for k in shifts(cfg.prbs_order, cfg.lanes)]


def describe(cfg) -> str:
    if cfg.pattern == VA_CUSTOM:
        return cfg.pattern
    return f"PRBS{cfg.prbs_order}, " + ("own seed per DQ" if cfg.pattern == PRBS else "V/A rotation")


def base_bits(cfg) -> np.ndarray:
    if cfg.pattern in (PRBS, VA_PRBS):
        if cfg.prbs_order not in TAPS:
            raise ValueError("the PRBS order must be one of " + ", ".join(map(str, TAPS)))
        return np.array(prbs(cfg.prbs_order), dtype=np.int8)
    if cfg.pattern != VA_CUSTOM:
        raise ValueError(f"unknown pattern {cfg.pattern!r}")
    text = "".join(cfg.custom_bits.replace("_", "").split())
    if not text or set(text) - {"0", "1"}:
        raise ValueError("the custom pattern must be 0s and 1s")
    if len(set(text)) < 2:
        raise ValueError("the custom pattern needs both 0 and 1")
    return np.array([int(c) for c in text], dtype=np.int8)


def slots(lanes: int) -> List[str]:
    """One string per lane, one V / A letter per slot."""
    return ["V" + "".join("V" if k == lane else "A" for k in range(lanes)) for lane in range(lanes)]


def lane_bits(cfg) -> np.ndarray:
    """Bits, lanes x bit times."""
    v = base_bits(cfg)
    if cfg.pattern == PRBS:
        return np.array([np.roll(v, -k) for k in shifts(cfg.prbs_order, cfg.lanes)])
    return np.array([np.concatenate([v if s == "V" else 1 - v for s in row])
                     for row in slots(cfg.lanes)], dtype=np.int8)


def used_bits(cfg) -> np.ndarray:
    """Which bit times count in the eye (the first ``skip_bits`` of the PRBS or of each slot do not)."""
    n = len(base_bits(cfg))
    return np.tile(np.arange(n) >= cfg.skip_bits, 1 if cfg.pattern == PRBS else cfg.lanes + 1)
