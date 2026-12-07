"""Command line entry point: ``python3 -m primesim_dm <command>``.

Three commands, one job: read a deck that already exists and say what is
wrong with it.  ``lint`` reports, ``graph`` draws the same connectivity,
``terminate`` writes the terminations for the nets nothing else touches.
Nothing here generates a deck.
"""

import argparse
import os
import re
import sys

from . import check as check_mod
from . import deck as deck_mod
from . import graph as graph_mod
from . import fdview as fdview_mod
from . import ports as ports_mod
from . import stages as stages_mod
from . import termgui as termgui_mod

__version__ = "0.1.0"


def _err(msg):
    sys.stderr.write("error: %s\n" % msg)
    return 2


# ---------------------------------------------------------------- lint
def cmd_lint(args):
    opaque = args.opaque or None
    if args.opaque and not args.no_default_opaque:
        opaque = list(deck_mod.DEFAULT_OPAQUE) + args.opaque
    elif args.no_default_opaque:
        opaque = args.opaque or []
    dk = deck_mod.read(args.deck,
                       follow_includes=not args.no_includes,
                       search_dirs=args.search_dir or [],
                       opaque=opaque, skip=args.skip or [],
                       max_depth=args.max_depth, profile=args.profile)
    if not dk.files:
        return _err("could not read any of: %s" % ", ".join(args.deck))
    checker = check_mod.Checker(dk, short_ohms=args.short_ohms,
                                keep_nets=args.keep_net or [],
                                force_connectivity=args.force_connectivity,
                                si=args.si, si_expect=args.si_expect,
                                si_ignore_passives=args.si_ignore_passives)
    findings = checker.run()
    counts = checker.counts()
    report = check_mod.render(
        dk, findings, counts, verbose=args.verbose,
        limit=0 if args.all else args.limit, summary_only=args.summary)
    sys.stdout.write(report)
    if args.output:
        # the full report, whatever the screen was trimmed to: a saved check
        # is there to be diffed against the next run
        full = check_mod.render(dk, findings, counts, verbose=True, limit=0)
        parent = os.path.dirname(os.path.abspath(args.output))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(full)
        print("wrote %s" % args.output)
    if counts[check_mod.SEV_ERROR]:
        return 1
    if args.strict and counts[check_mod.SEV_WARN]:
        return 1
    return 0


# ---------------------------------------------------------------- terminate
def _read_deck(args):
    opaque = args.opaque or None
    if args.opaque and not args.no_default_opaque:
        opaque = list(deck_mod.DEFAULT_OPAQUE) + args.opaque
    elif args.no_default_opaque:
        opaque = args.opaque or []
    return deck_mod.read(args.deck,
                         follow_includes=not args.no_includes,
                         search_dirs=args.search_dir or [],
                         opaque=opaque, skip=args.skip or [],
                         max_depth=args.max_depth,
                         profile=getattr(args, "profile",
                                         deck_mod.DEFAULT_PROFILE))


def cmd_terminate(args):
    dk = _read_deck(args)
    if not dk.files:
        return _err("could not read any of: %s" % ", ".join(args.deck))
    if dk.missing_includes and not args.force:
        return _err(
            "%d include(s) could not be read, so nets that belong to them "
            "look one-sided. Terminating those would paper over the real "
            "problem - fix the includes, or pass --force if you mean it."
            % len(dk.missing_includes))

    checker = check_mod.Checker(dk, keep_nets=args.keep_net or [])
    floating = checker.floating_nets()
    if args.exclude:
        drop = [re.compile(p) for p in args.exclude]
        floating = [f for f in floating
                    if not any(rx.search(f[0]) for rx in drop)]

    if args.gui:
        data = termgui_mod.model(dk, floating,
                                 source=os.path.abspath(args.deck[0]))
        if args.gui == "html":
            if not args.output or not args.output.lower().endswith(".html"):
                return _err("--gui html writes a page: give it -o FILE.html")
            parent = os.path.dirname(os.path.abspath(args.output))
            if parent and not os.path.isdir(parent):
                os.makedirs(parent)
            with open(args.output, "w", encoding="utf-8",
                      newline="\n") as fh:
                fh.write(termgui_mod.render(data))
            print("wrote %s (%d open node(s) to pick from)"
                  % (args.output, len(floating)))
            print("open it in a browser, pick nodes, apply C/R, then save "
                  ".inc")
            return 0
        if args.output and args.output.lower().endswith(".html"):
            return _err("-o FILE.html is for --gui html; the window saves "
                        "a .inc")
        try:
            from . import termqt
        except ImportError as exc:
            return _err("%s" % exc)
        return termqt.run(data, out_path=(os.path.abspath(args.output)
                                          if args.output else None))

    text = check_mod.render_terminations(
        dk, floating, kind="none" if args.nodes_only else args.type,
        value=args.value, value2=args.value2, to=args.to,
        prefix=args.prefix, source=os.path.abspath(args.deck[0]),
        sort=args.sort)

    if args.output:
        parent = os.path.dirname(os.path.abspath(args.output))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print("wrote %s (%d node(s))" % (args.output, len(floating)))
        print("review it, then add:  .include '%s'" % args.output)
    else:
        sys.stdout.write(text)
    return 0


