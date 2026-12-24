"""Checking against ADS: files to build the same circuit there, and the comparison.

ADS waveforms go through the same eye calculation as the HSPICE ones, so a
difference comes from the simulators and not from how the eye is measured.
"""

from __future__ import annotations

import csv
import math
import os
import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

import numpy as np

from .config import Config, case_name
from .deck import _pwl, delay, stop_time
from .eye import CaseResult, evaluate
from .pattern import lane_bits
from .runner import Case, load_waves

LIMIT_UI = 0.03  # eye width difference still called a match

Waves = Tuple[np.ndarray, np.ndarray]


def ads_dir(cfg: Config) -> str:
    return os.path.join(cfg.out_dir, "ads")


def corners(cfg: Config) -> List[Case]:
    s, l = cfg.spaces(), cfg.lengths()
    return sorted({(a, b) for a in (s[0], s[-1]) for b in (l[0], l[-1])})


# ----------------------------------------------------------------------
# export
# ----------------------------------------------------------------------


def setup_text(cfg: Config) -> str:
    up = (cfg.h_above_um + cfg.t_trace_um, cfg.h_below_um)
    down = (cfg.h_above_um, cfg.h_below_um + cfg.t_trace_um)
    n = cfg.lanes
    cases = corners(cfg)
    step = cfg.ui / cfg.samples_per_ui
    lines = [
        "eyesweep과 같은 회로를 ADS에 만들기 위한 값",
        "=" * 60,
        "",
        "[1] MLSUBSTRATE3 (layer 1 = 맨 위, layer 3 = 맨 아래로 적음)",
        f"  Er[1] = {cfg.er:g}      Er[2] = {cfg.er:g}",
        f"  TanD[1] = {cfg.tand:g}   TanD[2] = {cfg.tand:g}",
        f"  T[1] = {cfg.t_top_um:g} um   T[2] = {cfg.t_trace_um:g} um   T[3] = {cfg.t_bot_um:g} um",
        f"  Cond[1] = Cond[2] = Cond[3] = {cfg.sigma:g} S/m"
        + ("   (HSPICE 덱의 plane은 PEC: Cond[1], Cond[3]은 아주 크게)" if cfg.planes == "pec" else ""),
        "  LayerType[1] = ground   LayerType[2] = signal   LayerType[3] = ground",
        "  유전체 높이 H는 trace 두께가 어느 유전체로 들어가느냐에 따라 둘 중 하나:",
        f"    (A) trace가 위로 자람:   H[1] = {up[0]:g} um, H[2] = {up[1]:g} um",
        f"    (B) trace가 아래로 자람: H[1] = {down[0]:g} um, H[2] = {down[1]:g} um",
        f"  어느 쪽이든 두 plane 사이는 {sum(up):g} um여야 합니다.",
        "  ADS 도움말에서 T의 방향을 못 찾으면 이렇게 가려냅니다. trace 위/아래 높이가 같은 stack으로",
        "  (A)와 (B)의 Z0를 각각 구해서",
        "    - Z0가 다르면: 높은 쪽이 맞음 (틀린 쪽은 trace가 plane에 붙어 Z0가 낮아짐)",
        "    - Z0가 같으면: H에 trace 두께가 들어가지 않는 것이므로",
        f"      H[1] = {cfg.h_above_um:g} um, H[2] = {cfg.h_below_um:g} um",
        "  거칠기는 0, 유전체 손실은 주파수에 따라 Dk가 변하지 않는 모델로.",
        "",
        f"[2] 선로: ML{n}CTL_C {'두 개를 직렬로' if cfg.fanout else '하나'}, Layer = 2",
        "  순서: IN - " + " - ".join(f"{k}번 구간" for k in cfg.order) + " - OUT",
        "  1번 구간 (fan-out): 없음" if not cfg.fanout else
        f"  1번 구간 (fan-out): W = {cfg.w1_um:g} um, S = {cfg.s1_um:g} um, Length = {cfg.l1_mm:g} mm",
        f"  2번 구간 (sweep):   W = {cfg.w2_um:g} um, S와 Length는 아래 case",
        "",
        "[3] DQ마다",
        f"  소스 -> 직렬 R {cfg.tx_r:g} Ohm -> IN 노드, IN에서 GND로 C {cfg.tx_c_pf:g} pF",
        f"  OUT 노드에서 GND로 R {cfg.rx_r:g} Ohm, C {cfg.rx_c_pf:g} pF",
        f"  OUT 노드 이름: out1 (DQ0) ... out{n} (DQ{n - 1})",
        "",
        "[4] 소스: VtBitSeq",
        f"  Vlow = 0 V, Vhigh = {cfg.vddq:g} V, Rate = {cfg.data_rate_mtps:g} MHz (bit rate)",
        f"  Rise = Fall = {cfg.ramp_ps:g} psec (0-100 %, 직선)",
        "  BitSeq = bitseq.txt의 DQ별 줄 (따옴표 포함해 붙여넣기)",
        "  소스 파형을 한 번 그려서 dq*_pwl.csv와 edge가 같은지 확인하세요.",
        "",
        "[5] Transient",
        f"  StopTime = {max(stop_time(cfg, l) for _, l in cases) * 1e9:.4f} nsec (가장 긴 case 기준)",
        f"  MaxTimeStep = {step * 1e12:.4g} psec",
        "",
        "[6] Case와 결과 파일 이름 (이 폴더에 저장)",
    ]
    lines += [f"  2번 구간 S = {s:g} um, Length = {l:g} mm  ->  {case_name(s, l)}.csv" for s, l in cases]
    lines += [
        "  다른 case도 같은 이름 규칙이면 같이 비교합니다.",
        "",
        "[7] 결과 저장",
        f"  Data Display에서 time, out1 ... out{n}을 한 표(List)로 만들고 CSV나 텍스트로 내보냅니다.",
        "  시간과 전압의 유효숫자는 8자리 이상으로 늘리세요. 모자라면 비교할 때 알려 줍니다.",
        "  단위(psec, mV)가 붙어 있어도 읽습니다.",
        "",
    ]
    return "\n".join(lines)


