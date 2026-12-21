"""A tiny transient solver for the decks chanxt writes - tests only, no real simulator here.

It knows R, C (trapezoidal), V (DC or PWL), E (a voltage-controlled voltage source) and
an S element whose S-parameters do not change with frequency (a resistive network: its
first point is used).  It runs at an eighth of the .tran step and leaves what PrimeSim
leaves: ``<deck>.pt0`` with a ``time v(...)`` table of the .print probes and
``<deck>.log`` ending with the "successfully completed" line.

    python tests/spice_lite.py deck.sp
"""

from __future__ import annotations

import os
import re
import sys

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from chanxt.tdr import spice_number  # noqa: E402
from chanxt.touchstone import read_touchstone  # noqa: E402

SUB = 8  # internal steps per .tran step


def _lines(text):
    out = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("+") and out:
            out[-1] += " " + line[1:].strip()
        else:
            out.append(line)
    return out


def _num(tok):
    v = spice_number(tok)
    if v is None:
        raise ValueError(f"not a number: {tok!r}")
    return v


def simulate(path):
    """``(t, {probe: v})`` of the deck at ``path``."""
    text = open(path, encoding="utf-8").read()
    elems, model_file, tran, probes = [], None, None, []
    for line in _lines(text):
        low = line.lower()
        if low.startswith(".model"):
            model_file = re.search(r"tstonefile='([^']*)'", line).group(1)
        elif low.startswith(".tran"):
            tok = line.split()
            tran = (_num(tok[1]), _num(tok[2]))
        elif low.startswith(".print"):
            probes += re.findall(r"v\((\w+)\)", low)
        elif not low.startswith("."):
            elems.append(line)
    nodes = {"0": -1}

    def node(name):
        if name not in nodes:
            nodes[name] = len(nodes) - 1
        return nodes[name]

    parsed = []
    for line in elems:
        tok = line.split()
        kind = tok[0][0].upper()
        if kind == "S":
            ns = [node(n) for n in tok[1:] if "=" not in n]
            parsed.append(("S", ns, None))
        elif kind in "RC":
            parsed.append((kind, [node(tok[1]), node(tok[2])], _num(tok[3])))
        elif kind == "V":
            a, b = node(tok[1]), node(tok[2])
            rest = " ".join(tok[3:])
            m = re.search(r"pwl\((.*)\)", rest, re.I)
            if m:
                vals = [_num(x) for x in m.group(1).split()]
                pts = (np.array(vals[0::2]), np.array(vals[1::2]))
            else:
                v = _num(tok[-1])
                pts = (np.array([0.0]), np.array([v]))
            parsed.append(("V", [a, b], pts))
        elif kind == "E":
            parsed.append(("E", [node(tok[1]), node(tok[2]), node(tok[3]), node(tok[4])],
                           _num(tok[5])))
        else:
            raise ValueError(f"spice_lite does not know {tok[0]}")
    n_nodes = len(nodes) - 1
    branches = [e for e in parsed if e[0] in "VE"]
    size = n_nodes + len(branches)
    step, stop = tran
    h = step / SUB

    def stamp_g(a_mat, a, b, g):
        for i, j, s in ((a, a, 1), (b, b, 1), (a, b, -1), (b, a, -1)):
            if i >= 0 and j >= 0:
                a_mat[i, j] += s * g

    def build(with_c):
        a_mat = np.zeros((size, size))
        k = n_nodes
        for kind, ns, val in parsed:
            if kind == "R":
                stamp_g(a_mat, ns[0], ns[1], 1.0 / val)
            elif kind == "C" and with_c:
                stamp_g(a_mat, ns[0], ns[1], 2.0 * val / h)
            elif kind == "S":
                net = read_touchstone(model_file)
                s = net.s[0].real
                z0 = float(net.z0[0])
                y = np.linalg.solve((np.eye(len(s)) + s).T, (np.eye(len(s)) - s).T).T / z0
                for i, ni in enumerate(ns):
                    for j, nj in enumerate(ns):
                        if ni >= 0 and nj >= 0:
                            a_mat[ni, nj] += y[i, j]
            elif kind in "VE":
                a, b = ns[0], ns[1]
                for n_, sgn in ((a, 1), (b, -1)):
                    if n_ >= 0:
                        a_mat[n_, k] += sgn
                        a_mat[k, n_] += sgn
                if kind == "E":
                    for n_, sgn in ((ns[2], -val), (ns[3], val)):
                        if n_ >= 0:
                            a_mat[k, n_] += sgn
                k += 1
        return a_mat

    def rhs(t, caps_j):
        r = np.zeros(size)
        k = n_nodes
        for kind, ns, val in parsed:
            if kind in "VE":
                if kind == "V":
                    r[k] = float(np.interp(t, val[0], val[1]))
                k += 1
        for (a, b), j in caps_j:
            if a >= 0:
                r[a] += j
            if b >= 0:
                r[b] -= j
        return r

    caps = [(ns, val) for kind, ns, val in parsed if kind == "C"]
    # the operating point: capacitors open
    x = np.linalg.solve(build(False) + 1e-15 * np.eye(size), rhs(0.0, []))
    inv = np.linalg.inv(build(True))

    def volt(x, n_):
        return x[n_] if n_ >= 0 else 0.0

    i_c = [0.0] * len(caps)
    n_out = int(np.floor(stop / step + 1e-9)) + 1
    probe_nodes = [nodes[p] for p in probes]
    out = np.empty((n_out, len(probes)))
    out[0] = [volt(x, n_) for n_ in probe_nodes]
    for s_i in range(1, n_out):
        for sub in range(1, SUB + 1):
            t = ((s_i - 1) * SUB + sub) * h
            g_j = []
            for c, ((a, b), cv) in enumerate(caps):
                g = 2.0 * cv / h
                g_j.append(((a, b), g * (volt(x, a) - volt(x, b)) + i_c[c]))
            x_new = inv @ rhs(t, g_j)
            for c, ((a, b), cv) in enumerate(caps):
                g = 2.0 * cv / h
                i_c[c] = g * (volt(x_new, a) - volt(x_new, b)) - g_j[c][1]
            x = x_new
        out[s_i] = [volt(x, n_) for n_ in probe_nodes]
    return np.arange(n_out) * step, {p: out[:, i] for i, p in enumerate(probes)}


def run_deck(path):
    """Simulate ``path`` and leave PrimeSim's outputs next to it."""
    t, cols = simulate(path)
    base = os.path.splitext(path)[0]
    with open(base + ".log", "w") as fh:
        fh.write("PrimeSim SPICE (spice_lite)\n")
    names = list(cols)
    with open(base + ".pt0", "w") as fh:
        fh.write("time " + " ".join(f"v({n})" for n in names) + "\n")
        for i, ti in enumerate(t):
            fh.write(f"{ti:.9e} " + " ".join(f"{cols[n][i]:.9e}" for n in names) + "\n")
    with open(base + ".log", "a") as fh:
        fh.write("PrimeSim successfully completed\n")


if __name__ == "__main__":
    run_deck(sys.argv[1])
