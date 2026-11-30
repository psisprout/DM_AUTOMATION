"""인터랙티브 HTML 그래프 (한 파일, 외부 라이브러리·인터넷 없이 브라우저에서 열림).

확대/축소(휠, 드래그), 이동, 파형 켜고 끄기, 겹쳐/나눠 보기, 십자선 값 표시, 보이는 구간 통계,
A/B 커서 구간 통계, 다크 모드, PNG 저장. 화면은 확대할 때마다 그 구간의 원래 점으로 다시 그린다.
"""

from __future__ import annotations

import base64
import datetime as _dt
import html
import json
from pathlib import Path

import numpy as np

from . import ops
from .common import fmt_t

TEMPLATE = Path(__file__).with_name("viewer_template.html")
MAX_TOTAL = 4_000_000      # HTML 하나에 넣는 전체 점 수 (파일 크기 ≈ 점 수 × 16 byte)
MAX_TRACE = 1_000_000      # 파형 하나에 넣는 최대 점 수
MAX_TRACES = 16            # 색 8개 × (실선, 점선)


def _b64(a: np.ndarray) -> str:
    return base64.b64encode(np.ascontiguousarray(a).tobytes()).decode("ascii")


def decimate_minmax(t: np.ndarray, i: np.ndarray, m: int):
    """m점 이하로 줄이되 구간마다 최소·최대 점을 남긴다 (spike 유지, 시간 순서 유지)."""
    n = len(t)
    nb = max(1, m // 2)
    if n <= m:
        return t, i
    B = int(np.ceil(n / nb))
    pad = nb * B - n
    ip = np.concatenate([i, np.full(pad, i[-1])]) if pad else i
    blk = ip.reshape(nb, B)
    base = np.arange(nb) * B
    a = np.minimum(base + np.argmin(blk, axis=1), n - 1)
    b = np.minimum(base + np.argmax(blk, axis=1), n - 1)
    idx = np.unique(np.concatenate([a, b, [0, n - 1]]))
    return t[idx], i[idx]


def write_html(profs, out_path, title=None, visible=None, t_start=None, t_end=None, mode="overlay", ma=None,
               ma_raw="dim", y_min=None, y_max=None):
    """profs: [Profile]. visible: 처음에 켜 둘 이름 집합 (None이면 전부).
    ma: 처음부터 켜 둘 이동평균 창 길이[s] (None이면 꺼짐, 화면에서 언제든 바꿀 수 있음). ma_raw: dim|show|hide"""
    if len(profs) > MAX_TRACES:
        raise ValueError(f"한 그래프에는 파형을 {MAX_TRACES}개까지 넣을 수 있습니다 (요청 {len(profs)}개).")
    budget = max(20_000, min(MAX_TRACE, MAX_TOTAL // max(1, len(profs))))
    traces, notes = [], []
    for p in profs:
        t, i, changed = ops.monotonic_view(p.t, p.i)
        note = []
        if changed:
            note.append("원본 점 그대로인 파형이라 역행을 정리한 사본으로 표시")
        if (t_start is not None or t_end is not None) and len(t) > budget:
            t, i = ops.crop(t, i, t_start, t_end)
            note.append(f"지정 구간({fmt_t(float(t[0]))}~{fmt_t(float(t[-1]))})만 넣음")
        n0 = len(t)
        if n0 > budget:
            t, i = decimate_minmax(t, i, budget)
            note.append(f"표시용으로 {n0:,}점 → {len(t):,}점 축약 (구간별 최소·최대 유지). "
                        "자세히 보려면 구간(t_start/t_end)을 지정해 다시 그리세요")
            notes.append(f"'{p.name}'은 {n0:,}점이라 표시용으로 축약했습니다.")
        traces.append({
            "name": p.name,
            "t": _b64(np.asarray(t, dtype="<f8")),
            "i": _b64(np.asarray(i, dtype="<f4")),
            "points": int(len(p.t)),
            "visible": True if visible is None else p.name in visible,
            "note": "; ".join(note),
        })
    view = None
    if t_start is not None or t_end is not None:
        lo = min(float(p.t.min()) for p in profs)
        hi = max(float(p.t.max()) for p in profs)
        view = [float(t_start) if t_start is not None else lo, float(t_end) if t_end is not None else hi]
    shown = [p.name for p in profs if visible is None or p.name in visible]
    data = {
        "title": title or ", ".join(shown[:6]) + (" …" if len(shown) > 6 else ""),
        "subtitle": f"{_dt.datetime.now():%Y-%m-%d %H:%M} · 파형 {len(profs)}개 · current profile MCP",
        "traces": traces,
        "view": view,
        "mode": mode,
        "ma": float(ma) if ma else None,
        "ma_raw": ma_raw if ma_raw in ("dim", "show", "hide") else "dim",
        "yrange": [float(y_min), float(y_max)] if y_min is not None and y_max is not None else None,
    }
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    page = TEMPLATE.read_text(encoding="utf-8")
    page = page.replace("@@CP_TITLE@@", html.escape(data["title"].replace("@@", "@")), 1)
    page = page.replace("@@CP_DATA@@", payload, 1)
    Path(out_path).write_text(page, encoding="utf-8")
    return notes
