"""Single bit response (SBR) under the VTF terminations.

The nets you pick each send one bit - ``010`` (a 1 among 0s) or ``101`` (a 0 among
1s) - while every other net stays quiet, and the waveform is read at every signal
port of the scenario:

* ``thru``    a driven net's own receiver (OUT): its pulse response;
* ``driver``  a driven net's own driver pin (IN, behind Ron);
* ``input``   a driven net's source itself (``<net>@src``): the bit as put in, before
  Ron - open circuit, so not loaded by the channel;
* ``NEXT`` / ``FEXT``  a quiet net's pin on the drivers' side / on the far side
  (``XT`` when the drivers sit on more than one side, or the side is unknown).

Terminations are the scenario's VTF ones (tab 3 / VTF setup): every IN port is a
source behind its Ron, every OUT port is loaded by its ODT, the other ports keep
their own loads.  A source swings between 0 and ``swing`` volts (open circuit,
behind Ron), as the VTF's 1 V source does.

The bit of a net at ``rate`` is ``UI = 1 / rate`` long with linear-ramp edges whose
0-100 % time is ``rise_ui`` UI; its 50 % points are at t = 0 and t = UI at the
source, so its spectrum is ``UI sinc(f UI) sinc(f t_r) exp(-j pi f UI)``.  An optional
receiver filter (4th-order Butterworth at ``rx_bw`` x the receiving net's rate, so
``|H|^2 = 1 / (1 + (f / f_r)^8)`` as in the eye correlation's weighting) shapes the
waveforms at OUT ports only.

The network is linear, so at port ``k``

    v_k(t) = sum_d  V [ p_kd(t)            ]  for a 010 driver d
                    V [ H_kd(0) - p_kd(t)  ]  for a 101 driver d

with ``p_kd`` the response to the unit bit: ``H_kd(f)`` (the VTF, ``V_k / Vs_d``) put
on a uniform grid from DC (magnitude and unwrapped phase interpolated), times the
bit's spectrum, tapered over the top tenth of the file's band and inverse
transformed.  The time step is the fastest driven net's UI / ``os`` exactly.

The main cursor of a ``thru`` waveform is its largest swing away from the level it
starts from (up for 010, down for 101), ``h_k`` its value ``k`` UI later (the net's
own UI), all measured from that level.

Breakdown (built-in engine): at the ports of the nets in ``split`` each driver's own
term of that sum is kept as a part - the waveform the port would show with only that
driver sending its bit (and the others quiet) - so the waveform is exactly its own
net's part plus each aggressor's.  A 101 driver's part carries its DC level
``V H_kd(0)``.

SPICE engine (PrimeSim): one deck per model with the channel as an S element and the
same terminations - each driven net's bit is a PWL source behind its Ron (the same
trapezoid the built-in engine uses), the quiet nets' drivers are their Ron to ground,
every OUT port its ODT, every other port its load - and a probe on every shown port.
Its waveforms are put on the built-in engine's time grid (the .tran step is that grid's
step unless chosen) and the RX filter, which the deck leaves out, is applied to them
after the run; the level before the bit is the simulator's operating point.
"""

from __future__ import annotations

import csv
import math
import os
import re
from dataclasses import asdict, dataclass, field, fields
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .analysis import Analysis
from .project import TERM_LABELS, TermRule
from .tdr import DEFAULT_COMMAND, DEFAULT_OPTIONS, ENGINE_LABELS, ENGINES, LAUNCHER_LOG, \
    DeckStatus, _load_lines, _q, _wrap, scan_folder

PATTERNS = ("010", "101")
X_UNITS = ("ns", "ui")
#: samples per UI (of the fastest driven net) at least
OS_MIN = 32
#: the time window in UI: as long as the file's frequency step resolves, within these
M_MIN, M_MAX = 64, 8192
#: the top share of the file's band that is tapered (Hann) so the cut does not ring
TAPER = 0.1
#: shown before the bit's edge, in UI of the fastest driven net
PRE_UI = 2.0
#: auto window: until every thru waveform stays within this share of its main cursor ...
SETTLE = 0.01
#: ... and this many UI more (of the slowest driven net)
SETTLE_PAD_UI = 4.0
#: cursors listed around the main one
CURSORS = (-1, 1, 2)


def butterworth4(f: np.ndarray, fr: float) -> np.ndarray:
    """4th-order Butterworth low-pass at ``fr`` (complex, 1 at DC)."""
    s = 1j * np.asarray(f, dtype=float) / fr
    poles = np.exp(1j * np.pi * (2 * np.arange(1, 5) + 3) / 8.0)
    return 1.0 / np.prod(s[:, None] - poles[None, :], axis=1)


def to_uniform(freq: np.ndarray, h: np.ndarray, fu: np.ndarray) -> np.ndarray:
    """``h`` (F, ...) on the uniform grid ``fu`` (inside the file's band): magnitude and
    unwrapped phase interpolated, DC the first point's magnitude with its phase snapped
    to 0 or pi (a real number)."""
    freq = np.asarray(freq, dtype=float)
    h = np.asarray(h, dtype=complex)
    shape = h.shape[1:]
    h2 = h.reshape(len(freq), -1)
    mag = np.abs(h2)
    ph = np.unwrap(np.angle(h2), axis=0)
    if freq[0] > 0:
        ph_dc = np.round(ph[0] / math.pi) * math.pi
        freq = np.concatenate(([0.0], freq))
        mag = np.vstack((mag[:1], mag))
        ph = np.vstack((ph_dc[None], ph))
    out = np.empty((len(fu), h2.shape[1]), dtype=complex)
    for j in range(h2.shape[1]):
        out[:, j] = np.interp(fu, freq, mag[:, j]) * np.exp(1j * np.interp(fu, freq, ph[:, j]))
    return out.reshape((len(fu),) + shape)


def dc_value(freq: np.ndarray, h: np.ndarray) -> np.ndarray:
    """``H(0)`` as :func:`to_uniform` puts it: the first point itself at DC, else its
    magnitude with the phase snapped to 0 or pi."""
    h0 = np.asarray(h, dtype=complex)[0]
    if float(np.asarray(freq)[0]) <= 0:
        return h0.real
    return np.abs(h0) * np.where(np.cos(np.angle(h0)) >= 0, 1.0, -1.0)


