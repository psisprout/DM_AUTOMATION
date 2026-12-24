#!/usr/bin/env python3
"""Compare package loop R/L (bump-to-decap, bump-to-ball) across Touchstone files.

    python pkg_rl.py ports A.s20p -o ports.csv          # draft a port map, then review it
    python pkg_rl.py compare A.s20p B.s20p --ports ports.csv -o result

The first file given to `compare` is the reference for the delta columns.
"""
import argparse
import csv
import json
import math
import re
import sys
import warnings
from dataclasses import dataclass
from pathlib import Path

import numpy as np

TYPES = ("bump", "decap", "ball", "ignore")
MAX_FILES = 8  # the report has eight distinguishable line colours
UNITS = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}


class PkgError(Exception):
    """A problem with the input that the user can fix."""


# ---------------------------------------------------------------- Touchstone

@dataclass
class Network:
    path: Path
    freq: np.ndarray   # (F,) Hz
    s: np.ndarray      # (F, N, N)
    z0: np.ndarray     # (N,) real reference impedances
    names: dict        # 1-based port number -> name, from comments (may be empty)

    @property
    def nports(self):
        return self.s.shape[1]


# "! Port[1] = name", "! Port 1: name", "! [Port 1] name"
_PORT_COMMENT = re.compile(
    r"^!\s*(?:\[\s*port\s*(\d+)\s*\]\s*[:=]?|port\s*(?:\[\s*(\d+)\s*\]|\(\s*(\d+)\s*\)|_?(\d+))\s*[:=])\s*(\S.*?)\s*$",
    re.I)


def _to_floats(lines, path):
    text = " ".join(lines)
    with warnings.catch_warnings():
        warnings.simplefilter("error", DeprecationWarning)
        try:
            return np.fromstring(text, sep=" ")
        except (DeprecationWarning, ValueError):
            raise PkgError(f"{path.name}: non-numeric text in the data section") from None


def read_touchstone(path):
    path = Path(path)
    m = re.fullmatch(r"\.s(\d+)p", path.suffix, re.I)
    n = int(m.group(1)) if m else None
    unit, fmt, ref = 1e9, "MA", [50.0]
    names, chunks, lines = {}, [], []
    option_seen, order_12_21, v2, reading_ref = False, False, False, False

    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError as e:
        raise PkgError(f"cannot read {path}: {e.strerror}") from None
    with fh:
        for raw in fh:
            line = raw.strip()
            if line.startswith("!"):
                pm = _PORT_COMMENT.match(line)
                if pm:
                    names.setdefault(int(next(g for g in pm.groups()[:4] if g)), pm.group(5))
                continue
            line = line.split("!", 1)[0].strip()
            if not line:
                continue
            if line.startswith("#"):
                if option_seen:
                    continue
                option_seen = True
                tok = line[1:].upper().split()
                i = 0
                while i < len(tok):
                    t = tok[i]
                    if t in UNITS:
                        unit = UNITS[t]
                    elif t in ("MA", "DB", "RI"):
                        fmt = t
                    elif t in ("Y", "Z", "G", "H"):
                        raise PkgError(f"{path.name}: contains {t}-parameters; S-parameters are required")
                    elif t == "R":
                        try:
                            ref = [float(x) for x in tok[i + 1:]]
                        except ValueError:
                            ref = []
                        if not ref:
                            raise PkgError(f"{path.name}: unsupported reference impedance in '{line}'")
                        break
                    i += 1
                continue
            if line.startswith("["):
                key, _, rest = line[1:].partition("]")
                key, rest = key.strip().lower(), rest.strip()
                reading_ref = False
                if key == "version":
                    v2 = True
                elif key == "number of ports":
                    n = int(rest)
                elif key == "two-port data order":
                    order_12_21 = rest.startswith("12")
                elif key == "matrix format" and rest.lower() != "full":
                    raise PkgError(f"{path.name}: [Matrix Format] {rest} is not supported; export as Full")
                elif key.startswith("mixed-mode"):
                    raise PkgError(f"{path.name}: mixed-mode data is not supported")
                elif key == "reference":
                    ref, reading_ref = [float(x) for x in rest.split()], True
                elif key in ("noise data", "end"):
                    break
                continue
            if reading_ref:
                ref += [float(x) for x in line.split()]
                continue
            if n == 2 and not v2 and len(line.split()) == 5:
                break  # version 1 noise block
            lines.append(line)
            if len(lines) >= 20000:
                chunks.append(_to_floats(lines, path))
                lines = []
    if lines:
        chunks.append(_to_floats(lines, path))
    if n is None:
        raise PkgError(f"{path.name}: port count unknown (expected a .sNp extension)")
    if not chunks:
        raise PkgError(f"{path.name}: no data")
    data, width = np.concatenate(chunks), 1 + 2 * n * n
    if data.size % width:
        raise PkgError(f"{path.name}: {data.size} values do not fit a {n}-port file (truncated, or wrong extension?)")
    data = data.reshape(-1, width)
    freq = data[:, 0] * unit
    if np.any(np.diff(freq) <= 0):
        raise PkgError(f"{path.name}: frequencies are not increasing")
    a, b = data[:, 1::2], data[:, 2::2]
    if fmt == "RI":
        s = a + 1j * b
    else:
        s = (10 ** (a / 20) if fmt == "DB" else a) * np.exp(1j * np.deg2rad(b))
    s = s.reshape(-1, n, n)
    if n == 2 and not order_12_21:
        s = s.transpose(0, 2, 1)  # two-port files list S21 before S12
    if len(ref) == 1:
        ref = ref * n
    if len(ref) != n or min(ref) <= 0:
        raise PkgError(f"{path.name}: expected {n} positive reference impedances, got {ref}")
    if not np.isfinite(s).all():
        raise PkgError(f"{path.name}: data contains NaN or infinity")
    return Network(path, freq, s, np.array(ref), names)


