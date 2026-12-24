"""채널 + IO 조건 -> 최악 비트 패턴 아이(PDA) -> NT-ODT별 최적 조건.

NT-ODT 조합마다 행렬은 한 번만 풀고, 타겟 랭크와 SoC 두 포트의 R/C 변경은
2x2 갱신식으로 처리한다. NT-ODT는 Write와 Read가 같은 값을 쓴다.
"""
import itertools
import warnings
from dataclasses import dataclass

import numpy as np

from . import channel as ch


@dataclass
class State:
    """타겟 랭크 하나, 모드 하나의 최종 결과 (최악 코너 기준)."""
    mode: str
    rank: int
    tx: str
    rx: str
    height: float   # V
    width: float    # UI, 마스크 높이에서
    vref: float     # V
    margin: float   # 마스크를 (1+margin)배까지 키워도 통과
    corner: str


@dataclass
class Result:
    nt: tuple       # 랭크별 NT-ODT 조건 번호
    states: list

    def margin(self, mode=None):
        return min(s.margin for s in self.states if mode in (None, s.mode))

    @property
    def key(self):
        """가장 나쁜 상태부터 차례로 비교한다."""
        return tuple(sorted(s.margin for s in self.states))


class Engine:
    def __init__(self, cfg):
        self.cfg = cfg
        self.ui = 1 / cfg.data_rate
        self.os = cfg.samples_per_ui
        self.nt_time = cfg.window_ui * self.os
        dt = self.ui / self.os
        grid = np.fft.rfftfreq(self.nt_time, dt)
        self.z0 = 50.0
        c = cfg.channel
        if "synthetic" in c:
            f = grid[grid <= min(grid[-1], 5 * cfg.data_rate)]
            s = ch.synthetic(cfg.packages, c["synthetic"] or {}, f, self.z0)
        else:
            raw_f, raw_s, self.z0 = ch.read_touchstone(cfg.base_dir / c["touchstone"])
            if max(c["ports"]) >= raw_s.shape[1]:
                raise ch.ChannelError(f"포트 {max(c['ports']) + 1}이(가) 없습니다. 파일은 {raw_s.shape[1]}포트입니다")
            self._check_band(raw_f)
            f = grid[grid <= raw_f[-1]]
            s = ch.resample(raw_f, ch.select_ports(raw_s, self.z0, c["ports"], c["unused_port_r"]), f)
        self.f, self.s = f, s
        self.jw = 2j * np.pi * f
        tr = cfg.rise_time
        self.pulse = (cfg.vddq * self.os * np.sinc(f * self.ui) * np.sinc(f * tr)
                      * np.exp(-1j * np.pi * f * (self.ui + tr)))
        self.cache = {}

    def _check_band(self, f):
        nyq = self.cfg.data_rate / 2
        if f[-1] < 2 * nyq:
            raise ch.ChannelError(f"S-파라미터가 {f[-1] / 1e9:g} GHz까지뿐입니다. "
                                  f"최소 {2 * nyq / 1e9:g} GHz(나이퀴스트의 2배)가 필요합니다")
        if f[-1] < 3 * nyq:
            warnings.warn(f"S-파라미터 최고 주파수 {f[-1] / 1e9:g} GHz는 나이퀴스트의 3배보다 낮아 "
                          "아이 높이 정확도가 떨어질 수 있습니다")
        if f[0] > 50e6:
            warnings.warn(f"S-파라미터가 {f[0] / 1e6:g} MHz에서 시작해 DC 값을 추정합니다")

    # ---- 회로 해석 -------------------------------------------------------
    def _y(self, cond, r_scale, c_scale):
        return cond.g / r_scale + self.jw * cond.c * c_scale

    def loaded_z(self, y_ports):
        """모든 포트에 y_ports[nf, n]을 병렬로 단 상태의 Z 행렬.

        (I-S) + z0 (I+S) Y 를 풀기 때문에 DC에서 특이한 채널 Y 행렬을 만들지 않는다.
        """
        i = np.eye(self.s.shape[1])
        a = i + self.s
        return np.linalg.solve(i - self.s + self.z0 * a * y_ports[:, None, :], self.z0 * a)

    def transfer(self, mode, rank, z, y_base, corner):
        """기준 상태 z에서 두 포트만 바꾼 전압 전달 함수 [tx, rx, nf]."""
        side, p = self.cfg.modes[mode], rank + 1
        soc, dram = (corner.soc_r, corner.soc_c), (corner.dram_r, corner.dram_c)
        (tp, ts), (rp, rs) = ((0, soc), (p, dram)) if mode == "write" else ((p, dram), (0, soc))
        dt = np.array([self._y(c, *ts) for c in side.tx])[:, None, :] - y_base[:, tp]
        dr = np.array([self._y(c, *rs) for c in side.rx])[None, :, :] - y_base[:, rp]
        gt = np.array([c.g / ts[0] for c in side.tx])[:, None, None]
        det = (1 + dt * z[:, tp, tp]) * (1 + dr * z[:, rp, rp]) - dt * dr * z[:, tp, rp] * z[:, rp, tp]
        return gt * z[:, rp, tp] / det

    # ---- 아이 계산 -------------------------------------------------------
    def eye(self, h, side):
        """전달 함수 -> (높이, 마스크 높이에서의 폭, Vref, 마스크 여유)."""
        spec = np.zeros(h.shape[:-1] + (self.nt_time // 2 + 1,), complex)
        spec[..., :len(self.f)] = h * self.pulse
        sbr = np.fft.irfft(spec, self.nt_time, axis=-1)
        sbr = np.moveaxis(sbr.reshape(h.shape[:-1] + (-1, self.os)), -2, -1)  # [.., 위상, UI]
        n_ui = sbr.shape[-1]
        k0 = sbr.argmax(-1)[..., None]
        main = np.take_along_axis(sbr, k0, -1)[..., 0]
        isi = sbr.copy()
        np.put_along_axis(isi, k0, 0.0, -1)
        for tap, limit in enumerate(side.dfe, 1):
            k = (k0 + tap) % n_ui
            v = np.take_along_axis(isi, k, -1)
            np.put_along_axis(isi, k, v - np.clip(v, -limit, limit), -1)
        up = main + np.minimum(isi, 0).sum(-1)   # 가장 낮은 1
        lo = np.maximum(isi, 0).sum(-1)          # 가장 높은 0
        best = (up - lo).argmax(-1)[..., None]
        height = np.take_along_axis(up - lo, best, -1)[..., 0]
        vref = np.take_along_axis(up + lo, best, -1)[..., 0] / 2

        # 폭 w인 직사각형 안에서 Vref 하나로 얻는 열림 정도 (w를 한 샘플씩 늘림)
        opening = [height]
        u, l = up, lo
        for j in range(1, self.os):
            u = np.minimum(u, np.roll(up, -j, -1))
            l = np.maximum(l, np.roll(lo, -j, -1))
            opening.append((u - l).max(-1))
        opening = np.stack(opening, -1)
        w = np.arange(self.os) / self.os
        width = _first_zero(opening - side.mask_h, w)
        scale = _first_zero(opening / side.mask_h - w / side.mask_w, w) / side.mask_w
        scale = np.where(height <= 0, height / side.mask_h, scale)
        return height, width, vref, scale - 1

    # ---- 탐색 ------------------------------------------------------------
    def evaluate(self, nt):
        nt = tuple(nt)
        if nt not in self.cache:
            self.cache[nt] = self._evaluate(nt)
        return self.cache[nt]

    def _evaluate(self, nt):
        cfg = self.cfg
        # 결과 배열: [코너, 타겟, tx, rx]
        out = {m: [] for m in cfg.modes}
        for corner in cfg.corners:
            # SoC 포트의 기준값은 임의의 저항이면 된다 (transfer에서 실제 조건으로 바꾼다)
            y = np.stack([np.full(len(self.f), 1 / self.z0, complex)]
                         + [self._y(cfg.nt[k], corner.dram_r, corner.dram_c) for k in nt], -1)
            z = self.loaded_z(y)
            for m, side in cfg.modes.items():
                out[m].append([self.eye(self.transfer(m, r, z, y, corner), side) for r in cfg.targets])
        states = []
        for m, side in cfg.modes.items():
            data = np.array(out[m])                 # [코너, 타겟, 4, tx, rx]
            margin = data[:, :, 3].min(0)           # 최악 코너 [타겟, tx, rx]
            for t, (tx, rx) in enumerate(_choose(margin, side.tx_per_rank, side.rx_per_rank)):
                c = int(data[:, t, 3, tx, rx].argmin())
                h, w, v, g = data[c, t, :, tx, rx]
                states.append(State(m, cfg.targets[t], side.tx[tx].name, side.rx[rx].name,
                                    float(h), float(w), float(v), float(g), cfg.corners[c].name))
        return Result(nt, states)

    def nt_vectors(self):
        cfg = self.cfg
        k = range(len(cfg.nt))
        if cfg.nt_mode == "rank":
            yield from itertools.product(k, repeat=cfg.n_ranks)
            return
        for combo in itertools.product(k, repeat=len(cfg.packages)):
            yield tuple(v for v, n in zip(combo, cfg.packages) for _ in range(n))

    def run(self, progress=None):
        results = []
        for i, nt in enumerate(self.nt_vectors(), 1):
            results.append(self.evaluate(nt))
            if progress:
                progress(i)
        results.sort(key=lambda r: r.key, reverse=True)
        if self.cfg.nt_mode == "package" and self.cfg.refine_top:
            for r in results[:self.cfg.refine_top]:
                self._climb(r)
            results = sorted(self.cache.values(), key=lambda r: r.key, reverse=True)
        return results

    def _climb(self, start):
        """랭크 하나의 NT-ODT만 바꿔 보며 더 좋아지지 않을 때까지 이동한다."""
        while True:
            near = [self.evaluate(start.nt[:i] + (k,) + start.nt[i + 1:])
                    for i in range(len(start.nt)) for k in range(len(self.cfg.nt)) if k != start.nt[i]]
            best = max(near, key=lambda r: r.key, default=start)
            if best.key <= start.key:
                return
            start = best


def _first_zero(y, x):
    """감소 곡선 y(x)가 0이 되는 x (선형 보간). y[0]<=0이면 0, 끝까지 양수면 x[-1]."""
    neg = y <= 0
    j = np.where(neg.any(-1), neg.argmax(-1), len(x) - 1)
    i = np.maximum(j - 1, 0)
    a = np.take_along_axis(y, i[..., None], -1)[..., 0]
    b = np.take_along_axis(y, j[..., None], -1)[..., 0]
    crossed = (a > 0) & (b <= 0)
    t = np.where(crossed, a / np.where(crossed, a - b, 1.0), 1.0)
    return np.where(neg[..., 0], 0.0, x[i] + t * (x[j] - x[i]))


def _choose(margin, tx_per_rank, rx_per_rank):
    """margin[타겟, tx, rx]에서 타겟별 (tx, rx) 번호를 고른다. 공용 설정은 최악 타겟 기준."""
    n, ntx, nrx = margin.shape
    if tx_per_rank and rx_per_rank:
        return [np.unravel_index(m.argmax(), m.shape) for m in margin]
    if tx_per_rank:
        rx = margin.max(1).min(0).argmax()
        return [(m[:, rx].argmax(), rx) for m in margin]
    if rx_per_rank:
        tx = margin.max(2).min(0).argmax()
        return [(tx, m[tx].argmax()) for m in margin]
    return [np.unravel_index(margin.min(0).argmax(), (ntx, nrx))] * n
