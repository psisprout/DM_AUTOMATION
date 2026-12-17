"""Eye data against the channel's metrics, bit by bit.

Which of loss, reflection and crosstalk does a bit's eye (simulated or
measured) follow?  Three metrics, read two ways:

* ``IL``    VTF-IL at the receiver   (``VTF``    IN -> OUT)
* ``RL``    VTF-RL at the driver     (``VTF_RL`` at the IN port)
* ``PSXT``  VTF-PSXT at the receiver (every aggressor of the scenario)

(the S-parameter IL / RL / PSXT with the ``s`` basis), and

* ``nyq``  at the net's Nyquist frequency;
* ``wtd``  over every frequency, weighted by the spectrum of the data - the
           weighting IEEE 802.3 uses for integrated crosstalk noise (ICN)::

               W(f) = sinc^2(f / fb) H_TX(f) / (1 + (f / fr)^8)

           fb the bit rate, fr the receiver bandwidth, H_TX the driver's edge: a
           0-100 % edge is a linear ramp taken as entered, ``H_TX = sinc^2(f t_r)``
           (0.2 UI is 0.2 / fb); a 20-80 % (or 10-90 %) one is IEEE 802.3's
           ``1 / (1 + (f / ft)^4)``, ft = 0.2365 / t_r(20-80 %).  IL and RL: ``10 log10(sum W |M|^2 df / sum W df)``.
           PSXT is the ICN itself, relative to the aggressors' amplitude: every
           aggressor weighted by its own data spectrum (its own bit rate and
           edge) and the victim's receiver,
           ``10 log10(sum_a (2 / fb_a) sum W_a |XT_a|^2 df)`` - so each
           aggressor's share of it is exact and they add up to 100 %.

Every bit carries the contribution of each aggressor (at Nyquist and to the
ICN).  The victims can be narrowed by a name filter; the aggressors are every
other net the scenario drives, whatever the filter.

Per scenario and target (eye width in ps, eye height in mV), for every
candidate (reading x metric): Pearson r with its 95 % interval, Spearman rho,
the slope, the correlation inside bytes (each byte's means removed, so what a
byte shares - its Vref, its strobe - does not count), r per model, and whether
its sign is the physical one.  Per reading a linear fit on its three metrics
(standardised weights, unique R^2 of each, leave-one-out R^2, variance
inflation).  Then a ranking: the bits are resampled (bootstrap) and each time
the candidate with the strongest correlation in the expected direction wins;
the share of wins, per candidate and per mechanism (loss / reflection /
crosstalk), the interval of the winner's lead over the runner-up and a check
against chance give the verdict: *clear*, *lead*, *tie*, *none* (nothing
tracks the eye) or *models* (only the difference between models does).

Sets: when the eye rows name a channel ("ch0") that several analysed models
share, each in a set of its own (``pkg_ch0``, ``board_ch0``, ``full_ch0``),
every set is correlated on its own - its models together, as above - and the
sets are compared on the same rows: the rows are resampled and each time the
set whose best reading follows the eye most wins.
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
from .units import name_matcher

BASES = ("vtf", "s")
BASIS_LABELS = {"vtf": "VTF (Ron / ODT / C_io terminations)", "s": "S-parameter (Z0 reference)"}
METRICS = ("IL", "RL", "PSXT")
METHODS = ("nyq", "wtd")
METHOD_LABELS = {"nyq": "at Nyquist", "wtd": "data-spectrum weighted"}
METHOD_SHORT = {"nyq": "@Nyq", "wtd": "@wtd"}
MECHANISMS = ("loss", "reflection", "crosstalk")
MECH_OF = {"IL": "loss", "RL": "reflection", "PSXT": "crosstalk"}
#: the physical sign of the correlation with the eye: less loss (higher IL) and less
#: reflection / crosstalk (lower RL, PSXT) open it
EXPECT = {"IL": 1, "RL": -1, "PSXT": -1}
TARGETS = ("eye_ps", "eye_mv")
TARGET_LABELS = {"eye_ps": "Eye width (ps)", "eye_mv": "Eye height (mV)"}
TARGET_UNITS = {"eye_ps": "ps", "eye_mv": "mV"}
RISE_DEFS = ("20-80", "10-90", "0-100")
#: the driver edge in picoseconds (the same for every net) or in UI (of each net's own rate)
RISE_UNITS = ("ps", "UI")
#: a Gaussian edge's 20-80 % time over its 10-90 % time
G2080_PER_1090 = 1.6832424 / 2.5631031
#: a linear ramp's 20-80 % time over its full (0-100 %) time (only to tell the 20-80 % value;
#: the weighting takes a 0-100 % edge as the ramp itself)
RAMP_2080 = 0.6
#: f_t = FT_FACTOR / t_r(20-80 %)  (IEEE 802.3 ICN)
FT_FACTOR = 0.2365
#: below this share of the weight inside the file's frequency range, warn
MIN_COVERAGE = 0.95
#: points kept per aggressor curve for the report's crosstalk spectra
SPEC_PTS = 300
#: a bit whose leverage in the three-metric fit is above this is named in the note
HIGH_LEVERAGE = 0.8
#: bootstrap resamples, and the share of wins called a clear / a lead
N_BOOT = 1000
BOOT_SEED = 20240611
#: shuffles of the eye values for the chance check of the top candidate: how often the best of
#: every candidate reaches its score when the eye has nothing to do with the bits
N_PERM = 1000
#: above this the top candidate is no better than the best of the candidates by chance
P_CHANCE = 0.05
CLEAR_WIN = 0.75
LEAD_WIN = 0.5
#: fewer bits than this: no ranking
MIN_RANK_BITS = 6
#: a metric spreading less than this across the bits (standard deviation, dB) gives a noise r
SMALL_SPREAD = 0.02
#: between a scenario and a set in the names results are kept under ("WRITE · pkg")
VIEW_SEP = " · "
_Z95 = 1.959964

_KINDS = {
    "vtf": {"IL": "VTF", "RL": "VTF_RL", "PSXT": "PS_VTF", "XT": "XT_VTF"},
    "s": {"IL": "IL", "RL": "RL", "PSXT": "PSXT", "XT": "XT"},
}


def metric_label(basis: str, metric: str) -> str:
    """``VTF-IL@RX``, ``VTF-RL@TX``, ``VTF-PSXT@RX`` (no ``VTF-`` with the S basis)."""
    pre = "VTF-" if basis == "vtf" else ""
    return {"IL": f"{pre}IL@RX", "RL": f"{pre}RL@TX", "PSXT": f"{pre}PSXT@RX"}[metric]


def cand_id(method: str, metric: str) -> str:
    return f"{method}|{metric}"


def cand_label(basis: str, method: str, metric: str) -> str:
    """``VTF-IL@RX @Nyq``, ``VTF-PSXT@RX @wtd``."""
    return f"{metric_label(basis, metric)} {METHOD_SHORT[method]}"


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
    rise_ps: float = 0.0  # driver edge in ps (rise_unit "ps"); 0 = ideal edge, no TX filter
    rise_ui: float = 0.0  # driver edge in UI of each net's own rate (rise_unit "UI")
    rise_unit: str = "ps"  # which of the two is used
    rise_def: str = "20-80"  # what the edge measures: "20-80", "10-90" or "0-100" (linear ramp) %
    rx_bw: float = 0.75  # receiver bandwidth f_r / f_b; 0 = no receiver filter
    worst: int = 3  # bits marked as the worst in the report
    victims: str = ""  # victim nets to keep (globs like "DQ*, DM*", or re:...); "" = all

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
        if s.rise_unit not in RISE_UNITS:
            s.rise_unit = "ps"
        return s

    @property
    def rise(self) -> float:
        """The edge as entered, in ``rise_unit``."""
        v = self.rise_ui if self.rise_unit == "UI" else self.rise_ps
        return max(float(v or 0.0), 0.0)

    def has_rise(self) -> bool:
        return self.rise > 0

    def rise_s(self, gbps: float = 0.0) -> float:
        """The edge as entered, in seconds, for a net at ``gbps`` (needed with UI)."""
        if self.rise_unit == "UI":
            return self.rise / (gbps * 1e9) if gbps > 0 else 0.0
        return self.rise * 1e-12

    @property
    def ramp(self) -> bool:
        """A 0-100 % edge is a linear ramp, weighted as entered: ``sinc^2(f t_r)``."""
        return self.rise_def == "0-100"

    @property
    def edge_def(self) -> str:
        """What the edge the weighting uses measures: "0-100" (the ramp) or "20-80" (IEEE)."""
        return "0-100" if self.ramp else "20-80"

    def edge_s(self, gbps: float = 0.0) -> float:
        """The edge the weighting uses for a net at ``gbps``, in s: a 0-100 % ramp as
        entered, otherwise the 20-80 % time."""
        return self.rise_s(gbps) if self.ramp else self.rise_2080_s(gbps)

    def tx_filter(self, gbps: float = 0.0) -> Tuple[float, float]:
        """``(ft, tr)`` of a net at ``gbps``: the IEEE corner ``0.2365 / t_r(20-80 %)`` in Hz,
        or the 0-100 % ramp in s (``sinc^2(f tr)``); the other one 0, both 0 without an edge."""
        t = self.edge_s(gbps)
        if not t > 0:
            return 0.0, 0.0
        return (0.0, t) if self.ramp else (FT_FACTOR / t, 0.0)

    def rise_2080_s(self, gbps: float = 0.0) -> float:
        """The driver's 20-80 % edge in seconds for a net at ``gbps`` (a 10-90 % value converted
        as a Gaussian edge, a 0-100 % one as a linear ramp)."""
        t = self.rise_s(gbps)
        if self.rise_def == "10-90":
            return t * G2080_PER_1090
        if self.rise_def == "0-100":
            return t * RAMP_2080
        return t

    def describe_edge(self) -> str:
        """``0.2 UI (0-100 %) of each net's own rate`` / ``17.1 ps (20-80 %)`` / ``off``."""
        if not self.has_rise():
            return "off"
        if self.rise_unit == "UI":
            return f"{self.rise:g} UI ({self.rise_def} %) of each net's own rate"
        return f"{self.rise:g} ps ({self.rise_def} %)"

    def _per_rate(self, rates: Sequence[float], what) -> str:
        cells = [f"{g:g} Gb/s {what(g) * 1e12:.4g} ps" for g in sorted(set(rates), reverse=True)
                 if g > 0]
        return ", ".join(cells)

    def describe_weight(self, rates: Sequence[float] = ()) -> str:
        fr = f"f_r = {self.rx_bw:g} f_b" if self.rx_bw > 0 else "no RX filter"
        if self.ramp and self.has_rise():
            if self.rise_unit == "UI":
                each = self._per_rate(rates, self.rise_s)
                tr = (f"t_r = {self.rise:g} / f_b (0-100 % linear ramp, each net's own rate)"
                      + (f": {each}" if each else ""))
            else:
                tr = f"t_r = {self.rise:g} ps (0-100 % linear ramp)"
            return f"W(f) = sinc²(f/f_b) · sinc²(f·t_r) · 1/(1+(f/f_r)⁸);  {tr};  {fr}"
        if not self.has_rise():
            ft = "no TX filter"
        elif self.rise_unit == "UI":
            each = self._per_rate(rates, self.rise_2080_s)
            ft = (f"f_t = {FT_FACTOR} / t_r(20-80 %), driver edge {self.describe_edge()}"
                  + (f" - t_r(20-80 %): {each}" if each else ""))
        else:
            ft = f"f_t = {FT_FACTOR} / {self.rise_2080_s() * 1e12:.4g} ps (20-80 %)"
        return f"W(f) = sinc²(f/f_b) · 1/(1+(f/f_t)⁴) · 1/(1+(f/f_r)⁸);  {ft};  {fr}"


