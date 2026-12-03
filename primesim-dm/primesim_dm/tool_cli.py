"""The script side of the in-house MCP layout: one script per tool, JSON out.

The in-house ``MCP.py`` holds the ``@mcp.tool()`` definitions, and each tool
body hands its arguments to ``run_script(<script>, args)``, which runs that
tool's script from the ``scripts/`` folder.  ``mcp/scripts/*.py`` are those
scripts for primesim-dm, one per tool; each is a few lines that call
:func:`main` here with its own name, so the logic stays in the package and
under its tests.  The package travels with them as flat
``primesim_dm_*.py`` files beside them (``mcp/deploy.py``), found from
``Path(__file__).parent``.

    check_dm_si_fanout.py --deck /abs/top.sp [--json] [site options] ...

Follows the in-house guide (MCP_tool_addition.md), section 2:

* every value comes in as an option; nothing is asked for interactively
* with ``--json`` the last line of stdout is one line of JSON:
  ``{"status": "ok", "summary", ..., "created", "modified"}``, or
  ``{"status": "error", "needs_user_input": bool, "error": "..."}``;
  without it, the same result is printed for a person to read
* ``needs_user_input`` is true when the user has to change a value (a path
  that is not there, a file that already exists, a deck missing includes)
  and false when the script itself failed
* progress and debug messages go to stderr; stdout and stderr are UTF-8
  even on a node with LANG=C
* exit 0 on success, 2 on failure
* every path in the result is absolute, and a relative user path is refused
* ``--output`` is written only into a folder that exists, and over an
  existing file only with ``--overwrite``; the deck is never written
* no time limit of its own: the MCP server's run_script decides how long a
  tool may take.  ``--timeout SEC`` still stops a run and says so, for
  whoever wants one
* results stay small: lists are cut at ``--limit`` (default 20) with the
  rest counted

Stdlib only, like the rest of the package.
"""

import argparse
import io
import json
import os
import signal
import sys
import time

from . import cli as cli_mod
from . import deck as deck_mod
from . import tools

FAIL = 2
DEFAULT_LIMIT = 20
TERM_DEFAULTS = {"C": "0.001p", "R": "1T"}

# script name (= tool name in MCP.py) -> (command, the options it takes)
SCRIPTS = {
    "check_dm_si_fanout": ("si-fanout", ("expect", "ignore_passives",
                                         "limit")),
    "check_dm_deck_errors": ("errors", ("limit",)),
    "draw_dm_deck_graph": ("graph", ("output",)),
    "make_dm_termination": ("terminate", ("output", "kind", "value", "to",
                                          "exclude", "limit")),
}
COMMANDS = tuple(cmd for cmd, _opts in SCRIPTS.values())

_OPTIONS = {
    "expect": (("--expect",), dict(type=int, default=2,
                                   help="elements a signal net should join")),
    "ignore_passives": (("--ignore-passives",), dict(
        action="store_true", help="do not count R/C/L")),
    "limit": (("--limit",), dict(type=int, default=DEFAULT_LIMIT,
                                 help="most items to list (default %d)"
                                 % DEFAULT_LIMIT)),
    "output": (("--output",), dict(help="absolute path to write")),
    "kind": (("--kind",), dict(choices=("C", "R"), default="C",
                               help="C: capacitor (default), R: resistor")),
    "value": (("--value",), dict(help="element value (default C 0.001p, "
                                      "R 1T)")),
    "to": (("--to",), dict(default="0", help="node the other end goes to")),
    "exclude": (("--exclude",), dict(action="append", default=[],
                                     metavar="REGEX",
                                     help="nets not to terminate")),
}


