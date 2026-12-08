#!/usr/bin/env python3
"""Turn a port list written as running text into S-parameter port comments.

Give it the ports however they were written down - a comma list, one per
line, numbered or not, with Korean or English words around them - and it
prints the header comments a Touchstone file (or a SPICE wrapper around one)
carries for its port names::

    $ echo "DQ0_SoC, DQ0_DRAM, DQ1_SoC, DQ1_DRAM, VDDQ" | python sparam_port_comment.py
    ! Port[1] = DQ0_SoC
    ! Port[2] = DQ0_DRAM
    ! Port[3] = DQ1_SoC
    ! Port[4] = DQ1_DRAM
    ! Port[5] = VDDQ

Two kinds of input are told apart on their own:

* **numbered** - any piece that starts with a port number (``1: DQ0``,
  ``port 3 = VDDQ``, ``P2 DQ1``, ``Port[4] = X``, ``*node 5 X``,
  ``1번 포트는 DQ0``) gives that port that name.  When there are numbered
  pieces, everything else is ignored, so a whole pasted header works.
* **a plain list** - otherwise every name is a port, numbered in order.
  ``DQ0~DQ7``, ``DQ0~7``, ``DQ[0:7]`` and ``DQ<7:0>`` expand to one port per
  bit; Korean words and fillers such as "and" / "ports" are dropped.

Styles: ``touchstone`` (``! Port[1] = name``, the default) and ``node``
(``*node 1 name``, the table above a ``.subckt`` of bare-numbered ports).
Python 3.8+, standard library only.
"""

import argparse
import io
import re
import sys

STYLES = ("touchstone", "node")

# separators between port entries; whitespace is handled per mode
_SEP = re.compile("[,;|\n\r\u3001\uff0c\uff1b]+")   # also 、，；

# a sentence end ("...이다. 3번", "VSS. Then"), not the "1." of a numbered list
_SENTENCE_END = re.compile(r"(?<=\D)\.(?=\s|$)")

# where a second numbered entry starts on the same line: "(1) A (2) B",
# "1: A 2: B", "Port[1] = A Port[2] = B", "1번 A 2번 B"
_NEXT_NUMBERED = re.compile(
    r"\s+(?=(?:port|node|포트|p)?\s*[\[#(]?\s*\d+\s*[\])]?\s*(?:번|은|는|->|=>|[:=)]))",
    re.IGNORECASE)

# one numbered entry: "1: DQ0", "port 3 = VDDQ", "P2 DQ1", "! Port[4] = X",
# "*node 5 X", "1) X", "1. X", "1 -> X", "포트1은 X", "1번 포트는 X", "1 is X"
_NUMBERED = re.compile(
    r"""^\s*
    (?:[!*]\s*)?                          # pasted comment marker
    (?:(?:node|port|포트|p)\s*)?
    [\[#(]?\s*(?P<idx>\d+)(?!\d)\s*[\])]?
    (?:                                     # something must part number and name
        (?:\s*(?:번|포트|은|는|->|=>|[:=)]|\.(?!\d)|is(?=\s)))+\s*
      | \s+
    )
    (?P<name>\S.*?)\s*$""",
    re.IGNORECASE | re.VERBOSE)

# a Touchstone option line, v2 keyword or pasted data line: never a port
_SKIP_LINE = re.compile(r"^\s*(?:#\s*[A-Za-z]|\[[A-Za-z]|[-+]?\d[\d.eE+\-]*(?:\s+[-+]?[\d.][\d.eE+\-]*)+\s*$)")

_NON_ASCII = re.compile(r"[^\x00-\x7f]")
_EDGE_NON_ASCII = re.compile(r"^[^\x00-\x7f]+|[^\x00-\x7f]+$")
_EDGE_PUNCT = "'\"`.,:;!?"
_BUS = re.compile(r"^(?P<pre>.*?)[\[<](?P<a>\d+):(?P<b>\d+)[\]>](?P<post>.*)$")
_RUNS = re.compile(r"\d+|\D+")
_QUANTITY = re.compile(r"^\d+\.\d+[A-Za-z]*$")       # 1.8V, 0.5mm: not a port

