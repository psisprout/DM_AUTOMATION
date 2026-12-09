"""양식별 읽기 테스트: 같은 기준 파형을 여러 양식으로 써 놓고 읽어서 비교한다."""
import numpy as np
import pytest

import samples as smp
from cplib import formats, ops
from cplib.common import UserInputError, parse_quantity



def load(path, **kw):
    opts = formats.LoadOptions(**{k: v for k, v in kw.items() if k in formats.LoadOptions.__dataclass_fields__})
    if "dt" in kw and isinstance(kw["dt"], str):
        opts.dt = parse_quantity(kw["dt"], "time")
    from pathlib import Path
    parsed = formats.read_file(Path(path))
    return parsed, formats.build_profiles(parsed, opts)


SAMPLE_KEYS = [
    "csv_units", "csv_noheader", "tsv_bracket", "txt_ws_units", "csv_suffix", "euro", "cp949_korean",
    "single_col_meta", "single_col_dt", "index_dt", "tek_old", "tek_new", "keysight_csv", "rigol_csv", "lecroy_csv",
    "picoscope", "monsoon", "joulescope", "ltspice_step_txt", "ngspice_wrdata", "ngspice_print", "hspice_table",
    "cadence_csv", "vcsv", "gzip_csv",
    "pwl_values", "pwl_bare_plus", "netlist", "netlist_td", "hspice_data", "hspice_suffix",
]


@pytest.mark.parametrize("key", SAMPLE_KEYS)
def test_sample_reads_back(samples, key):
    if key not in samples:
        pytest.skip(f"{key}: 선택 패키지 없음")
    s = samples[key]
    parsed, res = load(s["path"], **s["opts"])
    assert len(res) == 1, [r["column"] for r in res]
    r = res[0]
    t, i = r["t"], r["i"]
    assert len(t) == s["n"], (key, len(t), r["warnings"])
    assert np.all(np.diff(t) > 0)
    if s["n"] == smp.N:
        assert t[0] == pytest.approx(s["t0"], abs=1e-12)
        assert t[-1] == pytest.approx(smp.T[-1], rel=1e-6)
        assert np.max(np.abs(i - smp.I * s["scale"])) <= s["tol"] * max(1, s["scale"]) + 1e-12, \
            (key, r["info"], r["warnings"][:3])
    elif s.get("mean") is not None:
        m = ops.integral(t, i) / (t[-1] - t[0])
        assert m == pytest.approx(s["mean"], rel=1e-6)
        assert t[0] == pytest.approx(s["t0"], abs=1e-15)


def test_unit_inference(samples):
    _, r = load(samples["csv_units"]["path"])
    assert r[0]["info"]["time_unit"] == "ms" and r[0]["info"]["current_unit"] == "mA"
    assert not r[0]["warnings"]
    _, r = load(samples["csv_noheader"]["path"])
    assert any("A로 가정" in w for w in r[0]["warnings"])
    assert any("초(s)로 가정" in w for w in r[0]["warnings"])


def test_scope_metadata_units_no_warning(samples):
    for k in ("tek_old", "tek_new", "keysight_csv", "rigol_csv"):
        _, r = load(samples[k]["path"])
        assert not any("가정" in w for w in r[0]["warnings"]), (k, r[0]["warnings"])


def test_ambiguous_columns_ask_user(samples):
    with pytest.raises(UserInputError) as e:
        load(samples["ngspice_wrdata"]["path"])
    assert "current_col" in str(e.value) and "열 목록" in str(e.value)


def test_multi_block_requires_choice(samples):
    with pytest.raises(UserInputError) as e:
        load(samples["ltspice_step_txt"]["path"])
    assert "Rload=10" in str(e.value) and "block" in str(e.value)
    _, r = load(samples["ltspice_step_txt"]["path"], block="all")
    assert len(r) == 2 and r[1]["i"].max() == pytest.approx(2 * r[0]["i"].max())


def test_no_time_column_needs_dt(samples):
    with pytest.raises(UserInputError) as e:
        load(samples["single_col_dt"]["path"])
    assert "dt" in str(e.value)