# -------------------------------------------------------------------- graph
def _analyze(dk, args):
    """graph --analyze: the stages the picture would be laid out by."""
    rails = () if args.no_rails else (
        list(graph_mod.DEFAULT_RAILS) + (args.rail or []))
    if args.explain:
        text = stages_mod.explain(dk, args.explain, rails=rails)
    else:
        a = stages_mod.analyze(dk, rails=rails, hub=args.hub or [],
                               not_hub=args.not_hub or [], tx=args.tx or [])
        text = stages_mod.render(a, title=os.path.basename(args.deck[0]))
    if args.output:
        with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print("wrote %s" % args.output)
    else:
        sys.stdout.write(text)
    return 0


def _graph_format(output):
    """-o deck.html means html; nobody should have to say it twice."""
    ext = os.path.splitext(output or "")[1].lower()
    return {".html": "html", ".htm": "html", ".dot": "dot",
            ".gv": "dot"}.get(ext, "svg")


def cmd_graph(args):
    dk = _read_deck(args)
    if not dk.files:
        return _err("could not read any of: %s" % ", ".join(args.deck))
    if args.analyze:
        return _analyze(dk, args)

    layout = None
    if args.layout and os.path.isfile(args.layout):
        with open(args.layout, encoding="utf-8", errors="replace") as fh:
            try:
                layout = graph_mod.load_layout(fh.read(), args.layout)
            except graph_mod.LayoutError as exc:
                return _err(str(exc))
    elif args.layout:
        print("%s does not exist yet - drawing the automatic layout. "
              "Arrange it in the viewer and save it there." % args.layout)
    if layout is None and not args.old_layout:
        # columns by the stage analysis; a deck it finds no chain in (no
        # big blocks) keeps the plain layering
        rails_a = () if args.no_rails else (
            list(graph_mod.DEFAULT_RAILS) + (args.rail or []))
        a = stages_mod.analyze(dk, rails=rails_a, hub=args.hub or [],
                               not_hub=args.not_hub or [], tx=args.tx or [])
        if a.place:
            layout = stages_mod.to_layout(dk, a)

    rails = () if args.no_rails else (
        list(graph_mod.DEFAULT_RAILS) + (args.rail or []))
    fmt = args.format or _graph_format(args.output)
    g = graph_mod.build(dk, rails=rails, group_buses=not args.no_bus_groups,
                        max_elements=args.max_elements,
                        hide=args.hide or [], only=args.only or [],
                        hide_names=(layout.hidden if layout else []),
                        hide_nets=args.hide_net or [],
                        hide_net_names=(layout.hidden_nets if layout else []),
                        # the viewer can give hidden things back, so it is
                        # handed them; a static picture is not
                        keep_hidden=(fmt == "html"))

    # the picture is only as complete as the read that produced it, so it
    # says on its face what was left out - same reason lint prints a header
    header = ["%d element(s), %d net node(s)" % (len(g.boxes), len(g.nets))]
    if layout is not None and args.layout and os.path.isfile(args.layout):
        header.append("columns from %s" % os.path.basename(args.layout))
    elif layout is not None:
        header.append("columns by stage from the driver end (--analyze "
                      "prints them; --old-layout for the plain layering)")
    floating = [n for n in g.nets if n.floating]
    if floating:
        header.append("%d one-sided net node(s), drawn in red"
                      % len(floating))
    if g.absorbed:
        header.append("%d passive(s) folded into their node, not drawn as "
                      "instances" % g.absorbed)
    if g.hidden:
        crossing = len([n for n in g.nets if n.crosses])
        header.append("%d instance(s) hidden; %d net(s) still drawn reach "
                      "them, dashed" % (g.hidden, crossing))
    if g.hidden_nets:
        note = "%d net(s) hidden" % g.hidden_nets
        if g.hidden_nets_floating:
            note += " - %d of those were one-sided" % g.hidden_nets_floating
        header.append(note)
    if g.lost:
        # hiding is not free, and a finding that left the picture is worth
        # more than a tidy picture
        note = ("%d net(s) dropped with them: nothing drawn is left to "
                "connect" % g.lost)
        if g.lost_floating:
            note += " - %d of those were one-sided" % g.lost_floating
        header.append(note)
    if dk.missing_includes:
        header.append("INCOMPLETE: %d include(s) could not be read"
                      % len(dk.missing_includes))
    if dk.skipped_files:
        header.append("%d file(s) skipped, their elements are not drawn"
                      % len(dk.skipped_files))
    if dk.off_profile:
        kinds = sorted(set(k for _p, _l, _t, k in dk.off_profile))
        header.append("%d line(s) are element types --profile %s does not "
                      "read (%s), so they are not drawn"
                      % (len(dk.off_profile), dk.profile, " ".join(kinds)))
    if dk.unparsed:
        header.append("%d line(s) could not be split into nodes, so they are "
                      "not drawn" % len(dk.unparsed))
    if g.dropped:
        header.append("%d least-connected element(s) not drawn - listed "
                      "under 'past --max-elements'; raise --max-elements "
                      "(or 0) to keep them" % g.dropped)

    title = os.path.basename(args.deck[0])
    if fmt == "dot":
        text = graph_mod.render_dot(g)
    elif fmt == "html":
        text = graph_mod.render_html(g, title=title, header=header,
                                     layout=layout)
    else:
        text = graph_mod.render_svg(g, title=title, header=header,
                                    layout=layout)
    if g.unplaced:
        header.append("%d instance(s) the layout does not place, in a column "
                      "of their own" % g.unplaced)

    if args.output:
        parent = os.path.dirname(os.path.abspath(args.output))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent)
        with open(args.output, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        print("wrote %s" % args.output)
        for line in header:
            print("  %s" % line)
    else:
        sys.stdout.write(text)

    if args.save_layout:
        with open(args.save_layout, "w", encoding="utf-8",
                  newline="\n") as fh:
            fh.write(graph_mod.dump_layout(graph_mod.layout_of(g)))
        print("wrote %s" % args.save_layout)
    return 0


def cmd_ports(args):
    dk = _read_deck(args)
    if not dk.files:
        return _err("could not read any of: %s" % ", ".join(args.deck))
    rails = list(graph_mod.DEFAULT_RAILS) + (args.rail or [])
    src = os.path.abspath(args.deck[0])
    out = os.path.abspath(args.output) if args.output else \
        os.path.splitext(src)[0] + ".fd.sp"
    sweep = dict(fstart=args.fstart, fstop=args.fstop, points=args.points,
                 step=args.step,
                 z0=args.z0)

    if args.gui:
        try:
            from . import portsqt
        except ImportError as exc:
            return _err("%s" % exc)
        pick0 = None
        if args.from_:
            try:
                pick0 = ports_mod.load_pick(args.from_)
            except ports_mod.PortsError as exc:
                return _err(str(exc))
        return portsqt.run(dk, out, rails=rails, sweep=sweep,
                           overwrite=args.overwrite, pick=pick0)

    analysis = stages_mod.analyze(dk, rails=rails)
    cands = ports_mod.node_candidates(dk, rails=rails, analysis=analysis)
    pick = {"in": [], "out": [], "drop": [], "pairs": []}
    if args.from_:
        try:
            pick = ports_mod.load_pick(args.from_)
        except ports_mod.PortsError as exc:
            return _err(str(exc))
    if args.list or not (args.pick or args.in_ or args.out or args.from_):
        if not cands:
            print("no net here where the channel meets an IO model or a "
                  "termination")
            return 0
        print("nets a port can go on (* = at an end of the stage chain); "
              "what is beyond each is taken out:")
        for c in cands:
            print("  %s %-4s %-22s %-16s %s%s"
                  % ("*" if c["end"] else " ", c["role"], c["net"],
                     c["block"], stages_mod._names(c["outside"]),
                     "  (with %s)" % ", ".join(c["with"]) if c["with"]
                     else ""))
        if not args.list:
            print("\npick them with --in REGEX --out REGEX (net names, "
                  "matched from the start; repeatable), --pick REGEX "
                  "(instances), or --gui")
        return 0

    ins, outs = list(pick["in"]), list(pick["out"])
    try:
        if args.pick:
            rxs = [re.compile(p_, re.I) for p_ in args.pick]
            names = [el.name for el in dk.elements
                     if any(rx.search(el.name) for rx in rxs)
                     and any(el.name in c["outside"] for c in cands)]
            if not names:
                return _err("--pick %s matches no instance beyond a port "
                            "net; --list shows them" % " ".join(args.pick))
            i_, o_ = ports_mod.instance_nets(dk, names, rails, analysis)
            ins += [n for n in i_ if n not in ins]
            outs += [n for n in o_ if n not in outs]
        for which, pats, into in (("--in", args.in_, ins),
                                  ("--out", args.out, outs)):
            if not pats:
                continue
            got = ports_mod.match_nets(dk, pats, cands, rails)
            if not got:
                return _err("%s %s matches no signal net" % (
                    which, " ".join(pats)))
            into += [n for n in got if n not in into]
        pairs = list(pick["pairs"])
        for p_ in args.pair or ():
            if "=" not in p_:
                return _err("--pair wants IN=OUT, got %s" % p_)
            pairs.append(tuple(x.strip() for x in p_.split("=", 1)))
        pl = ports_mod.node_plan(dk, ins, outs, pairs=pairs,
                                 keep=args.keep or (), rails=rails,
                                 analysis=analysis,
                                 drop=pick["drop"] + (args.drop or []))
    except (ports_mod.PortsError, re.error) as exc:
        return _err(str(exc))
    try:
        term = _vtf_args(args)
    except ports_mod.PortsError as exc:
        return _err(str(exc))
    parent = os.path.dirname(out)
    if parent and not os.path.isdir(parent):
        return _err("folder %s does not exist" % parent)
    try:
        files = ports_mod.build(dk, pl, out, **sweep)
    except ports_mod.PortsError as exc:
        return _err(str(exc))
    there = [f for f in list(files) + [ports_mod.map_path(out)]
             if os.path.exists(f)]
    if there and not args.overwrite:
        return _err("%s exist%s - pass --overwrite to replace"
                    % (", ".join(there), "s" if len(there) == 1 else ""))
    write_fd_files(files, pl, src, out)
    print("wrote %s  (%d port(s), %d element(s) taken out, %d lane(s), "
          "%d unpaired)" % (out, len(pl.ports), len(pl.removed + pl.stimuli),
                            len(pl.pairs), len(pl.unpaired)))
    for path in list(files)[1:]:
        print("wrote %s  (copy of an include, with what is taken out "
              "commented out)" % path)
    print("wrote %s  (what each port is)" % ports_mod.map_path(out))
    print(ports_mod.ports_table(pl))
    if pl.dropped:
        print("dropped by hand: %s" % stages_mod._names(pl.dropped))
    note = ports_mod.left_alone_note(ports_mod.left_alone(dk, cands, pl))
    if note:
        print("note: " + note)
    if args.run:
        return run_fd(out, len(pl.ports), args.run_cmd, args.cpu, args.wait,
                      term)
    return 0


def write_fd_files(files, pl, src, out):
    import json
    for path, text in files.items():
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
    with open(ports_mod.map_path(out), "w", encoding="utf-8",
              newline="\n") as fh:
        json.dump(ports_mod.port_map(pl, src, out), fh, indent=1)
        fh.write("\n")


RUN_CMD = "primesim_sub -spice -cpu {cpu} -i {deck}"
POLL = 5            # seconds between looks for the .sNp


def run_fd(deck_path, nports, command, cpu, wait_min, term=None):
    """Run the frequency-domain deck, wait for its Touchstone file, and
    draw IL / RL / PSXT from it."""
    import shlex
    import subprocess
    import time
    snp = ports_mod.touchstone_path(deck_path, nports)
    argv = shlex.split(command.format(deck=os.path.basename(deck_path),
                                      deck_abs=deck_path, cpu=cpu,
                                      dir=os.path.dirname(deck_path)))
    started = time.time()
    print("running: %s  (in %s)" % (" ".join(argv),
                                    os.path.dirname(deck_path)))
    try:
        code = subprocess.call(argv, cwd=os.path.dirname(deck_path))
    except OSError as exc:
        return _err("cannot run %s: %s - set --run-cmd" % (argv[0], exc))
    if code:
        print("the run command exited with %d; still waiting for %s"
              % (code, snp))
    # a queue submit returns as soon as the job is accepted: wait for the
    # file itself, and for its size to settle (NFS shows it early)
    print("waiting for %s  (Ctrl-C to stop%s)"
          % (snp, ", up to %d min" % wait_min if wait_min else ""))
    last, steady = -1, 0
    try:
        while True:
            if os.path.isfile(snp) and os.path.getmtime(snp) >= started - 1:
                size = os.path.getsize(snp)
                steady = steady + 1 if size == last and size > 0 else 0
                last = size
                if steady >= 2:
                    break
            if wait_min and time.time() - started > wait_min * 60:
                return _err("no %s after %d min" % (snp, wait_min))
            time.sleep(POLL)
    except KeyboardInterrupt:
        print("\nstopped waiting; when it is there:  primesim-dm fdview %s"
              % snp)
        return 1
    return draw_fd(snp, None, None, None, term)


def _vtf_args(args):
    """``{ron, odt, cpad, cdie, ref}`` from the --ron ... options, or None
    when no --ron was given (no VTF)."""
    if getattr(args, "ron", None) is None:
        for k in ("odt", "cpad", "cdie"):
            if getattr(args, k, None) is not None:
                raise ports_mod.PortsError("--%s needs --ron: the VTF wants "
                                           "the drive as well" % k)
        return None
    num = lambda v: None if v is None or str(v).lower() in ("open", "none") \
        else ports_mod.spice_number(v)
    t = dict(ron=num(args.ron), odt=num(args.odt), cpad=num(args.cpad),
             cdie=num(args.cdie), ref=args.vtf_ref)
    if not t["ron"] or t["ron"] <= 0:
        raise ports_mod.PortsError("--ron must be above 0")
    return t


def _vtf_note(t):
    def fmt(v, unit):
        return "open" if not v else "%g%s" % (v, unit)
    head = {"vs": "V(OUT)/Vs", "2vs": "2 V(OUT)/Vs",
            "dc": "V(OUT)/Vs over its DC value"}[t["ref"]]
    return "%s - Ron %s, Cpad %s, ODT %s, Cdie %s" % (
        head, fmt(t["ron"], " ohm"), fmt(t["cpad"], " F"),
        fmt(t["odt"], " ohm"), fmt(t["cdie"], " F"))


def add_vtf_options(s):
    g = s.add_argument_group("VTF from the same S-parameters (needs --ron)")
    g.add_argument("--ron", metavar="OHM",
                   help="driver output resistance at every IN port")
    g.add_argument("--odt", metavar="OHM",
                   help="ODT at every OUT port, to ground (default open)")
    g.add_argument("--cpad", metavar="F",
                   help="driver pad capacitance (e.g. 0.5p; default none)")
    g.add_argument("--cdie", metavar="F",
                   help="receiver die capacitance (default none)")
    g.add_argument("--vtf-ref", choices=fdview_mod.VTF_REFS, default="vs",
                   help="vs: V(OUT)/Vs (default); 2vs: twice that, 0 dB for "
                        "a matched lossless line; dc: over its value at the "
                        "lowest frequency")


def draw_fd(snp, map_path, output, at, term=None):
    try:
        freqs, S, _z0 = fdview_mod.read_touchstone(snp)
    except (OSError, fdview_mod.TouchstoneError) as exc:
        return _err(str(exc))
    pmap, used = fdview_mod.load_map(snp, map_path)
    if pmap is None:
        return _err("no port map for %s - give --map <deck>.fd.ports.json "
                    "(ports writes it next to the deck)" % snp)
    if len(pmap["ports"]) != len(S[0]):
        return _err("%s has %d ports, the map %s has %d"
                    % (snp, len(S[0]), used, len(pmap["ports"])))
    rows, single = fdview_mod.metrics(freqs, S, pmap["ports"])
    vnote = ""
    if term and rows:
        try:
            fdview_mod.vtf(freqs, S, _z0, pmap["ports"], rows, term["ron"],
                           odt=term["odt"], cpad=term["cpad"],
                           cdie=term["cdie"], ref=term["ref"])
        except ZeroDivisionError:
            return _err("the closed network has no solution at some "
                        "frequency - check --ron / --odt")
        vnote = _vtf_note(term)
    out = output or os.path.splitext(snp)[0] + ".html"
    note = "%d lane(s), %d points, %s .. %s" % (
        len(rows), len(freqs), fdview_mod._fmt_hz(freqs[0]),
        fdview_mod._fmt_hz(freqs[-1]))
    with open(out, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(fdview_mod.render(freqs, rows, single,
                                   os.path.basename(snp), note, vnote))
    print("wrote %s  (%s)" % (out, note))
    if vnote:
        print("VTF: " + vnote)
    if rows:
        f = fdview_mod.spice_hz(at) if at else freqs[-1] / 2
        print(fdview_mod.summary(freqs, rows, f))
    if single:
        print("one end only, so no IL/PSXT: %s" % ", ".join(single))
    return 0


def cmd_fdview(args):
    try:
        term = _vtf_args(args)
    except ports_mod.PortsError as exc:
        return _err(str(exc))
    return draw_fd(os.path.abspath(args.snp), args.map, args.output, args.at,
                   term)


# ---------------------------------------------------------------- main
def build_parser():
    p = argparse.ArgumentParser(
        prog="primesim_dm",
        description="Check a PrimeSim deck that already exists: report its "
                    "connectivity (lint), draw it (graph), terminate the "
                    "nets nothing else touches (terminate).")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="command")

    s = sub.add_parser("lint", help="check an existing deck (.sp) for "
                                    "connectivity and structural errors")
    s.add_argument("deck", nargs="+", help="deck file(s) to check")
    s.add_argument("--no-includes", action="store_true",
                   help="do not follow .include/.lib")
    s.add_argument("--search-dir", action="append")
    s.add_argument("--keep-net", action="append",
                   help="regex of nets to exempt from the floating check")
    s.add_argument("--short-ohms", type=float, default=1e-6,
                   help="resistance at or below which two nets are reported "
                        "as one node (default 1e-6)")
    s.add_argument("-v", "--verbose", action="store_true",
                   help="also show info notes")
    s.add_argument("--opaque", action="append", metavar="REGEX",
                   help="read matching files for their .subckt interfaces "
                        "only, never their insides (default: %s)"
                        % ", ".join(deck_mod.DEFAULT_OPAQUE))
    s.add_argument("--no-default-opaque", action="store_true",
                   help="do not apply the built-in opaque patterns")
    s.add_argument("--skip", action="append", metavar="REGEX",
                   help="do not open matching files at all (PDK model "
                        "libraries and the like)")
    s.add_argument("--max-depth", type=int, metavar="N",
                   help="follow includes at most N levels deep")
    s.add_argument("--profile", choices=sorted(deck_mod.PROFILES),
                   default=deck_mod.DEFAULT_PROFILE, help='which element types to read. "dm" (the default) reads only what a link deck is built from - subckt calls (channel broadband model, SPF IO model, package), IBIS buffers, S-parameter channels, W lines, R/L/C and sources - and reports anything else instead of guessing at it. "full" also reads transistors, diodes and controlled sources')
    s.add_argument("--force-connectivity", action="store_true",
                   help="run the floating/isolated checks even when includes "
                        "are missing (results will be noisy)")
    s.add_argument("--si", action="store_true",
                   help="SI rule: every signal node must join exactly two "
                        "elements, one driver and one receiver. Anything "
                        "else is an error. Off by default - a power or "
                        "control node breaks it legitimately")
    s.add_argument("--si-expect", type=int, default=2, metavar="N",
                   help="how many elements an SI node should join "
                        "(default 2)")
    s.add_argument("--si-ignore-passives", action="store_true",
                   help="do not count R/C/L towards the SI rule, so a node "
                        "with a driver, a receiver and a termination still "
                        "counts as two")
    s.add_argument("--summary", action="store_true",
                   help="counts per finding kind only, no individual lines")
    s.add_argument("--limit", type=int, default=10,
                   help="max findings to list per kind (default 10)")
    s.add_argument("--all", action="store_true",
                   help="list every finding, no per-kind cap")
    s.add_argument("-o", "--output", metavar="FILE",
                   help="also save the full report (every finding, info "
                        "notes included) to a file")
    s.add_argument("--strict", action="store_true",
                   help="exit non-zero on warnings too")
    s.set_defaults(func=cmd_lint)

    s = sub.add_parser("terminate",
                       help="emit R/C termination lines for the nodes "
                            "nothing else connects to")
    s.add_argument("deck", nargs="+")
    s.add_argument("-o", "--output", metavar="FILE",
                   help="write the .inc here instead of stdout")
    s.add_argument("--type", choices=("rload", "cload", "rc"),
                   default="cload",
                   help="rload: a resistor, cload: a capacitor, rc: both "
                        "(default cload)")
    s.add_argument("--value", default="1T",
                   help="resistance for rload/rc (default 1T)")
    s.add_argument("--value2", default="0.001p",
                   help="capacitance for cload/rc (default 0.001p)")
    s.add_argument("--to", default="0",
                   help="net the termination returns to (default 0)")
    s.add_argument("--prefix", default="Rterm_",
                   help="element name prefix (default Rterm_)")
    s.add_argument("--sort", choices=("net", "instance"), default="instance",
                   help="instance (default): grouped under the instance each "
                        "node came from, in deck order then by port - the "
                        "order you review in. net: one list ordered by net "
                        "name, so a saved file diffs against the next run")
    s.add_argument("--gui", nargs="?", const="qt", choices=("qt", "html"),
                   help="pick the nodes to terminate by hand: open nodes "
                        "listed under their instances, C or R and a value "
                        "per pick. --gui opens a window (needs PyQt5/6 or "
                        "PySide2/6; -o sets where Save writes the .inc); "
                        "--gui html writes the same as a page (-o FILE.html)")
    s.add_argument("--nodes-only", action="store_true",
                   help="just list the nodes, generate no elements")
    s.add_argument("--exclude", action="append", metavar="REGEX",
                   help="leave nets matching this alone (repeatable)")
    s.add_argument("--keep-net", action="append", metavar="REGEX",
                   help="nets to exempt from the floating check (repeatable)")
    s.add_argument("--no-includes", action="store_true")
    s.add_argument("--search-dir", action="append")
    s.add_argument("--opaque", action="append", metavar="REGEX")
    s.add_argument("--no-default-opaque", action="store_true")
    s.add_argument("--skip", action="append", metavar="REGEX")
    s.add_argument("--max-depth", type=int, metavar="N")
    s.add_argument("--profile", choices=sorted(deck_mod.PROFILES),
                   default=deck_mod.DEFAULT_PROFILE,
                   help="which element types to read (see lint --help)")
    s.add_argument("--force", action="store_true",
                   help="proceed even though includes are missing")
    s.set_defaults(func=cmd_terminate)

    s = sub.add_parser("ports",
                       help="copy the deck for a frequency-domain run: put "
                            "a port on each picked IN / OUT node and take "
                            "out what is beyond it (driver, ODT R/C ...)")
    s.add_argument("deck", nargs="+")
    s.add_argument("-o", "--output", metavar="FILE",
                   help="where the copy goes (default <deck>.fd.sp next to "
                        "the deck)")
    s.add_argument("--in", dest="in_", action="append", metavar="REGEX",
                   help="IN nodes - the driver end (net name matched from "
                        "the start, repeatable)")
    s.add_argument("--out", action="append", metavar="REGEX",
                   help="OUT nodes - the receiver / ODT end (repeatable)")
    s.add_argument("--pair", action="append", metavar="IN=OUT",
                   help="pair two nets into a lane by hand, where the names "
                        "do not tell (repeatable)")
    s.add_argument("--from", dest="from_", metavar="PICK.json",
                   help="the IN / OUT nets and the instances to drop, as "
                        "the graph page's 'save pick.json' wrote them "
                        "(graph -o deck.html, edit layout, port IN / port "
                        "OUT / drop)")
    s.add_argument("--drop", action="append", metavar="NAME",
                   help="leave this instance out of the new deck whatever "
                        "it is (repeatable)")
    s.add_argument("--keep", action="append", metavar="REGEX",
                   help="never take out elements matching this, even "
                        "beyond a port")
    s.add_argument("--pick", action="append", metavar="REGEX",
                   help="or pick by instance: the nodes where these meet "
                        "the channel, IN if a source drives them")
    s.add_argument("--list", action="store_true",
                   help="list the nets a port can go on and stop")
    s.add_argument("--gui", action="store_true",
                   help="pick them in a window (needs PyQt5/6 or PySide2/6)")
    s.add_argument("--fstart", default=ports_mod.DEFAULTS["fstart"],
                   help="sweep start (default 20meg)")
    s.add_argument("--fstop", default=ports_mod.DEFAULTS["fstop"],
                   help="sweep stop (default 20g)")
    s.add_argument("--step", default=ports_mod.DEFAULTS["step"],
                   help="linear sweep step (default 20meg); 0 for a log "
                        "sweep of --points per decade")
    s.add_argument("--points", type=int, default=ports_mod.DEFAULTS["points"],
                   help="points per decade, with --step 0 (default 100)")
    s.add_argument("--z0", default=ports_mod.DEFAULTS["z0"],
                   help="port reference impedance (default 50)")
    s.add_argument("--overwrite", action="store_true",
                   help="replace the output if it is there")
    s.add_argument("--run", action="store_true",
                   help="run the deck, wait for its .sNp, and draw IL / RL "
                        "/ PSXT from it")
    s.add_argument("--run-cmd", default=RUN_CMD, metavar="CMD",
                   help="how to run it; {deck}, {deck_abs}, {cpu}, {dir} "
                        "are filled in (default: %s)" % RUN_CMD.replace(
                            "%", "%%"))
    s.add_argument("--cpu", type=int, default=4)
    s.add_argument("--wait", type=int, default=0, metavar="MIN",
                   help="give up waiting for the .sNp after MIN minutes "
                        "(default 0: wait until Ctrl-C)")
    s.add_argument("--rail", action="append", metavar="REGEX",
                   help="more supply net names that never get a port")
    add_vtf_options(s)
    s.add_argument("--no-includes", action="store_true")
    s.add_argument("--search-dir", action="append")
    s.add_argument("--opaque", action="append", metavar="REGEX")
    s.add_argument("--no-default-opaque", action="store_true")
    s.add_argument("--skip", action="append", metavar="REGEX")
    s.add_argument("--max-depth", type=int, metavar="N")
    s.add_argument("--profile", choices=sorted(deck_mod.PROFILES),
                   default=deck_mod.DEFAULT_PROFILE,
                   help="which element types to read (see lint --help)")
    s.set_defaults(func=cmd_ports)

    s = sub.add_parser("fdview",
                       help="IL / RL / PSXT per lane from the .sNp a ports "
                            "deck wrote, as one offline HTML page")
    s.add_argument("snp")
    s.add_argument("--map", metavar="FILE",
                   help="the port map (default: <deck>.fd.ports.json the "
                        "ports command wrote beside it)")
    s.add_argument("-o", "--output", metavar="FILE.html",
                   help="default: next to the .sNp")
    s.add_argument("--at", metavar="FREQ",
                   help="print the table at this frequency (e.g. 8g); "
                        "default the middle of the sweep")
    add_vtf_options(s)
    s.set_defaults(func=cmd_fdview)

    s = sub.add_parser("graph",
                       help="draw the connectivity that lint reads as an "
                            "SVG picture")
    s.add_argument("deck", nargs="+")
    s.add_argument("-o", "--output", metavar="FILE",
                   help="write here instead of stdout (.svg or .dot)")
    s.add_argument("--format", choices=("svg", "html", "dot"),
                   help="svg: a picture to embed in a report. html: the same "
                        "picture in a viewer that zooms, pans and searches - "
                        "what a big deck needs. dot: graphviz source. "
                        "Default: taken from the -o extension, else svg")
    s.add_argument("--rail", action="append", metavar="REGEX",
                   help="also treat matching nets as a supply rail: drawn as "
                        "a stub on each box, not as a wire (repeatable)")
    s.add_argument("--no-rails", action="store_true",
                   help="draw supplies as ordinary nets (expect a hairball)")
    s.add_argument("--no-bus-groups", action="store_true",
                   help="draw dq0..dq7 as eight nets rather than one bus")
    s.add_argument("--hide", action="append", metavar="REGEX",
                   help="leave instances matching this out of the picture - "
                        "matched on the instance name or the subckt it "
                        "calls (repeatable). Connectivity is still worked "
                        "out over the whole deck")
    s.add_argument("--only", action="append", metavar="REGEX",
                   help="draw only instances matching this (repeatable)")
    s.add_argument("--hide-net", action="append", metavar="REGEX",
                   help="leave nets matching this out of the picture - "
                        "matched on the drawn label or any net behind it "
                        "(repeatable)")
    s.add_argument("--layout", metavar="FILE",
                   help="column arrangement to draw with, as saved from the "
                        "html viewer. Missing file: the automatic layout is "
                        "drawn instead")
    s.add_argument("--save-layout", metavar="FILE",
                   help="write the arrangement being drawn to a layout file, "
                        "as a starting point to edit")
    s.add_argument("--analyze", action="store_true",
                   help="draw nothing: print the stages (the big blocks in "
                        "order from the driver end), the groups and the lane "
                        "shapes the deck is made of")
    s.add_argument("--stages", action="store_true",
                   help=argparse.SUPPRESS)      # the default now; kept so
    #                                             old command lines still run
    s.add_argument("--old-layout", action="store_true",
                   help="lay the columns out the old way (layered from the "
                        "busiest element) instead of by stage from the "
                        "driver end. By stage, --hub, --not-hub and --tx "
                        "steer it, and --layout FILE wins over both")
    s.add_argument("--hub", action="append", metavar="REGEX",
                   help="--analyze: count matching instances as big blocks "
                        "(instance or subckt name, repeatable)")
    s.add_argument("--not-hub", action="append", metavar="REGEX",
                   help="--analyze: never count matching instances as big "
                        "blocks (repeatable)")
    s.add_argument("--explain", action="append", metavar="REGEX",
                   help="--analyze: instead of the stages, list each port "
                        "of the matching instances - its net, whether that "
                        "net counts as signal and why not, and what else is "
                        "on it (repeatable)")
    s.add_argument("--tx", action="append", metavar="REGEX",
                   help="--analyze: the driver end - a block, or a driver "
                        "hanging off one (repeatable)")
    s.add_argument("--max-elements", type=int,
                   default=graph_mod.DEFAULT_MAX_ELEMENTS, metavar="N",
                   help="draw at most N elements, the best-connected first, "
                        "sources kept ahead of the rest. 0 (the default) "
                        "draws every one of them")
    s.add_argument("--no-includes", action="store_true")
    s.add_argument("--search-dir", action="append")
    s.add_argument("--opaque", action="append", metavar="REGEX")
    s.add_argument("--no-default-opaque", action="store_true")
    s.add_argument("--skip", action="append", metavar="REGEX")
    s.add_argument("--max-depth", type=int, metavar="N")
    s.add_argument("--profile", choices=sorted(deck_mod.PROFILES),
                   default=deck_mod.DEFAULT_PROFILE,
                   help="which element types to read (see lint --help)")
    s.set_defaults(func=cmd_graph)

    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    return args.func(args)
