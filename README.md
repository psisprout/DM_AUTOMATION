# DM_AUTOMATION

## chanxt - 채널 S-파라미터 IL / RL / NEXT / FEXT / Power-sum 크로스톡 분석

채널 모델(`.sNp`)을 읽어서 모든 net의 IL, RL, NEXT, FEXT, PSNEXT, PSFEXT를 계산합니다.
그리고 사용자가 정한 **시나리오(IN/OUT 방향)** 기준으로 victim 리시버에서의 power-sum
크로스톡과 aggressor별 기여도를 계산합니다. 보고 싶은 곡선만 골라서 HTML 그래프로 보거나,
특정 주파수 값을 CSV로 뽑을 수 있습니다.

```
.sNp (여러 모델) ─▶ 1 포트마다 Signal / Termination ─▶ 2 Signal 포트 IN/OUT ─▶ 3 Termination 포트 부하
                 ─▶ 계산 ─▶ 4 선택 (필터 · 매트릭스 · 성분 분해) ─▶ 5 HTML 그래프 / CSV
```

### 실행

```bash
python -m chanxt.gui                       # GUI
python -m chanxt.gui project.json          # 저장한 프로젝트 열기
python -m chanxt.cli project.json --html out.html --csv out.csv   # GUI 없이
```

필요한 것: **Python 3.8 이상**, `numpy`, Qt 바인딩 하나(PyQt5 / PyQt6 / PySide2 / PySide6).
BBS-SPARA 정합성 체크 툴(`sparabbs`)과 같은 구성입니다. HTML 그래프는 plotly.js를 툴 안에
포함해서 직접 생성하므로 **추가 pip 설치가 없고, 오프라인에서도** 열립니다. CLI는 Qt 없이 동작합니다.

---

### GUI 순서

1~3번 탭은 모두 같은 방식입니다. **포트를 고르고 → 버튼을 누릅니다.**

* **Search**에 이름 일부(`u1`), glob(`DQ*_SoC`), 정규식(`re:^U1_DQ`)을 넣고 Enter(또는 *Select matches*)를 누르면 맞는 포트가 모두 선택됩니다.
  *Add matches*는 지금 선택에 더하고, *Show matches only*는 맞는 포트만 보여줍니다.
* 표에서 **Ctrl/Shift-클릭**으로 직접 여러 개를 고를 수도 있습니다.
* Net 칸은 포트 이름에서 자동으로 나옵니다(`DQ0_SoC` → DQ0). 같은 net의 IN 포트와 OUT 포트를 짝짓는 데만 씁니다.
* 사용자는 **IN/OUT만** 정하면 됩니다. 계산(`S(victim OUT, aggressor IN)`의 power sum)에는 다른 정보가 필요 없고,
  시나리오마다 IN/OUT을 바꾸면 그대로 반영됩니다.
* 이름에 `_SoC` / `_DRAM` 같은 끝 토큰이 있으면 툴이 뒤에서 읽어서 각 기여분에 **NEXT**(같은 쪽 끝) / **FEXT**(반대쪽 끝) 라벨을 붙입니다.
  없으면 라벨만 **XT**로 나오고 값은 같습니다. 이 경우 시나리오와 무관한 기본 NEXT/FEXT/PSNEXT/PSFEXT 지표만 빠집니다.
* 끝 토큰은 SoC/DRAM이 아니어도 됩니다(`U1`, `U1100` …). 툴은 같은지 다른지만 비교합니다.
  이름에 핀 번호 같은 토큰이 섞여 있어도(`U1_A3_DQ0`, `DQ0_U1100_B7`, `A3_DQ0.U1`) 자동으로 찾습니다.
  몇 가지 값이 반복되는 토큰은 끝(refdes)으로 보고, 포트마다 바뀌는 토큰은 핀으로 보고 버립니다.
  무엇을 찾았는지는 *Port mapping...* 창에 `<side>_<pin>_<net>`처럼 표시됩니다.