def test_voltage_column_needs_shunt(tmp_path):
    p = tmp_path / "shunt.csv"
    p.write_text("Time (s),CH1 (mV)\n0,10\n1e-6,20\n2e-6,10\n")
    with pytest.raises(UserInputError) as e:
        load(p)
    assert "shunt_ohm" in str(e.value)
    _, r = load(p, shunt_ohm=0.01)
    assert r[0]["i"][1] == pytest.approx(2.0)     # 20 mV / 10 mΩ = 2 A
    _, r = load(p, current_unit="mA")
    assert r[0]["i"][1] == pytest.approx(0.02)


def test_netlist_lists_sources(samples):
    with pytest.raises(UserInputError) as e:
        load(samples["netlist"]["path"])
    msg = str(e.value)
    assert "Iload" in msg and "Iaux" in msg and "V1" in msg


def test_all_columns(samples):
    _, r = load(samples["joulescope"]["path"], current_col="all")
    assert [x["column"] for x in r] == ["current"]


def test_duplicate_times_are_nudged(tmp_path):
    p = tmp_path / "step.csv"
    p.write_text("t,i\n0,0\n1e-6,0\n1e-6,1\n2e-6,1\n")
    _, r = load(p)
    assert len(r[0]["t"]) == 4 and np.all(np.diff(r[0]["t"]) > 0)


def test_low_precision_time_regularized(tmp_path):
    p = tmp_path / "lowprec.csv"
    t = 1.2345678e-3 + np.arange(2000) * 3.3e-9      # %.6e로 쓰면 시간값이 ±0.5 ns 흔들림
    p.write_text("time (s),current (A)\n" + "".join(f"{a:.6e},{1e-3}\n" for a in t))
    _, r = load(p)
    assert ops.uniform_dt(r[0]["t"]) == pytest.approx(3.3e-9, rel=1e-3)
    assert any("보정" in w for w in r[0]["warnings"])


def test_binary_file_message(tmp_path):
    p = tmp_path / "x.raw"
    p.write_bytes(b"\x00\x01binary\x00")
    with pytest.raises(UserInputError) as e:
        load(p)
    assert "CSV" in str(e.value) and "PWL" in str(e.value)


def test_large_csv_fast_path(tmp_path):
    import time
    n = 2_000_000
    t = np.arange(n) * 1e-7
    i = 1e-3 + 1e-4 * np.sin(t * 1e4)
    p = tmp_path / "big.csv"
    with open(p, "w") as f:
        f.write("Time (s),Current (A)\n")
        np.savetxt(f, np.column_stack([t, i]), fmt="%.10e", delimiter=",")
    t0 = time.time()
    _, r = load(p)
    el = time.time() - t0
    assert len(r[0]["t"]) == n
    assert el < 30, el


@pytest.mark.parametrize("kind", ["ws", "euro", "tek_old"])
def test_big_file_fast_path_variants(tmp_path, kind):
    n = 150_000
    t = np.arange(n) * 1e-6
    i = 1e-3 + 1e-4 * np.sin(t * 1e4)
    p = tmp_path / f"big_{kind}.txt"
    if kind == "ws":
        body = "Time (s)   Current (A)\n" + "".join(f"  {a:.9e}   {b:.9e}\n" for a, b in zip(t, i))
    elif kind == "euro":
        body = "Zeit (s);Strom (mA)\n" + "".join(f"{a:.9e};{b * 1e3:.9e}\n".replace(".", ",") for a, b in zip(t, i))
    else:  # Tektronix 구형: 앞 3열은 메타데이터(처음 몇 줄만), 4~5열이 데이터
        meta = ["Record Length,150000,Points,", "Sample Interval,1e-06,s,", "Vertical Units,A,,"]
        body = "".join((meta[k] if k < 3 else ",,,") + f"{a:.9e},{b:.9e},\n" for k, (a, b) in enumerate(zip(t, i)))
    p.write_text(body)
    assert p.stat().st_size > 2_000_000
    _, r = load(p)
    assert len(r[0]["t"]) == n
    assert np.max(np.abs(r[0]["i"] - i)) < 1e-9


# ── block 판단: 진짜 재시작만 나누고, 작은 역행·반복 헤더는 나누지 않는다 ─────────────
def _write(p, text):
    p.write_text(text)
    return p