# words of a sentence around a plain list that are never a port name (short
# words such as "a", "in", "to" stay: A, IN and OUT are real port names)
_FILLERS = set("""
    and or the is are port ports pin pins net nets node nodes order then
    of from with follows following total each
    -> => - = : ~ &
""".split())
_COUNT_WORDS = {"port", "ports", "pin", "pins", "net", "nets", "node", "nodes"}
_INDEX_WORD = re.compile(r"^(?:port|node|p)?\d+$", re.IGNORECASE)

#: the most ports one range may expand to
MAX_RANGE = 100000


class PortTextError(ValueError):
    """The text cannot be turned into a port list; the message says why."""


# --------------------------------------------------------------------------
# reading the text
# --------------------------------------------------------------------------

def parse_ports(text):
    """Read port names out of free text.

    Returns ``(ports, notes)``: ``ports`` is a list of ``(index, name)``
    sorted by index, ``notes`` a list of things worth telling the user
    (dropped words, gaps, repeated names).  Raises :class:`PortTextError`
    when two different names claim the same port number or a range is
    malformed.
    """
    pieces = []
    for line in text.splitlines():
        if _SKIP_LINE.match(line):
            continue
        line = re.sub(r"\s*~\s*", "~", line)
        line = re.sub(r"([\[<])\s*(\d+)\s*:\s*(\d+)\s*([\]>])", r"\1\2:\3\4", line)
        line = re.sub(r"(\w)\s+([\[<]\d+:\d+[\]>])", r"\1\2", line)
        for part in _SEP.split(_SENTENCE_END.sub(",", line)):
            pieces.extend(p.strip() for p in _NEXT_NUMBERED.split(part))
    pieces = [p for p in pieces if p]

    numbered = []
    others = []
    for piece in pieces:
        m = _NUMBERED.match(piece)
        if m and not _not_a_name(m.group("name")):
            numbered.append((int(m.group("idx")), m.group("name"), piece))
        else:
            others.append(piece)

    notes = []
    if numbered:
        ports = _numbered_ports(numbered, notes)
        if others:
            notes.append("ignored (no port number): %s"
                         % ", ".join(repr(o) for o in others))
    else:
        ports = _listed_ports(others, notes)

    _check_names(ports, notes)
    return ports, notes


def _not_a_name(rest):
    """True when what follows a number is no port name: "8 ports: ..." (a
    count) or "P1 P2 P3" / "port1 port2" (a list of plain names)."""
    words = [_strip_word(w) for w in rest.split()]
    words = [w for w in words if re.search(r"\w", w)]
    if not words:
        return False                  # left to clean_name to report
    return words[0].lower() in _COUNT_WORDS or bool(_INDEX_WORD.match(words[0]))


def _numbered_ports(entries, notes):
    by_index = {}
    for idx, raw, piece in entries:
        name = clean_name(raw)
        if not name:
            notes.append("ignored (no usable name): %r" % piece)
            continue
        if idx < 1:
            raise PortTextError("port numbers start at 1: %r" % piece)
        if idx in by_index and by_index[idx] != name:
            raise PortTextError("port %d is named twice: %r and %r"
                                % (idx, by_index[idx], name))
        by_index[idx] = name
    ports = sorted(by_index.items())
    if ports:
        missing = [i for i in range(1, ports[-1][0] + 1) if i not in by_index]
        if missing:
            notes.append("no name for port %s" % _ranges(missing))
    return ports


def _listed_ports(pieces, notes):
    names = []
    dropped = []
    for piece in pieces:
        piece = re.sub(r"\([^)]*\)", " ", piece)       # remarks in parentheses
        for word in piece.split():
            token = _strip_word(word)
            if not token or token.lower() in _FILLERS or _QUANTITY.match(token):
                dropped.append(word)
                continue
            found = [n for n in expand(token) if not n.isdigit()]
            if not found:                              # "8", "1~8": counts
                dropped.append(word)
            names.extend(found)
    if dropped:
        notes.append("dropped: %s" % " ".join(dropped))
    return list(enumerate(names, 1))


