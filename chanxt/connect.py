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

import difflib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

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
                   path=net.path, names_from_file=net.names_from_file,
                   data_format=net.data_format, freq_unit=net.freq_unit)


def renormalize(net: Network, z0: float) -> Network:
    """``net`` referenced to ``z0`` on every port."""
    target = np.full(net.nports, float(z0))
    if np.allclose(net.z0, target):
        return net
    s = z_to_s(s_to_z(net.s, net.z0), target)
    return Network(freq=net.freq, s=s, z0=target, port_names=list(net.port_names),
                   path=net.path, names_from_file=net.names_from_file,
                   data_format=net.data_format, freq_unit=net.freq_unit)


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
                     port_names=out_names, path="", names_from_file=True,
                     data_format=nets[0].data_format, freq_unit=nets[0].freq_unit)
    return joined, report


# ----------------------------------------------------------------------
# matching ports of two files by net name
# ----------------------------------------------------------------------

#: a whole token that says which leg of a differential pair this is
_POL_TOKENS = {"t": "+", "p": "+", "pos": "+", "plus": "+",
               "c": "-", "n": "-", "b": "-", "neg": "-", "minus": "-", "bar": "-"}
#: tokens that mean polarity on their own; a lone "b" can also be channel B,
#: so it counts only when the same name without it is in the file
_POL_ALONE = {k for k in _POL_TOKENS if k != "b"}
#: polarity letter glued to the end of the word (wckt / wckc, wckp / wckn, wckb)
_POL_SWAP = {"t": "c", "c": "t", "p": "n", "n": "p"}
MIN_SIMILARITY = 0.6


@dataclass
class NetKey:
    """What a net name says once the spelling is set aside.

    ``word`` is the name proper (the letters glued to the index: ``wck`` in
    ``lp5x_wck0_n``), ``index`` its number, ``pol`` "+" / "-" for the legs of
    a differential pair (None for single-ended), ``other`` the remaining
    words and numbers (prefixes such as ``lp5x``, channel numbers).
    """

    name: str
    word: str
    index: Optional[int]
    pol: Optional[str]
    other_words: Tuple[str, ...]
    other_nums: Tuple[int, ...]
    mark: str = ""  # the letter or word that gave the polarity


def _runs(name: str) -> List[List[str]]:
    toks = [t for t in re.split(r"[^a-z0-9]+", name.lower()) if t]
    return [re.findall(r"[a-z]+|\d+", t) for t in toks]


def _is_tag(tok: List[str]) -> bool:
    """lp5x, ddr5x: a number with letters after it inside one token."""
    return any(r.isdigit() and i + 1 < len(tok) for i, r in enumerate(tok))