def test_tiny_backward_steps_keep_later_values(tmp_path):
    rows = ["0,1", "1e-6,1", "2e-6,1", "1.999999e-6,5", "3e-6,5", "4e-6,5", "3.9999999e-6,1", "5e-6,1"]
    parsed, r = load(_write(tmp_path / "g.csv", "t (s),i (A)\n" + "\n".join(rows) + "\n"))
    assert len(r) == 1 and np.all(np.diff(r[0]["t"]) > 0)
    assert list(r[0]["i"]) == [1, 1, 5, 5, 1, 1]          # 2 us, 4 us 점은 뒤에 다시 나온 값으로 대체
    assert any("나중에 나온 값" in w for w in r[0]["warnings"])


def test_timestep_backtrack_uses_recomputed_points(tmp_path):
    """시뮬레이터가 5 us에서 timestep을 거절하고 4.5 us부터 다시 계산한 점이 같이 출력된 경우."""
    t = [0, 1, 2, 3, 4, 5, 4.5, 5, 6, 7, 8, 7.5, 8, 9, 10]
    i = [1, 1, 1, 1, 1, 99, 2, 2, 2, 2, 99, 3, 3, 3, 3]   # 99 = 버려져야 할 (거절된) 값
    body = "TIME (us),I (mA)\n" + "".join(f"{a},{b}\n" for a, b in zip(t, i))
    parsed, r = load(_write(tmp_path / "bt.csv", body))
    assert len(r) == 1 and np.all(np.diff(r[0]["t"]) > 0)
    assert 99e-3 not in r[0]["i"] and r[0]["t"][-1] == pytest.approx(10e-6)
    assert any("2곳" in w for w in r[0]["warnings"])


def test_repeated_header_without_time_is_one_block(tmp_path):
    body = "Sample interval,1e-6\n" + "".join("Current (A)\n" + "".join(f"{k}e-3\n" for k in range(100))
                                                for _ in range(8))
    _, r = load(_write(tmp_path / "h.csv", body))
    assert len(r) == 1 and len(r[0]["t"]) == 800
    assert r[0]["t"][-1] == pytest.approx(799e-6)


def test_repeated_header_with_time_is_one_block(tmp_path):
    body = "".join("time (s),i (A)\n" + "".join(f"{(s * 100 + k) * 1e-6},{k}e-3\n" for k in range(100))
                   for s in range(8))
    _, r = load(_write(tmp_path / "ht.csv", body))
    assert len(r) == 1 and len(r[0]["t"]) == 800


def test_real_restarts_are_blocks_with_ranges_and_concat(tmp_path):
    body = "time (us),i (mA)\n" + "".join(f"{k % 100},{k // 100}\n" for k in range(800))
    p = _write(tmp_path / "seg.csv", body)
    with pytest.raises(UserInputError) as e:
        load(p)
    msg = str(e.value)
    assert "8개" in msg and "concat" in msg and "시간 0 ~ 99 us" in msg
    _, r = load(p, block="concat")
    assert len(r) == 1 and len(r[0]["t"]) == 800
    assert r[0]["t"][-1] == pytest.approx(799e-6) and ops.uniform_dt(r[0]["t"]) == pytest.approx(1e-6)
    _, r = load(p, block="3")
    assert r[0]["i"][0] == pytest.approx(2e-3)


# ── HSPICE PWL ─────────────────────────────────────────────────────────────────
def test_pwl_backtrack_is_cleaned(tmp_path):
    parsed, r = load(_write(tmp_path / "bt.sp", "I1 a 0 PWL(0 0 1u 1m 2u 9m 1.5u 2m 3u 2m)\n"))
    assert list(r[0]["t"]) == pytest.approx([0, 1e-6, 1.5e-6, 3e-6])
    assert 9e-3 not in r[0]["i"]
    assert any("나중에 나온 값" in w for w in r[0]["warnings"])


def test_keep_points_leaves_everything_as_is(tmp_path):
    t = [0, 1, 2, 3, 3, 4, 5, 4.5, 5, 6.0000001, 7]       # 역행, 같은 시각, 살짝 흔들린 간격 모두 포함
    i = [1, 1, 1, 2, 3, 3, 99, 2, 2, 2, 2]
    p = _write(tmp_path / "raw.csv", "TIME (us),I (mA)\n" + "".join(f"{a},{b}\n" for a, b in zip(t, i)))
    _, r = load(p, keep_points=True)
    assert list(r[0]["t"]) == pytest.approx([x * 1e-6 for x in t], rel=1e-12)
    assert list(r[0]["i"]) == pytest.approx([x * 1e-3 for x in i])
    assert any("그대로" in w for w in r[0]["warnings"])
    with pytest.raises(UserInputError):     # 진짜 재시작(블록)은 keep 모드에서도 묻는다
        load(_write(tmp_path / "seg.csv", "t (s),i (A)\n0,1\n1,1\n2,1\n0,2\n1,2\n2,2\n"), keep_points=True)


