"""Outputs: a self-contained HTML plot report and CSV value tables."""

from __future__ import annotations

import base64
import csv
import datetime
import json
import math
import os
from typing import Dict, List, Optional, Sequence

import numpy as np

from .analysis import Analysis, Key, metric_name

WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
SPLIT_DIMS = ("metric", "model", "victim", "loc")
SPLIT_LABELS = {"metric": "Metric", "model": "Model", "victim": "Victim net", "loc": "Location"}



# ----------------------------------------------------------------------
# values at frequencies
# ----------------------------------------------------------------------


def extract_table(
    analysis: Analysis,
    keys: Sequence[Key],
    models: Sequence[str],
    freqs_hz: Sequence[float],
    include_nyquist: bool = True,
):
    """Rows of dB values, linearly interpolated, one row per (item, model)."""
    header = ["model", "scenario", "metric", "observed_at", "victim",
              "aggressor", "aggressor_at", "type", "label"]
    if include_nyquist:
        header += ["nyquist_GHz", "dB@nyquist"]
    header += [f"dB@{f / 1e9:g}GHz" for f in freqs_hz]
    rows = []
    for key in keys:
        for m in models:
            if analysis.item(m, key) is None:
                continue
            row = [
                m, key.scen or "(basic)", key.kind, key.obs, key.victim,
                key.aggr, key.src, analysis.xtype(key),
                analysis.label(key),
            ]
            if include_nyquist:
                nyq = analysis.nyquist_hz(key)
                row += [round(nyq / 1e9, 6), _r(analysis.value_at(m, key, nyq))]
            row += [_r(analysis.value_at(m, key, f)) for f in freqs_hz]
            rows.append(row)
    return header, rows


def write_csv(path: str, header: List[str], rows: List[list]) -> str:
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:  # BOM: Excel
        w = csv.writer(fh)
        w.writerow(header)
        for row in rows:
            w.writerow(["" if (isinstance(v, float) and math.isnan(v)) else v for v in row])
    return path


def _r(v: float) -> float:
    return v if math.isnan(v) else round(v, 3)


# ----------------------------------------------------------------------
# HTML: a plot builder page
# ----------------------------------------------------------------------
#
# Every curve goes into the page; the page has plot windows, and the user
# adds curves to a window from a searchable list, removes them, and sets each
# trace's colour, width and dash.  Colours follow one fixed palette in the
# order curves sit in a window, models differ by dash.
#
# Data (``D`` in the page):
#   xs      x arrays, base64 little-endian float32
#   keys    one per curve: l = label, g = facet values, n = marker x (Nyquist)
#   series  [key index, model index, x index, base64 int16 of y * 100]
#   panes   the windows the page opens with: {title, items: [series id]}


def _b64_f32(x) -> str:
    return base64.b64encode(np.asarray(x, dtype="<f4").tobytes()).decode("ascii")


def _b64_i16(y, yq: float = 100.0) -> str:
    """``y * yq`` as int16; NaN (or anything unplottable) as -32768."""
    y = np.asarray(y, dtype=float)
    q = np.clip(np.round(y * yq), -32767, 32767)
    q[~np.isfinite(y)] = -32768
    return base64.b64encode(q.astype("<i2").tobytes()).decode("ascii")


def series_id(model: str, key_id: str) -> str:
    """Stable name of one trace; saved layouts refer to traces by it."""
    return f"{model}|{key_id}"


def key_id(key: Key) -> str:
    return "|".join(key)


def plot_page_data(title: str, *, xlabel: str, ylabel: str, facets: Sequence[str],
                   models: Sequence[dict], xs: Sequence, keys: Sequence[dict],
                   series: Sequence[tuple], panes: Sequence[dict], meta: str = "",
                   marker_label: str = "", yq: float = 100.0) -> dict:
    """The page data; ``series`` are (key index, model index, x index, y array).  The
    y values are stored as int16 of ``y * yq``: 0.01 steps up to +-327 by default."""
    return {
        "v": 2,
        "title": title,
        "generated": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "meta": meta,
        "xlabel": xlabel,
        "ylabel": ylabel,
        "marker": marker_label,
        "facets": list(facets),
        "models": list(models),
        "xs": [_b64_f32(x) for x in xs],
        "keys": list(keys),
        "series": [[k, m, x, _b64_i16(y, yq)] for k, m, x, y in series],
        "panes": list(panes),
        "yq": yq,
    }


def _metric(key: Key) -> str:
    from .analysis import metric_short

    return metric_short(key)


