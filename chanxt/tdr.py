"""TDR: a step into one port at a time, the reflected voltage turned into impedance.

Only one port is ever driven in a run.  Driving several at once would add the
crosstalk of every other step into each port's reflection, so:

* the built-in engine solves each port separately (all other ports loaded);
* the SPICE deck gives each driven port its **own copy** of the channel (one
  S element per driven port, sharing one ``.model``), so the steps never meet.

Every port that is not driven is loaded: termination ports with their load
(tab 3), the other signal ports with Z0 (or left open, if chosen).

The source is a 1 V step behind ``Z0`` (``R_src = Z0``), so the port sees
``v = 0.5 (1 + rho)`` and ``Z = Z0 (1 + rho) / (1 - rho)``.

Built-in engine: the port's reflection ``S'(f)`` (with every other port
loaded) is put on a uniform grid from DC, multiplied by a Gaussian edge of the
chosen 10-90 % rise time, and its inverse FFT summed into a step response.
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import asdict, dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

import numpy as np

from .project import ROLE_TERM, Project, TermRule
from .terminate import load_gamma, reduce_complex
from .touchstone import Network, write_touchstone

ENGINES = ("builtin", "spice")
ENGINE_LABELS = {"builtin": "Built-in (FFT, no simulator)", "spice": "SPICE (PrimeSim)"}
OTHERS = ("z0", "open")
DEFAULT_COMMAND = "primesim_sub -spice -cpu {cpu} -i {deck}"
DEFAULT_OPTIONS = ".option probe post=1"
#: files a run may print its .print table into
OUTPUT_EXT = (".lis", ".print", ".out", ".log", ".csv", ".txt")
#: PrimeSim writes .print results to <deck>.pt0, .pt1 ... (HSPICE: inside the .lis)
_PRINT_FILE = re.compile(r"\.(pt|print)\d+$", re.I)


def is_output(name: str) -> bool:
    """A file a run may print its .print table into (binary waveforms such as .tr0 are not)."""
    low = name.lower()
    return low.endswith(OUTPUT_EXT) or bool(_PRINT_FILE.search(low))


def is_plain_table(name: str) -> bool:
    """Read as a header row + numeric rows (no HSPICE x / y markers)."""
    low = name.lower()
    return low.endswith((".csv", ".txt")) or bool(_PRINT_FILE.search(low))
#: where the GUI keeps the launcher's console output (never read as a result)
LAUNCHER_LOG = "chanxt_launcher.log"


@dataclass
class TdrSettings:
    rise_ps: float = 30.0  # 10-90 % rise time of the step
    stop_ns: float = 3.0  # how long to look
    step_ps: float = 1.0  # SPICE .tran step
    z0: float = 0.0  # source / reference impedance; 0 = the model's own
    others: str = "z0"  # other signal ports: "z0" or "open"
    engine: str = "builtin"
    ports: List[str] = field(default_factory=list)  # driven ports
    models: List[str] = field(default_factory=list)  # empty = every analysed model
    work_dir: str = ""
    command: str = DEFAULT_COMMAND
    cpu: int = 4
    ports_per_deck: int = 0  # 0 = every driven port in one deck
    options: str = DEFAULT_OPTIONS
    timeout_min: float = 0.0  # 0 = wait as long as it takes
    lead_ps: float = 100.0  # ideal Z0 line (one-way delay) between the source and the port; 0 = none

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "TdrSettings":
        known = {k: v for k, v in (d or {}).items() if k in cls.__dataclass_fields__}
        return cls(**known)


@dataclass
class TdrCurve:
    model: str
    port: str
    time: np.ndarray  # s, 0 = the step's 50 % point at the port (the lead-in line is at t < 0)
    volt: np.ndarray  # V at the port (1 V source behind Z0: 0.5 V = matched)
    z0: float
    source: str = "builtin"

    @property
    def rho(self) -> np.ndarray:
        return 2.0 * self.volt - 1.0

    @property
    def ohm(self) -> np.ndarray:
        r = np.clip(self.rho, -0.999, 0.999)
        return self.z0 * (1 + r) / (1 - r)

    def summary(self, t_from: float = 0.0) -> Tuple[float, float, float]:
        """(min, max, final) impedance after ``t_from`` seconds."""
        z = self.ohm[self.time >= t_from]
        if len(z) == 0:
            return float("nan"), float("nan"), float("nan")
        return float(z.min()), float(z.max()), float(z[-1])


# ----------------------------------------------------------------------
# which ports get what
# ----------------------------------------------------------------------


def model_z0(net: Network, settings: TdrSettings) -> float:
    if settings.z0 > 0:
        return float(settings.z0)
    z = net.uniform_z0()
    return float(z) if z else 50.0


def port_loads(project: Project, net: Network, driven: str, settings: TdrSettings,
               model: str = "") -> Dict[int, TermRule]:
    """Load of every port but ``driven`` (by index); Z0 loads are listed too."""
    out = {}
    for i, name in enumerate(net.port_names):
        if name == driven:
            continue
        if project.role_of_port(name, model) == ROLE_TERM:
            out[i] = project.load_of_port(name, model)
        else:
            out[i] = TermRule(type="open" if settings.others == "open" else "z0")
    return out


def driven_ports(project: Project, net: Network, settings: TdrSettings) -> List[str]:
    want = set(settings.ports)
    return [p for p in net.port_names if p in want]


# ----------------------------------------------------------------------
# built-in engine
# ----------------------------------------------------------------------


def reflection(project: Project, net: Network, port: str, settings: TdrSettings,
               z0: float, model: str = "") -> np.ndarray:
    """S'(f) of ``port`` with every other port loaded, referenced to ``z0``."""
    from .connect import renormalize

    if not np.allclose(net.z0, z0):
        net = renormalize(net, z0)
    k = net.port_names.index(port)
    loads = port_loads(project, net, port, settings, model)
    loaded, gammas = [], []
    for i, rule in loads.items():
        g = load_gamma(rule, net.freq, z0)
        if np.any(g != 0):
            loaded.append(i)
            gammas.append(g)
    g = np.stack(gammas, axis=1) if gammas else np.zeros((len(net.freq), 0))
    return reduce_complex(net.s, [k], loaded, g)[:, 0, 0]