def _strip_word(word):
    """A word without the Korean or punctuation stuck to its ends:
    ``DQ0_SoC는`` -> ``DQ0_SoC``, ``"VDDQ".`` -> ``VDDQ``."""
    prev = None
    while word != prev:
        prev = word
        word = _EDGE_NON_ASCII.sub("", word).strip(_EDGE_PUNCT)
        if word.endswith(")") and "(" not in word:
            word = word[:-1]
        if word.startswith("(") and ")" not in word:
            word = word[1:]
    if _NON_ASCII.search(word):
        return ""                     # Korean in the middle: a word, not a net
    return word


def clean_name(text):
    """The port name in what follows a port number.

    Remarks in parentheses and Korean words go; the words left are joined
    with ``_`` so the name stays one token: ``DQ0 SoC (ctrl side)`` ->
    ``DQ0_SoC``.
    """
    text = re.sub(r"\([^)]*\)", " ", text)
    words = [_strip_word(w) for w in text.split()]
    return "_".join(w for w in words if w and w.lower() not in _FILLERS)


def expand(token):
    """One token to the port names it stands for.

    ``DQ[0:3]`` / ``DQ<3:0>`` / ``DQ0~DQ3`` / ``DQ0~3`` expand bit by bit
    (descending when the first number is larger); ``DQ0_SoC~DQ3_SoC`` keeps
    the suffix.  Anything else is returned as it is.
    """
    m = _BUS.match(token)
    if m:
        out = []
        for value in _count(m.group("a"), m.group("b"), token):
            out.extend(expand(m.group("pre") + value + m.group("post")))
        return out
    if "~" in token:
        return _expand_tilde(token)
    return [token]


def _expand_tilde(token):
    left, _, right = token.partition("~")
    if not left or not right or "~" in right:
        raise PortTextError("cannot read the range %r" % token)
    lruns = _RUNS.findall(left)
    digit_at = [i for i, r in enumerate(lruns) if r.isdigit()]
    if not digit_at:
        raise PortTextError("no number to count in the range %r" % token)
    if right[0].isdigit():                    # DQ0~7, CA00~03_T1: same prefix
        right = "".join(lruns[:digit_at[-1]]) + right
    rruns = _RUNS.findall(right)
    if len(lruns) == len(rruns):                      # DQ0_SoC~DQ7_SoC
        differ = [i for i in range(len(lruns)) if lruns[i] != rruns[i]]
        same_shape = all(lruns[i].isdigit() == rruns[i].isdigit()
                         for i in range(len(lruns)))
        if not same_shape or len(differ) != 1 or not lruns[differ[0]].isdigit():
            raise PortTextError(
                "the two ends of %r must differ in one number only" % token)
        at = differ[0]
        post = "".join(lruns[at + 1:])
    else:                                 # DQ0~DQ7_SoC, DQ0_SoC~DQ7: one suffix
        short, long_ = (lruns, rruns) if len(lruns) < len(rruns) else (rruns, lruns)
        at = len(short) - 1
        if (not short[at].isdigit() or not long_[at].isdigit()
                or short[:at] != long_[:at]):
            raise PortTextError(
                "the two ends of %r must differ in one number only" % token)
        post = "".join(long_[at + 1:])
    pre = "".join(lruns[:at])
    return [pre + v + post for v in _count(lruns[at], rruns[at], token)]


def _count(a, b, token):
    lo, hi = int(a), int(b)
    if abs(hi - lo) + 1 > MAX_RANGE:
        raise PortTextError("the range %r is too long" % token)
    width = len(a) if len(a) > 1 and a.startswith("0") else 0
    step = 1 if hi >= lo else -1
    return [str(v).zfill(width) for v in range(lo, hi + step, step)]


def _check_names(ports, notes):
    first = {}
    for idx, name in ports:
        key = name.lower()
        if key in first:
            notes.append("name %r is on port %d and port %d"
                         % (name, first[key], idx))
        else:
            first[key] = idx


