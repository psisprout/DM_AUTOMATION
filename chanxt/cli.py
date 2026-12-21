"""Headless driver: a saved project in, HTML plots and CSV values out.

    python -m chanxt.cli project.json --html out.html --csv out.csv
    python -m chanxt.cli project.json --preset "Byte0 WRITE" --list
    python -m chanxt.cli project.json --model revB=/new/path/revB.s41p --html cmp.html
    python -m chanxt.cli project.json --eye eye.csv --eye-html eye.html --eye-csv eye_bits.csv
    python -m chanxt.cli project.json --eye-values values.csv --victims "DQ*, DM*" --rise-ui 0.2
    python -m chanxt.cli project.json --vtf-setup vtf_setup.json --html out.html
    python -m chanxt.cli project.json --sbr "DQ3=010, DQ4=101" --sbr-scenario WRITE --sbr-html sbr.html
    python -m chanxt.cli project.json --sbr "DQ3=010" --sbr-decks run/     (then run the decks)
    python -m chanxt.cli project.json --sbr-read run/ --sbr-html sbr_spice.html
    python -m chanxt.cli project.json --sbr "DQ10=010, DQ*=101" --sbr-split DQ10 --sbr-breakdown bd.csv
"""

from __future__ import annotations

import argparse
import math
import os
import re
import sys

