"""원본 파일과 같은 양식으로 저장: 원본 파일을 틀로 쓰고 파형 점 부분만 바꾼다.

- HSPICE 넷리스트 PWL: 그 소스 문장의 PWL 점만 바꿈. subckt/포트/소스 이름/노드/다른 문장/주석/TD·R 옵션,
  '+' 이어쓰기 모양, 한 줄당 점 개수, 구분자(공백/쉼표), 숫자 표기(1n 1.5m 또는 1e-09)는 원본을 따름
- HSPICE .DATA 기반 PWL: .DATA 블록의 값 줄만 바꿈 (열이 시간·전류 두 개일 때)
- PWL 값만 있는 파일: 머리 주석/PWL( 줄/닫는 줄은 그대로, 값 줄만 바꿈
- CSV/TXT 표: 데이터 앞의 줄(메타데이터, 헤더)은 그대로, 같은 구분자·단위·숫자 표기로 값 줄만 씀
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from .common import UserInputError, unit_info
from . import formats

_NUM_TOK = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?([a-zA-Zµμ]*)$")
_SCALES = [(1.0, ""), (1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f")]


def _spice(x: float, digits: int) -> str:
    if x == 0:
        return "0"
    a = abs(x)
    for f, s in _SCALES:
        if a >= f * 0.9999999 or s == "f":
            m = f"{x / f:.{digits}g}"
            if "e" in m:
                return f"{x:.{digits}g}"
            return m + s
    return f"{x:.{digits}g}"


class NumStyle:
    """원본 숫자 표기 흉내: SI 접미사(1.5n) 사용 여부, 소수점 쉼표."""

    def __init__(self, tokens, dc=False):
        toks = [t for t in tokens if _NUM_TOK.match(t)][:200]
        self.suffix = any(_NUM_TOK.match(t).group(1) for t in toks)
        self.dc = dc

    def t(self, x):
        s = _spice(x, 12) if self.suffix else f"{x:.15g}"
        return s.replace(".", ",") if self.dc else s

    def v(self, x):
        s = _spice(x, 10) if self.suffix else f"{x:.12g}"
        return s.replace(".", ",") if self.dc else s


def _read(path):
    data = Path(path).read_bytes()
    text, enc = formats.decode_bytes(data)
    if enc == "utf-8-sig":
        enc = "utf-8"
    nl = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n").split("\n"), enc, nl


def _write(out, lines, enc, nl):
    Path(out).write_text(nl.join(lines), encoding=enc if enc not in ("utf-16-le",) else "utf-16-le", newline="")


def _pair_lines(t, v, style, prefix, sep, per_line):
    out, buf = [], []
    for a, b in zip(t.tolist(), v.tolist()):
        buf.append(f"{style.t(a)}{sep}{style.v(b)}")
        if len(buf) >= per_line:
            out.append(prefix + sep.join(buf))
            buf = []
    if buf:
        out.append(prefix + sep.join(buf))
    return out


def _style_from_line(line):
    """'+ 1n 1.5m 2n 3m' 같은 값 줄에서 접두사, 구분자, 한 줄 점 개수."""
    m = re.match(r"^(\s*\+?\s*)", line)
    prefix = m.group(1) if m else ""
    body = line[len(prefix):].split("$", 1)[0]
    sep = ", " if "," in body else (re.search(r"\S(\s+)\S", body).group(1) if re.search(r"\S(\s+)\S", body) else " ")
    if "\t" in sep:
        sep = "\t"
    ntok = len([x for x in re.split(r"[\s,()]+", body) if x and _NUM_TOK.match(x)])
    return prefix, sep, max(1, ntok // 2)


def _stmt_span(lines, k):
    j = k + 1
    while j < len(lines):
        s = lines[j].lstrip()
        if s.startswith("+"):
            j += 1
            continue
        if s.startswith("*") or not s:   # 문장 중간의 주석/빈 줄: 뒤에 '+'가 이어지면 문장의 일부
            nxt = j + 1
            while nxt < len(lines) and (lines[nxt].lstrip().startswith("*") or not lines[nxt].strip()):
                nxt += 1
            if nxt < len(lines) and lines[nxt].lstrip().startswith("+"):
                j = nxt
                continue
        break
    return j


def netlist_like(src, elem, t, v, out):
    lines, enc, nl = _read(src)
    pat = re.compile(r"^\s*" + re.escape(elem) + r"\s", re.I)
    ks = [k for k, ln in enumerate(lines) if pat.match(ln)]
    k = next((k for k in ks if re.search(r"(?i)\bpwl\b", " ".join(lines[k:_stmt_span(lines, k)]))), None)
    if k is None:
        raise UserInputError(f"원본 파일 {src}에서 '{elem}' PWL 소스를 찾지 못했습니다.")
    j = _stmt_span(lines, k)
    stmt = lines[k:j]
    nc = lambda ln: ln.split("$", 1)[0]  # noqa: E731  (HSPICE 줄 끝 주석)
    joined_nc = " ".join([nc(stmt[0])] + [nc(ln.lstrip()[1:]) if ln.lstrip().startswith("+") else "" for ln in stmt[1:]])
    notes = []
    data_pwl = re.search(r"(?i)\bpwl\b\s*\(?\s*([A-Za-z_]\w*)\s*,?\s*([A-Za-z_]\w*)\s*\)?", joined_nc)
    if data_pwl and formats.spice_number(data_pwl.group(1)) is None:
        return data_like(lines, enc, nl, data_pwl.group(1), data_pwl.group(2), t, v, out)
    m = re.search(r"(?i)\bpwl\b\s*\(?", stmt[0])
    if not m:
        raise UserInputError(f"'{elem}' 문장의 첫 줄에서 PWL 키워드를 찾지 못해 같은 양식으로 쓸 수 없습니다.")
    head = stmt[0][:m.end()]
    paren = head.rstrip().endswith("(")
    after_head = stmt[0][m.end():]
    nums_first = [x for x in re.split(r"[\s,()]+", after_head.split("$", 1)[0]) if x and _NUM_TOK.match(x)]
    # 닫는 괄호 뒤 옵션(TD=, R 등)과 닫는 모양
    body = joined_nc[joined_nc.lower().find("pwl") + 3:]
    tail, close_alone = "", False
    if paren:
        r = body.rfind(")")
        tail = body[r + 1:].strip() if r >= 0 else ""
        close_alone = any(re.match(r"^\s*\+\s*\)", ln) for ln in stmt[1:])
    else:
        opts = re.findall(r"(?i)\b(?:td|r)\s*=\s*[^\s(),=]+|\s[rR]\s*$", body)
        tail = " ".join(o.strip() for o in opts)
    all_toks = [x for x in re.split(r"[\s,()=]+", body) if x]
    style = NumStyle(all_toks)
    cont = [ln for ln in stmt[1:] if ln.lstrip().startswith("+") and
            [x for x in re.split(r"[\s,()]+", ln.lstrip()[1:].split("$", 1)[0]) if x and _NUM_TOK.match(x)]]
    if cont:
        prefix, sep, per = _style_from_line(cont[0])
    else:
        prefix, sep, per = "+ ", (", " if "," in after_head else " "), 1
    if not cont and len(t) > 50:
        notes.append("원본은 한 줄에 점을 다 썼지만 점이 많아 '+' 이어쓰기 줄로 나눴습니다.")
    new = []
    tv = list(zip(t, v))
    if nums_first and (cont or len(t) <= 50):
        n1 = max(1, len(nums_first) // 2) if cont else len(t)
        first = [f"{style.t(a)}{sep}{style.v(b)}" for a, b in tv[:n1]]
        new.append(head + ("" if head.endswith(("(", " ")) else " ") + sep.join(first))
        rest_t, rest_v = t[n1:], v[n1:]
    else:
        new.append(head.rstrip())
        rest_t, rest_v = t, v
    new += _pair_lines(np.asarray(rest_t), np.asarray(rest_v), style, prefix, sep, per)
    if paren:
        if close_alone:
            new.append(re.match(r"^(\s*\+\s*)", prefix + "x").group(1) + ")" + (" " + tail if tail else ""))
        else:
            new[-1] += ")" + (" " + tail if tail else "")
    elif tail:
        new[-1] += " " + tail
    dropped = sum(1 for ln in stmt[1:] if ln.lstrip().startswith("*"))
    if dropped:
        notes.append(f"'{elem}' 문장 중간에 있던 주석 줄 {dropped}개는 점 목록과 함께 다시 쓰면서 빠졌습니다.")
    _write(out, lines[:k] + new + lines[j:], enc, nl)
    return notes


def data_like(lines, enc, nl, tcol, vcol, t, v, out):
    for k, ln in enumerate(lines):
        h = ln.split()
        if h and h[0].lower() == ".data" and len(h) >= 3 and tcol.lower() in [x.lower() for x in h[2:]]:
            cols = [x.lower() for x in h[2:]]
            if len(cols) != 2 or vcol.lower() not in cols:
                raise UserInputError(f".DATA {h[1]} 블록에 열이 {len(cols)}개라 시간·전류만으로는 같은 양식으로 쓸 수 없습니다.")
            e = next((j for j in range(k + 1, len(lines)) if lines[j].strip().lower().startswith(".enddata")), None)
            if e is None:
                raise UserInputError(f".DATA {h[1]} 블록의 .ENDDATA를 찾지 못했습니다.")
            body = [ln2 for ln2 in lines[k + 1:e] if ln2.strip() and not ln2.lstrip().startswith("*")]
            style = NumStyle(" ".join(body).replace("+", " ").split())
            prefix, sep, per = _style_from_line(body[0]) if body else ("", " ", 1)
            tt, vv = (t, v) if cols.index(tcol.lower()) == 0 else (v, t)
            rows = []
            for a, b in zip(tt.tolist(), vv.tolist()):
                fa = style.t(a) if tt is t else style.v(a)
                fb = style.v(b) if tt is t else style.t(b)
                rows.append(prefix + fa + sep + fb)
            _write(out, lines[:k + 1] + rows + lines[e:], enc, nl)
            return []
    raise UserInputError(f"원본에서 .DATA 블록({tcol}, {vcol})을 찾지 못했습니다.")


def pwl_values_like(src, t, v, out):
    lines, enc, nl = _read(src)
    isnum = [bool([x for x in re.split(r"[\s,()]+", ln.lstrip().lstrip("+").split("$", 1)[0]) if x]) and
             all(_NUM_TOK.match(x) for x in re.split(r"[\s,()]+", ln.lstrip().lstrip("+").split("$", 1)[0]) if x)
             for ln in lines]
    idx = [k for k, f in enumerate(isnum) if f]
    if not idx:
        raise UserInputError("원본 PWL 파일에서 값 줄을 찾지 못했습니다.")
    a, b = idx[0], idx[-1]
    style = NumStyle(" ".join(lines[a:b + 1]).replace("+", " ").replace(",", " ").split())
    prefix, sep, per = _style_from_line(lines[a])
    _write(out, lines[:a] + _pair_lines(t, v, style, prefix, sep, per) + lines[b + 1:], enc, nl)
    return []


def table_like(src, info, t, v, out):
    parsed = formats.read_file(Path(src))
    lines, enc, nl = _read(src)
    spec = formats.detect_spec(lines[:3000])
    if spec is None:
        raise UserInputError("원본 표의 양식을 다시 읽지 못했습니다.")
    cols = parsed.blocks[0].columns
    used = [c for c in cols if c.role != "drop"]
    if len(parsed.blocks) > 1 or len(used) != 2:
        raise UserInputError(f"원본 표에 데이터 열이 {len(used)}개{' / 묶음이 여러 개' if len(parsed.blocks) > 1 else ''}라 "
                             "시간·전류만으로는 같은 양식으로 쓸 수 없습니다. csv/txt로 저장해 주세요.")
    tpos = next(k for k, c in enumerate(cols) if c.role == "time")
    cpos = next(k for k, c in enumerate(cols) if c.role != "time" and c.role != "drop")
    tj, cj = spec.cols[tpos], spec.cols[cpos]

    def factor(u, kind):
        u = (u or "").split(" ")[0]
        k, f = unit_info(u)
        return f if k == kind else 1.0
    tf, cf = factor(info.get("time_unit"), "time"), factor(info.get("current_unit"), "current")
    first = lines[spec.start]
    style = NumStyle(formats.tok_line(first, spec.delim) if spec.delim else [], spec.dc)
    width = max(spec.maxfields, tj + 1, cj + 1)
    sep = {"ws": " ", None: ","}.get(spec.delim, spec.delim)
    lead = re.match(r"^(\s*)", first).group(1) if spec.delim == "ws" else ""
    rows = []
    for a, b in zip((t / tf).tolist(), (v / cf).tolist()):
        f = [""] * width
        f[tj], f[cj] = style.t(a), style.v(b)
        if spec.delim == "ws":
            f = [x for x in f if x]
        rows.append(lead + sep.join(f))
    end = len(lines)
    while end > spec.start and not lines[end - 1].strip():
        end -= 1
    _write(out, lines[:spec.start] + rows + lines[end:], enc, nl)
    return []


def write_like_source(meta, t, i, out, template=None, column=None):
    info = meta.get("load_info") or {}
    src = template or meta.get("source")
    if not src or not Path(src).is_file():
        raise UserInputError("이 파형에는 원본 파일 정보가 없거나 원본 파일이 없습니다. 틀로 쓸 원본 파일 경로(template_path)를 알려주세요.")
    fmt = meta.get("format", "") if not template else ""
    elem = column or info.get("current_column")
    if template:
        kind = formats.sniff(formats.Source(Path(src)))
        fmt = "HSPICE 넷리스트 PWL" if kind == "pwl" else "표"
    if "넷리스트" in fmt or (kind_is_pwl(src) and elem and elem != "PWL"):
        if not elem:
            raise UserInputError("원본 넷리스트에서 어느 소스의 PWL을 바꿀지 모릅니다. 소스 이름(template_column)을 알려주세요.")
        return netlist_like(src, elem, t, i, out)
    if "PWL" in fmt or kind_is_pwl(src):
        return pwl_values_like(src, t, i, out)
    return table_like(src, info, t, i, out)


def kind_is_pwl(src):
    try:
        return formats.sniff(formats.Source(Path(src))) == "pwl"
    except UserInputError:
        return False
