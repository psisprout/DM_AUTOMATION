"""The HSPICE deck of one (space, length) case.

IN: ideal 0 / VDDQ source - Rtx - (Ctx) - section 1 (fan-out) - section 2 -
(Crx, Rrx to VSS): OUT, or section 2 first when the fan-out is at OUT,
or section 2 alone when section 1 has no length.  Both sections are W-elements whose RLGC HSPICE's 2D
field solver gets from the stack.
"""

from __future__ import annotations

import math
from typing import Iterable, List

import numpy as np

from .pattern import lane_bits

C0 = 299792458.0


def delay(cfg, length_mm: float) -> float:
    """Flight time of both sections."""
    return (cfg.l1_mm + length_mm) * 1e-3 * math.sqrt(cfg.er) / C0


def stop_time(cfg, length_mm: float) -> float:
    return (lane_bits(cfg).shape[1] + 5) * cfg.ui + delay(cfg, length_mm)


def _wrap(tokens: Iterable[str], width: int = 78) -> List[str]:
    lines, cur = [], ""
    for tok in tokens:
        if cur and len(cur) + 1 + len(tok) > width:
            lines.append(cur)
            cur = "+"
        cur = f"{cur} {tok}" if cur else tok
    return lines + [cur]


def _pwl(bits: np.ndarray, cfg) -> List[str]:
    """Edges start on the bit boundary; the first level is there from t = 0."""
    ui, ramp = cfg.ui, cfg.ramp
    level = [cfg.vddq * int(b) for b in bits]
    out = ["0", f"{level[0]:g}"]
    for k in range(1, len(bits)):
        if bits[k] != bits[k - 1]:
            out += [f"{k * ui:.9g}", f"{level[k - 1]:g}", f"{k * ui + ramp:.9g}", f"{level[k]:g}"]
    return out


def _line_model(cfg, name: str, width: float, space: float) -> List[str]:
    y = cfg.t_bot_um + cfg.h_below_um
    out = [f".shape trace_{name} RECTANGLE WIDTH={width:g}u HEIGHT={cfg.t_trace_um:g}u",
           f".model {name} W MODELTYPE=FieldSolver LAYERSTACK=stack FSOPTIONS=fsopt",
           f"+ RLGCFILE={name}.rlgc"]
    for i in range(cfg.lanes):
        out.append(f"+ CONDUCTOR=(SHAPE=trace_{name} ORIGIN=({i * (width + space):.9g}u,{y:g}u) "
                   "MATERIAL=metal)")
    return out


def deck_text(cfg, space: float, length: float) -> str:
    n = range(1, cfg.lanes + 1)
    plane = "PEC" if cfg.planes == "pec" else "metal"
    ends = ("OUT", "IN") if cfg.reverse else ("IN", "OUT")
    dielectric = cfg.h_below_um + cfg.t_trace_um + cfg.h_above_um
    lines = [f"* eyesweep: section 2 space {space:g} um, length {length:g} mm"]
    lines += [x for x in cfg.options.splitlines() if x.strip()]
    lines += [
        "",
        "* stack, bottom to top: plane, dielectric with the traces in it, plane",
        f".material metal METAL CONDUCTIVITY={cfg.sigma:g}",
        f".material diel DIELECTRIC ER={cfg.er:g} LOSSTANGENT={cfg.tand:g}",
        f".layerstack stack LAYER=({plane},{cfg.t_bot_um:g}u) LAYER=(diel,{dielectric:g}u) "
        f"LAYER=({plane},{cfg.t_top_um:g}u)",
        f".fsoptions fsopt {cfg.fsoptions}".rstrip(),
        "",
    ]
    if cfg.fanout:
        lines += [f"* section 1 ({ends[0]}, fan-out): width {cfg.w1_um:g} um, space {cfg.s1_um:g} um",
                  *_line_model(cfg, "sec1", cfg.w1_um, cfg.s1_um)]
    else:
        ends = ("", "IN to OUT, no fan-out")
    lines += [f"* section 2 ({ends[1]}): width {cfg.w2_um:g} um, space {space:g} um",
              *_line_model(cfg, "sec2", cfg.w2_um, space), ""]
    where = {2: ("in", "out")}
    if cfg.fanout:
        where = dict(zip(cfg.order, (("in", "mid"), ("mid", "out"))))
    for k in sorted(where):
        a, b = where[k]
        nodes = [f"{a}{i}" for i in n] + ["0"] + [f"{b}{i}" for i in n] + ["0"]
        lines += _wrap([f"W{k}"] + nodes + [f"FSMODEL=sec{k}", f"N={cfg.lanes}",
                                            f"L={cfg.l1_mm if k == 1 else length:g}m"])
    bits = lane_bits(cfg)
    for i in n:
        lines += ["", f"* DQ{i - 1}", f"Rtx{i} src{i} in{i} {cfg.tx_r:g}"]
        if cfg.tx_c_pf > 0:
            lines.append(f"Ctx{i} in{i} 0 {cfg.tx_c_pf:g}p")
        lines.append(f"Rrx{i} out{i} 0 {cfg.rx_r:g}")
        if cfg.rx_c_pf > 0:
            lines.append(f"Crx{i} out{i} 0 {cfg.rx_c_pf:g}p")
        lines += _wrap([f"Vsrc{i}", f"src{i}", "0", "PWL("] + _pwl(bits[i - 1], cfg) + [")"])
    lines += ["", f".tran {cfg.ui / cfg.samples_per_ui:.9g} {stop_time(cfg, length):.9g}"]
    lines += _wrap([".print", "tran"] + [f"v(out{i})" for i in n])
    lines += [".end", ""]
    return "\n".join(lines)
