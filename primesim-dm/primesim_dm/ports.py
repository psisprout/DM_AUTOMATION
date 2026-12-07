"""Turn a time-domain DM deck into a frequency-domain one with ports.

Pick the IO model instances of the lanes to look at (``x_drv_dq0``, the
receiver at the far end ...).  Each is taken out of a copy of the deck -
commented out, so the original lines are still there to compare - and a
``P`` port element goes on every signal net it left behind that the rest of
the channel still reaches.  The waveform sources that only fed it go too.
Then ``.ac`` and ``.lin`` write a Touchstone file.

The original deck is never touched.  The copy keeps every ``.include``,
``.lib``, ``.param`` and option of it; relative include paths are made
absolute when the copy goes to another folder.

Port syntax and the ``.lin`` card follow what the S-parameter / BBS
conversion check confirmed on PrimeSim::

    P1 die_dq0 0 port=1 z0=50 dc=0 ac=0
    .ac dec 100 1meg 20g
    .lin sparcalc=1 format=touchstone filename='deck_fd'

Differential pairs get two single-ended ports; every port returns to 0.
"""

import os
import re
from collections import OrderedDict

from . import graph as graph_mod
from . import spice
from . import stages

DEFAULTS = {"fstart": "1meg", "fstop": "20g", "points": 100, "z0": "50"}
MARK = "*fd* "                  # prefix of a line this tool commented out
LIN = "sparcalc=1 format=touchstone filename='{base}'"

_SCALE = [("meg", 1e6), ("mil", 25.4e-6), ("t", 1e12), ("g", 1e9),
          ("k", 1e3), ("m", 1e-3), ("u", 1e-6), ("n", 1e-9), ("p", 1e-12),
          ("f", 1e-15), ("a", 1e-18)]


class PortsError(ValueError):
    """The request cannot be turned into a deck; the message says why."""


def spice_number(text):
    """``1meg`` -> 1e6, ``20g`` -> 2e10, ``50`` -> 50.0.  Units after the
    scale letter (``20ghz``) are ignored, as the simulator does."""
    m = re.match(r"^\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:e[-+]?\d+)?)([a-z]*)\s*$",
                 str(text), re.I)
    if not m:
        raise PortsError("not a number: %r" % text)
    value, rest = float(m.group(1)), m.group(2).lower()
    for suffix, scale in _SCALE:
        if rest.startswith(suffix):
            return value * scale
    return value


class Plan(object):
    def __init__(self):
        self.removed = []       # instance names taken out, deck order
        self.ports = []         # [(net, instance, port index)], port order
        self.stimuli = []       # waveform sources taken out with them
        self.skipped = []       # [(instance, port index, net, why)]


def _is_passive_or_source(el):
    return el.kind in stages.PASSIVE_KINDS or el.kind in stages.SOURCE_KINDS


def plan(deck, names, rails=graph_mod.DEFAULT_RAILS):
    """Which ports the instances ``names`` leave behind.

    A port goes on a signal net of a removed instance when something other
    than a source or a lone R/C still sits on it - the channel side.  A net
    only a waveform source shares with it is its stimulus input: that source
    goes too.  Supplies, bias and ground pins get nothing.
    """
    by_name = dict((el.name, el) for el in deck.elements)
    wanted = [n for n in names if n in by_name]
    unknown = [n for n in names if n not in by_name]
    if unknown:
        raise PortsError("no instance called %s" % ", ".join(unknown))
    if not wanted:
        raise PortsError("pick at least one instance to take out")
    removed = set(wanted)
    signal = stages._signal_nets(deck, rails)
    p = Plan()
    p.removed = [el.name for el in deck.elements if el.name in removed]
    seen = set()
    stim = OrderedDict()
    for name in p.removed:
        el = by_name[name]
        for i, net in enumerate(el.nodes):
            why = signal.why_not(net)
            if why:
                p.skipped.append((name, i, net, why))
                continue
            others = [o for o, _k in deck.net_users.get(net, ())
                      if o.name not in removed]
            if not others:
                p.skipped.append((name, i, net, "nothing else on it"))
                continue
            if all(stages.is_stimulus(o) for o in others):
                for o in others:
                    stim[o.name] = True
                p.skipped.append((name, i, net, "stimulus input"))
                continue
            if all(_is_passive_or_source(o) for o in others):
                p.skipped.append((name, i, net, "only R/C/sources left on it"))
                continue
            if net in seen:
                continue
            seen.add(net)
            p.ports.append((net, name, i))
    p.stimuli = list(stim)
    return p


def candidates(deck, rails=graph_mod.DEFAULT_RAILS, analysis=None):
    """The X instances a port can replace, in deck order, each with the
    nets its ports would go on and whether it is an IO block at either end
    of the chain (what a frequency-domain run usually takes out)."""
    a = analysis or stages.analyze(deck, rails=rails)
    ends = set(h for i, st in enumerate(a.stages, 1) if i in a.lane_stages
               for h in st)
    out = []
    for el in deck.elements:
        if el.kind != "X":
            continue
        try:
            pl = plan(deck, [el.name], rails)
        except PortsError:
            continue
        if not pl.ports:
            continue
        out.append({"name": el.name, "subckt": el.subckt or "",
                    "nets": [n for n, _i, _k in pl.ports],
                    "pins": [k for _n, _i, k in pl.ports],
                    "end": el.name in ends,
                    "where": "%s:%d" % (os.path.basename(el.path), el.line)})
    return out


