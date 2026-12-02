"""Structural checks over a parsed deck.

Everything here works with no configuration at all, so it can be pointed at
a deck that already exists.  Nothing in this module knows what a DQ is -
that is the semantic layer's job.  These are the mistakes that are wrong
regardless of what the deck is meant to represent.
"""

import hashlib
import os
import re

from . import deck as deck_mod
from .references import REFERENCE_OPTION_FILES, REFERENCE_PATTERN_FILES

# two-terminal passives, for --si-ignore-passives
PASSIVE_KINDS = ("R", "C", "L")

# ``channel.s4p`` -> 4 ports.  The extension is the only machine-readable
# statement of a Touchstone file's port count that does not need the file to
# be open, and it is the one thing about these files that is standardised.
_SNP = re.compile(r"\.s(\d+)p$", re.I)

SEV_ERROR = "error"
SEV_WARN = "warn"
SEV_INFO = "info"

_ORDER = {SEV_ERROR: 0, SEV_WARN: 1, SEV_INFO: 2}

_SUFFIX = [
    ("meg", 1e6), ("mil", 25.4e-6),
    ("t", 1e12), ("g", 1e9), ("k", 1e3), ("x", 1e6),
    ("m", 1e-3), ("u", 1e-6), ("n", 1e-9), ("p", 1e-12),
    ("f", 1e-15), ("a", 1e-18),
]
_NUM = re.compile(r"^([+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?)\s*([a-zA-Z]*)$")


def parse_value(token):
    """SPICE number with an engineering suffix -> float, or None."""
    if token is None:
        return None
    token = token.strip().strip("'\"")
    m = _NUM.match(token)
    if not m:
        return None
    base = float(m.group(1))
    suffix = m.group(2).lower()
    if not suffix:
        return base
    for name, mult in _SUFFIX:          # 'meg' before 'm'
        if suffix.startswith(name):
            return base * mult
    return base                          # unknown trailing unit e.g. "10ohm"


def content_key(path):
    """A digest of a file's content, or None if it cannot be read.

    Line endings and trailing spaces are normalised away first.  The same
    file checked out on Windows and on the farm differs in both, and calling
    those two different files would make this check fire on the very setup
    it is meant to bless.
    """
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except (OSError, IOError):
        return None
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n").replace(
        "\r", "\n")
    lines = [ln.rstrip() for ln in text.split("\n")]
    while lines and not lines[-1]:
        lines.pop()
    return hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()


def deck_file_paths(deck):
    """Every file the deck pulled in, skipped and opaque ones included.

    A reference file is often exactly the sort of thing --skip is pointed
    at, and "you skipped it" is no reason to report it missing.
    """
    out, seen = [], set()
    for path in (list(deck.files) + list(deck.skipped_files)
                 + list(deck.opaque_files)):
        # deck.files records the .lib section alongside the path
        path = path.split(" [.lib ", 1)[0]
        if path not in seen:
            seen.add(path)
            out.append(path)
    return out


def on_net(users, ignore_kinds=()):
    """The distinct elements sitting on a net, in the order they appear.

    Distinct *elements*, not ports: an instance that passes the same net to
    two of its pins is one thing touching it, not two.
    """
    out, seen = [], set()
    for el, _idx in users:
        if id(el) in seen or el.kind in ignore_kinds:
            continue
        seen.add(id(el))
        out.append(el)
    return out


def touching(users):
    """How many distinct elements sit on a net.

    Not how many ports do.  An instance that passes the same net to two of
    its pins shows up twice in ``net_users``, and counting those as two
    connections calls a node wired when only one thing in the whole deck
    reaches it - which is exactly the node a DM check exists to find.
    """
    return len({id(el) for el, _idx in users})


def ports_of(users, el):
    """The port indices at which one element touches a net."""
    return [idx for other, idx in users if other is el]


