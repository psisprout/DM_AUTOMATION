"""Eye data against the channel's metrics, bit by bit.

How well do the three metrics of a bit explain its eye (simulated or measured)?

* ``IL``    VTF-IL at the receiver   (``VTF``    IN -> OUT)
* ``RL``    VTF-RL at the driver     (``VTF_RL`` at the IN port)
* ``PSXT``  VTF-PSXT at the receiver (``PS_VTF`` at the OUT port)

and ``IL-PSXT`` (signal over crosstalk, dB) on top.  With the S-parameter basis
the plain IL / RL / PSXT items are used instead.

Each metric is read two ways:

* ``nyq``  its dB value at the net's Nyquist frequency;
* ``wtd``  its power averaged over every frequency, weighted by the spectrum
           of the data - the weighting IEEE 802.3 uses for integrated
           crosstalk noise (ICN)::

               W(f) = sinc^2(f / fb) / (1 + (f / ft)^4) / (1 + (f / fr)^8)

           fb the bit rate, ft = 0.2365 / t_r (20-80 % edge of the driver),
           fr the receiver bandwidth; the metric is
           ``10 log10( sum W |M|^2 df / sum W df )``.

Per scenario, target (eye width in ps, eye height in mV) and way of reading:
Pearson r with its 95 % interval, Spearman rho, the slope (target per dB), the
correlation inside bytes (each byte's means removed, so what a byte shares -
its Vref, its strobe - does not count), the metrics' correlation with each
other, and a linear fit of the target on the three metrics together
(standardised weights, leave-one-out R^2, variance inflation).
"""

from __future__ import annotations

import csv
import datetime
import json
import math
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .analysis import Analysis, Key

BASES = ("vtf", "s")
BASIS_LABELS = {"vtf": "VTF (Ron / ODT / C_io terminations)", "s": "S-parameter (Z0 reference)"}
METRICS = ("IL", "RL", "PSXT")
DERIVED = "IL-PSXT"
ALL_METRICS = METRICS + (DERIVED,)
METHODS = ("nyq", "wtd")
METHOD_LABELS = {"nyq": "at Nyquist", "wtd": "data-spectrum weighted"}
TARGETS = ("eye_ps", "eye_mv")
TARGET_LABELS = {"eye_ps": "Eye width (ps)", "eye_mv": "Eye height (mV)"}
TARGET_UNITS = {"eye_ps": "ps", "eye_mv": "mV"}
RISE_DEFS = ("20-80", "10-90")
#: a Gaussian edge's 20-80 % time over its 10-90 % time
G2080_PER_1090 = 1.6832424 / 2.5631031
#: f_t = FT_FACTOR / t_r(20-80 %)  (IEEE 802.3 ICN)
FT_FACTOR = 0.2365
#: below this share of the weight inside the file's frequency range, warn
MIN_COVERAGE = 0.95
#: a bit whose leverage in the three-metric fit is above this is named in the note
HIGH_LEVERAGE = 0.8
_Z95 = 1.959964

_KINDS = {
    "vtf": {"IL": "VTF", "RL": "VTF_RL", "PSXT": "PS_VTF"},
    "s": {"IL": "IL", "RL": "RL", "PSXT": "PSXT"},
}


def metric_label(basis: str, metric: str) -> str:
    """``VTF-IL@RX``, ``VTF-RL@TX``, ``VTF-PSXT@RX``, ``VTF-IL - VTF-PSXT``."""
    pre = "VTF-" if basis == "vtf" else ""
    return {
        "IL": f"{pre}IL@RX",
        "RL": f"{pre}RL@TX",
        "PSXT": f"{pre}PSXT@RX",
        DERIVED: f"{pre}IL - {pre}PSXT",
    }[metric]


def metric_keys(basis: str, scen: str, net: str, tx: str, rx: str) -> Dict[str, Key]:
    k = _KINDS[basis]
    return {
        "IL": Key(scen, k["IL"], rx, net, "", tx),
        "RL": Key(scen, k["RL"], tx, net),
        "PSXT": Key(scen, k["PSXT"], rx, net),
    }


# ----------------------------------------------------------------------
# settings
# ----------------------------------------------------------------------


@dataclass
class EyeSettings:
    csv: str = ""  # the eye data
    model: str = ""  # model of rows with no model column ("" = the analysed model, if only one)
    basis: str = "vtf"
    rise_ps: float = 0.0  # driver edge; 0 = no transmitter filter in the weighting
    rise_def: str = "20-80"  # what rise_ps measures: "20-80" or "10-90" %
    rx_bw: float = 0.75  # receiver bandwidth f_r / f_b; 0 = no receiver filter
    worst: int = 3  # bits marked as the worst in the report

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "EyeSettings":
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        s = cls(**known)
        if s.basis not in BASES:
            s.basis = "vtf"
        if s.rise_def not in RISE_DEFS:
            s.rise_def = "20-80"
        return s

    def rise_2080_s(self) -> float:
        """The driver's 20-80 % edge in seconds (a 10-90 % value converted as a Gaussian edge)."""
        t = max(float(self.rise_ps or 0.0), 0.0) * 1e-12
        return t * G2080_PER_1090 if self.rise_def == "10-90" else t

    def describe_weight(self) -> str:
        tr = self.rise_2080_s()
        ft = f"f_t = {FT_FACTOR} / {tr * 1e12:.4g} ps (20-80 %)" if tr > 0 else "no TX filter"
        fr = f"f_r = {self.rx_bw:g} f_b" if self.rx_bw > 0 else "no RX filter"
        return f"W(f) = sinc²(f/f_b) · 1/(1+(f/f_t)⁴) · 1/(1+(f/f_r)⁸);  {ft};  {fr}"