# ----------------------------------------------------------------------
# the weighting
# ----------------------------------------------------------------------


def weight(f, fb: float, ft: float = 0.0, fr: float = 0.0, tr: float = 0.0) -> np.ndarray:
    """Data-spectrum weight ``sinc^2(f/fb) H_TX / (1+(f/fr)^8)``: the driver's edge
    ``H_TX = 1/(1+(f/ft)^4)`` (IEEE, ``ft``) or ``sinc^2(f tr)`` (a 0-100 % linear ramp ``tr``)."""
    f = np.asarray(f, dtype=float)
    w = np.sinc(f / fb) ** 2
    if ft > 0:
        w = w / (1.0 + (f / ft) ** 4)
    if tr > 0:
        w = w * np.sinc(f * tr) ** 2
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


def weight_total(fb: float, ft: float = 0.0, fr: float = 0.0, span: float = 40.0,
                 tr: float = 0.0) -> float:
    """``∫_0^∞ W df``, numerically to ``span·fb`` plus the tail beyond (sinc² falls as
    1/f², a ramp's sinc² as another 1/f² on top)."""
    f = np.linspace(0.0, span * fb, 200001)
    w = weight(f, fb, ft, fr, tr)
    body = float(np.sum((w[1:] + w[:-1]) * np.diff(f)) / 2.0)
    fend = f[-1]
    filt = 1.0
    if ft > 0:
        filt /= 1.0 + (fend / ft) ** 4
    if fr > 0:
        filt /= 1.0 + (fend / fr) ** 8
    if tr > 0:
        # average of sin^2 sin^2 is 1/4, and the 1/f^4 envelope integrates to 1/(3 fend^3)
        return body + fb ** 2 / (4.0 * math.pi ** 4 * tr ** 2 * 3.0 * fend ** 3) * filt
    return body + fb / (2.0 * math.pi ** 2 * span) * filt


def icn_power(f, p, fb: float, ft: float = 0.0, fr: float = 0.0, tr: float = 0.0) -> float:
    """One aggressor's integrated crosstalk noise power over its amplitude squared:
    ``(2 / fb) sum W |XT|^2 df`` with the aggressor's own bit rate ``fb`` and edge (``ft``
    or ``tr``) and the victim's receiver ``fr``.  A flat |XT| of 1 and no filters give 1."""
    if not fb > 0:
        return float("nan")
    w = weight(f, fb, ft, fr, tr)
    return 2.0 / fb * float(np.sum(w * np.asarray(p, dtype=float) * bin_widths(f)))


def _db10(p: float) -> float:
    return 10.0 * math.log10(p) if math.isfinite(p) and p > 0 else float("nan")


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
class XtPart:
    """One aggressor's crosstalk on a victim."""

    aggr: str  # aggressor net
    xtype: str  # NEXT / FEXT / XT
    gbps: float  # the aggressor's bit rate (its data spectrum in the ICN)
    nyq_db: float  # at the victim's Nyquist
    icn_db: float  # its part of the ICN, dB re its amplitude
    share_nyq: float = float("nan")  # of the power sum at Nyquist
    share_icn: float = float("nan")  # of the ICN power
    ft: float = 0.0  # its transmitter edge corner (Hz, IEEE), 0 = none
    tr: float = 0.0  # or its 0-100 % linear ramp (s), 0 = none
    curve: Optional[np.ndarray] = field(default=None, repr=False, compare=False)  # dB, report grid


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
    wtd: Dict[str, float] = field(default_factory=dict)  # metric -> weighted dB (PSXT: ICN)
    xt: List[XtPart] = field(default_factory=list)  # every aggressor, largest ICN part first
    coverage: float = float("nan")  # share of the weight inside the file's range
    edge_ps: float = float("nan")  # the driver edge used: the 0-100 % ramp, or 20-80 % (IEEE)
    pred: Dict[str, float] = field(default_factory=dict)  # "method|target" -> fitted value
    group: str = ""  # its set ("pkg", "board", "full") when the eye rows are compared across sets
    unit: str = ""  # with sets: what the eye row names ("ch0"), the same in every set
    row: int = 0  # the eye row's line

    @property
    def view(self) -> str:
        """What its statistics are kept under: the scenario, or "scenario · set"."""
        return f"{self.scenario}{VIEW_SEP}{self.group}" if self.group else self.scenario

    def metric(self, method: str, metric: str) -> float:
        d = self.nyq if method == "nyq" else self.wtd
        return d.get(metric, float("nan"))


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
    slope: float  # target per dB (per % for EYE)
    intercept: float
    r_byte: float  # inside bytes
    n_byte: int
    bytes: int
    sd: float = float("nan")  # the metric's spread across the bits
    r_models: Dict[str, float] = field(default_factory=dict)  # r inside each model
    r_inmodel: float = float("nan")  # r after removing each model's means (2+ models)
    n_inmodel: int = 0
    models: int = 0
    win: float = float("nan")  # share of bootstrap resamples it ranks first

    @property
    def mech(self) -> str:
        return MECH_OF[self.metric]

    @property
    def expect(self) -> int:
        return EXPECT[self.metric]

    @property
    def score(self) -> float:
        """r turned the expected way: positive when the metric moves the eye as physics says."""
        return self.r * self.expect if math.isfinite(self.r) else float("nan")

    @property
    def sign_ok(self) -> bool:
        return math.isfinite(self.r) and self.score > 0

    @property
    def between_models_only(self) -> bool:
        """Two or more models, and inside them the metric does not follow the eye the
        physical way (wrong sign, or a 95 % interval that holds 0): its r is the models'."""
        if self.models < 2 or not math.isfinite(self.r_inmodel):
            return False
        lo, hi = fisher_ci(self.r_inmodel, self.n_inmodel - self.models + 1)
        if not math.isfinite(lo):
            return True
        return self.r_inmodel * self.expect <= 0 or lo <= 0.0 <= hi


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
    dr2: Dict[str, float] = field(default_factory=dict)  # R^2 lost without the term
    intercept: float = float("nan")
    r2: float = float("nan")
    r2_adj: float = float("nan")
    q2: float = float("nan")  # leave-one-out R^2
    note: str = ""


@dataclass
class Ranking:
    """Which candidate, and which mechanism, the eye follows most - and how sure that is."""

    scenario: str
    target: str
    n: int = 0  # bits ranked (those with every candidate)
    order: List[str] = field(default_factory=list)  # candidate ids, strongest expected-way first
    win: Dict[str, float] = field(default_factory=dict)  # candidate -> share of resamples won
    mech_win: Dict[str, float] = field(default_factory=dict)  # among single-mechanism candidates
    mech_best: Dict[str, str] = field(default_factory=dict)  # mechanism -> its strongest candidate
    top: str = ""
    runner: str = ""
    lead_lo: float = float("nan")  # the top's score minus the runner-up's, 95 % interval
    lead_hi: float = float("nan")
    p_chance: float = float("nan")  # share of eye shuffles whose best candidate scores as high
    verdict: str = ""  # clear / lead / tie / none / models / few
    mech_top: str = ""
    mech_verdict: str = ""
    best_fit: str = ""  # the reading whose three-metric fit predicts best (LOO R^2)
    notes: List[str] = field(default_factory=list)


@dataclass
class SetCompare:
    """Which set (pkg / board / full ...) the eye follows most, on the rows every set has."""

    scenario: str
    target: str
    groups: List[str] = field(default_factory=list)
    n: int = 0  # eye rows in every set, with every candidate
    best: Dict[str, str] = field(default_factory=dict)  # set -> its strongest candidate (same rows)
    score: Dict[str, float] = field(default_factory=dict)  # set -> that candidate's r, physical way
    r: Dict[str, Dict[str, float]] = field(default_factory=dict)  # set -> candidate -> r (same rows)
    win: Dict[str, float] = field(default_factory=dict)  # set -> share of resamples its best wins
    #: candidate -> set -> share of resamples in which that set's reading is the strongest
    cand_win: Dict[str, Dict[str, float]] = field(default_factory=dict)
    top: str = ""
    runner: str = ""
    lead_lo: float = float("nan")  # the top set's best score minus the runner-up's, 95 %
    lead_hi: float = float("nan")
    verdict: str = ""  # clear / lead / tie / none / few
    notes: List[str] = field(default_factory=list)