def export(cfg: Config) -> str:
    """Write the ADS folder; result files already there are left alone."""
    folder = ads_dir(cfg)
    os.makedirs(folder, exist_ok=True)
    bits = lane_bits(cfg)
    with open(os.path.join(folder, "ads_setup.txt"), "w", encoding="utf-8-sig") as fh:
        fh.write(setup_text(cfg))
    with open(os.path.join(folder, "bitseq.txt"), "w", encoding="utf-8") as fh:
        for i, row in enumerate(bits):
            fh.write(f'DQ{i} "{"".join(map(str, row))}"\n')
    for i, row in enumerate(bits):
        flat = _pwl(row, cfg)
        with open(os.path.join(folder, f"dq{i}_pwl.csv"), "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time_s", "volt"])
            w.writerows(zip(flat[::2], flat[1::2]))
    return folder


# ----------------------------------------------------------------------
# reading what ADS exported
# ----------------------------------------------------------------------

_PREFIX = {"": 1.0, "f": 1e-15, "p": 1e-12, "n": 1e-9, "u": 1e-6, "m": 1e-3, "k": 1e3}
_VALUE = re.compile(r"^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*([fpnumk]?)(?:seconds?|sec|s|volts?|v)?$", re.I)
_LANE = re.compile(r"(?<![a-z])(out|dq)[_\[]?(\d+)(?!\d)", re.I)


def _value(cell: str) -> Optional[float]:
    m = _VALUE.match(cell.strip())
    return float(m.group(1)) * _PREFIX[m.group(2).lower()] if m else None


def _cells(line: str) -> List[str]:
    line = line.strip().strip("\ufeff")
    if re.search(r"[,;\t]", line):
        cells = [c.strip().strip('"') for c in re.split(r"[,;\t]", line)]
        while cells and not cells[-1]:
            cells.pop()
        return cells
    # "10.0 psec 0.1 V": the unit belongs to the number before it
    return re.sub(r"(?<=[\d.])\s+(?=[fpnumk]?(?:sec|s|V)\b)", "", line, flags=re.I).split()


