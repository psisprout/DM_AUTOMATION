"""테스트/데모용 샘플 파일 생성기 (CSV/TXT 표, HSPICE PWL).

같은 기준 파형(1 ms, 1 us 간격, idle 1 mA + 200~500 us 구간 100 mA burst + 작은 sin)을
여러 양식으로 써서, 어떤 양식으로 읽어도 같은 파형이 나오는지 확인한다.

    python tests/samples.py /tmp/cp_samples     # 폴더에 모든 샘플 생성 (데모용)
"""

from __future__ import annotations

import gzip
import sys
from pathlib import Path

import numpy as np

N = 1000
DT = 1e-6
T = np.arange(N) * DT
I = 1e-3 + 0.1 * ((T >= 200e-6) & (T < 500e-6)) + 2e-3 * np.sin(2 * np.pi * T / 100e-6)
V = 1.8 - 0.05 * I / 0.1


def ref_mean():
    return float(np.sum(0.5 * (I[1:] + I[:-1]) * np.diff(T)) / (T[-1] - T[0]))


def _w(path: Path, text: str, enc="utf-8"):
    path.write_text(text, encoding=enc, newline="\n")
    return path


def rows(fmt_t, fmt_i, sep=",", t_scale=1.0, i_scale=1.0, extra=None):
    out = []
    for k in range(N):
        r = [fmt_t % (T[k] / t_scale), fmt_i % (I[k] / i_scale)]
        if extra:
            r += [x[k] for x in extra]
        out.append(sep.join(r))
    return "\n".join(out) + "\n"


