"""Single bit response (SBR) under the VTF terminations.

The nets you pick each send one bit - ``010`` (a 1 among 0s) or ``101`` (a 0 among
1s) - while every other net stays quiet, and the waveform is read at every signal
port of the scenario:

* ``thru``    a driven net's own receiver (OUT): its pulse response;
* ``driver``  a driven net's own driver pin (IN);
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
"""

from __future__ import annotations

import csv
import math
from dataclasses import asdict, dataclass, field, fields
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .analysis import Analysis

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
    window_ui: float = 0.0  # shown after the edge, UI of the fastest driven net; 0: auto
    x_unit: str = "ns"  # the HTML's time axis: "ns" or "ui" (fastest driven net)
    min_mv: float = 0.0  # quiet ports whose largest swing is under this are left out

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
                if f.name == "models":
                    v = [str(x) for x in v]
                elif f.name == "bits":
                    v = {str(k): str(b) for k, b in dict(v).items() if str(b) in PATTERNS}
                elif isinstance(getattr(st, f.name), bool):
                    v = bool(v)
                elif isinstance(getattr(st, f.name), float):
                    v = float(v)
                else:
                    v = str(v)
            except (TypeError, ValueError):
                continue
            setattr(st, f.name, v)
        if st.x_unit not in X_UNITS:
            st.x_unit = "ns"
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
        return (f"{self.scenario}: {pats} (others quiet); {rate}; edges 0-100 % "
                f"{self.rise_ui:g} UI linear; source {self.swing:g} V behind each driver's Ron, "
                f"receivers on ODT (VTF); {rx}; t = 0 at the 50 % point of the bit's "
                "rising edge at the source")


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

    @property
    def port(self) -> str:
        return f"{self.net}@{self.loc}"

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


def run(analysis: Analysis, settings: SbrSettings, models: Optional[Sequence[str]] = None,
        log=print) -> List[SbrCurve]:
    """The waveforms of every shown port of every model."""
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
    ui_min, ui_max = min(ui_of.values()), max(ui_of.values())
    aliases = [a for a in (models or settings.models or list(analysis.models))
               if a in analysis.models]
    if not aliases:
        raise ValueError("none of the models is analysed")
    fmax = max(float(analysis.models[a].freq[-1]) for a in aliases)
    os = max(OS_MIN, int(math.ceil(2.0 * fmax * ui_min)))
    os += os % 2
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
                                 n_pre, log))
    if not ran:
        raise ValueError(f"none of {', '.join(bits)} has an IN port in {scen.name} "
                         f"({', '.join(aliases)})")
    return out


def _model_curves(analysis, alias, md, scen_name, settings, proj, nets, bits, ui_of, ui_max, v,
                  ports, os, dt, n_pre, log) -> List[SbrCurve]:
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
    t = (np.arange(-n_pre, n_keep) * dt)
    out: List[SbrCurve] = []
    min_v = settings.min_mv * 1e-3
    dropped = 0
    for a in range(0, len(rows), 32):
        ks = rows[a:a + 32]
        y = wave(ks, n_keep)
        for c, k in enumerate(ks):
            net, loc = ports[k]
            side, role = sides[(net, loc)]
            driven = net in bits
            if not driven and min_v > 0 and float(np.max(np.abs(y[:, c] - base[k]))) < min_v:
                dropped += 1
                continue
            out.append(SbrCurve(model=alias, net=net, loc=loc, side=side, role=role, time=t,
                                volt=y[:, c].copy(), base=float(base[k]),
                                ui=1e-9 / settings.rate_of(proj, net),
                                sign=(1 if bits[net] == "010" else -1) if driven else 0))
    log(f"{alias}: {len(out)} waveform(s), {t[-1] * 1e9:.3g} ns after the edge"
        + (f"; {dropped} quiet port(s) under {settings.min_mv:g} mV left out" if dropped else ""))
    return out


# ----------------------------------------------------------------------
# output
# ----------------------------------------------------------------------

SUMMARY_HEAD = ["model", "net", "loc", "side", "role", "base_mV", "peak_mV", "t_peak_ps",
                "max_mV", "min_mV", "h0_mV", "t0_ps"] + [
    f"h{k:+d}_mV" for k in CURSORS] + ["isi_mV"]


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
                    + [cur[k] * 1e3 for k in CURSORS] + [c.isi() * 1e3 if thru else nan])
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


def write_csv(curves: Sequence[SbrCurve], path: str) -> None:
    """Wide: ``time_ps`` and one column of mV per waveform (a shorter one ends blank)."""
    models = {c.model for c in curves}
    longest = max(curves, key=lambda c: len(c.time)) if curves else None
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["time_ps"] + [(f"{c.model}|" if len(models) > 1 else "") + c.label
                                  for c in curves])
        if longest is None:
            return
        for i, t in enumerate(longest.time):
            w.writerow([f"{t * 1e12:.4f}"] + [f"{c.volt[i] * 1e3:.6g}" if i < len(c.volt) else ""
                                              for c in curves])


def write_html(curves: Sequence[SbrCurve], path: str, settings: Optional[SbrSettings] = None,
               title: str = "Single bit response", project=None, max_points: int = 4000,
               top_xt: int = 8) -> None:
    """The plot-builder page (as the S-parameter report): the driven nets' waveforms
    and the largest crosstalk to start, every other port a click away."""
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
    one_model = len({c.model for c in curves}) == 1
    for c in curves:
        if c.model not in models:
            models.append(c.model)
        if c.port not in kidx:
            kidx[c.port] = len(keys)
            grp, chan = groups.get(c.net, ("", ""))
            mark = c.main_cursor()[1] * scale if (c.role == "thru" and one_model) else 0
            keys.append({"id": c.port, "l": c.label, "s": f"{c.net} {c.loc} {c.side} {c.role}",
                         "g": [c.role, c.loc, grp, chan], "n": mark})
        step = max(1, int(math.ceil(len(c.time) / max_points)))
        xk = (len(c.time), step)
        if xk not in x_at:
            x_at[xk] = len(xs)
            xs.append(c.time[::step] * scale)
        series.append((kidx[c.port], models.index(c.model), x_at[xk], c.volt[::step] * 1e3))
    top = max(float(np.max(np.abs(s[3]))) for s in series) or 1.0
    yq = min(10000.0, 32000.0 / top)

    def ids(sel) -> List[str]:
        return [series_id(c.model, c.port) for c in curves if sel(c)]

    def largest(side: str) -> List[str]:
        best: Dict[str, float] = {}
        for c in curves:
            if not c.sign and c.side == side:
                best[c.port] = max(best.get(c.port, 0.0), abs(c.peak()[0]))
        keep = set(sorted(best, key=best.get, reverse=True)[:top_xt])
        return ids(lambda c: not c.sign and c.side == side and c.port in keep)

    panes = [{"title": "Driven nets at their receivers (thru)", "items": ids(lambda c: c.role == "thru")},
             {"title": "Driven nets at their driver pins", "items": ids(lambda c: c.role == "driver")},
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