@dataclass
class EyeResult:
    settings: EyeSettings
    bits: List[Bit] = field(default_factory=list)
    stats: List[Stat] = field(default_factory=list)
    fits: List[Fit] = field(default_factory=list)
    rankings: List[Ranking] = field(default_factory=list)
    #: (scenario, method) -> Pearson r of the three metrics with each other (METRICS order)
    collin: Dict[Tuple[str, str], List[List[float]]] = field(default_factory=dict)
    messages: List[str] = field(default_factory=list)
    #: model -> the report's frequency grid (Hz) for the aggressor curves
    freqs: Dict[str, np.ndarray] = field(default_factory=dict, repr=False)
    #: the sets compared ("pkg", "board", "full"), empty when the rows name their models
    groups: List[str] = field(default_factory=list)
    compares: List[SetCompare] = field(default_factory=list)

    def scenarios(self) -> List[str]:
        """What the statistics are kept under: the scenarios, or with sets "scenario · set"."""
        return _unique(b.view for b in self.bits)

    def base_scenarios(self) -> List[str]:
        return _unique(b.scenario for b in self.bits)

    def view_parts(self, view: str) -> Tuple[str, str]:
        """(scenario, set) of a view."""
        for b in self.bits:
            if b.view == view:
                return b.scenario, b.group
        return view, ""

    def compare(self, scen: str, target: str) -> Optional[SetCompare]:
        for c in self.compares:
            if (c.scenario, c.target) == (scen, target):
                return c
        return None

    def targets(self) -> List[str]:
        return [t for t in TARGETS if any(t in b.eye for b in self.bits)]

    def stat(self, scen: str, target: str, method: str, metric: str) -> Optional[Stat]:
        for s in self.stats:
            if (s.scenario, s.target, s.method, s.metric) == (scen, target, method, metric):
                return s
        return None

    def stat_by_id(self, scen: str, target: str, cid: str) -> Optional[Stat]:
        method, metric = cid.split("|", 1)
        return self.stat(scen, target, method, metric)

    def fit(self, scen: str, target: str, method: str) -> Optional[Fit]:
        for f in self.fits:
            if (f.scenario, f.target, f.method) == (scen, target, method):
                return f
        return None

    def ranking(self, scen: str, target: str) -> Optional[Ranking]:
        for k in self.rankings:
            if (k.scenario, k.target) == (scen, target):
                return k
        return None

    def best(self, scen: str, target: str) -> Optional[Stat]:
        """The candidate with the strongest correlation of the physical sign (or, if none
        has it, the largest |r|)."""
        cands = [s for s in self.stats if s.scenario == scen and s.target == target
                 and math.isfinite(s.r)]
        if not cands:
            return None
        good = [s for s in cands if s.sign_ok]
        return max(good, key=lambda s: s.score) if good else max(cands, key=lambda s: abs(s.r))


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


#: eigenvalues of the centred terms' normal matrix below this share of the largest are left
#: out (a direction the terms do not span); the report does the same
LSQ_CUTOFF = 1e-12


def _lsq(cols: np.ndarray, y: np.ndarray):
    """Least squares of y on the columns (n x p) and a constant: the columns centred, the
    normal equations solved with the pseudo-inverse - the way the report solves them, so both
    agree even when the terms move together.  Returns (coef, intercept, fitted, centred
    columns, the pseudo-inverse)."""
    n, my = len(y), float(np.mean(y))
    if cols.shape[1] == 0:
        return np.zeros(0), my, np.full(n, my), cols, np.zeros((0, 0))
    mx = cols.mean(axis=0)
    xc = cols - mx
    pinv = np.linalg.pinv(xc.T @ xc, rcond=LSQ_CUTOFF, hermitian=True)
    coef = pinv @ (xc.T @ (y - my))
    return coef, my - float(mx @ coef), my + xc @ coef, xc, pinv