# ----------------------------------------------------------------------
# the weighting
# ----------------------------------------------------------------------


def weight(f, fb: float, ft: float = 0.0, fr: float = 0.0) -> np.ndarray:
    """Data-spectrum weight ``sinc^2(f/fb) / (1+(f/ft)^4) / (1+(f/fr)^8)``."""
    f = np.asarray(f, dtype=float)
    w = np.sinc(f / fb) ** 2
    if ft > 0:
        w = w / (1.0 + (f / ft) ** 4)
    if fr > 0:
        w = w / (1.0 + (f / fr) ** 8)
    return w


def bin_widths(f) -> np.ndarray:
    """Trapezoid widths of a (possibly uneven) grid; the first point also covers DC up to it."""
    f = np.asarray(f, dtype=float)
    if len(f) < 2:
        return np.ones_like(f)
    d = np.empty_like(f)
    d[1:-1] = (f[2:] - f[:-2]) / 2.0
    d[0] = f[0] + (f[1] - f[0]) / 2.0
    d[-1] = (f[-1] - f[-2]) / 2.0
    return d


def weight_total(fb: float, ft: float = 0.0, fr: float = 0.0, span: float = 40.0) -> float:
    """``∫_0^∞ W df``, numerically to ``span·fb`` plus the 1/f² tail beyond."""
    f = np.linspace(0.0, span * fb, 200001)
    w = weight(f, fb, ft, fr)
    body = float(np.sum((w[1:] + w[:-1]) * np.diff(f)) / 2.0)
    fend = f[-1]
    filt = 1.0
    if ft > 0:
        filt /= 1.0 + (fend / ft) ** 4
    if fr > 0:
        filt /= 1.0 + (fend / fr) ** 8
    return body + fb / (2.0 * math.pi ** 2 * span) * filt


def weighted_db(f, p, w) -> float:
    """``10 log10(sum W p df / sum W df)``."""
    d = bin_widths(f)
    den = float(np.sum(w * d))
    if den <= 0:
        return float("nan")
    num = float(np.sum(w * np.asarray(p, dtype=float) * d))
    return 10.0 * math.log10(max(num / den, 1e-30))


# ----------------------------------------------------------------------
# eye data in
# ----------------------------------------------------------------------


@dataclass
class EyeRow:
    line: int
    net: str
    scenario: str = ""
    model: str = ""
    byte: str = ""
    rx: str = ""
    values: Dict[str, float] = field(default_factory=dict)  # target -> value


#: accepted column names, compared without case, spaces, units or punctuation
COLUMNS = {
    "scenario": ("scenario", "scen", "case", "mode", "direction", "dir"),
    "net": ("net", "bit", "victim", "signal", "pin", "name", "netname"),
    "model": ("model", "alias", "channel", "file"),
    "byte": ("byte", "lane", "bytelane", "group"),
    "rx": ("rx", "obs", "observedat", "receiver", "rxside", "out"),
    "eye_ps": ("eyeps", "eyewidth", "eyewidthps", "ew", "ewps", "eyeopening", "eyeopeningps",
               "eyeopen", "eyeopenps", "width", "widthps", "eyewidthpsec", "timingmarginps"),
    "eye_mv": ("eyemv", "eyeheight", "eyeheightmv", "eh", "ehmv", "height", "heightmv"),
}


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _number(text: str) -> float:
    s = text.strip()
    if not s:
        return float("nan")
    try:
        return float(s)
    except ValueError:
        m = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*[a-zA-Zµ]*\s*$", s)
        return float(m.group(1)) if m else float("nan")


def _read_text(path: str) -> str:
    for enc in ("utf-8-sig", "cp949", "latin-1"):
        try:
            with open(path, encoding=enc, newline="") as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
    raise ValueError(f"{path}: cannot read the text")  # pragma: no cover - latin-1 reads anything


