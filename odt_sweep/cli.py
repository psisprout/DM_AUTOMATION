"""명령행: init(입력 파일 생성), run(탐색 실행)."""
import argparse
import csv
import string
import sys
import time
import warnings
from pathlib import Path

import numpy as np

from .channel import ChannelError
from .config import ConfigError, load
from .engine import Engine

TEMPLATE = """\
# ===== 구성 =====
packages: [$packages]          # 패키지별 랭크 수. [4]=1P1P 4랭크, [2, 2]=1P2P 4랭크, [4, 4]=1P2P 8랭크
targets: all              # 분석할 타겟 랭크. all 또는 번호 목록 (예: [0]), 번호는 0부터
modes: [write, read]      # Write만 보려면 [write]

data_rate_gbps: 6.4
vddq: 0.5                 # V
rise_time_ps: 45          # 드라이버 출력 0-100% 상승 시간

# ===== 채널 (패시브만: SoC 패드 ~ DRAM 패드, Cio와 ODT는 제외) =====
channel:
  # S-파라미터가 있으면 아래 세 줄의 주석을 풀고 synthetic은 지우세요
  # touchstone: channel.s${n_ports}p
  # soc_port: 1
  # rank_ports: [$rank_ports]     # 랭크 0, 1, 2 ... 순서의 포트 번호
  synthetic:              # 동작 확인용 가상 채널
    type: tbranch         # tbranch 또는 flyby
    trunk_ps: 150
    trunk_z0: 40
    branch_ps: 60
    branch_z0: 50

# ===== R/C 조건 =====
# r[ohm]은 목록, c_pf[pF]는 값 하나(공통) 또는 r과 같은 개수의 목록. 종단 끄기는 off
# 이름을 붙이려면: tx: [{name: DS1, r: 40, c_pf: 0.8}, {name: DS2, r: 48, c_pf: 0.75}]
write:
  tx: {r: [60, 48, 40, 34.3], c_pf: 0.8}              # SoC 드라이브 스트랭스
  rx: {r: [240, 120, 80, 60, 48, 40], c_pf: 0.6}      # 타겟 랭크 ODT
  mask: {height_mv: 50, width_ui: 0.35}               # 예시값! 실제 스펙값으로 바꾸세요
  dfe_max_mv: []                                      # 탭별 최대 보정량 (예: [30] = 1탭)
read:
  tx: {r: [60, 48, 40], c_pf: 0.6}                    # DRAM 드라이브 스트랭스
  rx: {r: [80, 60, 48, 40], c_pf: 0.8}                # SoC ODT
  mask: {height_mv: 50, width_ui: 0.35}               # 예시값! 실제 스펙값으로 바꾸세요
  dfe_max_mv: []

# ===== 넌타겟 ODT (Write와 Read가 같은 값을 사용) =====
nt_odt:
  conditions: {r: [off, 240, 120, 80, 60, 48, 40], c_pf: 0.6}
  mode: package           # package: 패키지 안은 같은 값, rank: 랭크마다 독립 (조합이 매우 많음)
  refine_top: 0           # 1 이상이면 상위 N개에서 랭크별로 값을 바꿔 가며 추가 탐색

# ===== 코너 (선택): R/C에 곱할 배율. 여러 개면 가장 나쁜 코너로 평가 =====
corners:
  - {name: TYP}
  # - {name: SLOW, soc_r: 1.1, soc_c: 1.1, dram_r: 1.1, dram_c: 1.1}
  # - {name: FAST, soc_r: 0.9, soc_c: 0.9, dram_r: 0.9, dram_c: 0.9}
"""

MODES = {"write": "Write", "read": "Read"}


def _packages(text):
    try:
        p = [int(x) for x in text.split(",")]
    except ValueError:
        p = []
    if not p or min(p) < 1:
        raise argparse.ArgumentTypeError("4,4 처럼 패키지별 랭크 수를 입력하세요")
    return p


def cmd_init(a):
    n = sum(a.packages)
    out = Path(a.output or f"odt_{len(a.packages)}pkg_{n}rank.yaml")
    if out.exists() and not a.force:
        raise ConfigError(f"{out}이(가) 이미 있습니다. 덮어쓰려면 --force를 붙이세요")
    out.write_text(string.Template(TEMPLATE).substitute(
        packages=", ".join(map(str, a.packages)), n_ports=n + 1,
        rank_ports=", ".join(str(i + 2) for i in range(n))), encoding="utf-8")
    print(f"입력 파일을 만들었습니다: {out}")
    print(f"값을 수정한 뒤 실행하세요: python -m odt_sweep run {out}")


def nt_label(cfg, nt):
    """패키지별 NT-ODT. 패키지 안에서 값이 다르면 랭크 순서로 나열."""
    parts, i = [], 0
    for n in cfg.packages:
        names = [cfg.nt[k].name for k in nt[i:i + n]]
        parts.append(names[0] if len(set(names)) == 1 else ",".join(names))
        i += n
    return " | ".join(parts)


