"""전류 파형 파일 읽기 — CSV / TXT 표, HSPICE PWL.

모든 reader는 Parsed(블록 → 열 목록)를 만들고, build_profiles()가 그 중
시간/전류 열을 골라 SI 단위 (t[s], i[A]) 배열로 바꾼다.

- CSV / TXT / TSV / DAT 표: 구분자(쉼표, 탭, 공백, 세미콜론+소수점 쉼표) 자동 판별, 앞쪽 메타데이터 줄,
  단위 표기(Time (ms), I[mA], current_mA ...), SI 접미사 숫자(1.5n, 2.3m), 시간 열 없는 1열 데이터(dt 메타데이터)
- HSPICE PWL: 넷리스트의 I/V 소스 'PWL(t1 v1 t2 v2 ...)', '+' 이어쓰기 줄, '$'/'*' 주석, TD=, R,
  HSPICE 배율 접미사(f p n u m k meg x g t a), 데이터 기반 PWL 'PWL(TIME, col)' + .DATA 블록,
  넷리스트 없이 PWL 값만 있는 파일
"""

from __future__ import annotations

import csv
import gzip
import io
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import numpy as np

from .common import (TIME_UNITS, UserInputError, fmt_t, norm_unit, parse_quantity, spice_number, split_name_unit,
                     unit_info)
from . import ops

# ─────────────────────────────────────────────────────────────────────────────
# 자료 구조
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class Column:
    name: str
    values: np.ndarray
    unit: Optional[str] = None
    role: str = "data"            # time | index | data | x | drop
    kind: Optional[str] = None    # 'current' | 'voltage' (양식이 알려주는 경우)
    x: Optional[np.ndarray] = None  # 열마다 시간축이 따로 있을 때 (Cadence X/Y 쌍, PWL 소스)
    x_unit: Optional[str] = None


@dataclass
class Block:
    label: str
    columns: list


@dataclass
class Parsed:
    fmt: str
    blocks: list
    meta: dict = field(default_factory=dict)
    si: bool = False              # 시간[s]/전류[A]가 이미 SI (SPICE 계열)
    dt: Optional[float] = None    # 메타데이터의 샘플 간격 [s]
    t0: float = 0.0               # 메타데이터의 시작 시간 [s]
    vunit: Optional[str] = None   # 메타데이터의 세로축 단위
    hunit: Optional[str] = None   # 메타데이터의 가로축 단위
    notes: list = field(default_factory=list)


def unsupported(what: str, how: str):
    raise UserInputError(f"{what} 양식은 직접 읽을 수 없습니다. {how}")




# ─────────────────────────────────────────────────────────────────────────────
# 파일 열기 / 인코딩 / 양식 판별
# ─────────────────────────────────────────────────────────────────────────────
class Source:
    def __init__(self, path: Path):
        self.path = path
        data = path.read_bytes()
        name = path.name
        if data[:2] == b"\x1f\x8b":
            data = gzip.decompress(data)
            if name.lower().endswith(".gz"):
                name = name[:-3]
        self.data = data
        self.name = name
        self.ext = Path(name).suffix.lower()
        self._text = None

    def text(self):
        if self._text is None:
            self._text = decode_bytes(self.data)
        return self._text