def parse_eye_csv(text: str, source: str = "eye data") -> List[EyeRow]:
    """Rows of an eye table: a net column and eye width (ps) and / or height (mV),
    optionally scenario, model, byte and receiving side.  Comma, semicolon or tab."""
    text = text.lstrip("\ufeff")
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#")]
    if not lines:
        raise ValueError(f"{source}: empty")
    first = lines[0]
    delim = max((",", ";", "\t"), key=first.count)
    reader = csv.reader(lines, delimiter=delim)
    header = next(reader)
    norm = [_norm(h) for h in header]
    cols: Dict[str, int] = {}
    for what, names in COLUMNS.items():
        for i, h in enumerate(norm):
            if h in names and i not in cols.values():
                cols[what] = i
                break
    if "net" not in cols:
        raise ValueError(f"{source}: no net column (one of: net, bit, victim, signal) "
                         f"in {', '.join(header)}")
    if "eye_ps" not in cols and "eye_mv" not in cols:
        raise ValueError(f"{source}: no eye column (eye_ps / eye width, or eye_mv / eye height) "
                         f"in {', '.join(header)}")
    out = []
    for n, rec in enumerate(reader, start=2):
        def get(what: str) -> str:
            i = cols.get(what)
            return rec[i].strip() if i is not None and i < len(rec) else ""

        net = get("net")
        if not net:
            continue
        row = EyeRow(line=n, net=net, scenario=get("scenario"), model=get("model"),
                     byte=get("byte"), rx=get("rx"))
        for t in TARGETS:
            if t in cols:
                v = _number(get(t))
                if math.isfinite(v):
                    row.values[t] = v
        if row.values:
            out.append(row)
    if not out:
        raise ValueError(f"{source}: no row with an eye value")
    return out


def read_eye_csv(path: str) -> List[EyeRow]:
    return parse_eye_csv(_read_text(path), os.path.basename(path))


# ----------------------------------------------------------------------
# bytes
# ----------------------------------------------------------------------


def guess_bytes(nets: Sequence[str]) -> Dict[str, str]:
    """Byte of a net from its name: DQ n -> n // 8, DM / DMI / DBI / DQS / RDQS / WCK n -> n,
    with the channel letter or number in front (``A0``, ``1``).  Others: ""."""
    from .connect import net_group, net_keys

    out = {}
    for name, k in net_keys(list(nets)).items():
        grp, chan = net_group(k)
        if k.index is None:
            out[name] = ""
            continue
        if grp == "DQ":
            b = k.index // 8
        elif grp in ("DM", "DMI", "DBI", "DQS", "RDQS", "WCK"):
            b = k.index
        else:
            out[name] = ""
            continue
        out[name] = f"{chan}{b}" if chan else str(b)
    return out


# ----------------------------------------------------------------------
# results
# ----------------------------------------------------------------------


@dataclass
class Bit:
    model: str
    scenario: str
    net: str
    tx: str
    rx: str
    byte: str
    gbps: float
    eye: Dict[str, float]
    nyq: Dict[str, float] = field(default_factory=dict)  # metric -> dB at Nyquist
    wtd: Dict[str, float] = field(default_factory=dict)  # metric -> weighted dB
    coverage: float = float("nan")  # share of the weight inside the file's range
    pred: Dict[str, float] = field(default_factory=dict)  # "method|target" -> fitted value

    def metric(self, method: str, metric: str) -> float:
        return (self.nyq if method == "nyq" else self.wtd).get(metric, float("nan"))


@dataclass
class Stat:
    scenario: str
    target: str
    method: str
    metric: str
    n: int
    r: float
    r_lo: float
    r_hi: float
    rho: float
    slope: float  # target per dB
    intercept: float
    r_byte: float  # inside bytes
    n_byte: int
    bytes: int


@dataclass
class Fit:
    scenario: str
    target: str
    method: str
    n: int
    terms: List[str] = field(default_factory=list)
    coef: Dict[str, float] = field(default_factory=dict)  # target per dB
    beta: Dict[str, float] = field(default_factory=dict)  # standardised
    vif: Dict[str, float] = field(default_factory=dict)
    intercept: float = float("nan")
    r2: float = float("nan")
    r2_adj: float = float("nan")
    q2: float = float("nan")  # leave-one-out R^2
    note: str = ""


@dataclass
class EyeResult:
    settings: EyeSettings
    bits: List[Bit] = field(default_factory=list)
    stats: List[Stat] = field(default_factory=list)
    fits: List[Fit] = field(default_factory=list)
    #: (scenario, method) -> Pearson r of the metrics with each other (METRICS order)
    collin: Dict[Tuple[str, str], List[List[float]]] = field(default_factory=dict)
    messages: List[str] = field(default_factory=list)

    def scenarios(self) -> List[str]:
        return _unique(b.scenario for b in self.bits)

    def targets(self) -> List[str]:
        return [t for t in TARGETS if any(t in b.eye for b in self.bits)]

    def stat(self, scen: str, target: str, method: str, metric: str) -> Optional[Stat]:
        for s in self.stats:
            if (s.scenario, s.target, s.method, s.metric) == (scen, target, method, metric):
                return s
        return None

    def fit(self, scen: str, target: str, method: str) -> Optional[Fit]:
        for f in self.fits:
            if (f.scenario, f.target, f.method) == (scen, target, method):
                return f
        return None

    def best(self, scen: str, target: str) -> Optional[Stat]:
        """The metric and reading with the largest |r|."""
        cands = [s for s in self.stats if s.scenario == scen and s.target == target
                 and math.isfinite(s.r)]
        return max(cands, key=lambda s: abs(s.r)) if cands else None