# ------------------------------------------------------------------ port map

@dataclass
class Port:
    num: int
    name: str
    type: str
    net: str


_TYPE_TOKENS = {
    "bump": re.compile(r"(?:u?bumps?|die|c4)\d*", re.I),
    "decap": re.compile(r"(?:de?caps?|caps?|dsc|lsc)\d*|c\d+", re.I),
    "ball": re.compile(r"(?:balls?|bga)\d*", re.I),
}


def guess_port(num, name):
    """Guess type and net from a port name such as BUMP_VDD_CPU_1 or VDD_CPU_C12."""
    tokens = [t for t in re.split(r"[^A-Za-z0-9]+", name) if t]
    hits = [next((k for k, rx in _TYPE_TOKENS.items() if rx.fullmatch(t)), None) for t in tokens]
    found = {h for h in hits if h}
    if "bump" in found and any(t.lower() == "c4" for t in tokens):
        # "C4" is also a capacitor designator when another token already says decap
        if any(re.fullmatch(r"(?:de?caps?|caps?)\d*", t, re.I) for t in tokens):
            found = {"decap"}
    rest = [t for t, h in zip(tokens, hits) if not h]
    if len(rest) > 1 and rest[-1].isdigit():
        rest.pop()
    return Port(num, name, found.pop() if len(found) == 1 else "", "_".join(rest))


def guess_ports(net):
    return [guess_port(i, net.names.get(i, "")) for i in range(1, net.nports + 1)]


def write_ports(ports, fh):
    w = csv.writer(fh, lineterminator="\n")
    w.writerow(["port", "name", "type", "net"])
    w.writerows([p.num, p.name, p.type, p.net] for p in ports)


def read_ports(path):
    try:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            rows = list(csv.DictReader(fh))
    except OSError as e:
        raise PkgError(f"cannot read {path}: {e.strerror}") from None
    if not rows or not {"port", "type", "net"} <= set(rows[0]):
        raise PkgError(f"{path}: needs the columns port,name,type,net")
    try:
        return [Port(int(r["port"]), (r.get("name") or "").strip(),
                     (r["type"] or "").strip().lower(), (r["net"] or "").strip()) for r in rows]
    except ValueError:
        raise PkgError(f"{path}: the port column must contain integers") from None