from . import correlate, export
from .project import Project
from .select import FilterSpec, default_spec, preview, run_filter
from .units import parse_freq_list
from .workflow import build, load_networks


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="chanxt", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("project", help="project .json saved from the GUI")
    ap.add_argument("--model", action="append", default=[], metavar="ALIAS=PATH",
                    help="use a different .sNp for a model (repeatable)")
    ap.add_argument("--preset", help="selection preset saved in the project "
                    "(default: the project's last selection, else a basic view)")
    ap.add_argument("--split", help="split panels by: comma list of "
                    + ", ".join(export.SPLIT_DIMS))
    ap.add_argument("--html", help="write the plot report here (every curve; the selection "
                    "opens as plots)")
    ap.add_argument("--html-selected-only", action="store_true",
                    help="put only the selected curves in the HTML (a smaller file)")
    ap.add_argument("--csv", help="write values at frequencies here")
    ap.add_argument("--freqs", help="frequencies for --csv, e.g. '2.67, 5.33 GHz'")
    ap.add_argument("--no-nyquist", action="store_true", help="omit the Nyquist column")
    ap.add_argument("--list", action="store_true", help="print the selected curves")
    ap.add_argument("--vtf-setup", metavar="JSON",
                    help="VTF terminations saved with the GUI's 'Save setup...': they replace the "
                         "project's for the scenarios of the same name")
    eye = ap.add_argument_group(
        "eye correlation", "eye data (net, eye_ps and / or eye_mv; optional scenario, model, byte, "
        "rx) against IL, RL and PSXT, at Nyquist and data-spectrum weighted (PSXT: the ICN); "
        "unset options come from the project")
    eye.add_argument("--eye", metavar="CSV", help="the eye data")
    eye.add_argument("--eye-html", metavar="PATH", help="write the correlation report here")
    eye.add_argument("--eye-csv", metavar="PATH",
                     help="write the bit table here (the aggressors to <name>_xt.csv, the statistics to "
                          "<name>_stats.csv)")
    eye.add_argument("--eye-values", metavar="PATH",
                     help="no eye data: every victim's IL / RL / PSXT and aggressor parts "
                          "(and <name>_xt.csv)")
    eye.add_argument("--victims", metavar="PATTERN",
                     help="victim nets to keep, e.g. 'DQ*, DM*' (aggressors stay every driven net)")
    eye.add_argument("--eye-model", metavar="ALIAS", help="model of rows without a model column")
    eye.add_argument("--eye-basis", choices=correlate.BASES,
                     help="vtf (default) or s: the S-parameter IL / RL / PSXT")
    edge = eye.add_mutually_exclusive_group()
    edge.add_argument("--rise-ps", type=float,
                      help="driver edge in ps, the same for every net (0 = ideal edge, no TX filter)")
    edge.add_argument("--rise-ui", type=float,
                      help="driver edge in UI of each net's own bit rate, e.g. 0.2 (0 = ideal edge)")
    eye.add_argument("--rise-def", choices=correlate.RISE_DEFS,
                     help="what the edge measures (%%): 0-100 is a linear ramp, weighted as "
                          "entered (sinc^2(f t_r)); 20-80 / 10-90 use IEEE 802.3's f_t = 0.2365 / t_r(20-80)")
    eye.add_argument("--rx-bw", type=float, help="receiver bandwidth f_r / f_b (0 = no RX filter, not 0 Hz)")
    sb = ap.add_argument_group(
        "single bit response", "the project's tab 7 settings, with these over them")
    sb.add_argument("--sbr", metavar="NET=BIT,...",
                    help="the driven nets and their bit, 010 or 101: 'DQ3=010, DQ4=101', or "
                         "with patterns 'DQ10=010, DQ*=101' (a name beats a pattern; default: "
                         "the project's)")
    sb.add_argument("--sbr-scenario", metavar="NAME", help="scenario (default: the project's)")
    sb.add_argument("--sbr-html", metavar="PATH", help="write the waveform page here")
    sb.add_argument("--sbr-csv", metavar="PATH", help="write the waveforms here (mV per port)")
    sb.add_argument("--sbr-table", metavar="PATH",
                    help="write peak / main cursor / h-1 h+1 h+2 / ISI per port here")
    sb.add_argument("--sbr-split", metavar="NETS",
                    help="break these nets' waveforms down into their own net's part and each "
                         "aggressor's ('DQ10, DQ3'; built-in engine)")
    sb.add_argument("--sbr-breakdown", metavar="PATH",
                    help="write the breakdown here (total / own / each aggressor / their sum)")
    sb.add_argument("--sbr-decks", metavar="DIR",
                    help="write the SPICE (PrimeSim) decks under DIR/<model>/sbr/ instead of "
                         "running the built-in engine; run them with your simulator")
    sb.add_argument("--sbr-read", metavar="DIR",
                    help="the waveforms of the SPICE runs under DIR (decks written by "
                         "--sbr-decks or the GUI) instead of the built-in engine")
    args = ap.parse_args(argv)

    try:
        project = Project.load(args.project)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    overrides = {}
    for item in args.model:
        alias, _, path = item.partition("=")
        if not path:
            print(f"error: --model wants ALIAS=PATH, got {item!r}", file=sys.stderr)
            return 2
        overrides[alias] = path
    try:
        networks = load_networks(project, overrides)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if args.vtf_setup:
        try:
            for line in project.load_vtf_setup(args.vtf_setup):
                print(f"VTF setup: {line}")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    analysis = build(project, networks)

    if args.preset:
        if args.preset not in project.presets:
            names = ", ".join(sorted(project.presets)) or "none saved"
            print(f"error: no preset {args.preset!r} ({names})", file=sys.stderr)
            return 2
        spec = FilterSpec.from_dict(project.presets[args.preset])
    elif "_last" in project.presets:
        spec = FilterSpec.from_dict(project.presets["_last"])
    else:
        spec = default_spec(analysis)
    models = [m for m in spec.models if m in analysis.models] or list(analysis.models)
    spec.models = models
    keys = run_filter(analysis, spec)
    print(f"{len(keys)} curve(s) selected over {len(models)} model(s)")

    if args.list:
        for row in preview(analysis, keys, models):
            vals = "  ".join(
                f"{m}={'-' if math.isnan(v) else f'{v:.2f}'}" for m, v in row.values.items()
            )
            print(f"  {row.label:<48} Nyq {row.nyquist_ghz:g} GHz  {vals}")

    split = (args.split.split(",") if args.split
             else list(project.plot.get("split_by", ["metric"])))
    bad = [d for d in split if d and d not in export.SPLIT_DIMS]
    if bad:
        print(f"error: unknown split {bad}; use {', '.join(export.SPLIT_DIMS)}", file=sys.stderr)
        return 2
    if args.html:
        export.write_html(args.html, analysis, keys, models, [d for d in split if d],
                          include_all=not args.html_selected_only)
        print(f"wrote {args.html}")
    if args.csv:
        try:
            freqs = parse_freq_list(args.freqs if args.freqs is not None
                                    else str(project.plot.get("freqs", "")))
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        header, rows = export.extract_table(analysis, keys, models, freqs,
                                            include_nyquist=not args.no_nyquist)
        export.write_csv(args.csv, header, rows)
        print(f"wrote {args.csv} ({len(rows)} rows)")
    if args.sbr or args.sbr_html or args.sbr_csv or args.sbr_table or args.sbr_decks \
            or args.sbr_read or args.sbr_split or args.sbr_breakdown:
        code = _sbr(args, project, analysis)
        if code:
            return code
    if args.eye or args.eye_html or args.eye_csv or args.eye_values:
        return _eye(args, project, analysis)
    return 0


