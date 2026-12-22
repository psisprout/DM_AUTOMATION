"""python -m eyesweep.cli settings.json: the same run without a window."""

from __future__ import annotations

import argparse
import os
import sys

from .config import Config
from .report import write_csv, write_html
from .runner import Runner


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eyesweep.cli", description=__doc__)
    ap.add_argument("settings", help="settings saved from the GUI (.json)")
    ap.add_argument("--read-only", action="store_true", help="read what is in the work dir, run nothing")
    ap.add_argument("--force", action="store_true", help="simulate again even where results are stored")
    args = ap.parse_args(argv)
    try:
        cfg = Config.load(args.settings)
    except (OSError, ValueError) as exc:
        print(f"{args.settings}: {exc}", file=sys.stderr)
        return 2
    problems = cfg.problems()
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 2
    runner = Runner(cfg, lambda *_: None, force=args.force, simulate=not args.read_only)
    try:
        results = runner.run()
    except KeyboardInterrupt:
        results = runner.results
    if not results:
        print("no results", file=sys.stderr)
        return 1
    write_csv(cfg, results, cfg.work_dir)
    write_html(cfg, results, os.path.join(cfg.work_dir, "report.html"))
    print(f"{len(results)} of {len(cfg.cases())} cases: {os.path.join(cfg.work_dir, 'report.html')}")
    return 0 if len(results) == len(cfg.cases()) else 1


if __name__ == "__main__":
    sys.exit(main())