def build_report(
    analysis: Analysis,
    keys: Sequence[Key],
    models: Sequence[str],
    split_by: Sequence[str] = ("metric",),
    title: str = "Channel S-parameter report",
    include_all: bool = True,
) -> dict:
    """Page data: every curve of ``models`` (or only ``keys``), with the
    windows to open with built from ``keys`` split by ``split_by``."""
    split_by = [d for d in SPLIT_DIMS if d in split_by]
    all_keys: List[Key] = []
    seen = set()
    source = []
    if include_all:
        for m in models:
            source += analysis.keys(m)
    source += list(keys)
    for key in source:
        if key not in seen:
            seen.add(key)
            all_keys.append(key)
    from .select import sort_keys

    all_keys = sort_keys(analysis, all_keys)
    kidx = {k: i for i, k in enumerate(all_keys)}
    from .connect import net_groups

    groups = net_groups(sorted({k.victim for k in all_keys if k.victim}))
    key_rows = []
    for key in all_keys:
        grp, chan = groups.get(key.victim, ("", ""))
        key_rows.append({
            "id": key_id(key),
            "l": analysis.label(key),
            "s": search_alias(analysis, models, key),
            "g": [key.scen, _metric(key), key.obs, grp, chan],
            "n": round(analysis.nyquist_hz(key) / 1e9, 6),
        })
    series = []
    for mi, m in enumerate(models):
        for key in all_keys:
            if analysis.item(m, key) is not None:
                series.append((kidx[key], mi, mi, analysis.curve(m, key)))

    panes: Dict[tuple, dict] = {}
    for key in keys:
        for m in models:
            if analysis.item(m, key) is None:
                continue
            dims = {"metric": metric_name(key), "model": m, "victim": key.victim, "loc": key.obs}
            pkey = tuple(dims[d] for d in split_by)
            pane = panes.get(pkey)
            if pane is None:
                pane = panes[pkey] = {"title": " · ".join(pkey) if pkey else "Selected curves",
                                      "items": []}
            pane["items"].append(series_id(m, key_id(key)))
    proj = analysis.project
    meta = f"Nyquist from {proj.default_gbps:g} Gbps"
    if proj.net_gbps:
        meta += " (" + ", ".join(f"{n} {g:g}" for n, g in sorted(proj.net_gbps.items())) + ")"
    return plot_page_data(
        title,
        xlabel="Frequency (GHz)",
        ylabel="dB",
        facets=["Scenario", "Metric", "Observed at", "Net group", "Channel"],
        models=[{"alias": m, "path": analysis.models[m].network.path} for m in models],
        xs=[analysis.models[m].freq / 1e9 for m in models],
        keys=key_rows,
        series=series,
        panes=list(panes.values()) or [{"title": "Plot 1", "items": []}],
        meta=meta,
        marker_label="Nyquist",
    )


def render_html(data: dict) -> str:
    with open(os.path.join(WEB, "plot_template.html"), encoding="utf-8") as fh:
        page = fh.read()
    with open(os.path.join(WEB, "plotly.min.js"), encoding="utf-8") as fh:
        plotly = fh.read().replace("</script", "<\\/script")
    blob = json.dumps(data, separators=(",", ":"), allow_nan=False).replace("</", "<\\/")
    page = page.replace("__TITLE__", _html_escape(data["title"]))
    page = page.replace("/*__DATA__*/", blob)
    head, tail = page.split("/*__PLOTLY__*/")
    return head + plotly + tail


def search_alias(analysis: Analysis, models: Sequence[str], key: Key) -> str:
    """More text the report's search finds a curve by: the label with ASCII arrows
    (``<-``, ``->``) and the observing side as ``@tx`` / ``@rx`` (the victim's driving /
    receiving side in the scenario) as well as its own name."""
    lab = analysis.label(key).replace("\u2190", "<-").replace("\u2192", "->")
    out = [lab]
    if key.scen and key.victim and key.obs:
        for m in models:
            md = analysis.models.get(m)
            r = md.roles.get(key.scen, {}).get(key.victim) if md is not None else None
            if not r:
                continue
            outs = {o[0] for o in r[2]}
            role = "tx" if key.obs == r[0] else "rx" if key.obs in outs else ""
            if role:
                out.append(lab.replace(f"@{key.obs}", f"@{role}", 1)
                           .replace(f"{key.src}->{key.obs}", f"{key.src}->{key.obs} tx->rx", 1))
            break
    return " ; ".join(dict.fromkeys(out))


def write_html(path: str, analysis: Analysis, keys: Sequence[Key], models: Sequence[str],
               split_by: Sequence[str] = ("metric",), title: Optional[str] = None,
               include_all: bool = True) -> str:
    data = build_report(analysis, keys, models, split_by,
                        title or os.path.splitext(os.path.basename(path))[0], include_all)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(render_html(data))
    return path


def _html_escape(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
