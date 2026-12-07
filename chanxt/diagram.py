"""A drawing of how a model is put together: parts, connections, terminations.

One row per net: in a package + board model, ``DQ0`` runs die -> bga on the
package box, a wire to ball -> dram on the board box, all on one line.  Every
port that stays a port of the final model shows what the analysis does with
it (IN / OUT in the chosen scenario, the idle load, Z0, the termination
load), and a port that faces another part but is not connected to it is
drawn in red: it is analysed as an open end of the model, which is rarely
what was meant.

:func:`build` returns plain geometry; the GUI draws it with Qt and
:func:`to_svg` writes it as a stand-alone SVG.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .project import DIR_IN, DIR_OUT, ROLE_TERM, Project, Scenario
from .units import name_matcher, natural_key

ROW_H = 18.0
CHAR_W = 6.7  # an 11 px sans-serif character, roughly
TOP = 78.0
BAND_GAP = 6.0

COLORS = {
    "in": "#2e7d32",
    "out": "#1f5fbf",
    "idle": "#7b4fa0",
    "quiet": "#7d8492",
    "term": "#8c5a2b",
    "nonet": "#c46a00",
    "dangling": "#d62728",
    "wire": "#8a93a3",
    "signal": "#3c4454",
}


@dataclass
class DBox:
    x: float
    y: float
    w: float
    h: float
    title: str
    sub: str = ""


@dataclass
class DGroup:
    """A connected model used as a part: a dashed frame around its pieces."""

    x: float
    y: float
    w: float
    h: float
    title: str


@dataclass
class DPort:
    part: int
    name: str  # name in its part
    final: str  # name in the joined model ("" when connected)
    net: str
    side: str  # side token from the name
    edge: str  # "L" / "R" side of its box
    x: float
    y: float
    status: str  # "connected", "end" (a port of the model), "dangling"
    kind: str  # key of COLORS for its treatment
    text: str  # treatment, written next to a free end
    tip: str


@dataclass
class DWire:
    x1: float
    y1: float
    x2: float
    y2: float
    tip: str


@dataclass
class Diagram:
    width: float
    height: float
    boxes: List[DBox] = field(default_factory=list)
    groups: List[DGroup] = field(default_factory=list)
    ports: List[DPort] = field(default_factory=list)
    wires: List[DWire] = field(default_factory=list)
    bands: List[Tuple[float, float]] = field(default_factory=list)  # (y, h) of every other net
    title: str = ""
    summary: str = ""
    counts: Dict[str, int] = field(default_factory=dict)


# ----------------------------------------------------------------------
# what happens to a port of the final model
# ----------------------------------------------------------------------


def treatment(project: Project, name: str, net: str, scen: Optional[Scenario],
              active: set, model: str = "") -> Tuple[str, str]:
    """(colour key, text) for a port of the analysed model, as the analysis treats it."""
    if project.role_of_port(name, model) == ROLE_TERM:
        return "term", project.load_of_port(name, model).describe()
    if not net:
        return "nonet", "signal, no net: Z0"
    if scen is None:
        return "signal", "signal"
    d = project.dir_of(scen, name, model)
    if d == DIR_IN:
        return "in", "IN"
    if d == DIR_OUT:
        return "out", "OUT"
    if net in active:
        return "idle", "idle: " + scen.idle.describe()
    return "quiet", "quiet: Z0"


# ----------------------------------------------------------------------
# layout
# ----------------------------------------------------------------------


def find_matcher_text(text: str):
    """A plain word matches as a substring (any case); globs and re: as usual."""
    text = (text or "").strip()
    if text and not text.lower().startswith("re:") and not any(c in text for c in "*?[,"):
        low = text.lower()
        return lambda name: low in (name or "").lower()
    return name_matcher(text)


class _UF:
    def __init__(self) -> None:
        self.p: Dict[tuple, tuple] = {}

    def find(self, a):
        self.p.setdefault(a, a)
        while self.p[a] != a:
            self.p[a] = self.p[self.p[a]]
            a = self.p[a]
        return a

    def union(self, a, b) -> None:
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[rb] = ra


def build(project: Project, parts: Sequence[str], port_lists: Sequence[Sequence[Tuple[str, str, str]]],
          links: Sequence[Sequence[str]], scenario: Optional[Scenario] = None,
          final_nets: Optional[Dict[str, Tuple[str, str]]] = None, pattern: str = "",
          title: str = "", model: str = "",
          final_names: Optional[Dict[Tuple[str, str], str]] = None,
          frames: Sequence[Tuple[str, Sequence[str]]] = ()) -> Diagram:
    """Lay out ``parts`` (aliases) with their ports (name, net, side) and ``links``.

    ``final_nets`` gives (net, side) of each port of the joined model by its
    final name, when that model exists; otherwise the parts' own mapping is
    used.  ``pattern`` keeps only the nets with a port matching it.
    ``model`` is the alias whose own settings apply (besides the shared ones).
    ``final_names`` gives the joined model's name of each surviving (part,
    port) when the parts are the pieces of nested connected models;
    ``frames`` frames those nested models (alias, their parts).
    """
    n_parts = len(parts)
    pidx = {a: i for i, a in enumerate(parts)}
    partner: Dict[tuple, tuple] = {}
    for a, pa, b, pb in links:
        if a in pidx and b in pidx:
            partner[(pidx[a], pa)] = (pidx[b], pb)
            partner[(pidx[b], pb)] = (pidx[a], pa)
    info: Dict[tuple, Tuple[str, str]] = {}
    order: Dict[tuple, int] = {}
    for i, plist in enumerate(port_lists):
        for k, (name, net, side) in enumerate(plist):
            info[(i, name)] = (net, side)
            order[(i, name)] = k

    # final names: ports left unconnected, a repeated name gets ~alias (as join does)
    free = [(i, name) for i, plist in enumerate(port_lists) for name, _, _ in plist
            if (i, name) not in partner]
    if final_names is not None:
        final = {(i, n): final_names.get((parts[i], n), n) for i, n in free}
    elif n_parts > 1:
        count: Dict[str, int] = {}
        for _, name in free:
            count[name] = count.get(name, 0) + 1
        final = {(i, n): (f"{n}~{parts[i]}" if count[n] > 1 else n) for i, n in free}
    else:
        final = {(i, n): n for i, n in free}

    def net_of_final(key) -> Tuple[str, str]:
        if final_nets is not None and final.get(key) in final_nets:
            return final_nets[final[key]]
        return info[key]

    # nets active in the scenario (one of their ports is IN)
    active = set()
    if scenario is not None:
        for key in free:
            if project.dir_of(scenario, final[key], model) == DIR_IN:
                active.add(net_of_final(key)[0])

    # which edge of its box each port sits on
    l_tok = [set() for _ in parts]
    r_tok = [set() for _ in parts]
    edge: Dict[tuple, str] = {}
    for (i, name), (j, _) in partner.items():
        e = "R" if j > i else "L"
        edge[(i, name)] = e
        (r_tok if e == "R" else l_tok)[i].add(info[(i, name)][1])
    first_side: Dict[int, str] = {}
    for i, plist in enumerate(port_lists):
        for name, net, side in plist:
            if (i, name) in edge:
                continue
            if side and side in r_tok[i] and side not in l_tok[i]:
                e = "R"
            elif side and side in l_tok[i]:
                e = "L"
            elif n_parts == 1:
                first = first_side.setdefault(i, side)
                e = "L" if side == first else "R"
            else:
                e = "L" if i == 0 else "R"
            edge[(i, name)] = e

    # rows: a net's ports in a part, joined across parts by the connections
    uf = _UF()
    by_net: Dict[str, tuple] = {}
    for key, (net, _) in info.items():
        uf.find(key)
        if net:  # the same net shares a row in every part, wired or not
            head = by_net.setdefault(net.lower(), key)
            uf.union(head, key)
    for a, b in partner.items():
        uf.union(a, b)
    groups: Dict[tuple, List[tuple]] = {}
    for key in info:
        groups.setdefault(uf.find(key), []).append(key)
    match = find_matcher_text(pattern)

    def gkey(keys):
        k0 = min(keys, key=lambda k: (k[0], order[k]))
        return natural_key(info[k0][0] or k0[1])

    comps = [g for g in groups.values()
             if not pattern or any(match(k[1]) or match(info[k][0]) for k in g)]
    comps.sort(key=gkey)

    # rows inside a group: each (part, edge) column in order; a left column
    # follows its partners' rows so wires run straight
    slot: Dict[tuple, int] = {}
    heights = []
    for g in comps:
        rows_used = 0
        for i in range(n_parts):
            for e in ("L", "R"):
                col = [k for k in g if k[0] == i and edge[k] == e]
                if e == "L":
                    col.sort(key=lambda k: (slot.get(partner[k], 10 ** 6) if k in partner else 10 ** 6,
                                            natural_key(k[1])))
                else:
                    col.sort(key=lambda k: natural_key(k[1]))
                taken = set()
                for k in col:
                    want = slot.get(partner[k]) if k in partner else None
                    r = want if want is not None and want not in taken else 0
                    while r in taken:
                        r += 1
                    slot[k] = r
                    taken.add(r)
                rows_used = max(rows_used, max(taken) + 1 if taken else 0)
        heights.append(max(1, rows_used))

    # widths
    def tw(s: str) -> float:
        return len(s) * CHAR_W

    kept = {k for g in comps for k in g}
    status: Dict[tuple, Tuple[str, str, str]] = {}
    for key in kept:
        if key in partner:
            status[key] = ("connected", "", "")
            continue
        net, _ = net_of_final(key)
        kind, text = treatment(project, final[key], net, scenario, active, model)
        faces = (edge[key] == "R" and key[0] < n_parts - 1) or (edge[key] == "L" and key[0] > 0)
        if faces:
            status[key] = ("dangling", "dangling", "not connected → " + text)
        else:
            status[key] = ("end", kind, text)
    name_w = [[0.0, 0.0] for _ in parts]
    note_w = [[0.0, 0.0] for _ in parts]
    for key in kept:
        i, e = key[0], 0 if edge[key] == "L" else 1
        name_w[i][e] = max(name_w[i][e], tw(key[1]))
        note_w[i][e] = max(note_w[i][e], tw(status[key][2]))
    box_w = [max(150.0, name_w[i][0] + name_w[i][1] + 46) for i in range(n_parts)]
    left = max(40.0, note_w[0][0] + 30)
    xs = []
    x = left
    for i in range(n_parts):
        xs.append(x)
        if i < n_parts - 1:
            gap = max(120.0, note_w[i][1] + note_w[i + 1][0] + 50)
            x += box_w[i] + gap
    right_pad = max(40.0, note_w[-1][1] + 30) if n_parts else 40.0
    width = xs[-1] + box_w[-1] + right_pad if n_parts else 200.0

    d = Diagram(width=width, height=0, title=title)
    top = TOP + (26.0 if frames else 0.0)
    y = top
    band_y = []
    tops = []
    for g, h in zip(comps, heights):
        tops.append(y)
        band_y.append((y - BAND_GAP / 2, h * ROW_H + BAND_GAP))
        y += h * ROW_H + BAND_GAP
    bottom = y
    d.bands = band_y[1::2]
    for i, alias in enumerate(parts):
        d.boxes.append(DBox(xs[i], top - 8, box_w[i], max(bottom - top + 10, 30), alias,
                            f"{len(port_lists[i])} ports"))
    for g_alias, members in frames:
        idx = [pidx[m] for m in members if m in pidx]
        if not idx:
            continue
        depth = sum(1 for _, other in frames if set(members) < set(other))
        pad = 12.0 + 6.0 * depth
        x0 = xs[min(idx)] - pad
        x1 = xs[max(idx)] + box_w[max(idx)] + pad
        d.groups.append(DGroup(x0, top - 30 - 4 * depth, x1 - x0,
                               bottom - top + 42 + 8 * depth, g_alias))
    pos: Dict[tuple, Tuple[float, float]] = {}
    for g, top in zip(comps, tops):
        for key in sorted(g, key=lambda k: (k[0], order[k])):
            i = key[0]
            yy = top + slot[key] * ROW_H + ROW_H / 2
            xx = xs[i] if edge[key] == "L" else xs[i] + box_w[i]
            pos[key] = (xx, yy)
            net, side = info[key]
            st, kind, text = status[key]
            tip = f"{parts[i]} : {key[1]}\nnet {net or '-'}   side {side or '-'}"
            if key in partner:
                j, pn = partner[key]
                tip += f"\nconnected to {parts[j]} : {pn}"
            else:
                tip += f"\nport of the model: {final[key]}\n{text}"
            d.ports.append(DPort(i, key[1], final.get(key, ""), net, side, edge[key], xx, yy,
                                 st, kind, text, tip))
    seen = set()
    for a, b in partner.items():
        if a in pos and b in pos and (b, a) not in seen:
            seen.add((a, b))
            (x1, y1), (x2, y2) = pos[a], pos[b]
            if x1 > x2:
                (x1, y1), (x2, y2) = (x2, y2), (x1, y1)
            d.wires.append(DWire(x1, y1, x2, y2, f"{parts[a[0]]}:{a[1]}  —  {parts[b[0]]}:{b[1]}"))
    d.height = bottom + 24
    n_dang = sum(1 for p in d.ports if p.status == "dangling")
    n_end = sum(1 for p in d.ports if p.status == "end")
    d.counts = {"nets": len(comps), "connections": len(seen), "ports": n_end, "dangling": n_dang}
    d.summary = (f"{len(comps)} net row(s) · {len(seen)} connection(s) · {n_end} model port(s)"
                 + (f" · {n_dang} facing another part but NOT connected" if n_dang else ""))
    return d


def ports_of(project: Project, alias: str, networks) -> List[Tuple[str, str, str]]:
    """(name, net, side) of every port of model ``alias``."""
    spec = next((m for m in project.models if m.alias == alias), None)
    net = networks.get(alias)
    if spec is None or net is None:
        return []
    out = []
    for i, name in enumerate(net.port_names):
        pm = spec.ports[i] if i < len(spec.ports) else None
        out.append((name, pm.net if pm else "", pm.loc if pm else ""))
    return out


def for_model(project: Project, networks, alias: str, scenario: Optional[Scenario] = None,
              pattern: str = "", links: Optional[Sequence[Sequence[str]]] = None,
              parts: Optional[Sequence[str]] = None) -> Diagram:
    """The diagram of model ``alias``: its parts and connections when it is a
    connected model (or ``parts`` / ``links`` given, for a preview)."""
    spec = next((m for m in project.models if m.alias == alias), None)
    final_nets = None
    if parts is None:
        if spec is not None and spec.combined:
            parts, links = list(spec.parts), [list(x) for x in spec.links]
            net = networks.get(alias)
            if net is not None and len(spec.ports) == net.nports:
                final_nets = {n: (pm.net, pm.loc) for n, pm in zip(net.port_names, spec.ports)}
        else:
            parts, links = [alias], []
    lists = [ports_of(project, a, networks) for a in parts]
    final_names, groups = None, []
    if links is not None and len(parts) > 1:
        # a part that is itself a connected model: draw its pieces, framed
        from .project import ModelSpec

        specs = {m.alias: m for m in project.models}
        if any(specs.get(a) is not None and specs[a].combined for a in parts):
            whole = spec if (spec is not None and spec.combined and list(spec.parts) == list(parts)) \
                else ModelSpec(path="", alias=alias, parts=list(parts), links=[list(x) for x in links])
            leaves, all_links, finals, groups = project.flatten(whole)
            parts, links, final_names = leaves, all_links, finals
            lists = [ports_of(project, a, networks) for a in parts]
    title = alias + (f" = {' + '.join(parts)}" if len(parts) > 1 else "")
    return build(project, parts, lists, links or [], scenario, final_nets, pattern, title, alias,
                 final_names, groups)


# ----------------------------------------------------------------------
# SVG
# ----------------------------------------------------------------------


def _esc(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            .replace('"', "&quot;"))


def to_svg(d: Diagram) -> str:
    w, h = int(d.width + 1), int(d.height + 1)
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" '
           f'viewBox="0 0 {w} {h}" font-family="Segoe UI, Arial, sans-serif" font-size="11">',
           f'<rect width="{w}" height="{h}" fill="#ffffff"/>',
           f'<text x="12" y="20" font-size="14" font-weight="600" fill="#1d2330">{_esc(d.title)}</text>',
           f'<text x="12" y="36" fill="#5d6677">{_esc(d.summary)}</text>']
    for y, bh in d.bands:
        out.append(f'<rect x="0" y="{y:.1f}" width="{w}" height="{bh:.1f}" fill="#f3f5f8"/>')
    for g in d.groups:
        out.append(f'<rect x="{g.x:.1f}" y="{g.y:.1f}" width="{g.w:.1f}" height="{g.h:.1f}" fill="none" '
                   'stroke="#1f5fbf" stroke-width="1.2" stroke-dasharray="6 4" rx="8"/>')
        out.append(f'<text x="{g.x + 8:.1f}" y="{g.y - 5:.1f}" fill="#1f5fbf" font-weight="600">'
                   f'{_esc(g.title)}</text>')
    for b in d.boxes:
        out.append(f'<rect x="{b.x:.1f}" y="{b.y:.1f}" width="{b.w:.1f}" height="{b.h:.1f}" '
                   'fill="none" stroke="#4a5568" stroke-width="1.5" rx="4"/>')
        out.append(f'<text x="{b.x + b.w / 2:.1f}" y="{b.y - 6:.1f}" text-anchor="middle" '
                   f'font-weight="600" fill="#1d2330">{_esc(b.title)} '
                   f'<tspan fill="#7d8492" font-weight="400">({_esc(b.sub)})</tspan></text>')
    for wre in d.wires:
        out.append(f'<line x1="{wre.x1:.1f}" y1="{wre.y1:.1f}" x2="{wre.x2:.1f}" y2="{wre.y2:.1f}" '
                   f'stroke="{COLORS["wire"]}" stroke-width="1.2"><title>{_esc(wre.tip)}</title></line>')
    for p in d.ports:
        inside = 6 if p.edge == "L" else -6
        anchor = "start" if p.edge == "L" else "end"
        col = COLORS["dangling"] if p.status == "dangling" else "#1d2330"
        out.append(f'<text x="{p.x + inside:.1f}" y="{p.y + 4:.1f}" text-anchor="{anchor}" '
                   f'fill="{col}"><title>{_esc(p.tip)}</title>{_esc(p.name)}</text>')
        c = COLORS[p.kind] if p.status != "connected" else COLORS["wire"]
        out.append(f'<rect x="{p.x - 3:.1f}" y="{p.y - 3:.1f}" width="6" height="6" fill="{c}"/>')
        if p.status != "connected":
            out_x = p.x - 14 if p.edge == "L" else p.x + 14
            out.append(f'<line x1="{p.x:.1f}" y1="{p.y:.1f}" x2="{out_x:.1f}" y2="{p.y:.1f}" '
                       f'stroke="{c}" stroke-width="1.2"/>')
            tx = out_x - 4 if p.edge == "L" else out_x + 4
            out.append(f'<text x="{tx:.1f}" y="{p.y + 4:.1f}" '
                       f'text-anchor="{"end" if p.edge == "L" else "start"}" fill="{c}">'
                       f'{_esc(p.text)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"