def _raw_key(name: str) -> NetKey:
    toks = _runs(name)
    pol, mark = None, ""
    # explicit polarity: a last token of its own (wck0_n, dqs_t) ...
    if len(toks) > 1 and len(toks[-1]) == 1 and toks[-1][0] in _POL_ALONE:
        mark = toks.pop()[0]
        pol = _POL_TOKENS[mark]
    # ... or one letter right after the index (wck0n, dqs0t)
    elif toks and len(toks[-1]) >= 3 and toks[-1][-2].isdigit() and toks[-1][-1] in _POL_SWAP:
        mark = toks[-1].pop()
        pol = _POL_TOKENS[mark]
    # ... or one letter in front of the index (dqs_t0)
    elif len(toks) > 1 and len(toks[-1]) == 2 and toks[-1][0] in _POL_SWAP and toks[-1][1].isdigit():
        mark = toks[-1].pop(0)
        pol = _POL_TOKENS[mark]
    # a token with letters after its number (lp5x) is a tag, not name + index
    toks = [["".join(tok)] if _is_tag(tok) else tok for tok in toks]
    flat = [(ti, ri, r) for ti, tok in enumerate(toks) for ri, r in enumerate(tok)]
    # the index: the last number ending its token, unless a later token holds a
    # word (ddr5_reset_n: the 5 is a prefix, reset has no index)
    digits = []
    for ti, ri, r in flat:
        if r.isdigit() and ri == len(toks[ti]) - 1 and not any(
                x.isalpha() and len(x) >= 2 for tok in toks[ti + 1:] for x in tok):
            digits.append((ti, ri, r))
    index, word, used = None, "", set()
    if digits:
        ti, ri, r = digits[-1]
        index = int(r)
        used.add((ti, ri))
        if ri > 0 and toks[ti][ri - 1].isalpha():
            word = toks[ti][ri - 1]
            used.add((ti, ri - 1))
        else:
            for tj in range(ti - 1, -1, -1):
                letters = [(rj, x) for rj, x in enumerate(toks[tj]) if x.isalpha() and len(x) >= 2]
                if letters:
                    rj, word = letters[-1]
                    used.add((tj, rj))
                    break
    if not word:
        letters = [(ti, ri, r) for ti, ri, r in flat if r.isalpha() and (ti, ri) not in used]
        longer = [x for x in letters if len(x[2]) >= 2] or letters
        if longer:
            ti, ri, word = longer[-1]
            used.add((ti, ri))
    other_w = tuple(r for ti, ri, r in flat if (ti, ri) not in used and not r.isdigit())
    other_n = tuple(int(r) for ti, ri, r in flat if (ti, ri) not in used and r.isdigit())
    return NetKey(name, word, index, pol, other_w, other_n, mark)


def net_keys(names: Sequence[str]) -> Dict[str, NetKey]:
    """:class:`NetKey` of every net, reading glued polarity letters from the
    pairs present in the same file (``swck`` / ``swckb``, ``pwck`` / ``nwck``,
    ``wckt`` / ``wckc``)."""
    keys = {n: _raw_key(n) for n in names}
    # X / X_b and X0 / X0b: the "b" is the complement
    lower = {n.lower(): n for n in names}
    for n in names:
        low = n.lower()
        m = re.match(r"^(.*?)[^a-z0-9]+b$", low) or re.match(r"^(.*\d)b$", low)
        if m and m.group(1) in lower and keys[lower[m.group(1)]].pol is None:
            base = lower[m.group(1)]
            k = _raw_key(base)
            keys[n] = NetKey(n, k.word, k.index, "-", k.other_words, k.other_nums)
            keys[base].pol = "+"
    words = {}
    for k in keys.values():
        if k.pol is None:
            words.setdefault((k.index, k.other_nums), {})[k.word] = k
    for group in words.values():
        for w, k in list(group.items()):
            if k.pol is not None or len(w) < 3:
                continue
            partner, mine, theirs, stem = None, None, None, None
            if w.endswith("b") and w[:-1] in group:  # X / Xb
                partner, mine, theirs, stem = group[w[:-1]], "-", "+", w[:-1]
            elif w[-1] in _POL_SWAP and w[:-1] + _POL_SWAP[w[-1]] in group:  # Xt / Xc
                partner = group[w[:-1] + _POL_SWAP[w[-1]]]
                mine = _POL_TOKENS[w[-1]]
                theirs = "-" if mine == "+" else "+"
                stem = w[:-1]
            elif w[0] in "pn" and ("n" if w[0] == "p" else "p") + w[1:] in group:  # pX / nX
                partner = group[("n" if w[0] == "p" else "p") + w[1:]]
                mine = _POL_TOKENS[w[0]]
                theirs = "-" if mine == "+" else "+"
                stem = w[1:]
            if partner is None or partner.pol is not None:
                continue
            k.pol, k.word = mine, stem
            partner.pol, partner.word = theirs, stem
    # an _n with no _p in the file is not a leg: reset_n, cs_n are active-low
    # names of single-ended nets (a lone _t or _c still is one leg)
    legs = {}
    for k in keys.values():
        if k.pol:
            legs.setdefault((k.word, k.index, k.other_nums), set()).add(k.pol)
    for k in keys.values():
        if k.mark in ("n", "neg", "bar") and len(legs[(k.word, k.index, k.other_nums)]) < 2:
            k.pol = None
    return keys