def multi_fit(x: np.ndarray, y: np.ndarray, names: Sequence[str]):
    """Least squares of y on the columns of x.  Returns (Fit fields, fitted y);
    constant columns are dropped, and at least terms + 2 points are needed."""
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    n = len(y)
    keep = [j for j in range(x.shape[1]) if np.ptp(x[:, j]) > 1e-12]
    dropped = [names[j] for j in range(x.shape[1]) if j not in keep]
    out = {"terms": [names[j] for j in keep], "coef": {}, "beta": {}, "vif": {}, "dr2": {},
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
    coef, icpt, fitted, xc, pinv = _lsq(xs, y)
    e = y - fitted
    sst = float(np.sum((y - y.mean()) ** 2))
    sse = float(np.sum(e * e))
    out["intercept"] = icpt
    sy = float(np.std(y))
    for j, name in enumerate(out["terms"]):
        out["coef"][name] = float(coef[j])
        out["beta"][name] = float(coef[j] * np.std(xs[:, j]) / sy) if sy > 0 else float("nan")
    if sst > 0:
        out["r2"] = 1.0 - sse / sst
        if n - p - 1 > 0:
            out["r2_adj"] = 1.0 - (1.0 - out["r2"]) * (n - 1) / (n - p - 1)
        h = 1.0 / n + np.sum(xc * (xc @ pinv), axis=1)
        out["leverage"] = h
        if np.all(1.0 - h > 1e-9):
            press = float(np.sum((e / (1.0 - h)) ** 2))
            out["q2"] = 1.0 - press / sst
    for j, name in enumerate(out["terms"]):
        others = [k for k in range(p) if k != j]
        if sst > 0:
            # unique share: the R^2 lost when the term is left out
            ej = y - _lsq(xs[:, others], y)[2]
            out["dr2"][name] = out["r2"] - (1.0 - float(np.sum(ej * ej)) / sst)
        if not others:
            out["vif"][name] = 1.0
            continue
        res = xs[:, j] - _lsq(xs[:, others], xs[:, j])[2]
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


def _name_rx(name: str):
    """A name found inside another, case and punctuation blind; a number does not run on
    ("ch1" is not in "ch10")."""
    key = _norm(name)
    if not key:
        return None
    body = r"[^a-z0-9]*".join(re.escape(c) for c in key)
    pre = r"(?<![0-9])" if key[0].isdigit() else ""
    post = r"(?![0-9])" if key[-1].isdigit() else ""
    return re.compile(pre + body + post, re.I)


def match_model(name: str, models: Sequence[str]) -> Tuple[Optional[str], List[str]]:
    """The model a row names: exact, then case / punctuation blind, then the one model whose
    name holds the row's name or is held in it ("revA" -> "lp5_revA").  Returns (model, [])
    or (None, the models it could be)."""
    hit = _match(name, models)
    if hit:
        return hit, []
    rx = _name_rx(name)
    if rx is None:
        return None, []
    near = []
    for m in models:
        mx = _name_rx(m)
        if mx is not None and (rx.search(m) or mx.search(name)):
            near.append(m)
    if len(near) == 1:
        return near[0], []
    return None, near


def set_label(model: str, name: str) -> str:
    """What is left of a model's name without what an eye row names: "pkg_ch0" less "ch0"
    is "pkg", "SoC_PKG_ch0_ext" less "ch0" is "SoC_PKG_ext"; "" if the name is not in it."""
    rx = _name_rx(name)
    m = rx.search(model) if rx is not None else None
    if not m:
        return ""
    rest = model[:m.start()] + model[m.end():]
    rest = re.sub(r"[\W_]+", lambda x: x.group(0)[0], rest)
    return re.sub(r"^[\W_]+|[\W_]+$", "", rest)


def model_sets(names: Sequence[str], models: Sequence[str]
               ) -> Tuple[List[str], Dict[str, Dict[str, str]]]:
    """Eye rows that name what several models share ("ch0" of pkg_ch0, board_ch0, full_ch0),
    one model in each set: the sets in order (pkg, board, full) and, per such name, its model
    in each set.  ([], {}) when fewer than two sets come out, or when more rows name a single
    model than name a channel of the sets (then a name that fits several is a mistake)."""
    sets: Dict[str, Dict[str, str]] = {}
    order: List[str] = []
    n_set = n_one = 0
    for name in names:
        if not name:
            continue
        hit, near = match_model(name, models)
        if hit:
            n_one += 1
            continue
        if name in sets:
            n_set += 1
            continue
        if len(near) < 2:
            continue
        labels: Dict[str, str] = {}
        for m in near:
            lab = set_label(m, name)
            if not lab or lab in labels:
                labels = {}
                break
            labels[lab] = m
        if labels:
            sets[name] = labels
            n_set += 1
            order += [lab for lab in labels if lab not in order]
    if len(order) < 2 or n_set <= n_one:
        return [], {}
    return order, sets


def bits_per_model(res: "EyeResult") -> List[Tuple[str, int]]:
    """(model, matched bits) in the order the models first appear."""
    count: Dict[str, int] = {}
    for b in res.bits:
        count[b.model] = count.get(b.model, 0) + 1
    return list(count.items())


def matched_line(res: "EyeResult", n_rows: int) -> str:
    """"36 bit(s) matched of 36 row(s) - 2 models analysed together: revA 18, revB 18." """
    if res.groups:
        per = []
        for g in res.groups:
            mine = [b for b in res.bits if b.group == g]
            n_m = len(_unique(b.model for b in mine))
            per.append(f"{g} {len(mine)} bits" + (f" ({n_m} models)" if n_m > 1 else ""))
        return (f"{len(_unique(b.row for b in res.bits))} row(s) matched of {n_rows} - "
                f"{len(res.groups)} sets, each correlated on its own and compared: "
                + ", ".join(per) + ".")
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


class _Reader:
    """Reads one bit's metrics and crosstalk parts; caches what bits share."""

    def __init__(self, analysis: Analysis, st: EyeSettings):
        self.a, self.st = analysis, st
        self.totals: Dict[tuple, float] = {}
        self.picks: Dict[str, np.ndarray] = {}  # model -> indices of the report grid
        self.freqs: Dict[str, np.ndarray] = {}

    def pick(self, alias: str, f: np.ndarray) -> np.ndarray:
        """At most SPEC_PTS evenly spread points of the model's grid, for the report."""
        if alias not in self.picks:
            n = len(f)
            idx = np.unique(np.round(np.linspace(0, n - 1, min(n, SPEC_PTS))).astype(int))
            self.picks[alias], self.freqs[alias] = idx, f[idx]
        return self.picks[alias]

    def edge(self, gbps: float) -> Tuple[float, float, float]:
        """(the edge used in s, f_t, t_r) for a net at ``gbps``: see :meth:`EyeSettings.tx_filter`."""
        ft, tr = self.st.tx_filter(gbps)
        return self.st.edge_s(gbps), ft, tr

    def bit(self, alias: str, scen: str, net: str, tx: str, rx: str, byte: str = "",
            eye: Optional[Dict[str, float]] = None) -> Bit:
        a, st, proj = self.a, self.st, self.a.project
        gbps = proj.gbps_of(net)
        fb = gbps * 1e9
        fr = st.rx_bw * fb if st.rx_bw > 0 else 0.0
        t_edge, ft, tr = self.edge(gbps)
        b = Bit(model=alias, scenario=scen, net=net, tx=tx, rx=rx, byte=byte, gbps=gbps,
                eye=dict(eye or {}), edge_ps=t_edge * 1e12 if t_edge > 0 else float("nan"))
        nyq = proj.nyquist_hz(net)
        f = a.models[alias].freq
        w = weight(f, fb, ft, fr, tr)
        tkey = (fb, ft, fr, tr)
        if tkey not in self.totals:
            self.totals[tkey] = weight_total(fb, ft, fr, tr=tr)
        if self.totals[tkey] > 0:
            b.coverage = min(1.0, float(np.sum(w * bin_widths(f)) / self.totals[tkey]))
        keys = metric_keys(st.basis, scen, net, tx, rx)
        for m in ("IL", "RL"):
            b.nyq[m] = a.value_at(alias, keys[m], nyq)
            b.wtd[m] = weighted_db(f, a.power(alias, keys[m]), w)
        b.nyq["PSXT"] = a.value_at(alias, keys["PSXT"], nyq)
        # the ICN, aggressor by aggressor: each at its own rate and edge, the victim's receiver
        parts = []
        idx = self.pick(alias, f)
        for k in a.slot(alias, scen, _KINDS[st.basis]["XT"], rx, net):
            g = proj.gbps_of(k.aggr)
            _, ft_a, tr_a = self.edge(g)
            p = a.power(alias, k)
            parts.append(XtPart(k.aggr, a.item(alias, k).xtype, g, a.value_at(alias, k, nyq),
                                _db10(icn_power(f, p, g * 1e9, ft_a, fr, tr_a)), ft=ft_a, tr=tr_a,
                                curve=10.0 * np.log10(np.maximum(np.asarray(p, float)[idx], 1e-30))))
        tot_n = sum(10 ** (x.nyq_db / 10) for x in parts if math.isfinite(x.nyq_db))
        tot_i = sum(10 ** (x.icn_db / 10) for x in parts if math.isfinite(x.icn_db))
        for x in parts:
            if tot_n > 0 and math.isfinite(x.nyq_db):
                x.share_nyq = 10 ** (x.nyq_db / 10) / tot_n
            if tot_i > 0 and math.isfinite(x.icn_db):
                x.share_icn = 10 ** (x.icn_db / 10) / tot_i
        parts.sort(key=lambda x: -x.share_icn if math.isfinite(x.share_icn) else 0.0)
        b.xt = parts
        b.wtd["PSXT"] = _db10(tot_i) if parts else float("nan")
        return b


def _finish_bits(analysis: Analysis, res: EyeResult) -> None:
    """Bytes guessed from the names, and the weighting's notes."""
    st, msgs = res.settings, res.messages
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
    if st.basis == "vtf" and not st.has_rise():
        msgs.append("no driver rise time: the weighting has no transmitter filter")
    lone = [b for b in res.bits if not b.xt]
    if lone:
        msgs.append(f"{len(lone)} bit(s) have no aggressor in their scenario (no PSXT): "
                    + ", ".join(f"{b.model} {b.scenario} {b.net}" for b in lone[:8]))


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
    keep = name_matcher(st.victims)
    reader = _Reader(analysis, st)
    seen: Dict[tuple, int] = {}
    unmatched: Dict[str, List[str]] = {}
    # sets: rows naming "ch0" of pkg_ch0 / board_ch0 / full_ch0 go to every set
    groups, sets = model_sets([r.model for r in rows], models)
    res.groups = groups
    set_of: Dict[str, Tuple[str, str]] = {}  # model -> (its set, what the rows call it)
    for name, labels in sets.items():
        for lab, m in labels.items():
            set_of.setdefault(m, (lab, name))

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
        # model: one, or with sets one in each
        if row.model and row.model in sets:
            targets = [(lab, m, row.model) for lab, m in sets[row.model].items()]
        elif row.model:
            alias, near = match_model(row.model, models)
            if alias is None:
                if near:
                    miss(f"model name fits several models ({', '.join(near)})",
                         f"{where} ({row.model})")
                else:
                    miss(f"model not analysed (analysed: {', '.join(models)})",
                         f"{where} ({row.model})")
                continue
            targets = [("", alias, "")]
        elif default_model:
            targets = [("", default_model, "")]
        else:
            miss(f"no model column and {len(models)} models are analysed: add a model column "
                 f"or pick the model for rows without one", where)
            continue
        if groups and not targets[0][0]:
            # a row naming one model while the others name the sets' channels: its model's set
            lab, name = set_of.get(targets[0][1], ("", ""))
            if not lab:
                miss(f"model in none of the sets ({', '.join(groups)})",
                     f"{where} ({targets[0][1]})")
                continue
            targets = [(lab, targets[0][1], name)]
        for group, alias, unit in targets:
            at = f"{where} [{alias}]" if group else where
            md = analysis.models[alias]
            roles = md.roles.get(scen, {})
            net = _match_net(row.net, list(roles), proj.locations)
            if net is None:
                miss(f"net not driven in {scen}", at)
                continue
            if not keep(net):
                miss(f"outside the victim filter ({st.victims})", at)
                continue
            tx, _, outs = roles[net]
            if not outs:
                miss(f"net has no OUT port in {scen}", at)
                continue
            rx = outs[0][0]
            if row.rx:
                got = _match(row.rx, [o for o, _ in outs])
                if got is None:
                    miss("receiving side not an OUT port of the net", f"{at} ({row.rx})")
                    continue
                rx = got
            elif len(outs) > 1:
                msgs.append(f"{alias} / {scen} / {net}: {len(outs)} OUT ports, {rx} used "
                            f"(add an rx column to pick)")
            keys = metric_keys(st.basis, scen, net, tx, rx)
            if any(analysis.item(alias, k) is None for k in keys.values()):
                if st.basis == "vtf":
                    miss("VTF is off for the scenario (tab 2), or use the S-parameter basis",
                         f"{at} ({scen})")
                else:
                    miss("metric missing", at)
                continue
            ident = (alias, scen, net, rx)
            if ident in seen:
                msgs.append(f"line {row.line}: {alias} / {scen} / {net} repeats line "
                            f"{seen[ident]}; the later row is used")
                res.bits = [b for b in res.bits if (b.model, b.scenario, b.net, b.rx) != ident]
            seen[ident] = row.line
            b = reader.bit(alias, scen, net, tx, rx, row.byte, row.values)
            b.group, b.unit, b.row = group, unit, row.line
            res.bits.append(b)

    for why, what in unmatched.items():
        more = f", ... (+{len(what) - 8})" if len(what) > 8 else ""
        msgs.append(f"{len(what)} row(s) skipped - {why}: {', '.join(what[:8])}{more}")
    if not res.bits:
        msgs.append("no eye row matched a bit")
        return res
    res.freqs = reader.freqs
    _finish_bits(analysis, res)
    if groups:
        found = [g for g in groups if any(b.group == g for b in res.bits)]
        if len(found) < len(groups):
            msgs.append("no bit in the set(s) " + ", ".join(g for g in groups if g not in found))
        res.groups = found
    _statistics(res)
    _compare_sets(res)
    return res


def extract_values(analysis: Analysis, settings: Optional[EyeSettings] = None,
                   models: Sequence[str] = (), scenarios: Sequence[str] = ()) -> EyeResult:
    """No eye data: every victim of every scenario (those the victim filter keeps), with its
    metrics and crosstalk parts - the bit and crosstalk tables, without statistics."""
    st = settings or EyeSettings()
    res = EyeResult(settings=st)
    keep = name_matcher(st.victims)
    reader = _Reader(analysis, st)
    scen_names = [s.name for s in analysis.project.scenarios]
    skipped: List[str] = []
    for alias in (list(models) or list(analysis.models)):
        md = analysis.models.get(alias)
        if md is None:
            continue
        for scen in (list(scenarios) or scen_names):
            for net, (tx, _, outs) in sorted(md.roles.get(scen, {}).items(),
                                             key=lambda kv: _net_order(kv[0])):
                if not keep(net):
                    continue
                for rx, _ in outs:
                    keys = metric_keys(st.basis, scen, net, tx, rx)
                    if any(analysis.item(alias, k) is None for k in keys.values()):
                        skipped.append(f"{alias} {scen}")
                        break
                    res.bits.append(reader.bit(alias, scen, net, tx, rx))
    if skipped:
        res.messages.append("no VTF in " + ", ".join(_unique(skipped))
                            + " - turn VTF on for the scenario (tab 2), or use the S-parameter basis")
    if not res.bits:
        res.messages.append("no victim" + (f" matches the filter {st.victims!r}" if st.victims else ""))
        return res
    res.freqs = reader.freqs
    _finish_bits(analysis, res)
    return res


def _net_order(name: str):
    from .units import natural_key

    return natural_key(name)


def _byte_key(b: Bit) -> str:
    """A byte is one model's byte: revA's byte 0 and revB's byte 0 are two groups."""
    return f"{b.model}|{b.byte}" if b.byte else ""


def _per_model(pts: Sequence[Bit], x: Sequence[float], y: Sequence[float]) -> Dict[str, float]:
    """r inside each model with at least 4 bits - only when there are two such models."""
    idx: Dict[str, List[int]] = {}
    for i, b in enumerate(pts):
        idx.setdefault(b.model, []).append(i)
    big = {m: ii for m, ii in idx.items() if len(ii) >= 4}
    if len(big) < 2:
        return {}
    xa, ya = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    return {m: pearson(xa[ii], ya[ii]) for m, ii in big.items()}


def _statistics(res: EyeResult) -> None:
    for scen in res.scenarios():
        bits = [b for b in res.bits if b.view == scen]
        for method in METHODS:
            terms = METRICS
            good = [b for b in bits if all(math.isfinite(b.metric(method, m)) for m in terms)]
            if len(good) >= 3:
                mat = np.array([[b.metric(method, m) for m in terms] for b in good])
                res.collin[(scen, method)] = [[pearson(mat[:, i], mat[:, j]) for j in range(len(terms))]
                                              for i in range(len(terms))]
        for target in TARGETS:
            tb = [b for b in bits if target in b.eye]
            if not tb:
                continue
            for method in METHODS:
                for metric in METRICS:
                    pts = [b for b in tb if math.isfinite(b.metric(method, metric))]
                    x = [b.metric(method, metric) for b in pts]
                    y = [b.eye[target] for b in pts]
                    r = pearson(x, y)
                    lo, hi = fisher_ci(r, len(pts))
                    slope, icpt = line_fit(x, y)
                    rb, nb, g = within_groups(x, y, [_byte_key(b) for b in pts])
                    rm, nm, gm = within_groups(x, y, [b.model for b in pts])
                    res.stats.append(Stat(scen, target, method, metric, len(pts), r, lo, hi,
                                          spearman(x, y), slope, icpt, rb, nb, g,
                                          sd=float(np.std(x)) if x else float("nan"),
                                          r_models=_per_model(pts, x, y),
                                          r_inmodel=rm if gm >= 2 else float("nan"),
                                          n_inmodel=nm if gm >= 2 else 0,
                                          models=gm if gm >= 2 else 0))
                terms = METRICS
                pts = [b for b in tb if all(math.isfinite(b.metric(method, m)) for m in terms)]
                fit = Fit(scen, target, method, len(pts))
                if pts:
                    x = np.array([[b.metric(method, m) for m in terms] for b in pts])
                    y = np.array([b.eye[target] for b in pts])
                    fields_, fitted = multi_fit(x, y, list(terms))
                    lev = fields_.pop("leverage", None)
                    for k, v in fields_.items():
                        setattr(fit, k, v)
                    if lev is not None and len(lev) and float(np.max(lev)) > HIGH_LEVERAGE:
                        i = int(np.flatnonzero(lev >= np.max(lev) - 1e-3)[0])  # the first of a tie
                        fit.note = (fit.note + "; " if fit.note else "") + \
                            f"{pts[i].model} {pts[i].net} carries the fit (leverage {lev[i]:.2f})"
                    if fitted is not None:
                        for b, v in zip(pts, fitted):
                            b.pred[f"{method}|{target}"] = float(v)
                else:
                    fit.note = "no bit with all three metrics"
                res.fits.append(fit)
            res.rankings.append(_rank(res, scen, target, tb))


def _scores(x: np.ndarray, y: np.ndarray, sign: np.ndarray) -> np.ndarray:
    """Pearson r of every candidate (x: samples x bits x candidates, y: samples x bits),
    turned the physical way; -inf where it cannot be computed."""
    xc = x - x.mean(axis=1, keepdims=True)
    yc = y - y.mean(axis=1, keepdims=True)
    num = np.einsum("bnc,bn->bc", xc, yc)
    den = np.sqrt(np.einsum("bnc,bnc->bc", xc, xc) * np.einsum("bn,bn->b", yc, yc)[:, None])
    with np.errstate(invalid="ignore", divide="ignore"):
        sc = num / den * sign
    return np.where(np.isfinite(sc), sc, -np.inf)


def _rank(res: EyeResult, scen: str, target: str, tb: Sequence[Bit]) -> Ranking:
    """Order the candidates by correlation in the physical direction, then resample the
    bits to see how often each comes first - alone and per mechanism."""
    basis = res.settings.basis
    rk = Ranking(scen, target)
    stats = {cand_id(s.method, s.metric): s for s in res.stats
             if s.scenario == scen and s.target == target and math.isfinite(s.r)}
    if not stats:
        rk.verdict = rk.mech_verdict = "few"
        return rk
    ids = sorted(stats, key=lambda c: -stats[c].score)
    rk.order = ids
    for mech in MECHANISMS:
        mine = [c for c in ids if MECH_OF[stats[c].metric] == mech]
        if mine:
            rk.mech_best[mech] = mine[0]
    rk.top = ids[0]
    rk.runner = ids[1] if len(ids) > 1 else ""
    fits = [f for f in (res.fit(scen, target, m) for m in METHODS)
            if f is not None and math.isfinite(f.q2)]
    if fits:
        rk.best_fit = max(fits, key=lambda f: f.q2).method

    pts = [b for b in tb if all(math.isfinite(b.metric(stats[c].method, stats[c].metric))
                                for c in ids)]
    rk.n = len(pts)
    if rk.n >= MIN_RANK_BITS:
        x = np.array([[b.metric(stats[c].method, stats[c].metric) for c in ids] for b in pts])
        y = np.array([b.eye[target] for b in pts])
        sign = np.array([stats[c].expect for c in ids], dtype=float)
        rng = np.random.default_rng(BOOT_SEED)
        idx = rng.integers(0, rk.n, size=(N_BOOT, rk.n))
        sc = _scores(x[idx], y[idx], sign)
        # chance: the eye shuffled against the bits, the best of every candidate each time
        perm = np.argsort(rng.random((N_PERM, rk.n)), axis=1)
        best = _scores(np.broadcast_to(x, (N_PERM,) + x.shape), y[perm], sign).max(axis=1)
        obs = float(_scores(x[None], y[None], sign)[0].max())
        rk.p_chance = float((1 + np.sum(best >= obs - 1e-12)) / (1 + N_PERM))
        first = np.argmax(sc, axis=1)
        rk.win = {c: float(np.mean(first == i)) for i, c in enumerate(ids)}
        singles = np.array([i for i, c in enumerate(ids) if MECH_OF[stats[c].metric] in MECHANISMS])
        if len(singles):
            mech_first = singles[np.argmax(sc[:, singles], axis=1)]
            mech_of_i = np.array([MECH_OF[stats[c].metric] for c in ids])
            rk.mech_win = {m: float(np.mean(mech_of_i[mech_first] == m)) for m in MECHANISMS}
        if rk.runner:
            d = sc[:, 0] - sc[:, 1]
            d = d[np.isfinite(d)]
            if len(d):
                rk.lead_lo, rk.lead_hi = (float(v) for v in np.percentile(d, [2.5, 97.5]))
        for c, w in rk.win.items():
            stats[c].win = w

    top = stats[rk.top]
    if rk.n < MIN_RANK_BITS or not math.isfinite(top.r_lo):
        rk.verdict = "few"
    elif top.score <= 0 or top.r_lo <= 0.0 <= top.r_hi or rk.p_chance > P_CHANCE:
        rk.verdict = "none"
    elif top.between_models_only:
        rk.verdict = "models"
    else:
        w = rk.win.get(rk.top, 0.0)
        rk.verdict = ("clear" if w >= CLEAR_WIN and rk.lead_lo > 0 else
                      "lead" if w >= LEAD_WIN else "tie")
    if rk.mech_win:
        rk.mech_top = max(MECHANISMS, key=lambda m: rk.mech_win.get(m, 0.0))
    elif top.mech in MECHANISMS:
        rk.mech_top = top.mech
    if rk.verdict in ("few", "none", "models"):
        rk.mech_verdict = rk.verdict
    else:
        w = rk.mech_win.get(rk.mech_top, 0.0)
        rk.mech_verdict = "clear" if w >= CLEAR_WIN else "lead" if w >= LEAD_WIN else "tie"

    # what to keep in mind about the leaders
    others = sorted((rk.mech_best[m] for m in MECHANISMS
                     if m in rk.mech_best and rk.mech_best[m] != rk.top),
                    key=lambda c: -stats[c].score)
    for c in ([rk.top] + others)[:2]:
        s = stats[c]
        lab = cand_label(basis, s.method, s.metric)
        if s.n_byte >= 4 and math.isfinite(s.r_byte) and abs(s.r_byte) >= 0.2 and \
                s.r_byte * s.expect < 0 < s.score:
            rk.notes.append(f"{lab}: inside bytes it goes the other way (in-byte r {s.r_byte:+.2f}) "
                            f"- its r comes from differences between bytes or models (Vref, "
                            f"strobe, revision), not from the bits themselves")
        each = ", ".join(f"{m} {v:+.2f}" for m, v in s.r_models.items())
        same = [m for m, v in s.r_models.items() if math.isfinite(v) and v * s.expect >= 0.3]
        flip = [m for m, v in s.r_models.items() if math.isfinite(v) and v * s.expect < 0]
        if s.r_models and s.score > 0 and not same and not (c == rk.top and rk.verdict == "models"):
            rk.notes.append(f"{lab}: inside the models it does not follow the eye ({each}) - its "
                            f"r comes from the difference between the models, not from the bits")
        elif flip and s.score > 0:
            rk.notes.append(f"{lab}: the sign is not the same in every model ({each})")
        if math.isfinite(s.rho) and abs(s.rho - s.r) > 0.3:
            rk.notes.append(f"{lab}: Spearman {s.rho:+.2f} against r {s.r:+.2f} - outliers or a "
                            f"curved relation")
        if math.isfinite(s.sd) and s.sd < SMALL_SPREAD:
            rk.notes.append(f"{lab} hardly changes across the bits (sd {s.sd:.3g} "
                            f"dB) - too little to move the eye by itself; "
                            f"its r likely comes from something that changes with it")
    wrong = [c for c in ids if stats[c].score < 0 and abs(stats[c].r) >= 0.5]
    if wrong:
        rk.notes.append("wrong sign, so a companion of something else rather than a cause: "
                        + ", ".join(f"{cand_label(basis, stats[c].method, stats[c].metric)} "
                                    f"r {stats[c].r:+.2f}" for c in wrong[:4]))
    return rk


def _compare_sets(res: EyeResult) -> None:
    """Per scenario and target, the sets on the rows they all have: which set's strongest
    reading follows the eye most.  The rows are resampled (the same rows for every set) and
    each time the set with the highest r the physical way, its best candidate's, wins."""
    if len(res.groups) < 2:
        return
    basis = res.settings.basis
    cands = [cand_id(m, k) for m in METHODS for k in METRICS]
    sign = np.array([EXPECT[c.split("|", 1)[1]] for c in cands], dtype=float)
    for scen in res.base_scenarios():
        for target in res.targets():
            by: Dict[str, Dict[int, Bit]] = {}
            for g in res.groups:
                mine = {b.row: b for b in res.bits
                        if b.scenario == scen and b.group == g and target in b.eye}
                if mine:
                    by[g] = mine
            groups = list(by)
            if len(groups) < 2:
                continue
            cmp = SetCompare(scen, target, groups)
            res.compares.append(cmp)
            rows = [r for r in by[groups[0]]
                    if all(r in by[g] for g in groups)
                    and all(math.isfinite(by[g][r].metric(*c.split("|", 1)))
                            for g in groups for c in cands)]
            cmp.n = len(rows)
            if cmp.n < 3:
                cmp.verdict = "few"
                continue
            n_g, n_c = len(groups), len(cands)
            x = np.array([[[by[g][r].metric(*c.split("|", 1)) for c in cands] for g in groups]
                          for r in rows])
            y = np.array([by[groups[0]][r].eye[target] for r in rows], dtype=float)
            flat = x.reshape(cmp.n, n_g * n_c)
            sg = np.tile(sign, n_g)
            obs = _scores(flat[None], y[None], sg)[0].reshape(n_g, n_c)
            for gi, g in enumerate(groups):
                cmp.r[g] = {c: float(obs[gi, ci] * sign[ci]) if np.isfinite(obs[gi, ci])
                            else float("nan") for ci, c in enumerate(cands)}
                ci = int(np.argmax(obs[gi]))
                cmp.best[g] = cands[ci]
                cmp.score[g] = float(obs[gi, ci]) if np.isfinite(obs[gi, ci]) else float("nan")
            order = sorted(groups, key=lambda g: -cmp.score[g] if math.isfinite(cmp.score[g])
                           else math.inf)
            cmp.top, cmp.runner = order[0], order[1]
            if cmp.n >= MIN_RANK_BITS:
                rng = np.random.default_rng(BOOT_SEED)
                idx = rng.integers(0, cmp.n, size=(N_BOOT, cmp.n))
                sc = _scores(flat[idx], y[idx], sg).reshape(N_BOOT, n_g, n_c)
                best = sc.max(axis=2)
                first = np.argmax(best, axis=1)
                cmp.win = {g: float(np.mean(first == gi)) for gi, g in enumerate(groups)}
                each = np.argmax(sc, axis=1)  # per candidate, the set whose reading is strongest
                cmp.cand_win = {c: {g: float(np.mean(each[:, ci] == gi))
                                    for gi, g in enumerate(groups)}
                                for ci, c in enumerate(cands)}
                with np.errstate(invalid="ignore"):
                    d = best[:, groups.index(cmp.top)] - best[:, groups.index(cmp.runner)]
                d = d[np.isfinite(d)]
                if len(d):
                    cmp.lead_lo, cmp.lead_hi = (float(v) for v in np.percentile(d, [2.5, 97.5]))
            top_rk = res.ranking(f"{scen}{VIEW_SEP}{cmp.top}", target)
            if cmp.n < MIN_RANK_BITS:
                cmp.verdict = "few"
            elif not cmp.score[cmp.top] > 0 or (top_rk is not None
                                                 and top_rk.verdict in ("none", "few")):
                cmp.verdict = "none"
            else:
                w = cmp.win.get(cmp.top, 0.0)
                cmp.verdict = ("clear" if w >= CLEAR_WIN and cmp.lead_lo > 0 else
                               "lead" if w >= LEAD_WIN else "tie")
            # what to keep in mind
            more = {g: len(by[g]) for g in groups if len(by[g]) > cmp.n}
            if more:
                cmp.notes.append(f"compared on the {cmp.n} rows every set has, with every "
                                 f"reading (" + ", ".join(f"{g} has {n}" for g, n in more.items())
                                 + ")")
            if top_rk is not None and top_rk.verdict == "models":
                cmp.notes.append(f"inside {cmp.top} the strongest reading only follows the "
                                 f"difference between its models, not the bits")
            c = cmp.best[cmp.top]
            ci, ti = cands.index(c), groups.index(cmp.top)
            lab = cand_label(basis, *c.split("|", 1))
            for gi, g in enumerate(groups):
                if g == cmp.top:
                    continue
                rr = pearson(x[:, ti, ci], x[:, gi, ci])
                if math.isfinite(rr) and rr >= 0.9:
                    cmp.notes.append(f"{lab} of {cmp.top} and of {g} move together across the "
                                     f"rows (r {rr:+.2f}): the same differences, which the eye "
                                     f"cannot tell apart")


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
    sets = bool(res.groups)
    header = ["model"] + (["set", "row_model"] if sets else []) + \
        ["scenario", "net", "byte", "tx", "rx", "gbps", "nyquist_GHz"]
    header += targets
    for method in METHODS:
        header += [f"{metric_label(basis, m)} {method} dB" for m in METRICS]
    header += ["aggressors", "top aggressor (ICN share)", f"driver_edge_{res.settings.edge_def}_ps",
               "weight_coverage"]
    for t in targets:
        for method in METHODS:
            header += [f"fit {t} ({method})", f"residual {t} ({method})"]
    rows = []
    for b in sorted(res.bits, key=lambda b: (b.scenario, b.group, b.model, b.byte, b.net)):
        row = [b.model] + ([b.group, b.unit] if sets else []) + \
            [b.scenario, b.net, b.byte, b.tx, b.rx, b.gbps, round(b.gbps / 2, 6)]
        row += [_r(b.eye.get(t, float("nan"))) for t in targets]
        for method in METHODS:
            row += [_r(b.metric(method, m)) for m in METRICS]
        top = (f"{b.xt[0].aggr} ({b.xt[0].share_icn * 100:.0f} %)"
               if b.xt and math.isfinite(b.xt[0].share_icn) else "")
        row += [len(b.xt), top, _r(b.edge_ps, 3), _r(b.coverage)]
        for t in targets:
            for method in METHODS:
                p = b.pred.get(f"{method}|{t}", float("nan"))
                e = b.eye.get(t, float("nan"))
                row += [_r(p), _r(e - p)]
        rows.append(row)
    return header, rows


XT_HEADER = ["model", "scenario", "victim", "rx", "victim_gbps", "rank", "aggressor", "type",
             "aggressor_gbps", "xt_nyq_dB", "share_nyq_pct", "icn_part_dB", "share_icn_pct",
             "cumulative_icn_pct", "victim_psxt_nyq_dB", "victim_icn_dB"]


def xt_table(res: EyeResult) -> Tuple[List[str], List[list]]:
    """Every aggressor of every bit: its crosstalk at Nyquist and its part of the ICN."""
    rows = []
    sets = bool(res.groups)
    for b in sorted(res.bits, key=lambda b: (b.scenario, b.group, b.model, b.byte,
                                             _net_order(b.net))):
        cum = 0.0
        for i, x in enumerate(b.xt, 1):
            if math.isfinite(x.share_icn):
                cum += x.share_icn
            rows.append([b.model] + ([b.group] if sets else []) +
                        [b.scenario, b.net, b.rx, b.gbps, i, x.aggr, x.xtype, x.gbps,
                         _r(x.nyq_db), _r(x.share_nyq * 100, 2), _r(x.icn_db),
                         _r(x.share_icn * 100, 2), _r(cum * 100, 2), _r(b.nyq.get("PSXT")),
                         _r(b.wtd.get("PSXT"))])
    return XT_HEADER[:1] + (["set"] if sets else []) + XT_HEADER[1:], rows


STAT_HEADER = ["scenario", "set", "target", "method", "kind", "metric", "mechanism",
               "expected_sign", "n", "pearson_r", "r_lo95", "r_hi95", "spearman_rho", "slope",
               "intercept", "within_byte_r", "within_byte_n", "bytes", "within_model_r",
               "r_per_model", "metric_sd",
               "rank", "boot_win", "r2", "r2_adj", "q2_loo", "beta_std", "vif", "dr2_unique", "note"]


def stat_table(res: EyeResult) -> Tuple[List[str], List[list]]:
    basis = res.settings.basis
    blank = {h: "" for h in STAT_HEADER}

    def row(**kw) -> list:
        d = dict(blank)
        d.update(kw)
        d["scenario"], d["set"] = res.view_parts(d["scenario"])
        return [d[h] for h in header]

    header = [h for h in STAT_HEADER if h != "set" or res.groups]
    rows = []
    for cmp in res.compares:
        view = f"{cmp.scenario}{VIEW_SEP}"
        for g in cmp.groups:
            c = cmp.best.get(g)
            if not c:
                continue
            method, metric = c.split("|", 1)
            rows.append(row(scenario=view + g, target=cmp.target, method=method,
                            kind="set_compare", metric=cand_label(basis, method, metric),
                            mechanism=MECH_OF[metric], expected_sign=EXPECT[metric], n=cmp.n,
                            pearson_r=_r(cmp.r[g][c]), rank=1 + sorted(
                                cmp.groups, key=lambda x: -cmp.score[x]).index(g),
                            boot_win=_r(cmp.win.get(g, float("nan")), 3),
                            note=(f"{cmp.verdict}; lead over {cmp.runner} "
                                  f"{_fmt(cmp.lead_lo)}..{_fmt(cmp.lead_hi)}"
                                  + "".join(f" | {n}" for n in cmp.notes))
                            if g == cmp.top else ""))
    for scen in res.scenarios():
        for target in res.targets():
            rk = res.ranking(scen, target)
            rank = {c: i + 1 for i, c in enumerate(rk.order)} if rk else {}
            if rk is not None and rk.top:
                top = res.stat_by_id(scen, target, rk.top)
                rows.append(row(scenario=scen, target=target, method=top.method, kind="verdict",
                                metric=cand_label(basis, top.method, top.metric),
                                mechanism=top.mech, n=rk.n,
                                pearson_r=_r(top.r), r_lo95=_r(top.r_lo), r_hi95=_r(top.r_hi),
                                rank=1, boot_win=_r(rk.win.get(rk.top, float("nan")), 3),
                                note=f"{rk.verdict}; chance p {_p(rk.p_chance)}; lead over the runner-up "
                                     f"{_fmt(rk.lead_lo)}..{_fmt(rk.lead_hi)}"
                                     + "".join(f" | {n}" for n in rk.notes)))
                for mech in MECHANISMS:
                    c = rk.mech_best.get(mech)
                    if not c:
                        continue
                    s = res.stat_by_id(scen, target, c)
                    rows.append(row(scenario=scen, target=target, method=s.method,
                                    kind="mechanism", metric=cand_label(basis, s.method, s.metric),
                                    mechanism=mech,
                                    expected_sign=s.expect, n=s.n, pearson_r=_r(s.r),
                                    r_lo95=_r(s.r_lo), r_hi95=_r(s.r_hi), rank=rank.get(c, ""),
                                    boot_win=_r(rk.mech_win.get(mech, float("nan")), 3),
                                    note=(rk.mech_verdict if mech == rk.mech_top else "")))
            for method in METHODS:
                for metric in METRICS:
                    s = res.stat(scen, target, method, metric)
                    if s is None:
                        continue
                    rows.append(row(
                        scenario=scen, target=target, method=method, kind="single",
                        metric=metric_label(basis, metric), mechanism=s.mech,
                        expected_sign=s.expect, n=s.n,
                        pearson_r=_r(s.r), r_lo95=_r(s.r_lo), r_hi95=_r(s.r_hi),
                        spearman_rho=_r(s.rho), slope=_r(s.slope), intercept=_r(s.intercept),
                        within_byte_r=_r(s.r_byte), within_byte_n=s.n_byte, bytes=s.bytes,
                        within_model_r=_r(s.r_inmodel),
                        r_per_model=" ".join(f"{m}:{v:+.3f}" for m, v in s.r_models.items()
                                             if math.isfinite(v)),
                        metric_sd=_r(s.sd), rank=rank.get(cand_id(method, metric), ""),
                        boot_win=_r(s.win, 3),
                        note="" if s.sign_ok or not math.isfinite(s.r) else "opposite to the expected sign"))
                f = res.fit(scen, target, method)
                if f is None:
                    continue
                if not f.terms or not math.isfinite(f.intercept):
                    rows.append(row(scenario=scen, target=target, method=method, kind="fit",
                                    n=f.n, note=f.note))
                    continue
                rows.append(row(scenario=scen, target=target, method=method, kind="fit",
                                metric="(intercept)", n=f.n, slope=_r(f.intercept), r2=_r(f.r2),
                                r2_adj=_r(f.r2_adj), q2_loo=_r(f.q2), note=f.note))
                for m in f.terms:
                    rows.append(row(scenario=scen, target=target, method=method, kind="fit",
                                    metric=metric_label(basis, m), mechanism=MECH_OF[m],
                                    expected_sign=EXPECT[m], n=f.n,
                                    slope=_r(f.coef[m]), r2=_r(f.r2), r2_adj=_r(f.r2_adj),
                                    q2_loo=_r(f.q2), beta_std=_r(f.beta[m]), vif=_r(f.vif[m]),
                                    dr2_unique=_r(f.dr2.get(m, float("nan")))))
        for method in METHODS:
            mat = res.collin.get((scen, method))
            if not mat:
                continue
            terms = METRICS
            for i, a in enumerate(terms):
                for j in range(i + 1, len(terms)):
                    rows.append(row(scenario=scen, method=method, kind="metric_vs_metric",
                                    metric=f"{metric_label(basis, a)} ~ "
                                           f"{metric_label(basis, terms[j])}",
                                    pearson_r=_r(mat[i][j])))
    return header, rows


def stats_path(path: str) -> str:
    stem, ext = os.path.splitext(path)
    return f"{stem}_stats{ext or '.csv'}"


def xt_path(path: str) -> str:
    stem, ext = os.path.splitext(path)
    return f"{stem}_xt{ext or '.csv'}"


def write_csv(res: EyeResult, path: str) -> Tuple[str, ...]:
    """The bit table at ``path``, the aggressors next to it (``<name>_xt.csv``) and, with eye
    data, the statistics (``<name>_stats.csv``)."""
    from .export import write_csv as _write

    _write(path, *bit_table(res))
    out = [path]
    xp = xt_path(path)
    _write(xp, *xt_table(res))
    out.append(xp)
    if res.targets():
        sp = stats_path(path)
        _write(sp, *stat_table(res))
        out.append(sp)
    return tuple(out)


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


def _curve(c: Optional[np.ndarray]) -> list:
    """A dB curve for the report: 0.01 dB, the -300 dB floor as null."""
    if c is None:
        return []
    return [round(float(v), 2) if v > -299.0 else None for v in c]


def report_data(res: EyeResult, title: str = "Eye vs channel metrics",
                meta: Sequence[str] = ()) -> dict:
    st = res.settings
    rates = [b.gbps for b in res.bits]
    lines = [f"Metrics: {BASIS_LABELS[st.basis]}",
             "@Nyq: each net's own bit rate / 2",
             f"@wtd: {st.describe_weight(rates)}; PSXT @wtd is the ICN, each aggressor at its own "
             f"rate and edge, dB re the aggressors' amplitude"]
    if st.victims:
        lines.append(f"Victims: {st.victims} (aggressors: every other net the scenario drives)")
    lines += list(meta)
    return _j({
        "v": 5,
        "title": title,
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "meta": lines,
        "messages": list(res.messages),
        "basis": st.basis,
        "methods": {m: METHOD_LABELS[m] for m in METHODS},
        "short": dict(METHOD_SHORT),
        "metrics": list(METRICS),
        "labels": {m: metric_label(st.basis, m) for m in METRICS},
        "mech": dict(MECH_OF),
        "expect": dict(EXPECT),
        "mechanisms": list(MECHANISMS),
        "nBoot": N_BOOT,
        # for the statistics the report computes again when channels are turned off
        "consts": {"z95": _Z95, "nBoot": N_BOOT, "nPerm": N_PERM, "pChance": P_CHANCE,
                   "clearWin": CLEAR_WIN, "leadWin": LEAD_WIN, "minRank": MIN_RANK_BITS,
                   "highLev": HIGH_LEVERAGE, "smallSpread": SMALL_SPREAD, "seed": BOOT_SEED},
        "targets": {t: TARGET_LABELS[t] for t in res.targets()},
        "units": dict(TARGET_UNITS),
        "scenarios": res.scenarios(),
        "groups": list(res.groups),
        "views": {v: list(res.view_parts(v)) for v in res.scenarios()} if res.groups else {},
        "compares": [{"scen": c.scenario, "target": c.target, "groups": c.groups, "n": c.n,
                      "best": c.best, "score": c.score, "r": c.r, "win": c.win,
                      "candWin": c.cand_win, "top": c.top, "runner": c.runner,
                      "leadLo": c.lead_lo, "leadHi": c.lead_hi, "verdict": c.verdict,
                      "notes": c.notes, "text": compare_lines(res, c)} for c in res.compares],
        "worst": int(st.worst),
        "rxBw": st.rx_bw,
        "edgeDef": st.edge_def,
        "freq": {m: [round(float(x) / 1e9, 5) for x in f] for m, f in res.freqs.items()},
        "bits": [{"model": b.model, "scen": b.view, "grp": b.group, "unit": b.unit, "row": b.row,
                  "net": b.net, "byte": b.byte,
                  "tx": b.tx, "rx": b.rx, "gbps": b.gbps, "eye": b.eye, "nyq": b.nyq,
                  "wtd": b.wtd, "pred": b.pred, "cov": b.coverage, "edge": b.edge_ps,
                  "xt": [[x.aggr, x.xtype, x.gbps, x.nyq_db, x.share_nyq, x.icn_db, x.share_icn,
                          x.ft / 1e9, x.tr * 1e9] for x in b.xt],
                  "sx": [_curve(x.curve) for x in b.xt]} for b in res.bits],
        "stats": [{"scen": s.scenario, "target": s.target, "method": s.method,
                   "metric": s.metric, "n": s.n, "r": s.r, "lo": s.r_lo, "hi": s.r_hi,
                   "rho": s.rho, "slope": s.slope, "icpt": s.intercept, "rb": s.r_byte,
                   "nb": s.n_byte, "g": s.bytes, "sd": s.sd, "rm": s.r_models, "win": s.win,
                   "rim": s.r_inmodel}
                  for s in res.stats],
        "fits": [{"scen": f.scenario, "target": f.target, "method": f.method, "n": f.n,
                  "terms": f.terms, "coef": f.coef, "beta": f.beta, "vif": f.vif, "dr2": f.dr2,
                  "icpt": f.intercept, "r2": f.r2, "r2a": f.r2_adj, "q2": f.q2,
                  "note": f.note} for f in res.fits],
        "rankings": [{"scen": k.scenario, "target": k.target, "n": k.n, "order": k.order,
                      "win": k.win, "mechWin": k.mech_win, "mechBest": k.mech_best,
                      "top": k.top, "runner": k.runner, "leadLo": k.lead_lo,
                      "leadHi": k.lead_hi, "pChance": k.p_chance, "verdict": k.verdict, "mechTop": k.mech_top,
                      "mechVerdict": k.mech_verdict, "bestFit": k.best_fit, "notes": k.notes,
                      "text": ranking_lines(res, k)} for k in res.rankings],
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


def _p(v: float) -> str:
    if not math.isfinite(v):
        return "-"
    return f"< {1 / (1 + N_PERM):.3f}" if v <= 1.5 / (1 + N_PERM) else f"{v:.3f}"


def _pct(v: float) -> str:
    return f"{v * 100:.0f} %" if math.isfinite(v) else "-"


def ranking_lines(res: EyeResult, rk: Ranking) -> List[str]:
    """The verdict for one scenario and target, in words: what the eye follows, which
    mechanism, how sure, and what to keep in mind."""
    basis = res.settings.basis
    head = f"{rk.scenario} - {TARGET_LABELS[rk.target]}"
    if not rk.top:
        return [f"{head}: no correlation could be computed (needs at least 3 bits)"]

    def st(c: str) -> Stat:
        return res.stat_by_id(rk.scenario, rk.target, c)

    def lab(c: str) -> str:
        return cand_label(basis, *c.split("|", 1))

    def rr(c: str) -> str:
        return f"r {st(c).r:+.2f}"

    top = st(rk.top)
    out = []
    if rk.verdict == "few":
        out.append(f"{head}: {rk.n} bit(s) carry every reading - {MIN_RANK_BITS} are needed to "
                   f"rank them; the strongest is {lab(rk.top)} ({rr(rk.top)}, 95 % "
                   f"{_fmt(top.r_lo)}..{_fmt(top.r_hi)})")
    elif rk.verdict == "none":
        why = (f"; the best of {len(rk.order)} readings does as well by chance "
               f"{_pct(rk.p_chance)} of the time"
               if math.isfinite(rk.p_chance) and rk.p_chance > P_CHANCE and top.score > 0 else "")
        out.append(f"{head}: no reading follows the eye the physical way - the strongest, "
                   f"{lab(rk.top)}, has {rr(rk.top)} (95 % {_fmt(top.r_lo)}..{_fmt(top.r_hi)})"
                   + why)
    elif rk.verdict == "models":
        n_m = top.models
        out.append(f"{head}: the eye follows the model, not the bits - {lab(rk.top)} has "
                   f"{rr(rk.top)} across all bits, but {top.r_inmodel:+.2f} once each model's "
                   f"mean is taken out ({n_m} models). Any reading that differs between the models "
                   f"tracks a difference between them, so no mechanism can be named; look inside "
                   f"each model, or add models")
    elif rk.verdict == "clear":
        out.append(f"{head}: the eye follows {lab(rk.top)} ({rr(rk.top)}, 95 % "
                   f"{_fmt(top.r_lo)}..{_fmt(top.r_hi)}, chance p {_p(rk.p_chance)}) - first in "
                   f"{_pct(rk.win.get(rk.top, float('nan')))} of {N_BOOT} resamples, ahead of "
                   f"{lab(rk.runner)} by {_fmt(rk.lead_lo)}..{_fmt(rk.lead_hi)} in r")
    elif rk.verdict == "lead":
        out.append(f"{head}: {lab(rk.top)} leads ({rr(rk.top)}, first in "
                   f"{_pct(rk.win.get(rk.top, float('nan')))} of resamples) but is not settled "
                   f"against {lab(rk.runner)} ({rr(rk.runner)}, "
                   f"{_pct(rk.win.get(rk.runner, float('nan')))})")
    else:
        close = [c for c in rk.order if rk.win.get(c, 0.0) >= 0.1][:4] or rk.order[:3]
        out.append(f"{head}: no single reading stands out - "
                   + ", ".join(f"{lab(c)} {rr(c)} ({_pct(rk.win.get(c, float('nan')))})"
                               for c in close))
    cells = []
    for mech in MECHANISMS:
        c = rk.mech_best.get(mech)
        if not c:
            continue
        w = f"{_pct(rk.mech_win[mech])}, " if mech in rk.mech_win else ""
        cells.append(f"{mech} {w}best {lab(c)} {rr(c)}")
    if cells:
        tail = (f" -> {rk.mech_top} ({rk.mech_verdict})"
                if rk.mech_top and rk.mech_verdict not in ("few", "none", "models") else "")
        out.append("  by mechanism: " + "; ".join(cells) + tail)
    per = []
    for method in METHODS:
        mine = [c for c in rk.order if c.startswith(method + "|")]
        if mine:
            per.append(f"{METHOD_SHORT[method]} {metric_label(basis, mine[0].split('|', 1)[1])} "
                       f"{rr(mine[0])}")
    line = "  best of each reading: " + ", ".join(per)
    f = res.fit(rk.scenario, rk.target, rk.best_fit) if rk.best_fit else None
    if f is not None:
        uniq = ", ".join(f"{MECH_OF[t]} {f.dr2[t]:.2f}" for t in f.terms
                         if math.isfinite(f.dr2.get(t, float("nan"))))
        line += (f"; the three-term fit predicts best with the {METHOD_LABELS[f.method]} reading "
                 f"(LOO R² {fmt_q2(f.q2)}" + (f", R² each term alone adds: {uniq}" if uniq else "")
                 + ")")
    out.append(line)
    out += [f"  note: {n}" for n in rk.notes]
    return out


def compare_lines(res: EyeResult, cmp: SetCompare) -> List[str]:
    """Which set the eye follows, in words, then each set's own best and verdict."""
    basis = res.settings.basis
    head = f"{cmp.scenario} - {TARGET_LABELS[cmp.target]} - sets {', '.join(cmp.groups)}"
    if not cmp.best:
        return [f"{head}: {cmp.n} row(s) are in every set with every reading - too few to "
                f"compare the sets"]

    def lab(g: str) -> str:
        c = cmp.best[g]
        return f"{cand_label(basis, *c.split('|', 1))} r {cmp.r[g][c]:+.2f}"

    def won(g: str) -> str:
        return _pct(cmp.win.get(g, float("nan")))

    order = sorted(cmp.groups, key=lambda g: -cmp.score[g] if math.isfinite(cmp.score[g])
                   else math.inf)
    top, run = cmp.top, cmp.runner
    if cmp.verdict == "few":
        out = [f"{head}: {cmp.n} row(s) are in every set with every reading - {MIN_RANK_BITS} "
               f"are needed to compare the sets; strongest: {top} ({lab(top)})"]
    elif cmp.verdict == "none":
        out = [f"{head}: no set's reading follows the eye the physical way - the strongest is "
               f"{top}'s {lab(top)}"]
    elif cmp.verdict == "clear":
        out = [f"{head}: the eye follows {top} most - its {lab(top)} is stronger than every "
               f"other set's best in {won(top)} of {N_BOOT} resamples, ahead of {run} "
               f"({lab(run)}) by {_fmt(cmp.lead_lo)}..{_fmt(cmp.lead_hi)} in r"]
    elif cmp.verdict == "lead":
        out = [f"{head}: {top} leads ({lab(top)}, first in {won(top)} of resamples) but is not "
               f"settled against {run} ({lab(run)}, {won(run)})"]
    else:
        out = [f"{head}: no set stands out - "
               + ", ".join(f"{g} {lab(g)} ({won(g)})" for g in order)]
    each = []
    for g in order:
        rk = res.ranking(f"{cmp.scenario}{VIEW_SEP}{g}", cmp.target)
        each.append(f"{g} {lab(g)}" + (f" ({rk.verdict})" if rk is not None else ""))
    out.append("  each set's best (its own verdict): " + "; ".join(each))
    out += [f"  note: {n}" for n in cmp.notes]
    return out


def verdict_lines(res: EyeResult) -> List[str]:
    out: List[str] = []
    for cmp in res.compares:
        out += compare_lines(res, cmp)
    for rk in res.rankings:
        out += ranking_lines(res, rk)
    return out


def summary_lines(res: EyeResult) -> List[str]:
    basis = res.settings.basis
    out = []
    for cmp in res.compares:
        out += compare_lines(res, cmp)
    for scen in res.scenarios():
        for target in res.targets():
            n = len([b for b in res.bits if b.view == scen and target in b.eye])
            out.append(f"{scen} - {TARGET_LABELS[target]} ({n} bits), Pearson r per reading:")
            for method in METHODS:
                cells = []
                for metric in METRICS:
                    s = res.stat(scen, target, method, metric)
                    val = f"{s.r:+.2f}" if s is not None and math.isfinite(s.r) else "-"
                    cells.append(f"{metric_label(basis, metric)} {val}")
                f = res.fit(scen, target, method)
                tail = ""
                if f is not None and math.isfinite(f.r2):
                    tail = f" | fit R² {f.r2:.2f}, LOO {fmt_q2(f.q2)}"
                out.append(f"  {METHOD_LABELS[method]:<23} " + "  ".join(cells) + tail)
            rk = res.ranking(scen, target)
            if rk is not None:
                out += ["  " + line for line in ranking_lines(res, rk)]
    return out


def _fmt(v: float) -> str:
    return f"{v:+.2f}" if math.isfinite(v) else "-"


def fmt_q2(v: float) -> str:
    """Leave-one-out R²; anything below -1 (far worse than the mean) as "< -1"."""
    if not math.isfinite(v):
        return "-"
    return "< -1" if v < -1 else f"{v:+.2f}"
