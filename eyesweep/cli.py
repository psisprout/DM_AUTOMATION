"""python -m eyesweep.cli settings.json: the same run without a window."""

from __future__ import annotations

import argparse
import os
import sys

from . import ads, freq
from .config import Config
from .report import write_csv, write_html
from .runner import Runner


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eyesweep.cli", description=__doc__)
    ap.add_argument("settings", help="settings saved from the GUI (.json)")
    ap.add_argument("--read-only", action="store_true", help="read what is in the work dir, run nothing")
    ap.add_argument("--force", action="store_true", help="simulate again even where results are stored")
    ap.add_argument("--freq", action="store_true", help="the frequency analysis instead of the eye sweep")
    ap.add_argument("--ads-export", action="store_true", help="only write the files for ADS (work dir/ads)")
    ap.add_argument("--ads-compare", action="store_true", help="only compare the ADS results found there")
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
    if args.ads_export:
        print(ads.export(cfg))
        return 0
    if args.ads_compare:
        files = ads.result_files(cfg)
        if not files:
            print(f"no ADS result in {ads.ads_dir(cfg)}", file=sys.stderr)
            return 1
        rows = [ads.compare(cfg, case, path) for case, path in files]
        ads.write_table(cfg, rows)
        for row in ads.table(cfg, rows):
            print("  ".join(x for x in row if x))
        return 0 if all(not r.problem and r.match(cfg) for r in rows) else 1
    runner = (freq.FreqRunner if args.freq else Runner)(cfg, lambda *_: None, force=args.force, simulate=not args.read_only)
    try:
        results = runner.run()
    except KeyboardInterrupt:
        results = runner.results
    if not results:
        print("no results", file=sys.stderr)
        return 1
    if args.freq:
        print(f"{len(results)} of {len(cfg.cases())} cases: {freq.write_csv(cfg, results, cfg.out_dir)}")
        return 0 if len(results) == len(cfg.cases()) else 1
    write_csv(cfg, results, cfg.out_dir)
    write_html(cfg, results, os.path.join(cfg.out_dir, "report.html"))
    print(f"{len(results)} of {len(cfg.cases())} cases: {os.path.join(cfg.out_dir, 'report.html')}")
    return 0 if len(results) == len(cfg.cases()) else 1


if __name__ == "__main__":
    sys.exit(main())