def decode_bytes(data: bytes):
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace"), "utf-8-sig"
    if data.startswith(b"\xff\xfe") or data.startswith(b"\xfe\xff"):
        return data.decode("utf-16", errors="replace"), "utf-16"
    head = data[:4096]
    if len(head) >= 8 and head[1::2].count(0) > 0.4 * len(head[1::2]) and head[0::2].count(0) < 0.1 * len(head[0::2]):
        return data.decode("utf-16-le", errors="replace"), "utf-16-le"
    for enc in ("utf-8", "cp949"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            pass
    return data.decode("latin-1"), "latin-1"


PWL_EXTS = {".pwl", ".sp", ".spi", ".spice", ".cir", ".net", ".ckt", ".inc", ".lib", ".hsp", ".stim", ".netlist"}
_SOURCE_PWL = re.compile(r"(?im)^\s*[iv]\S*\s+\S+\s+\S+\s+.*\bpwl\b")


def sniff(src: Source) -> str:
    head = src.data[:4096]
    utf16 = head[:2] in (b"\xff\xfe", b"\xfe\xff") or (len(head) > 8 and head[1::2].count(0) > 0.4 * len(head[1::2]))
    if b"\x00" in head and not utf16:
        raise UserInputError(
            f"'{src.name}'은(는) 바이너리 파일이라 읽을 수 없습니다. 지원 양식은 CSV/TXT 표와 HSPICE PWL입니다. "
            "장비나 툴에서 CSV(시간, 전류 열)로 저장해 주세요.")
    if src.ext in PWL_EXTS:
        return "pwl"
    text_head = src.text()[0][:200000]
    if _SOURCE_PWL.search(text_head) or re.match(r"(?is)\s*(\*[^\n]*\n\s*)*\+?\s*pwl\b", text_head):
        return "pwl"
    return "table"


def read_file(path: Path) -> Parsed:
    src = Source(path)
    return read_pwl(src) if sniff(src) == "pwl" else read_table_text(src)


# ─────────────────────────────────────────────────────────────────────────────
# 텍스트 표 (csv/tsv/txt/스코프 CSV/LTspice txt/ngspice ...)
# ─────────────────────────────────────────────────────────────────────────────
COMMENT_PREFIX = ("//", "#", ";", "%", "*", "!")
DELIMS = (",", "\t", ";", "|", "ws")


def is_comment(line: str) -> bool:
    return line.lstrip().startswith(COMMENT_PREFIX)


def strip_comment(line: str) -> str:
    s = line.lstrip()
    for p in COMMENT_PREFIX:
        if s.startswith(p):
            return s[len(p):]
    return s


def tok_line(line: str, d: Optional[str]):
    if d is None:
        return line
    if d == "ws":
        return line.split()
    if '"' in line:
        try:
            return [c.strip() for c in next(csv.reader([line], delimiter=d))]
        except (csv.Error, StopIteration):
            pass
    return [c.strip().strip('"').strip("'").strip() for c in line.split(d)]


def to_num(tok: str, dc: bool = False, spice: bool = False):
    try:
        return float(tok)
    except (ValueError, TypeError):
        pass
    if dc and "," in tok:
        try:
            return float(tok.replace(",", "."))
        except ValueError:
            pass
    if spice:
        return spice_number(tok)
    return None


@dataclass
class TableSpec:
    delim: Optional[str]
    dc: bool
    spice: bool
    core: tuple
    cols: tuple
    start: int
    maxfields: int


def _rows_for(lines, d):
    rows = []
    for ln in lines:
        if d is None:
            rows.append(ln)
        elif not ln.strip() or is_comment(ln):
            rows.append([])
        else:
            rows.append(tok_line(ln, d))
    return rows


def detect_spec(lines, delims=DELIMS) -> Optional[TableSpec]:
    best = None
    for spice in (False, True):
        for d in delims:
            rows = _rows_for(lines, d)
            dcs = (False,) if d == "," else (False, True)
            for dc in dcs:
                if dc and not any("," in "".join(r) for r in rows[:300] if r):
                    continue
                numsets = [frozenset(j for j, tok in enumerate(r) if tok and to_num(tok, dc, spice) is not None)
                           for r in rows]
                cnt = Counter(s for s in numsets if s)
                if not cnt:
                    continue
                cands = {s for s, _ in cnt.most_common(8)}
                top = [s for s, _ in cnt.most_common(4)]
                for a in top:
                    for b in top:
                        if a & b:
                            cands.add(a & b)
                local = None
                for C in cands:
                    match = sum(1 for s in numsets if C <= s)
                    score = match * len(C)
                    if local is None or (score, len(C)) > (local[1], len(local[0])):
                        local = (C, score, match)
                C, score, match = local
                mrows = [r for r, s in zip(rows, numsets) if C <= s]
                nonempty = sum(sum(1 for t in r if t) for r in mrows)
                numeric = sum(sum(1 for j, t in enumerate(r) if t and j in C) for r in mrows)
                frac = numeric / max(nonempty, 1)
                key = (score, round(frac, 3), not spice, not dc)
                if best is None or key > best[0]:
                    best = (key, d, dc, spice, C, rows, numsets)
    if best is None:
        return None
    _, d, dc, spice, C, rows, numsets = best
    match_idx = [k for k, s in enumerate(numsets) if C <= s]
    # 드문드문 비어 있는 열도 포함
    cols = set(C)
    nmatch = len(match_idx)
    maxw = max((len(rows[k]) for k in match_idx), default=0)
    for j in range(maxw):
        if j in cols:
            continue
        num = sum(1 for k in match_idx if j < len(rows[k]) and rows[k][j] and j in numsets[k])
        bad = sum(1 for k in match_idx if j < len(rows[k]) and rows[k][j] and j not in numsets[k])
        if num >= 0.5 * nmatch and bad <= 0.02 * nmatch:
            cols.add(j)
    # 데이터 시작 위치: 충분히 긴 첫 연속 구간
    runs, cur = [], None
    for k, (r, s) in enumerate(zip(rows, numsets)):
        blank = not lines[k].strip() if d is not None else not any(r)
        if C <= s:
            if cur is None:
                cur = [k, 0]
            cur[1] += 1
        elif blank:
            continue
        else:
            if cur:
                runs.append(cur)
            cur = None
    if cur:
        runs.append(cur)
    longest = max(r[1] for r in runs)
    start = next(r[0] for r in runs if r[1] >= min(3, longest))
    return TableSpec(d, dc, spice, tuple(sorted(C)), tuple(sorted(cols)), start, maxw)


_TIME_NAME = re.compile(r"^(t|x|time|times|timestamp|time ?stamp|sec|secs|second|seconds|x-axis|xaxis|x axis|zeit|시간|"
                        r"relative ?time|elapsed ?time|time ?\(.*\))$", re.I)
_INDEX_NAME = re.compile(r"^(index|idx|no\.?|#|n|num|number|samples?|sample ?(no|num|number|#|index)|points?|pt|seq|"
                         r"sequence|x ?sequence|count)$", re.I)
_CURRENT_NAME = re.compile(r"(^|[^a-z])(i|ix|id|is|ib|ic|ie|ig)\(|current|curr|\bamps?\b|ampere|^i$|(^|[/:.\s])i[_\d]|"
                           r"ibat|idd|icc|iss|isup|ivdd|iload|i_load|전류", re.I)
_VOLTAGE_NAME = re.compile(r"(^|[^a-z])v\(|volt|^v$|^v[_ \d]|vdd|vbat|전압", re.I)


def is_time_name(n: str) -> bool:
    n = n.strip().lower().lstrip("#").strip()
    return bool(_TIME_NAME.match(n)) or n.startswith("time")


def is_current(c: Column) -> bool:
    k, _ = unit_info(c.unit)
    if c.kind == "current" or k == "current":
        return True
    if k in ("voltage", "power", "time") or c.kind == "voltage":
        return False
    return bool(_CURRENT_NAME.search(c.name))


def is_voltage(c: Column) -> bool:
    k, _ = unit_info(c.unit)
    if c.kind == "voltage" or k == "voltage":
        return True
    if k is not None or c.kind == "current" or _CURRENT_NAME.search(c.name):
        return False
    return bool(_VOLTAGE_NAME.search(c.name))


def _consecutive_ints(v: np.ndarray) -> bool:
    v = v[np.isfinite(v)][:2000]
    if len(v) < 3:
        return False
    return bool(np.all(v == np.round(v)) and np.all(np.diff(v) == 1))


def _increasing(v: np.ndarray) -> bool:
    """시간 열처럼 보이는지: 전체적으로 증가하고, 뒤로 가는 곳이 거의 없음 (timestep 되돌림 몇 곳은 허용)."""
    v = v[np.isfinite(v)]
    if len(v) < 2:
        return False
    d = np.diff(v)
    return bool(v[-1] > v[0] and np.sum(d < 0) <= max(1, 0.05 * len(d)) and np.mean(d > 0) >= 0.5)


def _ws_header_tokens(line: str, nfields: int):
    toks = line.split()
    if len(toks) == nfields:
        return toks
    t2 = [x for x in re.split(r"\s{2,}|\t", line.strip()) if x]
    if len(t2) == nfields:
        return t2
    merged = []
    for tk in toks:
        if merged and re.fullmatch(r"[\(\[\{].*[\)\]\}]", tk):
            merged[-1] += " " + tk
        else:
            merged.append(tk)
    return merged


def meta_from_lines(lines, d):
    meta = {}
    for line in lines:
        s = strip_comment(line).strip() if isinstance(line, str) else ""
        if isinstance(line, list):
            toks = [x for x in line if x]
        else:
            if not s:
                continue
            m = re.match(r"^([A-Za-z][\w .\-/()#]*?)\s*[:=]\s*(.+?)\s*$", s)
            if m and (d in (None, "ws") or d not in s):
                meta.setdefault(m.group(1).strip(), m.group(2).strip())
                continue
            toks = [x for x in (tok_line(s, d) if d else s.split()) if x]
        if len(toks) >= 2 and to_num(toks[0]) is None:
            meta.setdefault(toks[0], toks[1])
            if len(toks) >= 4 and len(toks) % 2 == 0 and all(to_num(toks[j]) is None for j in range(0, len(toks), 2)):
                for j in range(0, len(toks), 2):
                    meta.setdefault(toks[j], toks[j + 1])
    return meta


def analyze_header(above, cols, d, nfields):
    """데이터 바로 위 줄들에서 열 이름/단위/메타데이터를 찾는다. above: 원본 줄(또는 셀 목록) 리스트."""
    names, units, meta = {}, {}, {}
    xy = False
    cand = []
    for ln in above:
        if isinstance(ln, list):
            toks = [str(x) for x in ln]
        else:
            s = strip_comment(ln) if is_comment(ln) else ln
            if not s.strip() or re.fullmatch(r"[\s\-=_*~#.+|]+", s) or re.match(r"\s*Step Information", s, re.I):
                continue
            if d == "ws" or (d not in s and d != "ws"):
                toks = _ws_header_tokens(s, nfields)   # 탭 파일인데 헤더만 공백으로 정렬된 경우 등
            else:
                toks = tok_line(s, d)
        if any(t for t in toks):
            cand.append(toks)
    cand = cand[-8:]

    def at(r, j):
        return r[j].strip() if j < len(r) and r[j] is not None else ""

    def unit_score(r):
        toks = [at(r, j) for j in cols if at(r, j)]
        if not toks:
            return 0.0
        return sum(1 for x in toks if unit_info(x)[0]) / len(toks)

    def is_xy(r):
        toks = [x for x in r if x.strip()]
        return bool(toks) and all(x.strip().upper() in ("X", "Y") for x in toks)

    pos = len(cand) - 1
    unit_row = name_row = None
    skipped = 0
    while pos >= 0 and skipped <= 3:
        r = cand[pos]
        shape_ok = (len(r) == nfields) if d == "ws" else True
        if unit_row is None and name_row is None and shape_ok and unit_score(r) >= 0.5:
            unit_row = pos
            pos -= 1
            continue
        if is_xy(r):
            xy = True
            pos -= 1
            continue
        vals = [at(r, j) for j in cols]
        nonempty = sum(1 for x in vals if x)
        numeric = sum(1 for x in vals if x and to_num(x) is not None)
        if shape_ok and nonempty >= max(1, len(cols) / 2) and (numeric < nonempty or unit_row is not None):
            name_row = pos
            break
        if unit_row is None:
            skipped += 1
            pos -= 1
            continue
        break
    if not xy:
        xy = any(is_xy(r) for r in cand)
    used = set()
    if unit_row is not None:
        used.add(unit_row)
        for j in cols:
            u = at(cand[unit_row], j)
            if unit_info(u)[0]:
                units[j] = u.strip("()[]{} ")
    if name_row is not None:
        used.add(name_row)
        for j in cols:
            nm = at(cand[name_row], j)
            if not nm:
                continue
            if unit_row is None:
                base, u = split_name_unit(nm)
                if u:
                    units[j] = u
                    nm = base
            else:
                extra = at(cand[unit_row], j)
                if extra and not unit_info(extra)[0]:
                    nm = f"{nm} {extra}"
            names[j] = nm
        # Rigol처럼 이름행 아래에 값이 정렬된 메타데이터
        below = cand[unit_row] if unit_row is not None and unit_row > name_row else None
        if below is not None:
            for j in range(len(cand[name_row])):
                if j in cols:
                    continue
                k, v = at(cand[name_row], j), at(below, j)
                if k and v and to_num(k) is None:
                    meta[k] = v
    meta.update({k: v for k, v in meta_from_lines(above, d).items() if k not in meta})
    return names, units, meta, xy


_NK = lambda k: re.sub(r"[^a-z0-9]", "", str(k).lower())  # noqa: E731
DT_KEYS = {"sampleinterval", "samplinginterval", "xincrement", "xincr", "xinc", "increment", "horizinterval",
           "horizontalinterval", "timeperpoint", "timeperpt", "timestep", "dt", "deltat", "sampleperiod",
           "samplingperiod", "timeinterval", "tint", "wfincrement", "sampletime"}
RATE_KEYS = {"samplerate", "samplingrate", "samplingfrequency", "samplefrequency", "fs", "samplespersecond", "sps",
             "acquisitionrate", "srate"}
T0_KEYS = {"start", "starttime", "xorigin", "xzero", "horizoffset", "horizontaloffset", "timeoffset", "t0",
           "firsttime", "xstart", "wfstartoffset"}
VUNIT_KEYS = {"verticalunits", "verticalunit", "yunits", "yunit", "vertunit", "vunit", "unit", "units", "unitstring"}
HUNIT_KEYS = {"horizontalunits", "horizontalunit", "xunits", "xunit", "horunit", "hunit", "timeunit", "timeunits"}


def timebase_from_meta(meta: dict):
    dt = t0 = vunit = hunit = None
    for k, v in meta.items():
        key = _NK(k)
        try:
            if dt is None and key in DT_KEYS:
                dt = parse_quantity(v, "time")
            elif dt is None and key in RATE_KEYS:
                fs = parse_quantity(v, "freq")
                dt = 1.0 / fs if fs else None
            elif t0 is None and key in T0_KEYS:
                t0 = parse_quantity(v, "time")
        except (UserInputError, ValueError, TypeError):
            pass
        if vunit is None and key in VUNIT_KEYS and isinstance(v, str) and unit_info(v)[0]:
            vunit = v.strip().strip('"')
        if hunit is None and key in HUNIT_KEYS and isinstance(v, str) and unit_info(v)[0]:
            hunit = v.strip().strip('"')
    if dt is not None and not dt > 0:
        dt = None
    return dt, t0 or 0.0, vunit, hunit


def _bulk_python(lines_iter, spec):
    rows = []
    nanrow = [np.nan] * len(spec.cols)
    for ln in lines_iter:
        if spec.delim is not None:
            if not ln.strip():
                continue
            if is_comment(ln):
                rows.append(nanrow)
                continue
            toks = tok_line(ln, spec.delim)
        else:
            toks = ln
            if not any(toks):
                continue
        row = []
        for j in spec.cols:
            v = to_num(toks[j], spec.dc, spec.spice) if j < len(toks) and toks[j] else None
            row.append(np.nan if v is None else v)
        rows.append(row)
    return np.array(rows, dtype=float).reshape(-1, len(spec.cols))


def _bulk_pandas(buf, spec, encoding="utf-8"):
    """buf: str 또는 bytes (데이터 시작 위치부터)."""
    import pandas as pd  # noqa
    sep = r"\s+" if spec.delim == "ws" else spec.delim
    width = max(spec.maxfields, max(spec.cols) + 1)
    src = io.BytesIO(buf) if isinstance(buf, (bytes, bytearray, memoryview)) else io.StringIO(buf)
    as_str = spec.dc or spec.spice
    kw = dict(sep=sep, header=None, names=list(range(width)), engine="c", skip_blank_lines=True,
              on_bad_lines="skip", skipinitialspace=True, dtype=str if as_str else None, low_memory=False,
              quotechar='"')
    if isinstance(src, io.BytesIO):
        kw.update(encoding=encoding, encoding_errors="replace")
    df = pd.read_csv(src, **kw)
    out = np.empty((len(df), len(spec.cols)))
    for k, j in enumerate(spec.cols):
        s = df[j]
        if s.dtype == object or as_str or str(s.dtype) in ("str", "string"):
            s = s.astype(str).str.strip()
            if spec.dc:
                s = s.str.replace(",", ".", regex=False)
            num = pd.to_numeric(s, errors="coerce")
            if spec.spice and num.isna().any():
                num = _spice_series(s, num)
            s = num
        out[:, k] = s.to_numpy(dtype=float)
    return out


_SUFFIX_FACTOR = {"t": 1e12, "g": 1e9, "x": 1e6, "k": 1e3, "m": 1e-3, "u": 1e-6, "n": 1e-9, "p": 1e-12,
                  "f": 1e-15, "a": 1e-18}


def _spice_series(s, num):
    """pandas 문자열 열의 '1.5n', '2.3m', '10meg' 등을 한 번에 숫자로 (common.spice_number와 같은 규칙)."""
    import pandas as pd  # noqa
    miss = num.isna()
    m = s[miss].str.extract(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z\u00b5\u03bc]*)$")
    base = pd.to_numeric(m[0], errors="coerce")
    raw = m[1].fillna("")
    suf = raw.str.lower().str.replace("\u00b5", "u").str.replace("\u03bc", "u")
    f = suf.str[:1].map(_SUFFIX_FACTOR).fillna(1.0)
    f[raw == "A"] = 1.0
    f[suf.str.startswith("meg")] = 1e6
    f[suf.str.startswith("mil")] = 25.4e-6
    num = num.copy()
    num[miss] = base * f
    return num


