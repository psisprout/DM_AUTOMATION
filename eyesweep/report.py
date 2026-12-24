"""CSV files and one self-contained HTML page."""

from __future__ import annotations

import base64
import csv
import json
import math
import os
import struct
import zlib
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import PRBS, VA_CUSTOM, Config
from .eye import CaseResult, EyePicture, picture
from .pattern import base_bits, describe, lane_bits, seeds

Results = Dict[Tuple[float, float], CaseResult]

#: key, title, format digits
METRICS = (
    ("ew_ps", "Min eye width (ps)", 1),
    ("ew_ui", "Min eye width (UI)", 3),
    ("vref", "Best Vref (V)", 3),
    ("eh_mv", "Min eye height, tallest point (mV)", 1),
    ("ew_common_ps", "Min eye width, one strobe for all DQ (ps)", 1),
)
SATURATED = 0.95  # of the eye width at the widest space
RAMP = ("#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e")


def ramp_colour(t: float) -> Tuple[int, int, int]:
    """Light (0) to dark blue (1)."""
    x = min(max(t, 0.0), 1.0) * (len(RAMP) - 1)
    i = min(int(x), len(RAMP) - 2)
    a, b = ([int(h[k:k + 2], 16) for k in (1, 3, 5)] for h in (RAMP[i], RAMP[i + 1]))
    return tuple(int(round(p + (q - p) * (x - i))) for p, q in zip(a, b))


def voltage_range(results: Results) -> Tuple[float, float]:
    """One voltage axis for every eye, so that they compare at a glance."""
    lo, hi = min(r.v_min for r in results.values()), max(r.v_max for r in results.values())
    pad = 0.05 * max(hi - lo, 1e-3)
    return lo - pad, hi + pad


def passes(cfg: Config, res: CaseResult) -> Optional[bool]:
    return res.ew_ps >= cfg.target_ew_ps if cfg.target_ew_ps > 0 else None


def by_length(cfg: Config, results: Results) -> List[dict]:
    """Per length: the smallest space that meets the target (and so does every wider
    one), and the smallest from which the eye hardly grows."""
    out = []
    for length in cfg.lengths():
        row = [results[(s, length)] for s in cfg.spaces() if (s, length) in results]
        if not row:
            continue

        def first(limit: float) -> Optional[float]:
            found = None
            for r in reversed(row):
                if r.ew_ps < limit:
                    break
                found = r.space
            return found

        widest = row[-1].ew_ps
        out.append({"length": length, "target": first(cfg.target_ew_ps) if cfg.target_ew_ps > 0 else None,
                    "saturated": first(SATURATED * widest) if widest > 0 and len(row) > 1 else None,
                    "ew": widest})
    return out


def _num(x: float, digits: int) -> str:
    return "" if x != x else f"{x:.{digits}f}"


def write_matrix(cfg: Config, results: Results, key: str, path: str) -> None:
    """One value of ``METRICS`` as the space x length table; empty where there is no result."""
    title, digits = {k: (t, d) for k, t, d in METRICS}[key]
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow([title] + [f"space {s:g} um" for s in cfg.spaces()])
        for length in cfg.lengths():
            w.writerow([f"length {length:g} mm"] + [
                _num(getattr(results[(s, length)], key), digits) if (s, length) in results else ""
                for s in cfg.spaces()])


def order_text(cfg: Config) -> str:
    return " - ".join({1: "section 1 (fan-out)", 2: "section 2"}[k] for k in cfg.order)


