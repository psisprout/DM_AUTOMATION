# DM_AUTOMATION

## eyesweep - 8bit stripline 채널의 space x length별 min eye (HSPICE)

NAND DQ 8bit write 채널에서 **2번 구간의 space와 length를 sweep**해 min eye를 표로 정리합니다.
GUI에서 값을 넣고 **RUN**을 누르면 덱 생성, 실행, 결과 읽기, eye 계산, 리포트까지 이어집니다.

```
IN ─ TX R//C ─ [1번 구간: fan-out, 고정] ─ [2번 구간: space x length sweep] ─ RX R//C (R은 VSS로, LTT) ─ OUT
```

*Direction*을 `fan-out at OUT`으로 바꾸면 `IN ─ 2번 구간 ─ 1번 구간(fan-out) ─ OUT` 순서가 됩니다. TX는 항상 IN, RX는 항상 OUT입니다.
이 방향의 결과(리포트, CSV, case 폴더, ads)는 `<작업 폴더>/fanout_at_out/`에 따로 저장됩니다.

1번 구간의 *Length*를 `0`으로 두면 그 구간이 덱에서 빠지고 `IN ─ 2번 구간 ─ OUT`만 남습니다. 결과는 `<작업 폴더>/no_fanout/`에 저장됩니다.

### 실행

```bash
python -m eyesweep                      # GUI
python -m eyesweep settings.json        # 저장한 설정으로 열기
python -m eyesweep.cli settings.json    # 창 없이 실행 (--read-only: 결과만 읽기, --force: 전부 다시)
python -m unittest                      # 테스트 (가짜 시뮬레이터 사용, HSPICE 불필요)
```

Python 3.8 이상, `numpy`, Qt 바인딩 하나(PyQt5 / PyQt6 / PySide2 / PySide6)가 필요합니다. chanxt와 같습니다.

### 입력

| 묶음 | 내용 |
|---|---|
| Stack | 1층 도체 두께 / 2층 유전체(trace 아래, trace 두께, trace 위) / 3층 도체 두께, Dk, Df, 도전율 |
| Section 1, 2 | width, space, length. 2번 구간의 space, length는 `5:25:5`(시작:끝:간격)나 `5, 8, 12`처럼 입력 |
| Signal | data rate, VDDQ, rise time(0-100 %, 일정한 slew rate), 패턴(PRBS / V/A 회전), PRBS 차수(7, 9, 10, 11, 13, 15) |
| TX, RX | R과 C |
| Eye | eye height, Vref 시작 / 끝 / 간격, 목표 eye width(PASS / FAIL, 0이면 안 씀) |
| Run | 작업 폴더, 실행 명령, CPU 수, 동시 실행 수, 덱 옵션 |

**기본값은 자리만 채운 임시값**이니 실제 값으로 바꿔 쓰세요.

### 실행 명령

chanxt TDR 탭과 같은 `primesim_sub -spice -cpu {cpu} -i {deck}`이 기본이고,
목록에서 `hspice -mt {cpu} -i {deck} -o {base}`를 고르거나 직접 적을 수 있습니다.
`{deck}` `{deck_abs}` `{base}` `{dir}` `{cpu}`가 치환되고, case 폴더에서 실행됩니다.

* 완료 판정은 chanxt와 같은 방식입니다. submit 명령이 끝난 것으로 보지 않고, `.pt0` / `.lis`의 모든 출력이
  `.tran` 끝까지 왔고 파일이 더 바뀌지 않을 때 읽습니다.
* 끝났다는 문구가 데이터보다 먼저 보일 수 있어서, 문구가 나온 뒤에도 파일이 2분 동안 그대로일 때만 실패로 봅니다
  (aborted나 명령 실패는 20초). 실패로 표시한 case도 sweep이 끝날 때까지 계속 확인합니다. 그 뒤에 늦게 끝난 결과는
  *Read results in work dir*나 RUN으로 읽습니다. RUN도 완성된 결과가 있으면 지우지 않고 읽습니다.
