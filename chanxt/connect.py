"""Join several networks (die, package, board ...) into one by connecting ports.

Each connection ties one port of one network to one port of another: the two
become an internal node and disappear.  With every network on the same
frequency grid and reference impedance, put them side by side in one
block-diagonal S matrix; with ``C`` the connected ports, ``K`` the rest and
``P`` the permutation that swaps each connected pair (the wave leaving one
port enters its partner)::

    a_C = P b_C,   b_C = S_CK a_K + S_CC a_C
    S'  = S_KK + S_KC (I - P S_CC)^-1 P S_CK

Grids are brought to the first network's points inside the frequency range
every network covers (magnitude and unwrapped phase interpolated linearly),
and every network is re-referenced to the first one's impedance.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import List, Sequence, Tuple

import numpy as np

from .touchstone import Network, s_to_z, z_to_s

#: (network index, port index) <-> (network index, port index)
Connection = Tuple[int, int, int, int]


@dataclass
class JoinReport:
    freq_interpolated: List[str] = field(default_factory=list)  # aliases resampled
    renormalized: List[str] = field(default_factory=list)  # aliases re-referenced
    renamed: List[Tuple[str, str]] = field(default_factory=list)  # (old, new) port names
    dropped_points: int = 0  # points of the first network outside the common range

    def lines(self) -> List[str]:
        out = []
        if self.dropped_points:
            out.append(f"{self.dropped_points} frequency point(s) outside the range every "
                       "file covers were dropped")
        if self.freq_interpolated:
            out.append("interpolated onto the first file's frequency points: "
                       + ", ".join(self.freq_interpolated))
        if self.renormalized:
            out.append("re-referenced to the first file's impedance: " + ", ".join(self.renormalized))
        if self.renamed:
            out.append(f"{len(self.renamed)} repeated port name(s) got a suffix, e.g. "
                       f"{self.renamed[0][0]} -> {self.renamed[0][1]}")
        return out


def resample(net: Network, freq: np.ndarray) -> Network:
    """``net`` on ``freq`` (inside its range): |S| and unwrapped phase, linearly."""
    if net.freq.shape == freq.shape and np.allclose(net.freq, freq):
        return net
    mag = np.abs(net.s)
    ph = np.unwrap(np.angle(net.s), axis=0)
    n = net.nports
    out = np.empty((len(freq), n, n), dtype=complex)
    for i in range(n):
        for j in range(n):
            m = np.interp(freq, net.freq, mag[:, i, j])
            p = np.interp(freq, net.freq, ph[:, i, j])
            out[:, i, j] = m * np.exp(1j * p)
    return Network(freq=np.array(freq), s=out, z0=net.z0.copy(), port_names=list(net.port_names),
                   path=net.path, names_from_file=net.names_from_file)


def renormalize(net: Network, z0: float) -> Network:
    """``net`` referenced to ``z0`` on every port."""
    target = np.full(net.nports, float(z0))
    if np.allclose(net.z0, target):
        return net
    s = z_to_s(s_to_z(net.s, net.z0), target)
    return Network(freq=net.freq, s=s, z0=target, port_names=list(net.port_names),
                   path=net.path, names_from_file=net.names_from_file)


def join(nets: Sequence[Network], aliases: Sequence[str], connections: Sequence[Connection],
         ) -> Tuple[Network, JoinReport]:
    """One network from ``nets`` with every connection made.

    Ports keep their names; a name that occurs in two networks gets
    ``~alias`` appended so every port stays addressable.
    """
    if len(nets) < 2:
        raise ValueError("need at least two networks to connect")
    report = JoinReport()
    used = set()
    for a, pa, b, pb in connections:
        if a == b and pa == pb:
            raise ValueError("a port cannot be connected to itself")
        for k in ((a, pa), (b, pb)):
            if k in used:
                raise ValueError(f"port {aliases[k[0]]}:{nets[k[0]].port_names[k[1]]} "
                                 "is connected twice")
            used.add(k)

    # common grid: the first network's points inside the shared range
    lo = max(n.freq[0] for n in nets)
    hi = min(n.freq[-1] for n in nets)
    if lo > hi:
        raise ValueError("the files share no frequency range")
    f0 = nets[0].freq
    freq = f0[(f0 >= lo * (1 - 1e-12)) & (f0 <= hi * (1 + 1e-12))]
    report.dropped_points = len(f0) - len(freq)
    if len(freq) < 2:
        raise ValueError("fewer than two common frequency points")
    z_ref = float(nets[0].z0[0])
    ready = []
    for net, alias in zip(nets, aliases):
        r = resample(net, freq)
        if r is not net and net is not nets[0]:
            report.freq_interpolated.append(alias)
        q = renormalize(r, z_ref)
        if q is not r:
            report.renormalized.append(alias)
        ready.append(q)

    # block-diagonal S
    offs = np.cumsum([0] + [n.nports for n in ready])
    total = int(offs[-1])
    s = np.zeros((len(freq), total, total), dtype=complex)
    for k, n in enumerate(ready):
        s[:, offs[k]:offs[k + 1], offs[k]:offs[k + 1]] = n.s
    conn = [(int(offs[a] + pa), int(offs[b] + pb)) for a, pa, b, pb in connections]
    c_idx = [i for pair in conn for i in pair]
    k_idx = [i for i in range(total) if i not in set(c_idx)]
    if not k_idx:
        raise ValueError("every port is connected - nothing would be left to analyse")

    if conn:
        m = len(c_idx)
        perm = np.zeros((m, m))
        for t in range(0, m, 2):
            perm[t, t + 1] = perm[t + 1, t] = 1.0
        s_kk = s[:, k_idx][:, :, k_idx]
        s_kc = s[:, k_idx][:, :, c_idx]
        s_ck = s[:, c_idx][:, :, k_idx]
        s_cc = s[:, c_idx][:, :, c_idx]
        lhs = np.eye(m)[None] - perm[None] @ s_cc
        x = np.linalg.solve(lhs, perm[None] @ s_ck)
        s_new = s_kk + s_kc @ x
    else:
        s_new = s

    names_all = []
    for n, alias in zip(ready, aliases):
        names_all += [(nm, alias) for nm in n.port_names]
    names = [names_all[i] for i in k_idx]
    count = {}
    for nm, _ in names:
        count[nm] = count.get(nm, 0) + 1
    out_names = []
    for nm, alias in names:
        if count[nm] > 1:
            new = f"{nm}~{alias}"
            report.renamed.append((nm, new))
            out_names.append(new)
        else:
            out_names.append(nm)
    joined = Network(freq=np.array(freq), s=s_new, z0=np.full(len(k_idx), z_ref),
                     port_names=out_names, path="", names_from_file=True)
    return joined, report


def auto_pairs(ports_a: Sequence[Tuple[str, str, str]], side_a: str,
               ports_b: Sequence[Tuple[str, str, str]], side_b: str,
               ) -> List[Tuple[str, str]]:
    """Pair ports of the same net: ``side_a`` ports of A with ``side_b`` ports of B.

    ``ports_*`` are (port name, net, side).  When a net has several ports on
    that side, they pair up in file order.
    """
    by_net = {}
    for name, net, side in ports_b:
        if net and side == side_b:
            by_net.setdefault(net, []).append(name)
    out = []
    for name, net, side in ports_a:
        if net and side == side_a and by_net.get(net):
            out.append((name, by_net[net].pop(0)))
    return out
