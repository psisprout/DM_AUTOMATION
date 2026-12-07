"""The project: everything the user sets up, saved and loaded as JSON.

Setup is done per **port name**, the names the user sees in the file:

* role     - is the port analysed (``signal``) or loaded (``term``)?
* IN / OUT - per scenario, which signal ports drive and which receive.
* load     - what a termination port is tied to (short, open, R ...).

Behind that, each port name is split into a net and a side (``DQ0_SoC`` ->
DQ0 at SoC) so that the IN and OUT ports of one net pair up, and so that
crosstalk can be told NEXT (same side) from FEXT.  Nothing else is read from
the names: no groups, no tags.
"""

from __future__ import annotations

import copy
import json
import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

FORMAT_VERSION = 2

ROLE_SIGNAL = "signal"
ROLE_TERM = "term"
ROLE_LABELS = {ROLE_SIGNAL: "Signal", ROLE_TERM: "Termination"}
DIR_IN, DIR_OUT = "in", "out"
DIR_LABELS = {DIR_IN: "IN", DIR_OUT: "OUT", "": ""}

#: termination types; "signal" keeps the port, "z0" leaves it at its
#: reference impedance (i.e. drops it), the rest load it
TERM_TYPES = ("signal", "z0", "short", "open", "r", "l", "c", "rc_series", "rc_parallel")
#: what a termination port can be set to
LOAD_TYPES = TERM_TYPES[1:]
TERM_LABELS = {
    "signal": "Signal (analyse)",
    "z0": "Z0 (reference load)",
    "short": "Short to GND",
    "open": "Open",
    "r": "R",
    "l": "L",
    "c": "C",
    "rc_series": "R + C in series",
    "rc_parallel": "R || C",
}
#: which value fields each type uses
TERM_FIELDS = {
    "signal": (), "z0": (), "short": (), "open": (),
    "r": ("r",), "l": ("l",), "c": ("c",),
    "rc_series": ("r", "c"), "rc_parallel": ("r", "c"),
}

#: port names that start out as terminations, and the load they get
DEFAULT_LOAD_RULES: List[Tuple[str, str]] = [
    (r"(?<![A-Z0-9])(VDD|VSS|VCC|GND|PWR|VREF|VIN)", "short"),
    (r"(?<![A-Z0-9])(NC|UNUSED|DUMMY)(?![A-Z])", "open"),
]

NAME_RULES = {
    "NET_LOC": r"^(?P<net>.+)[_.:@](?P<loc>[^_.:@]+)$",
    "LOC_NET": r"^(?P<loc>[^_.:@]+)[_.:@](?P<net>.+)$",
    "NET": r"^(?P<net>.+)$",
}
NAME_RULE_HELP = {
    "NET_LOC": "last token is the side (DQ0_SoC, WCK0_t_DRAM)",
    "LOC_NET": "first token is the side (U1_DQ0)",
    "NET": "name is the net only; set sides by position",
}

# --------------------------------------------------------------------------
# records
# --------------------------------------------------------------------------


@dataclass
class PortMap:
    net: str = ""
    loc: str = ""


@dataclass
class ModelSpec:
    path: str
    alias: str
    ports: list[PortMap] = field(default_factory=list)
    name_rule: str = "auto"  # key of NAME_RULES, "auto" or "custom"
    name_regex: str = ""  # used when name_rule == "custom"
    port_names: list[str] = field(default_factory=list)  # as read from the file
    #: a model made by connecting other models: their aliases (the first sets the
    #: frequency points and reference impedance) and the connections, each
    #: [alias_a, port_a, alias_b, port_b]; ``path`` is empty unless saved as .sNp
    parts: list[str] = field(default_factory=list)
    links: list[list[str]] = field(default_factory=list)
    #: analysed (tabs 1-5); a part used only inside a connected model can be off
    analyse: bool = True

    @property
    def combined(self) -> bool:
        return bool(self.parts)


@dataclass
class TermRule:
    """A load: type plus the values that type uses."""

    scope: str = "port"
    name: str = ""
    loc: str = "*"
    type: str = "z0"
    r: float = 0.0
    l: float = 0.0
    c: float = 0.0

    def describe(self) -> str:
        from .units import fmt_si

        vals = [f"{k.upper()}={fmt_si(getattr(self, k))}" for k in TERM_FIELDS[self.type]]
        return TERM_LABELS[self.type] + (" " + " ".join(vals) if vals else "")

    def signature(self) -> tuple:
        return (self.type,) + tuple(getattr(self, k) for k in TERM_FIELDS[self.type])


