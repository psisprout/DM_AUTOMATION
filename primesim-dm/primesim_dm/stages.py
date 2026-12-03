"""Work out a deck's stages and signal groups, to lay the picture out by.

A link deck, whatever the interface (LPDDR, NAND, HBM ...), is a chain of a
few big blocks - RDL, package, board, interposer, die - with many small
lanes running through them, from the driver end to the receiver end.  How
many blocks there are and what they are called changes from deck to deck: a
board can be one model or four (one per byte group), and RDL-package-board
can arrive merged into a single channel model.  So nothing here goes by
name.  It goes by connections only:

  * **hubs** are the big blocks: elements with far more signal pins than
    the deck's typical element
  * **stages** are the hubs' places along the chain, counted from the
    driver end: two hubs are neighbours when a path of small elements (or a
    shared net) joins them, and the stage is the hop count from the start.
    Pieces of a split block land on the same stage, and so do the dies of
    a 1P4P - one stage, stacked.  A dead end hanging off the chain while the
    chain goes on (the die on each rank of a fly-by) is a branch of the hub
    it hangs off, not a stage of its own
  * **groups** are the pieces of the most split stage: the lanes through
    one board piece belong together
  * **lane shapes** are the small parts left when the hubs are taken out,
    sorted by what they are made of and which stages they reach.  A shape
    many lanes share is the pattern; one lane with a shape of its own next
    to them is usually the wiring mistake

Names are only used to label what was found.  The analysis is a proposal:
``--hub`` / ``--not-hub`` / ``--tx`` correct it where it guessed wrong.
"""

import re
from collections import Counter, OrderedDict

from . import graph as graph_mod

PASSIVE_KINDS = ("R", "C", "L")
SOURCE_KINDS = ("V", "I")

# A source with one of these is a stimulus - it drives a signal in time.
# Anything else (DC, a plain value, DC with AC) holds a supply or a bias.
WAVEFORMS = re.compile(r"^(pwl|pwlfile|pulse|sin|exp|sffm|am|pat|vec)\b",
                       re.I)


def is_stimulus(el):
    """A V or I source with a waveform in time: where a signal starts."""
    return el.kind in SOURCE_KINDS and any(WAVEFORMS.match(t)
                                           for t in el.tail)


class Analysis(object):
    def __init__(self):
        self.hubs = []          # element names, deck order
        self.stages = []        # [[hub name, ...], ...] from the driver end
        self.direction = ""     # why the first stage is the driver end
        self.unstaged = []      # hubs no path reaches from the start
        self.branches = {}      # stage hub -> [dead-end hubs hanging off it]
        self.lane_stages = []   # stage numbers made of repeated lanes (IO)
        self.drivers = {}       # stage number -> stimulus lanes driving there
        self.driver_names = {}  # stage number -> the instances of those lanes
        self.groups = []        # [{"piece", "stage", "lanes", "label"}]
        self.lanes = []         # [{"shape", "count", "where", "example",
                                #   "odd"}]
        self.threshold = 0      # signal pins a hub has at least
        self.elements = 0
        self.bias_nets = 0      # nets held by a DC source, not signal
        self.stimuli = 0        # sources with a waveform (PWL, PULSE ...)
        self.place = {}         # element name -> column (stage, or a half)

    def as_dict(self):
        return {"elements": self.elements, "hub_threshold": self.threshold,
                "bias_nets": self.bias_nets, "stimuli": self.stimuli,
                "hubs": list(self.hubs),
                "stages": [list(s) for s in self.stages],
                "direction": self.direction,
                "unstaged": list(self.unstaged),
                "branches": dict((k, list(v))
                                 for k, v in self.branches.items()),
                "lane_stages": list(self.lane_stages),
                "drivers": dict(self.drivers),
                "groups": [dict(g) for g in self.groups],
                "lane_shapes": [dict(l) for l in self.lanes]}


