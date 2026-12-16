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
from typing import Dict, List, Optional, Sequence, Tuple

FORMAT_VERSION = 2
#: the "kind" of a VTF setup file (Save / Load VTF setup)
VTF_SETUP_KIND = "chanxt-vtf-setup"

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
    #: VTF: every IN port driven by a 1 V source behind ``vtf_tx`` (driver
    #: impedance, Ron), every OUT port loaded by ``vtf_rx`` (ODT, || C)
    vtf: bool = False
    vtf_tx: TermRule = field(default_factory=lambda: TermRule(type="r", r=40.0))
    vtf_rx: TermRule = field(default_factory=lambda: TermRule(type="r", r=40.0))
    #: net -> {"tx": driver, "rx": receiver}: a net's own Ron / ODT in this scenario
    vtf_nets: Dict[str, Dict[str, TermRule]] = field(default_factory=dict)

    def vtf_tx_of(self, net: str) -> TermRule:
        return self.vtf_nets.get(net, {}).get("tx") or self.vtf_tx

    def vtf_rx_of(self, net: str) -> TermRule:
        return self.vtf_nets.get(net, {}).get("rx") or self.vtf_rx

    def set_vtf_net(self, net: str, which: str, rule: Optional[TermRule]) -> None:
        """A net's own driver ("tx") or receiver ("rx"); None goes back to the default."""
        own = self.vtf_nets.setdefault(net, {})
        if rule is None:
            own.pop(which, None)
        else:
            own[which] = TermRule(type=rule.type, r=rule.r, l=rule.l, c=rule.c)
        if not own:
            self.vtf_nets.pop(net, None)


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
    sbr: Dict[str, object] = field(default_factory=dict)  # sbr.SbrSettings.to_dict()
    eye: Dict[str, object] = field(default_factory=dict)  # correlate.EyeSettings.to_dict()
    path: str = ""  # where it was loaded from / saved to (not serialized)

    def __post_init__(self) -> None:
        self._rx_cache: Dict[str, object] = {}
        self._origin_cache: Dict[str, tuple] = {}

    def _rx(self, pattern: str):
        rx = self._rx_cache.get(pattern)
        if rx is None:
            rx = re.compile(pattern, re.I)
            self._rx_cache[pattern] = rx
        return rx

    # -- ports -----------------------------------------------------------

    def ports(self, every: bool = False):
        """(model, index, name, net, side) for every port of every analysed
        model (``every``: of every model, analysed or not)."""
        for m in self.models:
            if not m.analyse and not every:
                continue
            names = m.port_names or [f"P{i + 1}" for i in range(len(m.ports))]
            for i, pm in enumerate(m.ports):
                yield m, i, names[i] if i < len(names) else f"P{i + 1}", pm.net, pm.loc

    def port_names(self, model: str = "") -> list[str]:
        """Every port name once, in file order of the first model that has it
        (only ``model``'s ports when given)."""
        out, seen = [], set()
        for m, _, name, _, _ in self.ports(every=bool(model)):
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

    # A port of a connected model came from a port of one of its parts (which
    # may itself be a connected model).  A setting is looked up along that
    # chain: the model's own, then each part's own, then the shared setting,
    # then the default by name - so what was set on the package or the board
    # survives however many times they are joined.

    def _spec(self, alias: str) -> Optional[ModelSpec]:
        for m in self.models:
            if m.alias == alias:
                return m
        return None

    def origins(self, spec: ModelSpec) -> Dict[str, Tuple[str, str]]:
        """Port of a connected model -> (part alias, port name in that part)."""
        specs = {m.alias: m for m in self.models}
        names = [specs[a].port_names if a in specs else [] for a in spec.parts]
        sig = (tuple(spec.parts), tuple(tuple(x) for x in spec.links),
               tuple((len(n), n[0] if n else "", n[-1] if n else "") for n in names))
        cache = self._origin_cache
        hit = cache.get(spec.alias)
        if hit is not None and hit[0] == sig:
            return hit[1]
        used = set()
        for a, pa, b, pb in spec.links:
            used |= {(a, pa), (b, pb)}
        free = [(a, n) for a, ns in zip(spec.parts, names) for n in ns if (a, n) not in used]
        count: Dict[str, int] = {}
        for _, n in free:
            count[n] = count.get(n, 0) + 1
        out = {(f"{n}~{a}" if count[n] > 1 else n): (a, n) for a, n in free}
        cache[spec.alias] = (sig, out)
        return out

    def origin_chain(self, model: str, port: str) -> List[Tuple[str, str]]:
        """[(model, port), (part, its port), (part of the part, ...), ...]."""
        out = [(model, port)]
        seen = {model}
        while True:
            spec = self._spec(model)
            if spec is None or not spec.combined:
                return out
            hit = self.origins(spec).get(port)
            if hit is None or hit[0] in seen:
                return out
            model, port = hit
            seen.add(model)
            out.append(hit)

    def flatten(self, alias, _seen=()):
        """A connected model (alias, or a ModelSpec not yet in the project)
        as its original pieces, however deeply nested.

        Returns ``(leaves, links, finals, groups)``: the plain models in order,
        every connection between their ports (inner ones too), the final
        port name of each surviving (leaf, port), and each nested connected
        model as (alias, its leaves).
        """
        spec = alias if isinstance(alias, ModelSpec) else self._spec(alias)
        alias = spec.alias if isinstance(alias, ModelSpec) else alias
        if spec is None or not spec.combined or alias in _seen:
            names = spec.port_names if spec is not None else []
            return [alias], [], {(alias, n): n for n in names}, []
        leaves, links, groups = [], [], []
        to_leaf: Dict[Tuple[str, str], Tuple[str, str]] = {}
        for a in spec.parts:
            lv, lk, fin, grp = self.flatten(a, _seen + (alias,))
            leaves += [x for x in lv if x not in leaves]
            links += lk
            groups += grp
            if len(lv) > 1:
                groups.append((a, lv))
            for leaf_port, name in fin.items():
                to_leaf[(a, name)] = leaf_port
        for a, pa, b, pb in spec.links:
            la, lb = to_leaf.get((a, pa)), to_leaf.get((b, pb))
            if la and lb:
                links.append([la[0], la[1], lb[0], lb[1]])
        finals = {}
        for final, (a, n) in self.origins(spec).items():
            if (a, n) in to_leaf:
                finals[to_leaf[(a, n)]] = final
        return leaves, links, finals, groups

    def _resolve(self, port: str, model: str, own_of, shared: dict, skip_own: bool = False):
        """(value, source) along the chain; source is a model alias, "shared" or "default"."""
        chain = self.origin_chain(model, port) if model else [("", port)]
        for a, n in chain[1 if skip_own else 0:]:
            if a:
                d = own_of(a)
                if n in d:
                    return d[n], a
        for _, n in chain:
            if n in shared:
                return shared[n], "shared"
        return None, "default"

    def role_source(self, port: str, model: str = "") -> str:
        """Where the role of ``port`` in ``model`` comes from: a model alias
        (``model`` itself, or a part), "shared" or "default"."""
        return self._resolve(port, model, lambda a: self.model_role.get(a, {}), self.port_role)[1]

    def load_source(self, port: str, model: str = "") -> str:
        return self._resolve(port, model, lambda a: self.model_load.get(a, {}), self.port_load)[1]

    def dir_source(self, scenario: Scenario, port: str, model: str = "") -> str:
        return self._resolve(port, model, lambda a: scenario.model_ports.get(a, {}),
                             scenario.ports)[1]

    def role_of_port(self, port: str, model: str = "", skip_own: bool = False) -> str:
        role, _ = self._resolve(port, model, lambda a: self.model_role.get(a, {}),
                                self.port_role, skip_own)
        if role in (ROLE_SIGNAL, ROLE_TERM):
            return role
        return ROLE_TERM if self.default_load_type(port) else ROLE_SIGNAL

    def set_port_role(self, port: str, role: str, model: str = "") -> None:
        if model:
            own = self.model_role.setdefault(model, {})
            own.pop(port, None)
            if role != self.role_of_port(port, model, skip_own=True):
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
        rule, _ = self._resolve(port, model, lambda a: self.model_load.get(a, {}), self.port_load)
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
        for m, _, name, net, loc in self.ports(every=bool(model)):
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
        for m, _, name, net, loc in self.ports(every=bool(model)):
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

    # -- VTF setup files --------------------------------------------------

    def vtf_setup(self, names: Optional[Sequence[str]] = None) -> dict:
        """The scenarios' VTF terminations (on / off, default driver and receiver,
        each net's own) as a file of their own, to bring to another project."""
        out = []
        for s in self.scenarios:
            if names is not None and s.name not in names:
                continue
            out.append({"name": s.name, "vtf": s.vtf, "vtf_tx": _term_dict(s.vtf_tx),
                        "vtf_rx": _term_dict(s.vtf_rx),
                        "vtf_nets": {n: {k: _term_dict(t) for k, t in d.items()}
                                     for n, d in s.vtf_nets.items()}})
        return {"kind": VTF_SETUP_KIND, "version": 1, "scenarios": out}

    def apply_vtf_setup(self, data: dict, current: str = "") -> List[str]:
        """Put a VTF setup into the scenarios of the same name (case ignored); a file of one
        scenario goes to ``current`` when no name matches.  Replaces what those scenarios had.
        Returns what happened, one line each."""
        if not isinstance(data, dict) or data.get("kind") != VTF_SETUP_KIND:
            raise ValueError("not a chanxt VTF setup file")
        entries = list(data.get("scenarios") or [])
        if not entries:
            raise ValueError("the VTF setup file has no scenario")
        by_name = {s.name.lower(): s for s in self.scenarios}
        known = {n.lower(): n for n in self.all_nets()}
        pairs = []
        for e in entries:
            s = by_name.get(str(e.get("name", "")).lower())
            if s is not None:
                pairs.append((e, s))
        notes = []
        if not pairs and len(entries) == 1 and self.scenario(current) is not None:
            pairs = [(entries[0], self.scenario(current))]
            notes.append(f"{entries[0].get('name', '?')} (the file's only scenario) -> {current}")
        if not pairs:
            raise ValueError("no scenario of the file is in the project (file: "
                             + ", ".join(str(e.get("name", "?")) for e in entries) + "; project: "
                             + (", ".join(s.name for s in self.scenarios) or "none") + ")")
        done = {id(e) for e, _ in pairs}
        for e, s in pairs:
            tx = _term_from(e["vtf_tx"]) if "vtf_tx" in e else s.vtf_tx
            rx = _term_from(e["vtf_rx"]) if "vtf_rx" in e else s.vtf_rx
            own, missing = {}, []
            for n, d in (e.get("vtf_nets") or {}).items():
                net = known.get(n.lower(), n if not known else None)
                if net is None:
                    missing.append(n)
                    continue
                own[net] = {k: _term_from(t) for k, t in d.items() if k in ("tx", "rx")}
            s.vtf, s.vtf_tx, s.vtf_rx = bool(e.get("vtf", True)), tx, rx
            s.vtf_nets = {n: d for n, d in own.items() if d}
            s.auto = False
            line = (f"{s.name}: VTF {'on' if s.vtf else 'off'}, driver {tx.describe()}, receiver "
                    f"{rx.describe()}, {len(s.vtf_nets)} net(s) with their own")
            if missing:
                line += (f"; {len(missing)} net(s) not in this project skipped: "
                         + ", ".join(missing[:8]) + (" ..." if len(missing) > 8 else ""))
            notes.append(line)
        unused = [str(e.get("name", "?")) for e in entries if id(e) not in done]
        if unused:
            notes.append("not in the project, left out: " + ", ".join(unused))
        return notes

    def save_vtf_setup(self, path: str, names: Optional[Sequence[str]] = None) -> None:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(self.vtf_setup(names), fh, indent=1)

    def load_vtf_setup(self, path: str, current: str = "") -> List[str]:
        with open(path, encoding="utf-8") as fh:
            try:
                data = json.load(fh)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{path}: not JSON ({exc})") from None
        return self.apply_vtf_setup(data, current)

    def scenario(self, name: str) -> Optional[Scenario]:
        for s in self.scenarios:
            if s.name == name:
                return s
        return None

    def dir_of(self, scenario: Scenario, port: str, model: str = "", skip_own: bool = False) -> str:
        """"in", "out" or "" for ``port`` of ``model`` in ``scenario``."""
        d, _ = self._resolve(port, model, lambda a: scenario.model_ports.get(a, {}),
                             scenario.ports, skip_own)
        return d or ""

    def set_port_dir(self, scenario: Scenario, port: str, direction: str, model: str = "") -> None:
        direction = direction if direction in (DIR_IN, DIR_OUT) else ""
        if model:
            own = scenario.model_ports.setdefault(model, {})
            own.pop(port, None)
            if direction != self.dir_of(scenario, port, model, skip_own=True):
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
                 "auto": s.auto, "model_ports": {a: dict(d) for a, d in s.model_ports.items()},
                 "vtf": s.vtf, "vtf_tx": _term_dict(s.vtf_tx), "vtf_rx": _term_dict(s.vtf_rx),
                 "vtf_nets": {n: {k: _term_dict(t) for k, t in d.items()}
                              for n, d in s.vtf_nets.items()}}
                for s in self.scenarios
            ],
            "speed": {"default_gbps": self.default_gbps, "nets": dict(self.net_gbps)},
            "presets": copy.deepcopy(self.presets),
            "plot": copy.deepcopy(self.plot),
            "tdr": copy.deepcopy(self.tdr),
            "sbr": copy.deepcopy(self.sbr),
            "eye": _eye_dict(self.eye, base, _rel),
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
                     model_ports={a: dict(v) for a, v in s.get("model_ports", {}).items()},
                     vtf=bool(s.get("vtf", False)),
                     vtf_tx=_term_from(s["vtf_tx"]) if "vtf_tx" in s else TermRule(type="r", r=40.0),
                     vtf_rx=_term_from(s["vtf_rx"]) if "vtf_rx" in s else TermRule(type="r", r=40.0),
                     vtf_nets={n: {k: _term_from(t) for k, t in d.items()}
                               for n, d in s.get("vtf_nets", {}).items()})
            for s in d.get("scenarios", [])
        ]
        speed = d.get("speed", {})
        p.default_gbps = float(speed.get("default_gbps", p.default_gbps))
        p.net_gbps = {k: float(v) for k, v in speed.get("nets", {}).items()}
        p.presets = copy.deepcopy(d.get("presets", {}))
        p.plot = copy.deepcopy(d.get("plot", {}))
        p.tdr = copy.deepcopy(d.get("tdr", {}))
        p.sbr = copy.deepcopy(d.get("sbr", {}))
        p.eye = _eye_dict(d.get("eye", {}), base, _abs)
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


def _eye_dict(eye: dict, base: str, conv) -> dict:
    """The eye-correlation settings with the eye data's path made relative / absolute."""
    out = copy.deepcopy(eye or {})
    if out.get("csv"):
        out["csv"] = conv(str(out["csv"]), base)
    return out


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