class Finding(object):
    def __init__(self, severity, code, message, where=""):
        self.severity = severity
        self.code = code
        self.message = message
        self.where = where

    def __repr__(self):
        return "<%s %s %s>" % (self.severity, self.code, self.message)

    def line(self):
        loc = ("  [%s]" % self.where) if self.where else ""
        return "%-5s %-18s %s%s" % (self.severity.upper(), self.code,
                                    self.message, loc)


GROUND_NAMES = ("0", "gnd", "gnd!", "vss", "0.0")


class Checker(object):
    def __init__(self, deck, short_ohms=1e-6, ground_names=None,
                 keep_nets=(), force_connectivity=False,
                 si=False, si_expect=2, si_ignore_passives=False,
                 full_paths=False):
        self.deck = deck
        self.full_paths = full_paths
        self.si = si
        self.si_expect = si_expect
        self.si_ignore = PASSIVE_KINDS if si_ignore_passives else ()
        self.force_connectivity = force_connectivity
        self.short_ohms = short_ohms
        self.ground = set(n.lower() for n in (ground_names or ("0", "gnd")))
        self.keep = [re.compile(p) for p in keep_nets]
        self.findings = []
        self.merged = []       # (net_a, net_b, why, where) - electrically one

    def add(self, sev, code, msg, where=""):
        self.findings.append(Finding(sev, code, msg, where))

    def at(self, thing):
        """Where an element or model is, as findings should name it."""
        return thing.where(full=self.full_paths)

    def loc(self, path, line):
        """``file:line`` for a bare path and line, named the same way."""
        name = os.path.abspath(path) if self.full_paths else \
            os.path.basename(path)
        return "%s:%d" % (name, line)

    # -- individual checks ----------------------------------------------
    @property
    def netlist_incomplete(self):
        """True when part of the netlist was never read."""
        return bool(self.deck.missing_includes)

    def check_includes(self):
        for miss in self.deck.missing_includes:
            self.add(SEV_ERROR, "missing-include",
                     "cannot find included file: %s" % miss)
        if self.netlist_incomplete:
            self.add(SEV_ERROR, "missing-include",
                     "%d include(s) could not be read, so part of the netlist "
                     "is missing. Directories tried: %s. Add --search-dir for "
                     "the rest."
                     % (len(self.deck.missing_includes),
                        ", ".join(self.deck.searched_dirs[:4])
                        or "(none)"))

    def check_filters(self):
        for flag, pattern in self.deck.unused_filters:
            self.add(SEV_WARN, "filter-unused",
                     "%s %r matched no file. A path with regex characters "
                     "(+ ( ) [ ]) only matches literally if it exists on "
                     "disk - check the spelling." % (flag, pattern))

    def check_unparsed(self):
        if not self.deck.unparsed:
            return
        self.add(SEV_WARN, "unparsed-line",
                 "%d line(s) could not be split into nodes; connectivity "
                 "below does not account for them"
                 % len(self.deck.unparsed))
        for path, line, text, reason in self.deck.unparsed[:20]:
            self.add(SEV_INFO, "unparsed-line", "%s (%s)"
                     % (text[:90], reason),
                     self.loc(path, line))

    def check_reference_files(self):
        """Is the deck using the pattern and option files it should be?"""
        groups = (
            ("pattern", REFERENCE_PATTERN_FILES, "improper-pattern"),
            ("option", REFERENCE_OPTION_FILES, "improper-option"),
        )
        groups = [(kind, [str(r).strip() for r in refs if str(r).strip()],
                   code) for kind, refs, code in groups]
        if not any(refs for _kind, refs, _code in groups):
            return                      # nothing configured, nothing to say

        here = {}
        for path in deck_file_paths(self.deck):
            key = content_key(path)
            if key and key not in here:
                here[key] = path

        for kind, refs, code in groups:
            for ref in refs:
                key = content_key(ref)
                if key is None:
                    # silently passing because the reference is unreadable
                    # would be the one outcome worse than a false alarm
                    self.add(SEV_WARN, code,
                             "the reference %s file %s cannot be read, so "
                             "this deck was not checked against it"
                             % (kind, ref))
                elif key in here:
                    self.add(SEV_INFO, "reference-file",
                             "%s file %s is in this deck as %s"
                             % (kind, os.path.basename(ref), here[key]))
                else:
                    self.add(SEV_WARN, code,
                             "no file this deck reads has the same content as "
                             "the reference %s file %s" % (kind, ref))

    def check_profile(self):
        """Element types the active profile did not read."""
        if not self.deck.off_profile:
            return
        kinds = sorted(set(k for _p, _l, _t, k in self.deck.off_profile))
        named = ", ".join("%s (%s)" % (k, deck_mod.FULL_PROFILE[k][0])
                          if k in deck_mod.FULL_PROFILE else k
                          for k in kinds)
        self.add(SEV_WARN, "off-profile-element",
                 "%d line(s) are element types the %r profile does not read, "
                 "so their nodes are missing from the connectivity below: %s. "
                 "Pass --profile full to read them."
                 % (len(self.deck.off_profile), self.deck.profile, named))
        for path, line, text, _kind in self.deck.off_profile[:20]:
            self.add(SEV_INFO, "off-profile-element", text[:90],
                     self.loc(path, line))

    def sparam_file(self, el):
        """``(raw path, where it was named)`` for an S element, or (None, '').

        The file is on the element line only when the channel was written
        that way; the common form puts it on a ``.model`` the element points
        at with ``mname=``.
        """
        raw = el.model_file()
        if raw:
            return raw, self.at(el)
        name = el.model_name()
        if not name:
            return None, ""
        model = self.deck.s_models.get(name.lower())
        if model is None:
            return None, ""
        return model.file(), self.at(model)

    def check_model_files(self):
        """The .ibs and Touchstone files the deck names, on disk.

        An .include that cannot be found is already an error; these files are
        named on an element line instead, so nothing else would notice them
        missing - and a channel whose S-parameters never loaded simulates as
        an open, not as an error.
        """
        for el in self.deck.elements:
            if el.kind == "S":
                raw, where = self.sparam_file(el)
                what = "S-parameter file"
            else:
                raw, where = el.model_file(), self.at(el)
                what = "IBIS file" if el.kind == "B" else "model file"
            if not raw:
                continue
            if deck_mod.find_file(self.deck, raw, el.path) is None:
                self.add(SEV_ERROR, "missing-model-file",
                         "%s names %s %s, which is not on any of the "
                         "directories searched. Add --search-dir, or fix the "
                         "path." % (el.name, what, raw), where or self.at(el))

    def check_sparam_ports(self):
        """An S element's node count against its Touchstone port count.

        A ``.s4p`` wired to six nodes is not caught by anything else: the
        simulator takes the nodes it was given and the file it was given, and
        a mismatch shows up as a channel that behaves nothing like the one
        that was measured.
        """
        for el in self.deck.elements:
            if el.kind != "S":
                continue
            raw, where = self.sparam_file(el)
            if not raw:
                continue
            m = _SNP.search(raw)
            if not m:
                continue                   # no port count to compare against
            ports = int(m.group(1))
            got = len(el.nodes)
            if got in (ports, ports + 1):
                continue                   # the reference node is optional
            self.add(SEV_ERROR, "sparam-ports",
                     "%s has %d node(s) but %s is a %d-port file; it takes "
                     "%d node(s), or %d with a reference node"
                     % (el.name, got, os.path.basename(raw), ports,
                        ports, ports + 1), where or self.at(el))

    def check_ibis(self):
        """An IBIS buffer that does not say which buffer it is."""
        for el in self.deck.elements:
            if el.kind != "B":
                continue
            missing = []
            if not el.param("file", "ibis_file"):
                missing.append("file=")
            if not el.param("model", "ibis_model"):
                missing.append("model=")
            if not el.param("buffer"):
                missing.append("buffer=")
            if missing:
                self.add(SEV_WARN, "ibis-incomplete",
                         "%s is an IBIS buffer with no %s, so which buffer it "
                         "is cannot be told from the deck"
                         % (el.name, " and no ".join(missing)), self.at(el))

    def check_si_nodes(self):
        """An SI node joins exactly two things - one driver, one receiver.

        Off by default.  It is a rule about a particular kind of deck, not
        about SPICE: a power net or a control node legitimately has one
        element on it or a dozen, and turning this on for those would bury
        the decks it is meant to police.

        Rails, globals and --keep-net are left out for the same reason the
        floating check leaves them out - they are not signal path.
        """
        if not self.si:
            return
        for net, users in sorted(self.deck.net_users.items()):
            if net in self.ground or net in self.deck.globals:
                continue
            if any(rx.search(net) for rx in self.keep):
                continue
            els = on_net(users, self.si_ignore)
            if not els or len(els) == self.si_expect:
                continue
            names = ", ".join(el.name for el in els[:6])
            if len(els) > 6:
                names += ", ..."
            self.add(SEV_ERROR, "si-node-fanout",
                     "net %s joins %d element(s) (%s); an SI node should "
                     "join exactly %d"
                     % (net, len(els), names, self.si_expect),
                     self.at(els[0]))

    def check_duplicate_names(self):
        seen = {}
        for el in self.deck.elements:
            key = el.name.lower()
            if key in seen:
                self.add(SEV_ERROR, "duplicate-name",
                         "element %s is defined twice (first at %s)"
                         % (el.name, self.at(seen[key])), self.at(el))
            else:
                seen[key] = el

    def check_instances(self):
        for el in self.deck.elements:
            if el.kind != "X":
                continue
            name = el.subckt
            if not name:
                self.add(SEV_ERROR, "no-subckt",
                         "%s has no subckt name" % el.name, self.at(el))
                continue
            sub = self.deck.subckts.get(name.lower())
            if sub is None:
                self.add(SEV_ERROR, "undefined-subckt",
                         "%s calls subckt %r, which is not defined in any "
                         "file read" % (el.name, name), self.at(el))
                continue
            if len(el.nodes) != len(sub.ports):
                self.add(SEV_ERROR, "port-count",
                         "%s passes %d node(s) to subckt %s, which declares "
                         "%d port(s)"
                         % (el.name, len(el.nodes), sub.name, len(sub.ports)),
                         self.at(el))

    def check_merged_nets(self):
        """Find pairs of named nets that are electrically the same node."""
        for a, b, where in self.deck.connects:
            self.merged.append((a, b, ".connect", where))
        for el in self.deck.elements:
            if el.kind != "R" or len(el.nodes) != 2:
                continue
            val = parse_value(el.tail[0]) if el.tail else None
            if val is None or val > self.short_ohms:
                continue
            self.merged.append((el.nodes[0], el.nodes[1],
                                "%s = %s ohm" % (el.name,
                                                 el.tail[0] if el.tail else "?"),
                                self.at(el)))
        for a, b, why, where in self.merged:
            if a in self.ground or b in self.ground:
                continue
            self.add(SEV_INFO, "merged-net",
                     "%s and %s are one node (%s)" % (a, b, why), where)

    def floating_nets(self):
        """``[(net, element, port_index)]`` for every one-sided net."""
        out = []
        for net, users in sorted(self.deck.net_users.items()):
            if net in self.ground or net in self.deck.globals:
                continue
            if any(rx.search(net) for rx in self.keep):
                continue
            if touching(users) >= 2:
                continue
            el, idx = users[0]
            out.append((net, el, idx))
        return out

    def check_floating(self):
        for net, el, idx in self.floating_nets():
            ports = ports_of(self.deck.net_users.get(net, []), el)
            if len(ports) > 1:
                # the confusing one: two pins of one instance on the same
                # net looks like a connection in the file and is not one
                where = ("%s and nothing else, at ports %s"
                         % (el.name, ", ".join(str(p) for p in ports)))
            else:
                where = "%s (port %d)" % (el.name, idx)
            self.add(SEV_WARN, "floating-net",
                     "net %s is touched only by %s" % (net, where),
                     self.at(el))

    def check_unconnected_instances(self):
        """An X instance every one of whose nodes is otherwise unused."""
        for el in self.deck.elements:
            if el.kind != "X" or not el.nodes:
                continue
            lonely = [n for n in el.nodes
                      if touching(self.deck.net_users.get(n, [])) < 2
                      and n not in self.ground and n not in self.deck.globals]
            if len(lonely) == len(el.nodes):
                self.add(SEV_ERROR, "isolated-instance",
                         "%s is connected to nothing else in the deck"
                         % el.name, self.at(el))

    def run(self):
        self.check_includes()
        self.check_filters()
        self.check_unparsed()
        self.check_profile()
        self.check_model_files()
        self.check_sparam_ports()
        self.check_ibis()
        self.check_reference_files()
        self.check_si_nodes()
        self.check_duplicate_names()
        self.check_instances()
        self.check_merged_nets()
        if self.netlist_incomplete and not self.force_connectivity:
            # Every element inside an unread file is missing from the graph,
            # so its nets look one-sided. Reporting hundreds of those as
            # findings would bury the one problem that caused them.
            n_float = sum(1 for net, users in self.deck.net_users.items()
                          if touching(users) < 2 and net not in self.ground
                          and net not in self.deck.globals)
            self.add(SEV_WARN, "checks-skipped",
                     "connectivity checks (floating-net, isolated-instance) "
                     "skipped: the netlist is incomplete, and roughly %d net(s) "
                     "look one-sided purely because of that. Fix the includes "
                     "first, or pass --force-connectivity." % n_float)
        else:
            self.check_unconnected_instances()
            self.check_floating()
        self.findings.sort(key=lambda f: (_ORDER[f.severity], f.code))
        return self.findings

    def counts(self):
        out = {SEV_ERROR: 0, SEV_WARN: 0, SEV_INFO: 0}
        for f in self.findings:
            out[f.severity] += 1
        return out