@dataclass
class Scenario:
    name: str
    #: port name -> "in" / "out"; a signal port not listed is neither
    ports: Dict[str, str] = field(default_factory=dict)
    #: load on a signal port that is neither IN nor OUT while its net is active
    #: (the idle drop of a multi-drop bus)
    idle: TermRule = field(default_factory=lambda: TermRule(type="z0"))
    #: still the automatic "first side drives" filling, untouched by the user
    auto: bool = False
    #: model alias -> port -> "in" / "out" / "" (neither): one model's own
    #: setting, over ``ports`` (which every model shares)
    model_ports: Dict[str, Dict[str, str]] = field(default_factory=dict)


@dataclass
class Project:
    models: list[ModelSpec] = field(default_factory=list)
    loc_alias: Dict[str, str] = field(default_factory=dict)
    locations: list[str] = field(default_factory=list)
    port_role: Dict[str, str] = field(default_factory=dict)  # set by hand
    port_load: Dict[str, TermRule] = field(default_factory=dict)  # set by hand
    #: one model's own role / load of a port, over the shared ones above
    model_role: Dict[str, Dict[str, str]] = field(default_factory=dict)
    model_load: Dict[str, Dict[str, TermRule]] = field(default_factory=dict)
    scenarios: list[Scenario] = field(default_factory=list)
    default_gbps: float = 8.533
    net_gbps: Dict[str, float] = field(default_factory=dict)  # nets at another speed
    presets: Dict[str, dict] = field(default_factory=dict)
    plot: Dict[str, object] = field(default_factory=dict)
    tdr: Dict[str, object] = field(default_factory=dict)  # TdrSettings.to_dict()
    path: str = ""  # where it was loaded from / saved to (not serialized)

    def __post_init__(self) -> None:
        self._rx_cache: Dict[str, object] = {}

    def _rx(self, pattern: str):
        rx = self._rx_cache.get(pattern)
        if rx is None:
            rx = re.compile(pattern, re.I)
            self._rx_cache[pattern] = rx
        return rx

    # -- ports -----------------------------------------------------------

    def ports(self):
        """(model, index, name, net, side) for every port of every model."""
        for m in self.models:
            if not m.analyse:
                continue
            names = m.port_names or [f"P{i + 1}" for i in range(len(m.ports))]
            for i, pm in enumerate(m.ports):
                yield m, i, names[i] if i < len(names) else f"P{i + 1}", pm.net, pm.loc

    def port_names(self, model: str = "") -> list[str]:
        """Every port name once, in file order of the first model that has it
        (only ``model``'s ports when given)."""
        out, seen = [], set()
        for m, _, name, _, _ in self.ports():
            if model and m.alias != model:
                continue
            if name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def default_load_type(self, port: str) -> Optional[str]:
        for pattern, kind in DEFAULT_LOAD_RULES:
            if self._rx(pattern).search(port):
                return kind
        return None

    # Every setting below has two levels: shared by all models (keyed by
    # port name), and ``model``'s own, which wins for that model.  Passing
    # model="" reads / writes the shared level.

    def role_of_port(self, port: str, model: str = "") -> str:
        own = self.model_role.get(model, {}).get(port) if model else None
        if own in (ROLE_SIGNAL, ROLE_TERM):
            return own
        manual = self.port_role.get(port)
        if manual in (ROLE_SIGNAL, ROLE_TERM):
            return manual
        return ROLE_TERM if self.default_load_type(port) else ROLE_SIGNAL

    def set_port_role(self, port: str, role: str, model: str = "") -> None:
        if model:
            own = self.model_role.setdefault(model, {})
            own.pop(port, None)
            if role != self.role_of_port(port):
                own[port] = role
            if not own:
                self.model_role.pop(model, None)
            return
        default = ROLE_TERM if self.default_load_type(port) else ROLE_SIGNAL
        if role == default:
            self.port_role.pop(port, None)
        else:
            self.port_role[port] = role

    def load_of_port(self, port: str, model: str = "") -> TermRule:
        """The load of a termination port (Z0 when nothing says otherwise)."""
        own = self.model_load.get(model, {}).get(port) if model else None
        if own is not None:
            return own
        rule = self.port_load.get(port)
        if rule is not None:
            return rule
        return TermRule(type=self.default_load_type(port) or "z0")

    def set_port_load(self, port: str, rule: TermRule, model: str = "") -> None:
        copy_ = TermRule(type=rule.type, r=rule.r, l=rule.l, c=rule.c)
        if model:
            self.model_load.setdefault(model, {})[port] = copy_
        else:
            self.port_load[port] = copy_

    def clear_port_load(self, port: str, model: str = "") -> None:
        if model:
            own = self.model_load.get(model, {})
            own.pop(port, None)
            if not own:
                self.model_load.pop(model, None)
        else:
            self.port_load.pop(port, None)

    def clear_port_role(self, port: str, model: str) -> None:
        """``model`` follows the shared role of ``port`` again."""
        own = self.model_role.get(model, {})
        own.pop(port, None)
        if not own:
            self.model_role.pop(model, None)

    def own_role(self, port: str, model: str) -> bool:
        """``model`` sets this port's role itself."""
        return port in self.model_role.get(model, {})

    def own_load(self, port: str, model: str) -> bool:
        return port in self.model_load.get(model, {})

    def models_with_own(self, port: str) -> list[str]:
        """Models that set anything of this port themselves."""
        out = [a for a, d in self.model_role.items() if port in d]
        out += [a for a, d in self.model_load.items() if port in d and a not in out]
        for s in self.scenarios:
            out += [a for a, d in s.model_ports.items() if port in d and a not in out]
        return out

    def port_info(self, port: str, model: str = "") -> Tuple[str, str]:
        """(net, side) of a port name, from ``model`` or the first model that has it."""
        for m, _, name, net, loc in self.ports():
            if name == port and (not model or m.alias == model):
                return net, loc
        return "", ""

    def drop_model_settings(self, model: str) -> None:
        self.model_role.pop(model, None)
        self.model_load.pop(model, None)
        for s in self.scenarios:
            s.model_ports.pop(model, None)

    def rename_model_settings(self, old: str, new: str) -> None:
        for d in [self.model_role, self.model_load] + [s.model_ports for s in self.scenarios]:
            if old in d:
                d[new] = d.pop(old)

    # -- nets ------------------------------------------------------------

    def signal_nets(self, model: str = "") -> Dict[str, Dict[str, List[str]]]:
        """net -> side -> port names, over the signal ports of every model (or ``model``)."""
        out: Dict[str, Dict[str, List[str]]] = {}
        for m, _, name, net, loc in self.ports():
            if model and m.alias != model:
                continue
            if net and self.role_of_port(name, m.alias) == ROLE_SIGNAL:
                names = out.setdefault(net, {}).setdefault(loc, [])
                if name not in names:
                    names.append(name)
        return out

    def all_nets(self) -> list[str]:
        """Nets of the signal ports."""
        from .units import natural_key

        return sorted(self.signal_nets(), key=natural_key)

    def sync_locations(self) -> None:
        """Keep ``locations`` (sides of signal ports) in the user's order."""
        used = []
        for m, _, name, net, loc in self.ports():
            if loc and net and loc not in used and self.role_of_port(name, m.alias) == ROLE_SIGNAL:
                used.append(loc)
        kept = [x for x in self.locations if x in used]
        self.locations = kept + [x for x in used if x not in kept]

    # -- speed ---------------------------------------------------------

    def gbps_of(self, net: str) -> float:
        return float(self.net_gbps.get(net, self.default_gbps))

    def nyquist_hz(self, net: str) -> float:
        return self.gbps_of(net) * 1e9 / 2.0

    # -- scenarios -------------------------------------------------------

    def scenario(self, name: str) -> Optional[Scenario]:
        for s in self.scenarios:
            if s.name == name:
                return s
        return None

    def dir_of(self, scenario: Scenario, port: str, model: str = "") -> str:
        """"in", "out" or "" for ``port`` of ``model`` in ``scenario``."""
        own = scenario.model_ports.get(model, {}) if model else {}
        if port in own:
            return own[port]
        return scenario.ports.get(port, "")

    def set_port_dir(self, scenario: Scenario, port: str, direction: str, model: str = "") -> None:
        direction = direction if direction in (DIR_IN, DIR_OUT) else ""
        if model:
            own = scenario.model_ports.setdefault(model, {})
            own.pop(port, None)
            if direction != scenario.ports.get(port, ""):
                own[port] = direction
            if not own:
                scenario.model_ports.pop(model, None)
        elif direction:
            scenario.ports[port] = direction
        else:
            scenario.ports.pop(port, None)
        scenario.auto = False

    def own_dir(self, scenario: Scenario, port: str, model: str) -> bool:
        return port in scenario.model_ports.get(model, {})

    def clear_port_dir(self, scenario: Scenario, port: str, model: str) -> None:
        own = scenario.model_ports.get(model, {})
        own.pop(port, None)
        if not own:
            scenario.model_ports.pop(model, None)

    def fill_by_side(self, scenario: Scenario) -> None:
        """Ports on the first side drive, ports on the other sides receive."""
        first = self.locations[0] if self.locations else ""
        scenario.ports = {}
        for m, _, name, net, loc in self.ports():
            if net and loc and self.role_of_port(name, m.alias) == ROLE_SIGNAL:
                scenario.ports[name] = DIR_IN if loc == first else DIR_OUT

    # -- persistence ---------------------------------------------------

    def to_dict(self) -> dict:
        base = os.path.dirname(os.path.abspath(self.path)) if self.path else ""
        return {
            "chanxt_project": FORMAT_VERSION,
            "models": [
                {
                    "path": _rel(m.path, base),
                    "alias": m.alias,
                    "name_rule": m.name_rule,
                    "name_regex": m.name_regex,
                    "ports": [[p.net, p.loc] for p in m.ports],
                    "port_names": list(m.port_names),
                    "parts": list(m.parts),
                    "links": [list(x) for x in m.links],
                    "analyse": m.analyse,
                }
                for m in self.models
            ],
            "loc_alias": dict(self.loc_alias),
            "locations": list(self.locations),
            "port_role": dict(self.port_role),
            "port_load": {k: _term_dict(v) for k, v in self.port_load.items()},
            "model_role": {a: dict(d) for a, d in self.model_role.items()},
            "model_load": {a: {k: _term_dict(v) for k, v in d.items()}
                           for a, d in self.model_load.items()},
            "scenarios": [
                {"name": s.name, "ports": dict(s.ports), "idle_term": _term_dict(s.idle),
                 "auto": s.auto, "model_ports": {a: dict(d) for a, d in s.model_ports.items()}}
                for s in self.scenarios
            ],
            "speed": {"default_gbps": self.default_gbps, "nets": dict(self.net_gbps)},
            "presets": copy.deepcopy(self.presets),
            "plot": copy.deepcopy(self.plot),
            "tdr": copy.deepcopy(self.tdr),
        }

    @classmethod
    def from_dict(cls, d: dict, path: str = "") -> "Project":
        base = os.path.dirname(os.path.abspath(path)) if path else ""
        p = cls()
        p.path = path
        p.models = [
            ModelSpec(
                path=_abs(m["path"], base) if m.get("path") else "",
                alias=m.get("alias") or os.path.basename(m["path"]),
                name_rule=m.get("name_rule", "auto"),
                name_regex=m.get("name_regex", ""),
                ports=[PortMap(net=x[0], loc=x[1]) for x in m.get("ports", [])],
                port_names=list(m.get("port_names", [])),
                parts=list(m.get("parts", [])),
                links=[list(x) for x in m.get("links", [])],
                analyse=bool(m.get("analyse", True)),
            )
            for m in d.get("models", [])
        ]
        p.loc_alias = dict(d.get("loc_alias", {}))
        p.locations = list(d.get("locations", []))
        p.port_role = dict(d.get("port_role", {}))
        p.port_load = {k: _term_from(v) for k, v in d.get("port_load", {}).items()}
        p.model_role = {a: dict(v) for a, v in d.get("model_role", {}).items()}
        p.model_load = {a: {k: _term_from(t) for k, t in v.items()}
                        for a, v in d.get("model_load", {}).items()}
        p.scenarios = [
            Scenario(name=s["name"], ports=dict(s.get("ports", {})),
                     idle=_term_from(s["idle_term"]) if "idle_term" in s else TermRule(type="z0"),
                     auto=bool(s.get("auto", False)),
                     model_ports={a: dict(v) for a, v in s.get("model_ports", {}).items()})
            for s in d.get("scenarios", [])
        ]
        speed = d.get("speed", {})
        p.default_gbps = float(speed.get("default_gbps", p.default_gbps))
        p.net_gbps = {k: float(v) for k, v in speed.get("nets", {}).items()}
        p.presets = copy.deepcopy(d.get("presets", {}))
        p.plot = copy.deepcopy(d.get("plot", {}))
        p.tdr = copy.deepcopy(d.get("tdr", {}))
        return p

    def save(self, path: str) -> None:
        self.path = path
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.to_dict(), fh, indent=1)
            fh.write("\n")

    @classmethod
    def load(cls, path: str) -> "Project":
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        if "chanxt_project" not in d:
            raise ValueError(f"{path} is not a chanxt project file")
        return cls.from_dict(d, path)


