"""The project: everything the user sets up, saved and loaded as JSON.

Setup is done per **port name**, the names the user sees in the file:

* role     - is the port analysed (``signal``) or loaded (``term``)?
* IN / OUT - per scenario, which signal ports drive and which receive.
* load     - what a termination port is tied to (short, open, R ...).

Behind that, each port name is split into a net and a side (``DQ0_SoC`` ->
DQ0 at SoC) so that the IN and OUT ports of one net pair up, and so that
crosstalk can be told NEXT (same side) from FEXT.  Groups (DQ, CA ...) are
derived from the net names for speeds and for the selection tab; they are
not part of the setup.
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

#: (regex, group) - first match wins, case-insensitive, searched in the net name
DEFAULT_GROUP_RULES: List[Tuple[str, str]] = [
    (r"(?<![A-Z0-9])(VDD|VSS|VCC|GND|PWR|VREF|VIN)", "POWER"),
    (r"(?<![A-Z0-9])(NC|UNUSED|DUMMY)(?![A-Z])", "UNUSED"),
    (r"(?<![A-Z])DQ\d+", "DQ"),
    (r"(?<![A-Z])DMI?\d*(?![A-Z])", "DM"),
    (r"(?<![A-Z])DQS", "DQS"),
    (r"RDQS", "RDQS"),
    (r"WCK", "WCK"),
    (r"(?<![A-Z])CA\d+", "CA"),
    (r"(?<![A-Z])CS\d*(?![A-Z])", "CS"),
    (r"(?<![A-Z])CK(?![A-Z])", "CK"),
]
#: groups listed last wherever groups are shown
TAIL_GROUPS = ("POWER", "UNUSED")
OTHER_GROUP = "OTHER"

#: (regex, tag) - LPDDR byte lanes; harmless for anything else
DEFAULT_TAG_RULES: List[Tuple[str, str]] = [
    (r"(?<![A-Z0-9])(DQ[0-7]|DMI?0|RDQS0|WCK0)(?![0-9])", "Byte0"),
    (r"(?<![A-Z0-9])(DQ([89]|1[0-5])|DMI?1|RDQS1|WCK1)(?![0-9])", "Byte1"),
]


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


@dataclass
class Project:
    models: list[ModelSpec] = field(default_factory=list)
    loc_alias: Dict[str, str] = field(default_factory=dict)
    locations: list[str] = field(default_factory=list)
    port_role: Dict[str, str] = field(default_factory=dict)  # set by hand
    port_load: Dict[str, TermRule] = field(default_factory=dict)  # set by hand
    scenarios: list[Scenario] = field(default_factory=list)
    group_rules: List[Tuple[str, str]] = field(default_factory=lambda: list(DEFAULT_GROUP_RULES))
    tag_rules: List[Tuple[str, str]] = field(default_factory=lambda: list(DEFAULT_TAG_RULES))
    nets: Dict[str, Dict[str, str]] = field(default_factory=dict)  # manual group/tag
    default_gbps: float = 8.533
    group_gbps: Dict[str, float] = field(default_factory=dict)
    aggr_tag_mode: str = "all"  # "all" | "same_tag"
    aggr_groups: list[str] = field(default_factory=list)  # empty = every group
    presets: Dict[str, dict] = field(default_factory=dict)
    plot: Dict[str, object] = field(default_factory=dict)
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
            names = m.port_names or [f"P{i + 1}" for i in range(len(m.ports))]
            for i, pm in enumerate(m.ports):
                yield m, i, names[i] if i < len(names) else f"P{i + 1}", pm.net, pm.loc

    def port_names(self) -> list[str]:
        """Every port name once, in file order of the first model that has it."""
        out, seen = [], set()
        for _, _, name, _, _ in self.ports():
            if name not in seen:
                seen.add(name)
                out.append(name)
        return out

    def default_load_type(self, port: str) -> Optional[str]:
        for pattern, kind in DEFAULT_LOAD_RULES:
            if self._rx(pattern).search(port):
                return kind
        return None

    def role_of_port(self, port: str) -> str:
        manual = self.port_role.get(port)
        if manual in (ROLE_SIGNAL, ROLE_TERM):
            return manual
        return ROLE_TERM if self.default_load_type(port) else ROLE_SIGNAL

    def set_port_role(self, port: str, role: str) -> None:
        default = ROLE_TERM if self.default_load_type(port) else ROLE_SIGNAL
        if role == default:
            self.port_role.pop(port, None)
        else:
            self.port_role[port] = role

    def load_of_port(self, port: str) -> TermRule:
        """The load of a termination port (Z0 when nothing says otherwise)."""
        rule = self.port_load.get(port)
        if rule is not None:
            return rule
        return TermRule(type=self.default_load_type(port) or "z0")

    def set_port_load(self, port: str, rule: TermRule) -> None:
        self.port_load[port] = TermRule(type=rule.type, r=rule.r, l=rule.l, c=rule.c)

    def clear_port_load(self, port: str) -> None:
        self.port_load.pop(port, None)

    def port_info(self, port: str) -> Tuple[str, str]:
        """(net, side) of a port name, from the first model that has it."""
        for _, _, name, net, loc in self.ports():
            if name == port:
                return net, loc
        return "", ""

    # -- nets and groups (derived) ---------------------------------------

    def signal_nets(self) -> Dict[str, Dict[str, List[str]]]:
        """net -> side -> port names, over the signal ports of every model."""
        out: Dict[str, Dict[str, List[str]]] = {}
        for _, _, name, net, loc in self.ports():
            if net and self.role_of_port(name) == ROLE_SIGNAL:
                names = out.setdefault(net, {}).setdefault(loc, [])
                if name not in names:
                    names.append(name)
        return out

    def rule_group(self, net: str) -> str:
        for pattern, group in self.group_rules:
            try:
                if self._rx(pattern).search(net):
                    return group
            except re.error:
                continue
        return OTHER_GROUP

    def rule_tag(self, net: str) -> str:
        for pattern, tag in self.tag_rules:
            try:
                if self._rx(pattern).search(net):
                    return tag
            except re.error:
                continue
        return ""

    def group_of(self, net: str) -> str:
        manual = self.nets.get(net, {}).get("group")
        return manual if manual else self.rule_group(net)

    def tag_of(self, net: str) -> str:
        entry = self.nets.get(net, {})
        if "tag" in entry:
            return entry["tag"]
        return self.rule_tag(net)

    def all_nets(self) -> list[str]:
        """Nets of the signal ports."""
        from .units import natural_key

        return sorted(self.signal_nets(), key=natural_key)

    def all_groups(self) -> list[str]:
        """Groups of the signal nets, in rule order."""
        used = {self.group_of(n) for n in self.all_nets()}
        order: list[str] = []
        for _, g in self.group_rules:
            if g in used and g not in order:
                order.append(g)
        rest = sorted(g for g in used if g not in order and g != OTHER_GROUP)
        tail = [OTHER_GROUP] if OTHER_GROUP in used else []
        ordered = order + rest + tail
        return [g for g in ordered if g not in TAIL_GROUPS] + [g for g in ordered if g in TAIL_GROUPS]

    def all_tags(self) -> list[str]:
        return sorted({t for t in (self.tag_of(n) for n in self.all_nets()) if t})

    def sync_locations(self) -> None:
        """Keep ``locations`` (sides of signal ports) in the user's order."""
        used = []
        for _, _, name, net, loc in self.ports():
            if loc and net and loc not in used and self.role_of_port(name) == ROLE_SIGNAL:
                used.append(loc)
        kept = [x for x in self.locations if x in used]
        self.locations = kept + [x for x in used if x not in kept]

    # -- speed ---------------------------------------------------------

    def gbps_of(self, group: str) -> float:
        return float(self.group_gbps.get(group, self.default_gbps))

    def nyquist_hz(self, group: str) -> float:
        return self.gbps_of(group) * 1e9 / 2.0

    # -- scenarios -------------------------------------------------------

    def scenario(self, name: str) -> Optional[Scenario]:
        for s in self.scenarios:
            if s.name == name:
                return s
        return None

    def set_port_dir(self, scenario: Scenario, port: str, direction: str) -> None:
        if direction in (DIR_IN, DIR_OUT):
            scenario.ports[port] = direction
        else:
            scenario.ports.pop(port, None)
        scenario.auto = False

    def fill_by_side(self, scenario: Scenario) -> None:
        """Ports on the first side drive, ports on the other sides receive."""
        first = self.locations[0] if self.locations else ""
        scenario.ports = {}
        for _, _, name, net, loc in self.ports():
            if net and loc and self.role_of_port(name) == ROLE_SIGNAL:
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
                }
                for m in self.models
            ],
            "loc_alias": dict(self.loc_alias),
            "locations": list(self.locations),
            "port_role": dict(self.port_role),
            "port_load": {k: _term_dict(v) for k, v in self.port_load.items()},
            "scenarios": [
                {"name": s.name, "ports": dict(s.ports), "idle_term": _term_dict(s.idle),
                 "auto": s.auto}
                for s in self.scenarios
            ],
            "group_rules": [list(r) for r in self.group_rules],
            "tag_rules": [list(r) for r in self.tag_rules],
            "nets": copy.deepcopy(self.nets),
            "speed": {"default_gbps": self.default_gbps, "groups": dict(self.group_gbps)},
            "aggressor_scope": {"tag_mode": self.aggr_tag_mode, "groups": list(self.aggr_groups)},
            "presets": copy.deepcopy(self.presets),
            "plot": copy.deepcopy(self.plot),
        }

    @classmethod
    def from_dict(cls, d: dict, path: str = "") -> "Project":
        base = os.path.dirname(os.path.abspath(path)) if path else ""
        p = cls()
        p.path = path
        p.models = [
            ModelSpec(
                path=_abs(m["path"], base),
                alias=m.get("alias") or os.path.basename(m["path"]),
                name_rule=m.get("name_rule", "auto"),
                name_regex=m.get("name_regex", ""),
                ports=[PortMap(net=x[0], loc=x[1]) for x in m.get("ports", [])],
                port_names=list(m.get("port_names", [])),
            )
            for m in d.get("models", [])
        ]
        p.loc_alias = dict(d.get("loc_alias", {}))
        p.locations = list(d.get("locations", []))
        p.port_role = dict(d.get("port_role", {}))
        p.port_load = {k: _term_from(v) for k, v in d.get("port_load", {}).items()}
        p.scenarios = [
            Scenario(name=s["name"], ports=dict(s.get("ports", {})),
                     idle=_term_from(s["idle_term"]) if "idle_term" in s else TermRule(type="z0"),
                     auto=bool(s.get("auto", False)))
            for s in d.get("scenarios", [])
        ]
        if "group_rules" in d:
            p.group_rules = [tuple(r) for r in d["group_rules"]]
        if "tag_rules" in d:
            p.tag_rules = [tuple(r) for r in d["tag_rules"]]
        p.nets = {k: dict(v) for k, v in d.get("nets", {}).items()}
        speed = d.get("speed", {})
        p.default_gbps = float(speed.get("default_gbps", p.default_gbps))
        p.group_gbps = {k: float(v) for k, v in speed.get("groups", {}).items()}
        scope = d.get("aggressor_scope", {})
        p.aggr_tag_mode = scope.get("tag_mode", "all")
        p.aggr_groups = list(scope.get("groups", []))
        p.presets = copy.deepcopy(d.get("presets", {}))
        p.plot = copy.deepcopy(d.get("plot", {}))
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