def _signal_nets(deck, rails):
    is_rail = graph_mod._rail_filter(rails)
    ground = {"0", "gnd", "gnd!"}
    # a net only passives sit on, several of them, is a termination supply
    # (VTT and the like) whatever it is called: the far side of every lane's
    # terminator, not a wire that joins the lanes
    term = set()
    for net, users in deck.net_users.items():
        kinds = [el.kind for el, _i in users]
        if len(set(id(el) for el, _i in users)) >= 3 and \
                all(k in PASSIVE_KINDS for k in kinds):
            term.add(net)

    # a net a DC source holds is a supply or a bias - a power port held by a
    # V, a control pin tied off - not a wire a signal travels: counting it
    # joins every block that shares the supply into the signal chain
    bias = OrderedDict()                # net -> the DC sources on it
    for el in deck.elements:
        if el.kind in SOURCE_KINDS and not is_stimulus(el):
            for n in el.nodes:
                if n not in ground:
                    bias.setdefault(n, []).append(el.name)

    def plain(net):
        return not (net in ground or net in deck.globals or net in bias
                    or net in term or is_rail(net))

    # a net several drivers share, when it is all they share, is their
    # supply: drivers of different lanes have nothing else in common (each
    # its own stimulus, its own pads), while the dies of a multi-drop bus
    # share every lane they drive.  The die supply of a deck with the PDN
    # in it reaches its DC source only through the package power model, so
    # nothing holds it here
    stim_nets = set(n for el in deck.elements if is_stimulus(el)
                    for n in el.nodes if n not in ground)
    driver_nets = OrderedDict()         # driver block -> its other nets
    for el in deck.elements:
        if el.kind in ("X", "B") and stim_nets & set(el.nodes):
            driver_nets[el.name] = set(n for n in el.nodes
                                       if plain(n) and n not in stim_nets)
    shared = OrderedDict()              # net -> the drivers whose supply it is
    for net, users in deck.net_users.items():
        if not plain(net) or net in stim_nets:
            continue
        drivers = sorted(set(el.name for el, _i in users
                             if el.name in driver_nets))
        if len(drivers) < 3:
            continue
        seen, alone = set(), True
        for d in drivers:
            rest = driver_nets[d] - {net}
            if seen & rest:
                alone = False
                break
            seen |= rest
        if alone:
            shared[net] = drivers

    # a port that is the driver supply on one instance of a model is a
    # supply on every instance of it: the IO PDN of the idle die of a 1P2P
    # read has no driver on it to tell, the one of the active die does
    supply_ports = OrderedDict()        # (model, port) -> instance it is seen on
    for el in deck.elements:
        if el.kind == "X" and el.subckt:
            for i, n in enumerate(el.nodes):
                if n in shared:
                    supply_ports.setdefault((el.subckt.lower(), i), el.name)
    like = OrderedDict()                # net -> (instance, port) it mirrors
    if supply_ports:
        for el in deck.elements:
            if el.kind != "X" or not el.subckt:
                continue
            for i, n in enumerate(el.nodes):
                seen = supply_ports.get((el.subckt.lower(), i))
                if seen and plain(n) and n not in shared \
                        and n not in stim_nets:
                    like.setdefault(n, (seen, i))

    def why_not(net):
        """'' for a signal net, else why it is not counted as one."""
        if net in ground:
            return "ground"
        if net in deck.globals:
            return "global"
        if net in bias:
            return "bias: DC source %s" % ", ".join(bias[net][:3])
        if net in term:
            return "termination supply (only R/C/L on it)"
        if is_rail(net):
            return "rail (by name)"
        if net in shared:
            return "driver supply: %d drivers share only this" % len(
                shared[net])
        if net in like:
            return "supply: port %d of %s is the driver supply" % (
                like[net][1], like[net][0])
        return ""

    def signal(net):
        return not why_not(net)
    signal.bias = bias
    signal.why_not = why_not
    return signal


def _elements(deck, signal):
    """``{name: set(signal nets)}`` for the elements that carry a signal.

    An R/C/L with one signal end is a termination: a property of its node,
    not part of the path, so it is left out (the picture folds it the same
    way).  One between two signal nets is part of the path and stays.
    """
    out = OrderedDict()
    for el in deck.elements:
        nets = set(n for n in el.nodes if signal(n))
        if not nets:
            continue
        if el.kind in PASSIVE_KINDS and len(nets) < 2:
            continue
        out[el.name] = nets
    return out


def _models(kinds):
    """The subckt models in a lane's make-up, without the bare R/C/V/..."""
    return set(k for k in kinds if len(k) > 1)