def check_ports(ports, nports):
    if sorted(p.num for p in ports) != list(range(1, nports + 1)):
        raise PkgError(f"port map must list each of ports 1..{nports} exactly once")
    bad = [p for p in ports if p.type not in TYPES or (p.type != "ignore" and not p.net)]
    if bad:
        listing = "\n".join(f"  port {p.num}: name={p.name!r} type={p.type!r} net={p.net!r}" for p in bad[:20])
        raise PkgError(f"{len(bad)} port(s) lack a valid type ({'/'.join(TYPES)}) or net:\n{listing}\n"
                       "Draft a map with 'pkg_rl.py ports FILE -o ports.csv', fix it, and pass --ports ports.csv")


def check_same_ports(nets, ignore_names=False):
    ref = nets[0]
    for n in nets[1:]:
        if n.nports != ref.nports:
            raise PkgError(f"{n.path.name} has {n.nports} ports but {ref.path.name} has {ref.nports}")
        diff = [i for i in sorted(ref.names.keys() & n.names.keys()) if ref.names[i] != n.names[i]]
        if diff and not ignore_names:
            i = diff[0]
            raise PkgError(f"{len(diff)} port name(s) differ between {ref.path.name} and {n.path.name}, "
                           f"e.g. port {i}: {ref.names[i]!r} vs {n.names[i]!r}. "
                           "If the port order really is the same, add --ignore-names")


# --------------------------------------------------------------- calculation

def input_impedance(net, src, dst, each=False, chunk=64):
    """Impedance into the tied `src` ports with `dst` shorted and all others open.

    Ports are 0-based. Returns (F,) with every dst shorted together. With each=True
    returns (len(dst), F), where only one dst is shorted at a time.

    The terminations are imposed on the incident waves a (V = sqrt(z0)(I+S)a,
    I = (I-S)a/sqrt(z0)). This avoids an explicit Z or Y matrix, either of which can
    be close to singular for a low-impedance package at low frequency.
    """
    n = net.nports
    eye = np.eye(n)
    root = np.sqrt(net.z0)
    src, dst = np.asarray(src), np.asarray(dst)
    out = np.empty((len(dst) if each else 1, len(net.freq)), complex)
    for lo in range(0, len(net.freq), chunk):
        s = net.s[lo:lo + chunk]
        volt = root[None, :, None] * (eye + s)
        curr = (eye - s) / root[None, :, None]
        m = curr.copy()
        m[:, src] = volt[:, src]
        if not each:
            m[:, dst] = volt[:, dst]
        rhs = np.zeros((len(s), n, 1 + (len(dst) if each else 0)), complex)
        rhs[:, src, 0] = 1.0
        if each:
            rhs[:, dst, 1 + np.arange(len(dst))] = 1.0
        with np.errstate(all="ignore"):
            try:
                x = np.linalg.solve(m, rhs)
            except np.linalg.LinAlgError:
                raise PkgError(f"{net.path.name}: singular S-matrix near {net.freq[lo]:.4g} Hz") from None
            total = curr[:, src].sum(axis=1)                      # (f, n)
            i_x = np.einsum("fn,fnk->fk", total, x)
            if not each:
                out[0, lo:lo + chunk] = 1 / i_x[:, 0]
                continue
            # Opening -> shorting one dst changes one matrix row: rank-1 update.
            w = volt[:, dst] - curr[:, dst]                       # (f, d, n)
            wx = np.einsum("fdn,fnk->fdk", w, x)
            d = np.arange(len(dst))
            cur = i_x[:, :1] - i_x[:, 1:] * wx[:, d, 0] / (1 + wx[:, d, d + 1])
            out[:, lo:lo + chunk] = (1 / cur).T
    return out if each else out[0]