def step_response(freq: np.ndarray, s11: np.ndarray, rise_s: float, stop_s: float,
                  lead_s: float = 0.0) -> Tuple[np.ndarray, np.ndarray]:
    """Reflected step ``rho(t)`` for a Gaussian edge of 10-90 % ``rise_s``.

    Returns ``(t, rho)`` with ``t = 0`` at the edge's 50 % point at the port.
    With ``lead_s`` > 0 the step comes through an ideal matched line of that
    one-way delay and is seen at the line's input, as a real TDR does:
    ``rho = -1`` before the incident edge (at ``t = -2 lead_s``), 0 along the
    line, then the port's reflection from ``t = 0``.
    """
    if lead_s > 0:
        t, rho = step_response(freq, s11, rise_s, stop_s + 2.0 * lead_s)
        t_inc, inc = step_response(freq, np.ones_like(s11), rise_s, stop_s + 2.0 * lead_s)
        # inc is the step edge itself (|S| = 1, no delay): 0 -> 1 around t = 0
        t_out = t - 2.0 * lead_s
        keep = t_out >= -2.0 * lead_s - 2.0 * rise_s
        v = np.interp(t, t_inc, inc) - 1.0 + np.interp(t - 2.0 * lead_s, t, rho, left=0.0)
        return t_out[keep], v[keep]
    freq = np.asarray(freq, dtype=float)
    fmax = float(freq[-1])
    # time window: at least 4x the view, so the wrap-around stays out of it
    df = 1.0 / (4.0 * stop_s)
    n_half = int(math.ceil(fmax / df)) + 1
    fu = np.arange(n_half) * df
    # DC: |S| of the first point, phase snapped to 0 or pi (a real number)
    mag = np.abs(s11)
    ph = np.unwrap(np.angle(s11))
    ph_dc = round(ph[0] / math.pi) * math.pi
    f_ext = np.concatenate(([0.0], freq)) if freq[0] > 0 else freq
    m_ext = np.concatenate(([mag[0]], mag)) if freq[0] > 0 else mag
    p_ext = np.concatenate(([ph_dc], ph)) if freq[0] > 0 else ph
    hu = np.interp(fu, f_ext, m_ext) * np.exp(1j * np.interp(fu, f_ext, p_ext))
    sigma = rise_s / 2.563  # 10-90 % of a Gaussian edge
    t0 = 4.0 * sigma + 2.0 * rise_s  # delay so the edge starts inside the window
    hu = hu * np.exp(-0.5 * (2 * np.pi * fu * sigma) ** 2) * np.exp(-2j * np.pi * fu * t0)
    # zero-pad above fmax (the Gaussian edge has nothing there) for ~rise/10 time steps
    n_pad = max(n_half, int(math.ceil(10.0 / (2.0 * rise_s * df))) + 1)
    if n_pad > n_half:
        hu = np.concatenate((hu, np.zeros(n_pad - n_half, dtype=complex)))
    n = 2 * (len(hu) - 1)
    h = np.fft.irfft(hu, n)
    step = np.cumsum(h)
    dt = 1.0 / (n * df)
    t = np.arange(n) * dt - t0
    keep = (t >= -2.0 * rise_s) & (t <= stop_s)
    return t[keep], step[keep]