def _runs_of(valid):
    runs = []
    idx = np.nonzero(np.diff(np.concatenate([[0], valid.astype(np.int8), [0]])))[0]
    for a, b in zip(idx[0::2], idx[1::2]):
        runs.append((int(a), int(b)))
    return runs


def backtrack_note(nback, ndrop, maxback):
    return (f"시간이 {nback}곳에서 뒤로 돌아갑니다 (최대 {fmt_t(maxback)} 뒤로; timestep을 되돌려 다시 계산한 점이 "
            f"같이 출력됐거나 구간이 겹치게 추출된 것으로 보임). 구간을 나누지 않고, 겹친 부분은 나중에 나온 값을 쓰고 "
            f"앞의 {ndrop:,}점을 버렸습니다. 원본 점을 그대로 두려면 keep_original_points=true로 다시 불러오세요.")


def segment_time(t: np.ndarray):
    """시간 열을 '다시 시작'하는 곳에서만 나눈다.

    - 진짜 재시작: 시간이 그 구간 시작 근처(지나온 길이의 5% 이내)로 돌아감 → 새 block
      (LTspice .step, 스코프 세그먼트, sweep 등)
    - 그 밖의 역행(timestep 되돌림, 출력 반올림 등) → block을 나누지 않음 (build_profiles에서 정리 또는 그대로 둠)
    반환: (구간 목록 [(a, b)], 역행 횟수, 최대 역행량)
    """
    n = len(t)
    if n < 2:
        return [(0, n)], 0, 0.0
    d = np.diff(t)
    neg = np.nonzero(d < 0)[0]
    if len(neg) == 0 or np.all(d <= 0):
        return [(0, n)], 0, 0.0
    bounds, start, glitch, maxback = [], 0, 0, 0.0
    for k in neg:
        if k + 1 <= start:
            continue
        span = t[k] - t[start]
        if span > 0 and t[k + 1] <= t[start] + 0.05 * span:
            bounds.append((start, k + 1))
            start = k + 1
        else:
            glitch += 1
            maxback = max(maxback, float(t[k] - t[k + 1]))
    bounds.append((start, n))
    return [(a, b) for a, b in bounds if b > a], glitch, maxback