def impedance_per_source(net, src, dst, chunk=64):
    """Impedance into each `src` port alone, the other src ports open, all `dst` shorted.

    Returns (len(src), F). Drives 1 A into one src at a time, so one matrix serves all.
    """
    n = net.nports
    eye, root = np.eye(n), np.sqrt(net.z0)
    src, dst = np.asarray(src), np.asarray(dst)
    k = np.arange(len(src))
    out = np.empty((len(src), len(net.freq)), complex)
    for lo in range(0, len(net.freq), chunk):
        s = net.s[lo:lo + chunk]
        volt = root[None, :, None] * (eye + s)
        m = (eye - s) / root[None, :, None]
        m[:, dst] = volt[:, dst]
        rhs = np.zeros((len(s), n, len(src)), complex)
        rhs[:, src, k] = 1.0
        try:
            x = np.linalg.solve(m, rhs)
        except np.linalg.LinAlgError:
            raise PkgError(f"{net.path.name}: singular S-matrix near {net.freq[lo]:.4g} Hz") from None
        out[:, lo:lo + chunk] = np.einsum("fkn,fnk->kf", volt[:, src], x)
    return out


def build_paths(ports):
    """List (net, kind, bump ports, target ports) jobs in port-map order."""
    jobs, notes = [], []
    for net in dict.fromkeys(p.net for p in ports if p.type != "ignore"):
        group = {t: [p for p in ports if p.net == net and p.type == t] for t in TYPES}
        if not group["bump"]:
            notes.append(f"net {net}: no bump port, skipped")
            continue
        for t in ("decap", "ball"):
            if group[t]:
                jobs.append((net, t, group["bump"], group[t]))
            else:
                notes.append(f"net {net}: no {t} port, bump-to-{t} skipped")
    if not jobs:
        raise PkgError("no net has both a bump and a decap/ball port; check the port map.\n" + "\n".join(notes))
    return jobs, notes


def analyse(net, jobs, individual=True):
    """Return [(net, kind, bump, target, R[ohm], L[H])] in job order.

    "all" means tied together (bump) or shorted together (target).
    """
    keep = net.freq > 0
    net = Network(net.path, net.freq[keep], net.s[keep], net.z0, net.names)
    if not len(net.freq):
        raise PkgError(f"{net.path.name}: only has a DC point, so L cannot be computed")
    omega = 2 * np.pi * net.freq
    rows = []
    def tag(p):
        return f"{p.num}:{p.name}" if p.name else f"port {p.num}"

    for name, kind, bumps, targets in jobs:
        src, dst = [p.num - 1 for p in bumps], [p.num - 1 for p in targets]
        z = [("all", "all", input_impedance(net, src, dst))]
        if individual and len(src) > 1:
            z += [(tag(p), "all", zi) for p, zi in zip(bumps, impedance_per_source(net, src, dst))]
        if individual and len(dst) > 1:
            z += [("all", tag(p), zi) for p, zi in zip(targets, input_impedance(net, src, dst, each=True))]
        rows += [(name, kind, bump, target, zz.real, zz.imag / omega) for bump, target, zz in z]
    return net.freq, rows


def interp(freq, y, targets):
    """Interpolate against log frequency; NaN outside the simulated range."""
    targets = np.asarray(targets, float)
    tol = 1e-9
    t = np.where(np.abs(targets / freq[0] - 1) < tol, freq[0], targets)
    t = np.where(np.abs(t / freq[-1] - 1) < tol, freq[-1], t)
    return np.interp(np.log(t), np.log(freq), y, left=np.nan, right=np.nan)


# -------------------------------------------------------------------- output

def parse_freq(text):
    m = re.fullmatch(r"\s*([0-9.]+(?:e[+-]?\d+)?)\s*([kMG]?)(?:Hz)?\s*", text, re.I)
    try:
        value = float(m.group(1)) * {"": 1, "k": 1e3, "m": 1e6, "g": 1e9}[m.group(2).lower()]
    except (AttributeError, ValueError):
        value = 0
    if value <= 0:
        raise argparse.ArgumentTypeError(f"bad frequency {text!r} (examples: 1M, 100MHz, 2.5e6)")
    return value


