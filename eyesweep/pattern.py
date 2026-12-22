"""The victim / aggressor pattern.

``V`` is the user's pattern and ``A`` its inverse.  One slot is a whole
pattern; slot 0 is V on every lane, then in slot k+1 lane k alone sends V
while every other lane sends A, so each lane once switches against all others::

            T0 T1 T2 T3 ...
    DQ0     V  V  A  A
    DQ1     V  A  V  A
    DQ2     V  A  A  V
"""

from __future__ import annotations

from typing import List

import numpy as np


def prbs(order: int) -> List[int]:
    """One period: x^7+x^6+1 or x^9+x^5+1."""
    tap = {7: 6, 9: 5}[order]
    state = [1] * order
    out = []
    for _ in range(2 ** order - 1):
        out.append(state[-1])
        state = [state[order - 1] ^ state[tap - 1]] + state[:-1]
    return out


def base_bits(cfg) -> np.ndarray:
    if cfg.pattern == "prbs7":
        return np.array(prbs(7), dtype=np.int8)
    if cfg.pattern == "prbs9":
        return np.array(prbs(9), dtype=np.int8)
    if cfg.pattern != "custom":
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
    """Bits, lanes x (slots * pattern length)."""
    v = base_bits(cfg)
    return np.array([np.concatenate([v if s == "V" else 1 - v for s in row])
                     for row in slots(cfg.lanes)], dtype=np.int8)


def used_bits(cfg) -> np.ndarray:
    """Which bit times count in the eye (the first ``skip_bits`` of each slot do not)."""
    n = len(base_bits(cfg))
    return np.tile(np.arange(n) >= cfg.skip_bits, cfg.lanes + 1)