def statement_spans(text):
    """``{first line: last line}`` (1-based) of every statement, the
    ``+`` lines and the comment lines between them included."""
    spans = OrderedDict()
    start = last = None
    for n, raw in enumerate(text.splitlines(), 1):
        code = spice.strip_comments(raw)
        if not code.strip():
            continue
        cont = spice._CONT.match(code) or (
            start is not None and last is not None
            and _open_quote(text, start, last)
            and not code.lstrip().startswith("."))
        if cont and start is not None:
            last = n
            continue
        if start is not None:
            spans[start] = last
        start = last = n
    if start is not None:
        spans[start] = last
    return spans


def _open_quote(text, first, last):
    lines = text.splitlines()[first - 1:last]
    return " ".join(spice.strip_comments(l) for l in lines).count("'") % 2


_INCLUDE = re.compile(r"^(\s*\.(?:inc|include|lib|hdl|vec|load)\s+)(['\"]?)"
                      r"([^'\"\s]+)(['\"]?)(.*)$", re.I)
_TRAN = re.compile(r"^\s*\.tran\b", re.I)
_END = re.compile(r"^\s*\.end\s*$", re.I)


def write(deck, pl, out_path, fstart=None, fstop=None, points=None, z0=None,
          base=None):
    """The frequency-domain copy of the top deck file, as text."""
    fstart = fstart or DEFAULTS["fstart"]
    fstop = fstop or DEFAULTS["fstop"]
    points = int(points or DEFAULTS["points"])
    z0 = z0 or DEFAULTS["z0"]
    if spice_number(fstart) <= 0 or \
            spice_number(fstop) <= spice_number(fstart):
        raise PortsError("the sweep must go up from above 0: %s .. %s"
                         % (fstart, fstop))
    if points < 1:
        raise PortsError("points per decade must be 1 or more")
    spice_number(z0)
    if not pl.ports:
        raise PortsError("the picked instances leave no signal net for a "
                         "port (all supply, bias, or nothing else on it)")

    top = os.path.abspath(deck.files[0])
    by_name = dict((el.name, el) for el in deck.elements)
    elsewhere = [n for n in pl.removed + pl.stimuli
                 if os.path.abspath(by_name[n].path) != top]
    if elsewhere:
        raise PortsError(
            "%s %s written in an included file, not in %s; only the top "
            "file is copied, so take it out there by hand or move the line "
            "into the top deck" % (", ".join(elsewhere),
                                   "is" if len(elsewhere) == 1 else "are",
                                   os.path.basename(top)))

    with open(top, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    lines = text.splitlines()
    spans = statement_spans(text)
    cut = set()
    for name in pl.removed + pl.stimuli:
        first = by_name[name].line
        for n in range(first, spans.get(first, first) + 1):
            cut.add(n)
    trans = []
    for first, last in spans.items():
        if _TRAN.match(lines[first - 1]):
            trans.append(first)
            cut.update(range(first, last + 1))

    src_dir = os.path.dirname(top)
    out_dir = os.path.dirname(os.path.abspath(out_path))
    moved = os.path.normcase(src_dir) != os.path.normcase(out_dir)
    out, end_at = [], None
    for n, line in enumerate(lines, 1):
        if n in cut:
            out.append(MARK + line)
            continue
        if moved:
            m = _INCLUDE.match(line)
            if m and not os.path.isabs(m.group(3)):
                line = "%s%s%s%s%s" % (
                    m.group(1), m.group(2) or "'",
                    os.path.normpath(os.path.join(src_dir, m.group(3))),
                    m.group(4) or "'", m.group(5))
        if _END.match(line):
            end_at = len(out)
        out.append(line)

    base = base or re.sub(r"[^A-Za-z0-9_]", "_", os.path.splitext(
        os.path.basename(out_path))[0])
    block = [
        "",
        "* ---- primesim-dm ports: frequency domain " + "-" * 30,
        "* from      : %s" % top,
        "* taken out : %s" % stages._names(pl.removed),
    ]
    if pl.stimuli:
        block.append("* sources   : %s (fed only what was taken out)"
                     % stages._names(pl.stimuli))
    if trans:
        block.append("* .tran     : commented out (line %s)"
                     % ", ".join(str(t) for t in trans))
    block.append("* lines this tool commented out start with '%s'"
                 % MARK.strip())
    block.append(".option post=2")
    for k, (net, inst, pin) in enumerate(pl.ports, 1):
        block.append("P%d %s 0 port=%d z0=%s dc=0 ac=0   $ %s port %d"
                     % (k, net, k, z0, inst, pin))
    block.append(".ac dec %d %s %s" % (points, fstart, fstop))
    block.append(".lin " + LIN.format(base=base))
    block.append("")
    if end_at is None:
        out += block + [".end"]
    else:
        out[end_at:end_at] = block
    return "\n".join(out) + "\n"


def ports_table(pl):
    """One line per port, for the terminal and the saved deck's reader."""
    rows = ["port  net                       from"]
    for k, (net, inst, pin) in enumerate(pl.ports, 1):
        rows.append("P%-4d %-25s %s port %d" % (k, net, inst, pin))
    return "\n".join(rows)
