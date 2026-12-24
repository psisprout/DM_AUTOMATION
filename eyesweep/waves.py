"""Reading what the simulator printed (from chanxt's TDR reader).

PrimeSim puts the ``.print`` table in ``<deck>.pt0``; HSPICE puts it in the
``.lis`` between a line ``x`` and a line ``y``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional, Tuple

import numpy as np

LAUNCHER_LOG = "eyesweep_launcher.log"  # the run command's console output
#: files a run may print its .print table into
OUTPUT_EXT = (".lis", ".print", ".out", ".log", ".csv", ".txt")
#: PrimeSim writes .print results to <deck>.pt0, .pt1 ... (HSPICE: inside the .lis)
_PRINT_FILE = re.compile(r"\.(pt|print)\d+$", re.I)


def is_output(name: str) -> bool:
    """A file a run may print its .print table into (binary waveforms such as .tr0 are not)."""
    low = name.lower()
    return low.endswith(OUTPUT_EXT) or bool(_PRINT_FILE.search(low))


def is_plain_table(name: str) -> bool:
    """Read as a header row + numeric rows (no HSPICE x / y markers)."""
    low = name.lower()
    return low.endswith((".csv", ".txt")) or bool(_PRINT_FILE.search(low))


_SUFFIX = {"t": 1e12, "g": 1e9, "x": 1e6, "meg": 1e6, "k": 1e3, "": 1.0, "m": 1e-3,
           "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15, "a": 1e-18}
_NUM = re.compile(r"^([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)(meg|[tgxkmunpfa]?)$", re.I)


def spice_number(tok: str) -> Optional[float]:
    m = _NUM.match(tok.strip())
    if not m:
        return None
    return float(m.group(1)) * _SUFFIX[m.group(2).lower()]


def _probe_name(tok: str) -> str:
    t = tok.strip().lower()
    m = re.match(r"^v\((.*)\)$", t)
    return m.group(1) if m else t


_SUFFIX_RX = re.compile(r"(?<=[0-9.])(meg|[tgxkmunpfa])(?![a-z0-9])", re.I)
_SUFFIX_EXP = {"t": "e12", "g": "e9", "x": "e6", "meg": "e6", "k": "e3", "m": "e-3",
               "u": "e-6", "n": "e-9", "p": "e-12", "f": "e-15", "a": "e-18"}
#: the run is over - only the simulators' own final lines.  Words such as
#: "completed" alone also appear mid-run ("loading netlist completed", "DC
#: operating point analysis completed", "license checked out successfully").
_END_OK = re.compile(r"\bprimesim\b[^\n]*\bsuccessfully\s+completed\b"  # PrimeSim
                     r"|^[\s*]*job\s+concluded\b", re.I | re.M)  # HSPICE
_END_FAIL = re.compile(r"\bprimesim\b[^\n]*\b(terminated|aborted|failed)\b"
                       r"|^[\s*]*job\s+aborted\b", re.I | re.M)


def _numeric_line(toks: List[str]) -> bool:
    return bool(toks) and spice_number(toks[0]) is not None and spice_number(toks[-1]) is not None


def _parse_block(lines: List[str], out: Dict[str, Tuple[list, list]]) -> None:
    """One table: header lines, then rows of numbers (converted in bulk)."""
    header: List[str] = []
    rows: List[str] = []
    width = 0
    for line in lines:
        toks = [t for t in re.split(r"[,\s;]+", line.strip()) if t]
        if not toks:
            continue
        if _numeric_line(toks):
            if not width:
                width = len(toks)
            if len(toks) == width:
                rows.append(" ".join(toks))
        elif not rows:
            # keep the last header line that names the columns
            if any(_probe_name(t) not in ("time", "voltage", "current") for t in toks) or not header:
                header = toks
    if not rows:
        return
    try:
        parts = []
        for i in range(0, len(rows), 2000):  # in pieces: one big call would freeze the window
            text = _SUFFIX_RX.sub(lambda m: _SUFFIX_EXP[m.group(1).lower()], " ".join(rows[i:i + 2000]))
            parts.append(np.array(text.split(), dtype=float).reshape(-1, width))
        arr = np.concatenate(parts)
    except ValueError:  # a stray token: fall back to one value at a time
        vals = [[spice_number(t) for t in r.split()] for r in rows]
        arr = np.array([v for v in vals if all(x is not None for x in v)], dtype=float)
        if arr.size == 0:
            return
    names = [_probe_name(t) for t in header]
    if names and names[0] != "time" and len(names) == width - 1:
        names = ["time"] + names
    if len(names) != width:
        names = ["time"] + [f"col{i}" for i in range(1, width)]
    for c in range(1, width):
        tl, vl = out.setdefault(names[c], ([], []))
        tl.append(arr[:, 0])
        vl.append(arr[:, c])


def _finish_columns(out: Dict[str, Tuple[list, list]]) -> Dict[str, Tuple[np.ndarray, np.ndarray]]:
    res = {}
    for k, (t, v) in out.items():
        ta, va = np.concatenate(t), np.concatenate(v)
        order = np.argsort(ta, kind="stable")
        ta, va = ta[order], va[order]
        keep = np.concatenate(([True], np.diff(ta) > 0))
        res[k] = (ta[keep], va[keep])
    return res


@dataclass
class Scan:
    """What one output file holds."""

    cols: Dict[str, Tuple[np.ndarray, np.ndarray]]
    done: bool  # the simulator's final "finished" line was seen
    tables: int  # .print tables found
    failed: bool = False  # its "aborted / terminated" line was seen


def scan_lines(lines: Iterable[str], plain_table: bool = False, look_for_end: bool = True) -> Scan:
    """Read a listing line by line, keeping only the ``x`` ... ``y`` tables.

    HSPICE-style listings put each ``.print`` table between a line ``x`` and
    a line ``y``: header lines (``time  voltage ...`` and the node names),
    then one row per time point with SPICE suffixes (``499.9m``).  With
    ``plain_table`` (a .csv / .txt), a file without such tables is read as
    one table with a header row (``time,v(tdr1),...``).
    """
    out: Dict[str, Tuple[list, list]] = {}
    done, tables = False, 0
    cur: Optional[List[str]] = None
    keep_all: Optional[List[str]] = [] if plain_table else None
    for line in lines:
        if len(line) < 8:  # only a short line can be the x / y of a table
            s = line.strip()
            if s == "x":
                cur = []
                continue
            if s == "y" and cur is not None:
                _parse_block(cur, out)
                tables += 1
                cur = None
                continue
        if cur is not None:
            cur.append(line)
        elif look_for_end and not done and _END_OK.search(line):
            done = True
        if keep_all is not None:
            keep_all.append(line)
    if not tables and keep_all:
        for section in _sections(keep_all):
            _parse_block(section, out)
            tables += 1
    return Scan(_finish_columns(out), done, tables)


def _sections(lines: List[str]) -> List[List[str]]:
    """Split a plain table where a header line comes again after numeric rows
    (a printer that repeats its header, or one table per group of probes)."""
    out: List[List[str]] = []
    cur: List[str] = []
    had_rows = False
    for line in lines:
        toks = [t for t in re.split(r"[,\s;]+", line.strip()) if t]
        if not toks:
            continue
        if _numeric_line(toks):
            had_rows = True
            cur.append(line)
            continue
        if had_rows:  # a header after rows: the next section starts
            out.append(cur)
            cur, had_rows = [], False
        cur.append(line)
    if had_rows:
        out.append(cur)
    return out


def scan_file(path: str) -> Scan:
    """Tables from the whole file; the "finished" line from its last 256 kB."""
    plain = is_plain_table(os.path.basename(path))
    with open(path, encoding="utf-8", errors="replace") as fh:
        scan = scan_lines(fh, plain_table=plain, look_for_end=False)
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        fh.seek(max(0, size - 262144))
        tail = fh.read().decode("utf-8", errors="replace")
    scan.done = bool(_END_OK.search(tail))
    scan.failed = bool(_END_FAIL.search(tail))
    return scan


def candidate_outputs(folder: str) -> List[str]:
    out = []
    try:
        names = os.listdir(folder)
    except OSError:
        return out
    for name in names:
        full = os.path.join(folder, name)
        if not os.path.isfile(full) or not is_output(name) or name == LAUNCHER_LOG:
            continue
        out.append(full)
    # result tables first (.pt0 ..., .lis), logs last
    return sorted(out, key=lambda p: (not (_PRINT_FILE.search(p.lower()) or p.lower().endswith(".lis")), p))


def tail(path: str, size: int = 262144) -> str:
    with open(path, "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - size))
        return fh.read().decode("utf-8", errors="replace")


def end_mark(path: str) -> str:
    """``failed``, ``ok`` or ``""`` from the simulator's own last lines."""
    text = tail(path)
    if any(not _advice(text, m.start()) for m in _END_FAIL.finditer(text)):
        return "failed"
    return "ok" if _END_OK.search(text) else ""


def _advice(text: str, at: int) -> bool:
    """Standing advice in the log ("if PrimeSim terminated ..., send the error messages
    and associated data to Synopsys"), printed in good runs too."""
    a = text.rfind("\n", 0, at) + 1
    lines = text[a:a + 1000].splitlines()[:3]
    return bool(re.search(r"\b(if|when|should)\b", lines[0], re.I)
                or re.search(r"\bassociated data\b|\bsend\b.*\bsynopsys\b", " ".join(lines), re.I))


def error_line(folder: str) -> str:
    """The first line of an output that says error, for the case table."""
    paths = candidate_outputs(folder) + [os.path.join(folder, LAUNCHER_LOG)]
    for path in paths:
        try:
            for line in tail(path).splitlines():
                if re.search(r"error messages|associated data", line, re.I):
                    continue
                if re.search(r"\berror\b", line, re.I) and not re.search(r"\b(0|no) errors?\b", line, re.I):
                    return line.strip()[:200]
        except OSError:
            continue
    return ""
