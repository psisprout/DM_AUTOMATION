"""A stand-in for the simulator, only for the tests.

It reads the sources, loads and W lines of the deck and writes a listing the
way HSPICE (.lis) or PrimeSim (.pt0) does.  The channel is a toy (delay, RC and
a neighbour coupling that falls with space): it checks the tool, not physics.

    python fake_spice.py deck.sp hspice|primesim|abort
"""

import math
import re
import sys

import numpy as np

deck, style = sys.argv[1], sys.argv[2]
text = re.sub(r"\n\+", " ", open(deck, encoding="utf-8").read())
if style == "abort":
    open("case.lis", "w").write("**error** (case.sp:9) bad thing\n ***** job aborted\n")
    sys.exit(0)

step, stop = map(float, re.search(r"^\.tran (\S+) (\S+)", text, re.M).groups())
t = np.arange(0, stop + step / 2, step)
src = []
for body in re.findall(r"^Vsrc\d+ \S+ 0 PWL\((.*?)\)", text, re.M):
    n = np.array(body.split(), dtype=float)
    src.append(np.interp(t, n[::2], n[1::2]))
src = np.array(src)
rt = float(re.search(r"^Rtx1 \S+ \S+ (\S+)", text, re.M).group(1))
rr = float(re.search(r"^Rrx1 \S+ \S+ (\S+)", text, re.M).group(1))
length = float(re.search(r"^W2 .* L=(\S+)m$", text, re.M).group(1)) * 1e-3
fan = re.search(r"^W1 .* L=(\S+)m$", text, re.M)
total = length + (float(fan.group(1)) * 1e-3 if fan else 0.0)
space = float(re.search(r"space (\S+) um, length", text).group(1))
er = float(re.search(r"ER=(\S+)", text).group(1))
td = total * math.sqrt(er) / 299792458.0
k = 0.02 + 0.12 * math.exp(-space / 8) * length / (length + 10e-3)
tau = 25e-12 + 1.5e-9 * total
a = math.exp(-step / tau)


def far(gain):
    out = np.empty_like(src)
    for i, v in enumerate(src):
        near = [src[j] for j in (i - 1, i + 1) if 0 <= j < len(src)]
        y = v * gain + k * sum(np.gradient(x, step) for x in near) * 60e-12
        acc, z = y[0], np.empty_like(y)
        for m, q in enumerate(y):
            acc = a * acc + (1 - a) * q
            z[m] = acc
        out[i] = np.interp(t - td, t, z)
    return out


out = far(rr / (rr + rt))
names = [f"out{i + 1}" for i in range(len(src))]
if re.search(r"^Rsa1 ", text, re.M):  # the frequency deck's second channel
    back = 0.5 * src + 0.1 * np.array([np.interp(t - 2 * td, t, v) for v in src])
    out = np.concatenate([out, back, far(0.5)])
    names += [f"{g}{i + 1}" for g in ("sa", "sb") for i in range(len(src))]
if style == "primesim":
    with open("case.pt0", "w") as fh:
        fh.write("time " + " ".join(f"v({n})" for n in names) + "\n")
        np.savetxt(fh, np.column_stack([t, out.T]), fmt="%.8e")
    open("case.log", "w").write("PrimeSim successfully completed\n")
else:
    with open("case.lis", "w") as fh:
        fh.write(" ****** HSPICE -- fake\n")
        for g in range(0, len(names), 4):
            fh.write("x\n\n     time" + "    voltage" * len(names[g:g + 4]) + "\n          " + " ".join(names[g:g + 4]) + "\n")
            np.savetxt(fh, np.column_stack([t, out[g:g + 4].T]), fmt="%.8e")
            fh.write("y\n")
        fh.write(" ***** job concluded\n")
