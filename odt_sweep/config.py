"""YAML 입력을 검사하고 계산에 쓰는 형태로 바꾼다."""
import math
from dataclasses import dataclass, field
from pathlib import Path

import yaml


class ConfigError(ValueError):
    pass


@dataclass
class Cond:
    """IO 조건 하나. g는 컨덕턴스[S] (off이면 0), c는 패드 용량[F]."""
    name: str
    g: float
    c: float


@dataclass
class Side:
    tx: list
    rx: list
    tx_per_rank: bool
    rx_per_rank: bool
    mask_h: float  # V
    mask_w: float  # UI
    dfe: list      # 탭별 최대 보정량 [V]


@dataclass
class Corner:
    name: str = "TYP"
    soc_r: float = 1.0
    soc_c: float = 1.0
    dram_r: float = 1.0
    dram_c: float = 1.0


@dataclass
class Config:
    packages: list
    targets: list
    data_rate: float   # bps
    vddq: float
    rise_time: float   # s
    channel: dict
    modes: dict        # "write"/"read" -> Side
    nt: list
    nt_mode: str
    max_nt: int
    refine_top: int
    corners: list
    window_ui: int
    samples_per_ui: int
    base_dir: Path = field(default_factory=Path)

    @property
    def n_ranks(self):
        return sum(self.packages)

    def package_of(self, rank):
        for i, count in enumerate(self.packages):
            if rank < count:
                return i
            rank -= count
        raise IndexError(rank)


def _num(v, where, lo=0.0, strict=True):
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise ConfigError(f"{where}: 숫자가 필요합니다 (입력값: {v!r})")
    if v < lo or (strict and v == lo):
        raise ConfigError(f"{where}: {lo}보다 {'커야' if strict else '크거나 같아야'} 합니다 (입력값: {v})")
    return float(v)


def _int(v, where, lo):
    if isinstance(v, bool) or not isinstance(v, int) or v < lo:
        raise ConfigError(f"{where}: {lo} 이상의 정수가 필요합니다 (입력값: {v!r})")
    return v


def _bool(v, where):
    if not isinstance(v, bool):
        raise ConfigError(f"{where}: true 또는 false가 필요합니다 (입력값: {v!r})")
    return v


def _section(d, key, where, allowed, required=True):
    v = d.get(key)
    path = f"{where}{key}"
    if v is None:
        if required:
            raise ConfigError(f"{path} 항목이 없습니다")
        return {}
    if not isinstance(v, dict):
        raise ConfigError(f"{path}: 하위 항목이 있는 형식이어야 합니다")
    _known(v, allowed, path)
    return v


def _known(d, allowed, where):
    extra = [str(k) for k in d if k not in allowed]
    if extra:
        raise ConfigError(f"{where}: 알 수 없는 항목 {', '.join(extra)} (사용 가능: {', '.join(allowed)})")


def _is_off(r):
    # YAML은 따옴표 없는 off를 False로 읽는다
    return r is False or r is None or (isinstance(r, str) and r.strip().lower() == "off")