* 이름으로 net을 못 뽑는 파일(`P1`, `P2` …)만 *Port mapping...* 창에서 채우면 됩니다(net 이름 붙여넣기, 위치로 채우기, 정규식).
* 같은 쪽 끝에 refdes가 여러 개면(SoC `U1` 옆에 커넥터 `J1` 포트가 같이 잡힌 경우 등) side alias `J1=U1`로 묶어 주세요.

**1 · Ports: signal / termination** - 모델(`.sNp`)을 추가하고, 포트를 골라 **Signal** 또는 **Termination**을 누릅니다.
VDD/VSS/VCC/GND/PWR/VREF, NC/UNUSED/DUMMY가 들어간 포트는 처음부터 Termination이고, 나머지는 Signal입니다.

**2 · Signal IN/OUT** - Signal 포트만 나옵니다. 위에서 시나리오를 고르고, 포트를 골라 **IN / OUT / Neither**를 누릅니다.
표에는 시나리오마다 열이 하나씩 있어서 WRITE와 READ를 나란히 볼 수 있습니다.

* 모델을 처음 추가하면 `DEFAULT` 시나리오가 생깁니다(이름에 끝 토큰이 있으면 첫 쪽 = IN, 나머지 = OUT). 손대기 전까지는 포트 역할이 바뀌면 따라서 다시 채워집니다.
* *LPDDR5X preset...*: WRITE / READ와 속도를 한 번에 채웁니다.
  * WRITE: SoC가 DQ, DM, CA, CS, CK, WCK를 구동하고, DRAM이 RDQS를 구동합니다.
  * READ: DRAM이 DQ, DM, RDQS를 구동하고, SoC가 CA, CS, CK, WCK를 구동합니다.
* 같은 net의 IN 포트가 victim의 드라이버, OUT 포트가 리시버입니다.
  IN이 없는 net은 그 시나리오에서 쉬는(quiet) net이고, 표 아래에 확인 결과(OUT만 있음, IN이 둘 등)가 나옵니다.
* **Multi-drop**(3개 이상 side가 있는 net이 있을 때만 보임): IN도 OUT도 아닌 drop 포트에 걸 부하를 시나리오별로 정합니다. 예를 들어 rank1은 Open입니다.
* **Speed**: 기본 Gbps 하나를 정하고, CA처럼 다른 net 묶음만 따로 줍니다. Nyquist = Gbps / 2 (NRZ).
  LP5X preset은 CA, CK = DQ/4, CS = DQ/8로 둡니다.
* *Compute*로 계산합니다. 4/5번 탭을 열 때 설정이 바뀌었으면 자동으로 다시 계산합니다.

**3 · Termination** - Termination 포트만 나옵니다. 포트를 골라 부하를 정하고 **Apply**를 누릅니다.

| 종류 | 의미 |
|---|---|
| Z0 | 기준 임피던스로 종단 (포트 제거) |
| Short | GND에 단락 |
| Open | 개방 |
| R / L / C | 해당 소자로 종단 (값은 `40`, `1p`, `2.2n`, `1meg` 형식) |
| R + C 직렬, R ∥ C | RC 조합 |

* 기본값: VDD/VSS/… = Short, NC/UNUSED/… = Open, 그 밖에 Termination으로 바꾼 포트 = Z0.
  *Back to default*로 되돌립니다.
* 계산식은 `S' = S_KK + S_KT Γ (I − S_TT Γ)⁻¹ S_TK`입니다. C와 L은 주파수마다 Γ를 다시 계산합니다.

**4 · Select** - 곡선을 하나씩 고르지 않고 **조건으로** 고릅니다.

* 차원별 체크: 모델 × 시나리오(basic 포함) × 지표 × 관측 위치 × victim 그룹 × victim 태그,
  그리고 victim 이름(glob `DQ[0-3]`, `RDQS*` 또는 `re:정규식`).