def read_waves(cfg: Config, path: str, length: float) -> Waves:
    """(time, samples x lanes) of an exported table.  ValueError says what is wrong with it."""
    tables: List[Tuple[List[str], List[List[float]]]] = []
    header: List[str] = []
    fresh = True
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        for line in fh:
            cells = _cells(line)
            if not cells:
                continue
            try:
                row: List[Optional[float]] = [float(c) for c in cells]
            except ValueError:
                row = [_value(c) for c in cells]
            if len(row) < 2 or any(v is None for v in row):
                if any(v is None for v in row):
                    header, fresh = cells, True
                continue
            if fresh or len(row) != len(tables[-1][1][0]):
                tables.append((header, []))
                fresh = False
            tables[-1][1].append(row)  # type: ignore[arg-type]
    if not tables:
        raise ValueError("no table of numbers in it")

    named: Dict[int, Waves] = {}
    plain: List[Waves] = []
    for names, rows in tables:
        data = np.array(rows)
        width = data.shape[1]
        if len(names) == width - 1:
            names = ["time"] + names
        names = names if len(names) == width else [""] * width
        time = data[:, 0]
        for c in range(1, width):
            if re.search(r"\btime\b", names[c], re.I):  # x, y, x, y ... columns
                time = data[:, c]
                continue
            m = _LANE.search(names[c])
            if m:
                named.setdefault(int(m.group(2)) - (m.group(1).lower() == "out"), (time, data[:, c]))
            else:
                plain.append((time, data[:, c]))
    if not named and len(plain) == cfg.lanes:  # no usable names, but the right number of columns
        named = dict(enumerate(plain))
    missing = [i for i in range(cfg.lanes) if i not in named]
    if missing:
        raise ValueError("no column for " + ", ".join(f"out{i + 1} (DQ{i})" for i in missing))

    stop = stop_time(cfg, length)
    lanes = []
    for i in range(cfg.lanes):
        t, v = named[i]
        scale = next((f for f in (1.0, 1e-9, 1e-12) if 0.9 < t.max() * f / stop < 3), 1.0)
        t = t * scale
        keep = np.concatenate(([True], t[1:] > np.maximum.accumulate(t)[:-1]))
        if keep.mean() < 0.9:
            raise ValueError("the time column repeats values: export it with more digits")
        t, v = t[keep], v[keep]
        if t[-1] < lane_bits(cfg).shape[1] * cfg.ui + delay(cfg, length):
            raise ValueError(f"it ends at {t[-1] * 1e9:.4g} ns, the pattern needs {stop * 1e9:.4g} ns")
        if np.median(np.diff(t)) > cfg.ui / 10:
            raise ValueError(f"the time step ({np.median(np.diff(t)) * 1e12:.3g} ps) is too coarse for this eye")
        lanes.append((t, v))
    t0 = lanes[0][0]
    return t0, np.stack([np.interp(t0, t, v) for t, v in lanes], axis=1)


# ----------------------------------------------------------------------
# comparison
# ----------------------------------------------------------------------


@dataclass
class Comparison:
    case: Case
    problem: str = ""
    hspice: Optional[CaseResult] = None
    ads: Optional[CaseResult] = None
    delay_ps: float = 0.0  # ADS later than HSPICE
    rms_mv: float = 0.0  # after taking that delay out, all lanes
    max_mv: float = 0.0
    max_at: Tuple[int, float] = (0, 0.0)  # lane, time of the largest difference
    waves: Optional[Tuple[Waves, Waves]] = None  # HSPICE, ADS (delay taken out)

    @property
    def ew_diff_ps(self) -> float:
        return self.ads.ew_ps - self.hspice.ew_ps

    def match(self, cfg: Config) -> bool:
        return abs(self.ew_diff_ps) * 1e-12 <= LIMIT_UI * cfg.ui