#: where the side token and an optional throw-away token (a pin number such
#: as A3) sit: tokens taken off the front and off the back of the name
_LAYOUTS = [  # on a tie the earlier layout wins: a trailing side is the most common
    ("", ".side"), ("side.", ""),
    ("side.pin", ""), ("pin.side", ""), ("", ".pin.side"), ("", ".side.pin"),
    ("side", ".pin"), ("pin", ".side"),
]


def _layout_regex(front: str, back: str) -> str:
    def part(role: str) -> str:
        return f"(?P<loc>{_TOK})" if role == "side" else _TOK

    head = "".join(part(r) + _SEP for r in front.split(".") if r)
    tail = "".join(_SEP + part(r) for r in back.split(".") if r)
    return f"^{head}(?P<net>.+){tail}$"


def auto_regex(names: list[str]) -> Tuple[str, str]:
    """Find where the side sits in these port names; return (description, regex).

    The side token repeats: a handful of values (U1, U1100, SoC ...) each owned
    by many ports.  A pin token (A3, B7) changes from port to port and is
    dropped.  Every layout of side + optional pin at the front or back of the
    name is tried, and the one that pairs the most ports into nets with two or
    more sides wins; ties go to the simpler layout.
    """
    n = len(names)
    best, best_score = ("<net> only", NAME_RULES["NET"]), None
    for front, back in _LAYOUTS:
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
        used = len([r for r in (front + "." + back).split(".") if r])
        score = (paired - dupes, -used, -len(sides))
        if best_score is None or score > best_score:
            parts = [f"<{r}>" for r in front.split(".") if r] + ["<net>"] + \
                    [f"<{r}>" for r in back.split(".") if r]
            best, best_score = ("_".join(parts), regex), score
    return best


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
# scenarios and presets
# --------------------------------------------------------------------------

