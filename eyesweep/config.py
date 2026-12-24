"""Everything the user sets, with the checks that must pass before a run."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from typing import List, Tuple

COMMANDS = (
    "primesim_sub -spice -cpu {cpu} -i {deck}",  # what chanxt's TDR tab runs
    "hspice -mt {cpu} -i {deck} -o {base}",
)
PRBS, VA_PRBS, VA_CUSTOM = PATTERNS = ("PRBS, own seed per DQ", "V/A rotation, PRBS", "V/A rotation, custom")
PRBS_ORDERS = (7, 9, 10, 11, 13, 15)
_OLD_PATTERNS = {"prbs7": (VA_PRBS, 7), "prbs9": (VA_PRBS, 9), "custom": (VA_CUSTOM, 7)}
PLANES = ("conductor", "pec")
DIRECTIONS = ("fan-out at IN", "fan-out at OUT")


@dataclass
class Config:
    # signal
    data_rate_mtps: float = 3600.0
    vddq: float = 1.2
    ramp_ps: float = 75.0  # 0-100 %, constant slew rate
    pattern: str = PRBS
    prbs_order: int = 7
    custom_bits: str = ""
    # driver / receiver, LTT: the receiver's R goes to VSS
    tx_r: float = 37.5
    tx_c_pf: float = 1.0
    rx_r: float = 50.0
    rx_c_pf: float = 1.0
    # stack, bottom to top
    t_bot_um: float = 10.0
    h_below_um: float = 20.0
    t_trace_um: float = 10.0
    h_above_um: float = 20.0
    t_top_um: float = 10.0
    er: float = 3.5
    tand: float = 0.01
    sigma: float = 5.8e7
    planes: str = "conductor"
    # section 1 (fan-out, fixed) and section 2 (swept); which of them the driver sees first
    direction: str = DIRECTIONS[0]
    w1_um: float = 12.0
    s1_um: float = 5.0
    l1_mm: float = 5.0  # 0 = no section 1: section 2 alone from IN to OUT
    w2_um: float = 20.0
    s2_um: str = "5:25:5"
    l2_mm: str = "5:40:5"
    # eye
    eye_height_mv: float = 50.0
    vref_start: float = 0.0
    vref_stop: float = 0.5
    vref_step_mv: float = 1.0
    target_ew_ps: float = 0.0  # 0 = no pass / fail
    skip_bits: int = 0  # left out at the start of every pattern slot
    # run
    samples_per_ui: int = 100
    lanes: int = 8
    work_dir: str = "eyesweep_run"
    command: str = COMMANDS[0]
    cpu: int = 4
    parallel: int = 4
    timeout_min: float = 0.0  # per case; 0 = wait as long as it takes
    options: str = ".option probe post=1\n.option ingold=2 numdgt=8"
    fsoptions: str = "ACCURACY=HIGH PRINTDATA=YES COMPUTE_GO=YES COMPUTE_GD=YES COMPUTE_RO=YES COMPUTE_RS=YES"

    # -- derived -------------------------------------------------------
    @property
    def ui(self) -> float:
        return 1e-6 / self.data_rate_mtps

    @property
    def ramp(self) -> float:
        return self.ramp_ps * 1e-12

    @property
    def voh(self) -> float:
        """DC high level at the receiver (line resistance left out)."""
        return self.vddq * self.rx_r / (self.rx_r + self.tx_r)

    @property
    def reverse(self) -> bool:
        return self.fanout and self.direction == DIRECTIONS[1]

    @property
    def fanout(self) -> bool:
        return self.l1_mm > 0

    @property
    def order(self) -> Tuple[int, ...]:
        """The sections from IN to OUT."""
        return (2,) if not self.fanout else (2, 1) if self.reverse else (1, 2)

    @property
    def out_dir(self) -> str:
        """Where results go: each order of the sections has its own folder, so none overwrites another."""
        folder = os.path.abspath(self.work_dir)
        return os.path.join(folder, {(1, 2): "", (2, 1): "fanout_at_out", (2,): "no_fanout"}[self.order]).rstrip(os.sep)

    def spaces(self) -> List[float]:
        return parse_list(self.s2_um)

    def lengths(self) -> List[float]:
        return parse_list(self.l2_mm)

    def cases(self) -> List[Tuple[float, float]]:
        return [(s, l) for s in self.spaces() for l in self.lengths()]

    def vrefs(self) -> List[float]:
        step = self.vref_step_mv * 1e-3
        n = int((self.vref_stop - self.vref_start) / step + 1e-6)
        return [self.vref_start + i * step for i in range(n + 1)]

    # -- checks --------------------------------------------------------
    def problems(self) -> List[str]:
        out = []
        positive = ("data_rate_mtps", "vddq", "ramp_ps", "tx_r", "rx_r", "t_bot_um", "h_below_um",
                    "t_trace_um", "h_above_um", "t_top_um", "sigma", "w2_um", "vref_step_mv")
        if self.fanout:
            positive += ("w1_um", "s1_um")
        for name in positive:
            if not getattr(self, name) > 0:
                out.append(f"{name} must be above 0")
        for name in ("tx_c_pf", "rx_c_pf", "tand", "eye_height_mv", "target_ew_ps", "skip_bits",
                     "timeout_min", "l1_mm"):
            if getattr(self, name) < 0:
                out.append(f"{name} must not be negative")
        for name, low in (("lanes", 1), ("cpu", 1), ("parallel", 1), ("samples_per_ui", 16)):
            if getattr(self, name) < low:
                out.append(f"{name} must be at least {low}")
        if self.er < 1:
            out.append("er must be at least 1")
        if self.vref_stop < self.vref_start:
            out.append("Vref stop is below Vref start")
        for label, text in (("space", self.s2_um), ("length", self.l2_mm)):
            try:
                if min(parse_list(text)) <= 0:
                    out.append(f"every section 2 {label} must be above 0")
            except ValueError as exc:
                out.append(f"section 2 {label}: {exc}")
        if self.direction not in DIRECTIONS:
            out.append(f"direction must be one of {', '.join(DIRECTIONS)}")
        if self.planes not in PLANES:
            out.append(f"planes must be one of {', '.join(PLANES)}")
        if not out and self.ramp >= self.ui:
            out.append(f"the 0-100 % rise time ({self.ramp * 1e12:.4g} ps) is not shorter than "
                       f"one UI ({self.ui * 1e12:.4g} ps)")
        try:
            from .pattern import base_bits
            if self.skip_bits >= len(base_bits(self)):
                out.append("skip_bits leaves no bit of the pattern")
        except ValueError as exc:
            out.append(str(exc))
        if not self.work_dir.strip():
            out.append("choose a working directory")
        try:
            if not self.command.format(deck="d", deck_abs="d", base="b", dir=".", cpu=1).strip():
                out.append("the run command is empty")
        except (KeyError, IndexError, ValueError):
            out.append("the run command may only use {deck} {deck_abs} {base} {dir} {cpu}")
        return out

    # -- file ----------------------------------------------------------
    def save(self, path: str) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(asdict(self), fh, indent=2, ensure_ascii=False)

    @classmethod
    def load(cls, path: str) -> "Config":
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
        if not isinstance(raw, dict):
            raise ValueError("not an eyesweep settings file")
        if "rise_ps" in raw and "ramp_ps" not in raw:  # files from before: 10-90 %
            try:
                raw["ramp_ps"] = round(float(raw.pop("rise_ps")) / 0.8, 9)
            except (TypeError, ValueError):
                raise ValueError("rise_ps is not a number")
        if raw.get("pattern") in _OLD_PATTERNS and "prbs_order" not in raw:  # they were all V/A rotations
            raw["pattern"], raw["prbs_order"] = _OLD_PATTERNS[raw["pattern"]]
        unknown = sorted(set(raw) - set(cls.__dataclass_fields__))
        if unknown:
            raise ValueError("unknown setting(s): " + ", ".join(unknown))
        base = cls()
        for key, value in raw.items():
            kind = type(getattr(base, key))
            try:
                raw[key] = kind(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key}: {value!r} is not a {kind.__name__}")
        return cls(**raw)


def parse_list(text: str) -> List[float]:
    """``5:25:5`` (start:stop:step), ``5, 8, 12`` or a mix, sorted without repeats."""
    out = []
    for part in str(text).replace(";", ",").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            nums = [float(x) for x in part.split(":")]
        except ValueError:
            raise ValueError(f"{part!r} is not a number or start:stop:step")
        if len(nums) == 1:
            out.append(nums[0])
        elif len(nums) == 3 and nums[2] > 0 and nums[1] >= nums[0]:
            n = int((nums[1] - nums[0]) / nums[2] + 1e-6)
            if n > 10000:
                raise ValueError(f"{part!r} has too many points")
            out += [nums[0] + i * nums[2] for i in range(n + 1)]
        else:
            raise ValueError(f"{part!r} is not start:stop:step")
    if not out:
        raise ValueError("no value given")
    return sorted({round(x, 6) for x in out})


def case_name(space: float, length: float) -> str:
    return f"s{space:g}um_l{length:g}mm"


def case_dir(cfg: Config, space: float, length: float) -> str:
    return os.path.join(cfg.out_dir, case_name(space, length))