* 개별 aggressor 곡선(NEXT, FEXT, 시나리오 XT)은 수가 많으므로 아래 방식으로 줄입니다.
  * victim마다 **최악 K개**
  * **dB 임계값** 이상
  * 전부
  * 없음(매트릭스에서만 선택)
  * aggressor 그룹과 이름 필터도 함께 걸 수 있습니다.
* **Preview**: 선택 결과입니다. 지표별로 묶고 그 안에서 Nyquist 최악값 순으로 정렬합니다(IL은 낮은 값이 나쁨).
  체크를 끄면 그 곡선이 빠집니다.
* **Crosstalk matrix**: victim(행) × aggressor(열) 히트맵입니다. 값은 victim Nyquist 기준 dB입니다.
  셀을 체크해 추가하고, 행/열 헤더 클릭으로 한 줄을 통째로 켜고 끕니다.
* **Scenario breakdown**: victim 하나의 시나리오 PSXT를 aggressor별(또는 그룹별) 값, power 기여율 %,
  누적 %로 보여줍니다. 상위 K개나 체크한 행을 그래프 선택에 추가할 수 있습니다.
* 선택 조건은 **프리셋**으로 프로젝트에 저장됩니다. 마지막 선택도 자동 저장됩니다.
* 고른 곡선은 모델과 무관한 키로 저장됩니다. 그래서 한 번 고르면 선택된 모든 모델에서 같은 곡선이 나와 겹쳐 그려집니다.

**5 · Output**

* **HTML 리포트**(파일 하나로 공유 가능)
  * *Separate graphs per*: 지표 / 모델 / victim / 위치 중 체크한 차원으로 그래프를 나누고, 나머지는 겹쳐 그립니다.
  * 같은 곡선은 같은 색이고, **모델은 선 스타일**(실선, 점선 …)로 구분합니다.
  * 페이지 안 검색창: 단어 AND 검색, 또는 `/정규식/`.
  * 모델과 지표 on/off, 열 수 / 높이, Nyquist 표시선을 조정할 수 있습니다.
  * 범례를 클릭하면 같은 곡선의 모든 모델이 함께 숨겨집니다.
  * 화면 밖 그래프는 그리지 않아서 그래프가 많아도 무겁지 않습니다.
* **값 추출**: 주파수를 여러 개 입력(`2.67, 5.33, 800MHz`)하고 *각 곡선의 Nyquist* 열을 넣을 수 있습니다.
  데이터 사이 값은 dB 곡선을 선형 보간하고, 범위 밖은 빈칸입니다. CSV는 Excel에서 바로 열립니다(UTF-8 BOM).

---

### 지표 정의

`@X`는 victim을 위치 X의 포트에서 본 값, `←`는 aggressor, `@Y`는 aggressor가 구동되는 위치입니다.

| 이름 | 정의 |
|---|---|
| `IL \| DQ3 SoC→DRAM` | S(DQ3@DRAM, DQ3@SoC) |
| `RL@SoC \| DQ3` | S(DQ3@SoC, DQ3@SoC) |
| `NEXT@SoC \| DQ3 ← DQ2` | S(DQ3@SoC, DQ2@SoC) |
| `FEXT@DRAM \| DQ3 ← DQ2@SoC` | S(DQ3@DRAM, DQ2@SoC) |
| `PSNEXT@SoC \| DQ3` | 10·log10 Σ\|NEXT\|² (범위 안 aggressor) |
| `PSFEXT@DRAM \| DQ3` | 10·log10 Σ\|FEXT\|² (위치가 3개 이상이면 `PSFEXT@DRAM1←SoC`처럼 구동 위치별) |
| `WRITE XT@DRAM \| DQ3 ← RDQS0_t (NEXT)` | S(DQ3_OUT, RDQS0_t_IN): aggressor IN이 victim OUT과 같은 위치면 NEXT, 아니면 FEXT |
| `WRITE PSXT@DRAM \| DQ3` | 시나리오 기여도 전체의 power sum |
| `WRITE PSNEXT@DRAM \| DQ3`, `WRITE PSFEXT@…` | 그중 NEXT 부분, FEXT 부분 |
| `WRITE PSXT@DRAM \| DQ3 ← [CA] (FEXT)` | aggressor 그룹 하나의 power sum |
| `WRITE IL \| DQ3 SoC→DRAM`, `WRITE RL@…` | 시나리오 터미네이션 기준 IN→OUT IL, IN/OUT 포트 RL |