@dataclass
class SbrSettings:
    scenario: str = ""
    models: List[str] = field(default_factory=list)  # empty: every analysed model
    bits: Dict[str, str] = field(default_factory=dict)  # net -> "010" / "101"
    gbps: float = 0.0  # every driven net at this rate; 0: each net's own (project speed)
    rise_ui: float = 0.2  # 0-100 % time of the linear edges, in the net's own UI
    swing: float = 1.0  # V, the source's step (open circuit, behind Ron)
    rx_bw: float = 0.0  # receiver filter at rx_bw x the receiving net's rate; 0: off
    show_out: bool = True  # receivers (OUT ports)
    show_in: bool = True  # drivers (IN ports)
    show_src: bool = True  # the driven nets' inputs: the source before Ron
    window_ui: float = 0.0  # shown after the edge, UI of the fastest driven net; 0: auto
    x_unit: str = "ns"  # the HTML's time axis: "ns" or "ui" (fastest driven net)
    min_mv: float = 0.0  # quiet ports whose largest swing is under this are left out
    engine: str = "builtin"  # "builtin" (FFT of the VTF) or "spice" (a PrimeSim deck per model)
    work_dir: str = ""  # SPICE: decks under work_dir/<model>/sbr/
    command: str = DEFAULT_COMMAND
    cpu: int = 4
    options: str = DEFAULT_OPTIONS
    step_ps: float = 0.0  # SPICE .tran step; 0: the built-in engine's time step
    timeout_min: float = 0.0  # SPICE: stop waiting after this long; 0: as long as it takes
    split: List[str] = field(default_factory=list)  # nets whose waveforms are broken down

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: Optional[dict]) -> "SbrSettings":
        st = cls()
        d = d or {}
        for f in fields(cls):
            if f.name not in d:
                continue
            v = d[f.name]
            try:
                if f.name in ("models", "split"):
                    v = [str(x) for x in v]
                elif f.name == "bits":
                    v = {str(k): str(b) for k, b in dict(v).items() if str(b) in PATTERNS}
                elif isinstance(getattr(st, f.name), bool):
                    v = bool(v)
                elif isinstance(getattr(st, f.name), int):
                    v = int(v)
                elif isinstance(getattr(st, f.name), float):
                    v = float(v)
                else:
                    v = str(v)
            except (TypeError, ValueError):
                continue
            setattr(st, f.name, v)
        if st.x_unit not in X_UNITS:
            st.x_unit = "ns"
        if st.engine not in ENGINES:
            st.engine = "builtin"
        return st

    def rate_of(self, project, net: str) -> float:
        """Gb/s of ``net``'s bit."""
        return float(self.gbps) if self.gbps > 0 else float(project.gbps_of(net))

    def describe(self, project=None) -> str:
        by: Dict[str, List[str]] = {}
        for n, b in self.bits.items():
            by.setdefault(b, []).append(n)
        pats = "; ".join(f"{b}: {', '.join(ns)}" for b, ns in sorted(by.items()))
        if self.gbps > 0:
            rate = f"{self.gbps:g} Gb/s"
        elif project is not None:
            rates = sorted({self.rate_of(project, n) for n in self.bits})
            rate = " / ".join(f"{r:g}" for r in rates) + " Gb/s (each net's own)"
        else:
            rate = "each net's own rate"
        rx = (f"RX 4th-order Butterworth at {self.rx_bw:g} x rate (OUT ports)"
              if self.rx_bw > 0 else "RX filter off")
        how = ("SPICE (PrimeSim deck per model; the RX filter applied to its waveforms)"
               if self.engine == "spice" else "built-in (FFT of the VTF)")
        return (f"{self.scenario}: {pats} (others quiet); {rate}; edges 0-100 % "
                f"{self.rise_ui:g} UI linear; source (input, <net>@src) {self.swing:g} V "
                "behind each driver's Ron, "
                f"receivers on ODT (VTF); {rx}; t = 0 at the 50 % point of the bit's "
                f"first edge at the source; {how}")


@dataclass
class SbrPart:
    """One driver's share of a waveform: what the port shows with only that driver
    sending its bit.  The parts of a waveform add up to it."""

    net: str  # the driver's net
    bit: str  # "010" / "101"
    volt: np.ndarray  # V, on the waveform's time points
    base: float  # its level before the bit (a 101 driver's DC share)
    own: bool = False  # the waveform's own net

    def peak(self, time: np.ndarray) -> Tuple[float, float]:
        dev = self.volt - self.base
        i = int(np.argmax(np.abs(dev)))
        return float(dev[i]), float(time[i])

    def at(self, time: np.ndarray, t: float) -> float:
        return float(np.interp(t, time, self.volt) - self.base)


@dataclass
class SbrCurve:
    model: str
    net: str
    loc: str
    side: str  # "IN" / "OUT"
    role: str  # "thru" / "driver" / "NEXT" / "FEXT" / "XT"
    time: np.ndarray  # s, 0 at the 50 % point of the bit's rising edge at the source
    volt: np.ndarray  # V
    base: float  # the level before the bit (and long after it)
    ui: float  # s, the net's own UI
    sign: int = 0  # thru / driver: +1 for 010, -1 for 101
    source: str = "builtin"  # the engine: "builtin" / "spice"
    parts: List[SbrPart] = field(default_factory=list)  # its breakdown, if asked for

    def t_ref(self) -> float:
        """Where the breakdown is read: the main cursor of a driven net's receiver,
        else the largest swing."""
        if self.role == "thru":
            return self.main_cursor()[1]
        return self.peak()[1]

    @property
    def port(self) -> str:
        return f"{self.net}@{self.loc}"

    @property
    def tag(self) -> str:
        """The model, and the engine when it is SPICE (how the outputs tell them apart)."""
        return self.model if self.source == "builtin" else f"{self.model} (SPICE)"

    @property
    def label(self) -> str:
        return f"{self.port} ({self.role})"

    def peak(self) -> Tuple[float, float]:
        """``(dv, t)``: the largest swing away from the base level, signed, and when."""
        dev = self.volt - self.base
        i = int(np.argmax(np.abs(dev)))
        return float(dev[i]), float(self.time[i])

    def main_cursor(self) -> Tuple[float, float]:
        """``(h0, t0)`` of a driven net's waveform: its largest swing in the bit's
        direction, from the base level."""
        if not self.sign:
            return float("nan"), float("nan")
        dev = (self.volt - self.base) * self.sign
        i = int(np.argmax(dev))
        return float(dev[i] * self.sign), float(self.time[i])

    def cursors(self, ks: Sequence[int] = CURSORS) -> Dict[int, float]:
        """``h_k``: the waveform ``k`` UI after the main cursor, from the base level
        (NaN outside the window)."""
        _, t0 = self.main_cursor()
        out = {}
        for k in ks:
            t = t0 + k * self.ui
            ok = self.sign and self.time[0] <= t <= self.time[-1]
            out[k] = float(np.interp(t, self.time, self.volt) - self.base) if ok else float("nan")
        return out

    def isi(self) -> float:
        """``sum_{k != 0} |h_k|`` over the window (peak distortion)."""
        if not self.sign:
            return float("nan")
        _, t0 = self.main_cursor()
        ks = np.arange(math.ceil((self.time[0] - t0) / self.ui),
                       math.floor((self.time[-1] - t0) / self.ui) + 1)
        ks = ks[ks != 0]
        if not len(ks):
            return 0.0
        v = np.interp(t0 + ks * self.ui, self.time, self.volt) - self.base
        return float(np.abs(v).sum())


# ----------------------------------------------------------------------
# the run
# ----------------------------------------------------------------------