#: signal words a group name is reduced to (swck / pwck / nwck -> WCK)
NET_BASES = ("wck", "rdqs", "dqs", "dq", "dmi", "dm", "ca", "cs", "ck", "cke", "reset", "zq", "odt")
_NOT_CHANNEL = (set(_POL_TOKENS) | {"t", "c", "n", "p"}) - {"b"}  # a "b" left over is channel B


def net_group(k: NetKey) -> Tuple[str, str]:
    """``(group, channel)`` of a net: ``LP5X_DQ3_A`` -> ("DQ", "A"), ``swckb0`` ->
    ("WCK", ""), ``CH1_DM0`` -> ("DM", "1"), ``DQ12_CH2`` -> ("DQ", "2")."""
    word, ow, on = k.word, list(k.other_words), list(k.other_nums)
    chan = ""
    if word == "ch" and k.index is not None:  # DQ12_CH2: the index belongs to the channel
        chan = str(k.index)
        word = next((w for w in reversed(ow) if len(w) >= 2 and w != "ch"), word)
    if word not in NET_BASES:
        for b in NET_BASES:
            if len(word) == len(b) + 1 and word.endswith(b) and word[0] in "spn":
                word = b
                break
    if not chan:
        for w in ow:
            m = re.match(r"^ch([a-z]|\d+)?$", w)
            if m:
                chan = (m.group(1) or (str(on[0]) if on else "")).upper()
                break
        else:
            singles = [w for w in ow if len(w) == 1 and w not in _NOT_CHANNEL]
            if singles:
                chan = singles[-1].upper()
    return word.upper(), chan


def net_groups(names: Sequence[str]) -> Dict[str, Tuple[str, str]]:
    """:func:`net_group` of every name (read together, as :func:`net_keys`)."""
    return {n: net_group(k) for n, k in net_keys(names).items()}


#: words that name the same signal
SYNONYMS = {"clk": "ck", "rst": "reset", "dm": "dmi"}


def word_similarity(a: str, b: str) -> float:
    """How alike two signal words are.

    Equal (after :data:`SYNONYMS`) is 1.  One may carry a short prefix the
    other lacks (``s``wck, ``p``wck): 0.75-0.95.  A different ending is never
    similar - ``dq``/``dqs``, ``ck``/``cke``, ``ca``/``cab`` are different nets.
    Longer words (4+) also pass on a close spelling.
    """
    if not a or not b:
        return 0.0
    a, b = SYNONYMS.get(a, a), SYNONYMS.get(b, b)
    if a == b:
        return 1.0
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    if len(short) >= 2 and long_.endswith(short) and len(long_) - len(short) <= 2:
        return 0.75 + 0.2 * len(short) / len(long_)
    if len(short) >= 4:
        ratio = difflib.SequenceMatcher(None, a, b).ratio()
        if ratio >= 0.85:
            return 0.9 * ratio
    return 0.0


def _expand(words) -> set:
    """Other words, plus the letter a short one ends with (cha -> a: channel A = _A)."""
    out = set()
    for w in words:
        out.add(w)
        if 2 <= len(w) <= 3 and w[-1].isalpha():
            out.add(w[-1])
    return out


