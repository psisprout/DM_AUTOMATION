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
        self.driven = set()     # instances a waveform source fed
        self.info = []          # per port, in port order: {port, net,
                                # instance, pin, lane, role}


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
                p.driven.add(name)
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


def lane_key(name):
    """The lane a net or instance name is about: its last token, with the
    one before it when the last is a bare number (``die_ca0`` -> ``ca0``,
    ``pad_dq_3`` -> ``dq_3``)."""
    toks = [t for t in re.split(r"[_.\[\]<>:]+", name.lower()) if t]
    if not toks:
        return name.lower()
    if toks[-1].isdigit() and len(toks) > 1:
        return toks[-2] + "_" + toks[-1]
    return toks[-1]


def arrange(deck, pl, rails=graph_mod.DEFAULT_RAILS):
    """Put the ports in lane order and say what each one is.

    A port's role is IN when its instance was fed by a waveform source (the
    driver end), OUT otherwise; with no source at all, the end nearer the
    start of the stage analysis is IN.  Ports pair into a lane by their net
    name's last token (``die_ca0`` with ``mdie_ca0``), else by the
    instance's (``x_drv_ca0`` with ``x_rcv_ca0``).  Each lane gets its IN
    as the odd port and its OUT as the next one; what pairs with nothing
    comes after, in deck order.
    """
    if pl.driven:
        role = dict((inst, "IN" if inst in pl.driven else "OUT")
                    for _n, inst, _k in pl.ports)
    else:
        place = stages.analyze(deck, rails=rails).place
        at = [place.get(inst) for _n, inst, _k in pl.ports
              if place.get(inst) is not None]
        mid = (min(at) + max(at)) / 2.0 if at else 0
        role = dict((inst, "IN" if (place.get(inst) or 0) <= mid else "OUT")
                    for _n, inst, _k in pl.ports)
    entries = [{"net": n, "instance": inst, "pin": k, "role": role[inst],
                "keys": (lane_key(n), lane_key(inst))}
               for n, inst, k in pl.ports]
    # an instance with one port is named after its lane; one with several
    # (a differential driver) is not, so only its net names count
    per_inst = {}
    for e in entries:
        per_inst[e["instance"]] = per_inst.get(e["instance"], 0) + 1
    lanes, used = [], set()
    for which in (0, 1):
        ins = [e for e in entries if e["role"] == "IN" and id(e) not in used]
        outs = [e for e in entries if e["role"] == "OUT"
                and id(e) not in used]
        if which == 1:
            ins = [e for e in ins if per_inst[e["instance"]] == 1]
            outs = [e for e in outs if per_inst[e["instance"]] == 1]
        by_key = {}
        for e in outs:
            by_key.setdefault(e["keys"][which], []).append(e)
        counts = {}
        for e in ins:
            counts[e["keys"][which]] = counts.get(e["keys"][which], 0) + 1
        for e in ins:
            k = e["keys"][which]
            if counts[k] == 1 and len(by_key.get(k, [])) == 1:
                lanes.append((e, by_key[k][0], k))
                used.add(id(e))
                used.add(id(by_key[k][0]))
    order = dict((id(e), i) for i, e in enumerate(entries))
    lanes.sort(key=lambda t: order[id(t[0])])
    arranged = []
    for a, b, k in lanes:
        a["lane"] = b["lane"] = k
        arranged += [a, b]
    for e in entries:
        if id(e) not in used:
            e["lane"] = e["keys"][0]
            arranged.append(e)
    pl.ports = [(e["net"], e["instance"], e["pin"]) for e in arranged]
    pl.info = [{"port": i, "net": e["net"], "instance": e["instance"],
                "pin": e["pin"], "lane": e["lane"], "role": e["role"]}
               for i, e in enumerate(arranged, 1)]
    return pl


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


def _check_sweep(fstart, fstop, points, z0):
    if spice_number(fstart) <= 0 or \
            spice_number(fstop) <= spice_number(fstart):
        raise PortsError("the sweep must go up from above 0: %s .. %s"
                         % (fstart, fstop))
    if points < 1:
        raise PortsError("points per decade must be 1 or more")
    spice_number(z0)


def _chain(deck, path):
    """The include lines that lead from the top file to ``path``:
    ``[(from file, line, target)]``, top first; None when not reached."""
    top = os.path.abspath(deck.files[0])
    chain, cur, seen = [], os.path.abspath(path), set()
    while cur != top:
        if cur in seen:
            return None
        seen.add(cur)
        ref = next((r for r in deck.include_refs if r["target"] == cur), None)
        if ref is None:
            return None
        chain.append((ref["from"], ref["line"], cur))
        cur = ref["from"]
    return list(reversed(chain))


def _copy_name(path, out_dir, taken):
    stem, ext = os.path.splitext(os.path.basename(path))
    name, k = "%s.fd%s" % (stem, ext), 2
    while os.path.join(out_dir, name) in taken:
        name, k = "%s.fd%d%s" % (stem, k, ext), k + 1
    return os.path.join(out_dir, name)