def _ranges(nums):
    """[1,2,3,7] -> '1-3, 7'"""
    out = []
    start = prev = nums[0]
    for n in nums[1:] + [None]:
        if n is not None and n == prev + 1:
            prev = n
            continue
        out.append(str(start) if start == prev else "%d-%d" % (start, prev))
        start = prev = n
    return ", ".join(out)


# --------------------------------------------------------------------------
# writing the comments
# --------------------------------------------------------------------------

def format_comments(ports, style="touchstone", align=True):
    """``[(1, 'DQ0'), ...]`` as comment lines, joined with newlines.

    ``align`` pads the port numbers so the names start in one column.
    """
    if style not in STYLES:
        raise PortTextError("style must be one of %s" % ", ".join(STYLES))
    width = max(len(str(i)) for i, _ in ports) if (ports and align) else 0
    lines = []
    for idx, name in ports:
        pad = " " * (width - len(str(idx)))
        if style == "touchstone":
            lines.append("! Port[%d]%s = %s" % (idx, pad, name))
        else:
            lines.append("*node %d%s %s" % (idx, pad, name))
    return "\n".join(lines)


def convert(text, style="touchstone", align=True):
    """Free text in, comment block out (the notes are dropped)."""
    ports, _ = parse_ports(text)
    return format_comments(ports, style, align)


# --------------------------------------------------------------------------
# command line
# --------------------------------------------------------------------------

def _read_file(path):
    for enc in ("utf-8-sig", "cp949"):
        try:
            with io.open(path, encoding=enc) as fh:
                return fh.read()
        except UnicodeDecodeError:
            continue
    with io.open(path, encoding="utf-8", errors="replace") as fh:
        return fh.read()


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Free-text port list -> S-parameter port name comments.",
        epilog='example: python sparam_port_comment.py "DQ0~DQ3 SoC, VDDQ"')
    ap.add_argument("text", nargs="*",
                    help="the port text (else -f, else standard input)")
    ap.add_argument("-f", "--file", help="read the text from this file")
    ap.add_argument("-s", "--style", choices=STYLES, default="touchstone",
                    help="touchstone: '! Port[1] = X' (default); "
                         "node: '*node 1 X'")
    ap.add_argument("-n", "--nports", type=int,
                    help="expected port count; a mismatch exits with 1")
    ap.add_argument("-o", "--output", help="write here instead of stdout")
    ap.add_argument("--no-align", action="store_true",
                    help="do not pad port numbers to one width")
    ap.add_argument("-q", "--quiet", action="store_true",
                    help="no notes on standard error")
    args = ap.parse_args(argv)

    if args.text:
        text = " ".join(args.text)
    elif args.file:
        text = _read_file(args.file)
    else:
        if sys.stdin.isatty():
            sys.stderr.write("paste the port text, then Ctrl-D "
                             "(Ctrl-Z Enter on Windows):\n")
        text = sys.stdin.read()

    try:
        ports, notes = parse_ports(text)
        out = format_comments(ports, args.style, not args.no_align)
    except PortTextError as exc:
        sys.stderr.write("error: %s\n" % exc)
        return 2
    if not ports:
        sys.stderr.write("error: no port names found\n")
        return 2

    status = 0
    if args.nports is not None:
        top = ports[-1][0]
        if top != args.nports or len(ports) != args.nports:
            notes.append("expected %d ports, got %d (highest number %d)"
                         % (args.nports, len(ports), top))
            status = 1
    if notes and not args.quiet:
        for note in notes:
            sys.stderr.write("note: %s\n" % note)

    if args.output:
        with io.open(args.output, "w", encoding="utf-8") as fh:
            fh.write(out + "\n")
        if not args.quiet:
            sys.stderr.write("wrote %d ports to %s\n" % (len(ports), args.output))
    else:
        sys.stdout.write(out + "\n")
    return status


if __name__ == "__main__":
    sys.exit(main())