def write_csv(path, cfg, results):
    ranks = [f"nt_odt_r{i}" for i in range(cfg.n_ranks)]
    # Excel에서 한글이 깨지지 않도록 BOM을 붙인다
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh)
        w.writerow(["순위"] + ranks + ["전체_마스크여유_%", "모드", "타겟랭크", "패키지", "Tx조건", "Rx조건",
                                     "아이높이_mV", "아이폭_UI", "Vref_mV", "마스크여유_%", "최악코너"])
        for i, r in enumerate(results, 1):
            for s in r.states:
                w.writerow([i] + [cfg.nt[k].name for k in r.nt]
                           + [f"{r.margin() * 100:.1f}", MODES[s.mode], s.rank, cfg.package_of(s.rank), s.tx, s.rx,
                              f"{s.height * 1e3:.2f}", f"{s.width:.3f}", f"{s.vref * 1e3:.1f}",
                              f"{s.margin * 100:.1f}", s.corner])


def report(cfg, results, top):
    print(f"\n[NT-ODT 순위] 마스크 여유(%) = 가장 나쁜 타겟/코너 기준, 0% 이상이면 통과")
    head = f"{'순위':>3}  {'NT-ODT (패키지별)':<24}" + "".join(f"{MODES[m]:>9}" for m in cfg.modes) + f"{'최악':>8}"
    print(head)
    for i, r in enumerate(results[:top], 1):
        print(f"{i:>4}  {nt_label(cfg, r.nt):<27}"
              + "".join(f"{r.margin(m) * 100:>9.1f}" for m in cfg.modes) + f"{r.margin() * 100:>10.1f}")
    passed = sum(r.margin() >= 0 for r in results)
    print(f"마스크를 통과한 NT-ODT 조합: {passed}/{len(results)}")

    best = results[0]
    print(f"\n[1위 조건] NT-ODT = {nt_label(cfg, best.nt)}")
    print("모드   타겟  패키지   Tx R    Rx R   높이(mV)  폭(UI)  Vref(mV)  여유(%)  코너")
    for s in best.states:
        print(f"{MODES[s.mode]:<6} {s.rank:>3} {cfg.package_of(s.rank):>6} {s.tx:>8} {s.rx:>7} {s.height * 1e3:>9.1f}"
              f" {s.width:>8.3f} {s.vref * 1e3:>8.1f} {s.margin * 100:>9.1f}  {s.corner}")
    if not passed:
        print("\n주의: 통과하는 조합이 없습니다. 속도, 토폴로지 또는 C를 먼저 확인해 보세요.")


def cmd_run(a):
    cfg = load(a.config)
    missing = set(range(len(cfg.packages))) - {cfg.package_of(t) for t in cfg.targets}
    if missing:
        warnings.warn(f"패키지 {sorted(missing)}에는 타겟 랭크가 없습니다. NT-ODT는 타겟이 바뀌어도 고정이므로 "
                      "이 결과가 다른 패키지에서는 나쁠 수 있습니다")
    if set(cfg.modes) != {"write", "read"}:
        warnings.warn("한 모드만 평가합니다. NT-ODT는 Write와 Read가 공용이므로 최종 선택 전에 둘 다 확인하세요")
    engine = Engine(cfg)
    total = len(cfg.nt) ** (len(cfg.packages) if cfg.nt_mode == "package" else cfg.n_ranks)
    print(f"패키지 {cfg.packages} / 타겟 {cfg.targets} / NT-ODT {total:,}개 / 코너 {len(cfg.corners)}개")

    def progress(i):
        if sys.stderr.isatty() and (i % 10 == 0 or i == total):
            print(f"\r  {i:,}/{total:,}", end="\n" if i == total else "", file=sys.stderr, flush=True)

    t = time.time()
    results = engine.run(progress)
    out = Path(a.output or Path(a.config).with_suffix(".csv"))
    write_csv(out, cfg, results)
    report(cfg, results, a.top)
    print(f"\n{time.time() - t:.1f}초, 전체 결과: {out}")


def main(argv=None):
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    warnings.showwarning = lambda msg, *_a, **_k: print(f"주의: {msg}", file=sys.stderr)
    p = argparse.ArgumentParser(prog="odt_sweep", description="드라이브 스트랭스 / ODT / NT-ODT 조건 탐색")
    sub = p.add_subparsers(dest="cmd", required=True)
    q = sub.add_parser("init", help="입력 파일 만들기")
    q.add_argument("--packages", type=_packages, default=[4, 4], help="패키지별 랭크 수 (예: 4,4)")
    q.add_argument("-o", "--output")
    q.add_argument("--force", action="store_true", help="이미 있는 파일 덮어쓰기")
    q.set_defaults(func=cmd_init)
    q = sub.add_parser("run", help="탐색 실행")
    q.add_argument("config")
    q.add_argument("-o", "--output", help="결과 CSV 경로")
    q.add_argument("--top", type=int, default=10, help="화면에 표시할 순위 수")
    q.set_defaults(func=cmd_run)
    a = p.parse_args(argv)
    try:
        a.func(a)
    except (ConfigError, ChannelError, OSError, np.linalg.LinAlgError) as e:
        print(f"오류: {e}", file=sys.stderr)
        return 1
    return 0