* **덱이 바뀌지 않은 case는 다시 돌리지 않습니다.** Vref 범위, eye height, 목표값만 바꾸고 RUN하면 저장된 파형으로
  바로 다시 계산하고, 중간에 멈춘 sweep은 남은 case만 돕니다. 전부 다시 돌리려면 *Simulate again*을 켭니다.
* `hspice`를 찾을 수 없다고 나오면, 터미널에서 `which hspice`가 경로를 보여 주는 환경(module load 등을 한 뒤)에서
  툴을 띄우거나 *Command*에 전체 경로를 적습니다. Shell alias는 쓸 수 없습니다.
* *Stop*을 누르면 리포트를 만들지 않고 바로 멈춥니다. 그때까지의 결과로 리포트를 만들려면 *Read results in work dir*을 누릅니다.
* *Stop*은 여기서 띄운 명령만 끝냅니다. 이미 queue에 들어간 job은 직접 취소해야 합니다.

### 패턴

* **PRBS, own seed per DQ** (기본): 모든 DQ가 같은 차수의 PRBS 한 주기를 보내되 seed(시작 위치)가 서로 다릅니다.
  seed는 자동으로 정하고 *Pattern* 탭과 `setup.txt`에 나옵니다. 연속한 DQ 3개의 edge 조합은 모두 나오도록 골랐습니다.
  나머지 7개가 동시에 반대로 움직이는 경우는 PRBS11 이하에서는 나오지 않습니다.
* **V/A rotation**: 아래처럼 한 DQ만 V, 나머지는 모두 반전 A를 보냅니다. V는 PRBS나 직접 입력한 bit입니다.

예전 설정 파일의 `prbs7`, `prbs9`, `custom`은 V/A rotation으로 읽습니다.
패턴을 바꿔 같은 작업 폴더에서 RUN하면 전에 돌린 결과를 덮어씁니다. 둘 다 남기려면 작업 폴더를 나누세요.


A는 V의 반전이고, T 하나는 V 패턴 전체입니다. T0 뒤로는 DQ가 하나씩 돌아가며 나머지 전부와 반대로 움직입니다.

```
     T0 T1 T2 T3 ...
DQ0  V  V  A  A
DQ1  V  A  V  A
DQ2  V  A  A  V
```

### Eye 계산

* DQS는 이상적인 strobe로 봅니다. Jitter와 전원 noise는 들어 있지 않습니다.
* 시간 위상마다 모든 bit 중 가장 낮은 1과 가장 높은 0을 구합니다. `가장 낮은 1 >= Vref + height/2`이고
  `가장 높은 0 <= Vref - height/2`인 연속 구간의 길이가 eye width입니다.
* **Min EW**는 8개 DQ 중 최솟값이고, **best Vref**는 이 값이 가장 큰 Vref입니다(8 DQ 공통).
  DQ마다 자기 위상을 씁니다. DQ 사이 skew까지 넣은 값은 *one strobe for all DQ*로 따로 나옵니다.
* Best Vref가 sweep 범위의 끝이면 `*`로 표시합니다. 이때는 Vref 범위를 넓혀야 합니다.

### 결과 (작업 폴더)

* `report.html`: space x length 표. 칸을 누르면 그 case의 worst DQ eye와 Vref 곡선이 나옵니다.
  끌거나 Ctrl / Shift-클릭, 행·열 제목 클릭으로 여러 칸을 고르면 eye가 **같은 전압축**으로 나란히 나옵니다.
  GUI의 *Space x length* 탭도 같고, 고른 뒤 *Draw eyes of the selected cells*를 누릅니다.
  *Save them as HTML...*는 고른 eye를 표와 같은 순서(가로 space, 세로 length)로 놓은 페이지를 만듭니다.
  휠로 확대 / 축소, 끌어서 이동, eye를 더블클릭하면 그 eye만 크게 봅니다.
  length별로 목표를 만족하는 최소 space와, eye가 거의 포화되는 space도 나옵니다.