# 각 항목: 파일이름 → (생성 함수, load 옵션, 기대: 균일간격 여부/정밀도)
def make_all(d: Path) -> dict:
    d.mkdir(parents=True, exist_ok=True)
    S = {}

    def reg(name, path, opts=None, tol=1e-6, n=N, t0=0.0, scale=1.0):
        S[name] = {"path": str(path), "opts": opts or {}, "tol": tol, "n": n, "t0": t0, "scale": scale}

    # ── 기본 CSV / TXT ──────────────────────────────────────────────────────
    reg("csv_units", _w(d / "basic_ms_mA.csv", "Time (ms),Current (mA)\n" + rows("%.6f", "%.6f", ",", 1e-3, 1e-3)))
    reg("csv_noheader", _w(d / "noheader.csv", rows("%.9e", "%.9e")), tol=1e-6)
    reg("tsv_bracket", _w(d / "bracket.tsv", "time[us]\ti[uA]\n" + rows("%.4f", "%.4f", "\t", 1e-6, 1e-6)))
    reg("txt_ws_units", _w(d / "ws_units.txt", "# measurement\n# Sample Rate: 1 MHz\nTime (s)   Current (A)\n" +
                           rows("%.9e", "%.9e", "   ")))
    reg("csv_suffix", _w(d / "suffix_names.csv", "time_us,current_mA,vbat_V\n" +
                         rows("%.4f", "%.6f", ",", 1e-6, 1e-3, [["%.4f" % v for v in V]])))
    reg("euro", _w(d / "euro.csv", "Zeit (s);Strom (A)\n" +
                   rows("%.9e", "%.9e", ";").replace(".", ",")))
    reg("cp949_korean", _w(d / "korean.csv", "시간(ms),전류(mA)\n" + rows("%.6f", "%.6f", ",", 1e-3, 1e-3), "cp949"))
    reg("single_col_meta", _w(d / "single_col.csv", "Sample interval,1e-06\nCurr avg 1 (A)\n" +
                              "\n".join("%.9e" % x for x in I) + "\n"))
    reg("single_col_dt", _w(d / "single_col_nometa.txt", "\n".join("%.9e" % x for x in I) + "\n"),
        {"dt": "1us"})
    reg("index_dt", _w(d / "index_rate.csv", "# fs = 1MHz\nSample,I (mA)\n" +
                       "\n".join(f"{k},{I[k] * 1e3:.6f}" for k in range(N)) + "\n"))
    # ── 스코프 / 계측기 CSV ──────────────────────────────────────────────────
    tek = []
    meta = [("Record Length", f"{N}", "Points"), ("Sample Interval", "1e-06", "s"), ("Trigger Point", "0", "Samples"),
            ("", "", ""), ("", "", ""), ("", "", ""), ("Source", "CH1", ""), ("Vertical Units", "A", ""),
            ("Vertical Scale", "0.02", ""), ("Vertical Offset", "0", ""), ("Horizontal Units", "s", ""),
            ("Horizontal Scale", "0.0001", ""), ("Pt Fmt", "Y", ""), ("Yzero", "0", ""), ("Probe Atten", "1", ""),
            ("Model Number", "TDS2024", ""), ("Serial Number", "C0", ""), ("Firmware Version", "FV:v1", "")]
    for k in range(N):
        a, b, c = meta[k] if k < len(meta) else ("", "", "")
        tek.append(f"{a},{b},{c},{T[k]:.9e},{I[k]:.6e},")
    reg("tek_old", _w(d / "tek_old.csv", "\n".join(tek) + "\n"))
    reg("tek_new", _w(d / "tek_mso.csv", "Model,MSO58\nFirmware Version,1.30\n\nWaveform Type,ANALOG\nPoint Format,Y\n"
                      "Horizontal Units,s\nHorizontal Scale,0.0001\nSample Interval,1e-06\nRecord Length,1000\n"
                      "Gating,0.0% to 100.0%\nVertical Units,A\nVertical Scale,0.02\nLabel,\nTIME,CH1\n" +
                      rows("%.9e", "%.6e")))
    reg("keysight_csv", _w(d / "keysight.csv", "x-axis,1\nsecond,Ampere\n" + rows("%.9e", "%.6e")))
    reg("rigol_csv", _w(d / "rigol.csv", "X,CH1,Start,Increment,\nSequence,Ampere,0.000000e+00,1.000000e-06,\n" +
                        "\n".join(f"{k},{I[k]:.6e}," for k in range(N)) + "\n"))
    reg("lecroy_csv", _w(d / "lecroy.csv", "LECROYWR104Xi,23077,Waveform\nSegments,1,SegmentSize,1000\n"
                         "Segment,TrigTime,TimeSinceSegment1\n#1,01-Jan-2024 00:00:00,0\nTime,Ampl\n" +
                         rows("%.9e", "%.6e")), {"current_unit": "A"})
    reg("picoscope", _w(d / "picoscope.csv", "Time,Channel A\n(us),(mA)\n\n" + rows("%.4f", "%.6f", ",", 1e-6, 1e-3)))
    reg("monsoon", _w(d / "monsoon.csv", "Time(ms),Main(mA),Main Voltage(V)\n" +
                      rows("%.4f", "%.6f", ",", 1e-3, 1e-3, [["%.4f" % v for v in V]])))
    reg("joulescope", _w(d / "joulescope.csv", "#time (s),current (A),voltage (V),power (W)\n" +
                         rows("%.9e", "%.9e", ",", 1, 1, [["%.4f" % v for v in V], ["%.6e" % (v * c) for v, c in zip(V, I)]])))
    # ── 시뮬레이터 텍스트 ────────────────────────────────────────────────────
    half = N // 2
    lt = "time\tI(R1)\tV(out)\n"
    for s, sc in ((1, 1.0), (2, 2.0)):
        lt += f"Step Information: Rload=10 (Run: {s}/2)\n" if s == 1 else "Step Information: Rload=20 (Run: 2/2)\n"
        lt += "".join(f"{T[k]:.15e}\t{I[k] * sc:.15e}\t{V[k]:.6e}\n" for k in range(N))
    reg("ltspice_step_txt", _w(d / "ltspice_step.txt", lt), {"block": "2"}, scale=2.0)
    reg("ngspice_wrdata", _w(d / "ngspice_wrdata.txt",
                             "".join(f" {T[k]:.8e}  {V[k]:.8e}  {T[k]:.8e}  {I[k]:.8e}\n" for k in range(N))),
        {"current_col": "4"})
    pr = "\n                                     test\n                     Transient Analysis  Mon Jan 01 2024\n"
    for page in range(2):
        pr += "-" * 70 + "\nIndex   time            i(v1)\n" + "-" * 70 + "\n"
        for k in range(page * half, (page + 1) * half):
            pr += f"{k}\t{T[k]:.6e}\t{I[k]:.6e}\t\n"
        pr += "\f\n"
    reg("ngspice_print", _w(d / "ngspice_print.txt", pr), tol=1e-6)

    def eng(x):
        if x == 0:
            return "0."
        for f, s in ((1e-3, "m"), (1e-6, "u"), (1e-9, "n"), (1e-12, "p")):
            if abs(x) >= f:
                return f"{x / f:.6f}{s}"
        return f"{x:.6e}"
    hs = (" ****** HSPICE -- test\n ******\n ******  transient analysis tnom=  25.000 temp=  25.000 *****\nx\n\n"
          "    time        current\n                  v1\n")
    hs += "".join(f"  {eng(T[k]):>12}  {eng(I[k]):>14}\n" for k in range(N)) + "y\n"
    reg("hspice_table", _w(d / "hspice_print.lis", hs), tol=2e-6)
    cad = "/I0/I_VDD X,/I0/I_VDD Y,/out X,/out Y\n" + "".join(
        f"{T[k]:.9e},{I[k]:.9e},{T[k]:.9e},{V[k]:.6e}\n" for k in range(N))
    reg("cadence_csv", _w(d / "viva.csv", cad))
    vc = ";Version, 1, 0\n;/I0/I_VDD tran, /out tran\n;X, Y, X, Y\n;s, A, s, V\n" + "".join(
        f"{T[k]:.9e},{I[k]:.9e},{T[k]:.9e},{V[k]:.6e}\n" for k in range(N))
    reg("vcsv", _w(d / "viva.vcsv", vc))
    with gzip.open(d / "gz_basic.csv.gz", "wt") as f:
        f.write("Time (ms),Current (mA)\n" + rows("%.6f", "%.6f", ",", 1e-3, 1e-3))
    reg("gzip_csv", d / "gz_basic.csv.gz")
    # ── HSPICE PWL ──────────────────────────────────────────────────────────
    pts = [(0, 1e-3), (200e-6, 1e-3), (201e-6, 0.1), (500e-6, 0.1), (501e-6, 1e-3), (999e-6, 1e-3)]
    pwl_mean = sum(0.5 * (a[1] + b[1]) * (b[0] - a[0]) for a, b in zip(pts[:-1], pts[1:])) / 999e-6

    def reg_pwl(name, path, opts=None, n=6, mean=pwl_mean, t0=0.0):
        reg(name, path, opts, tol=1e-9, n=n, t0=t0)
        S[name]["mean"] = mean
    reg_pwl("pwl_values", _w(d / "stim.pwl", "* PWL 값만 있는 파일\n0 1m\n200u 1m\n201u 100m\n500u 100m\n501u 1m\n999u 1m\n"))
    reg_pwl("pwl_bare_plus", _w(d / "bare_pwl.txt", "PWL(\n+ 0 1m\n+ 200u 1m\n+ 201u 100m\n+ 500u 100m $ burst\n"
                                                    "+ 501u 1m\n+ 999u 1m\n+ )\n"))
    net = ("* test netlist\nV1 vdd 0 PWL(0 0 1u 1.8)\nIload vdd 0 PWL(0 1m 200u 1m $ idle\n"
           "* 주석 줄\n+ 201u 100m 500u 100m\n+ 501u 1m 999u 1m)\nIaux vdd 0 PWL(0 0 1u 2m)\n.tran 1n 1m\n.end\n")
    reg_pwl("netlist", _w(d / "test.sp", net), {"current_col": "Iload"})
    reg_pwl("netlist_td", _w(d / "td.sp", "I1 a 0 pwl (0, 1m, 200u, 1m, 201u, 0.1, 500u, 0.1, 501u, 1m, 999u, 1m) "
                                          "TD=10u R\n"), t0=10e-6)
    data = (".DATA stim t ival\n0 1m\n200u 1m\n201u 100m\n500u 100m\n501u 1m\n999u 1m\n.ENDDATA\n"
            "I1 vdd 0 PWL(t, ival)\n.TRAN DATA=stim\n")
    reg_pwl("hspice_data", _w(d / "data_pwl.sp", data))
    # HSPICE 배율: 1000u = 1m, 1MA = 1 milli(대소문자 무관, A는 단위가 아니라 atto지만 M이 먼저), 1e15a = 1m
    reg_pwl("hspice_suffix", _w(d / "suffix.sp", "I1 a 0 PWL(0 1000u 0.2ms 1M 201us 0.1 0.5MS 100000u "
                                                 "501u 1e-3 999u 1000000000000000a)\n"))
    return S


if __name__ == "__main__":
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "cp_samples")
    s = make_all(out)
    print(f"{len(s)}개 샘플을 {out.resolve()}에 만들었습니다.")
    for k, v in s.items():
        print(f"  {k:20s} {v['path']}  {v['opts'] or ''}")