def run_builtin(project: Project, networks: Dict[str, Network], settings: TdrSettings,
                models: Sequence[str], log=print) -> List[TdrCurve]:
    out = []
    for alias in models:
        net = networks.get(alias)
        if net is None:
            continue
        z0 = model_z0(net, settings)
        ports = driven_ports(project, net, settings)
        log(f"{alias}: TDR of {len(ports)} port(s), Z0 {z0:g} Ω")
        for port in ports:
            s11 = reflection(project, net, port, settings, z0, alias)
            t, rho = step_response(net.freq, s11, settings.rise_ps * 1e-12, settings.stop_ns * 1e-9,
                                   settings.lead_ps * 1e-12)
            out.append(TdrCurve(alias, port, t, 0.5 * (1.0 + rho), z0, "builtin"))
    return out


# ----------------------------------------------------------------------
# SPICE deck
# ----------------------------------------------------------------------


def _q(path: str) -> str:
    return "'" + path.replace("'", "") + "'"


def _load_lines(name: str, node: str, rule: TermRule, z0: float) -> List[str]:
    t = rule.type
    if t == "z0":
        return [f"R{name} {node} 0 {z0:g}"]
    if t == "open":
        return [f"R{name} {node} 0 1e12"]
    if t == "r":
        return [f"R{name} {node} 0 {rule.r:g}"]
    if t == "l":
        return [f"L{name} {node} 0 {rule.l:g}"]
    if t == "c":
        return [f"C{name} {node} 0 {rule.c:g}"]
    if t == "rc_series":
        return [f"R{name} {node} {node}_m {rule.r:g}", f"C{name} {node}_m 0 {rule.c:g}"]
    if t == "rc_parallel":
        return [f"R{name} {node} 0 {rule.r:g}", f"C{name} {node} 0 {rule.c:g}"]
    raise ValueError(f"{t!r} is not a load")  # "short" never gets here


def _wrap(head: str, nodes: Sequence[str], tail: str, width: int = 100) -> List[str]:
    lines, cur = [], head
    for tok in list(nodes) + [tail]:
        if len(cur) + 1 + len(tok) > width:
            lines.append(cur)
            cur = "+"
        cur += " " + tok
    lines.append(cur)
    return lines


@dataclass
class Deck:
    path: str
    model: str
    probes: Dict[str, str]  # probe name (lower case) -> driven port
    z0: float
    text: str = ""
    shift: float = -1.0  # simulator time of t = 0 (the edge's 50 % at the port); < 0 = from settings
    stop: float = -1.0  # .tran stop time; < 0 = from settings