def build_parser(script):
    """The options one tool's script takes: the common ones and its own."""
    command, own = SCRIPTS[script]
    p = argparse.ArgumentParser(prog=script + ".py")
    p.set_defaults(command=command, output=None, overwrite=False,
                   expect=2, ignore_passives=False, limit=DEFAULT_LIMIT,
                   kind="C", value=None, to="0", exclude=[])
    p.add_argument("--deck", required=True, help="absolute path of the deck")
    p.add_argument("--json", action="store_true",
                   help="print the result as one line of JSON, last on stdout")
    p.add_argument("--timeout", type=int, default=0, metavar="SEC",
                   help="give up after SEC seconds (default 0: no limit - "
                        "the MCP server's own limit applies)")
    # site options: where the models live, which trees to keep out
    p.add_argument("--search-dir", action="append", default=[])
    p.add_argument("--opaque", action="append", default=[], metavar="REGEX")
    p.add_argument("--skip", action="append", default=[], metavar="REGEX")
    p.add_argument("--max-depth", type=int, metavar="N")
    p.add_argument("--profile", choices=sorted(deck_mod.PROFILES),
                   default=deck_mod.DEFAULT_PROFILE)
    p.add_argument("--keep-net", action="append", default=[], metavar="REGEX")
    for key in own:
        flags, kw = _OPTIONS[key]
        p.add_argument(*flags, **kw)
    if "output" in own:
        p.add_argument("--overwrite", action="store_true",
                       help="replace --output if it is already there")
    return p


class UserInputError(ValueError):
    """Something only the user can fix by giving another value."""


def _deck_path(value):
    if not value or not os.path.isabs(value):
        raise UserInputError("덱 경로는 절대경로여야 합니다 (입력값: %s). "
                             "/로 시작하는 전체 경로를 주세요." % value)
    if not os.path.isfile(value):
        raise UserInputError("덱 파일이 없습니다: %s" % value)
    return value


def _output_path(path, overwrite, suffix):
    if not path or not os.path.isabs(path):
        raise UserInputError("저장 경로는 절대경로여야 합니다 (입력값: %s). "
                             "/로 시작하는 전체 경로를 주세요." % path)
    if not path.lower().endswith(suffix):
        raise UserInputError("저장 파일은 %s 확장자여야 합니다 (입력값: %s)"
                             % (suffix, path))
    parent = os.path.dirname(path)
    if not os.path.isdir(parent):
        raise UserInputError("저장할 폴더가 없습니다: %s" % parent)
    existed = os.path.exists(path)
    if existed and not overwrite:
        raise UserInputError("이미 같은 이름의 파일이 있습니다: %s (덮어쓰려면 "
                             "overwrite 옵션이 필요합니다)" % path)
    if not os.access(parent, os.W_OK) or (existed and
                                          not os.access(path, os.W_OK)):
        raise UserInputError("이 경로에 쓸 권한이 없습니다: %s" % path)
    return path, existed


def _ok(summary, result, created=(), modified=()):
    out = {"status": "ok", "summary": summary}
    out.update(result)
    out["created"] = list(created)
    out["modified"] = list(modified)
    return out


def _written(path, existed):
    return ([], [path]) if existed else ([path], [])