def _conds(v, where, allow_off):
    """{r: [..], c_pf: 값|[..]} 또는 [{r, c_pf, name}, ..] 두 형식을 받는다."""
    if isinstance(v, dict):
        _known(v, ("r", "c_pf"), where)
        if "r" not in v or "c_pf" not in v:
            raise ConfigError(f"{where}: r과 c_pf가 모두 필요합니다")
        rs = v["r"] if isinstance(v["r"], list) else [v["r"]]
        cs = v["c_pf"] if isinstance(v["c_pf"], list) else [v["c_pf"]] * len(rs)
        if len(cs) != len(rs):
            raise ConfigError(f"{where}: r은 {len(rs)}개인데 c_pf는 {len(cs)}개입니다 (1개 또는 같은 개수)")
        v = [{"r": r, "c_pf": c} for r, c in zip(rs, cs)]
    if not isinstance(v, list) or not v:
        raise ConfigError(f"{where}: R/C 조건이 하나 이상 필요합니다")
    out = []
    for i, item in enumerate(v):
        at = f"{where}[{i + 1}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{at}: {{r: 40, c_pf: 0.6}} 형식이어야 합니다")
        _known(item, ("name", "r", "c_pf"), at)
        if "r" not in item or "c_pf" not in item:
            raise ConfigError(f"{at}: r과 c_pf가 모두 필요합니다")
        off = _is_off(item["r"])
        if off and not allow_off:
            raise ConfigError(f"{at}: 드라이버는 off로 둘 수 없습니다")
        r = None if off else _num(item["r"], f"{at}.r")
        name = item.get("name")
        name = ("off" if off else f"{r:g}") if name is None or name is False else str(name)
        out.append(Cond(name, 0.0 if off else 1 / r, _num(item["c_pf"], f"{at}.c_pf", strict=False) * 1e-12))
    names = [c.name for c in out]
    dup = sorted({n for n in names if names.count(n) > 1})
    if dup:
        raise ConfigError(f"{where}: 이름이 겹칩니다 ({', '.join(dup)}). name을 따로 지정해 주세요")
    return out


def _side(d, key, tx_per_rank, rx_per_rank):
    s = _section(d, key, "", ("tx", "rx", "tx_per_rank", "rx_per_rank", "mask", "dfe_max_mv"))
    mask = _section(s, "mask", f"{key}.", ("height_mv", "width_ui"))
    width = _num(mask.get("width_ui"), f"{key}.mask.width_ui")
    if width >= 1:
        raise ConfigError(f"{key}.mask.width_ui: 1 UI보다 작아야 합니다 (입력값: {width})")
    dfe = s.get("dfe_max_mv") or []
    if not isinstance(dfe, list):
        raise ConfigError(f"{key}.dfe_max_mv: 탭별 최대값 목록이어야 합니다 (예: [30])")
    return Side(
        tx=_conds(s.get("tx"), f"{key}.tx", False),
        rx=_conds(s.get("rx"), f"{key}.rx", True),
        tx_per_rank=_bool(s.get("tx_per_rank", tx_per_rank), f"{key}.tx_per_rank"),
        rx_per_rank=_bool(s.get("rx_per_rank", rx_per_rank), f"{key}.rx_per_rank"),
        mask_h=_num(mask.get("height_mv"), f"{key}.mask.height_mv") * 1e-3,
        mask_w=width,
        dfe=[_num(t, f"{key}.dfe_max_mv", strict=False) * 1e-3 for t in dfe],
    )


def _corners(v):
    if not v:
        return [Corner()]
    if not isinstance(v, list):
        raise ConfigError("corners: 목록이어야 합니다")
    out = []
    keys = ("soc_r", "soc_c", "dram_r", "dram_c")
    for i, item in enumerate(v):
        at = f"corners[{i + 1}]"
        if not isinstance(item, dict):
            raise ConfigError(f"{at}: {{name: SS, dram_c: 1.1}} 형식이어야 합니다")
        _known(item, ("name",) + keys, at)
        out.append(Corner(str(item.get("name", f"C{i + 1}")),
                          **{k: _num(item.get(k, 1.0), f"{at}.{k}") for k in keys}))
    return out


