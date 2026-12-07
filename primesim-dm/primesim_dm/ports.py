"""Turn a time-domain DM deck into a frequency-domain one with ports.

Pick the nodes: IN where the driver meets the channel (``die_dq0``), OUT
where the far end does (``mdie_dq0``, with its ODT R and C).  Whatever lies
beyond each node - away from the channel - is taken out of a copy of the
deck (commented out, so the original lines are still there to compare),
and a ``P`` port goes on the node.  Then ``.ac`` and ``.lin`` write a
Touchstone file, IN and OUT of a lane as neighbouring ports.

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

# a linear sweep in 20 MHz steps, from one step up: 20M, 40M ... 20G is
# 1000 points on an exact grid.  --step 0 goes back to a log sweep of
# ``points`` per decade.
DEFAULTS = {"fstart": "20meg", "fstop": "20g", "step": "20meg",
            "points": 100, "z0": "50"}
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
        self.removed = []       # element names taken out, deck order
        self.stimuli = []       # waveform sources taken out with them
        self.ports = []         # [(net, role)], port order
        self.info = []          # per port, in port order: {port, net, role,
                                # lane, removed, instance, paired}
        self.pairs = []         # [(in net, out net, how)]
        self.unpaired = []      # nets with no partner
        self.warnings = []
        self.dropped = []       # left out by hand, whatever they are


class _Net(object):
    """The deck as nets and elements, with the big blocks of the channel."""

    def __init__(self, deck, rails, analysis=None, drop=()):
        self.deck = deck
        self.drop = set(drop)       # not in the new deck at all
        self.signal = stages._signal_nets(deck, rails)
        self.a = analysis or stages.analyze(deck, rails=rails)
        self.hubs = set(self.a.hubs) - self.drop
        self.by_name = dict((el.name, el) for el in deck.elements)
        self.order = dict((el.name, i) for i, el in enumerate(deck.elements))

    def users(self, net):
        seen, out = set(), []
        for el, _k in self.deck.net_users.get(net, ()):
            if el.name not in seen and el.name not in self.drop:
                seen.add(el.name)
                out.append(el)
        return out

    def touches_hub(self, net):
        return any(el.name in self.hubs for el in self.users(net))

    def side(self, el, blocked, far=()):
        """``(reaches the channel, [elements on this side])`` going out from
        ``el`` along signal nets, never through a ``blocked`` one.  The
        channel is a big block, or a net of ``far`` (the picked nets at the
        other end) - what a deck with no big blocks still has."""
        seen, todo, nets = {el.name: el}, [el], set()
        while todo:
            cur = todo.pop()
            for n in cur.nodes:
                if n in far:
                    return True, []
                if n in blocked or n in nets or not self.signal(n):
                    continue
                nets.add(n)
                for o in self.users(n):
                    if o.name in self.hubs:
                        return True, []
                    if o.name not in seen:
                        seen[o.name] = o
                        todo.append(o)
        return False, sorted(seen, key=self.order.get)

    def outside(self, net, blocked, far=()):
        """What sits on ``net`` away from the channel, with everything
        behind it: ``(outside names, channel names on the net)``."""
        out, channel = [], []
        for el in self.users(net):
            if el.name in self.hubs:
                channel.append(el.name)
                continue
            reaches, names = self.side(el, set(blocked) | {net}, far)
            if reaches:
                channel.append(el.name)
            else:
                out += [n for n in names if n not in out]
        return sorted(out, key=self.order.get), channel


def _nets_in_order(deck, nets):
    rank = dict((n, i) for i, n in enumerate(deck.net_users))
    return sorted(set(nets), key=lambda n: rank.get(n, len(rank)))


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


def node_plan(deck, ins, outs, pairs=(), keep=(),
              rails=graph_mod.DEFAULT_RAILS, analysis=None, drop=()):
    """Ports on the nets ``ins`` (the driver end) and ``outs`` (the
    receiver end), with what lies beyond each taken out.

    Beyond a net is whatever sits on it and does not lead back into the
    channel - the driver and its PWL, the ODT R and C, a receiver model -
    found by following the signal nets away from the picked ones until a
    supply, bias or ground stops it.  An element that leads to a big block
    of the channel without crossing a picked net is the channel and stays.
    ``keep`` (regexes) keeps matching elements in anyway.

    IN and OUT pair into lanes by the net names' last token (``die_ca0``
    with ``mdie_ca0``), else by the names of what was taken out
    (``x_drv_ca0`` with ``r_odt_ca0``); ``pairs`` - ``[(in, out)]`` - fix
    any by hand.

    ``drop`` names instances to leave out of the new deck whatever they
    are (a power model tied in with the signals): they are commented out,
    and the search above goes on as if they were not there.
    """
    ins, outs = list(ins), list(outs)
    names = set(el.name for el in deck.elements)
    unknown = [d for d in drop if d not in names]
    if unknown:
        raise PortsError("nothing called %s to drop" % ", ".join(unknown))
    if not ins and not outs:
        raise PortsError("pick at least one IN or OUT net")
    both = set(ins) & set(outs)
    if both:
        raise PortsError("%s cannot be both IN and OUT" % ", ".join(sorted(
            both)))
    g = _Net(deck, rails, analysis, drop)
    for n in ins + outs:
        if n not in deck.net_users:
            raise PortsError("no net called %s" % n)
        why = g.signal.why_not(n)
        if why:
            raise PortsError("%s is not a signal net (%s)" % (n, why))
    rxs = [re.compile(k, re.I) for k in keep]
    picked = set(ins) | set(outs)
    pl = Plan()
    role = dict([(n, "IN") for n in ins] + [(n, "OUT") for n in outs])
    beyond = {}
    for n in ins + outs:
        out, channel = g.outside(n, picked, set(outs if n in role and
                                                    role[n] == "IN" else ins))
        out = [e for e in out if not any(rx.search(e) for rx in rxs)]
        if not channel:
            raise PortsError("nothing of the channel is on %s - everything "
                             "there leads away from it; pick a net the "
                             "channel reaches" % n)
        if not out:
            pl.warnings.append("%s: nothing beyond it to take out - the "
                               "port just loads the line there" % n)
        # a block on a picked net that also sits on another net the
        # channel reaches (the other half of a differential driver)
        for name in channel:
            el = g.by_name[name]
            if name in g.hubs or el.kind in stages.PASSIVE_KINDS:
                continue
            if not g.touches_hub(n):
                continue
            more = [m for m in el.nodes if m != n and m not in picked
                    and g.signal(m) and g.touches_hub(m)]
            if more:
                pl.warnings.append(
                    "%s: %s stays - it also sits on %s; pick %s too to take "
                    "it out" % (n, name, ", ".join(more), " / ".join(more)))
        beyond[n] = out

    removed = set()
    for n in beyond:
        removed.update(beyond[n])
    pl.dropped = [e for e in sorted(g.drop, key=g.order.get)
                  if e not in removed]
    pl.stimuli = [e for e in sorted(removed, key=g.order.get)
                  if stages.is_stimulus(g.by_name[e])]
    pl.removed = [e for e in sorted(removed, key=g.order.get)
                  if e not in pl.stimuli]

    # -- pairs
    ins = _nets_in_order(deck, ins)
    outs = _nets_in_order(deck, outs)
    lanes, used = [], set()
    for a, b in pairs:
        if role.get(a) != "IN":
            raise PortsError("--pair %s=%s: %s is not an IN net" % (a, b, a))
        if role.get(b) != "OUT":
            raise PortsError("--pair %s=%s: %s is not an OUT net" % (a, b, b))
        if a in used or b in used:
            raise PortsError("--pair %s=%s: one of them is paired already"
                             % (a, b))
        lanes.append((a, b, "by hand"))
        used.update((a, b))

    def keys_of(net, which):
        if which == 0:
            return set([lane_key(net)])
        return set(lane_key(e) for e in beyond[net]
                   if not stages.is_stimulus(g.by_name[e]))

    for which, how in ((0, "net name"), (1, "instance name")):
        free_in = [n for n in ins if n not in used]
        free_out = [n for n in outs if n not in used]
        ko = dict((n, keys_of(n, which)) for n in free_out)
        ki = dict((n, keys_of(n, which)) for n in free_in)
        for a in free_in:
            match = [b for b in free_out if ki[a] & ko[b]]
            if len(match) != 1:
                continue
            b = match[0]
            back = [x for x in free_in if ki[x] & ko[b]]
            if back != [a] or b in used:
                continue
            lanes.append((a, b, how))
            used.update((a, b))
    rank = dict((n, i) for i, n in enumerate(ins))
    lanes.sort(key=lambda t: rank[t[0]])
    pl.pairs = lanes
    order = []
    for a, b, how in lanes:
        k = lane_key(a) if lane_key(a) == lane_key(b) else \
            (sorted(keys_of(a, 1) & keys_of(b, 1)) or [lane_key(a)])[0]
        order += [(a, k, how), (b, k, how)]
    pl.unpaired = [n for n in ins + outs if n not in used]
    order += [(n, lane_key(n), "") for n in pl.unpaired]
    pl.ports = [(n, role[n]) for n, _k, _h in order]
    pl.info = []
    for i, (n, k, how) in enumerate(order, 1):
        own = [e for e in beyond[n] if not stages.is_stimulus(g.by_name[e])]
        pl.info.append({"port": i, "net": n, "role": role[n], "lane": k,
                        "paired": how, "removed": beyond[n],
                        "instance": ", ".join(own[:3]) +
                        (" +%d" % (len(own) - 3) if len(own) > 3 else "")})
    return pl


def node_candidates(deck, rails=graph_mod.DEFAULT_RAILS, analysis=None):
    """The nets where the channel meets something small beyond it - an IO
    model, a driver and its source, a termination - in deck order, each
    with what a port there takes out and the role it most likely plays::

        {"net", "outside", "with", "role", "block", "stage", "driven",
         "end"}

    ``end`` says it looks like a lane end - a source drives what is beyond,
    or that is a repeated lane block (a driver, a receiver) or only R/C/L
    (an ODT) - where the IO of a frequency-domain run usually is.

    ``with`` names the other nets the same outside part sits on (the
    second half of a differential driver), which go in together.
    """
    g = _Net(deck, rails, analysis)
    place = g.a.place
    found = OrderedDict()
    seen = set()
    for net in deck.net_users:
        if net in seen or not g.signal(net) or not g.touches_hub(net):
            continue
        for el in g.users(net):
            if el.name in g.hubs or el.name in seen:
                continue
            # the part beyond: everything reached without touching the
            # channel's own nets
            part, todo, edge = {el.name}, [el], set()
            while todo:
                cur = todo.pop()
                for n in cur.nodes:
                    if not g.signal(n):
                        continue
                    if g.touches_hub(n):
                        edge.add(n)
                        continue
                    for o in g.users(n):
                        if o.name not in part and o.name not in g.hubs:
                            part.add(o.name)
                            todo.append(o)
            blocks = set(h.name for e in edge for h in g.users(e)
                         if h.name in g.hubs)
            if len(blocks) != 1 or len(edge) > 4:
                continue               # between two blocks: the channel
            seen.update(part)
            names = sorted(part, key=g.order.get)
            driven = any(stages.is_stimulus(g.by_name[p]) for p in names)
            for e in _nets_in_order(deck, edge):
                c = found.setdefault(e, {"net": e, "outside": [], "with": [],
                                         "driven": False,
                                         "block": next(iter(blocks))})
                c["outside"] += [p for p in names if p not in c["outside"]]
                c["with"] += [w for w in _nets_in_order(deck, edge)
                              if w != e and w not in c["with"]]
                c["driven"] = c["driven"] or driven
    cands = list(found.values())
    # an end is told by what is beyond it, not by which block it meets:
    # lanes of different depth (DQ through a memory RDL, CA not) end on
    # different blocks
    lane_els = set(e for k in g.a.lane_stages for e in g.a.stages[k - 1])
    for c in cands:
        c["outside"].sort(key=g.order.get)
        c["stage"] = place.get(c["block"])
        kinds = [g.by_name[e].kind for e in c["outside"]]
        c["end"] = c["driven"] or any(e in lane_els for e in c["outside"]) \
            or ("R" in kinds and all(k in stages.PASSIVE_KINDS
                                     for k in kinds))      # an ODT, not a decap
    if any(c["driven"] for c in cands):
        for c in cands:
            c["role"] = "IN" if c["driven"] else "OUT"
    else:
        at = [c["stage"] for c in cands if c["stage"] is not None]
        mid = (min(at) + max(at)) / 2.0 if at else 0
        for c in cands:
            c["role"] = "IN" if (c["stage"] or 0) <= mid else "OUT"
    return cands


def instance_nets(deck, names, rails=graph_mod.DEFAULT_RAILS, analysis=None):
    """``(ins, outs)``: the nets where the instances ``names`` meet the
    channel, as IN when a waveform source drives them, else OUT - so a
    pick by instance name becomes a pick by node."""
    by_name = dict((el.name, el) for el in deck.elements)
    unknown = [n for n in names if n not in by_name]
    if unknown:
        raise PortsError("no instance called %s" % ", ".join(unknown))
    if not names:
        raise PortsError("pick at least one instance to take out")
    cands = node_candidates(deck, rails, analysis)
    ins, outs = [], []
    for c in cands:
        if any(n in c["outside"] for n in names):
            (ins if c["role"] == "IN" else outs).append(c["net"])
    if not ins and not outs:
        raise PortsError("%s leave%s no net the channel reaches"
                         % (", ".join(names), "s" if len(names) == 1 else ""))
    return ins, outs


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


def _check_sweep(fstart, fstop, points, z0, step=None):
    if spice_number(fstart) <= 0 or \
            spice_number(fstop) <= spice_number(fstart):
        raise PortsError("the sweep must go up from above 0: %s .. %s"
                         % (fstart, fstop))
    if step is not None:
        if step < 0:
            raise PortsError("the step must be above 0 (0: a log sweep)")
        if step and (spice_number(fstop) - spice_number(fstart)) / step < 1:
            raise PortsError("a %s step does not fit between %s and %s"
                             % (step, fstart, fstop))
    if points < 1:
        raise PortsError("points per decade must be 1 or more")


def ac_line(fstart, fstop, step=None, points=None):
    """``(.ac line, what it is)``: linear in ``step`` Hz when ``step``,
    else ``points`` per decade.  PrimeSim takes a point count for a linear
    sweep, so the step becomes ``(stop - start) / step + 1`` points."""
    if step:
        span = spice_number(fstop) - spice_number(fstart)
        n = int(round(span / step)) + 1
        real = span / (n - 1)
        what = "linear, %d points, %s step" % (n, _hz(real))
        if abs(real - step) > step * 1e-6:
            what += " (%s asked: start .. stop is not a whole number of " \
                    "steps)" % _hz(step)
        return ".ac lin %d %s %s" % (n, fstart, fstop), what
    return (".ac dec %d %s %s" % (points, fstart, fstop),
            "log, %d points per decade" % points)


def _hz(f):
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= scale:
            return "%g %s" % (round(f / scale, 6), unit)
    return "%g Hz" % f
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
          step=None,
          base=None):
    """Every file the frequency-domain copy needs: ``{path: text}``, the
    top deck first.  An instance written in an included file takes that
    file along - copied next to the deck, the instance commented out there
    too, and the include lines leading to it pointed at the copies."""
    fstart = fstart or DEFAULTS["fstart"]
    fstop = fstop or DEFAULTS["fstop"]
    points = int(points or DEFAULTS["points"])
    z0 = z0 or DEFAULTS["z0"]
    step = spice_number(DEFAULTS["step"] if step is None or step == ""
                        else step)
    _check_sweep(fstart, fstop, points, z0, step)
    if not pl.info:
        raise PortsError("no port to put on")

    top = os.path.abspath(deck.files[0])
    out_path = os.path.abspath(out_path)
    out_dir = os.path.dirname(out_path)
    by_name = dict((el.name, el) for el in deck.elements)
    cut = {}                                  # file -> set(first lines)
    for name in pl.removed + pl.stimuli + pl.dropped:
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
                                 fstart, fstop, points, z0, base, step)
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
        if m and not spice.include_target(spice.strip_comments(line)) and \
                not re.match(r"\s*\.(?:hdl|vec|load)\b", line, re.I):
            # .lib odt_40 inside a library opens a section, and a bare
            # .lib tt selects one: neither names a file
            m = None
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


def _add_block(text, deck, pl, top, copies, fstart, fstop, points, z0, base,
               step=None):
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
    if pl.dropped:
        block.append("* dropped   : %s (left out by hand)"
                     % stages._names(pl.dropped))
    if trans:
        block.append("* .tran     : commented out (line %s)"
                     % ", ".join(str(t) for t in trans))
    for orig, copy in copies.items():
        if orig != top:
            block.append("* copied    : %s -> %s" % (orig, copy))
    block.append("* lines this tool commented out start with '%s'"
                 % MARK.strip())
    for w in pl.warnings:
        block.append("* note      : " + w)
    block.append("* ports: lane IN (driver end) then OUT (receiver end), "
                 "single-ended, to 0")
    block.append(".option post=2")
    for i in pl.info:
        block.append("P%d %s 0 port=%d z0=%s dc=0 ac=0   $ %s %s%s"
                     % (i["port"], i["net"], i["port"], z0, i["lane"],
                        i["role"], "  was " + i["instance"]
                        if i["instance"] else ""))
    ac, what = ac_line(fstart, fstop, step, points)
    block.append("* sweep     : " + what)
    block.append(ac)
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
    rows = ["port  lane        role  net                       paired by      "
            "takes out"]
    for i in pl.info:
        rows.append("P%-4d %-11s %-5s %-25s %-14s %s"
                    % (i["port"], i["lane"], i["role"], i["net"],
                       i["paired"] or "-- unpaired", i["instance"] or "-"))
    for w in pl.warnings:
        rows.append("note: " + w)
    return "\n".join(rows)


def match_nets(deck, patterns, cands, rails=graph_mod.DEFAULT_RAILS):
    """Nets whose name starts with a match of one of ``patterns`` (so
    ``die_ca`` is not ``mdie_ca0``): the candidates if any match, else
    any signal net."""
    rxs = [re.compile(p, re.I) for p in patterns]
    hit = [c["net"] for c in cands if any(rx.match(c["net"]) for rx in rxs)]
    if hit:
        return hit
    signal = stages._signal_nets(deck, rails)
    return [n for n in deck.net_users
            if any(rx.match(n) for rx in rxs) and signal(n)]


def left_alone(deck, cands, pl):
    """The lane ends with a model on them that get no port: their IO models
    stay in the copy.  In ``.ac`` a model is linearized at its DC point, so
    it loads its lane with whatever impedance that gives - and the lane is
    no aggressor in PSXT, which only knows the ports."""
    ports = set(n for n, _r in pl.ports)
    gone = set(pl.removed) | set(pl.stimuli)
    by_name = dict((el.name, el) for el in deck.elements)
    out = []
    for c in cands:
        if c["net"] in ports or not c["end"]:
            continue
        models = [e for e in c["outside"] if e not in gone
                  and by_name[e].kind == "X"]
        if models:
            out.append((c["net"], models))
    return out


def left_alone_note(left):
    if not left:
        return ""
    return ("%d lane end(s) with no port keep their IO models (%s): in .ac "
            "they are linearized at their DC point and load those lanes, "
            "and PSXT / VTF crosstalk count only lanes with ports - give "
            "them ports too to see them as aggressors"
            % (len(left), stages._names([n for n, _m in left])))


def load_pick(path):
    """``{"in": [...], "out": [...], "drop": [...], "pairs": [[in, out]]}``
    from the file the graph page's *save pick.json* writes."""
    import json
    try:
        with open(path, encoding="utf-8") as fh:
            raw = json.load(fh)
    except (OSError, ValueError) as exc:
        raise PortsError("cannot read %s: %s" % (path, exc))
    if not isinstance(raw, dict):
        raise PortsError("%s: expected an object at the top level" % path)
    out = {}
    for key in ("in", "out", "drop", "pairs"):
        got = raw.get(key) or []
        if not isinstance(got, list):
            raise PortsError("%s: '%s' should be a list" % (path, key))
        out[key] = got
    out["pairs"] = [tuple(p) for p in out["pairs"]
                    if isinstance(p, list) and len(p) == 2]
    return out