def build(deck, pl, out_path, fstart=None, fstop=None, points=None, z0=None,
          base=None):
    """Every file the frequency-domain copy needs: ``{path: text}``, the
    top deck first.  An instance written in an included file takes that
    file along - copied next to the deck, the instance commented out there
    too, and the include lines leading to it pointed at the copies."""
    fstart = fstart or DEFAULTS["fstart"]
    fstop = fstop or DEFAULTS["fstop"]
    points = int(points or DEFAULTS["points"])
    z0 = z0 or DEFAULTS["z0"]
    _check_sweep(fstart, fstop, points, z0)
    if not pl.ports:
        raise PortsError("the picked instances leave no signal net for a "
                         "port (all supply, bias, or nothing else on it)")
    if not pl.info:
        arrange(deck, pl)

    top = os.path.abspath(deck.files[0])
    out_path = os.path.abspath(out_path)
    out_dir = os.path.dirname(out_path)
    by_name = dict((el.name, el) for el in deck.elements)
    cut = {}                                  # file -> set(first lines)
    for name in pl.removed + pl.stimuli:
        el = by_name[name]
        cut.setdefault(os.path.abspath(el.path), set()).add(el.line)
    copies = OrderedDict([(top, out_path)])   # original -> copy
    redirect = {}                             # (file, line) -> copy target
    for path in list(cut):
        if path == top:
            continue
        chain = _chain(deck, path)
        if chain is None:
            raise PortsError("cannot tell which include brings in %s"
                             % path)
        for src, line, target in chain:
            if target not in copies:
                copies[target] = _copy_name(target, out_dir,
                                            set(copies.values()))
            redirect[(src, line)] = copies[target]
    if out_path in [p for o, p in copies.items() if o != top] or \
            any(os.path.abspath(o) == p for o, p in copies.items()):
        raise PortsError("a copy would land on an original; write the "
                         "frequency-domain deck to another name")

    base = base or re.sub(r"[^A-Za-z0-9_]", "_", os.path.splitext(
        os.path.basename(out_path))[0])
    files = OrderedDict()
    for orig, copy in copies.items():
        files[copy] = _rewrite(orig, copy, cut.get(orig, set()), redirect,
                               orig == top)
    files[out_path] = _add_block(files[out_path], deck, pl, top, copies,
                                 fstart, fstop, points, z0, base)
    return files


def _rewrite(orig, copy, firsts, redirect, is_top):
    with open(orig, encoding="utf-8", errors="replace") as fh:
        text = fh.read()
    lines = text.splitlines()
    spans = statement_spans(text)
    cut = set()
    for first in firsts:
        cut.update(range(first, spans.get(first, first) + 1))
    if is_top:
        for first, last in spans.items():
            if _TRAN.match(lines[first - 1]):
                cut.update(range(first, last + 1))
    src_dir = os.path.dirname(orig)
    moved = os.path.normcase(src_dir) != os.path.normcase(
        os.path.dirname(copy))
    out = []
    for n, line in enumerate(lines, 1):
        if n in cut:
            out.append(MARK + line)
            continue
        m = _INCLUDE.match(line)
        if m and (orig, n) in redirect:
            line = "%s'%s'%s" % (m.group(1), redirect[(orig, n)], m.group(5))
        elif m and moved and not os.path.isabs(m.group(3)):
            line = "%s%s%s%s%s" % (
                m.group(1), m.group(2) or "'",
                os.path.normpath(os.path.join(src_dir, m.group(3))),
                m.group(4) or "'", m.group(5))
        out.append(line)
    if not is_top:
        out.insert(0, "* copy of %s made by primesim-dm ports; lines it "
                      "commented out start with '%s'" % (orig, MARK.strip()))
    return "\n".join(out) + "\n"


def _add_block(text, deck, pl, top, copies, fstart, fstop, points, z0, base):
    out = text.splitlines()
    end_at = None
    for i, line in enumerate(out):
        if _END.match(line):
            end_at = i
    trans = [i + 1 for i, l in enumerate(out)
             if l.startswith(MARK) and _TRAN.match(l[len(MARK):])]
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
    for orig, copy in copies.items():
        if orig != top:
            block.append("* copied    : %s -> %s" % (orig, copy))
    block.append("* lines this tool commented out start with '%s'"
                 % MARK.strip())
    block.append("* ports: lane IN (driver end) then OUT (receiver end), "
                 "single-ended, to 0")
    block.append(".option post=2")
    for i in pl.info:
        block.append("P%d %s 0 port=%d z0=%s dc=0 ac=0   $ %s %s  %s pin %d"
                     % (i["port"], i["net"], i["port"], z0, i["lane"],
                        i["role"], i["instance"], i["pin"]))
    block.append(".ac dec %d %s %s" % (points, fstart, fstop))
    block.append(".lin " + LIN.format(base=base))
    block.append("")
    if end_at is None:
        out += block + [".end"]
    else:
        out[end_at:end_at] = block
    return "\n".join(out) + "\n"


def write(deck, pl, out_path, **kw):
    """The frequency-domain top deck, as text (:func:`build` for every
    file it needs)."""
    return build(deck, pl, out_path, **kw)[os.path.abspath(out_path)]


def touchstone_path(out_path, nports, base=None):
    """Where the run's .lin writes its Touchstone file."""
    base = base or re.sub(r"[^A-Za-z0-9_]", "_", os.path.splitext(
        os.path.basename(out_path))[0])
    return os.path.join(os.path.dirname(os.path.abspath(out_path)),
                        "%s.s%dp" % (base, nports))


def port_map(pl, deck_path, out_path):
    """What each port is, for reading the results later."""
    return {"deck": os.path.abspath(deck_path),
            "fd_deck": os.path.abspath(out_path),
            "touchstone": touchstone_path(out_path, len(pl.ports)),
            "ports": [dict(i) for i in pl.info]}


def map_path(out_path):
    return os.path.splitext(os.path.abspath(out_path))[0] + ".ports.json"


def ports_table(pl):
    """One line per port, for the terminal and the saved deck's reader."""
    rows = ["port  lane        role  net                       from"]
    for i in pl.info:
        rows.append("P%-4d %-11s %-5s %-25s %s pin %d"
                    % (i["port"], i["lane"], i["role"], i["net"],
                       i["instance"], i["pin"]))
    return "\n".join(rows)