def run(args):
    """Carry out one command; return the JSON-able result."""
    deck = _deck_path(args.deck)
    opts = tools.ReadOptions(search_dirs=args.search_dir, opaque=args.opaque,
                             skip=args.skip, max_depth=args.max_depth,
                             profile=args.profile, keep_nets=args.keep_net)
    cmd = args.command

    if cmd == "si-fanout":
        r = tools.check_si_fanout(deck, opts, expect=args.expect,
                                  ignore_passives=args.ignore_passives,
                                  limit=args.limit)
        note = (" 못 읽은 include %d개가 있어 결과가 불완전합니다."
                % len(r["missing_includes"])) if r["missing_includes"] else ""
        return _ok("%s 에서 소자 수가 %d개가 아닌 signal 노드 %d개를 찾았습니다 "
                   "(부족 %d, 초과 %d).%s"
                   % (deck, args.expect, r["total"], r["too_few"],
                      r["too_many"], note), r)
    if cmd == "errors":
        r = tools.check_errors(deck, opts, limit=args.limit)
        note = (" 못 읽은 include %d개가 있습니다."
                % len(r["missing_includes"])) if r["missing_includes"] else ""
        return _ok("%s 를 검사해 error %d개, warning %d개를 찾았습니다.%s"
                   % (deck, r["errors"], r["warnings"], note), r)

    # the commands below write --output
    if cmd == "terminate":
        out, existed = _output_path(args.output, args.overwrite, ".inc")
        value = args.value or TERM_DEFAULTS[args.kind]
        r = tools.make_termination(
            deck, opts, kind="cload" if args.kind == "C" else "rload",
            value=value, value2=value, exclude=args.exclude,
            limit=args.limit, to=args.to)
        tools.write_output(out, r.pop("text"), overwrite=True)
        r["output"] = out
        created, modified = _written(out, existed)
        return _ok("%s 의 열린 노드 %d개에 %s %s 종단을 달아 %s 에 %s했습니다. "
                   "검토한 뒤 덱에 .include 하세요."
                   % (deck, r["count"], args.kind, value, out,
                      "덮어써서 저장" if existed else "새로 저장"),
                   r, created, modified)
    if cmd == "graph":
        out, existed = _output_path(args.output, args.overwrite, ".html")
        argv = ["graph", deck, "-o", out, "--profile", args.profile]
        for d in args.search_dir:
            argv += ["--search-dir", d]
        for p in args.opaque:
            argv += ["--opaque", p]
        for p in args.skip:
            argv += ["--skip", p]
        if args.max_depth is not None:
            argv += ["--max-depth", str(args.max_depth)]
        # cli prints progress; stdout is reserved for the JSON answer
        saved, sys.stdout = sys.stdout, io.StringIO()
        try:
            code = cli_mod.main(argv)
            log = sys.stdout.getvalue()
        finally:
            sys.stdout = saved
        if code:
            raise RuntimeError("그림을 만들지 못했습니다 (graph exit %s)" % code)
        created, modified = _written(out, existed)
        return _ok("%s 의 연결 그림을 %s 에 %s했습니다. 브라우저로 여세요."
                   % (deck, out, "덮어써서 저장" if existed else "새로 저장"),
                   {"deck": deck, "output": out,
                    "notes": [ln.strip() for ln in log.splitlines()[1:]
                              if ln.strip()]}, created, modified)
    raise RuntimeError("unknown command %s" % cmd)


def _log(msg):
    print("[primesim-dm] %s" % msg, file=sys.stderr)


class TimedOut(Exception):
    pass


def _on_alarm(signum, frame):
    raise TimedOut()


def _utf8():
    # a node with LANG=C would otherwise print the Korean as escapes or fail
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass


def _print(result, as_json):
    if as_json:
        # one line, and the last one: run_script reads it from there
        print(json.dumps(result, ensure_ascii=False))
        return
    print(result.get("summary") or result.get("error", ""))
    print(json.dumps(result, ensure_ascii=False, indent=2))


def main(script, argv=None):
    """Run one tool's script: ``main("check_dm_deck_errors")``."""
    _utf8()
    args = build_parser(script).parse_args(argv)
    timer = hasattr(signal, "SIGALRM") and args.timeout > 0
    if timer:
        signal.signal(signal.SIGALRM, _on_alarm)
        signal.alarm(args.timeout)
    started = time.time()
    _log("%s %s" % (script, args.deck))
    try:
        result = run(args)
        code = 0
    except (UserInputError, tools.DeckError) as exc:
        result = {"status": "error", "needs_user_input": True,
                  "error": str(exc)}
        code = FAIL
    except TimedOut:
        result = {"status": "error", "needs_user_input": False,
                  "error": "%d초 안에 끝나지 않아 중단했습니다. 덱이 너무 크면 "
                           "MCP.py 의 DM_SITE_ARGS 에 --skip / --opaque 로 "
                           "PDK·모델 안쪽을 읽지 않게 하세요." % args.timeout}
        code = FAIL
    except Exception as exc:            # a bug: still answer in JSON
        import traceback
        traceback.print_exc(file=sys.stderr)
        result = {"status": "error", "needs_user_input": False,
                  "error": "내부 오류: %s: %s" % (type(exc).__name__, exc)}
        code = FAIL
    finally:
        if timer:
            signal.alarm(0)
    _log("%s in %.1fs" % ("done" if code == 0 else "failed",
                           time.time() - started))
    _print(result, args.json)
    return code