def _unique(items) -> List[str]:
    out: List[str] = []
    for x in items:
        if x not in out:
            out.append(x)
    return out


# ----------------------------------------------------------------------
# statistics
# ----------------------------------------------------------------------


def pearson(x, y) -> float:
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(x) < 3:
        return float("nan")
    xd, yd = x - x.mean(), y - y.mean()
    den = math.sqrt(float(np.sum(xd * xd)) * float(np.sum(yd * yd)))
    if den <= 0:
        return float("nan")
    return float(np.sum(xd * yd) / den)


def ranks(a) -> np.ndarray:
    """1-based ranks, ties sharing their average rank."""
    a = np.asarray(a, dtype=float)
    order = np.argsort(a, kind="mergesort")
    out = np.empty(len(a))
    srt = a[order]
    i = 0
    while i < len(a):
        j = i
        while j + 1 < len(a) and srt[j + 1] == srt[i]:
            j += 1
        out[order[i:j + 1]] = (i + j) / 2.0 + 1.0
        i = j + 1
    return out


def spearman(x, y) -> float:
    if len(x) < 3:
        return float("nan")
    return pearson(ranks(x), ranks(y))


def fisher_ci(r: float, n: int) -> Tuple[float, float]:
    """95 % interval of a correlation from Fisher's z (needs n >= 4)."""
    if not math.isfinite(r) or n < 4:
        return float("nan"), float("nan")
    if abs(r) >= 1.0 - 1e-15:
        return r, r
    z = math.atanh(r)
    se = 1.0 / math.sqrt(n - 3)
    return math.tanh(z - _Z95 * se), math.tanh(z + _Z95 * se)


def within_groups(x, y, groups) -> Tuple[float, int, int]:
    """Correlation after removing each group's means (groups of one, or "", dropped).
    Returns (r, points used, groups used)."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    idx: Dict[str, List[int]] = {}
    for i, g in enumerate(groups):
        if g:
            idx.setdefault(g, []).append(i)
    xs, ys = [], []
    used = 0
    for members in idx.values():
        if len(members) < 2:
            continue
        used += 1
        xs.append(x[members] - x[members].mean())
        ys.append(y[members] - y[members].mean())
    if not xs:
        return float("nan"), 0, 0
    xr, yr = np.concatenate(xs), np.concatenate(ys)
    if len(xr) - used < 2:
        return float("nan"), len(xr), used
    return pearson(xr, yr), len(xr), used


def line_fit(x, y) -> Tuple[float, float]:
    """(slope, intercept) of the least-squares line."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    if len(x) < 2 or np.ptp(x) == 0:
        return float("nan"), float("nan")
    slope, icpt = np.polyfit(x, y, 1)
    return float(slope), float(icpt)


