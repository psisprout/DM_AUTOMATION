"""Turn a project and its networks into named curves.

Every curve the tool can show is an *item*, identified by a model-independent
:class:`Key`, so the same item in two models (revA, revB) is overlaid and
compared by key.

Only signal nets are analysed; termination nets' ports are loaded first.

Every item belongs to a scenario and uses its IN/OUT choice per signal net.  For a victim
observed at one of its OUT ports, aggressor ``a`` contributes
``S(v_OUT, a_IN)``: NEXT when ``a_IN`` sits at the victim's OUT location,
FEXT otherwise.  A signal net's ports that are neither IN nor OUT (the idle
drop of a multi-drop bus) take the scenario's idle load.

* ``IL``         IN -> each OUT
* ``RL``         at IN and at each OUT
* ``XT``         one aggressor's contribution
* ``PSXT``       power sum of every contribution
* ``PSXT_TYPE``  power sum of the NEXT (or FEXT) contributions only

With VTF on in a scenario, the same set again as voltage transfer with the
real terminations - every IN port a 1 V source behind the driver impedance
(Ron), every OUT port loaded by the receiver (ODT, || C).  A driver given as
R || C is Ron from the source with C from the pad to ground:

* ``VTF``          (VTF-IL)   V(victim OUT) / Vs(victim IN)
* ``VTF_RL``       (VTF-RL)   reflection looking in at an IN or OUT port, every
                              other port on its termination, referred to the
                              port's own Ron / ODT resistance
* ``XT_VTF``       (VTF-XT)   V(victim OUT) / Vs(aggressor IN)
* ``PS_VTF``       (VTF-PSXT) power sum of every VTF-XT
* ``PS_VTF_TYPE``  (VTF-PSNEXT / VTF-PSFEXT) the NEXT (or FEXT) ones

Driver and receiver come from the scenario, or a net's own (``vtf_nets``).

With ``Γ`` the reflection of each port's load (the source impedance at a
driven port), ``b = (I - S Γ)^-1 S c`` and ``V_k = √Z0 (1 + Γ_k) b_k``, where
the source enters as ``c_d = (1 - Γ_d) Vs / (2 √Z0)``.  Ports outside the
scenario keep their loads as for the S-parameter items.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, NamedTuple, Optional, Tuple

import numpy as np

from .project import DIR_IN, DIR_OUT, ROLE_SIGNAL, Project, Scenario, TermRule
from .terminate import load_gamma, reduce_complex, reduce_power
from .touchstone import Network
from .units import natural_key

ALL_KINDS = ("IL", "RL", "PSXT", "PSXT_TYPE", "XT",
             "VTF", "VTF_RL", "PS_VTF", "PS_VTF_TYPE", "XT_VTF")
KIND_LABELS = {
    "IL": "IL (IN -> OUT)",
    "RL": "RL (IN and OUT ports)",
    "PSXT": "PSXT - total crosstalk",
    "PSXT_TYPE": "PSNEXT / PSFEXT part of PSXT",
    "XT": "XT - each aggressor",
    "VTF": "VTF-IL (Ron -> ODT voltage transfer)",
    "VTF_RL": "VTF-RL (reflection vs the port's Ron / ODT)",
    "PS_VTF": "VTF-PSXT - total crosstalk",
    "PS_VTF_TYPE": "VTF-PSNEXT / VTF-PSFEXT part",
    "XT_VTF": "VTF-XT - each aggressor",
}
#: kinds with one curve per aggressor - the ones that need aggressor filtering
PER_AGGRESSOR = ("XT", "XT_VTF")
FLOOR_DB = -300.0


class Key(NamedTuple):
    scen: str  # "" for the basic (scenario-free) items
    kind: str
    obs: str  # where the victim is observed (IL: receiving end)
    victim: str
    aggr: str = ""  # aggressor net, or NEXT/FEXT (PSXT_TYPE)
    src: str = ""  # where the aggressor is driven (IL: sending end)


@dataclass
class Item:
    ds: int  # dataset index in the model
    row: int
    cols: Tuple[int, ...]
    xtype: str = ""  # NEXT / FEXT / NEXT+FEXT for crosstalk items


@dataclass
class PortInfo:
    index: int
    name: str
    net: str
    loc: str
    role: str = ROLE_SIGNAL


@dataclass
class Dataset:
    """One terminated, reduced network: ``|S|^2`` of its signal ports."""

    power: np.ndarray  # (F, K, K) float32
    pos: Dict[Tuple[str, str], int]  # (net, loc) -> row/column in power
    terms: List[TermRule]  # resolved termination per original port


@dataclass
class ModelData:
    alias: str
    network: Network
    ports: List[PortInfo]
    datasets: List[Dataset] = field(default_factory=list)
    items: Dict[Key, Item] = field(default_factory=dict)
    slots: Dict[tuple, List[Key]] = field(default_factory=dict)  # (scen,kind,obs,victim)
    roles: Dict[str, Dict[str, tuple]] = field(default_factory=dict)  # scen -> net -> (in, outs)

    @property
    def freq(self) -> np.ndarray:
        return self.network.freq


class Analysis:
    """Resolved ports, terminated networks and the item catalogue."""

    def __init__(self, project: Project, networks: Dict[str, Network]) -> None:
        self.project = project
        self.networks = networks
        self.models: Dict[str, ModelData] = {}
        self.messages: List[str] = []
        self._sig_cache: Dict[str, Dict[tuple, int]] = {}
        self.multi_loc = False

    # ------------------------------------------------------------------
    # build
    # ------------------------------------------------------------------

    def build(self, progress=None) -> "Analysis":
        proj = self.project
        proj.sync_locations()
        self.multi_loc = len(proj.locations) > 2
        for spec in proj.models:
            if not spec.analyse:
                continue
            net = self.networks.get(spec.alias)
            if net is None:
                self.messages.append(f"{spec.alias}: not loaded - skipped")
                continue
            if len(spec.ports) != net.nports:
                self.messages.append(
                    f"{spec.alias}: port map has {len(spec.ports)} rows for a "
                    f"{net.nports}-port file - skipped"
                )
                continue
            if progress:
                progress(f"{spec.alias}: resolving ports")
            md = ModelData(alias=spec.alias, network=net, ports=self._ports(spec, net))
            self.models[spec.alias] = md
            self._sig_cache[spec.alias] = {}
            for scen in proj.scenarios:
                if progress:
                    progress(f"{spec.alias}: scenario {scen.name}")
                roles, idle = self._scenario_roles(md, scen)
                terms = self._base_terms(md)
                load = scen.idle if scen.idle.type != "signal" else TermRule(type="z0")
                for idx in idle:
                    terms[idx] = load
                ds = self._dataset(md, terms)
                self._scenario_items(md, ds, scen, roles)
                if scen.vtf and md.roles.get(scen.name):
                    if progress:
                        progress(f"{spec.alias}: scenario {scen.name} VTF")
                    vds = self._vtf_dataset(md, terms, scen)
                    self._vtf_items(md, vds, scen)
        return self

    def _ports(self, spec, net: Network) -> List[PortInfo]:
        proj = self.project
        out, seen, no_side = [], {}, []
        for i, pm in enumerate(spec.ports):
            name = net.port_names[i]
            net_name, loc = pm.net.strip(), pm.loc.strip()
            role = proj.role_of_port(name, spec.alias)
            # a signal port needs a net; its side is optional (it only names
            # crosstalk NEXT or FEXT) - without one the port name stands in
            if role == ROLE_SIGNAL:
                if net_name and not loc:
                    loc = name
                if not net_name:
                    no_side.append(f"{i + 1} {name}")
                elif (net_name, loc) in seen:
                    self.messages.append(
                        f"{spec.alias}: port {i + 1} ({name}) repeats {net_name}@{loc} "
                        f"(already port {seen[(net_name, loc)] + 1}) - left at Z0"
                    )
                    net_name = ""
                else:
                    seen[(net_name, loc)] = i
            out.append(PortInfo(i, name, net_name, loc if net_name else "", role))
        if no_side:
            self.messages.append(
                f"{spec.alias}: {len(no_side)} signal port(s) have no net and are left at "
                f"Z0 ({_short(no_side)}) - fix them in Port mapping, or make them terminations"
            )
        return out

    def _base_terms(self, md: ModelData) -> List[TermRule]:
        out = []
        for p in md.ports:
            if p.role == ROLE_SIGNAL:
                out.append(TermRule(type="signal" if p.net else "z0"))
            else:
                load = self.project.load_of_port(p.name, md.alias)
                out.append(load if load.type != "signal" else TermRule(type="z0"))
        return out

    def _dataset(self, md: ModelData, terms: List[TermRule]) -> int:
        sig = tuple(t.signature() for t in terms)
        cache = self._sig_cache[md.alias]
        if sig in cache:
            return cache[sig]
        keep = [p.index for p, t in zip(md.ports, terms) if t.type == "signal" and p.net]
        loaded = [p.index for p, t in zip(md.ports, terms) if t.type not in ("signal", "z0")]
        net = md.network
        gam = np.empty((net.npoints, len(loaded)), dtype=complex)
        for j, idx in enumerate(loaded):
            gam[:, j] = load_gamma(terms[idx], net.freq, float(net.z0[idx]))
        power = reduce_power(net.s, keep, loaded, gam)
        pos = {(md.ports[i].net, md.ports[i].loc): k for k, i in enumerate(keep)}
        md.datasets.append(Dataset(power=power, pos=pos, terms=terms))
        cache[sig] = len(md.datasets) - 1
        return cache[sig]

    def _vtf_dataset(self, md: ModelData, terms: List[TermRule], scen: Scenario) -> int:
        """``|V_k / Vs_d|^2`` with every IN port driven behind Ron and every OUT on ODT."""
        keep = [p.index for p, t in zip(md.ports, terms) if t.type == "signal" and p.net]
        loaded = [p.index for p, t in zip(md.ports, terms) if t.type not in ("signal", "z0")]
        net = md.network
        f = net.freq
        gam = np.empty((net.npoints, len(loaded)), dtype=complex)
        for j, idx in enumerate(loaded):
            gam[:, j] = load_gamma(terms[idx], f, float(net.z0[idx]))
        s = reduce_complex(net.s, keep, loaded, gam)  # (F, K, K), other ports loaded
        pos = {(md.ports[i].net, md.ports[i].loc): k for k, i in enumerate(keep)}
        z0 = np.array([float(net.z0[i]) for i in keep])
        k_n = len(keep)
        g = np.zeros((len(f), k_n), dtype=complex)
        zref = z0.copy()  # what VTF-RL is referred to: the port's own Ron / ODT
        ins, outs_all, src = [], [], []
        for net_name, (_, kin, outs) in md.roles[scen.name].items():
            tx, rx = scen.vtf_tx_of(net_name), scen.vtf_rx_of(net_name)
            g[:, kin] = load_gamma(tx, f, z0[kin])
            zref[kin] = _ref_ohm(tx, z0[kin])
            ins.append(kin)
            src.append(_source_scale(tx, f))
            for _, ko in outs:
                g[:, ko] = load_gamma(rx, f, z0[ko])
                zref[ko] = _ref_ohm(rx, z0[ko])
                outs_all.append(ko)
        src_a = np.stack(src, axis=1)  # (F, n_in)
        n_in = len(ins)
        cols = np.array(ins + outs_all)
        ins_a = np.array(ins)
        power = np.zeros((len(f), k_n, k_n), dtype=np.float32)
        eye = np.eye(k_n, dtype=complex)
        for a in range(0, len(f), 64):
            sl = slice(a, a + 64)
            sb, gb = s[sl], g[sl]
            # M = (I - S G)^-1 S, the columns of the driven and the receiving ports
            x = np.linalg.solve(eye[None] - sb * gb[:, None, :], sb[:, :, cols])
            xi = x[:, :, :n_in]
            v = (1 + gb)[:, :, None] * xi * ((1 - gb[:, ins_a]) / 2)[:, None, :]
            v = v * np.sqrt(z0[:, None] / z0[ins_a][None, :])[None] * src_a[sl][:, None, :]
            power[sl][:, :, ins_a] = (v.real ** 2 + v.imag ** 2).astype(np.float32)
            # VTF-RL on the diagonal: looking in from port k with every other port
            # on its termination, referred to port k's own Ron / ODT
            for c, k in enumerate(cols):
                m = x[:, k, c]
                sk = m / (1 + gb[:, k] * m)  # M_kk = S'_kk / (1 - G_k S'_kk)
                num = (1 + sk) * z0[k] - (1 - sk) * zref[k]
                den = (1 + sk) * z0[k] + (1 - sk) * zref[k]
                rl = num / den
                power[sl][:, k, k] = (rl.real ** 2 + rl.imag ** 2).astype(np.float32)
        md.datasets.append(Dataset(power=power, pos=pos, terms=terms))
        return len(md.datasets) - 1

    def _vtf_items(self, md: ModelData, ds: int, scen: Scenario) -> None:
        name = scen.name
        roles = md.roles[scen.name]
        for v, (vin, kin, outs) in roles.items():
            self._add(md, Key(name, "VTF_RL", vin, v), Item(ds, kin, (kin,)))
            for x, kx in outs:
                self._add(md, Key(name, "VTF", x, v, "", vin), Item(ds, kx, (kin,)))
                self._add(md, Key(name, "VTF_RL", x, v), Item(ds, kx, (kx,)))
                total: List[int] = []
                by_type: Dict[str, List[int]] = {"NEXT": [], "FEXT": []}
                for a, (ain, ka, _) in roles.items():
                    if not self.in_scope(v, a):
                        continue
                    if self.side_known(ain) and self.side_known(x):
                        typ = "NEXT" if ain == x else "FEXT"
                    else:
                        typ = "XT"
                    self._add(md, Key(name, "XT_VTF", x, v, a, ain), Item(ds, kx, (ka,), typ))
                    total.append(ka)
                    if typ in by_type:
                        by_type[typ].append(ka)
                if not total:
                    continue
                self._add(md, Key(name, "PS_VTF", x, v), Item(ds, kx, tuple(total), _types(by_type)))
                for typ, cols in by_type.items():
                    if cols:
                        self._add(md, Key(name, "PS_VTF_TYPE", x, v, typ), Item(ds, kx, tuple(cols), typ))

    # -- helpers -------------------------------------------------------

    def side_known(self, loc: str) -> bool:
        """A real side (SoC, DRAM ...) rather than a port name standing in for one."""
        return loc in self.project.locations

    def _loc_order(self, loc: str) -> int:
        locs = self.project.locations
        return locs.index(loc) if loc in locs else len(locs)

    def _signal_nets(self, md: ModelData, ds: int) -> Dict[str, Dict[str, int]]:
        nets: Dict[str, Dict[str, int]] = {}
        for (net, loc), k in md.datasets[ds].pos.items():
            nets.setdefault(net, {})[loc] = k
        ordered = {}
        for net in sorted(nets, key=natural_key):
            ordered[net] = dict(sorted(nets[net].items(), key=lambda kv: self._loc_order(kv[0])))
        return ordered

    @staticmethod
    def in_scope(victim: str, aggressor: str) -> bool:
        """Every other signal net is an aggressor."""
        return victim != aggressor

    def _add(self, md: ModelData, key: Key, item: Item) -> None:
        md.items[key] = item
        md.slots.setdefault((key.scen, key.kind, key.obs, key.victim), []).append(key)

    # -- scenarios -------------------------------------------------------

    def _scenario_roles(self, md: ModelData, scen: Scenario):
        """IN/OUT sides per active signal net, and the idle ports to load.

        A net is active when one of its ports is IN.  Its OUT ports are the
        victims' receivers; its other ports are idle drops.
        """
        ports: Dict[str, Dict[str, PortInfo]] = {}
        for p in md.ports:
            if p.net and p.role == ROLE_SIGNAL:
                ports.setdefault(p.net, {})[p.loc] = p
        roles: Dict[str, Tuple[str, List[str]]] = {}
        idle: List[int] = []
        no_in, two_in = [], []
        for net in sorted(ports, key=natural_key):
            have = ports[net]
            dir_of = self.project.dir_of
            ins = [loc for loc in self._ordered(have) if dir_of(scen, have[loc].name, md.alias) == DIR_IN]
            outs = [loc for loc in self._ordered(have) if dir_of(scen, have[loc].name, md.alias) == DIR_OUT]
            if not ins:
                if outs:
                    no_in.append(net)
                continue
            if len(ins) > 1:
                two_in.append(net)
            roles[net] = (ins[0], outs)
            idle += [p.index for loc, p in have.items() if loc != ins[0] and loc not in outs]
        if no_in:
            self.messages.append(
                f"{md.alias} / {scen.name}: {len(no_in)} net(s) have OUT but no IN port and "
                f"are left quiet: {_short(no_in)}"
            )
        if two_in:
            self.messages.append(
                f"{md.alias} / {scen.name}: {len(two_in)} net(s) have more than one IN port; "
                f"the first is used: {_short(two_in)}"
            )
        return roles, idle

    def _ordered(self, by_loc: dict) -> List[str]:
        return sorted(by_loc, key=self._loc_order)

    def _scenario_items(self, md: ModelData, ds: int, scen: Scenario,
                        sides: Dict[str, Tuple[str, List[str]]]) -> None:
        pos = md.datasets[ds].pos
        roles: Dict[str, tuple] = {}
        for net, (inp, outs) in sides.items():
            roles[net] = (inp, pos[(net, inp)], [(o, pos[(net, o)]) for o in outs])
        md.roles[scen.name] = roles

        name = scen.name
        for v, (vin, kin, outs) in roles.items():
            self._add(md, Key(name, "RL", vin, v), Item(ds, kin, (kin,)))
            for x, kx in outs:
                self._add(md, Key(name, "IL", x, v, "", vin), Item(ds, kx, (kin,)))
                self._add(md, Key(name, "RL", x, v), Item(ds, kx, (kx,)))
            for x, kx in outs:
                total: List[int] = []
                by_type: Dict[str, List[int]] = {"NEXT": [], "FEXT": []}
                for a, (ain, ka, _) in roles.items():
                    if not self.in_scope(v, a):
                        continue
                    if self.side_known(ain) and self.side_known(x):
                        typ = "NEXT" if ain == x else "FEXT"
                    else:
                        typ = "XT"  # value is the same; only the label needs sides
                    self._add(md, Key(name, "XT", x, v, a, ain), Item(ds, kx, (ka,), typ))
                    total.append(ka)
                    if typ in by_type:
                        by_type[typ].append(ka)
                if not total:
                    continue
                self._add(md, Key(name, "PSXT", x, v), Item(ds, kx, tuple(total), _types(by_type)))
                for typ, cols in by_type.items():
                    if cols:
                        self._add(md, Key(name, "PSXT_TYPE", x, v, typ), Item(ds, kx, tuple(cols), typ))

    # ------------------------------------------------------------------
    # queries
    # ------------------------------------------------------------------

    def item(self, alias: str, key: Key) -> Optional[Item]:
        md = self.models.get(alias)
        return md.items.get(key) if md else None

    def power(self, alias: str, key: Key) -> np.ndarray:
        """The item's linear power (``|S|^2``, ``|V/Vs|^2`` ...) over the model's frequency grid."""
        md = self.models[alias]
        it = md.items[key]
        return md.datasets[it.ds].power[:, it.row, list(it.cols)].astype(float).sum(axis=-1)

    def curve(self, alias: str, key: Key) -> np.ndarray:
        """The item's curve in dB over the model's frequency grid."""
        return _db(self.power(alias, key))

    def value_at(self, alias: str, key: Key, f_hz: float) -> float:
        """The dB curve linearly interpolated at ``f_hz`` (NaN outside the data)."""
        md = self.models[alias]
        it = md.items.get(key)
        freq = md.freq
        if it is None or not (freq[0] <= f_hz <= freq[-1]):
            return float("nan")
        i1 = int(np.searchsorted(freq, f_hz))
        power = md.datasets[it.ds].power
        cols = list(it.cols)
        if freq[i1] == f_hz or i1 == 0:
            return float(_db(power[i1, it.row, cols].astype(float).sum()))
        i0 = i1 - 1
        d0 = _db(power[i0, it.row, cols].astype(float).sum())
        d1 = _db(power[i1, it.row, cols].astype(float).sum())
        t = (f_hz - freq[i0]) / (freq[i1] - freq[i0])
        return float(d0 + t * (d1 - d0))

    def nyquist_hz(self, key: Key) -> float:
        return self.project.nyquist_hz(key.victim)

    def value_at_nyquist(self, alias: str, key: Key) -> float:
        return self.value_at(alias, key, self.nyquist_hz(key))

    def keys(self, alias: str) -> List[Key]:
        md = self.models.get(alias)
        return list(md.items) if md else []

    def slot(self, alias: str, scen: str, kind: str, obs: str, victim: str) -> List[Key]:
        md = self.models.get(alias)
        return list(md.slots.get((scen, kind, obs, victim), [])) if md else []

    def xtype(self, key: Key) -> str:
        for md in self.models.values():
            it = md.items.get(key)
            if it is not None:
                return it.xtype
        return ""

    def label(self, key: Key) -> str:
        return label(key, self.multi_loc, self.xtype(key))


# ----------------------------------------------------------------------
# helpers
# ----------------------------------------------------------------------


def _ref_ohm(rule: TermRule, z0: float) -> float:
    """The resistance a VTF-RL is referred to: the termination's R, else Z0."""
    if rule.type in ("r", "rc_parallel", "rc_series") and rule.r > 0:
        return float(rule.r)
    return float(z0)


