"""Glue shared by the CLI and the GUI: load models, map ports, build."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .analysis import Analysis
from .project import (
    ModelSpec,
    PortMap,
    Project,
    auto_parse,
    parse_names,
    refresh_auto_scenarios,
    regex_for,
)
from .connect import JoinReport, join
from .touchstone import Network, read_touchstone


def unique_alias(project: Project, path: str) -> str:
    base = os.path.splitext(os.path.basename(path))[0]
    taken = {m.alias for m in project.models}
    alias, n = base, 2
    while alias in taken:
        alias, n = f"{base}_{n}", n + 1
    return alias


def inherited_ports(project: Project, spec: ModelSpec,
                    networks: Dict[str, Network]) -> Optional[List[PortMap]]:
    """Net and side of each port of a connected model, taken from its parts.

    The names of a joined model mix the parts' naming (``sa0_die1_1310_t1``
    from the package, ``U1100_A3_DQ0`` from the board), so reading them again
    as one list finds no single layout.  Each port keeps its part's side
    instead, and everything one connection path joins (a package net, the
    board net its balls are wired to) takes one net name - the last part's
    (the board's) - so the two ends of a line pair up as IN and OUT.
    """
    if any(a not in networks for a in spec.parts):
        return None
    specs = {m.alias: m for m in project.models}
    lists = []
    for a in spec.parts:
        net = networks[a]
        part = specs.get(a)
        maps = list(part.ports) if part is not None and len(part.ports) == net.nports else \
            auto_parse(net.port_names, project.loc_alias)
        lists.append(list(zip(net.port_names, maps)))
    pidx = {a: i for i, a in enumerate(spec.parts)}
    parent: Dict[tuple, tuple] = {}

    def find(a):
        parent.setdefault(a, a)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    connected = set()
    for a, pa, b, pb in spec.links:
        if a in pidx and b in pidx:
            ka, kb = (pidx[a], pa), (pidx[b], pb)
            union(ka, kb)
            connected |= {ka, kb}
    first: Dict[tuple, tuple] = {}
    for i, plist in enumerate(lists):
        for name, pm in plist:
            find((i, name))
            if pm.net:
                head = first.setdefault((i, pm.net), (i, name))
                union(head, (i, name))
    # the net name of each path: from the last part that names it
    name_of: Dict[tuple, Tuple[int, str]] = {}
    for i, plist in enumerate(lists):
        for name, pm in plist:
            if pm.net:
                root = find((i, name))
                if root not in name_of or i > name_of[root][0]:
                    name_of[root] = (i, pm.net)
    out = []
    for i, plist in enumerate(lists):
        for name, pm in plist:
            if (i, name) in connected:
                continue
            got = name_of.get(find((i, name)))
            out.append(PortMap(net=got[1] if got else pm.net, loc=pm.loc))
    return out


def map_ports(spec: ModelSpec, network: Network, loc_alias: Dict[str, str],
              project: Optional[Project] = None,
              networks: Optional[Dict[str, Network]] = None) -> None:
    """Fill ``spec.ports`` from the port names using the model's name rule.

    A connected model on the Auto rule takes its map from its parts
    (:func:`inherited_ports`) when ``project`` and ``networks`` are given.
    """
    if spec.combined and spec.name_rule == "auto" and project is not None and networks:
        got = inherited_ports(project, spec, networks)
        if got is not None and len(got) == network.nports:
            spec.ports = got
            spec.port_names = list(network.port_names)
            return
    if spec.name_rule == "auto":
        spec.ports = auto_parse(network.port_names, loc_alias)
    else:
        spec.ports = parse_names(network.port_names, regex_for(spec), loc_alias)
    spec.port_names = list(network.port_names)


def add_model(project: Project, network: Network, alias: Optional[str] = None) -> ModelSpec:
    spec = ModelSpec(path=network.path, alias=alias or unique_alias(project, network.path))
    map_ports(spec, network, project.loc_alias)
    project.models.append(spec)
    project.sync_locations()
    refresh_auto_scenarios(project)
    return spec


def combine(spec: ModelSpec, networks: Dict[str, Network]) -> Tuple[Network, JoinReport]:
    """The network of a connected model, from its parts' networks."""
    missing = [a for a in spec.parts if a not in networks]
    if missing:
        raise ValueError(f"part(s) not loaded: {', '.join(missing)}")
    nets = [networks[a] for a in spec.parts]
    index = {a: i for i, a in enumerate(spec.parts)}
    conns = []
    for link in spec.links:
        a, pa, b, pb = link
        if a not in index or b not in index:
            raise ValueError(f"connection {pa} - {pb} names a model that is not a part")
        na, nb = nets[index[a]], nets[index[b]]
        try:
            conns.append((index[a], na.port_names.index(pa), index[b], nb.port_names.index(pb)))
        except ValueError:
            raise ValueError(f"connection {a}:{pa} - {b}:{pb}: port not in the file") from None
    net, report = join(nets, spec.parts, conns)
    net.path = spec.path
    return net, report


def add_combined(project: Project, networks: Dict[str, Network], alias: str,
                 parts: Sequence[str], links: Sequence[Sequence[str]],
                 spec: Optional[ModelSpec] = None) -> Tuple[ModelSpec, Network, JoinReport]:
    """Create (or, with ``spec``, redo) a connected model; ``networks`` gains it."""
    new = spec is None
    if new:
        spec = ModelSpec(path="", alias=alias)
    old_parts, old_links = list(spec.parts), list(spec.links)
    spec.parts = list(parts)
    spec.links = [list(x) for x in links]
    try:
        net, report = combine(spec, networks)
    except ValueError:
        spec.parts, spec.links = old_parts, old_links
        raise
    if not new and spec.alias != alias:
        rename_model(project, networks, spec, alias)
    spec.ports = []
    map_ports(spec, net, project.loc_alias, project, networks)
    if new:
        project.models.append(spec)
    networks[spec.alias] = net
    project.sync_locations()
    refresh_auto_scenarios(project)
    return spec, net, report


def users_of(project: Project, alias: str) -> List[str]:
    """Connected models that use ``alias`` as a part."""
    return [m.alias for m in project.models if alias in m.parts]


def rename_model(project: Project, networks: Dict[str, Network], spec: ModelSpec,
                 new: str) -> None:
    old = spec.alias
    if old in networks:
        networks[new] = networks.pop(old)
    for m in project.models:
        m.parts = [new if a == old else a for a in m.parts]
        for link in m.links:
            if link[0] == old:
                link[0] = new
            if link[2] == old:
                link[2] = new
    spec.alias = new
    project.rename_model_settings(old, new)


def load_networks(project: Project, overrides: Optional[Dict[str, str]] = None,
                  log=print, problems: Optional[List[str]] = None) -> Dict[str, Network]:
    """Read every model's Touchstone file, then connect the connected models.

    Models with no port map (or a stale one) are mapped from the port names.
    With ``problems`` given, a model that fails is reported there and skipped;
    without it the error is raised.
    """
    overrides = overrides or {}
    nets: Dict[str, Network] = {}

    def settle(spec: ModelSpec, net: Network) -> None:
        spec.port_names = list(net.port_names)
        if spec.combined and spec.name_rule == "auto":
            map_ports(spec, net, project.loc_alias, project, nets)  # always from the parts
        elif not spec.ports:
            map_ports(spec, net, project.loc_alias)
        elif len(spec.ports) != net.nports:
            msg = (f"{spec.alias}: saved map has {len(spec.ports)} ports, file has "
                   f"{net.nports}; re-mapped from the port names")
            log("  " + msg)
            if problems is not None:
                problems.append(msg)
            map_ports(spec, net, project.loc_alias)
        nets[spec.alias] = net

    def fail(spec: ModelSpec, exc: Exception) -> None:
        if problems is None:
            raise exc
        problems.append(f"{spec.alias}: {exc}")

    for spec in project.models:
        if spec.alias in overrides:
            spec.path = os.path.abspath(overrides[spec.alias])
        if spec.combined:
            continue
        log(f"reading {spec.alias}: {spec.path}")
        try:
            settle(spec, read_touchstone(spec.path))
        except (OSError, ValueError) as exc:
            fail(spec, exc)

    # connected models, possibly built from other connected models
    todo = [m for m in project.models if m.combined]
    while todo:
        ready = [m for m in todo if all(a in nets for a in m.parts)]
        if not ready:
            for m in todo:
                fail(m, ValueError("its parts could not be loaded"))
            break
        for spec in ready:
            todo.remove(spec)
            log(f"connecting {spec.alias}: {' + '.join(spec.parts)} ({len(spec.links)} connections)")
            try:
                net, report = combine(spec, nets)
            except ValueError as exc:
                fail(spec, exc)
                continue
            for line in report.lines():
                log(f"  {spec.alias}: {line}")
            settle(spec, net)
    project.sync_locations()
    return nets


def terminated(project: Project, alias: str, network: Network) -> Tuple[Network, Dict[str, list]]:
    """``network`` with its termination ports loaded and removed.

    Every port that is Termination for model ``alias`` (tab 1, its own
    setting first) gets its load (tab 3) and drops out:
    ``S' = S_KK + S_KT G (I - S_TT G)^-1 S_TK``.  The signal ports stay, with
    their names, at the reference impedance.  Returns the network and what
    happened to each termination port: {"kept": [...], "loads": [(port, load)]}.
    """
    from .connect import renormalize
    from .project import ROLE_SIGNAL
    from .terminate import load_gamma, reduce_complex

    keep, loaded, gam, loads = [], [], [], []
    for i, name in enumerate(network.port_names):
        if project.role_of_port(name, alias) == ROLE_SIGNAL:
            keep.append(i)
            continue
        rule = project.load_of_port(name, alias)
        loads.append((name, rule.describe()))
        if rule.type not in ("z0", "signal"):  # a Z0 load simply drops the port
            loaded.append(i)
            gam.append(load_gamma(rule, network.freq, float(network.z0[i])))
    if not keep:
        raise ValueError("every port is a termination - nothing would be left")
    g = np.stack(gam, axis=1) if gam else np.zeros((network.npoints, 0), dtype=complex)
    s = reduce_complex(network.s, keep, loaded, g)
    out = Network(freq=network.freq.copy(), s=s, z0=network.z0[keep].copy(),
                  port_names=[network.port_names[i] for i in keep], path="", names_from_file=True)
    if out.uniform_z0() is None:  # one reference for the file
        out = renormalize(out, float(out.z0[0]))
    return out, {"kept": [network.port_names[i] for i in keep], "loads": loads}


@dataclass
class TermCheck:
    curves: int  # compared
    max_db: float  # largest |difference| in dB (curve values above the floor)
    worst: str  # label of that curve
    missing: List[str]  # curves the original has and the reduced model does not

    def text(self) -> str:
        if not self.curves:
            return "nothing to compare (no scenario curves)"
        out = (f"{self.curves} curve(s) compared: largest difference {self.max_db:.2e} dB"
               + (f" ({self.worst})" if self.worst else ""))
        if self.missing:
            out += f"; {len(self.missing)} curve(s) missing, e.g. {self.missing[0]}"
        return out


def check_terminated(project: Project, alias: str, original: Network, reduced: Network,
                     floor_db: float = -150.0) -> TermCheck:
    """Analyse ``original`` (terminations applied while analysing) and ``reduced``
    (a saved, terminated file read back) with the same scenarios and compare
    every curve: IL, RL, XT, PSXT ... and VTF.  They should agree to the
    precision of the file."""
    import copy
    import math

    proj = copy.deepcopy(project)
    proj.path = ""
    spec = next(m for m in proj.models if m.alias == alias)
    test = "~reduced~"
    by_name = dict(zip(original.port_names, spec.ports))
    red = ModelSpec(path="", alias=test, name_rule="custom",
                    ports=[PortMap(by_name[n].net, by_name[n].loc) for n in reduced.port_names],
                    port_names=list(reduced.port_names))
    for m in proj.models:
        m.analyse = m.alias == alias
    proj.models.append(red)
    # the model's own settings (and those it inherits) hold for the copy too
    for name in reduced.port_names:
        proj.set_port_role(name, proj.role_of_port(name, alias), test)
        for sc in proj.scenarios:
            proj.set_port_dir(sc, name, proj.dir_of(sc, name, alias), test)
    a = Analysis(proj, {alias: original, test: reduced}).build()
    worst, wkey, n, missing = 0.0, "", 0, []
    have = set(a.keys(test))
    for key in a.keys(alias):
        if key not in have:
            missing.append(a.label(key))
            continue
        x, y = a.curve(alias, key), a.curve(test, key)
        if len(x) != len(y):
            missing.append(a.label(key))
            continue
        mask = np.maximum(x, y) > floor_db
        n += 1
        if mask.any():
            d = float(np.max(np.abs(x[mask] - y[mask])))
            if d > worst or not wkey:
                worst, wkey = d, a.label(key)
    if math.isnan(worst):
        worst = float("inf")
    return TermCheck(n, worst, wkey, missing)


def build(project: Project, networks: Dict[str, Network], log=print) -> Analysis:
    analysis = Analysis(project, networks).build(progress=None)
    for m in analysis.messages:
        log("note: " + m)
    return analysis


def blank_ports(n: int) -> List[PortMap]:
    return [PortMap() for _ in range(n)]