def _term_dict(t: TermRule) -> dict:
    d = {"type": t.type}
    for k in TERM_FIELDS[t.type]:
        d[k] = getattr(t, k)
    return d


def _term_from(d: dict) -> TermRule:
    t = TermRule(type=d.get("type", "z0"))
    if t.type not in TERM_TYPES:
        raise ValueError(f"unknown termination type {t.type!r}")
    for k in ("r", "l", "c"):
        if k in d:
            setattr(t, k, float(d[k]))
    return t


def _rel(path: str, base: str) -> str:
    if not base or not path:
        return path
    try:
        rel = os.path.relpath(path, base)
    except ValueError:  # different drive on Windows
        return path
    return path if rel.startswith("..") else rel


def _abs(path: str, base: str) -> str:
    if os.path.isabs(path) or not base:
        return path
    return os.path.normpath(os.path.join(base, path))


# --------------------------------------------------------------------------
# port names -> (net, location)
# --------------------------------------------------------------------------


def parse_names(names: list[str], regex: str, loc_alias: Dict[str, str]) -> list[PortMap]:
    """Split each port name into net and location with ``regex``.

    The regex must define ``net`` and may define ``loc``.  A name it does not
    match keeps the whole name as the net and gets no location.
    """
    rx = re.compile(regex)
    alias = {k.lower(): v for k, v in loc_alias.items()}
    out = []
    for nm in names:
        m = rx.match(nm.strip())
        if not m:
            out.append(PortMap(net=nm.strip(), loc=""))
            continue
        gd = m.groupdict()
        net = (gd.get("net") or nm).strip()
        loc = (gd.get("loc") or "").strip()
        loc = alias.get(loc.lower(), loc)
        out.append(PortMap(net=net, loc=loc))
    return out