def write_deck(project: Project, alias: str, net: Network, snp_path: str, ports: Sequence[str],
               settings: TdrSettings, deck_path: str) -> Deck:
    """One deck: a separate copy of the channel for each driven port."""
    z0 = model_z0(net, settings)
    rise = settings.rise_ps * 1e-12
    ramp = rise / 0.8  # 0-100 % of a linear ramp with that 10-90 % time
    delay = 2.0 * rise
    lead = max(settings.lead_ps, 0.0) * 1e-12
    stop = run_end(settings)
    shift = edge_time(settings)
    n = net.nports
    lines = [
        f"* chanxt TDR: {alias}, {len(ports)} driven port(s), one channel copy per port",
        "* only one step per copy - steps on several ports of one copy would mix their crosstalk in",
        f"* source 1 V behind {z0:g} ohm; v(port) = 0.5 (1 + rho);  Z = Z0 (1 + rho) / (1 - rho)",
        f"* rise 10-90 % {settings.rise_ps:g} ps (linear ramp 0-100 % {ramp * 1e12:.4g} ps)",
    ]
    if lead > 0:
        lines.append(f"* lead-in: ideal {z0:g} ohm line, {settings.lead_ps:g} ps one way, between "
                     f"the source and the port; v(tdr) is read at its input (flat Z0 before the port)")
    lines += [x for x in settings.options.splitlines() if x.strip()]
    lines.append(f".model chan S tstonefile={_q(os.path.abspath(snp_path))}")
    probes: Dict[str, str] = {}
    for k, port in enumerate(ports, 1):
        d = net.port_names.index(port)
        loads = port_loads(project, net, port, settings, alias)
        nodes = []
        for i in range(n):
            if i != d and loads[i].type == "short":
                nodes.append("0")
            else:
                nodes.append(f"c{k}_{i + 1}")
        lines.append("")
        lines.append(f"* copy {k}: step on {port} (port {d + 1})")
        lines += _wrap(f"S{k}", nodes, "mname=chan")
        drive = nodes[d]
        lines.append(f"V{k} src{k} 0 PWL(0 0 {delay:.6g} 0 {delay + ramp:.6g} 1)")
        if lead > 0:
            probe_node = f"in{k}"
            lines.append(f"Rsrc{k} src{k} {probe_node} {z0:g}")
            lines.append(f"Tlead{k} {probe_node} 0 {drive} 0 Z0={z0:g} TD={lead:.6g}")
        else:
            probe_node = drive
            lines.append(f"Rsrc{k} src{k} {drive} {z0:g}")
        for i in range(n):
            if i == d or loads[i].type == "short":
                continue
            lines += _load_lines(f"t{k}_{i + 1}", nodes[i], loads[i], z0)
        probes[f"tdr{k}"] = port
        lines.append(f"Etdr{k} tdr{k} 0 {probe_node} 0 1")
    lines.append("")
    lines.append(f".tran {settings.step_ps * 1e-12:.6g} {stop:.6g}")
    lines += _wrap(".print tran", [f"v(tdr{k})" for k in range(1, len(ports) + 1)], "")
    lines[-1] = lines[-1].rstrip()
    lines.append(f"* time shift: the edge's 50 % point at the port is at {shift:.9g} s")
    lines.append(".end")
    text = "\n".join(lines) + "\n"
    os.makedirs(os.path.dirname(os.path.abspath(deck_path)), exist_ok=True)
    with open(deck_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    return Deck(deck_path, alias, probes, z0, text, shift, stop)


def run_end(settings: TdrSettings) -> float:
    """The deck's .tran stop time (as written by :func:`write_deck`)."""
    rise = settings.rise_ps * 1e-12
    lead = max(settings.lead_ps, 0.0) * 1e-12
    return settings.stop_ns * 1e-9 + 2.0 * rise + rise / 0.8 + 2.0 * lead


def edge_time(settings: TdrSettings) -> float:
    """Where the deck's step, back from the port, crosses 50 % (subtracted from SPICE time)."""
    rise = settings.rise_ps * 1e-12
    lead = max(settings.lead_ps, 0.0) * 1e-12
    return 2.0 * rise + rise / 0.8 / 2.0 + 2.0 * lead


def write_decks(project: Project, networks: Dict[str, Network], settings: TdrSettings,
                models: Sequence[str], log=print) -> List[Deck]:
    """Decks under ``work_dir/<model>/``; a connected model is written as .sNp first."""
    if not settings.work_dir:
        raise ValueError("choose a working directory for the SPICE run")
    decks = []
    for alias in models:
        net = networks.get(alias)
        spec = next((m for m in project.models if m.alias == alias), None)
        if net is None or spec is None:
            continue
        ports = driven_ports(project, net, settings)
        if not ports:
            continue
        safe = re.sub(r"[^A-Za-z0-9_.-]", "_", alias)
        folder = os.path.join(settings.work_dir, safe)
        os.makedirs(folder, exist_ok=True)
        snp = spec.path if (spec.path and os.path.exists(spec.path)) else ""
        if not snp:
            snp = os.path.join(folder, f"{safe}.s{net.nports}p")
            write_touchstone(net, snp)
            log(f"{alias}: written as {snp} for the S element")
        per = settings.ports_per_deck if settings.ports_per_deck > 0 else len(ports)
        groups = [ports[i:i + per] for i in range(0, len(ports), per)]
        for g, grp in enumerate(groups, 1):
            sub = os.path.join(folder, f"tdr_{g:02d}") if len(groups) > 1 else os.path.join(folder, "tdr")
            deck = write_deck(project, alias, net, snp, grp, settings, os.path.join(sub, "tdr.sp"))
            decks.append(deck)
            log(f"{alias}: deck {deck.path} ({len(grp)} port(s))")
    return decks


# ----------------------------------------------------------------------
# reading what the simulator printed
# ----------------------------------------------------------------------

_SUFFIX = {"t": 1e12, "g": 1e9, "x": 1e6, "meg": 1e6, "k": 1e3, "": 1.0, "m": 1e-3,
           "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15, "a": 1e-18}
_NUM = re.compile(r"^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(meg|[tgxkmunpfa]?)$", re.I)


def spice_number(tok: str) -> Optional[float]:
    m = _NUM.match(tok.strip())
    if not m:
        return None
    return float(m.group(1)) * _SUFFIX[m.group(2).lower()]


def _probe_name(tok: str) -> str:
    t = tok.strip().lower()
    m = re.match(r"^v\((.*)\)$", t)
    return m.group(1) if m else t


_SUFFIX_RX = re.compile(r"(?<=[0-9.])(meg|[tgxkmunpfa])(?![a-z0-9])", re.I)
_SUFFIX_EXP = {"t": "e12", "g": "e9", "x": "e6", "meg": "e6", "k": "e3", "m": "e-3",
               "u": "e-6", "n": "e-9", "p": "e-12", "f": "e-15", "a": "e-18"}
#: the run is over - only the simulators' own final lines.  Words such as
#: "completed" alone also appear mid-run ("loading netlist completed", "DC
#: operating point analysis completed", "license checked out successfully").
_END_OK = re.compile(r"\bprimesim\b[^\n]*\bsuccessfully\s+completed\b"  # PrimeSim
                     r"|^[\s*]*job\s+concluded\b", re.I | re.M)  # HSPICE
_END_FAIL = re.compile(r"\bprimesim\b[^\n]*\b(terminated|aborted|failed)\b"
                       r"|^[\s*]*job\s+aborted\b", re.I | re.M)
_DONE_RX = _END_OK  # kept for callers of the old name


def _numeric_line(toks: List[str]) -> bool:
    return bool(toks) and spice_number(toks[0]) is not None and spice_number(toks[-1]) is not None


def _parse_block(lines: List[str], out: Dict[str, Tuple[list, list]]) -> None:
    """One table: header lines, then rows of numbers (converted in one go)."""
    header: List[str] = []
    rows: List[str] = []
    width = 0
    for line in lines:
        toks = [t for t in re.split(r"[,\s;]+", line.strip()) if t]
        if not toks:
            continue
        if _numeric_line(toks):
            if not width:
                width = len(toks)
            if len(toks) == width:
                rows.append(" ".join(toks))
        elif not rows:
            # keep the last header line that names the columns
            if any(_probe_name(t) not in ("time", "voltage", "current") for t in toks) or not header:
                header = toks
    if not rows:
        return
    text = _SUFFIX_RX.sub(lambda m: _SUFFIX_EXP[m.group(1).lower()], " ".join(rows))
    try:
        arr = np.array(text.split(), dtype=float).reshape(len(rows), width)
    except ValueError:  # a stray token: fall back to one value at a time
        vals = [[spice_number(t) for t in r.split()] for r in rows]
        arr = np.array([v for v in vals if all(x is not None for x in v)], dtype=float)
        if arr.size == 0:
            return
    names = [_probe_name(t) for t in header]
    if names and names[0] != "time" and len(names) == width - 1:
        names = ["time"] + names
    if len(names) != width:
        names = ["time"] + [f"col{i}" for i in range(1, width)]
    for c in range(1, width):
        tl, vl = out.setdefault(names[c], ([], []))
        tl.append(arr[:, 0])
        vl.append(arr[:, c])


def _finish_columns(out: Dict[str, Tuple[list, list]]) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    res = {}
    for k, (t, v) in out.items():
        ta, va = np.concatenate(t), np.concatenate(v)
        order = np.argsort(ta, kind="stable")
        ta, va = ta[order], va[order]
        keep = np.concatenate(([True], np.diff(ta) > 0))
        res[k] = (ta[keep], va[keep])
    return res


@dataclass
class Scan:
    """What one output file holds."""

    cols: Dict[str, Tuple[np.ndarray, np.ndarray]]
    done: bool  # the simulator's final "finished" line was seen
    tables: int  # .print tables found
    failed: bool = False  # its "aborted / terminated" line was seen


def scan_lines(lines: Iterable[str], plain_table: bool = False, look_for_end: bool = True) -> Scan:
    """Read a listing line by line, keeping only the ``x`` ... ``y`` tables.

    HSPICE-style listings put each ``.print`` table between a line ``x`` and
    a line ``y``: header lines (``time  voltage ...`` and the node names),
    then one row per time point with SPICE suffixes (``499.9m``).  With
    ``plain_table`` (a .csv / .txt), a file without such tables is read as
    one table with a header row (``time,v(tdr1),...``).
    """
    out: Dict[str, Tuple[list, list]] = {}
    done, tables = False, 0
    cur: Optional[List[str]] = None
    keep_all: Optional[List[str]] = [] if plain_table else None
    for line in lines:
        if len(line) < 8:  # only a short line can be the x / y of a table
            s = line.strip()
            if s == "x":
                cur = []
                continue
            if s == "y" and cur is not None:
                _parse_block(cur, out)
                tables += 1
                cur = None
                continue
        if cur is not None:
            cur.append(line)
        elif look_for_end and not done and _END_OK.search(line):
            done = True
        if keep_all is not None:
            keep_all.append(line)
    if not tables and keep_all:
        for section in _sections(keep_all):
            _parse_block(section, out)
            tables += 1
    return Scan(_finish_columns(out), done, tables)


def _sections(lines: List[str]) -> List[List[str]]:
    """Split a plain table where a header line comes again after numeric rows
    (a printer that repeats its header, or one table per group of probes)."""
    out: List[List[str]] = []
    cur: List[str] = []
    had_rows = False
    for line in lines:
        toks = [t for t in re.split(r"[,\s;]+", line.strip()) if t]
        if not toks:
            continue
        if _numeric_line(toks):
            had_rows = True
            cur.append(line)
            continue
        if had_rows:  # a header after rows: the next section starts
            out.append(cur)
            cur, had_rows = [], False
        cur.append(line)
    if had_rows:
        out.append(cur)
    return out


def parse_print_tables(text: str) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    """Columns of every ``.print`` table in ``text`` (or of a plain table): name -> (time, values)."""
    return scan_lines(text.splitlines(), plain_table=True).cols


def scan_file(path: str) -> Scan:
    """Tables from the whole file; the "finished" line from its last 256 kB."""
    plain = is_plain_table(os.path.basename(path))
    with open(path, encoding="utf-8", errors="replace") as fh:
        scan = scan_lines(fh, plain_table=plain, look_for_end=False)
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - 262144))
        tail = fh.read().decode("utf-8", errors="replace")
    scan.done = bool(_END_OK.search(tail))
    scan.failed = bool(_END_FAIL.search(tail))
    return scan


