"""Glue shared by the CLI and the GUI: load models, map ports, build."""

from __future__ import annotations

import os
from typing import Dict, List, Optional, Sequence, Tuple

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


def map_ports(spec: ModelSpec, network: Network, loc_alias: Dict[str, str]) -> None:
    """Fill ``spec.ports`` from the port names using the model's name rule."""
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
    map_ports(spec, net, project.loc_alias)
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
        if not spec.ports:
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


def build(project: Project, networks: Dict[str, Network], log=print) -> Analysis:
    analysis = Analysis(project, networks).build(progress=None)
    for m in analysis.messages:
        log("note: " + m)
    return analysis


def blank_ports(n: int) -> List[PortMap]:
    return [PortMap() for _ in range(n)]