def setup_text(cfg: Config) -> str:
    """Every setting in words, for people; the .json of Save settings is the one to load again."""
    um, mm, ohm, pf, v, mv, ps = "um", "mm", "ohm", "pF", "V", "mV", "ps"
    groups = (
        ("Channel", (
            ("Order", f"IN (TX) - {order_text(cfg)} - OUT (RX)"),
            ("DQ lanes", cfg.lanes))),
        ("Stack (bottom to top)", (
            ("Bottom plane thickness", cfg.t_bot_um, um), ("Dielectric below the trace", cfg.h_below_um, um),
            ("Trace thickness", cfg.t_trace_um, um), ("Dielectric above the trace", cfg.h_above_um, um),
            ("Top plane thickness", cfg.t_top_um, um), ("Dielectric Dk", cfg.er), ("Dielectric Df", cfg.tand),
            ("Conductivity", cfg.sigma, "S/m"), ("Plane material", cfg.planes))),
        ("Section 1: fan-out (fixed)", (
            ("Width", cfg.w1_um, um), ("Space", cfg.s1_um, um), ("Length", cfg.l1_mm, mm))
         if cfg.fanout else (("Length", "0 mm: not in the channel"),)),
        ("Section 2 (sweep)", (
            ("Width", cfg.w2_um, um), ("Space", ", ".join(f"{x:g}" for x in cfg.spaces()), um),
            ("Length", ", ".join(f"{x:g}" for x in cfg.lengths()), mm), ("Cases", len(cfg.cases())))),
        ("Signal", (
            ("Data rate", cfg.data_rate_mtps, "MT/s"), ("UI", round(cfg.ui * 1e12, 3), ps), ("VDDQ", cfg.vddq, v),
            ("Rise / fall time 0-100 %", cfg.ramp_ps, ps),
            ("Source slew rate", round(cfg.vddq / cfg.ramp_ps * 1e3, 4), "V/ns"), ("Pattern", describe(cfg)),
            ("Bits per DQ", lane_bits(cfg).shape[1]))
         + (tuple((f"DQ{i} seed", x) for i, x in enumerate(seeds(cfg))) if cfg.pattern == PRBS else ())
         + ((("Custom bits", "".join(map(str, base_bits(cfg)))),) if cfg.pattern == VA_CUSTOM else ())),
        ("IN (TX) and OUT (RX)", (
            ("TX R", cfg.tx_r, ohm), ("TX C", cfg.tx_c_pf, pf), ("RX R to VSS (LTT)", cfg.rx_r, ohm),
            ("RX C", cfg.rx_c_pf, pf))),
        ("Eye", (
            ("Eye height", cfg.eye_height_mv, mv),
            ("Vref sweep", f"{cfg.vref_start:g} to {cfg.vref_stop:g} V in {cfg.vref_step_mv:g} mV steps"),
            ("Target eye width", *((cfg.target_ew_ps, ps) if cfg.target_ew_ps else ("none",))),
            ("Bits skipped at the start", cfg.skip_bits))),
        ("Simulation", (
            ("Command", cfg.command), ("CPUs per run", cfg.cpu), ("Runs at once", cfg.parallel),
            ("Time limit per run", *((cfg.timeout_min, "min") if cfg.timeout_min else ("none",))),
            ("Time steps per UI", cfg.samples_per_ui), ("Deck options", " | ".join(cfg.options.split("\n"))),
            ("Field solver options", cfg.fsoptions), ("Work dir", os.path.abspath(cfg.work_dir)))),
    )
    out = ["eyesweep simulation setup"]
    for title, rows in groups:
        out += ["", f"[{title}]"]
        for name, value, *unit in rows:
            text = f"{value:.10g}" if isinstance(value, float) else str(value)
            out.append(f"{name:<28}{' '.join([text] + unit)}")
    return "\n".join(out) + "\n"


def write_setup(cfg: Config, path: str) -> None:
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(setup_text(cfg))