_TOK = r"[^_.:@]+"
_SEP = r"[_.:@]"

#: most tokens taken off each end of a name as side / thrown-away tokens
_MAX_FRONT, _MAX_BACK, _MAX_FIXED = 3, 3, 4


def _layouts():
    """Every (front, back) role list: one "side", the rest "x" (dropped).

    Simpler layouts first, and a side near the end before one at the front,
    so that on a tie the more common naming wins.
    """
    out = []
    for nf in range(_MAX_FRONT + 1):
        for nb in range(_MAX_BACK + 1):
            if not 1 <= nf + nb <= _MAX_FIXED:
                continue
            for i in range(nf + nb):
                roles = ["x"] * (nf + nb)
                roles[i] = "side"
                out.append((roles[:nf], roles[nf:]))
    out.sort(key=lambda fb: (len(fb[0]) + len(fb[1]), "side" in fb[0], len(fb[0])))
    return out


def _layout_regex(front: List[str], back: List[str]) -> str:
    def part(role: str) -> str:
        return f"(?P<loc>{_TOK})" if role == "side" else _TOK

    head = "".join(part(r) + _SEP for r in front)
    tail = "".join(_SEP + part(r) for r in back)
    return f"^{head}(?P<net>.+){tail}$"


def auto_regex(names: list[str]) -> Tuple[str, str]:
    """Find where the side sits in these port names; return (description, regex).

    A name is read as [fixed tokens] <net> [fixed tokens], where exactly one
    fixed token is the side and the others are thrown away: pin numbers that
    change from port to port (N30, 1310) or a tail that never changes (t1).
    The side token repeats with a handful of values (U1, U1100, bga, die1).
    Every layout with up to three fixed tokens at each end is tried; the one
    that pairs the most ports into nets on two or more sides wins, ties going
    to the layout that drops fewer tokens.
    """
    # power / ground / NC ports become terminations; their numbered balls
    # (VSS_bga_1 .. VSS_bga_50) would otherwise read as fifty "sides"
    signal = [nm for nm in names if not _is_default_load(nm)]
    if len(signal) >= 2:
        names = signal
    n = len(names)
    best, best_score = ("<net> only", NAME_RULES["NET"]), None
    for front, back in _layouts():
        regex = _layout_regex(front, back)
        maps = parse_names(names, regex, {})
        sides = {m.loc for m in maps if m.loc}
        if len(sides) < 2 or len(sides) > max(2, n // 3):
            continue
        by_net: Dict[str, List[str]] = {}
        for m in maps:
            if m.loc:
                by_net.setdefault(m.net, []).append(m.loc)
        paired = sum(len(v) for v in by_net.values() if len(set(v)) >= 2)
        dupes = sum(len(v) - len(set(v)) for v in by_net.values())
        if paired == 0:
            continue
        score = (paired - dupes, -(len(front) + len(back)), -len(sides))
        if best_score is None or score > best_score:
            parts = [f"<{r}>" for r in front] + ["<net>"] + [f"<{r}>" for r in back]
            best, best_score = ("_".join(parts), regex), score
    return best


def _is_default_load(name: str) -> bool:
    return any(re.search(p, name, re.I) for p, _ in DEFAULT_LOAD_RULES)


def auto_parse(names: list[str], loc_alias: Dict[str, str]) -> list[PortMap]:
    """:func:`auto_regex`'s layout for every name, and a second look at the
    names it leaves without one of the real sides.

    ``VSS_bga_1`` under ``<net>_<side>`` reads as side ``1``; the first
    layout that finds a real side in it (``<net>_<side>_<x>``: VSS / bga)
    is taken instead, so it can pair and auto-match like the signals.
    """
    regex = auto_regex(names)[1]
    maps = parse_names(names, regex, loc_alias)
    by_net: Dict[str, set] = {}
    for m in maps:
        if m.loc:
            by_net.setdefault(m.net, set()).add(m.loc)
    real = {loc for locs in by_net.values() if len(locs) >= 2 for loc in locs}
    real -= {loc for loc in real if loc.isdigit()}
    if len(real) < 2:
        return maps
    rxs = None
    for i, (nm, m) in enumerate(zip(names, maps)):
        if m.loc in real:
            continue
        if rxs is None:
            rxs = [re.compile(_layout_regex(f, b)) for f, b in _layouts()]
        for rx in rxs:
            hit = rx.match(nm.strip())
            if hit and hit.group("loc") in real:
                maps[i] = parse_names([nm], rx.pattern, loc_alias)[0]
                break
    return maps


def auto_name_rule(names: list[str]) -> str:
    """The NAME_RULES key matching :func:`auto_regex`, or "custom" for other layouts."""
    _, regex = auto_regex(names)
    for key, rx in NAME_RULES.items():
        if rx == regex:
            return key
    return "custom"


def regex_for(model: ModelSpec) -> str:
    if model.name_rule == "custom":
        return model.name_regex or NAME_RULES["NET"]
    return NAME_RULES.get(model.name_rule, NAME_RULES["NET"])


def positional_locations(n: int, layout: str, loc_a: str, loc_b: str) -> list[str]:
    """``halves``: ports 1..n/2 are A, the rest B.  ``alternate``: odd A, even B."""
    if layout == "halves":
        return [loc_a if i < n // 2 else loc_b for i in range(n)]
    if layout == "alternate":
        return [loc_a if i % 2 == 0 else loc_b for i in range(n)]
    raise ValueError(f"unknown layout {layout!r}")


def positional_nets(n: int, layout: str, net_names: list[str]) -> list[str]:
    """Spread a pasted net list over the ports.

    ``n`` names are used as they are.  ``n/2`` names are given to both ends of
    each pair, according to ``layout``.
    """
    names = [x.strip() for x in net_names if x.strip()]
    if len(names) == n:
        return names
    if 2 * len(names) == n:
        if layout == "halves":
            return names + names
        if layout == "alternate":
            return [names[i // 2] for i in range(n)]
    raise ValueError(f"{len(names)} names for {n} ports: give {n} or {n // 2}")


# --------------------------------------------------------------------------
# scenarios
# --------------------------------------------------------------------------

DEFAULT_SCENARIO = "DEFAULT"


def default_scenario(project: Project, name: str = DEFAULT_SCENARIO) -> Scenario:
    """Ports on the first side drive, the rest receive; refilled until edited."""
    s = Scenario(name, auto=True)
    project.fill_by_side(s)
    return s


def refresh_auto_scenarios(project: Project) -> None:
    """Re-fill the scenarios nobody has edited yet (after ports or roles change)."""
    for s in project.scenarios:
        if s.auto:
            project.fill_by_side(s)


def is_untouched_default(project: Project, scenario: Scenario) -> bool:
    return scenario.name == DEFAULT_SCENARIO and scenario.auto