def test_pwl_restart_is_error(tmp_path):
    with pytest.raises(UserInputError) as e:
        load(_write(tmp_path / "bad.sp", "I1 a 0 PWL(0 0 1u 1m 2u 1m 0 0 1u 1m)\n"))
    assert "처음 근처로" in str(e.value)


def test_pwl_param_message(tmp_path):
    with pytest.raises(UserInputError) as e:
        load(_write(tmp_path / "param.sp", "I1 a 0 PWL(0 0 tr 'ipk')\n"))
    assert ".PARAM" in str(e.value)


def test_voltage_only_netlist_asks(tmp_path):
    with pytest.raises(UserInputError) as e:
        load(_write(tmp_path / "v.sp", "V1 a 0 PWL(0 0 1n 1.8)\n"))
    assert "shunt_ohm" in str(e.value)


@pytest.mark.parametrize("style", ["netlist_plus", "bare_plus", "one_line", "data"])
def test_pwl_100k_points_fast(tmp_path, style):
    import time
    n = 100_000
    t = np.arange(n) * 1e-9
    i = 1e-3 + 0.1 * ((np.arange(n) // 5000) % 2)
    pairs = [f"{a * 1e9:.1f}n {b * 1e3:.3f}m" for a, b in zip(t, i)]
    if style == "netlist_plus":
        text = "I1 vdd 0 PWL(\n" + "".join(f"+ {p}\n" for p in pairs) + "+ )\n"
    elif style == "bare_plus":
        text = "PWL(\n" + "".join(f"+ {p}\n" for p in pairs) + "+ )\n"
    elif style == "one_line":
        text = "I1 vdd 0 PWL(" + " ".join(pairs) + ")\n"
    else:
        text = ".DATA d tt ii\n" + "".join(f"{p}\n" for p in pairs) + ".ENDDATA\nI1 vdd 0 PWL(tt, ii)\n"
    p = _write(tmp_path / f"big_{style}.sp", text)
    t0 = time.time()
    _, r = load(p)
    assert time.time() - t0 < 5
    assert len(r[0]["t"]) == n and np.max(np.abs(r[0]["i"] - i)) < 1e-9


def test_spice_suffix_big_table_uses_fast_path(tmp_path):
    import time
    n = 200_000
    p = _write(tmp_path / "suffix_table.txt", "".join(f"{k * 0.5:.1f}n {1 + k % 7}.25m\n" for k in range(n)))
    t0 = time.time()
    _, r = load(p)
    assert time.time() - t0 < 10
    assert len(r[0]["t"]) == n and r[0]["i"][3] == pytest.approx(4.25e-3)



def test_ads_spaced_units(tmp_path):
    p = tmp_path / "ads.txt"
    p.write_text("time\tI_Probe1.i\tVout\n0.0000 sec\t1.0000 mA\t0.0 V\n10.00 psec\t1.2000 mA\t0.1 V\n"
                 "20.00 psec\t3.0000 mA\t0.2 V\n")
    _, r = load(p, current_col="all")
    assert [x["column"] for x in r] == ["I_Probe1.i"]
    assert list(r[0]["t"]) == pytest.approx([0, 10e-12, 20e-12]) and list(r[0]["i"]) == pytest.approx([1e-3, 1.2e-3, 3e-3])
    assert not any("가정" in w for w in r[0]["warnings"])
    p2 = tmp_path / "ads_ws.txt"
    p2.write_text("time I_Probe1.i\n0.000 ps 1.000 mA\n1.000 ns 1.200 mA\n2.000 ns 1.100 mA\n")
    _, r = load(p2)
    assert list(r[0]["t"]) == pytest.approx([0, 1e-9, 2e-9]) and r[0]["i"][1] == pytest.approx(1.2e-3)