def write_csv(cfg: Config, results: Results, folder: str) -> List[str]:
    os.makedirs(folder, exist_ok=True)
    rows = [results[c] for c in cfg.cases() if c in results]
    paths = [os.path.join(folder, "summary.csv")]
    with open(paths[0], "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["space_um", "length_mm", "min_ew_ps", "min_ew_ui", "best_vref_v", "worst_dq",
                    "min_eh_mv", "min_ew_common_strobe_ps", "result", "vref_at_sweep_edge"]
                   + [f"dq{i}_ew_ps" for i in range(cfg.lanes)])
        for r in rows:
            ok = passes(cfg, r)
            w.writerow([f"{r.space:g}", f"{r.length:g}", _num(r.ew_ps, 2), _num(r.ew_ui, 4), _num(r.vref, 4),
                        f"DQ{r.lane}", _num(r.eh_mv, 2), _num(r.ew_common_ps, 2),
                        "" if ok is None else "PASS" if ok else "FAIL", "yes" if r.at_edge else ""]
                       + [_num(x, 2) for x in r.lane_ew_ps])
    for key, _title, _digits in METRICS:
        paths.append(os.path.join(folder, f"matrix_{key}.csv"))
        write_matrix(cfg, results, key, paths[-1])
    paths.append(os.path.join(folder, "setup.txt"))
    write_setup(cfg, paths[-1])
    path = os.path.join(folder, "vref_sweep.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["vref_v"] + [f"s{r.space:g}um_l{r.length:g}mm_min_ew_ps" for r in rows])
        for i, v in enumerate(cfg.vrefs()):
            w.writerow([f"{v:.4f}"] + [f"{r.vref_curve_ps[i]:.2f}" for r in rows])
    return paths + [path]


def rgba(pic: EyePicture) -> np.ndarray:
    """rows x cols x 4: denser = darker blue, empty = clear."""
    grid = np.array([ramp_colour(i / 255) for i in range(256)], dtype=np.uint8)
    d = np.ceil(pic.density * 24) / 24  # few shades: small files, no visible steps
    out = np.empty(d.shape + (4,), dtype=np.uint8)
    out[..., :3] = grid[(255 * (0.25 + 0.75 * d)).astype(int)]
    out[..., 3] = np.where(d > 0, 255, 0)
    return out


def halved(px: np.ndarray) -> np.ndarray:
    """Half size, each pixel the mean of four: lines stay smooth in the small eyes."""
    q = px.astype(np.uint32).reshape(px.shape[0] // 2, 2, px.shape[1] // 2, 2, 4)
    alpha = q[..., 3].sum(axis=(1, 3))
    out = np.empty(alpha.shape + (4,), dtype=np.uint8)
    out[..., :3] = (q[..., :3] * q[..., 3:]).sum(axis=(1, 3)) // np.maximum(alpha, 1)[..., None]
    out[..., 3] = alpha // 4
    return out


def png(pixels: np.ndarray) -> bytes:
    h, w, _ = pixels.shape
    raw = b"".join(b"\0" + pixels[y].tobytes() for y in range(h))

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def write_html(cfg: Config, results: Results, path: str, stopped=lambda: False) -> bool:
    """False if ``stopped()`` turned true on the way: then nothing is written."""
    from .runner import load_waves

    def clean(x):
        return None if isinstance(x, float) and not math.isfinite(x) else x

    cases = {}
    for (s, l) in cfg.cases():
        if stopped():
            return False
        r = results.get((s, l))
        if r is None:
            continue
        item = {k: clean(getattr(r, k)) for k, _, _ in METRICS}
        item.update(lane=r.lane, edge=r.at_edge, lanes=[round(x, 2) for x in r.lane_ew_ps],
                    curve=[round(x, 2) for x in r.vref_curve_ps], ok=passes(cfg, r))
        stored = load_waves(cfg, (s, l))
        if stored is not None:
            pic = picture(cfg, r, stored[0], stored[1], r.lane, cols=1200, rows=760)
            full = rgba(pic)
            item["eye"] = {"png": base64.b64encode(png(full)).decode(),
                           "small": base64.b64encode(png(halved(full))).decode(), "v0": pic.v_min,
                           "v1": pic.v_max, "mask": pic.mask}
        cases[f"{s:g}|{l:g}"] = item
    data = {
        "spaces": [f"{s:g}" for s in cfg.spaces()], "lengths": [f"{l:g}" for l in cfg.lengths()],
        "metrics": METRICS, "cases": cases, "rows": by_length(cfg, results), "vrange": voltage_range(results), "ramp": RAMP,
        "vrefs": [round(v, 6) for v in cfg.vrefs()], "height": cfg.eye_height_mv,
        "target": cfg.target_ew_ps, "saturated": SATURATED, "ui": cfg.ui * 1e12,
        "setup": [
            ["Signal", f"{cfg.data_rate_mtps:g} MT/s (UI {cfg.ui * 1e12:.1f} ps), VDDQ {cfg.vddq:g} V, "
                       f"rise {cfg.ramp_ps:g} ps (0-100 %, {cfg.vddq / cfg.ramp_ps * 1e3:.4g} V/ns), {describe(cfg)}, {cfg.lanes} DQ"],
            ["IN (TX)", f"{cfg.tx_r:g} Ω, {cfg.tx_c_pf:g} pF"],
            ["OUT (RX, LTT)", f"{cfg.rx_r:g} Ω to VSS // {cfg.rx_c_pf:g} pF"],
            ["Channel", f"IN - {order_text(cfg)} - OUT"],
            ["Section 1 (fan-out)", f"width {cfg.w1_um:g} µm, space {cfg.s1_um:g} µm, length {cfg.l1_mm:g} mm"
             if cfg.fanout else "none"],
            ["Section 2 (sweep)", f"width {cfg.w2_um:g} µm, space {cfg.s2_um} µm, length {cfg.l2_mm} mm"],
            ["Stack", f"plane {cfg.t_bot_um:g} / dielectric {cfg.h_below_um:g} + trace {cfg.t_trace_um:g} + "
                      f"{cfg.h_above_um:g} / plane {cfg.t_top_um:g} µm, Dk {cfg.er:g}, Df {cfg.tand:g}"],
            ["Eye", f"height {cfg.eye_height_mv:g} mV (Vref ± {cfg.eye_height_mv / 2:g} mV), Vref "
                    f"{cfg.vref_start:g} to {cfg.vref_stop:g} V in {cfg.vref_step_mv:g} mV steps"],
        ],
    }
    page = os.path.join(os.path.dirname(os.path.abspath(__file__)), "report.html")
    with open(page, encoding="utf-8") as fh:
        html = fh.read()
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html.replace("/*DATA*/null", blob))
    return True


def write_eye_grid(cfg: Config, results: Results, cases: List[Tuple[float, float]], path: str,
                   lane: int = -1) -> int:
    """The chosen eyes laid out as in the table (space across, length down) on one page
    that zooms and pans.  ``lane`` -1 is the worst DQ of each case.  Returns how many were drawn."""
    from .runner import load_waves

    v0, v1 = voltage_range(results)
    cases = [c for c in cases if c in results]
    eyes = {}
    for case in cases:
        stored = load_waves(cfg, case)
        if stored is None:
            continue
        r = results[case]
        dq = lane if lane >= 0 else r.lane
        pic = picture(cfg, r, stored[0], stored[1], dq, cols=1200, rows=760)
        full = rgba(pic)
        eyes[f"{case[0]:g}|{case[1]:g}"] = {
            "big": base64.b64encode(png(full)).decode(),
            "small": base64.b64encode(png(halved(halved(full)))).decode(),
            "v0": pic.v_min, "v1": pic.v_max, "mask": pic.mask, "dq": dq, "ew": round(r.lane_ew_ps[dq], 1),
            "vref": round(r.vref, 4) if r.vref == r.vref else None, "ok": passes(cfg, r)}
    data = {"spaces": [f"{s:g}" for s in sorted({c[0] for c in cases})],
            "lengths": [f"{l:g}" for l in sorted({c[1] for c in cases})],
            "eyes": eyes, "v": [v0, v1], "height": cfg.eye_height_mv,
            "note": f"{cfg.data_rate_mtps:g} MT/s (UI {cfg.ui * 1e12:.1f} ps), IN - {order_text(cfg)} - OUT, "
                    + ("worst DQ of each case" if lane < 0 else f"DQ{lane}")
                    + f", eye height {cfg.eye_height_mv:g} mV"}
    page = os.path.join(os.path.dirname(os.path.abspath(__file__)), "eyes.html")
    with open(page, encoding="utf-8") as fh:
        html = fh.read()
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(html.replace("/*DATA*/null", blob))
    return len(eyes)