def _source_scale(tx: TermRule, f: np.ndarray) -> np.ndarray:
    """A driver R || C is Ron from the source and C from the pad to ground: in
    Thevenin form the source is Vs / (1 + jwRC) behind R || C."""
    if tx.type == "rc_parallel":
        return 1.0 / (1.0 + 2j * np.pi * f * tx.r * tx.c)
    if tx.type == "c":
        return np.zeros(len(f), dtype=complex)  # a capacitor alone drives nothing
    return np.ones(len(f), dtype=complex)


def worse_is_lower(kind: str) -> bool:
    """IL is worst at its lowest value; everything else at its highest."""
    return kind in ("IL", "VTF")


def label(key: Key, multi_loc: bool = False, xtype: str = "") -> str:
    """Readable, searchable name: ``METRIC@obs | victim <- aggressor``."""
    s = f"{key.scen} " if key.scen else ""
    k, v, a = key.kind, key.victim, key.aggr
    if k == "IL":
        return f"{s}IL | {v} {key.src}→{key.obs}"
    if k == "RL":
        return f"{s}RL@{key.obs} | {v}"
    if k == "XT":
        at = f"@{key.src}" if multi_loc else ""
        return f"{s}XT@{key.obs} | {v} ← {a}{at} ({xtype})" if xtype else f"{s}XT@{key.obs} | {v} ← {a}{at}"
    if k == "PSXT":
        return f"{s}PSXT@{key.obs} | {v}"
    if k == "PSXT_TYPE":
        return f"{s}PS{a}@{key.obs} | {v}"
    if k == "VTF":
        return f"{s}VTF-IL | {v} {key.src}→{key.obs}"
    if k == "VTF_RL":
        return f"{s}VTF-RL@{key.obs} | {v}"
    if k == "XT_VTF":
        at = f"@{key.src}" if multi_loc else ""
        tail = f" ({xtype})" if xtype else ""
        return f"{s}VTF-XT@{key.obs} | {v} ← {a}{at}{tail}"
    if k == "PS_VTF":
        return f"{s}VTF-PSXT@{key.obs} | {v}"
    if k == "PS_VTF_TYPE":
        return f"{s}VTF-PS{a}@{key.obs} | {v}"
    return f"{s}{k}@{key.obs} | {v}"


def metric_name(key: Key) -> str:
    """The metric part of a label, used to group curves into panels."""
    s = f"{key.scen} " if key.scen else ""
    return f"{s}{metric_short(key)}"


def metric_short(key: Key) -> str:
    """The metric without the scenario: IL, PSFEXT, XT-VTF, PSNEXT-VTF ..."""
    if key.kind == "PSXT_TYPE":
        return f"PS{key.aggr}"
    if key.kind == "PS_VTF_TYPE":
        return f"VTF-PS{key.aggr}"
    return {"VTF": "VTF-IL", "VTF_RL": "VTF-RL", "XT_VTF": "VTF-XT",
            "PS_VTF": "VTF-PSXT"}.get(key.kind, key.kind)


def _db(p):
    with np.errstate(divide="ignore"):
        return np.maximum(10.0 * np.log10(np.maximum(p, 1e-300)), FLOOR_DB)


def _types(by_type: Dict[str, list]) -> str:
    present = [t for t in ("NEXT", "FEXT") if by_type[t]]
    return "+".join(present)


def _short(names: List[str], limit: int = 8) -> str:
    if len(names) <= limit:
        return ", ".join(names)
    return ", ".join(names[:limit]) + f", ... (+{len(names) - limit})"