def listing_done(text: str) -> bool:
    return bool(_END_OK.search(text))


def candidate_outputs(folder: str, since: float = 0.0) -> List[str]:
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        full = os.path.join(folder, name)
        if not os.path.isfile(full) or not is_output(name) or name == LAUNCHER_LOG:
            continue
        try:
            if os.path.getmtime(full) < since - 1.0:
                continue
        except OSError:
            continue
        out.append(full)
    # result tables first (.pt0 ..., .lis), logs last
    return sorted(out, key=lambda p: (not (_PRINT_FILE.search(p.lower()) or p.lower().endswith(".lis")), p))


@dataclass
class DeckStatus:
    curves: List[TdrCurve]
    files: List[str]  # files the curves came from
    done: bool  # the run says it finished, or every curve reaches the .tran end
    seen: List[Tuple[str, int, int, bool]]  # (file, bytes, tables, finished line) of every output
    signature: tuple  # changes whenever an output file changes
    failed: bool = False  # the run says it was aborted / terminated
    complete: bool = False  # every probe found and every curve reaches the .tran end


def read_deck_results(deck: Deck, settings: TdrSettings, since: float = 0.0,
                      cache: Optional[dict] = None):
    """Curves found next to ``deck``.

    Returns ``(curves, files, done)``; with ``cache`` (a dict kept between
    calls) a file is parsed again only when its size or time changed, and
    ``read_deck_status`` gives the full :class:`DeckStatus`.
    """
    st = read_deck_status(deck, settings, since, cache)
    return st.curves, st.files, st.done