def multi_fit(x: np.ndarray, y: np.ndarray, names: Sequence[str]):
    """Least squares of y on the columns of x.  Returns (Fit fields, fitted y);
    constant columns are dropped, and at least terms + 2 points are needed."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n = len(y)
    keep = [j for j in range(x.shape[1]) if np.ptp(x[:, j]) > 1e-12]
    dropped = [names[j] for j in range(x.shape[1]) if j not in keep]
    out = {"terms": [names[j] for j in keep], "coef": {}, "beta": {}, "vif": {},
           "intercept": float("nan"), "r2": float("nan"), "r2_adj": float("nan"),
           "q2": float("nan"), "note": ""}
    if dropped:
        out["note"] = "constant, left out: " + ", ".join(dropped)
    p = len(keep)
    if p == 0 or n < p + 2:
        out["note"] = (out["note"] + "; " if out["note"] else "") + \
            f"needs at least {p + 2} bits for {p} term(s), has {n}"
        return out, None
    xs = x[:, keep]
    a = np.column_stack([np.ones(n), xs])
    coef, *_ = np.linalg.lstsq(a, y, rcond=None)
    fitted = a @ coef
    e = y - fitted
    sst = float(np.sum((y - y.mean()) ** 2))
    sse = float(np.sum(e * e))
    out["intercept"] = float(coef[0])
    sy = float(np.std(y))
    for j, name in enumerate(out["terms"]):
        out["coef"][name] = float(coef[j + 1])
        out["beta"][name] = float(coef[j + 1] * np.std(xs[:, j]) / sy) if sy > 0 else float("nan")
    if sst > 0:
        out["r2"] = 1.0 - sse / sst
        if n - p - 1 > 0:
            out["r2_adj"] = 1.0 - (1.0 - out["r2"]) * (n - 1) / (n - p - 1)
        h = np.sum(a * (a @ np.linalg.pinv(a.T @ a)), axis=1)
        out["leverage"] = h
        if np.all(1.0 - h > 1e-9):
            press = float(np.sum((e / (1.0 - h)) ** 2))
            out["q2"] = 1.0 - press / sst
    for j, name in enumerate(out["terms"]):
        others = [k for k in range(p) if k != j]
        if not others:
            out["vif"][name] = 1.0
            continue
        b = np.column_stack([np.ones(n), xs[:, others]])
        cj, *_ = np.linalg.lstsq(b, xs[:, j], rcond=None)
        res = xs[:, j] - b @ cj
        tot = float(np.sum((xs[:, j] - xs[:, j].mean()) ** 2))
        r2j = 1.0 - float(np.sum(res * res)) / tot if tot > 0 else 0.0
        out["vif"][name] = 1.0 / (1.0 - r2j) if r2j < 1.0 - 1e-12 else float("inf")
    return out, fitted


# ----------------------------------------------------------------------
# the analysis
# ----------------------------------------------------------------------


def _match(name: str, options: Sequence[str]) -> Optional[str]:
    if name in options:
        return name
    low = {o.lower(): o for o in options}
    if name.lower() in low:
        return low[name.lower()]
    nn = {_norm(o): o for o in options}
    return nn.get(_norm(name))


def match_model(name: str, models: Sequence[str]) -> Tuple[Optional[str], List[str]]:
    """The model a row names: exact, then case / punctuation blind, then the one model whose
    name holds the row's name or is held in it ("revA" -> "lp5_revA").  Returns (model, [])
    or (None, the models it could be)."""
    hit = _match(name, models)
    if hit:
        return hit, []
    key = _norm(name)
    if not key:
        return None, []
    near = [m for m in models if _norm(m) and (key in _norm(m) or _norm(m) in key)]
    if len(near) == 1:
        return near[0], []
    return None, near


def bits_per_model(res: "EyeResult") -> List[Tuple[str, int]]:
    """(model, matched bits) in the order the models first appear."""
    count: Dict[str, int] = {}
    for b in res.bits:
        count[b.model] = count.get(b.model, 0) + 1
    return list(count.items())


def matched_line(res: "EyeResult", n_rows: int) -> str:
    """"36 bit(s) matched of 36 row(s) - 2 models analysed together: revA 18, revB 18." """
    line = f"{len(res.bits)} bit(s) matched of {n_rows} row(s)"
    per = bits_per_model(res)
    if len(per) > 1:
        line += (f" - {len(per)} models analysed together: "
                 + ", ".join(f"{m} {n}" for m, n in per))
    elif per:
        line += f" - model {per[0][0]}"
    return line + "."


def _match_net(name: str, nets: Sequence[str], sides: Sequence[str]) -> Optional[str]:
    hit = _match(name, nets)
    if hit:
        return hit
    # a side token around the net: DQ0_DRAM, U1_DQ0
    for side in sides:
        for pat in (rf"^(.+)[_.:@]{re.escape(side)}$", rf"^{re.escape(side)}[_.:@](.+)$"):
            m = re.match(pat, name, re.I)
            if m:
                hit = _match(m.group(1), nets)
                if hit:
                    return hit
    return None


def correlate(analysis: Analysis, rows: Sequence[EyeRow],
              settings: Optional[EyeSettings] = None) -> EyeResult:
    """Every eye row matched to its bit, the bit's metrics, and the statistics."""
    st = settings or EyeSettings()
    res = EyeResult(settings=st)
    msgs = res.messages
    proj = analysis.project
    models = list(analysis.models)
    scen_names = [s.name for s in proj.scenarios]
    if not models:
        msgs.append("no analysed model")
        return res
    default_model = st.model if st.model in models else (models[0] if len(models) == 1 else None)
    ft_s = st.rise_2080_s()
    ft = FT_FACTOR / ft_s if ft_s > 0 else 0.0
    totals: Dict[float, float] = {}
    seen: Dict[tuple, int] = {}
    unmatched: Dict[str, List[str]] = {}

    def miss(why: str, what: str) -> None:
        unmatched.setdefault(why, []).append(what)

    for row in rows:
        where = f"line {row.line} {row.net}"
        # scenario
        if row.scenario:
            scen = _match(row.scenario, scen_names)
            if scen is None:
                miss("scenario not in the project", f"{where} ({row.scenario})")
                continue
        elif len(scen_names) == 1:
            scen = scen_names[0]
        else:
            miss("no scenario column and the project has several scenarios", where)
            continue
        # model
        if row.model:
            alias, near = match_model(row.model, models)
            if alias is None:
                if near:
                    miss(f"model name fits several models ({', '.join(near)})",
                         f"{where} ({row.model})")
                else:
                    miss(f"model not analysed (analysed: {', '.join(models)})",
                         f"{where} ({row.model})")
                continue
        elif default_model:
            alias = default_model
        else:
            miss(f"no model column and {len(models)} models are analysed: add a model column "
                 f"or pick the model for rows without one", where)
            continue
        md = analysis.models[alias]
        roles = md.roles.get(scen, {})
        net = _match_net(row.net, list(roles), proj.locations)
        if net is None:
            miss(f"net not driven in {scen}", f"{where}")
            continue
        tx, _, outs = roles[net]
        if not outs:
            miss(f"net has no OUT port in {scen}", where)
            continue
        rx = outs[0][0]
        if row.rx:
            got = _match(row.rx, [o for o, _ in outs])
            if got is None:
                miss("receiving side not an OUT port of the net", f"{where} ({row.rx})")
                continue
            rx = got
        elif len(outs) > 1:
            msgs.append(f"{alias} / {scen} / {net}: {len(outs)} OUT ports, {rx} used "
                        f"(add an rx column to pick)")
        keys = metric_keys(st.basis, scen, net, tx, rx)
        if any(analysis.item(alias, k) is None for k in keys.values()):
            if st.basis == "vtf":
                miss("VTF is off for the scenario (tab 2), or use the S-parameter basis",
                     f"{where} ({scen})")
            else:
                miss("metric missing", where)
            continue
        ident = (alias, scen, net, rx)
        if ident in seen:
            msgs.append(f"line {row.line}: {alias} / {scen} / {net} repeats line "
                        f"{seen[ident]}; the later row is used")
            res.bits = [b for b in res.bits if (b.model, b.scenario, b.net, b.rx) != ident]
        seen[ident] = row.line
        gbps = proj.gbps_of(net)
        fb = gbps * 1e9
        fr = st.rx_bw * fb if st.rx_bw > 0 else 0.0
        bit = Bit(model=alias, scenario=scen, net=net, tx=tx, rx=rx, byte=row.byte,
                  gbps=gbps, eye=dict(row.values))
        nyq = proj.nyquist_hz(net)
        f = md.freq
        w = weight(f, fb, ft, fr)
        tkey = (fb, ft, fr)
        if tkey not in totals:
            totals[tkey] = weight_total(fb, ft, fr)
        if totals[tkey] > 0:
            bit.coverage = min(1.0, float(np.sum(w * bin_widths(f)) / totals[tkey]))
        for m, key in keys.items():
            bit.nyq[m] = analysis.value_at(alias, key, nyq)
            bit.wtd[m] = weighted_db(f, analysis.power(alias, key), w)
        for d in (bit.nyq, bit.wtd):
            d[DERIVED] = d["IL"] - d["PSXT"]
        res.bits.append(bit)

    for why, what in unmatched.items():
        more = f", ... (+{len(what) - 8})" if len(what) > 8 else ""
        msgs.append(f"{len(what)} row(s) skipped - {why}: {', '.join(what[:8])}{more}")
    if not res.bits:
        msgs.append("no eye row matched a bit")
        return res

    guessed = guess_bytes(_unique(b.net for b in res.bits))
    for b in res.bits:
        if not b.byte:
            b.byte = guessed.get(b.net, "")
    low = [b for b in res.bits if math.isfinite(b.coverage) and b.coverage < MIN_COVERAGE]
    if low:
        worst = min(low, key=lambda b: b.coverage)
        msgs.append(f"{len(low)} bit(s): the weighting reaches past the file's top frequency "
                    f"({analysis.models[worst.model].freq[-1] / 1e9:g} GHz) - as little as "
                    f"{worst.coverage * 100:.0f} % of the weight lies inside it ({worst.net})")
    if st.basis == "vtf" and st.rise_ps <= 0:
        msgs.append("no driver rise time: the weighting has no transmitter filter")
    _statistics(res)
    return res