def summarize(findings):
    """code -> (severity, count), most severe and most numerous first."""
    tally = {}
    for f in findings:
        key = (f.severity, f.code)
        tally[key] = tally.get(key, 0) + 1
    rows = [(sev, code, n) for (sev, code), n in tally.items()]
    rows.sort(key=lambda r: (_ORDER[r[0]], -r[2], r[1]))
    return rows


TERM_TYPES = ("rload", "cload", "rc", "none")


def render_terminations(deck, floating, kind="cload", value="1T",
                        value2="0.001p", to="0", prefix="Rterm_", source=None,
                        sort="instance"):
    """A .inc of termination elements for the nets nothing else touches.

    Deliberately a separate file rather than an edit to the deck: a net with
    one connection is as likely to be a wire someone forgot as a pin nobody
    uses, and the two look identical from here.  Each line carries the
    instance and port it came from so the difference can be judged.

    The default is a 0.001pF capacitor on each node, under the instance it
    came from, in deck order and then by port: that is how the judging
    actually goes, one block at a time, against that block's pin list.
    ``sort="net"`` orders by net name instead, for a file that should diff
    cleanly against the next run.
    """
    import datetime

    taken = set(e.name.lower() for e in deck.elements)
    out = []
    out.append("*" + "=" * 74)
    out.append("* termination for %d node(s) nothing else connects to"
               % len(floating))
    if source:
        out.append("* source: %s" % source)
    out.append("* generated by primesim-dm at %s"
               % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    out.append("*")
    out.append("* REVIEW BEFORE USING. A one-sided net is just as often a")
    out.append("* connection someone forgot as a pin nobody uses; the port")
    out.append("* each line came from is noted so you can tell them apart.")
    out.append("*" + "=" * 74)
    if not floating:
        out.append("* nothing to terminate")
        return "\n".join(out) + "\n"

    if sort == "instance":
        where = {id(el): i for i, el in enumerate(deck.elements)}
        floating = sorted(floating,
                          key=lambda f: (where.get(id(f[1]), 0), f[2], f[0]))

    n = 0
    group = None
    for net, el, idx in floating:
        # grouped on identity, not on the name: a deck with the same name
        # twice is an error the checker reports, and until it is fixed the
        # two want their own headings rather than one merged count
        if sort == "instance" and id(el) != group:
            group = id(el)
            mine = sum(1 for f in floating if id(f[1]) == group)
            head = "*--- %s  (%d node(s)) " % (el.name, mine)
            out.append("*")
            out.append(head + "-" * max(4, 75 - len(head)))
        note = "$ %s port %d (%s)" % (el.name, idx, el.where())
        if kind == "none":
            out.append("* %-28s %s" % (net, note))
            continue
        for letter, val in (("R", value), ("C", value2)):
            if kind == "rload" and letter != "R":
                continue
            if kind == "cload" and letter != "C":
                continue
            n += 1
            name = "%s%d" % (prefix if letter == "R" else prefix.replace(
                "R", "C", 1), n)
            while name.lower() in taken:
                n += 1
                name = "%s%d" % (prefix if letter == "R" else prefix.replace(
                    "R", "C", 1), n)
            taken.add(name.lower())
            out.append("%-14s %-28s %-8s %-8s %s"
                       % (name, net, to, val, note))
    return "\n".join(out) + "\n"


def render(deck, findings, counts, verbose=False, limit=10, summary_only=False):
    out = []
    out.append("primesim-dm deck check")
    out.append("=" * 66)
    out.append("files    : %d" % len(deck.files))
    for f in deck.files:
        out.append("           %s" % f)
    out.append("elements : %d at the top level" % len(deck.elements))
    out.append("nets     : %d" % len(deck.net_users))
    out.append("subckts  : %d definition(s) available (insides not read)"
               % len(deck.subckts))
    out.append("profile  : %s - reads %s"
               % (deck.profile, " ".join(deck_mod.profile_letters(
                   deck.profile))))
    if deck.off_profile:
        out.append("off prof : %d line(s) of other element types, not read"
                   % len(deck.off_profile))
    if deck.opaque_files:
        out.append("opaque   : %d file(s) read for interfaces only "
                   "(insides not checked)" % len(deck.opaque_files))
    if deck.skipped_files:
        out.append("skipped  : %d file(s) not opened; subckts defined there "
                   "will read as undefined" % len(deck.skipped_files))
    if deck.depth_limited:
        out.append("depth cap: %d file(s) hit --max-depth; their includes "
                   "were not followed" % len(deck.depth_limited))
    if deck.unparsed:
        out.append("unparsed : %d line(s)  <- checks below do not cover these"
                   % len(deck.unparsed))
    out.append("")

    shown = findings if verbose else [f for f in findings
                                      if f.severity != SEV_INFO]

    rows = summarize(shown)
    if rows:
        out.append("by kind:")
        for sev, code, n in rows:
            out.append("  %-5s %-20s %5d" % (sev.upper(), code, n))
        out.append("")

    if summary_only:
        pass
    elif not shown:
        out.append("no problems found"
                   + ("" if verbose else " (re-run with -v for info notes)"))
    else:
        # cap each kind: one wrong assumption can produce hundreds of
        # identical findings, and that buries the ones that differ
        seen = {}
        hidden = {}
        for f in shown:
            seen[f.code] = seen.get(f.code, 0) + 1
            if limit and seen[f.code] > limit:
                hidden[f.code] = hidden.get(f.code, 0) + 1
                continue
            out.append(f.line())
        for code in sorted(hidden):
            out.append("      ... and %d more %s (use --all to list every one)"
                       % (hidden[code], code))
    out.append("")
    out.append("%d error(s), %d warning(s), %d note(s)"
               % (counts[SEV_ERROR], counts[SEV_WARN], counts[SEV_INFO]))
    return "\n".join(out) + "\n"