def table_to_parsed(lines, spec: TableSpec, bulk: np.ndarray, fmt: str, labels: Optional[list] = None,
                    nfields: int = 0) -> Parsed:
    above = lines[:spec.start]
    names, units, meta, xy = analyze_header(above, spec.cols, spec.delim, nfields)
    # Tek 구형 CSV: 데이터 줄 앞쪽 열에 메타데이터
    rows_head = [tok_line(ln, spec.delim) if spec.delim else ln for ln in lines[spec.start:spec.start + 200]]
    for r in rows_head:
        if not r or (spec.delim and isinstance(r, str)):
            continue
        for j in range(len(r) - 1):
            if j in spec.cols or (j + 1) in spec.cols:
                continue
            k, v = str(r[j]).strip(), str(r[j + 1]).strip()
            if k and v and to_num(k) is None:
                meta.setdefault(k, v)
    dt, t0, vunit, hunit = timebase_from_meta(meta)
    core_pos = [spec.cols.index(j) for j in spec.core]
    valid = ~np.isnan(bulk[:, core_pos]).any(axis=1)
    runs = _runs_of(valid)
    if not runs:
        raise UserInputError("파일에서 숫자 데이터를 찾지 못했습니다.")
    longest = max(b - a for a, b in runs)
    thr = max(min(3, longest), int(0.005 * longest))
    runs = [(a, b) for a, b in runs if b - a >= thr]
    data = np.concatenate([bulk[a:b] for a, b in runs])
    run_bounds = np.cumsum([0] + [b - a for a, b in runs])

    cols = []
    first = data[: run_bounds[1]]
    for k, j in enumerate(spec.cols):
        nm = names.get(j) or f"col{j + 1}"
        cols.append(Column(nm, data[:, k], units.get(j)))
    # VCSV(;Version...) / Cadence 'name X','name Y' 쌍
    pairs = []
    if xy and len(cols) % 2 == 0:
        pairs = [(cols[2 * k], cols[2 * k + 1]) for k in range(len(cols) // 2)]
        sig_names = _vcsv_names(above, len(pairs))
        for k, (cx, cy) in enumerate(pairs):
            if sig_names:
                cy.name = sig_names[k]
    else:
        for k in range(len(cols) - 1):
            mx = re.match(r"^(.*?)[\s_:]*\bX$", cols[k].name)
            my = re.match(r"^(.*?)[\s_:]*\bY$", cols[k + 1].name)
            if mx and my and mx.group(1) == my.group(1):
                cols[k + 1].name = my.group(1) or cols[k + 1].name
                pairs.append((cols[k], cols[k + 1]))
    if pairs:
        xs = [p[0] for p in pairs]
        same = all(np.array_equal(xs[0].values, x.values, equal_nan=True) for x in xs)
        for k, (cx, cy) in enumerate(pairs):
            if same and k == 0:
                cx.role = "time"
                cx.name = cx.name if is_time_name(cx.name) else "X (time)"
            else:
                cx.role = "drop" if same else "x"
                if not same:
                    cy.x, cy.x_unit = cx.values, cx.unit
    else:
        # 인덱스 열 → 시간 열
        for k, c in enumerate(cols):
            u_kind = unit_info(c.unit)[0]
            if _INDEX_NAME.match(c.name.strip()) and u_kind != "time":
                c.role = "index"
        tcol = None
        for k, c in enumerate(cols):
            if c.role != "data":
                continue
            if is_time_name(c.name) or unit_info(c.unit)[0] == "time":
                if unit_info(c.unit)[0] != "time" and _consecutive_ints(first[:, k]) and dt is not None:
                    c.role = "index"
                    continue
                c.role = "time"
                tcol = c
                break
        if tcol is None:
            datacols = [k for k, c in enumerate(cols) if c.role == "data"]
            if len(datacols) >= 2:
                for k in datacols[:2]:
                    if _consecutive_ints(first[:, k]):
                        continue
                    if _increasing(first[:, k]) and not is_current(cols[k]) and not is_voltage(cols[k]):
                        cols[k].role = "time"
                        tcol = cols[k]
                        meta.setdefault("_note_time", f"'{cols[k].name}' 열이 계속 증가해서 시간 열로 가정했습니다.")
                    break
        if tcol is None:
            for k, c in enumerate(cols):
                if c.role == "data" and _consecutive_ints(first[:, k]) and len(cols) > 1:
                    c.role = "index"
        if tcol is not None:
            for c in cols:
                if c is not tcol and c.role == "data" and np.array_equal(c.values, tcol.values, equal_nan=True):
                    c.role = "drop"   # ngspice wrdata 등 반복된 시간 열
    notes = []
    if "_note_time" in meta:
        notes.append(meta.pop("_note_time"))
    tcol = next((c for c in cols if c.role == "time"), None)
    labels = labels or []
    blocks = []
    if len(runs) > 1:
        notes.append(f"데이터 중간의 숫자가 아닌 줄(반복된 헤더, 주석 등) {len(runs) - 1}곳을 건너뛰었습니다.")
    if tcol is not None:
        if np.isnan(tcol.values).any():
            keep = ~np.isnan(tcol.values)
            for c in cols:
                c.values = c.values[keep]
                if c.x is not None:
                    c.x = c.x[keep]
        seg, _, _ = segment_time(tcol.values)
        for bi, (a, b) in enumerate(seg):
            bc = [Column(c.name, c.values[a:b], c.unit, c.role, c.kind,
                         None if c.x is None else c.x[a:b], c.x_unit) for c in cols]
            label = labels[bi] if len(labels) == len(seg) else f"block {bi + 1}"
            blocks.append(Block(label, bc))
    else:   # 시간 열이 없으면 중간의 헤더/주석 줄로 나누지 않고 이어 붙인다
        blocks.append(Block(labels[0] if len(labels) == 1 else "block 1",
                            [Column(c.name, c.values, c.unit, c.role, c.kind, c.x, c.x_unit) for c in cols]))
    delim_name = {",": "쉼표", "\t": "탭", ";": "세미콜론", "|": "'|'", "ws": "공백", None: "셀"}[spec.delim]
    fmt2 = f"{fmt} ({delim_name} 구분{', 소수점 쉼표' if spec.dc else ''}{', SPICE 숫자표기' if spec.spice else ''})"
    return Parsed(fmt2, blocks, meta, False, dt, t0, vunit, hunit, notes)


def _vcsv_names(above, n):
    for ln in reversed(above):
        if not isinstance(ln, str) or not ln.lstrip().startswith(";"):
            continue
        toks = [x.strip() for x in ln.lstrip()[1:].split(",") if x.strip()]
        if len(toks) == n and not all(x.upper() in ("X", "Y") for x in toks) and not all(unit_info(x)[0] for x in toks):
            if not toks[0].lower().startswith("version"):
                return toks
    return None


def _step_labels(data: bytes):
    if b"Step Information" not in data:
        return []
    labs = re.findall(rb"(?im)^[ \t]*Step Information:[ \t]*(.+?)[ \t]*(?:\(Run:[^)\r\n]*\))?[ \t]*\r?$", data)
    return [re.sub(r"\s+", " ", x.decode("latin-1")).strip() for x in labs]


BIG_FILE = 2_000_000


# ADS 출력처럼 숫자와 단위가 띄어져 있는 경우 ("10.00 psec", "1.2 mA", "0.5 V") 붙여서 한 값으로
_UNIT_AFTER_NUM = re.compile(r"(?<=[\d.])[ ]+(?=(?:meg|[fpnumkMGTµμ])?(?:sec|s|A|V|W|Hz|ohm)(?![A-Za-z]))")


def join_units(text: str) -> str:
    return _UNIT_AFTER_NUM.sub("", text)


def read_table_text(src: Source) -> Parsed:
    data = src.data
    labels = _step_labels(data)
    big = len(data) > BIG_FILE
    if big:  # 큰 파일: 앞부분만 문자열로 풀어서 양식을 알아내고, 본문은 pandas가 바이트에서 바로 읽는다
        cut = data.rfind(b"\n", 0, 4_000_000)
        head_text, enc = decode_bytes(data[: cut + 1 if cut > 0 else 4_000_000])
    else:
        head_text, enc = src.text()
    norm = head_text.replace("\r\n", "\n").replace("\r", "\n")
    spaced_units = bool(_UNIT_AFTER_NUM.search(norm[:200000]))
    if spaced_units:   # 단위 띄어쓰기를 붙인 전체 텍스트로 (pandas 바이트 경로는 쓰지 않음)
        full = src.text()[0] if big else head_text
        norm = join_units(full.replace("\r\n", "\n").replace("\r", "\n"))
        big = False
    lines = norm.split("\n", 3000)[:3000]
    spec = detect_spec(lines)
    if spec is None:
        raise UserInputError(
            f"'{src.name}'에서 숫자 표를 찾지 못했습니다. 지원 양식은 CSV/TXT 표와 HSPICE PWL입니다. "
            "파일 앞부분이 어떤 모양인지 사용자에게 확인해 주세요.")
    nfields = len(tok_line(lines[spec.start], spec.delim))
    bulk = None
    ascii_nl = enc in ("utf-8", "utf-8-sig", "cp949", "latin-1") and b"\r" not in data[:200000].replace(b"\r\n", b"")
    if big and ascii_nl:
        pos = 0
        for _ in range(spec.start):
            pos = data.index(b"\n", pos) + 1
        if pos == 0 and data.startswith(b"\xef\xbb\xbf"):
            pos = 3
        try:
            bulk = _bulk_pandas(data[pos:], spec, "utf-8" if enc == "utf-8-sig" else enc)
        except Exception as e:  # pandas 없음/파싱 실패 → 파이썬으로
            print(f"pandas 빠른 경로 실패, 파이썬으로 읽습니다: {e}", file=__import__("sys").stderr)
            bulk = None
    if bulk is None:
        text = src.text()[0].replace("\r\n", "\n").replace("\r", "\n") if big else norm
        offset = sum(len(ln) + 1 for ln in lines[:spec.start])
        body = text[offset:]
        if not spec.spice and len(body) > 200000:
            try:
                bulk = _bulk_pandas(body, spec)
            except Exception:
                bulk = None
        if bulk is None:
            bulk = _bulk_python(body.split("\n"), spec)
    fmt = "CSV" if src.ext == ".csv" else "텍스트 표"
    p = table_to_parsed(lines, spec, bulk, fmt, labels, nfields)
    if spec.spice:   # 값에 단위가 붙어 있으면 (1.2mA, 10psec, 0.5V) 그 단위로 열 종류를 정함 (값은 이미 SI로 환산됨)
        toks = tok_line(lines[spec.start], spec.delim)
        for k, j in enumerate(spec.cols):
            mu = re.search(r"(?:meg|[fpnumkMGTµμ])?(sec|s|A|V|W)$", toks[j]) if j < len(toks) else None
            if mu and re.match(r"^[+-]?[\d.]", toks[j]):
                base = {"sec": "s"}.get(mu.group(1), mu.group(1))
                for b in p.blocks:
                    if b.columns[k].unit is None:
                        b.columns[k].unit = base
    if enc not in ("utf-8", "utf-8-sig"):
        p.notes.append(f"파일 인코딩: {enc}")
    return p




# ─────────────────────────────────────────────────────────────────────────────
# HSPICE PWL (넷리스트 / PWL 값만 있는 파일)
# ─────────────────────────────────────────────────────────────────────────────
_PWL_OPT = re.compile(r"(?i)\b(td|r)\s*=\s*([^\s(),=]+)")


def _spice_lines(text: str):
    """주석('*'로 시작하는 줄, '$' 뒤)을 지우고 '+' 이어쓰기 줄을 합친 문장 목록. 줄 수에 비례하는 시간."""
    stmts = []
    for ln in text.splitlines():
        if "$" in ln:
            ln = ln.split("$", 1)[0]
        s = ln.strip()
        if not s or s.startswith("*"):
            continue
        if s.startswith("+"):
            if not stmts:
                stmts.append([])
            stmts[-1].append(s[1:])
        else:
            stmts.append([s])
    return [" ".join(parts) for parts in stmts]


def _to_values(toks, what):
    try:
        return np.array(toks, dtype=float)
    except ValueError:
        pass
    out = np.empty(len(toks))
    for k, tk in enumerate(toks):
        v = spice_number(tk)
        if v is None:
            raise UserInputError(
                f"{what}에서 숫자로 읽을 수 없는 값이 있습니다: '{tk}' ({k + 1}번째 값). "
                ".PARAM 변수나 수식('...')은 지원하지 않습니다. 숫자로 풀어 쓴 PWL을 주세요.")
        out[k] = v
    return out


def _check_pwl_restart(t, what):
    """PWL 시간이 처음 근처로 완전히 되돌아가면(여러 PWL이 붙은 경우) 오류. 작은 역행은 build_profiles에서 처리."""
    if not np.any(np.diff(t) < 0):
        return
    seg, _, _ = segment_time(t)
    if len(seg) > 1:
        k = seg[1][0]
        raise UserInputError(
            f"{what}의 시간이 {k + 1}번째 점에서 처음 근처로 되돌아갑니다 ({fmt_t(float(t[k - 1]))} → {fmt_t(float(t[k]))}). "
            "PWL 여러 개가 이어 붙은 것 같습니다. 파일의 해당 부분을 확인해 주세요.")


def parse_pwl_body(body: str, notes: list, what: str = "PWL"):
    """'PWL(...)' 또는 값 목록 → (t, v, opts). 반환 t/v는 SI."""
    m = re.search(r"(?i)\bpwl\b", body)
    if m:
        body = body[m.end():]
    opts = {k.lower(): v for k, v in _PWL_OPT.findall(body)}
    body = _PWL_OPT.sub(" ", body)
    toks = [t for t in re.split(r"[\s,()=]+", body) if t]
    if toks and toks[-1].lower() == "r":       # HSPICE: 끝의 R = 처음부터 반복
        toks.pop()
        opts.setdefault("r", "0")
    vals = _to_values(toks, what)
    if len(vals) % 2:
        raise UserInputError(f"{what}의 값 개수({len(vals)})가 홀수입니다. (시간, 값) 쌍이 맞는지 확인해 주세요.")
    t, v = vals[0::2].copy(), vals[1::2].copy()
    if "td" in opts:
        td = spice_number(opts["td"])
        if td is None:
            raise UserInputError(f"{what}의 TD 값 '{opts['td']}'을 숫자로 읽을 수 없습니다.")
        t = t + td
        notes.append(f"{what}: TD={opts['td']} 만큼 늦췄습니다.")
    if "r" in opts:
        notes.append(f"{what}: R(반복) 옵션은 적용하지 않고 한 주기만 불러왔습니다. 반복은 transform의 repeat로 하세요.")
    return t, v, opts


def _data_blocks(stmts):
    """HSPICE .DATA 블록: {이름: {열이름: 배열}}"""
    out, k = {}, 0
    while k < len(stmts):
        s = stmts[k]
        if s.lower().startswith(".data"):
            head = s.split()
            if len(head) >= 3 and head[1].lower() not in ("merge", "laminated"):
                name, cols = head[1], head[2:]
                toks = []
                k += 1
                while k < len(stmts) and not stmts[k].lower().startswith(".enddata"):
                    toks += stmts[k].replace(",", " ").split()
                    k += 1
                vals = _to_values(toks, f".DATA {name}")
                if len(vals) % len(cols):
                    raise UserInputError(f".DATA {name}의 값 개수({len(vals)})가 열 개수({len(cols)})로 나누어떨어지지 않습니다.")
                arr = vals.reshape(-1, len(cols))
                out[name] = {c.lower(): arr[:, j] for j, c in enumerate(cols)}
        k += 1
    return out


def read_pwl(src: Source) -> Parsed:
    text = src.text()[0]
    notes = []
    stmts = _spice_lines(text)
    sources = []
    for st in stmts:
        m = re.match(r"^\s*([IiVv][^\s]*)\s+(\S+)\s+(\S+)\s+(.*)$", st)
        if m and re.search(r"(?i)\bpwl\b", m.group(4)):
            sources.append((m.group(1), "current" if m.group(1)[0] in "Ii" else "voltage", m.group(4)))
    cols = []
    if sources:
        datas = None
        for name, kind, body in sources:
            inner = re.search(r"(?i)\bpwl\b\s*\(?\s*([A-Za-z_]\w*)\s*,?\s*([A-Za-z_]\w*)\s*\)?\s*$", body)
            if inner and spice_number(inner.group(1)) is None:     # 데이터 기반 PWL: PWL(TIME, col)
                datas = _data_blocks(stmts) if datas is None else datas
                tc, vc = inner.group(1).lower(), inner.group(2).lower()
                hit = [(dn, d) for dn, d in datas.items() if tc in d and vc in d]
                if not hit:
                    raise UserInputError(f"{name}의 PWL({inner.group(1)}, {inner.group(2)})에 해당하는 .DATA 블록을 찾지 못했습니다.")
                dn, d = hit[0]
                t, v = d[tc].astype(float), d[vc].astype(float)
                notes.append(f"{name}: .DATA {dn}의 {inner.group(1)}, {inner.group(2)} 열을 읽었습니다.")
            else:
                t, v, _ = parse_pwl_body(body, notes, name)
            _check_pwl_restart(t, name)
            cols.append(Column(name, v, "A" if kind == "current" else "V", "data", kind, x=t, x_unit="s"))
        fmt = "HSPICE 넷리스트 PWL"
    else:
        body = " ".join(s for s in stmts if not s.startswith("."))
        if not body.strip():
            raise UserInputError(f"'{src.name}'에서 PWL 소스(I.../V... PWL(...))나 PWL 값을 찾지 못했습니다.")
        t, v, _ = parse_pwl_body(body, notes, "PWL")
        _check_pwl_restart(t, "PWL")
        cols.append(Column("PWL", v, None, "data", None, x=t, x_unit="s"))
        notes.append("PWL 값은 SI 단위(초, A)로 해석했습니다.")
        fmt = "PWL 값 파일"
    if all(len(c.values) < 2 for c in cols):
        raise UserInputError("PWL에서 (시간, 값) 쌍을 2개 이상 찾지 못했습니다.")
    return Parsed(fmt, [Block("pwl", cols)], {}, True, notes=notes)


# ─────────────────────────────────────────────────────────────────────────────
# 열 선택 → SI 파형 만들기
# ─────────────────────────────────────────────────────────────────────────────
@dataclass
class LoadOptions:
    current_col: Any = None
    time_col: Any = None
    time_unit: Optional[str] = None
    current_unit: Optional[str] = None
    dt: Optional[float] = None          # 초
    shunt_ohm: Optional[float] = None
    block: Any = None
    keep_points: bool = False           # True: 점을 하나도 바꾸지 않음 (역행 정리/같은 시각 보정/균일 간격 보정 안 함)


def describe_columns(cols, limit=40):
    out = []
    for k, c in enumerate(cols, 1):
        if c.role == "drop":
            continue
        tag = {"time": "시간", "index": "샘플번호", "x": "X축"}.get(c.role)
        if tag is None:
            tag = "전류" if is_current(c) else "전압" if is_voltage(c) else "?"
        u = f", {c.unit}" if c.unit else ""
        out.append(f"{k}: {c.name} [{tag}{u}]")
    if len(out) > limit:
        out = out[:limit] + [f"... (총 {len(out)}개)"]
    return out


def match_col(cols, spec, what="열"):
    s = str(spec).strip()
    if re.fullmatch(r"\d+", s):
        k = int(s)
        if 1 <= k <= len(cols):
            return cols[k - 1]
        raise UserInputError(f"{what} 번호 {k}가 범위를 벗어났습니다 (1~{len(cols)}). 열 목록: {'; '.join(describe_columns(cols))}")
    for f in (lambda c: c.name == s, lambda c: c.name.lower() == s.lower()):
        hit = [c for c in cols if f(c)]
        if len(hit) == 1:
            return hit[0]
    hit = [c for c in cols if s.lower() in c.name.lower()]
    if len(hit) == 1:
        return hit[0]
    raise UserInputError(f"{what} '{spec}'을(를) {'여러 개 찾았습니다' if hit else '찾지 못했습니다'}. "
                         f"열 목록: {'; '.join(describe_columns(cols))}")


def _block_desc(k, b):
    tc = next((c for c in b.columns if c.role == "time"), None)
    rng = ""
    if tc is not None and len(tc.values):
        u = f" {tc.unit}" if tc.unit else ""
        rng = f", 시간 {np.nanmin(tc.values):.4g} ~ {np.nanmax(tc.values):.4g}{u}"
    return f"{k}: {b.label} ({len(b.columns[0].values):,}점{rng})"


def _choose_blocks(blocks, spec):
    if len(blocks) == 1:
        return [(1, blocks[0])]
    labels = [_block_desc(k, b) for k, b in enumerate(blocks, 1)]
    lab = "; ".join(labels[:30]) + (f" ... (총 {len(labels)}개)" if len(labels) > 30 else "")
    if spec is None or str(spec).strip() == "":
        raise UserInputError(
            f"이 파일은 시간이 {len(blocks) - 1}번 처음 근처로 되돌아가서 데이터 묶음(block) {len(blocks)}개로 나뉩니다 "
            f"(여러 번의 측정/세그먼트/sweep이 한 파일에 이어져 있는 경우): {lab}. "
            "block에 번호(1부터), 'all'(각각 따로), 'concat'(시간순으로 이어 붙여 하나로) 중 하나를 지정해 주세요.")
    s = str(spec).strip().lower()
    if s in ("all", "concat"):
        return list(enumerate(blocks, 1))
    if s.isdigit() and 1 <= int(s) <= len(blocks):
        return [(int(s), blocks[int(s) - 1])]
    raise UserInputError(f"block '{spec}'이(가) 올바르지 않습니다. 가능한 값: 1~{len(blocks)}, 'all', 'concat'. 목록: {lab}")


def build_profiles(parsed: Parsed, opts: LoadOptions):
    """반환: [{'label', 't', 'i', 'info', 'warnings'}]"""
    if not parsed.blocks:
        raise UserInputError("파일에서 데이터를 찾지 못했습니다.")
    results = []
    chosen_blocks = _choose_blocks(parsed.blocks, opts.block)
    for bk, block in chosen_blocks:
        cols = block.columns
        tcol = next((c for c in cols if c.role == "time"), None)
        icol = next((c for c in cols if c.role == "index"), None)
        if opts.time_col is not None and str(opts.time_col).strip() != "":
            if str(opts.time_col).strip().lower() == "none":
                if tcol is not None:
                    tcol.role = "data"
                tcol = None
            else:
                c = match_col(cols, opts.time_col, "시간 열")
                if tcol is not None and tcol is not c:
                    tcol.role = "data"
                c.role, tcol = "time", c
                if icol is c:
                    icol = None
        cand = [c for c in cols if c.role == "data"]
        spec = opts.current_col
        warn_all = []
        if spec is None or str(spec).strip() == "":
            cur = [c for c in cand if is_current(c)]
            if len(cur) == 1:
                chosen = cur
            elif not cur and len(cand) == 1:
                chosen = cand
            elif not cur and len([c for c in cand if not is_voltage(c)]) == 1:
                chosen = [c for c in cand if not is_voltage(c)]
            else:
                raise UserInputError(
                    f"전류 열을 하나로 정할 수 없습니다 (후보 {len(cur) or len(cand)}개). current_col에 열 이름이나 번호를 지정해 주세요. "
                    f"열 목록: {'; '.join(describe_columns(cols))}")
        elif str(spec).strip().lower() == "all":
            def usable(c):
                k = unit_info(c.unit)[0]
                if is_current(c):
                    return True
                if k in ("power", "time"):
                    return False
                return not is_voltage(c) or bool(opts.shunt_ohm or opts.current_unit)
            chosen = [c for c in cand if usable(c)]
            skipped = [c.name for c in cand if c not in chosen]
            if skipped:
                warn_all.append(f"전류가 아닌 것으로 보이는 열(전압/전력 등)은 제외했습니다: {', '.join(skipped[:10])}")
            if not chosen:
                raise UserInputError(f"전류로 쓸 수 있는 열이 없습니다. 열 목록: {'; '.join(describe_columns(cols))}")
        else:
            c = match_col(cols, spec, "전류 열")
            if c is tcol:
                raise UserInputError(f"'{c.name}'은(는) 시간 열입니다. 전류 열을 지정해 주세요. 열 목록: {'; '.join(describe_columns(cols))}")
            chosen = [c]
        for c in chosen:
            w = list(warn_all)
            info = {"block": block.label if len(parsed.blocks) > 1 else None, "current_column": c.name}
            # ── 시간 ──
            v = np.asarray(c.values, float)
            if c.x is not None:
                traw, tunit_src = np.asarray(c.x, float), c.x_unit
                info["time_column"] = f"{c.name}의 X축"
            elif tcol is not None:
                traw, tunit_src = np.asarray(tcol.values, float), tcol.unit
                info["time_column"] = tcol.name
            else:
                traw = None
            if traw is not None:
                if opts.dt is not None:
                    w.append("파일에 시간 열이 있어서 dt/sample_rate는 무시했습니다.")
                if opts.time_unit:
                    tf = TIME_UNITS[norm_unit(opts.time_unit)]
                    info["time_unit"] = f"{opts.time_unit} (사용자 지정)"
                elif unit_info(tunit_src)[0] == "time":
                    tf = unit_info(tunit_src)[1]
                    info["time_unit"] = tunit_src
                elif parsed.si:
                    tf = 1.0
                    info["time_unit"] = "s"
                elif unit_info(parsed.hunit)[0] == "time":
                    tf = unit_info(parsed.hunit)[1]
                    info["time_unit"] = f"{parsed.hunit} (파일 메타데이터)"
                else:
                    tf = 1.0
                    info["time_unit"] = "s (가정)"
                    w.append("시간 단위 표기가 없어 초(s)로 가정했습니다. 다르면 time_unit을 지정해 다시 불러오세요.")
                t = traw * tf
            else:
                dt = opts.dt if opts.dt is not None else parsed.dt
                if dt is None:
                    raise UserInputError(
                        "파일에 시간 열이 없습니다. 샘플 간격 dt(예: '1us') 또는 sample_rate(예: '1MHz')를 알려주세요. "
                        f"열 목록: {'; '.join(describe_columns(cols))}")
                src_dt = "사용자 지정" if opts.dt is not None else "파일 메타데이터"
                if icol is not None and len(icol.values) == len(v):
                    idx = np.asarray(icol.values, float)
                    t = parsed.t0 + (idx - idx[np.isfinite(idx)][0]) * dt
                    info["time_column"] = f"{icol.name} × dt({fmt_t(dt)}, {src_dt})"
                else:
                    t = parsed.t0 + np.arange(len(v)) * dt
                    info["time_column"] = f"샘플 번호 × dt({fmt_t(dt)}, {src_dt})"
                info["time_unit"] = "s"
            # ── 전류 ──
            uk, uf = unit_info(c.unit)
            if opts.current_unit:
                k, f = unit_info(opts.current_unit)
                if k != "current":
                    raise UserInputError(f"current_unit '{opts.current_unit}'은(는) 전류 단위가 아닙니다 (A, mA, uA, nA 중 하나).")
                i = v * f
                info["current_unit"] = f"{opts.current_unit} (사용자 지정)"
                if uk == "voltage":
                    w.append(f"이 열의 표기 단위는 {c.unit}(전압)이지만 사용자 지정대로 {opts.current_unit}로 읽었습니다.")
                if opts.shunt_ohm:
                    w.append("current_unit을 지정해서 shunt_ohm은 무시했습니다.")
            elif uk == "current" or (c.kind == "current" and uk is None):
                i = v * (uf or 1.0)
                info["current_unit"] = c.unit or "A"
                if opts.shunt_ohm:
                    w.append("전류 열이라 shunt_ohm은 무시했습니다.")
            elif uk == "voltage" or c.kind == "voltage" or (uk is None and is_voltage(c)):
                if not opts.shunt_ohm:
                    raise UserInputError(
                        f"선택한 열 '{c.name}'은(는) 전압({c.unit or 'V'}) 데이터로 보입니다. 션트 저항으로 측정했다면 shunt_ohm"
                        f"(예: '10mohm'), 값이 실제로는 전류라면 current_unit(예: 'A', 'mA')을 알려주세요. "
                        f"열 목록: {'; '.join(describe_columns(cols))}")
                i = v * (uf or 1.0) / opts.shunt_ohm
                info["current_unit"] = f"{c.unit or 'V'} ÷ 션트 {opts.shunt_ohm:g} Ω"
            elif uk == "power":
                raise UserInputError(
                    f"선택한 열 '{c.name}'은(는) 전력({c.unit}) 데이터입니다. 전류 열을 지정하거나, 값 그대로 쓰려면 current_unit을 지정해 주세요.")
            elif parsed.si:
                i = v
                info["current_unit"] = "A"
            elif unit_info(parsed.vunit)[0] == "current":
                i = v * unit_info(parsed.vunit)[1]
                info["current_unit"] = f"{parsed.vunit} (파일 메타데이터)"
            elif unit_info(parsed.vunit)[0] == "voltage" and not opts.shunt_ohm:
                raise UserInputError(
                    f"파일 메타데이터상 세로축 단위가 {parsed.vunit}(전압)입니다. 션트 저항으로 측정했다면 shunt_ohm, "
                    "값이 실제로는 전류라면 current_unit(예: 'A')을 알려주세요.")
            elif unit_info(parsed.vunit)[0] == "voltage":
                i = v * unit_info(parsed.vunit)[1] / opts.shunt_ohm
                info["current_unit"] = f"{parsed.vunit} ÷ 션트 {opts.shunt_ohm:g} Ω"
            else:
                i = v
                info["current_unit"] = "A (가정)"
                w.append(f"'{c.name}' 열의 전류 단위 표기가 없어 A로 가정했습니다. mA 등이면 current_unit을 지정해 다시 불러오세요.")
            # ── 정리 ──
            n = min(len(t), len(i))
            t, i = t[:n], i[:n]
            ok = np.isfinite(t) & np.isfinite(i)
            if not np.all(ok):
                w.append(f"숫자가 아닌/비어 있는 값 {int(np.sum(~ok)):,}개를 제외했습니다.")
                t, i = t[ok], i[ok]
            if len(t) < 2:
                raise UserInputError(f"'{c.name}' 열에 유효한 데이터가 2점 미만입니다.")
            d = np.diff(t)
            if opts.keep_points:
                nb, nd = int(np.sum(d < 0)), int(np.sum(d == 0))
                if nb or nd:
                    w.append(f"요청대로 원본 점을 하나도 바꾸지 않고 그대로 두었습니다 (시간 역행 {nb}곳, 같은 시각 {nd}곳 포함). "
                             "배율·이동·저장·그래프는 이 점 그대로 하고, 분석·합치기·자르기·반복 등 계산은 "
                             "역행을 정리한 임시 사본으로 합니다.")
            else:
                if np.all(d <= 0) and np.any(d < 0):
                    t, i = t[::-1], i[::-1]
                    w.append("시간이 거꾸로(내림차순) 저장되어 있어 뒤집었습니다.")
                    d = np.diff(t)
                if np.any(d < 0):
                    seg, nback, maxback = segment_time(t)
                    if len(seg) > 1:
                        k0 = seg[1][0]
                        raise UserInputError(
                            f"'{c.name}'의 시간이 처음 근처로 되돌아갑니다 ({fmt_t(float(t[k0 - 1]))} → {fmt_t(float(t[k0]))}). "
                            "여러 측정/step이 이어진 파일이면 block을 지정하거나, 시간 열이 맞는지 time_col로 확인해 주세요.")
                    keep = ops.superseded_mask(t)
                    w.append(backtrack_note(nback, int(np.sum(~keep)), maxback))
                    t, i = t[keep], i[keep]
                t, i, ndup = ops.fix_duplicate_times(t, i)
                if ndup:
                    w.append(f"같은 시간이 반복된 점 {ndup}개(계단 변화)를 아주 조금 뒤로 밀어 정리했습니다.")
                t, dtu, wreg = ops.regularize_time(t)
                if wreg:
                    w.append(wreg)
            results.append({"label": block.label, "block_index": bk, "column": c.name, "t": t, "i": i,
                            "info": {k: v for k, v in info.items() if v is not None}, "warnings": w})
    if str(opts.block or "").strip().lower() == "concat" and len(chosen_blocks) > 1:
        merged = []
        for col in dict.fromkeys(r["column"] for r in results):
            rs = [r for r in results if r["column"] == col]
            if opts.keep_points:
                ts, cursor = [], float(rs[0]["t"][0])
                for r in rs:
                    tt = r["t"] - r["t"][0] + cursor
                    ts.append(tt)
                    tv, _, _ = ops.monotonic_view(tt, r["i"])
                    cursor = float(tt.max()) + (ops.uniform_dt(tv) or 0.0)
                t, i = np.concatenate(ts), np.concatenate([r["i"] for r in rs])
            else:
                t, i = ops.place_sequence([(r["t"], r["i"]) for r in rs])
            w = []
            for r in rs:
                w += [x for x in r["warnings"] if x not in w]
            w.append(f"block {len(rs)}개를 시간순으로 이어 붙였습니다 (각 block은 앞 block이 끝난 바로 다음부터 시작).")
            info = dict(rs[0]["info"], block=f"block 1~{len(rs)} 이어붙임")
            merged.append({"label": "concat", "block_index": 1, "column": col, "t": t, "i": i, "info": info,
                           "warnings": w})
        results = merged
    return results