def _byte_key(b: Bit) -> str:
    """A byte is one model's byte: revA's byte 0 and revB's byte 0 are two groups."""
    return f"{b.model}|{b.byte}" if b.byte else ""


def _statistics(res: EyeResult) -> None:
    for scen in res.scenarios():
        bits = [b for b in res.bits if b.scenario == scen]
        for method in METHODS:
            good = [b for b in bits if all(math.isfinite(b.metric(method, m)) for m in METRICS)]
            if len(good) >= 3:
                mat = np.array([[b.metric(method, m) for m in METRICS] for b in good])
                res.collin[(scen, method)] = [[pearson(mat[:, i], mat[:, j]) for j in range(len(METRICS))]
                                              for i in range(len(METRICS))]
        for target in TARGETS:
            tb = [b for b in bits if target in b.eye]
            if not tb:
                continue
            for method in METHODS:
                for metric in ALL_METRICS:
                    pts = [b for b in tb if math.isfinite(b.metric(method, metric))]
                    x = [b.metric(method, metric) for b in pts]
                    y = [b.eye[target] for b in pts]
                    r = pearson(x, y)
                    lo, hi = fisher_ci(r, len(pts))
                    slope, icpt = line_fit(x, y)
                    rb, nb, g = within_groups(x, y, [_byte_key(b) for b in pts])
                    res.stats.append(Stat(scen, target, method, metric, len(pts), r, lo, hi,
                                          spearman(x, y), slope, icpt, rb, nb, g))
                pts = [b for b in tb if all(math.isfinite(b.metric(method, m)) for m in METRICS)]
                fit = Fit(scen, target, method, len(pts))
                if pts:
                    x = np.array([[b.metric(method, m) for m in METRICS] for b in pts])
                    y = np.array([b.eye[target] for b in pts])
                    fields_, fitted = multi_fit(x, y, list(METRICS))
                    lev = fields_.pop("leverage", None)
                    for k, v in fields_.items():
                        setattr(fit, k, v)
                    if lev is not None and len(lev) and float(np.max(lev)) > HIGH_LEVERAGE:
                        i = int(np.argmax(lev))
                        fit.note = (fit.note + "; " if fit.note else "") + \
                            f"{pts[i].model} {pts[i].net} carries the fit (leverage {lev[i]:.2f})"
                    if fitted is not None:
                        for b, v in zip(pts, fitted):
                            b.pred[f"{method}|{target}"] = float(v)
                else:
                    fit.note = "no bit with all three metrics"
                res.fits.append(fit)