def _sbr(args, project: Project, analysis) -> int:
    from . import sbr

    st = sbr.SbrSettings.from_dict(project.sbr)
    if args.sbr_scenario:
        st.scenario = args.sbr_scenario
    if not st.scenario and len(project.scenarios) == 1:
        st.scenario = project.scenarios[0].name
    if args.sbr:
        import fnmatch

        st.bits = {}
        globs = []
        for item in re.split(r"[,;]", args.sbr):
            net, _, bit = item.strip().partition("=")
            if not item.strip():
                continue
            if bit.strip() not in sbr.PATTERNS:
                print(f"error: --sbr wants NET=010 or NET=101, got {item.strip()!r}",
                      file=sys.stderr)
                return 2
            if any(ch in net for ch in "*?["):
                globs.append((net.strip(), bit.strip()))
            else:
                st.bits[net.strip()] = bit.strip()
        if globs:  # DQ*=101: every net of the scenario that matches, unless named itself
            nets = sorted({n for md in analysis.models.values()
                           for n in md.roles.get(st.scenario, {})})
            for pat, bit in globs:
                for n in nets:
                    if fnmatch.fnmatchcase(n, pat) and n not in st.bits:
                        st.bits[n] = bit
    if args.sbr_split:
        st.split = [n.strip() for n in re.split(r"[,;]", args.sbr_split) if n.strip()]
    if args.sbr_decks:
        st.engine, st.work_dir = "spice", args.sbr_decks
        try:
            decks = sbr.write_decks(analysis, st, log=print)
        except (OSError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        cmd = st.command.split()[0] if st.command.split() else "your simulator"
        print(f"wrote {len(decks)} deck(s); run each one in its folder ({cmd} ...), "
              f"then read them with --sbr-read {args.sbr_decks}")
        return 0
    if args.sbr_read:
        st.engine = "spice"
        curves = sbr.loud(sbr.read_dir(args.sbr_read, st, log=print), st)
        if not curves:
            print(f"error: no SPICE waveforms under {args.sbr_read}", file=sys.stderr)
            return 2
    else:
        try:
            curves = sbr.run(analysis, st, log=print)
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    print(f"SBR: {len(curves)} waveform(s); {st.describe(project)}")
    for row in sbr.summary_rows(curves):
        if row[4] == "thru":
            print(f"  {row[0]} {row[1]}@{row[2]}: h0 {row[10]:.2f} mV at {row[11]:.1f} ps, "
                  f"h-1 {row[12]:.2f}, h+1 {row[13]:.2f}, h+2 {row[14]:.2f}, ISI {row[15]:.2f} mV")
    if args.sbr_html:
        sbr.write_html(curves, args.sbr_html, settings=st, project=project)
        print(f"wrote {args.sbr_html}")
    if args.sbr_csv:
        sbr.write_csv(curves, args.sbr_csv)
        print(f"wrote {args.sbr_csv}")
    if args.sbr_table:
        sbr.write_summary_csv(curves, args.sbr_table)
        print(f"wrote {args.sbr_table}")
    rows = sbr.breakdown_rows(curves)
    for row in rows:
        if row[5] == "total":
            print(f"  breakdown {row[0]} {row[1]}@{row[2]} ({row[4]}) at {row[12]:.1f} ps: "
                  f"total {row[11]:.2f} mV")
        else:
            name = {"own": f"own {row[6]}", "aggressors": "aggressors"}.get(row[5], row[6])
            print(f"      {name} {row[7]}: {row[11]:.2f} mV (peak {row[9]:.2f} mV at {row[10]:.1f} ps)")
    if args.sbr_breakdown:
        if not rows:
            print("error: no breakdown (name the nets with --sbr-split; built-in engine only)",
                  file=sys.stderr)
            return 2
        sbr.write_breakdown_csv(curves, args.sbr_breakdown)
        print(f"wrote {args.sbr_breakdown}")
    return 0


def _eye(args, project: Project, analysis) -> int:
    st = correlate.EyeSettings.from_dict(project.eye)
    for opt, name in (("eye", "csv"), ("eye_model", "model"), ("eye_basis", "basis"),
                      ("rise_ps", "rise_ps"), ("rise_def", "rise_def"), ("rx_bw", "rx_bw"),
                      ("victims", "victims")):
        value = getattr(args, opt)
        if value is not None:
            setattr(st, name, value)
    if args.rise_ps is not None:
        st.rise_unit = "ps"
    if args.rise_ui is not None:
        st.rise_ui, st.rise_unit = args.rise_ui, "UI"
    if args.eye_values:
        vals = correlate.extract_values(analysis, st)
        for line in vals.messages:
            print(f"note: {line}")
        if not vals.bits:
            return 1
        written = correlate.write_csv(vals, args.eye_values)
        written += (correlate.write_html(vals, os.path.splitext(args.eye_values)[0] + ".html"),)
        print(f"{len(vals.bits)} victim(s), driver edge {st.describe_edge()} - wrote "
              + ", ".join(written))
        if not (args.eye or args.eye_html or args.eye_csv):
            return 0
    if not st.csv:
        print("error: no eye data: give --eye CSV", file=sys.stderr)
        return 2
    try:
        rows = correlate.read_eye_csv(st.csv)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    res = correlate.correlate(analysis, rows, st)
    print(correlate.matched_line(res, len(rows)))
    print(f"driver edge: {st.describe_edge()}")
    for line in res.messages:
        print(f"note: {line}")
    for line in correlate.summary_lines(res):
        print(line)
    if not res.bits:
        return 1
    if args.eye_html:
        correlate.write_html(res, args.eye_html)
        print(f"wrote {args.eye_html}")
    if args.eye_csv:
        print("wrote " + ", ".join(correlate.write_csv(res, args.eye_csv)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