* `summary.csv`(case마다 한 줄), `matrix_*.csv`(space x length 표), `vref_sweep.csv`, `setup.txt`(시뮬레이션 설정 전체)
  GUI의 *Space x length* 탭에서 *Save table as CSV...*(지금 보는 표)와 *Save setup as TXT...*로 원하는 곳에 저장할 수도 있습니다.
* `s5um_l20mm/`처럼 case마다 폴더: `case.sp`, 시뮬레이터 출력, `waves.npz`(파형).
  기본 설정이면 case당 약 20 MB입니다. `waves.npz`만 남기고 지워도 다시 계산할 수 있습니다.

### 주파수 분석 (*Frequency* 탭)

Eye sweep을 돌린 뒤 같은 설정으로 *Run frequency analysis*를 누르면 case마다 짧은 시뮬레이션을 하나 더 돌립니다
(`<case>/freq/`, eye 결과는 그대로). DQ를 하나씩 0에서 1 V로 올린 응답을 FFT해서 주파수 응답을 얻습니다.

* **Eye circuit**: eye와 같은 TX / RX R//C를 붙인 상태의 신호와 crosstalk. Eye와 직접 이어지는 값입니다.
* **50 ohm**: 채널만 50 옴 기준으로 본 S21, S11, near-end / far-end crosstalk (나머지 DQ 전부의 power sum).
* **Lost to ISI / Lost to crosstalk**: 채널이 선형이므로 응답으로 eye를 다시 만들고, crosstalk을 뺀 eye와 비교해 나눕니다.
  둘의 합은 UI - *Rebuilt*입니다. *Rebuilt*가 *Eye width*와 3 % UI 넘게 다르면 *Note*에 나옵니다.
* **Eye width if only the crosstalk below a frequency existed**: 선이 떨어지는 대역의 crosstalk이 eye를 닫는 대역입니다.
* **r**: case들에 걸친 상관계수(-1 ~ 1). Space와 length가 같이 변하므로 상관이 곧 원인은 아닙니다.

`freq_summary.csv`와 `freq_curves/<case>.csv`도 씁니다. 창 없이는 `python -m eyesweep.cli settings.json --freq`.

### ADS와 비교 (*ADS check* 탭)

1. *Export for ADS*: `<작업 폴더>/ads/`에 `ads_setup.txt`(MLSUBSTRATE3, ML8CTL_C, 소스, Transient에 넣을 값),
   `bitseq.txt`(DQ별 VtBitSeq용 bit열), `dq*_pwl.csv`(같은 소스의 시간-전압 점)를 씁니다.
2. ADS에서 돌린 OUT 파형을 같은 폴더에 `s5um_l40mm.csv`처럼 저장합니다. 열은 `time, out1 ... out8`입니다.
3. *Compare ADS results*: ADS 파형도 eyesweep의 eye 계산에 넣어 EW, best Vref, worst DQ를 비교하고
   `compare.csv`를 씁니다. 줄을 누르면 두 eye와, 차이가 가장 큰 곳의 파형이 겹쳐 나옵니다.

두 파형의 시간 차이는 자동으로 맞춘 뒤 전압 차이를 구하고, 맞춘 값은 *ADS delay*에 나옵니다.
EW 차이가 3 % UI 이내면 `match`입니다. 창 없이는 `python -m eyesweep.cli settings.json --ads-export` / `--ads-compare`.

### 모델 범위

* 두 구간은 HSPICE 2D field solver로 만든 W-element입니다. 구간 사이는 pitch 변화 없이 바로 잇고, via와 bump는 없습니다.
* Trace 단면은 사각형이고 표면 거칠기는 없습니다. 유전체는 위아래가 같은 한 층입니다.