# ----------------------------------------------------------------------
# out: CSV
# ----------------------------------------------------------------------


def _r(v: float, nd: int = 4):
    if v is None or not isinstance(v, (int, float)) or not math.isfinite(v):
        return ""
    return round(float(v), nd)


def bit_table(res: EyeResult) -> Tuple[List[str], List[list]]:
    basis = res.settings.basis
    targets = res.targets()
    header = ["model", "scenario", "net", "byte", "tx", "rx", "gbps", "nyquist_GHz"]
    header += targets
    for method in METHODS:
        header += [f"{metric_label(basis, m)} {method} dB" for m in ALL_METRICS]
    header += ["weight_coverage"]
    for t in targets:
        for method in METHODS:
            header += [f"fit {t} ({method})", f"residual {t} ({method})"]
    rows = []
    for b in sorted(res.bits, key=lambda b: (b.scenario, b.model, b.byte, b.net)):
        row = [b.model, b.scenario, b.net, b.byte, b.tx, b.rx, b.gbps, round(b.gbps / 2, 6)]
        row += [_r(b.eye.get(t, float("nan"))) for t in targets]
        for method in METHODS:
            row += [_r(b.metric(method, m)) for m in ALL_METRICS]
        row += [_r(b.coverage)]
        for t in targets:
            for method in METHODS:
                p = b.pred.get(f"{method}|{t}", float("nan"))
                e = b.eye.get(t, float("nan"))
                row += [_r(p), _r(e - p)]
        rows.append(row)
    return header, rows


STAT_HEADER = ["scenario", "target", "method", "kind", "metric", "n", "pearson_r", "r_lo95",
               "r_hi95", "spearman_rho", "slope_per_dB", "intercept", "within_byte_r",
               "within_byte_n", "bytes", "r2", "r2_adj", "q2_loo", "beta_std", "vif", "note"]


def stat_table(res: EyeResult) -> Tuple[List[str], List[list]]:
    basis = res.settings.basis
    rows = []
    for scen in res.scenarios():
        for target in res.targets():
            for method in METHODS:
                for metric in ALL_METRICS:
                    s = res.stat(scen, target, method, metric)
                    if s is None:
                        continue
                    rows.append([scen, target, method, "single", metric_label(basis, metric), s.n,
                                 _r(s.r), _r(s.r_lo), _r(s.r_hi), _r(s.rho), _r(s.slope),
                                 _r(s.intercept), _r(s.r_byte), s.n_byte, s.bytes,
                                 "", "", "", "", "", ""])
                f = res.fit(scen, target, method)
                if f is None:
                    continue
                if not f.terms or not math.isfinite(f.intercept):
                    rows.append([scen, target, method, "fit", "", f.n] + [""] * 14 + [f.note])
                    continue
                rows.append([scen, target, method, "fit", "(intercept)", f.n, "", "", "", "",
                             _r(f.intercept), "", "", "", "", _r(f.r2), _r(f.r2_adj), _r(f.q2),
                             "", "", f.note])
                for m in f.terms:
                    rows.append([scen, target, method, "fit", metric_label(basis, m), f.n, "", "",
                                 "", "", _r(f.coef[m]), "", "", "", "", _r(f.r2), _r(f.r2_adj),
                                 _r(f.q2), _r(f.beta[m]), _r(f.vif[m]), ""])
        for method in METHODS:
            mat = res.collin.get((scen, method))
            if not mat:
                continue
            for i, a in enumerate(METRICS):
                for j in range(i + 1, len(METRICS)):
                    rows.append([scen, "", method, "metric_vs_metric",
                                 f"{metric_label(basis, a)} ~ {metric_label(basis, METRICS[j])}",
                                 "", _r(mat[i][j])] + [""] * 14)
    return list(STAT_HEADER), rows


def stats_path(path: str) -> str:
    stem, ext = os.path.splitext(path)
    return f"{stem}_stats{ext or '.csv'}"


def write_csv(res: EyeResult, path: str) -> Tuple[str, str]:
    """The bit table at ``path``, the statistics next to it (``<name>_stats.csv``)."""
    from .export import write_csv as _write

    _write(path, *bit_table(res))
    sp = stats_path(path)
    _write(sp, *stat_table(res))
    return path, sp