def parse(d, base_dir="."):
    if not isinstance(d, dict):
        raise ConfigError("설정 파일이 비어 있거나 형식이 잘못되었습니다")
    _known(d, ("packages", "targets", "modes", "data_rate_gbps", "vddq", "rise_time_ps", "channel",
               "write", "read", "nt_odt", "corners", "window_ui", "samples_per_ui"), "설정 파일")
    packages = d.get("packages")
    if not isinstance(packages, list) or not packages:
        raise ConfigError("packages: 패키지별 랭크 수 목록이 필요합니다 (예: [4, 4])")
    packages = [_int(p, "packages", 1) for p in packages]
    n = sum(packages)

    targets = d.get("targets", "all")
    if targets == "all":
        targets = list(range(n))
    if not isinstance(targets, list) or not targets:
        raise ConfigError("targets: all 또는 랭크 번호 목록이 필요합니다 (예: [0, 4])")
    for t in targets:
        if _int(t, "targets", 0) >= n:
            raise ConfigError(f"targets: 랭크 {t}이(가) 없습니다 (0~{n - 1})")

    names = d.get("modes", ["write", "read"])
    if not isinstance(names, list) or not names or set(names) - {"write", "read"}:
        raise ConfigError("modes: [write], [read], [write, read] 중 하나여야 합니다")
    # SoC 설정은 모든 랭크 공용, DRAM 설정은 랭크별이 기본값
    defaults = {"write": (False, True), "read": (True, False)}
    modes = {m: _side(d, m, *defaults[m]) for m in ("write", "read") if m in names}

    if n > 1:
        nt = _section(d, "nt_odt", "", ("conditions", "mode", "max_combinations", "refine_top"))
        nt_conds = _conds(nt.get("conditions"), "nt_odt.conditions", True)
    else:  # 랭크가 하나면 넌타겟이 없다
        nt, nt_conds = {}, [Cond("-", 0.0, 0.0)]
    nt_mode = nt.get("mode", "package")
    if nt_mode not in ("package", "rank"):
        raise ConfigError("nt_odt.mode: package 또는 rank여야 합니다")
    max_nt = _int(nt.get("max_combinations", 20000), "nt_odt.max_combinations", 1)
    count = len(nt_conds) ** (len(packages) if nt_mode == "package" else n)
    if count > max_nt:
        raise ConfigError(f"nt_odt: 조합이 {count:,}개로 max_combinations({max_nt:,})를 넘습니다. "
                          "mode: package와 refine_top을 쓰거나 조건을 줄여 주세요")

    ch = _section(d, "channel", "", ("touchstone", "soc_port", "rank_ports", "unused_port_r", "synthetic"))
    if ("touchstone" in ch) == ("synthetic" in ch):
        raise ConfigError("channel: touchstone과 synthetic 중 하나만 지정해 주세요")
    if "touchstone" in ch:
        ports = [ch.get("soc_port", 1)] + list(ch.get("rank_ports") or range(2, n + 2))
        ports = [_int(p, "channel 포트 번호", 1) for p in ports]
        if len(ports) != n + 1:
            raise ConfigError(f"channel.rank_ports: 랭크가 {n}개인데 포트는 {len(ports) - 1}개입니다")
        if len(set(ports)) != len(ports):
            raise ConfigError(f"channel: 포트 번호가 겹칩니다 {ports}")
        ch = {**ch, "ports": [p - 1 for p in ports],
              "unused_port_r": _num(ch.get("unused_port_r", 50), "channel.unused_port_r")}
    elif not isinstance(ch["synthetic"] or {}, dict):
        raise ConfigError("channel.synthetic: 하위 항목이 있는 형식이어야 합니다")

    return Config(
        packages=packages, targets=sorted(set(targets)),
        data_rate=_num(d.get("data_rate_gbps"), "data_rate_gbps") * 1e9,
        vddq=_num(d.get("vddq"), "vddq"),
        rise_time=_num(d.get("rise_time_ps"), "rise_time_ps", strict=False) * 1e-12,
        channel=ch, modes=modes, nt=nt_conds, nt_mode=nt_mode, max_nt=max_nt,
        refine_top=_int(nt.get("refine_top", 0), "nt_odt.refine_top", 0),
        corners=_corners(d.get("corners")),
        window_ui=_int(d.get("window_ui", 128), "window_ui", 16),
        samples_per_ui=_int(d.get("samples_per_ui", 32), "samples_per_ui", 8),
        base_dir=Path(base_dir),
    )


def load(path):
    path = Path(path)
    try:
        d = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as e:
        raise ConfigError(f"YAML 문법 오류: {e}") from e
    return parse(d, path.parent)