DEFAULT_SCENARIO = "DEFAULT"
LP5X_GROUPS = ("DQ", "DM", "RDQS", "CA", "CS", "CK", "WCK")
LP5X_CTRL_DRIVEN_WRITE = ("DQ", "DM", "CA", "CS", "CK", "WCK")
LP5X_CTRL_DRIVEN_READ = ("CA", "CS", "CK", "WCK")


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


def apply_lp5x_preset(project: Project, ctrl: str, mem: str, gbps: float = 10.667) -> None:
    """WRITE/READ scenarios and LPDDR5X speeds.

    WRITE: the controller drives DQ, DM, CA, CS, CK and WCK; the DRAM drives RDQS.
    READ:  the DRAM drives DQ, DM and RDQS; the controller drives CA, CS, CK, WCK.
    Other signal ports are driven by the controller in both.

    Speeds are equivalent bit rates: CK runs at 1/4 of WCK, CA is DDR on CK
    (DQ/4), CS is SDR on CK (DQ/8).  A clock's Nyquist is its own frequency.
    """
    def fill(name: str, ctrl_groups) -> Scenario:
        s = Scenario(name)
        for _, _, port, net, loc in project.ports():
            if not net or loc not in (ctrl, mem) or project.role_of_port(port) != ROLE_SIGNAL:
                continue
            g = project.group_of(net)
            driver = ctrl if (g in ctrl_groups or g not in LP5X_GROUPS) else mem
            s.ports[port] = DIR_IN if loc == driver else DIR_OUT
        return s

    new = [fill("WRITE", LP5X_CTRL_DRIVEN_WRITE), fill("READ", LP5X_CTRL_DRIVEN_READ)]
    kept = [s for s in project.scenarios
            if s.name not in ("WRITE", "READ") and not is_untouched_default(project, s)]
    project.scenarios = kept + new
    project.default_gbps = gbps
    project.group_gbps.update({"CA": round(gbps / 4, 4), "CK": round(gbps / 4, 4),
                               "CS": round(gbps / 8, 4)})