# ----------------------------------------------------------------------
# out: HTML
# ----------------------------------------------------------------------


def _j(v):
    if isinstance(v, float):
        return v if math.isfinite(v) else None
    if isinstance(v, dict):
        return {k: _j(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_j(x) for x in v]
    return v


def report_data(res: EyeResult, title: str = "Eye vs channel metrics",
                meta: Sequence[str] = ()) -> dict:
    st = res.settings
    lines = [f"Metrics: {BASIS_LABELS[st.basis]}",
             f"Weighted reading: {st.describe_weight()}",
             "Nyquist reading: each net's own bit rate / 2"]
    lines += list(meta)
    return _j({
        "v": 1,
        "title": title,
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "meta": lines,
        "messages": list(res.messages),
        "basis": st.basis,
        "metrics": list(ALL_METRICS),
        "fitTerms": list(METRICS),
        "labels": {m: metric_label(st.basis, m) for m in ALL_METRICS},
        "methods": {m: METHOD_LABELS[m] for m in METHODS},
        "targets": {t: TARGET_LABELS[t] for t in res.targets()},
        "units": dict(TARGET_UNITS),
        "scenarios": res.scenarios(),
        "worst": int(st.worst),
        "bits": [{"model": b.model, "scen": b.scenario, "net": b.net, "byte": b.byte,
                  "tx": b.tx, "rx": b.rx, "gbps": b.gbps, "eye": b.eye, "nyq": b.nyq,
                  "wtd": b.wtd, "pred": b.pred, "cov": b.coverage} for b in res.bits],
        "stats": [{"scen": s.scenario, "target": s.target, "method": s.method,
                   "metric": s.metric, "n": s.n, "r": s.r, "lo": s.r_lo, "hi": s.r_hi,
                   "rho": s.rho, "slope": s.slope, "icpt": s.intercept, "rb": s.r_byte,
                   "nb": s.n_byte, "g": s.bytes} for s in res.stats],
        "fits": [{"scen": f.scenario, "target": f.target, "method": f.method, "n": f.n,
                  "terms": f.terms, "coef": f.coef, "beta": f.beta, "vif": f.vif,
                  "icpt": f.intercept, "r2": f.r2, "r2a": f.r2_adj, "q2": f.q2,
                  "note": f.note} for f in res.fits],
        "collin": [{"scen": s, "method": m, "m": mat} for (s, m), mat in res.collin.items()],
    })


def render_html(data: dict) -> str:
    from .export import WEB, _html_escape

    with open(os.path.join(WEB, "eye_template.html"), encoding="utf-8") as fh:
        page = fh.read()
    with open(os.path.join(WEB, "plotly.min.js"), encoding="utf-8") as fh:
        plotly = fh.read().replace("</script", "<\\/script")
    blob = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
    page = page.replace("__TITLE__", _html_escape(data["title"]))
    page = page.replace("/*__DATA__*/", blob)
    head, tail = page.split("/*__PLOTLY__*/")
    return head + plotly + tail


def write_html(res: EyeResult, path: str, title: Optional[str] = None,
               meta: Sequence[str] = ()) -> str:
    data = report_data(res, title or os.path.splitext(os.path.basename(path))[0], meta)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(render_html(data))
    return path


# ----------------------------------------------------------------------
# a short text summary (CLI, GUI status)
# ----------------------------------------------------------------------


def summary_lines(res: EyeResult) -> List[str]:
    basis = res.settings.basis
    out = []
    for scen in res.scenarios():
        for target in res.targets():
            n = len([b for b in res.bits if b.scenario == scen and target in b.eye])
            out.append(f"{scen} - {TARGET_LABELS[target]} ({n} bits)")
            for method in METHODS:
                cells = []
                for metric in ALL_METRICS:
                    s = res.stat(scen, target, method, metric)
                    if s is None or not math.isfinite(s.r):
                        cells.append(f"{metric_label(basis, metric)} -")
                    else:
                        cells.append(f"{metric_label(basis, metric)} r={s.r:+.2f}")
                f = res.fit(scen, target, method)
                tail = ""
                if f is not None and math.isfinite(f.r2):
                    tail = f" | 3-metric fit R²={f.r2:.2f}, LOO R²={fmt_q2(f.q2)}"
                out.append(f"  {METHOD_LABELS[method]:<24} " + "  ".join(cells) + tail)
            best = res.best(scen, target)
            if best is not None:
                out.append(f"  best: {metric_label(basis, best.metric)} "
                           f"{METHOD_LABELS[best.method]} (r = {best.r:+.2f}, "
                           f"95 % {_fmt(best.r_lo)}..{_fmt(best.r_hi)})")
    return out


def _fmt(v: float) -> str:
    return f"{v:+.2f}" if math.isfinite(v) else "-"


def fmt_q2(v: float) -> str:
    """Leave-one-out R²; anything below -1 (far worse than the mean) as "< -1"."""
    if not math.isfinite(v):
        return "-"
    return "< -1" if v < -1 else f"{v:+.2f}"