def _lower_quartile(values):
    values = sorted(values)
    return values[len(values) // 4] if values else 0


def _matches(patterns, name, deck_el):
    """A pattern hits the instance name or the subckt it calls, each whole,
    so ``^XRX_dq0$`` and ``^io_rx$`` both mean what they say."""
    subckt = deck_el.subckt if deck_el is not None and deck_el.kind == "X" \
        else None
    hay = [name] + ([subckt] if subckt else [])
    return any(re.search(p, h, re.I) for p in patterns for h in hay)


def _label(nets):
    """A short name for a set of nets: their most common stem."""
    stems = Counter()
    for net in nets:
        stem = re.sub(r"[\d_\-\[\]<>().]+", " ", net).split()
        if stem:
            stems[stem[0].lower()] += 1
    if not stems:
        return ""
    return stems.most_common(1)[0][0]


def analyze(deck, rails=graph_mod.DEFAULT_RAILS, hub=(), not_hub=(), tx=()):
    """Propose stages, groups and lane shapes for ``deck``.

    ``hub`` / ``not_hub`` force an element in or out of the hubs, and ``tx``
    names the driver end, each a list of regexes matched on the instance
    name or the subckt it calls.
    """
    a = Analysis()
    signal = _signal_nets(deck, rails)
    els = _elements(deck, signal)
    by_name = dict((el.name, el) for el in deck.elements)
    a.elements = len(els)
    a.bias_nets = len(signal.bias)
    a.stimuli = sum(1 for el in deck.elements if is_stimulus(el))
    if not els:
        return a

    # -- hubs: far more signal pins than a lane's small element.  Measured on
    # the lower quartile, not the median: in a deck of few lanes and many
    # blocks the median is a block, and the blocks would not stand out
    a.threshold = max(4, 2 * _lower_quartile([len(n) for n in els.values()]))
    hubs = []
    for name, nets in els.items():
        el = by_name.get(name)
        if _matches(not_hub, name, el):
            continue
        if len(nets) >= a.threshold or _matches(hub, name, el):
            hubs.append(name)
    a.hubs = hubs
    hubset = set(hubs)

    net_els = {}
    for name, nets in els.items():
        for n in nets:
            net_els.setdefault(n, []).append(name)

    def neighbours(name):
        seen = []
        for n in els[name]:
            for other in net_els[n]:
                if other != name and other not in seen:
                    seen.append(other)
        return seen

    # -- small parts: what is left when the hubs are taken out
    part_of = {}
    parts = []
    for name in els:
        if name in hubset or name in part_of:
            continue
        idx = len(parts)
        members, todo = [], [name]
        part_of[name] = idx
        while todo:
            cur = todo.pop()
            members.append(cur)
            for other in neighbours(cur):
                if other in hubset or other in part_of:
                    continue
                part_of[other] = idx
                todo.append(other)
        touches = []
        for m in members:
            for other in neighbours(m):
                if other in hubset and other not in touches:
                    touches.append(other)
        parts.append({"members": members, "hubs": touches})

    # -- hub neighbours: a shared net, or a small part touching both
    adj = dict((h, set()) for h in hubs)
    for h in hubs:
        for other in neighbours(h):
            if other in hubset:
                adj[h].add(other)
    for part in parts:
        for x in part["hubs"]:
            for y in part["hubs"]:
                if x != y:
                    adj[x].add(y)

    def drives(part):
        return any(is_stimulus(by_name[m]) or by_name[m].kind == "B"
                   or _matches(tx, m, by_name[m]) for m in part["members"])

    # -- the driver end
    start = [h for h in hubs if _matches(tx, h, by_name.get(h))]
    if not start and tx:
        # --tx may name a small element (a driver) rather than a hub
        for part in parts:
            if any(_matches(tx, m, by_name.get(m)) for m in part["members"]):
                start.extend(h for h in part["hubs"] if h not in start)
    if start:
        a.direction = "--tx"
    elif hubs:
        score = Counter()
        for part in parts:
            if any(is_stimulus(by_name[m]) for m in part["members"]):
                for h in part["hubs"]:
                    score[h] += 1
        if score:
            best = max(score.values())
            start = [h for h in hubs if score[h] == best]
            # as many at both ends (a read with as many lanes driven from
            # each side): starting from both folds the chain in the middle.
            # Keep the one written first, and the tied ones only a hop
            # through a shared neighbour away (the pieces of a split end)
            if len(start) > 1:
                first = start[0]
                start = [first] + [h for h in start[1:]
                                   if h not in adj[first]
                                   and adj[h] & adj[first]
                                   and not _chain_between(adj, first, h)]
            a.direction = "sources"
        else:
            # no stimulus to go by: the end the deck is written from
            ends = [h for h in hubs if len(adj[h]) <= 1] or hubs
            start = [ends[0]]
            a.direction = "deck order"

    # -- stages: hops from the driver end
    stage, parent = {}, {}
    frontier = list(start)
    for h in frontier:
        stage[h] = 0
    while frontier:
        nxt = []
        for h in frontier:
            for other in sorted(adj[h], key=hubs.index):
                if other not in stage:
                    stage[other] = stage[h] + 1
                    parent[other] = h
                    nxt.append(other)
        frontier = nxt

    def kind_of(h):
        el = by_name.get(h)
        return (el.subckt if el is not None and el.kind == "X" else None) \
            or h

    # blocks alike on one multi-drop net are one stage: the ranks of a
    # memory share the CA bus, so walked from the memory end the other ranks
    # look one hop beyond the first.  Only a net three or more blocks share
    # counts - two identical blocks in series share a net with nobody else
    def alike_hubs(x, y):
        return kind_of(x) == kind_of(y) or len(els[x]) == len(els[y])

    def beyond(h, on):
        """How many hubs lie past h, away from the net the hubs ``on``
        share: the trunk of a bus leads on, the drops end soon."""
        seen, todo = set([h]), [h]
        while todo:
            x = todo.pop()
            for y in adj[x]:
                if y not in seen and y not in on:
                    seen.add(y)
                    todo.append(y)
        return len(seen) - 1

    for n, users in net_els.items():
        on = [h for h in users if h in stage]
        if len(on) < 3:
            continue
        # the block the bus runs on through is not one of its drops, even
        # when it has as many pins as they do (the board beside two NAND
        # package models)
        far = dict((h, beyond(h, set(on))) for h in on)
        top = max(far.values())
        if top and [far[h] for h in on].count(top) == 1:
            on = [h for h in on if far[h] != top]
        for h in on:
            peers = [x for x in on if x != h and alike_hubs(h, x)]
            if peers:
                low = min(stage[x] for x in peers + [h])
                for x in peers + [h]:
                    stage[x] = low

    # a dead end whose siblings carry on is a branch, not a stage: the die
    # on a rank of a fly-by hangs off the rank while the bus goes on to the
    # next one.  Dead ends whose siblings are all dead ends too (the dies of
    # a 1P4P) are the end of the chain and stay a stage
    def dead_end(h):
        return h not in start and len(adj[h]) == 1

    def alike(x, y):
        # the same model, or as many signal pins: one rank's RDL and the
        # next one's, not a die beside the next board segment
        return alike_hubs(x, y)

    for h in list(stage):
        p = parent.get(h)
        if p is None or not dead_end(h):
            continue
        siblings = [c for c in adj[p] if parent.get(c) == p and c != h]
        going_on = [c for c in siblings if not dead_end(c)]
        # a dead end like the sibling that goes on is that sibling's peer -
        # the ranks of a read, where only rank 1 has the driver behind it -
        # and stays on the stage with it; one unlike it hangs off the chain
        if going_on and not any(alike(h, c) for c in going_on):
            a.branches.setdefault(p, []).append(h)
    # the last rank's die has nothing after it to carry on to, but it is the
    # same kind of thing as the dies already found hanging off the others
    branch_kinds = set(kind_of(h) for v in a.branches.values() for h in v)
    for h in list(stage):
        p = parent.get(h)
        if p is None or not dead_end(h) or kind_of(h) not in branch_kinds:
            continue
        if h not in a.branches.get(p, []):
            a.branches.setdefault(p, []).append(h)
    on_chain = dict((h, i) for h, i in stage.items()
                    if not any(h in v for v in a.branches.values()))
    if on_chain:
        a.stages = [[h for h in hubs if on_chain.get(h) == i]
                    for i in range(max(on_chain.values()) + 1)]
        a.stages = [st for st in a.stages if st]
    stage_no = {}
    for i, st in enumerate(a.stages):
        for h in st:
            stage_no[h] = i + 1
    for p, kids in a.branches.items():
        for h in kids:
            stage_no[h] = stage_no.get(p)
    a.unstaged = [h for h in hubs if h not in stage]

    # -- groups: the pieces of the most split stage
    split = max(a.stages, key=len) if a.stages else []
    if len(split) > 1:
        idx = a.stages.index(split)
        before, after = set(), set()
        for h, n in stage_no.items():
            if n is not None and n < idx + 1:
                before |= els[h]
            elif n is not None and n > idx + 1:
                after |= els[h]
        for piece in split:
            nets = sorted(els[piece])
            # lanes, not pins: a piece a signal passes through has an in
            # and an out net for it; count the side facing the driver, or
            # the far side for a piece only the next stage reaches; the
            # first stage has nothing in front, so all its nets count
            lanes = (len([n for n in nets if n in before])
                     or (idx and len([n for n in nets if n in after]))
                     or len(nets))
            a.groups.append({"piece": piece, "stage": idx + 1,
                             "lanes": lanes, "label": _label(nets)})

    # -- lane shapes: what each small part is made of, which stages it
    # touches, and whether it drives
    shapes = OrderedDict()
    for part in parts:
        kinds = Counter()
        for m in part["members"]:
            el = by_name[m]
            kinds[(el.subckt if el.kind == "X" else None) or el.kind] += 1
        reach = tuple(sorted(set(stage_no[h] for h in part["hubs"]
                                 if stage_no.get(h) is not None)))
        key = (tuple(sorted(kinds.items())), reach, drives(part))
        entry = shapes.setdefault(key, {"members": [], "kinds": kinds,
                                        "reach": reach, "drives": key[2]})
        entry["members"].append(part["members"])

    # -- a repeated lane at either end of the chain is a stage of its own:
    # the IO called out bit by bit, eight or nine of the same block, hung
    # off the first or the last hub and nothing else.  Too small to be a
    # hub, but it is the column the chain starts or ends in
    n = len(a.stages)
    front, back = [], []
    for entry in shapes.values():
        blocks = [[m for m in members if by_name[m].kind in ("X", "B")]
                  for members in entry["members"]]
        if len(entry["members"]) < 2 or not all(blocks) or \
                len(entry["reach"]) != 1:
            continue
        at = entry["reach"][0]
        if at == 1 and (at != n or entry["drives"]):
            side = front
        elif at == n:
            side = back
        else:
            continue
        side.extend(m for bl in blocks for m in bl)
        entry["promoted"] = True
    # a lone driver beside them (the clock next to the CA drivers, its own
    # model so not one of the crowd) starts the chain from the same column
    for entry in shapes.values():
        blocks = [m for members in entry["members"] for m in members
                  if by_name[m].kind in ("X", "B")]
        if entry.get("promoted") or len(entry["members"]) != 1 or \
                not blocks or len(entry["reach"]) != 1:
            continue
        at = entry["reach"][0]
        if front and at == 1 and entry["drives"]:
            front.extend(blocks)
        elif back and at == n and entry["drives"]:
            back.extend(blocks)
        else:
            continue
        entry["promoted"] = True
    order = dict((el.name, i) for i, el in enumerate(deck.elements))
    if front:
        a.stages.insert(0, sorted(front, key=order.get))
        a.lane_stages.append(1)
        for g in a.groups:
            g["stage"] += 1
    if back:
        a.stages.append(sorted(back, key=order.get))
        a.lane_stages.append(len(a.stages))
    shift = 1 if front else 0

    rows = []
    for entry in shapes.values():
        if entry.get("promoted"):
            continue
        reach = [r + shift for r in entry["reach"]]
        if not reach:
            where = "no hub"
        elif len(reach) > 1:
            where = "between %d-%d" % (reach[0], reach[-1])
        elif entry["drives"]:
            where = "before %d" % reach[0]
        else:
            where = "after %d" % reach[0]
        shape = " + ".join("%s%s" % (name, " x%d" % k if k > 1 else "")
                           for name, k in sorted(entry["kinds"].items()))
        # a lone lane beside a crowd sitting in the same place, built from
        # the same model, is the one wired differently - the crowd counted
        # before any of it became a stage, or the odd one out would lose
        # what it differs from.  A lone lane of another model altogether
        # (the clock driver beside the CA drivers) is just another model
        place = (entry["reach"], entry["drives"])
        mine = _models(entry["kinds"])
        odd = len(entry["members"]) == 1 and bool(mine) and any(
            len(other["members"]) >= 3
            and (other["reach"], other["drives"]) == place
            and mine & _models(other["kinds"])
            for other in shapes.values() if other is not entry)
        rows.append({"shape": shape, "count": len(entry["members"]),
                     "where": where, "example": entry["members"][0][0],
                     "odd": odd})
    rows.sort(key=lambda r: (-r["count"], r["where"], r["shape"]))
    a.lanes = rows

    # where the stimulus is: one end, or both (a read: the controller sends
    # CA/CK, the memory sends DQ) - the stage order is the same either way
    drivers, named = Counter(), {}
    for entry in shapes.values():
        stim = sum(1 for members in entry["members"]
                   if any(is_stimulus(by_name[m]) for m in members))
        if not stim:
            continue
        if entry.get("promoted"):
            at = 1 if entry["reach"] and entry["reach"][0] == 1 and front \
                and set(m for ms in entry["members"] for m in ms
                        if by_name[m].kind in ("X", "B")) <= set(a.stages[0]) \
                else len(a.stages)
        elif entry["reach"]:
            at = entry["reach"][0] + shift
        else:
            continue
        drivers[at] += stim
        for members in entry["members"]:
            if any(is_stimulus(by_name[m]) for m in members):
                blocks = [m for m in members if by_name[m].kind in ("X", "B")]
                named.setdefault(at, []).extend(blocks or members[:1])
    a.drivers = dict(drivers)
    a.driver_names = named

    # -- where each element goes in a picture: a stage on a whole number,
    # what hangs between two stages on the half in between
    place = {}
    for i, st in enumerate(a.stages, 1):
        for h in st:
            place[h] = float(i)
    for p, kids in a.branches.items():
        for h in kids:
            if p in place:
                place[h] = place[p] + 0.5
    for entry in shapes.values():
        reach = [r + shift for r in entry["reach"]]
        for members in entry["members"]:
            if entry.get("promoted"):
                at = [place[m] for m in members if m in place]
                if not at:
                    continue
                side = -0.5 if at[0] == 1 else 0.5
                for m in members:
                    place.setdefault(m, at[0] + side)
                continue
            if not reach:
                continue
            if len(reach) > 1:
                at = reach[0] + 0.5
            else:
                at = reach[0] + (-0.5 if entry["drives"] else 0.5)
            for m in members:
                place.setdefault(m, at)
    a.place = place
    return a


def to_layout(deck, a):
    """A graph Layout with a column per stage, and one between two stages
    for what hangs there.  Elements the analysis left out (a DC source, the
    PDN off the chain) go beside what they connect to; rows are left for the
    drawing to order."""
    from . import graph as g
    pos = dict(a.place)
    ground = {"0", "gnd", "gnd!"}
    for _round in range(3):
        for el in deck.elements:
            if el.name in pos:
                continue
            near = sorted(pos[other.name]
                          for n in el.nodes if n not in ground
                          and n not in deck.globals
                          for other, _i in deck.net_users.get(n, ())
                          if other.name in pos)
            if near:
                pos[el.name] = near[len(near) // 2]
    slots = sorted(set(pos.values()))
    names = []
    for x in slots:
        if x == int(x) and 1 <= x <= len(a.stages):
            label = _names(a.stages[int(x) - 1])
            if len(label) > 40:
                label = label[:37] + "..."
            names.append("%d  %s" % (int(x), label))
        else:
            names.append("")
    col = dict((x, i) for i, x in enumerate(slots))
    order = dict((el.name, i) for i, el in enumerate(deck.elements))
    elements = dict((name, {"column": col[x], "row": order.get(name, 0)})
                    for name, x in pos.items())
    layout = g.Layout(names, elements)
    layout.pin_rows = False
    return layout


def _chain_between(adj, x, y):
    """True when x and y are the two ends of a chain: the hubs on the
    shortest path between them lead on nowhere else, so y is not a piece
    beside x but the far end."""
    common = adj[x] & adj[y]
    return all(len(adj[c]) <= 2 for c in common)


def _names(names):
    """Instance names, with runs that differ only by index folded:
    x_io_dq0 .. x_io_dq7, x_io_dqs0 -> x_io_dq[0:7], x_io_dqs0."""
    runs = OrderedDict()
    for name in names:
        stem, idx = graph_mod._stem(name)
        runs.setdefault(stem, []).append((idx, name))
    out = []
    for stem, members in runs.items():
        idxs = [i for i, _n in members if i is not None]
        if len(idxs) > 1 and len(idxs) == len(members):
            out.append("%s[%s]" % (stem, graph_mod._ranges(idxs)))
        else:
            out.extend(n for _i, n in members)
    return ", ".join(out)


def explain(deck, patterns, rails=graph_mod.DEFAULT_RAILS, limit=6):
    """Each port of the matching instances: its net, whether that net
    counts as signal (and if not, why), and what else sits on it.

    For finding out why two blocks came out neighbours, or not: a stage is
    only as right as the nets the blocks share.
    """
    signal = _signal_nets(deck, rails)
    out = []
    for el in deck.elements:
        if not _matches(patterns, el.name, el):
            continue
        sub = el.subckt if el.kind == "X" else el.kind
        out.append("%s  (%s)  %s" % (el.name, sub, el.where()))
        for i, net in enumerate(el.nodes):
            others = []
            for other, _idx in deck.net_users.get(net, []):
                if other is not el and other.name not in others:
                    others.append(other.name)
            more = len(others) - limit
            shown = ", ".join(others[:limit]) + (", +%d" % more
                                                 if more > 0 else "")
            why = signal.why_not(net) or "signal"
            out.append("  port %-3d %-24s %-34s %s"
                       % (i, net, why, shown or "(nothing else)"))
    if not out:
        return "no instance matches %s\n" % ", ".join(patterns)
    return "\n".join(out) + "\n"


def render(a, title=""):
    """The analysis as text for a person."""
    out = []
    if title:
        out.append(title)
    out.append("elements : %d with a signal pin; hubs have %d+ signal pins"
               % (a.elements, a.threshold))
    if not a.hubs:
        out.append("hubs     : none - a small deck; the automatic layout "
                   "needs no stages")
        return "\n".join(out) + "\n"
    if a.bias_nets:
        out.append("bias     : %d net(s) held by a DC source (supply, tied-off "
                   "pin), not counted as signal" % a.bias_nets)
    if a.drivers:
        out.append("drivers  : " + ", ".join(
            "%d at stage %d%s" % (n, st, " (%s)" % _names(a.driver_names[st])
                if n <= 3 and a.driver_names.get(st) else "")
            for st, n in sorted(a.drivers.items()))
            + ("  <- both ends drive" if len(a.drivers) > 1 else ""))
    why = {"sources": "the end the PWL/PULSE/... sources are on",
           "deck order": "no PWL/PULSE/... source at the top level: the "
                         "end written first; --tx sets it",
           "--tx": "given by --tx"}.get(a.direction, a.direction)
    out.append("stages   : %d, from the driver end (%s)"
               % (len(a.stages), why))
    for i, hubs in enumerate(a.stages, 1):
        note = "  <- %d pieces, stacked" % len(hubs) if len(hubs) > 1 else ""
        if i in a.lane_stages:
            note = "  <- %d repeated lane block(s), stacked" % len(hubs)
        kids = [k for h in hubs for k in a.branches.get(h, [])]
        if kids:
            note += "  (+ branch %s)" % ", ".join(kids)
        out.append("  %d  %s%s" % (i, _names(hubs), note))
    if a.unstaged:
        out.append("  ?  %s  <- no path from the driver end"
                   % ", ".join(a.unstaged))
    if a.groups:
        out.append("groups   : by the pieces of stage %d"
                   % a.groups[0]["stage"])
        for g in a.groups:
            out.append("  %-24s %3d lane(s)  %s"
                       % (g["piece"], g["lanes"], g["label"]))
    if a.lanes:
        out.append("lanes    : what hangs between and around the hubs")
        for r in a.lanes:
            mark = "  <- differs from the others here" if r["odd"] else ""
            out.append("  x%-4d %-36s %-13s e.g. %s%s"
                       % (r["count"], r["shape"][:36], r["where"],
                          r["example"], mark))
    return "\n".join(out) + "\n"