기본 지표는 **양쪽(모든 위치) 기준**을 다 계산합니다. 차동 신호(`_t/_c`)는 각각 single-ended net으로 다룹니다.

### CLI

```bash
python -m chanxt.cli project.json --preset "Byte0 WRITE" --list
python -m chanxt.cli project.json --html out.html --split metric,model
python -m chanxt.cli project.json --csv vals.csv --freqs "2.67, 5.33 GHz"
python -m chanxt.cli project.json --model revB=/path/new_revB.s96p --html cmp.html
```

선택은 `--preset`, 없으면 GUI에서 마지막으로 쓴 선택, 그것도 없으면 기본 보기(IL / RL / PS*)를 씁니다.

### 프로젝트 파일 (JSON)

모델 경로(같은 폴더 아래면 상대 경로), 포트 이름과 net/side, 포트별 역할(Signal/Termination)과 부하,
시나리오별 포트 IN/OUT과 multi-drop 부하, 속도, 선택 프리셋, 출력 옵션이 모두 들어갑니다.
설정은 포트 이름 기준이라, 이름이 같은 다른 버전 모델을 추가하면 그대로 적용됩니다.
같은 보드의 다른 버전 파일에는 *Add .sNp*로 모델만 추가하면 같은 설정이 그대로 적용됩니다.

### 구조

```
chanxt/
  touchstone.py   Touchstone v1/v2 읽기(큰 파일은 청크 단위 numpy 변환)/쓰기
  project.py      프로젝트 설정: 포트별 역할·부하·IN/OUT, 이름 → net/side, LP5X preset
  terminate.py    터미네이션 Γ와 포트 축소 (|S|²을 float32로 보관)
  analysis.py     곡선 카탈로그(Key), 곡선, Nyquist 값, 라벨
  select.py       필터, 최악 K / 임계값, 매트릭스, 성분 분해
  export.py       HTML 리포트, CSV
  workflow.py     모델 로드/매핑 (CLI와 GUI 공통)
  cli.py          GUI 없는 실행
  web/            report_template.html, plotly.min.js (v2.35.3, MIT)
  gui/            qtcompat.py (sparabbs와 동일), widgets.py, app.py
tests/
  make_fixtures.py  RLC 래더 + 결합 C로 만든 LP5X 유사 채널, multi-drop 채널
  test_engine.py    엔진 테스트 (터미네이션은 독립적인 nodal 해석과 비교)
  test_gui.py       offscreen Qt로 GUI 전체 흐름
  test_compat.py    Python 3.8에서 안 되는 문법/API 검사
```

### 테스트

```bash
python tests/make_fixtures.py
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .
sh tests/run_on_py38.sh        # Python 3.8 환경을 만들어 전체 실행
```

Python 3.8.20 + numpy 1.24.4 + PyQt5 5.15.11에서 검증했습니다.

### 알아둘 점

* 모든 지표가 크기(dB)라서, 터미네이션을 적용한 네트워크는 |S|²(float32)만 보관합니다. 위상은 보지 않습니다.
* Nyquist는 NRZ 기준(Gbps / 2)입니다. PAM4 등은 Gbps 칸에 등가 값을 넣어 주세요.
* 너무 작은 값은 −300 dB로 잘라서 표시합니다.
* 메모리: 원본 S(complex128)에 터미네이션 조합마다 |S|² 한 벌이 더 필요합니다.
  96포트 × 1000포인트 기준 원본이 약 150 MB이고, 시나리오 하나당 약 40 MB 이하입니다.