def scan_folder(folder: str, since: float = 0.0, cache: Optional[dict] = None):
    """Every simulator output in ``folder`` (written since ``since``), parsed.

    Returns ``(scans, seen, signature, done, failed)``: ``scans`` the ``(path, Scan)``
    of each file, ``seen`` its (name, bytes, tables, finished line), ``signature``
    changes whenever a file changes; with ``cache`` (a dict kept between calls) a file
    is parsed again only when its size or time changed."""
    scans, seen, sig = [], [], []
    done = failed = False
    cache = {} if cache is None else cache
    for path in candidate_outputs(folder, since):
        try:
            stt = os.stat(path)
        except OSError:
            continue
        key = (stt.st_size, stt.st_mtime)
        sig.append((path,) + key)
        hit_cache = cache.get(path)
        if hit_cache is not None and hit_cache[0] == key:
            scan = hit_cache[1]
        else:
            try:
                scan = scan_file(path)
            except OSError:
                continue
            cache[path] = (key, scan)
        seen.append((os.path.basename(path), stt.st_size, scan.tables, scan.done))
        done = done or scan.done
        failed = failed or scan.failed
        scans.append((path, scan))
    return scans, seen, tuple(sig), done, failed


def read_deck_status(deck: Deck, settings: TdrSettings, since: float = 0.0,
                     cache: Optional[dict] = None) -> DeckStatus:
    curves: Dict[str, TdrCurve] = {}
    files = []
    shift = deck.shift if deck.shift >= 0 else edge_time(settings)
    scans, seen, sig, done, failed = scan_folder(os.path.dirname(deck.path), since, cache)
    for path, scan in scans:
        hit = False
        for probe, port in deck.probes.items():
            if probe in scan.cols and port not in curves:
                t, v = scan.cols[probe]
                curves[port] = TdrCurve(deck.model, port, t - shift, v, deck.z0, "spice")
                hit = True
        if hit:
            files.append(path)
    # every probe in a table is not enough: PrimeSim writes the .pt0 header
    # (every probe) first and the rows as it goes - the curves must reach the end
    t_end = (deck.stop if deck.stop >= 0 else run_end(settings)) - shift
    step = settings.step_ps * 1e-12
    complete = len(curves) == len(deck.probes) and all(
        len(c.time) and c.time[-1] >= t_end - 2 * step - 1e-15 for c in curves.values())
    order = list(deck.probes.values())
    return DeckStatus(sorted(curves.values(), key=lambda c: order.index(c.port)), files,
                      done or complete, seen, sig, failed, complete)


