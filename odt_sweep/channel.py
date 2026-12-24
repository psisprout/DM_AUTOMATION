"""채널 S-파라미터: Touchstone 읽기, 합성 채널 생성, 계산용 주파수 격자로 보간."""
import re

import numpy as np

_UNIT = {"HZ": 1.0, "KHZ": 1e3, "MHZ": 1e6, "GHZ": 1e9}


class ChannelError(ValueError):
    pass


def read_touchstone(path):
    """Touchstone v1 (.sNp)을 읽어 (freq[Hz], S[nf, n, n], z0)를 돌려준다."""
    m = re.search(r"\.s(\d+)p$", str(path), re.I)
    if not m:
        raise ChannelError(f"확장자가 .sNp 형식이 아닙니다: {path}")
    n = int(m.group(1))
    unit, fmt, z0, seen_option, tokens = 1e9, "MA", 50.0, False, []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.split("!", 1)[0].strip()
            if not line:
                continue
            if line.startswith("["):
                raise ChannelError(f"Touchstone v2는 지원하지 않습니다. v1으로 저장해 주세요: {path}")
            if line.startswith("#"):
                if seen_option:
                    continue
                seen_option = True
                opt = line[1:].upper().split()
                i = 0
                while i < len(opt):
                    if opt[i] in _UNIT:
                        unit = _UNIT[opt[i]]
                    elif opt[i] in ("MA", "DB", "RI"):
                        fmt = opt[i]
                    elif opt[i] == "R":
                        z0 = float(opt[i + 1])
                        i += 1
                    elif opt[i] != "S":
                        raise ChannelError(f"S-파라미터만 지원합니다 (옵션 '{opt[i]}'): {path}")
                    i += 1
                continue
            tokens.extend(line.split())
    data = np.array(tokens, dtype=float)
    width = 1 + 2 * n * n
    if data.size == 0 or data.size % width:
        raise ChannelError(f"{n}포트 데이터 개수가 맞지 않습니다 (값 {data.size}개): {path}")
    data = data.reshape(-1, width)
    freq = data[:, 0] * unit
    if np.any(np.diff(freq) <= 0):
        raise ChannelError(f"주파수가 오름차순이 아닙니다: {path}")
    x, y = data[:, 1::2], data[:, 2::2]
    if fmt == "RI":
        s = x + 1j * y
    else:
        s = (x if fmt == "MA" else 10 ** (x / 20)) * np.exp(1j * np.deg2rad(y))
    s = s.reshape(-1, n, n)
    if n == 2:  # 2포트만 S11 S21 S12 S22 순서로 저장된다
        s = s.transpose(0, 2, 1)
    return freq, s, z0


def resample(freq, s, grid):
    """S를 균일 격자로 선형 보간. DC가 없으면 최저 주파수의 실수부를 DC로 쓴다."""
    if freq[0] > 0:
        freq = np.concatenate([[0.0], freq])
        s = np.concatenate([s[:1].real.astype(complex), s])
    j = np.clip(np.searchsorted(freq, grid, side="right") - 1, 0, len(freq) - 2)
    t = ((grid - freq[j]) / (freq[j + 1] - freq[j]))[:, None, None]
    return s[j] * (1 - t) + s[j + 1] * t


def select_ports(s, z0, keep, others_r):
    """keep 포트만 남기고, 나머지 포트는 others_r[Ω]로 종단한다."""
    n = s.shape[1]
    rest = [p for p in range(n) if p not in keep]
    kk = s[np.ix_(range(len(s)), keep, keep)]
    if not rest:
        return kk
    g = (others_r - z0) / (others_r + z0)
    kr = s[np.ix_(range(len(s)), keep, rest)]
    rk = s[np.ix_(range(len(s)), rest, keep)]
    rr = s[np.ix_(range(len(s)), rest, rest)]
    return kk + g * kr @ np.linalg.solve(np.eye(len(rest)) - g * rr, rk)


SYNTH_DEFAULTS = {
    "type": "tbranch",  # tbranch | flyby
    "trunk_ps": 150.0, "trunk_z0": 40.0,
    "branch_ps": 60.0, "branch_z0": 50.0,
    "die_first_ps": 12.0, "die_step_ps": 4.0, "die_z0": 55.0,
}


def synthetic(packages, params, freq, z0=50.0):
    """S-파라미터가 없을 때 쓰는 단순 전송선 채널. 포트: SoC, 랭크 0, 1, 2 ..."""
    p = {**SYNTH_DEFAULTS, **params}
    if p["type"] not in ("tbranch", "flyby"):
        raise ChannelError(f"synthetic.type은 tbranch 또는 flyby여야 합니다: {p['type']}")
    f = np.maximum(freq, 1e6)
    n_rank = sum(packages)
    flyby = p["type"] == "flyby"
    split = 1 + n_rank  # 분기점. flyby에서는 첫 번째 패키지의 볼을 겸한다
    balls = [split + i + (0 if flyby else 1) for i in range(len(packages))]
    n = balls[-1] + 1
    y = np.zeros((len(f), n, n), complex)

    def line(a, b, zc, ps):
        td = ps * 1e-12
        g = 2j * np.pi * f * td + np.sqrt(f / 1e9) * td / 2.95e-9 + 1e-6
        d, m = 1 / (zc * np.tanh(g)), -1 / (zc * np.sinh(g))
        y[:, a, a] += d
        y[:, b, b] += d
        y[:, a, b] += m
        y[:, b, a] += m

    line(0, split, p["trunk_z0"], p["trunk_ps"])
    if flyby:
        for a, b in zip(balls, balls[1:]):
            line(a, b, p["branch_z0"], p["branch_ps"])
    else:
        for ball in balls:
            line(split, ball, p["branch_z0"], p["branch_ps"])
    rank = 1
    for ball, count in zip(balls, packages):
        prev = ball
        for k in range(count):
            line(prev, rank, p["die_z0"], p["die_first_ps"] if k == 0 else p["die_step_ps"])
            prev = rank
            rank += 1
    e, i = list(range(split)), list(range(split, n))
    r = range(len(f))
    y = y[np.ix_(r, e, e)] - y[np.ix_(r, e, i)] @ np.linalg.solve(y[np.ix_(r, i, i)], y[np.ix_(r, i, e)])
    eye = np.eye(len(e))
    return np.linalg.solve(eye + z0 * y, eye - z0 * y)