def _roles_of(analysis: Analysis, md, scen: str, bits: Dict[str, str]
              ) -> Dict[Tuple[str, str], Tuple[str, str]]:
    """(net, loc) -> (side, role) of every IN / OUT port of the scenario."""
    roles = md.roles[scen]
    drv_locs = {roles[n][0] for n in bits if n in roles}
    one = next(iter(drv_locs)) if len(drv_locs) == 1 else None
    out = {}
    for net, (inp, _, outs) in roles.items():
        for loc, side in [(inp, "IN")] + [(o, "OUT") for o, _ in outs]:
            if net in bits:
                role = "driver" if side == "IN" else "thru"
            elif one is not None and analysis.side_known(loc) and analysis.side_known(one):
                role = "NEXT" if loc == one else "FEXT"
            else:
                role = "XT"
            out[(net, loc)] = (side, role)
    return out


def _grid(freq: np.ndarray, ui_min: float, os: int) -> Tuple[int, float, int]:
    """``(n, df, n_data)``: the samples in the window, its frequency step, and the
    uniform points inside the file's band."""
    fmax = float(freq[-1])
    step = float(np.median(np.diff(freq))) if len(freq) > 1 else fmax
    m = int(math.ceil(1.0 / (step * ui_min))) if step > 0 else M_MIN
    m = min(max(m, M_MIN), M_MAX)
    n = os * m
    df = 1.0 / (n * ui_min / os)
    n_data = min(int(math.floor(fmax / df)) + 1, n // 2 + 1)
    return n, df, n_data


def _oversample(fmax: float, ui_min: float) -> int:
    """Samples per UI of the fastest driven net: at least :data:`OS_MIN`, enough for the
    file's band, even."""
    n = max(OS_MIN, int(math.ceil(2.0 * fmax * ui_min)))
    return n + n % 2


def _setup(analysis: Analysis, settings: SbrSettings, models: Optional[Sequence[str]]):
    """``(scen, bits, ui_of, aliases)`` of a run, or ValueError."""
    proj = analysis.project
    scen = proj.scenario(settings.scenario)
    if scen is None:
        raise ValueError(f"no scenario {settings.scenario!r}")
    bits = {n: b for n, b in settings.bits.items() if b in PATTERNS}
    if not bits:
        raise ValueError("give at least one net a 010 or 101 bit")
    rates = {n: settings.rate_of(proj, n) for n in bits}
    if min(rates.values()) <= 0:
        raise ValueError("every driven net needs a rate above 0")
    ui_of = {n: 1e-9 / r for n, r in rates.items()}
    aliases = [a for a in (models or settings.models or list(analysis.models))
               if a in analysis.models]
    if not aliases:
        raise ValueError("none of the models is analysed")
    return scen, bits, ui_of, aliases


def run(analysis: Analysis, settings: SbrSettings, models: Optional[Sequence[str]] = None,
        log=print, thru_only: bool = False) -> List[SbrCurve]:
    """The waveforms of every shown port of every model (with ``thru_only``, only the
    driven nets' own receivers)."""
    proj = analysis.project
    scen, bits, ui_of, aliases = _setup(analysis, settings, models)
    ui_min, ui_max = min(ui_of.values()), max(ui_of.values())
    fmax = max(float(analysis.models[a].freq[-1]) for a in aliases)
    os = _oversample(fmax, ui_min)
    dt = ui_min / os
    n_pre = int(round(PRE_UI * os))
    out: List[SbrCurve] = []
    ran = False
    for alias in aliases:
        md = analysis.models[alias]
        roles = md.roles.get(scen.name) or {}
        nets = [n for n in bits if n in roles]
        missing = [n for n in bits if n not in roles]
        if missing:
            log(f"{alias}: {', '.join(missing)} not driven in {scen.name} - left out")
        if not nets:
            continue
        ran = True
        v, ports = analysis.vtf_voltages(alias, scen.name, nets)
        out.extend(_model_curves(analysis, alias, md, scen.name, settings, proj, nets,
                                 {n: bits[n] for n in nets}, ui_of, ui_max, v, ports, os, dt,
                                 n_pre, log, thru_only))
    if not ran:
        raise ValueError(f"none of {', '.join(bits)} has an IN port in {scen.name} "
                         f"({', '.join(aliases)})")
    return out


def _model_curves(analysis, alias, md, scen_name, settings, proj, nets, bits, ui_of, ui_max, v,
                  ports, os, dt, n_pre, log, thru_only=False) -> List[SbrCurve]:
    freq = np.asarray(md.freq, dtype=float)
    ui_min = min(ui_of[n] for n in nets)
    n, df, n_data = _grid(freq, ui_min, os)
    fu = np.arange(n_data) * df
    # each driver's bit, signed and scaled, with the taper of the file's top band
    taper = np.ones(n_data)
    edge = (1.0 - TAPER) * float(freq[-1])
    top = fu > edge
    taper[top] = 0.5 * (1.0 + np.cos(np.pi * (fu[top] - edge) / (TAPER * float(freq[-1]))))
    sgn = np.array([1.0 if bits[d] == "010" else -1.0 for d in nets])
    spec = np.empty((n_data, len(nets)), dtype=complex)
    for j, d in enumerate(nets):
        ui = ui_of[d]
        tr = settings.rise_ui * ui
        b = ui * np.sinc(fu * ui) * np.exp(-1j * np.pi * fu * ui)
        if tr > 0:
            b = b * np.sinc(fu * tr)
        spec[:, j] = b * taper * sgn[j] * settings.swing
    dc = dc_value(freq, v) * settings.swing  # (K, D)
    base = (dc * (sgn < 0)[None, :]).sum(axis=1)  # the 101 drivers' DC

    sides = _roles_of(analysis, md, scen_name, bits)
    rows = [k for k, p in enumerate(ports) if p in sides
            and (settings.show_out if sides[p][0] == "OUT" else settings.show_in)]
    thru = [k for k, p in enumerate(ports) if p in sides and sides[p][1] == "thru"]
    if thru_only:
        rows = thru

    def wave(ks: List[int], n_keep: Optional[int]) -> np.ndarray:
        """(len, len(ks)) waveforms from -PRE_UI on: ``n_keep`` samples after t = 0
        (None: all the window holds)."""
        h = to_uniform(freq, v[:, ks, :], fu)  # (n_data, len(ks), D)
        x = (h * spec[:, None, :]).sum(axis=2)
        for c, k in enumerate(ks):
            net, loc = ports[k]
            if settings.rx_bw > 0 and sides[ports[k]][0] == "OUT":
                x[:, c] *= butterworth4(fu, settings.rx_bw * settings.rate_of(proj, net) * 1e9)
        full = np.zeros((n // 2 + 1, len(ks)), dtype=complex)
        full[:n_data] = x
        y = np.fft.irfft(full, n, axis=0) / dt
        stop = n - n_pre if n_keep is None else min(n_keep, n - n_pre)
        return np.vstack((y[n - n_pre:], y[:stop])) + base[ks][None, :]

    def parts(k: int, n_keep: int) -> np.ndarray:
        """(len, D): each driver's term of port k's waveform, without the DC levels."""
        h = to_uniform(freq, v[:, [k], :], fu)[:, 0, :]  # (n_data, D)
        x = h * spec
        net, _ = ports[k]
        if settings.rx_bw > 0 and sides[ports[k]][0] == "OUT":
            x *= butterworth4(fu, settings.rx_bw * settings.rate_of(proj, net) * 1e9)[:, None]
        stop = min(n_keep, n - n_pre)
        out = np.empty((n_pre + stop, x.shape[1]))
        for a in range(0, x.shape[1], 16):
            full = np.zeros((n // 2 + 1, min(16, x.shape[1] - a)), dtype=complex)
            full[:n_data] = x[:, a:a + 16]
            y = np.fft.irfft(full, n, axis=0) / dt
            out[:, a:a + 16] = np.vstack((y[n - n_pre:], y[:stop]))
        return out

    # how long to show: until every thru waveform has settled, or as asked
    if settings.window_ui > 0:
        n_keep = int(round(settings.window_ui * os)) + 1
    else:
        n_keep = int(round(16 * ui_max / dt))
        if thru:
            y = wave(thru, None)[n_pre:]
            for c, k in enumerate(thru):
                dev = np.abs(y[:, c] - base[k])
                pk = float(dev.max())
                if pk <= 0:
                    continue
                i_pk = int(np.argmax(dev))
                last = int(np.nonzero(dev > SETTLE * pk)[0][-1])
                n_keep = max(n_keep, last + int(round(SETTLE_PAD_UI * ui_max / dt)),
                             i_pk + int(round(8 * ui_max / dt)))
        n_keep = min(n_keep, int(0.75 * n) - n_pre)
    n_keep = min(n_keep, n - n_pre)
    t = (np.arange(-n_pre, n_keep) * dt)
    out: List[SbrCurve] = []
    split = set(settings.split) if not thru_only else set()
    min_v = settings.min_mv * 1e-3
    dropped = 0
    if settings.show_src and not thru_only:  # the inputs: each driven net's source
        for d in nets:
            sg = 1 if bits[d] == "010" else -1
            ui = ui_of[d]
            out.append(SbrCurve(model=alias, net=d, loc="src", side="SRC", role="input", time=t,
                                volt=bit_wave(t, sg, settings.swing, ui, settings.rise_ui * ui),
                                base=settings.swing if sg < 0 else 0.0, ui=ui, sign=sg))
    for a in range(0, len(rows), 32):
        ks = rows[a:a + 32]
        y = wave(ks, n_keep)
        for c, k in enumerate(ks):
            net, loc = ports[k]
            side, role = sides[(net, loc)]
            driven = net in bits
            if not driven and net not in split and min_v > 0 \
                    and float(np.max(np.abs(y[:, c] - base[k]))) < min_v:
                dropped += 1
                continue
            curve = SbrCurve(model=alias, net=net, loc=loc, side=side, role=role, time=t,
                             volt=y[:, c].copy(), base=float(base[k]),
                             ui=1e-9 / settings.rate_of(proj, net),
                             sign=(1 if bits[net] == "010" else -1) if driven else 0)
            if net in split:
                px = parts(k, n_keep)
                ps = []
                for j, d in enumerate(nets):
                    b = float(dc[k, j]) if sgn[j] < 0 else 0.0
                    ps.append(SbrPart(d, bits[d], px[:, j] + b, b, own=(d == net)))
                own = [x for x in ps if x.own]
                rest = sorted((x for x in ps if not x.own), key=lambda x: -abs(x.peak(t)[0]))
                curve.parts = own + rest
            out.append(curve)
    log(f"{alias}: {len(out)} waveform(s), {t[-1] * 1e9:.3g} ns after the edge"
        + (f"; {dropped} quiet port(s) under {settings.min_mv:g} mV left out" if dropped else ""))
    return out


# ----------------------------------------------------------------------
# SPICE
# ----------------------------------------------------------------------

DECK_NAME = "sbr.sp"


@dataclass
class SbrProbe:
    """What one probe of a deck reads."""

    net: str
    loc: str
    side: str
    role: str
    sign: int
    ui: float  # s, the net's own UI


@dataclass
class SbrDeck:
    path: str
    model: str
    probes: Dict[str, SbrProbe]  # probe name (lower case) -> the port it reads
    shift: float  # simulator time of t = 0 (the first edge's 50 % point at the source)
    stop: float  # .tran stop
    step: float  # .tran step: the waveforms' time step
    pre: float  # shown before t = 0
    bits: str = ""  # what it drives: "NET=010 NET=101"
    text: str = ""


def bit_pwl(sign: int, swing: float, ui: float, tr: float, t0: float) -> List[Tuple[float, float]]:
    """The source of one bit as PWL corners: 50 % points at ``t0`` and ``t0 + ui``,
    linear edges ``tr`` long (0-100 %) - a UI-long pulse smoothed by a ``tr``-long box,
    the built-in engine's ``UI sinc(f UI) sinc(f t_r)`` (an edge longer than the UI
    never reaches the full swing).  101 (``sign`` < 0) is ``swing`` minus that."""
    mid = t0 + ui / 2
    w1, w2 = (ui + tr) / 2, abs(ui - tr) / 2
    peak = swing * (min(ui, tr) / tr if tr > 0 else 1.0)
    out: List[Tuple[float, float]] = []
    for t, v in ((0.0, 0.0), (mid - w1, 0.0), (mid - w2, peak), (mid + w2, peak), (mid + w1, 0.0)):
        if out and t <= out[-1][0]:  # corners that meet (an edge as long as the UI)
            continue
        out.append((t, v if sign > 0 else swing - v))
    return out


def bit_wave(t: np.ndarray, sign: int, swing: float, ui: float, tr: float) -> np.ndarray:
    """The source of one bit at the times ``t`` (0 at the first edge's 50 % point): the
    trapezoid of :func:`bit_pwl`."""
    t = np.asarray(t, dtype=float)
    if tr > 0:
        mid, w1, w2 = ui / 2, (ui + tr) / 2, abs(ui - tr) / 2
        peak = swing * min(ui, tr) / tr
        v = np.interp(t, [mid - w1, mid - w2, mid + w2, mid + w1], [0.0, peak, peak, 0.0])
    else:
        v = swing * ((t > 0) & (t < ui)) + 0.5 * swing * ((t == 0) | (t == ui))
    return v if sign > 0 else swing - v


def _pwl(points: Sequence[Tuple[float, float]]) -> str:
    return "PWL(" + " ".join(f"{t:.9g} {v:.9g}" for t, v in points) + ")"


def _driver_lines(k: int, node: str, rule: TermRule, z0: float, pwl: str) -> List[str]:
    """A driven net's driver: the bit's source behind its Ron, as the VTF has it (an
    R || C driver is Ron from the source and C from the pad to ground)."""
    t = rule.type
    src = f"src{k}"
    vsrc = f"V{k} {src} 0 {pwl}"
    if t == "short" or (t == "r" and rule.r <= 0):
        return [f"V{k} {node} 0 {pwl}"]
    if t in ("z0", "r"):
        return [vsrc, f"Rd{k} {src} {node} {(z0 if t == 'z0' else rule.r):g}"]
    if t == "rc_parallel":
        return [vsrc, f"Rd{k} {src} {node} {rule.r:g}", f"Cd{k} {node} 0 {rule.c:g}"]
    if t == "rc_series":
        return [vsrc, f"Rd{k} {src} {src}_m {rule.r:g}", f"Cd{k} {src}_m {node} {rule.c:g}"]
    if t == "l":
        return [vsrc, f"Ld{k} {src} {node} {rule.l:g}"]
    # "c" / "open": the VTF's source drives nothing through these either
    return ([f"* the driver is {TERM_LABELS.get(t, t)}: its source drives nothing (as in the VTF)",
             vsrc, f"Rs{k} {src} 0 1e6"] + _load_lines(f"d{k}", node, rule, z0))


def _source_node(k: int, node: str, rule: TermRule) -> str:
    """Where :func:`_driver_lines` puts the bit's source."""
    return node if (rule.type == "short" or (rule.type == "r" and rule.r <= 0)) else f"src{k}"


def _end_load(name: str, node: str, rule: TermRule, z0: float) -> List[str]:
    if rule.type == "short" or (rule.type == "r" and rule.r <= 0):
        return []  # the port's node is 0 in the S element
    return _load_lines(name, node, rule, z0)


def _shorted(rule: TermRule) -> bool:
    return rule.type == "short" or (rule.type == "r" and rule.r <= 0)


def time_step(settings: SbrSettings, ui_min: float, fmax: float) -> float:
    """The .tran step: as chosen, else the built-in engine's time step."""
    if settings.step_ps > 0:
        return settings.step_ps * 1e-12
    return ui_min / _oversample(fmax, ui_min)


def write_deck(analysis: Analysis, alias: str, settings: SbrSettings, snp_path: str,
               deck_path: str, window: float, step: float, ui_min: float) -> SbrDeck:
    """One deck for ``alias``: every driven net's bit at once, a probe on every shown
    IN / OUT port.  ``window``: how long after t = 0 to run."""
    proj = analysis.project
    scen = proj.scenario(settings.scenario)
    md = analysis.models[alias]
    net = md.network
    roles = md.roles.get(scen.name) or {}
    bits = {n: b for n, b in settings.bits.items() if b in PATTERNS and n in roles}
    if not bits:
        raise ValueError(f"{alias}: none of the nets is driven in {scen.name}")
    terms = md.scen_terms[scen.name]
    sides = _roles_of(analysis, md, scen.name, bits)
    idx_of = {(p.net, p.loc): p.index for p in md.ports if p.net}
    ui_of = {n: 1e-9 / settings.rate_of(proj, n) for n in bits}
    edge = {n: max(settings.rise_ui * ui_of[n], step) for n in bits}
    pre = int(round(PRE_UI * ui_min / step)) * step
    # a whole number of steps: the simulator's time points are the waveforms' own
    shift = math.ceil((pre + max(edge.values()) / 2) / step - 1e-9) * step
    stop = shift + window
    z0 = [float(x) for x in net.z0]

    # what each port is: a driven net's driver, a quiet driver, a receiver, or else
    drv: Dict[int, str] = {}
    quiet: Dict[int, str] = {}
    recv: Dict[int, str] = {}
    for n, (inp, _, outs) in roles.items():
        (drv if n in bits else quiet)[idx_of[(n, inp)]] = n
        for o, _ in outs:
            recv[idx_of[(n, o)]] = n
    nodes = []
    for p in md.ports:
        i = p.index
        if i in drv:
            nodes.append(f"n{i + 1}")
        elif i in quiet:
            nodes.append("0" if _shorted(scen.vtf_tx_of(quiet[i])) else f"n{i + 1}")
        elif i in recv:
            nodes.append("0" if _shorted(scen.vtf_rx_of(recv[i])) else f"n{i + 1}")
        elif terms[i].type != "signal" and _shorted(terms[i]):
            nodes.append("0")
        else:
            nodes.append(f"n{i + 1}")
    probes: Dict[str, SbrProbe] = {}
    src_at: Dict[str, str] = {}  # probe -> the node of its source
    if settings.show_src:  # the inputs first, as the built-in engine lists them
        for k, (n, b) in enumerate(bits.items(), 1):
            name = f"sbr{len(probes) + 1}"
            probes[name] = SbrProbe(n, "src", "SRC", "input", 1 if b == "010" else -1,
                                    1e-9 / settings.rate_of(proj, n))
            src_at[name] = _source_node(k, nodes[idx_of[(n, roles[n][0])]], scen.vtf_tx_of(n))
    for (n, loc), (side, role) in sides.items():
        if not (settings.show_out if side == "OUT" else settings.show_in):
            continue
        probes[f"sbr{len(probes) + 1}"] = SbrProbe(
            n, loc, side, role, (1 if bits[n] == "010" else -1) if n in bits else 0,
            1e-9 / settings.rate_of(proj, n))
    if not probes:
        raise ValueError("nothing to show: tick Receivers (OUT), Drivers (IN) or Inputs")

    bit_text = " ".join(f"{n}={b}" for n, b in bits.items())
    lines = [
        f"* chanxt SBR: {alias}, scenario {scen.name}, {len(bits)} driven net(s), "
        f"{len(probes)} probe(s)",
        f"* bits: {bit_text} (every other net quiet)",
        f"* source {settings.swing:g} V behind each driven net's Ron (the scenario's VTF setup), "
        f"edges 0-100 % {settings.rise_ui:g} UI linear (at least one .tran step)",
        "* quiet nets: their driver's Ron to ground; receivers (OUT): their ODT; "
        "other ports: their load (tab 3 / the scenario's idle load) or Z0",
        "* no RX filter here: chanxt applies it to the waveforms it reads",
    ]
    lines += [x for x in settings.options.splitlines() if x.strip()]
    lines.append(f".model chan S tstonefile={_q(os.path.abspath(snp_path))}")
    lines.append("")
    lines += _wrap("S1", nodes, "mname=chan")
    lines += ["", "* driven nets: the bit behind the driver's Ron"]
    for k, (n, b) in enumerate(bits.items(), 1):
        i = idx_of[(n, roles[n][0])]
        tx = scen.vtf_tx_of(n)
        sign = 1 if b == "010" else -1
        pts = bit_pwl(sign, settings.swing, ui_of[n], edge[n], shift)
        lines.append(f"* {n} (IN at {roles[n][0]}, port {i + 1}): {b} at "
                     f"{settings.rate_of(proj, n):g} Gb/s, driver {tx.describe()}")
        lines += _driver_lines(k, nodes[i], tx, z0[i], _pwl(pts))
    if quiet:
        lines += ["", "* quiet nets: the driver's Ron to ground"]
        for i, n in sorted(quiet.items()):
            lines += _end_load(f"q{i + 1}", nodes[i], scen.vtf_tx_of(n), z0[i])
    if recv:
        lines += ["", "* receivers (OUT): ODT"]
        for i, n in sorted(recv.items()):
            lines += _end_load(f"o{i + 1}", nodes[i], scen.vtf_rx_of(n), z0[i])
    other = [p.index for p in md.ports if p.index not in drv and p.index not in quiet
             and p.index not in recv]
    loads = []
    for i in other:
        rule = TermRule(type="z0") if terms[i].type == "signal" else terms[i]
        loads += _end_load(f"t{i + 1}", nodes[i], rule, z0[i])
    if loads:
        lines += ["", "* other ports: their load"] + loads
    lines += ["", "* probes: net | loc | side | role | bit sign | the net's UI (s)"]
    for name, pr in probes.items():
        at = src_at[name] if name in src_at else nodes[idx_of[(pr.net, pr.loc)]]
        lines.append(f"* probe {name}: {pr.net} | {pr.loc} | {pr.side} | {pr.role} | "
                     f"{pr.sign} | {pr.ui:.9g}")
        lines.append(f"E{name} {name} 0 {at} 0 1")
    lines.append("")
    lines.append(f".tran {step:.9g} {stop:.9g}")
    lines += _wrap(".print tran", [f"v({name})" for name in probes], "")
    lines[-1] = lines[-1].rstrip()
    lines.append(f"* time shift: t = 0 (the first edge's 50 % point at the source) is at "
                 f"{shift:.9g} s; shown from {pre:.9g} s before")
    lines.append(".end")
    text = "\n".join(lines) + "\n"
    os.makedirs(os.path.dirname(os.path.abspath(deck_path)), exist_ok=True)
    with open(deck_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return SbrDeck(deck_path, alias, probes, shift, stop, step, pre, bit_text, text)


def write_decks(analysis: Analysis, settings: SbrSettings, models: Optional[Sequence[str]] = None,
                log=print) -> List[SbrDeck]:
    """One deck per model under ``work_dir/<model>/sbr/``; a model with no .sNp on disk
    (a connected one) is written as one first.  The run is as long as the built-in
    engine's window (``window_ui``, or until the driven nets' receivers settle)."""
    from .touchstone import write_touchstone

    if not settings.work_dir:
        raise ValueError("choose a working directory for the SPICE run")
    proj = analysis.project
    scen, bits, ui_of, aliases = _setup(analysis, settings, models)
    ui_min, ui_max = min(ui_of.values()), max(ui_of.values())
    fmax = max(float(analysis.models[a].freq[-1]) for a in aliases)
    step = time_step(settings, ui_min, fmax)
    decks = []
    for alias in aliases:
        md = analysis.models[alias]
        roles = md.roles.get(scen.name) or {}
        nets = [n for n in bits if n in roles]
        if not nets:
            log(f"{alias}: none of {', '.join(bits)} is driven in {scen.name} - no deck")
            continue
        if settings.window_ui > 0:
            window = settings.window_ui * ui_min
        else:
            thru = run(analysis, settings, [alias], log=lambda *_: None, thru_only=True)
            window = float(thru[0].time[-1]) if thru else 16 * ui_max
        spec = next((m for m in proj.models if m.alias == alias), None)
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", alias)
        folder = os.path.join(settings.work_dir, safe)
        os.makedirs(folder, exist_ok=True)
        snp = spec.path if (spec is not None and spec.path and os.path.exists(spec.path)) else ""
        if not snp:
            snp = os.path.join(folder, f"{safe}.s{md.network.nports}p")
            write_touchstone(md.network, snp)
            log(f"{alias}: written as {snp} for the S element")
        deck = write_deck(analysis, alias, settings, snp, os.path.join(folder, "sbr", DECK_NAME),
                          window, step, ui_min)
        decks.append(deck)
        log(f"{alias}: deck {deck.path} ({len(deck.probes)} probe(s), "
            f"{window * 1e9:.3g} ns after the edge, step {step * 1e12:.4g} ps)")
    if not decks:
        raise ValueError(f"none of {', '.join(bits)} has an IN port in {scen.name}")
    return decks


def rx_filtered(volt: np.ndarray, base: float, dt: float, fr: float) -> np.ndarray:
    """``volt`` through the receiver filter (4th-order Butterworth at ``fr``): the swing
    from ``base``, zero-padded, filtered in frequency."""
    y = np.asarray(volt, dtype=float) - base
    n = len(y)
    m = 2 * n
    f = np.fft.rfftfreq(m, dt)
    out = np.fft.irfft(np.fft.rfft(y, m) * butterworth4(f, fr), m)[:n]
    return out + base


def spice_curve(deck: SbrDeck, probe: str, t_sim: np.ndarray, v: np.ndarray,
                settings: SbrSettings) -> Optional[SbrCurve]:
    """A probe's listing as a waveform on the deck's time grid (t = 0 at the first
    edge's 50 % point), with the RX filter at OUT ports."""
    pr = deck.probes[probe]
    t = np.asarray(t_sim, dtype=float) - deck.shift
    v = np.asarray(v, dtype=float)
    if len(t) < 2:
        return None
    n_pre = int(round(deck.pre / deck.step))
    n_end = int(math.floor(min(t[-1], deck.stop - deck.shift) / deck.step + 1e-6))
    if n_end <= 0:
        return None
    tu = np.arange(-n_pre, n_end + 1) * deck.step
    vu = np.interp(tu, t, v)
    base = float(v[0])  # the operating point, before any edge
    if settings.rx_bw > 0 and pr.side == "OUT":
        vu = rx_filtered(vu, base, deck.step, settings.rx_bw / pr.ui)
    return SbrCurve(model=deck.model, net=pr.net, loc=pr.loc, side=pr.side, role=pr.role,
                    time=tu, volt=vu, base=base, ui=pr.ui, sign=pr.sign, source="spice")


def read_deck_status(deck: SbrDeck, settings: SbrSettings, since: float = 0.0,
                     cache: Optional[dict] = None) -> DeckStatus:
    """What the simulator left next to ``deck`` so far (as :func:`tdr.read_deck_status`);
    every probe's waveform, quiet ones included (:func:`loud` drops those)."""
    raw: Dict[str, Tuple[np.ndarray, np.ndarray]] = {}
    files = []
    scans, seen, sig, done, failed = scan_folder(os.path.dirname(deck.path), since, cache)
    for path, scan in scans:
        hit = False
        for probe in deck.probes:
            if probe in scan.cols and probe not in raw:
                raw[probe] = scan.cols[probe]
                hit = True
        if hit:
            files.append(path)
    complete = len(raw) == len(deck.probes) and all(
        len(t) and t[-1] >= deck.stop - 2 * deck.step - 1e-15 for t, _ in raw.values())
    curves = [spice_curve(deck, p, *raw[p], settings) for p in deck.probes if p in raw]
    return DeckStatus([c for c in curves if c is not None], files, done or complete, seen, sig,
                      failed, complete)


def loud(curves: Sequence[SbrCurve], settings: SbrSettings) -> List[SbrCurve]:
    """Without the quiet ports whose swing stays under ``min_mv`` (driven nets stay)."""
    min_v = settings.min_mv * 1e-3
    if min_v <= 0:
        return list(curves)
    return [c for c in curves if c.sign or float(np.max(np.abs(c.volt - c.base))) >= min_v]


def load_deck_dir(work_dir: str) -> List[str]:
    """Every sbr.sp under ``work_dir`` (to read the results of an earlier run)."""
    out = []
    for root, _dirs, names in os.walk(work_dir):
        if DECK_NAME in names:
            out.append(os.path.join(root, DECK_NAME))
    return sorted(out)


def deck_from_file(path: str) -> Optional[SbrDeck]:
    """Rebuild an :class:`SbrDeck` from the comments of a written deck."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    m = re.search(r"^\* chanxt SBR: (.*), scenario .*, \d+ driven net", text, re.M)
    sh = re.search(r"^\* time shift: .* is at (\S+) s; shown from (\S+) s before", text, re.M)
    tr = re.search(r"^\.tran\s+(\S+)\s+(\S+)", text, re.M | re.I)
    if not (m and sh and tr):
        return None
    probes = {}
    for name, rest in re.findall(r"^\* probe (\w+): (.*)$", text, re.M):
        f = rest.split(" | ")
        if len(f) != 6:
            continue
        try:
            probes[name.lower()] = SbrProbe(f[0], f[1], f[2], f[3], int(f[4]), float(f[5]))
        except ValueError:
            continue
    b = re.search(r"^\* bits: (.*) \(every other net quiet\)$", text, re.M)
    try:
        return SbrDeck(path, m.group(1), probes, float(sh.group(1)), float(tr.group(2)),
                       float(tr.group(1)), float(sh.group(2)), b.group(1) if b else "", text)
    except ValueError:
        return None


def read_dir(work_dir: str, settings: SbrSettings, log=print) -> List[SbrCurve]:
    """The waveforms of every deck under ``work_dir`` (an earlier run's)."""
    out: List[SbrCurve] = []
    for path in load_deck_dir(work_dir):
        deck = deck_from_file(path)
        if deck is None:
            continue
        st = read_deck_status(deck, settings)
        out.extend(st.curves)
        log(f"{path}: {len(st.curves)} of {len(deck.probes)} waveform(s) ({deck.bits})"
            + ("" if st.done else " - no finish line yet"))
    return out


# ----------------------------------------------------------------------
# output
# ----------------------------------------------------------------------

SUMMARY_HEAD = ["model", "net", "loc", "side", "role", "base_mV", "peak_mV", "t_peak_ps",
                "max_mV", "min_mV", "h0_mV", "t0_ps"] + [
    f"h{k:+d}_mV" for k in CURSORS] + ["isi_mV", "engine"]


def summary_rows(curves: Sequence[SbrCurve]) -> List[list]:
    """One row per waveform (:data:`SUMMARY_HEAD`); the cursors are a driven net's at
    its receiver (thru), NaN elsewhere."""
    nan = float("nan")
    rows = []
    for c in curves:
        pk, tpk = c.peak()
        thru = c.role == "thru"
        h0, t0 = c.main_cursor() if thru else (nan, nan)
        cur = c.cursors() if thru else {k: nan for k in CURSORS}
        rows.append([c.model, c.net, c.loc, c.side, c.role, c.base * 1e3, pk * 1e3, tpk * 1e12,
                     float(c.volt.max()) * 1e3, float(c.volt.min()) * 1e3, h0 * 1e3, t0 * 1e12]
                    + [cur[k] * 1e3 for k in CURSORS] + [c.isi() * 1e3 if thru else nan,
                                                         c.source])
    return rows


def _cell(v) -> str:
    if isinstance(v, float):
        return "" if math.isnan(v) else f"{v:.6g}"
    return str(v)


def write_summary_csv(curves: Sequence[SbrCurve], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(SUMMARY_HEAD)
        for row in summary_rows(curves):
            w.writerow([_cell(v) for v in row])


def _common_time(curves: Sequence[SbrCurve]) -> np.ndarray:
    """One time axis for every waveform: the finest step, from the earliest start to
    the latest end (the waveforms' own points when they share a step)."""
    dt = min(float(c.time[1] - c.time[0]) for c in curves if len(c.time) > 1)
    a = min(int(round(float(c.time[0]) / dt)) for c in curves)
    b = max(int(round(float(c.time[-1]) / dt)) for c in curves)
    return np.arange(a, b + 1) * dt


BREAKDOWN_HEAD = ["model", "net", "loc", "side", "role", "part", "driver", "bit", "base_mV",
                  "peak_mV", "t_peak_ps", "at_t_ref_mV", "t_ref_ps"]


def _split_first_out(curves: Sequence[SbrCurve]) -> List[SbrCurve]:
    """The broken-down waveforms, receivers (OUT) before driver pins (IN)."""
    return sorted((c for c in curves if c.parts), key=lambda c: c.side != "OUT")


def breakdown_rows(curves: Sequence[SbrCurve]) -> List[list]:
    """For every waveform with parts (:data:`BREAKDOWN_HEAD`): the waveform itself
    ("total"), its own net's part ("own"), every aggressor's ("aggressor", largest
    first) and their sum ("aggressors", for a driven net), each read at the waveform's main cursor
    (thru) or largest swing (``t_ref``); every value from that part's own base, so
    total = own + aggressors."""
    rows = []
    for c in _split_first_out(curves):
        t_ref = c.t_ref()
        head = [c.model, c.net, c.loc, c.side, c.role]

        def row(kind, driver, bit, volt, base):
            dev = volt - base
            i = int(np.argmax(np.abs(dev)))
            return head + [kind, driver, bit, base * 1e3, float(dev[i]) * 1e3,
                           float(c.time[i]) * 1e12,
                           float(np.interp(t_ref, c.time, volt) - base) * 1e3, t_ref * 1e12]

        rows.append(row("total", "", "", c.volt, c.base))
        aggr = [p for p in c.parts if not p.own]
        for p in c.parts:
            rows.append(row("own" if p.own else "aggressor", p.net, p.bit, p.volt, p.base))
        if aggr and len(aggr) < len(c.parts):  # a quiet net's total is its aggressors' already
            rows.append(row("aggressors", f"{len(aggr)} net(s)", "",
                            np.sum([p.volt for p in aggr], axis=0), sum(p.base for p in aggr)))
    return rows


def write_breakdown_csv(curves: Sequence[SbrCurve], path: str) -> None:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(BREAKDOWN_HEAD)
        for row in breakdown_rows(curves):
            w.writerow([_cell(v) for v in row])


def _part_label(c: SbrCurve, p: Optional[SbrPart]) -> str:
    if p is None:
        return f"{c.port} ← aggressors (sum)"
    return f"{c.port} ← {p.net} ({'own, ' if p.own else ''}{p.bit})"


def write_csv(curves: Sequence[SbrCurve], path: str) -> None:
    """Wide: ``time_ps`` and one column of mV per waveform, on one time axis (blank
    where a waveform has no value); then the parts of the broken-down waveforms
    (``DQ10@DRAM ← DQ9 (101)``, and the aggressors' sum)."""
    tags = {c.tag for c in curves}
    curves = [c for c in curves if len(c.time) > 1]
    pre = (lambda c: f"{c.tag}|") if len(tags) > 1 else (lambda c: "")
    named = [(pre(c) + c.label, c, c.volt) for c in curves]
    for c in curves:
        aggr = [p for p in c.parts if not p.own]
        named += [(pre(c) + _part_label(c, p), c, p.volt) for p in c.parts]
        if aggr:
            named.append((pre(c) + _part_label(c, None), c, np.sum([p.volt for p in aggr], axis=0)))
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["time_ps"] + [name for name, _, _ in named])
        if not curves:
            return
        t = _common_time(curves)
        cols = []
        for _, c, volt in named:
            y = np.interp(t, c.time, volt) * 1e3
            inside = (t >= c.time[0] - 1e-18) & (t <= c.time[-1] + 1e-18)
            cols.append([f"{v:.6g}" if ok else "" for v, ok in zip(y, inside)])
        for i, ti in enumerate(t):
            w.writerow([f"{ti * 1e12:.4f}"] + [col[i] for col in cols])


def write_html(curves: Sequence[SbrCurve], path: str, settings: Optional[SbrSettings] = None,
               title: str = "Single bit response", project=None, max_points: int = 4000,
               top_xt: int = 8, max_split_panes: int = 6) -> None:
    """The plot-builder page (as the S-parameter report): the driven nets' waveforms,
    the broken-down ones with their own part and their largest aggressors' (with the
    aggressors' sum), and the largest crosstalk to start; every other port and part a
    click away (Role "breakdown")."""
    from .connect import net_groups
    from .export import plot_page_data, render_html, series_id

    if not curves:
        raise ValueError("no waveforms")
    st = settings or SbrSettings()
    ui_x = min(c.ui for c in curves if c.sign) if any(c.sign for c in curves) else curves[0].ui
    xu = st.x_unit if st.x_unit in X_UNITS else "ns"
    scale = 1.0 / ui_x if xu == "ui" else 1e9
    groups = net_groups(sorted({c.net for c in curves}))
    models: List[str] = []
    keys: List[dict] = []
    kidx: Dict[str, int] = {}
    xs: List[np.ndarray] = []
    x_at: Dict[Tuple[int, int], int] = {}
    series = []
    one_model = len({c.tag for c in curves}) == 1
    for c in curves:
        if c.tag not in models:
            models.append(c.tag)
        if c.port not in kidx:
            kidx[c.port] = len(keys)
            grp, chan = groups.get(c.net, ("", ""))
            mark = c.main_cursor()[1] * scale if (c.role == "thru" and one_model) else 0
            keys.append({"id": c.port, "l": c.label, "s": f"{c.net} {c.loc} {c.side} {c.role}",
                         "g": [c.role, c.loc, grp, chan], "n": mark})
        step = max(1, int(math.ceil(len(c.time) / max_points)))
        xk = (len(c.time), step, float(c.time[0]), float(c.time[-1]))
        if xk not in x_at:
            x_at[xk] = len(xs)
            xs.append(c.time[::step] * scale)
        series.append((kidx[c.port], models.index(c.tag), x_at[xk], c.volt[::step] * 1e3))
        aggr = [p for p in c.parts if not p.own]
        extra = [(p, p.volt) for p in c.parts]
        if aggr:
            extra.append((None, np.sum([p.volt for p in aggr], axis=0)))
        for p, volt in extra:
            pid = f"{c.port}<-{p.net if p is not None else '*'}"
            if pid not in kidx:
                kidx[pid] = len(keys)
                grp, chan = groups.get(c.net, ("", ""))
                mark = c.main_cursor()[1] * scale if (c.role == "thru" and one_model) else 0
                keys.append({"id": pid, "l": _part_label(c, p),
                             "s": f"{c.net} {c.loc} breakdown " + (f"{p.net} {p.bit}" if p else "aggressors"),
                             "g": ["breakdown", c.loc, grp, chan], "n": mark})
            series.append((kidx[pid], models.index(c.tag), x_at[xk], volt[::step] * 1e3))
    top = max(float(np.max(np.abs(s[3]))) for s in series) or 1.0
    yq = min(10000.0, 32000.0 / top)

    def ids(sel) -> List[str]:
        return [series_id(c.tag, c.port) for c in curves if sel(c)]

    def largest(side: str) -> List[str]:
        best: Dict[str, float] = {}
        for c in curves:
            if not c.sign and c.side == side:
                best[c.port] = max(best.get(c.port, 0.0), abs(c.peak()[0]))
        keep = set(sorted(best, key=best.get, reverse=True)[:top_xt])
        return ids(lambda c: not c.sign and c.side == side and c.port in keep)

    split_panes = []
    for c in _split_first_out(curves):
        if any(p["port"] == c.port for p in split_panes):
            continue
        if len(split_panes) >= max_split_panes:
            break
        items = []
        for d in curves:
            if d.port != c.port or not d.parts:
                continue
            own = [p for p in d.parts if p.own]
            aggr = [p for p in d.parts if not p.own]
            items.append(series_id(d.tag, d.port))
            items += [series_id(d.tag, f"{d.port}<-{p.net}") for p in own + aggr[:top_xt]]
            if aggr:
                items.append(series_id(d.tag, f"{d.port}<-*"))
        split_panes.append({"port": c.port, "items": items,
                            "title": f"{c.label} = own + aggressors (largest {top_xt})"})
    panes = [{"title": "Driven nets at their receivers (thru)", "items": ids(lambda c: c.role == "thru")},
             {"title": "Inputs: the driven nets' sources (before Ron)",
              "items": ids(lambda c: c.role == "input")}]
    panes += [{"title": p["title"], "items": p["items"]} for p in split_panes]
    panes += [{"title": "Driven nets at their driver pins", "items": ids(lambda c: c.role == "driver")},
             {"title": f"Crosstalk at the receivers (OUT, largest {top_xt})", "items": largest("OUT")},
             {"title": f"Crosstalk at the driver pins (IN, largest {top_xt})", "items": largest("IN")}]
    panes = [p for p in panes if p["items"]] or [{"title": "Plot 1", "items": []}]
    data = plot_page_data(
        title, xlabel="Time (UI)" if xu == "ui" else "Time (ns)", ylabel="Voltage (mV)",
        facets=["Role", "Side", "Net group", "Channel"],
        models=[{"alias": m, "path": ""} for m in models], xs=xs, keys=keys, series=series,
        panes=panes, meta=st.describe(project) if settings is not None else "",
        marker_label="Main cursor" if one_model else "", yq=yq)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(render_html(data))