def load_deck_dir(work_dir: str) -> List[str]:
    """Every tdr.sp under ``work_dir`` (to read results of an earlier run)."""
    out = []
    for root, _dirs, names in os.walk(work_dir):
        if "tdr.sp" in names:
            out.append(os.path.join(root, "tdr.sp"))
    return sorted(out)


def deck_from_file(path: str) -> Optional[Deck]:
    """Rebuild a :class:`Deck` from the comments and probes of a written deck."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    m = re.search(r"^\* chanxt TDR: (.*), \d+ driven port", text, re.M)
    z = re.search(r"source 1 V behind ([0-9.eE+-]+) ohm", text)
    if not m or not z:
        return None
    probes = {}
    for k, port in re.findall(r"^\* copy (\d+): step on (.*) \(port \d+\)$", text, re.M):
        probes[f"tdr{k}"] = port
    sh = re.search(r"^\* time shift: .* is at ([0-9.eE+-]+) s", text, re.M)
    tr = re.search(r"^\.tran\s+\S+\s+([0-9.eE+-]+)", text, re.M | re.I)
    return Deck(path, m.group(1), probes, float(z.group(1)), text,
                float(sh.group(1)) if sh else -1.0, float(tr.group(1)) if tr else -1.0)


# ----------------------------------------------------------------------
# output
# ----------------------------------------------------------------------


def _tag(c: TdrCurve) -> str:
    return c.model + ("" if c.source == "builtin" else f" ({c.source.upper()})")


def common_time(curves: Sequence[TdrCurve]) -> np.ndarray:
    """One time axis for every curve: theirs when they share it, else the finest step
    from the earliest start to the latest end."""
    curves = [c for c in curves if len(c.time) > 1]
    t0 = curves[0].time
    if all(len(c.time) == len(t0) and np.allclose(c.time, t0, rtol=0, atol=1e-18) for c in curves):
        return np.asarray(t0, dtype=float)
    dt = min(float(np.median(np.diff(c.time))) for c in curves)
    a = min(float(c.time[0]) for c in curves)
    b = max(float(c.time[-1]) for c in curves)
    return a + np.arange(int(np.floor((b - a) / dt + 1e-9)) + 1) * dt


def write_csv(curves: Sequence[TdrCurve], path: str, long: bool = False) -> None:
    """Wide (ready to plot in a spreadsheet): ``time_ps``, then every curve's impedance
    (``<port> Z (Ω)``), then its port voltage (``<port> V``), on one time axis (blank where
    a curve has no value); the names get their model (and engine) in front when there
    are several.  ``long``: model, port, engine, time_ps, v_port, impedance_ohm, a row
    per point."""
    import csv

    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        if long:
            w.writerow(["model", "port", "engine", "time_ps", "v_port", "impedance_ohm"])
            for c in curves:
                for t, v, z in zip(c.time, c.volt, c.ohm):
                    w.writerow([c.model, c.port, c.source, f"{t * 1e12:.4f}", f"{v:.6g}", f"{z:.4f}"])
            return
        curves = [c for c in curves if len(c.time) > 1]
        several = len({_tag(c) for c in curves}) > 1
        name = (lambda c: f"{_tag(c)}|{c.port}") if several else (lambda c: c.port)
        w.writerow(["time_ps"] + [f"{name(c)} Z (Ω)" for c in curves]
                   + [f"{name(c)} V" for c in curves])
        if not curves:
            return
        t = common_time(curves)
        cols = []
        for vals, fmt in (([c.ohm for c in curves], "{:.4f}"), ([c.volt for c in curves], "{:.6g}")):
            for c, y in zip(curves, vals):
                yi = np.interp(t, c.time, y)
                inside = (t >= c.time[0] - 1e-18) & (t <= c.time[-1] + 1e-18)
                cols.append([fmt.format(v) if ok else "" for v, ok in zip(yi, inside)])
        for i, ti in enumerate(t):
            w.writerow([f"{ti * 1e12:.4f}"] + [col[i] for col in cols])


def write_html(curves: Sequence[TdrCurve], path: str, title: str = "TDR",
               settings: Optional[TdrSettings] = None, max_points: int = 4000,
               project: Optional[Project] = None) -> None:
    """The plot-builder page (as the S-parameter report): one window per port to start.

    With ``project`` the ports' nets (port mapping) give the Net group / Channel
    filters; without it the port names do."""
    from .connect import net_groups
    from .export import plot_page_data, render_html, series_id

    port_net: Dict[tuple, str] = {}
    if project is not None:
        for spec in project.models:
            for name, pm in zip(spec.port_names, spec.ports):
                if pm.net.strip():
                    port_net[(spec.alias, name)] = pm.net.strip()
    net_of = {c.port: port_net.get((c.model, c.port), c.port) for c in curves}
    groups = net_groups(sorted(set(net_of.values())))

    models: List[str] = []
    keys: List[dict] = []
    kidx: Dict[tuple, int] = {}
    xs, series, panes = [], [], {}
    for c in curves:
        if c.model not in models:
            models.append(c.model)
        kk = (c.port, c.source)
        if kk not in kidx:
            kidx[kk] = len(keys)
            grp, chan = groups.get(net_of[c.port], ("", ""))
            keys.append({"id": f"{c.port}|{c.source}", "l": f"{c.port} ({c.source})",
                         "g": [c.source, grp, chan], "n": 0})
        step = max(1, len(c.time) // max_points)
        xs.append(c.time[::step] * 1e9)
        series.append((kidx[kk], models.index(c.model), len(xs) - 1, c.ohm[::step]))
        panes.setdefault(c.port, []).append(series_id(c.model, keys[kidx[kk]]["id"]))
    meta = ""
    if settings is not None:
        meta = (f"rise {settings.rise_ps:g} ps (10-90 %), other signal ports "
                f"{'open' if settings.others == 'open' else 'at Z0'}, termination ports with "
                "their loads; one port driven at a time")
    data = plot_page_data(
        title, xlabel="Time (ns)", ylabel="Impedance (Ω)", facets=["Engine", "Net group", "Channel"],
        models=[{"alias": m, "path": ""} for m in models], xs=xs, keys=keys, series=series,
        panes=([{"title": "All ports", "items": [i for v in panes.values() for i in v]}]
               + [{"title": p, "items": items} for p, items in panes.items()])
        if panes else [{"title": "Plot 1", "items": []}],
        meta=meta)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(render_html(data))