def _offset(cfg: Config, a: Waves, b: Waves, length: float) -> float:
    """How much later ``b`` is, from the best overlap within 3 UI."""
    ui = cfg.ui
    grid = np.arange(4 * ui + delay(cfg, length), min(300, lane_bits(cfg).shape[1] - 4) * ui, ui / 16)
    ref = np.stack([np.interp(grid, a[0], a[1][:, i]) for i in range(cfg.lanes)])

    def error(shift: float) -> float:
        got = np.stack([np.interp(grid + shift, b[0], b[1][:, i]) for i in range(cfg.lanes)])
        return float(((got - ref) ** 2).mean())

    best, step = 0.0, ui / 8
    tries = np.arange(-24, 25) * step
    while step > 1e-15:
        best = min((best + d for d in tries), key=error)
        step /= 4
        tries = np.arange(-4, 5) * step
    return best


def compare(cfg: Config, case: Case, path: str) -> Comparison:
    out = Comparison(case)
    ours = load_waves(cfg, case)
    if ours is None:
        out.problem = "no HSPICE result for this case with the present settings"
        return out
    try:
        theirs = read_waves(cfg, path, case[1])
    except (OSError, ValueError) as exc:
        out.problem = f"{os.path.basename(path)}: {exc}"
        return out
    late = _offset(cfg, ours, theirs, case[1])
    theirs = (theirs[0] - late, theirs[1])
    out.delay_ps = late * 1e12
    t = ours[0]
    t = t[(t > 4 * cfg.ui + delay(cfg, case[1])) & (t < lane_bits(cfg).shape[1] * cfg.ui)]
    diff = np.stack([np.interp(t, theirs[0], theirs[1][:, i]) - np.interp(t, ours[0], ours[1][:, i])
                     for i in range(cfg.lanes)])
    lane, k = np.unravel_index(int(np.argmax(np.abs(diff))), diff.shape)
    out.rms_mv, out.max_mv = float(np.sqrt((diff ** 2).mean())) * 1e3, float(abs(diff[lane, k])) * 1e3
    out.max_at = (int(lane), float(t[k]))
    out.hspice, out.ads = evaluate(cfg, *case, *ours), evaluate(cfg, *case, *theirs)
    out.waves = (ours, theirs)
    return out


def result_files(cfg: Config) -> List[Tuple[Case, str]]:
    """``s5um_l40mm.csv`` (or .txt) in the ADS folder."""
    found = []
    try:
        names = sorted(os.listdir(ads_dir(cfg)))
    except OSError:
        return []
    for name in names:
        m = re.match(r"^s([\d.]+)um_l([\d.]+)mm\.(csv|txt)$", name, re.I)
        if m:
            found.append(((float(m.group(1)), float(m.group(2))), os.path.join(ads_dir(cfg), name)))
    return sorted(found)


def table(cfg: Config, rows: List[Comparison]) -> List[List[str]]:
    """Header and one row per case, for the CSV, the window and the console."""
    out = [["Space (µm)", "Length (mm)", "Result", "EW HSPICE (ps)", "EW ADS (ps)", "EW diff (ps)", "EW diff (% UI)",
            "Vref HSPICE (V)", "Vref ADS (V)", "Worst HSPICE", "Worst ADS", "ADS delay (ps)",
            "RMS diff (mV)", "Max diff (mV)"]]
    for r in rows:
        head = [f"{r.case[0]:g}", f"{r.case[1]:g}"]
        if r.problem:
            out.append(head + [r.problem] + [""] * 11)
            continue
        h, a = r.hspice, r.ads
        out.append(head + ["match" if r.match(cfg) else f"over {LIMIT_UI * 100:g} % UI"]
                   + [f"{h.ew_ps:.2f}", f"{a.ew_ps:.2f}", f"{r.ew_diff_ps:+.2f}",
                           f"{r.ew_diff_ps * 1e-10 / cfg.ui:+.2f}"]
                   + ["none" if math.isnan(x.vref) else f"{x.vref:.3f}" for x in (h, a)]
                   + [f"DQ{h.lane}", f"DQ{a.lane}", f"{r.delay_ps:+.2f}", f"{r.rms_mv:.2f}", f"{r.max_mv:.2f}"])
    return out


def write_table(cfg: Config, rows: List[Comparison]) -> str:
    path = os.path.join(ads_dir(cfg), "compare.csv")
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        csv.writer(fh).writerows(table(cfg, rows))
    return path