def fmt_freq(f):
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= scale:
            return f"{f / scale:g} {unit}"
    return f"{f:g} Hz"


def write_csvs(outdir, labels, results, freqs):
    def num(x):
        return f"{x:.6g}" if math.isfinite(x) else ""

    def delta(x, ref):
        return f"{(x / ref - 1) * 100:.2f}" if math.isfinite(x) and math.isfinite(ref) and ref > 0 else ""

    with open(outdir / "summary.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        head = ["net", "path", "bump", "target", "freq_Hz"]
        for q in ("R_mOhm", "L_pH"):
            head += [f"{q} {l}" for l in labels] + [f"d{q[0]}_% {l}" for l in labels[1:]]
        w.writerow(head)
        for i, (net, kind, bump, target, *_) in enumerate(results[0][1]):
            vals = [[interp(f, rows[i][c], freqs) * k for f, rows in results] for c, k in ((4, 1e3), (5, 1e12))]
            for j, fr in enumerate(freqs):
                row = [net, f"bump-to-{kind}", bump, target, f"{fr:g}"]
                for q in vals:
                    row += [num(v[j]) for v in q] + [delta(v[j], q[0][j]) for v in q[1:]]
                w.writerow(row)
    with open(outdir / "sweep.csv", "w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["file", "net", "path", "bump", "target", "freq_Hz", "R_mOhm", "L_pH"])
        for label, (f, rows) in zip(labels, results):
            for net, kind, bump, target, r, l in rows:
                w.writerows([label, net, f"bump-to-{kind}", bump, target, f"{a:.9g}", num(b * 1e3), num(c * 1e12)]
                            for a, b, c in zip(f, r, l))


def write_report(outdir, labels, nets, results, freqs, ports, notes):
    def arr(a):
        return [float(f"{v:.6g}") if math.isfinite(v) else None for v in a]

    data = {
        "files": [{"label": l, "name": n.path.name, "freq": [float(f"{v:.9g}") for v in f]}
                  for l, n, (f, _) in zip(labels, nets, results)],
        "freqs": [{"hz": f, "label": fmt_freq(f)} for f in freqs],
        "paths": [{"net": row[0], "kind": row[1], "bump": row[2], "target": row[3],
                   "r": [arr(rows[i][4] * 1e3) for _, rows in results],
                   "l": [arr(rows[i][5] * 1e12) for _, rows in results],
                   "rAt": [arr(interp(f, rows[i][4], freqs) * 1e3) for f, rows in results],
                   "lAt": [arr(interp(f, rows[i][5], freqs) * 1e12) for f, rows in results]}
                  for i, row in enumerate(results[0][1])],
        "ports": [[p.num, p.name, p.type, p.net] for p in ports],
        "notes": notes,
    }
    template = Path(__file__).with_name("report_template.html").read_text(encoding="utf-8")
    payload = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    (outdir / "report.html").write_text(template.replace("__DATA__", payload), encoding="utf-8")


def sanity_notes(labels, results):
    notes = []
    for label, (f, rows) in zip(labels, results):
        for net, kind, bump, target, r, l in rows:
            where = f"{net} bump-to-{kind} [{bump} -> {target}]"
            if not (l[0] > 0 and r[0] < 10):
                notes.append(f"{label}: {where} looks disconnected at {fmt_freq(f[0])} "
                             f"(R={r[0]:.3g} ohm, L={l[0] * 1e12:.3g} pH); check the port map")
            elif r.min() < 0:
                notes.append(f"{label}: {where} has negative R at "
                             f"{fmt_freq(f[r.argmin()])}; the S-parameters lack precision or are non-passive")
    return notes


def print_summary(labels, results, freqs):
    for j, fr in enumerate(freqs):
        print(f"\n@ {fmt_freq(fr)}   (delta vs {labels[0]})")
        for i, (net, kind, bump, target, *_) in enumerate(results[0][1]):
            if target != "all":
                continue
            print(f"  {net}  bump-to-{kind}" + ("" if bump == "all" else f"  [{bump}]"))
            base = None
            for label, (f, rows) in zip(labels, results):
                r = interp(f, rows[i][4], [fr])[0] * 1e3
                l = interp(f, rows[i][5], [fr])[0] * 1e12
                line = f"    {label:<24} R {r:10.4g} mOhm   L {l:10.4g} pH"
                if base and base[0] > 0 and base[1] > 0:
                    line += f"   dR {(r / base[0] - 1) * 100:+7.1f}%  dL {(l / base[1] - 1) * 100:+7.1f}%"
                base = base or (r, l)
                print(line)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Compare package loop R/L from S-parameters.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ports", help="draft a port map CSV from the port names in a file")
    p.add_argument("file")
    p.add_argument("-o", "--output", help="CSV to create (default: print)")
    c = sub.add_parser("compare", help="compare files; the first one is the reference")
    c.add_argument("files", nargs="+")
    c.add_argument("--ports", help="port map CSV (default: guess from the port names)")
    c.add_argument("--labels", help="comma-separated labels, one per file")
    c.add_argument("--freqs", default="1M,10M,100M", help="table frequencies (default: %(default)s)")
    c.add_argument("--no-individual", action="store_true", help="skip the per-bump and per-target results")
    c.add_argument("--ignore-names", action="store_true", help="allow port names to differ between files")
    c.add_argument("-o", "--output", default="pkg_rl_result", help="output folder (default: %(default)s)")
    args = ap.parse_args(argv)
    try:
        if args.cmd == "ports":
            ports = guess_ports(read_touchstone(args.file))
            if args.output:
                try:
                    with open(args.output, "x", encoding="utf-8-sig", newline="") as fh:
                        write_ports(ports, fh)
                except FileExistsError:
                    raise PkgError(f"{args.output} already exists; not overwriting it") from None
                blank = sum(not p.type or not p.net for p in ports)
                print(f"wrote {args.output}: {len(ports)} ports, {blank} to fill in. Review type and net before comparing.")
            else:
                write_ports(ports, sys.stdout)
            return 0

        try:
            freqs = [parse_freq(t) for t in args.freqs.split(",")]
        except argparse.ArgumentTypeError as e:
            raise PkgError(str(e)) from None
        if len(args.files) > MAX_FILES:
            raise PkgError(f"at most {MAX_FILES} files can be compared at once")
        labels = [t.strip() for t in args.labels.split(",")] if args.labels else [Path(f).stem for f in args.files]
        if len(labels) != len(args.files):
            raise PkgError(f"{len(labels)} labels given for {len(args.files)} files")
        if len(set(labels)) != len(labels):
            raise PkgError("labels are not unique; set them with --labels A,B,...")
        nets = [read_touchstone(f) for f in args.files]
        check_same_ports(nets, args.ignore_names)
        ports = read_ports(args.ports) if args.ports else guess_ports(nets[0])
        check_ports(ports, nets[0].nports)
        jobs, notes = build_paths(ports)
        if not args.ports:
            notes.insert(0, "port types and nets were guessed from the port names; review the port map")
        results = [analyse(n, jobs, not args.no_individual) for n in nets]
        notes += sanity_notes(labels, results)
        outdir = Path(args.output)
        outdir.mkdir(parents=True, exist_ok=True)
        write_csvs(outdir, labels, results, freqs)
        write_report(outdir, labels, nets, results, freqs, ports, notes)
        print_summary(labels, results, freqs)
        for n in notes:
            print(f"note: {n}", file=sys.stderr)
        print(f"\nwrote {outdir / 'report.html'}, summary.csv, sweep.csv")
        return 0
    except PkgError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