def key_similarity(a: NetKey, b: NetKey) -> float:
    """0 (different nets) .. 1 (same net, spelled differently)."""
    if a.index != b.index:
        return 0.0
    if a.pol != b.pol:
        # an unmarked net may be the true leg of a pair the other file marks
        if not ((a.pol is None and b.pol == "+") or (b.pol is None and a.pol == "+")):
            return 0.0
        if word_similarity(a.word, b.word) < 0.9:  # dq0 must not become dqs0_t
            return 0.0
        penalty = 0.05
    else:
        penalty = 0.0
    w = word_similarity(a.word, b.word)
    if w < MIN_SIMILARITY:
        return 0.0
    sa, sb = _expand(a.other_words), _expand(b.other_words)
    words = len(sa & sb) / len(sa | sb) if (sa or sb) else 1.0
    nums = 1.0 if a.other_nums == b.other_nums else (0.5 if not a.other_nums or not b.other_nums
                                                     else 0.0)
    return max(0.0, min(0.99, 0.9 * w + 0.05 * words + 0.05 * nums - penalty))


def match_pairs(ports_a: Sequence[Tuple[str, str, str]], side_a: str,
                ports_b: Sequence[Tuple[str, str, str]], side_b: str,
                similar: bool = True) -> List[Tuple[str, str, float, bool]]:
    """Pair ports of the same net: ``side_a`` ports of A with ``side_b`` ports of B.

    ``ports_*`` are (port name, net, side).  Nets equal (ignoring case) pair
    first, with score 1.  With ``similar``, the nets left over pair by
    :func:`key_similarity` (``swckb0`` = ``lp5x_wck0_n``), best score first.
    A net with several ports on that side pairs its ports in file order.
    Returns (port A, port B, score, tie); ``tie`` is True when another free
    net scored as well when this pair was taken (check it by hand).
    """
    def by_net(ports, side):
        out: Dict[str, List[str]] = {}
        for name, net, sd in ports:
            if net and sd == side:
                out.setdefault(net, []).append(name)
        return out

    na, nb = by_net(ports_a, side_a), by_net(ports_b, side_b)
    lower_b: Dict[str, str] = {}
    for net in nb:
        lower_b.setdefault(net.lower(), net)
    net_pairs: List[Tuple[str, str, float]] = []
    used_b = set()
    for net in na:
        other = lower_b.get(net.lower())
        if other is not None and other not in used_b:
            net_pairs.append((net, other, 1.0, False))
            used_b.add(other)
    if similar:
        used_a = {x[0] for x in net_pairs}
        ka = net_keys(list(na))
        kb = net_keys(list(nb))
        free_b: Dict[Optional[int], List[str]] = {}
        for net in nb:
            if net not in used_b:
                free_b.setdefault(kb[net].index, []).append(net)
        order_a = {n: i for i, n in enumerate(na)}
        order_b = {n: i for i, n in enumerate(nb)}
        cand = []
        for net in na:
            if net in used_a:
                continue
            k = ka[net]
            for other in free_b.get(k.index, []):
                score = key_similarity(k, kb[other])
                if score > 0:
                    cand.append((-score, order_a[net], order_b[other], net, other, score))
        cand.sort()
        for i, (_, _, _, a, b, score) in enumerate(cand):
            if a in used_a or b in used_b:
                continue
            tie = any(abs(c[5] - score) < 0.005 and c[3] not in used_a and c[4] not in used_b
                      and (c[3] == a) != (c[4] == b) for c in cand[i + 1:])
            net_pairs.append((a, b, round(score, 3), tie))
            used_a.add(a)
            used_b.add(b)
    out = []
    pos_a = {n: i for i, n in enumerate(na)}
    for a, b, score, tie in sorted(net_pairs, key=lambda x: pos_a[x[0]]):
        for pa, pb in zip(na[a], nb[b]):
            out.append((pa, pb, score, tie))
    return out


def auto_pairs(ports_a: Sequence[Tuple[str, str, str]], side_a: str,
               ports_b: Sequence[Tuple[str, str, str]], side_b: str,
               similar: bool = False) -> List[Tuple[str, str]]:
    """:func:`match_pairs` without the scores (exact net names unless ``similar``)."""
    return [(a, b) for a, b, _, _ in match_pairs(ports_a, side_a, ports_b, side_b, similar)]
