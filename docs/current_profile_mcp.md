# current profile MCP — 전류 파형을 말로 다루는 도구

사내 AI agent(opencode)에게 "이 csv랑 pwl 불러서 시간 2배로 늘리고 더한 다음 평균 알려줘"처럼 말하면,
전류 파형(current profile)을 불러오고, 더하고, 빼고, 늘리고, 반복하고, 정렬하고, 통계를 내 주는 MCP tool 모음입니다.
`MCP_tool_addition.md` 가이드의 구조(MCP.py + scripts/)를 그대로 따릅니다.

지원 파일: **CSV / TXT 표**, **HSPICE PWL** (넷리스트, `+` 이어쓰기, `.DATA` 기반 PWL, PWL 값만 있는 파일).

---

## 1. 무엇을 할 수 있나

| 하고 싶은 말 | 쓰이는 tool |
|---|---|
| "/data/a.csv 불러와줘", "/sim/load.sp의 Iload PWL 불러와줘" | `load_current_profile` |
| "지금 뭐 불러와 있어?" | `list_current_profiles` |
| "평균/피크/RMS/전하량", "active 평균, idle 평균, duty", "burst 몇 개, 주기", "1ms 구간 최대 평균", "3.8V 기준 전력" | `analyze_current_profile` |
| "시간 2배", "전류 1.5배", "+2mA", "10번 반복", "10ms 주기로 5번", "1~3ms만 잘라줘", "100us 밀어줘", "1us로 리샘플링", "노이즈 줄여줘", "5us 밀고 t=0에 0 찍어줘"(점 추가) | `transform_current_profile` |
| "A+B", "A−B", "0.5A+B", "두 측정 평균", "A 다음에 B 이어 붙여" | `combine_current_profiles` |
| "두 파형 켜지는 부분(di/dt 큰 곳) 맞춰줘" | `align_current_profiles` |
| "그려줘", "겹쳐서 보여줘", "1~2ms 확대", "작업공간 거 다 넣고 골라 보게 해줘" | `plot_current_profiles` (인터랙티브 HTML) |
| "/data/out.csv로 저장", "HSPICE에 넣게 /sim/load.inc로 저장" | `export_current_profile` |
| "이거 지워줘" | `delete_current_profiles` |

### 작업공간(workspace)

```
사용자 파일 ──load──▶ [작업공간: 이름으로 저장]  ──transform/combine/align──▶ [새 이름으로 저장]
                         idle, burst,                    burst_ts2, idle+burst_ts2,
                         meas, sim                       sim_aligned ...
                                    ──analyze/plot──▶ 숫자/그래프
                                    ──export──▶ 사용자 파일 (csv/txt/pwl/HSPICE .inc)
```

- 파형 데이터는 LLM을 거치지 않습니다. LLM은 이름과 요약 숫자만 주고받습니다.
- 모든 연산은 **새 이름**을 만들고 원본은 그대로입니다.
- 경로를 묻는 것은 **불러올 때**와 **파일로 저장할 때**뿐입니다.
- **작업공간 위치: opencode를 실행한 폴더 아래 `cp_workspace/`** (홈 디렉토리를 쓰지 않음).
  - 정확히는 MCP 서버가 시작된 폴더 기준입니다. opencode는 실행한 폴더에서 MCP 서버를 띄웁니다.
  - 다른 곳에 두려면 환경변수 `CP_WORKSPACE`를 씁니다. 상대경로면 그 시작 폴더 기준입니다.
  - 실제 위치는 load / list 결과의 `workspace`에 항상 나옵니다.
  - 그래프(`cp_workspace/plots/*.html`)도 이 안에 생깁니다.
- 파형 하나는 `이름.npz` 파일 하나입니다 (10만 점 ≈ 1.6 MB).

---

## 2. 설치 (VWP Linux)

```bash
cd /용량_큰_곳
git clone <이 저장소> DM_AUTOMATION
cd DM_AUTOMATION
python3 --version                       # 3.10 이상 (mcp 패키지 요구사항)
python3 -m pip install -r requirements.txt
```

홈 용량이 작으면 `pip install --user` 대신 용량 큰 곳에 가상환경을 만들어 설치하세요.

```bash
python3 -m venv /용량_큰_곳/cp_venv
/용량_큰_곳/cp_venv/bin/pip install -r requirements.txt
```

### 단독 확인 (가이드 3장, 5장)

```bash
python3 -c "import MCP" && echo OK                     # 문법/패키지 확인
python3 tests/samples.py /tmp/cp_samples                # 샘플 파일 생성 (CSV/TXT/HSPICE PWL 여러 모양)
cd scripts
python3 current_profile.py load --path=/tmp/cp_samples/test.sp --current-col=Iload --name=sim
python3 current_profile.py analyze --name=sim
cd ..
python3 test_mcp.py 2>/dev/null                         # MCP 서버에 직접 붙어서 시나리오 실행
python3 test_mcp.py /절대경로/내파일.csv 2>/dev/null       # 내 파일로 확인
python3 -m pip install pytest && python3 -m pytest -q tests   # 전체 자동 테스트
```

---

## 3. opencode에 연결

프로젝트 폴더의 `opencode.json` 또는 전역 설정 `~/.config/opencode/opencode.json`에 추가합니다
(예시: `opencode.example.json`).

```json
{
  "$schema": "https://opencode.ai/config.json",
  "mcp": {
    "current-profile": {
      "type": "local",
      "command": ["/절대경로/python3", "/절대경로/DM_AUTOMATION/MCP.py"],
      "enabled": true
    }
  }
}
```

- `command`의 python은 2장에서 패키지를 설치한 그 python(가상환경이면 `cp_venv/bin/python`)이어야 합니다.
- 작업공간을 특정 폴더로 고정하려면 `"environment": {"CP_WORKSPACE": "/절대경로/폴더"}`를 추가합니다.
- 스크립트 실행 제한 시간(기본 300초 = 5분)은 `"environment": {"MCP_SCRIPT_TIMEOUT_SEC": "600"}`처럼 바꿀 수 있습니다.
- opencode 쪽에도 MCP 호출 제한 시간이 있을 수 있습니다. MCP 서버 쪽 제한을 늘렸는데도 일정 시간(예: 60초)에서 끊기면,
  opencode 설정의 MCP 서버 항목에 제한 시간 옵션(버전에 따라 `timeout` 등)이 있는지 사내 opencode 문서에서 확인하세요.
- 설정 키 이름은 opencode 버전에 따라 다를 수 있습니다. 사내 opencode 문서의 MCP(local) 항목과 맞춰 보세요.
- `MCP.py`를 고친 뒤에는 opencode를 재시작해야 반영됩니다. `scripts/` 안의 코드만 고쳤으면 재시작이 필요 없습니다.

### 기존 MCP.py에 합치고 싶다면

1. `scripts/current_profile.py`와 `scripts/cplib/` 폴더를 사내 `scripts/`에 복사
2. `MCP.py`의 **"3. TOOL 정의 — current profile"** 구역과 `opt()` 함수를 복사
3. `run_script()`가 스크립트를 실행할 때 환경변수 `CP_WORKSPACE`(작업공간 절대경로)를 넘기도록
   이 저장소 `MCP.py`의 `CP_WORKSPACE`/`env = ...` 부분도 함께 반영

---

## 4. 대화 예시

```
나: /data/meas/boot_idle.csv 랑 /sim/load.sp 불러와줘
AI: (load) meas = boot_idle.csv의 'I(mA)' 열, 10 ms, 평균 3.2 mA …
    (load) load.sp에는 PWL 소스가 Iload, Iaux 두 개 있습니다. 어느 것을 불러올까요?
나: Iload
AI: (load current_col=Iload) sim = Iload, 100,000점 PWL, 0~100 us …
나: sim을 시간 2배로 늘리고 5번 반복해서 meas에 더해줘
AI: (transform: time_scale=2, repeat=5 → sim_ts2_rep5) (combine: meas + sim_ts2_rep5) …
나: active 평균이랑 idle 평균은?
AI: (analyze) active 평균 101 mA (비율 15 %), idle 평균 1.1 mA, 기준 50.6 mA(자동) …
나: 측정 파형이랑 시뮬 파형 켜지는 부분 맞춰서 차이 보여줘
AI: (align ref=meas targets=[sim]) → sim_aligned (이동 +12.3 us) (combine meas − sim_aligned) (plot)
나: 결과 HSPICE에 넣게 /sim/diff.inc로 저장해줘
AI: (export) /sim/diff.inc 저장. .include 후 X1 vdd 0 CP_meas_sim_aligned 처럼 쓰세요.
```

---

## 5. 그래프 (인터랙티브 HTML)

`plot_current_profiles`는 브라우저로 여는 `.html` 파일 하나를 만듭니다.
- 데이터와 프로그램이 파일 안에 다 들어 있어서 인터넷 없이 Firefox/Chrome으로 열립니다 (`firefox 파일경로.html`).
- 그 파일만 다른 사람에게 보내도 그대로 열립니다.

- 화면은 파형 뷰어(SX WaveView 비슷)처럼 **왼쪽 신호 목록 · 가운데 패널들(창마다 탭) · 오른쪽 정보창**으로 되어 있습니다.

### 화면 구성

| 부분 | 내용 |
|---|---|
| 신호 목록 (왼쪽) | 불러온 파일과 그 안의 신호 (파일별 트리). 클릭 = 고르기, Ctrl+클릭 = 여러 개, Shift+클릭 = 범위, 파일 이름 클릭 = 그 파일 신호 전부. 검색칸에 이름 일부나 `*vdd*` 같은 패턴. 더블클릭 / Enter = 지금 패널에 추가. 위 버튼: '지금 패널에' / '새 패널' / '신호마다'. 앞의 점 = 지금 창에 그려진 색 |
| 패널 (가운데) | 세로로 쌓인 그래프. 패널마다 Y축이 따로이고 시간축은 같이 움직임. 왼쪽 이름 칸에 신호 이름과 마우스 위치의 값. 제목 더블클릭 = 이름 바꾸기 (비우면 자동 이름 '패널 N'), ▾ = 접기, ⤢ = 이 패널만 크게, × = 삭제, 우클릭 = 메뉴. 패널 경계선을 끌면 높이 조절 (더블클릭 = 높이 맞춤), 이름 칸 너비도 끌어서 조절 |
| 창 (탭) | 창마다 패널 구성과 시간 범위가 따로. + = 새 창, 탭 더블클릭 = 이름 바꾸기, × 또는 가운데 클릭 = 닫기, 탭 끌기 = 순서, 우클릭 = 복제 등 |
| 정보창 (오른쪽) | 보이는 구간 표(패널별), 커서 표, 이동평균 표, 축 범위 입력. '정보창' 버튼으로 숨기기, 경계를 끌어 너비 조절 |

### 끌어다 놓기

| 무엇을 | 어디에 놓으면 | 결과 |
|---|---|---|
| 신호 목록의 신호 (여러 개 골라서) | 패널 위 | 그 패널에 겹쳐 그림 (이미 있는 신호는 건너뜀) |
| 〃 | 패널 사이 경계선 / 맨 아래 '＋ 새 패널' | 그 자리에 새 패널 하나 |
| 〃 | '＋ 신호마다 새 패널' (끄는 중에만 보임) | 신호마다 새 패널 |
| 〃 | 창 탭 / 탭 줄의 빈 곳이나 + | 그 창에 새 패널 / 새 창 |
| 패널 이름 칸의 신호 (Ctrl/Shift로 여러 개) | 다른 패널 | 옮기기. Ctrl을 누른 채 놓으면 복사. 다 옮겨서 빈 패널은 저절로 정리 |
| 〃 | 같은 패널 안 다른 줄 | 순서 바꾸기 (위에 있을수록 그래프에서 위에 그려짐. 대화에서는 names에 먼저 쓴 파형이 위) |
| 패널 제목줄 | 다른 패널의 위/아래 절반 / 다른 창 탭 | 순서 바꾸기 / 그 창으로 옮기기 (Ctrl = 복제) |
| 파일 (파일 탐색기에서) | 패널 / 빈 곳 / 신호 목록 | 그 패널에 / 새 패널에 / 목록에만 |

- 끄는 동안 놓일 자리가 파란 선·테두리로 표시되고, 탭 위에 잠깐 머물면 그 창으로 넘어갑니다.
- 놓은 뒤에는 화면 아래에 결과가 잠깐 뜨고, **Ctrl+Z**로 바로 되돌릴 수 있습니다 (Ctrl+Y = 다시 하기).

### 그래프 조작

| 하고 싶은 것 | 방법 |
|---|---|
| 확대 / 축소 | 마우스 휠 = 시간축, Shift+휠 = 그 패널 Y축, '영역 확대' 도구로 드래그 (가로로만 끌면 시간축만, 대각선이면 그 패널 X·Y) |
| 이동 | '이동' 도구로 드래그, Space 누른 채 드래그, 가운데 버튼 드래그, ← → 키 |
| 보기 되돌리기 | 더블클릭 / F / 0 키 = 전체 보기, Backspace = 이전 보기, Y 키 = 지금 패널 Y축 고정/자동 |
| 한 패널로 / 신호마다 패널 | 위쪽 버튼 또는 O / S 키. 이름 칸에서 고른 신호가 있으면 그 신호만, 없으면 전부. '+ 패널'(I 키) = 빈 패널, '높이 맞춤' = 패널 높이를 같게 |
| 값 읽기 | 마우스를 올리면 이름 칸에 그 시각의 값, 그래프 옆에 값 상자 |
| 신호 고르기 | 그래프의 선을 클릭하거나 이름 칸 클릭 (Ctrl/Shift = 여러 개). Delete = 패널에서 빼기, F2 = 이름 바꾸기, ● = 숨기기, 색 막대 클릭 = 색 바꾸기 (선은 기본이 실선, 색 16개. 우클릭 → '점선으로'/'실선으로', 패널 우클릭 → '이 패널 모두 실선으로'), 우클릭 = 메뉴 (이것만 보이기, 새 패널·새 창으로 옮기기/복사 등) |
| 구간 통계 | '보이는 구간' 표 = 지금 화면 구간의 평균(시간가중)·최대·최소·피크-피크 (확대할 때마다 다시 계산, 패널별로 묶어 보여 줌) |
| 커서 | '커서 A/B' 도구로 클릭, 또는 그래프 위에서 A / B 키 → Δt, 주파수, A–B 사이 평균·최대·최소. 'A–B 확대' 버튼. Esc = 지우기 |
| 커서 옮기기·고정 | 커서 선을 마우스로 끌어서 옮김. 오른쪽 '커서' 칸에 시각(`10us`, `1.5ms` …)을 넣고 Enter = 그 시각으로 (화면 밖이면 그쪽으로 이동), Δt 칸 = B를 A + Δt로. 커서를 클릭해 고르면 ← → 키로 1픽셀(Shift = 10픽셀)씩. '고정'을 누르면 클릭·끌기·키로는 안 움직이고 '지우기'에도 남음 (입력칸으로는 바꿀 수 있음) |
| 측정 커서 (캡처용) | '측정 커서' 도구로 클릭 또는 그래프 위에서 V 키 → 그 시각 세로선과 각 파형 값(이동평균 포함)이 그래프 안에 고정 표시되어 PNG 저장·화면 캡처에 찍힘. A/B 커서를 놓으면 Δt와 A–B 평균도 그래프 안에 표시 |
| 이동평균 | 위쪽 '이동평균' 칸에 창 길이(10us, 1ms …) 입력 → 신호마다 원본보다 진한 색 굵은 선(바탕색 테두리). 원본은 흐리게/그대로/숨김 선택. M 키 = 켜기/끄기. 오른쪽 표에 보이는 구간의 이동평균 최대·최소와 그 시각. 선 색은 우클릭 메뉴에서 따로 바꿈 |
| 축 범위 | 오른쪽 '축 범위'에 X·Y 최소/최대 입력 (`0`, `50us`, `200mA` …, 단위 없으면 지금 축 단위) → 적용. X는 창 전체, Y는 지금 패널(파란 줄). 'X 자동'/'Y 자동'으로 되돌림. 대화에서는 y_min/y_max, t_start/t_end |
| 파일 열기 | 위쪽 '파일 열기' 또는 파일을 끌어다 놓기 (여러 개 가능). CSV/TXT 표(시간 + 값 열 여러 개 → 열마다 신호), HSPICE PWL(넷리스트·`+` 이어쓰기·`.DATA`), ADS 출력(`10 nsec`, `1.2 mA`처럼 값에 단위)을 브라우저 안에서 바로 읽음. 신호가 8개 이하인 파일은 파일마다 패널 하나에 바로 그리고, 더 많으면 목록에만 넣음. 목록의 × = 파일 닫기. 파형 없이 시작하려면 저장소의 `current_profile_viewer.html`을 열거나 `python3 scripts/current_profile.py viewer --output=…`로 만듦 |
| 기타 | 다크 모드, PNG 저장(지금 창의 패널·이름·값·측정 커서가 그대로), 도움말(단축키 전체). 패널 너비·테마 같은 화면 설정은 브라우저가 기억함 |

- 확대할 때마다 그 구간의 원래 점으로 다시 그립니다. 화면 한 칸에 점이 여러 개면 최소·최대를 모두 그려서 spike가 사라지지 않습니다.
- 파형 하나에 100만 점까지(전체 400만 점까지) 그대로 넣습니다.
  - 그보다 많으면 구간별 최소·최대 점만 남겨 줄이고, 목록에 그렇게 표시됩니다.
  - 자세히 봐야 하는 구간이 있으면 `t_start/t_end`를 지정해 다시 그리면 그 구간은 원래 점으로 들어갑니다.
  - 1천만 점 파형 기준으로 HTML이 약 14 MB이고, 여는 데 1초 정도 걸립니다.
- 처음 화면은 그릴 파형을 한 패널에 겹쳐서 보여 줍니다. "나눠서 보여줘"라고 하면(`separate`) 파형마다 패널 하나씩 열립니다.
- "작업공간에 있는 거 다 넣어줘"라고 하면(`all_profiles`) 다른 파형도 같은 파일의 왼쪽 신호 목록에 넣어 둡니다. 처음엔 그리지 않고, 목록에서 패널로 끌어다 놓거나 더블클릭하면 그려집니다 (HTML 한 파일에 최대 64개).
- "50us 이동평균도 같이 그려줘"라고 하면 이동평균 선을 켠 상태로 열립니다 (`moving_average`). 열고 나서 창 길이를 바꾸면 바로 다시 그려집니다.
  - 이동평균은 각 시각을 가운데 두고 앞뒤로 창의 절반씩 시간가중 평균한 값입니다. 파형 끝에서는 데이터가 있는 구간만 평균합니다.
  - 표의 최대·최소는 `analyze`의 `window`(구간 최대 평균)와 같은 값입니다. 표의 시각은 창의 가운데 시각입니다.
- 그림 한 장이 필요하면 저장 경로를 `.png`/`.svg`/`.pdf`로 주면 됩니다 (matplotlib 필요).

---

## 6. 읽을 수 있는 파일

### CSV / TXT 표

- 구분자 자동 판별: 쉼표, 탭, 공백 정렬, 세미콜론(+소수점 쉼표 `0,001;1,5`), `|`
- 머리말: 앞쪽 메타데이터 줄, `#` `;` `%` `*` 주석 줄, 열 이름 줄, 단위만 있는 줄(`second, Ampere`, `(us), (mA)`)
- 단위 표기: `Time (ms)`, `I[mA]`, `Time/us`, `current_mA` 등. 표기가 없으면 초, A로 가정하고 warnings에 남깁니다.
- 숫자: `1.5e-9`, 그리고 HSPICE 배율 표기 `1.5n`, `2.3m`, `10meg`, `12a`
  - 배율 표기는 대소문자를 구분하지 않습니다 (HSPICE와 같음).
  - `M`은 milli이고, mega는 `MEG` 또는 `X`입니다.
  - `A`는 atto(1e-18)입니다. 단위 글자가 아니라 배율로 읽으니, `5A`는 5암페어가 아니라 5e-18입니다.
- 시간 열이 없는 1열 데이터: `Sample interval`, `XInc`, `Increment`, `Sample Rate`, `fs` 같은 메타데이터에서
  간격을 찾고, 없으면 dt를 되묻습니다.
- 스코프 CSV(Tektronix, Keysight, Rigol, LeCroy, PicoScope), HSPICE `.print` 표(`.lis`), LTspice/ngspice 텍스트 출력,
  Cadence ViVA CSV도 이 규칙으로 읽힙니다.
- 인코딩: UTF-8 / UTF-8 BOM / UTF-16 / CP949. `.gz` 압축본도 그대로 읽습니다.

### HSPICE PWL

```spice
* 넷리스트 안의 PWL 소스 (여러 개면 어느 것인지 되묻습니다. V 소스는 전압이라 되묻습니다)
Iload vdd 0 PWL(0 1m 200u 1m   $ 주석
+ 201u 100m 500u 100m
+ 501u 1m 999u 1m) TD=10u R

* 데이터 기반 PWL (.DATA 블록)
I2 vdd 0 PWL(TIME, cur)
.DATA stim TIME cur
0 1m
1n 1.2m
.ENDDATA
```

- `+` 이어쓰기, `*` 주석 줄, `$` 줄 끝 주석, 쉼표/괄호 구분, `TD=`(그만큼 늦춤), `R`(반복 표시는 무시하고 한 주기만 — 반복은 `transform`의 repeat 사용)
- 넷리스트 없이 `PWL(` + `+ t v` 줄만 있거나 `t v` 쌍만 있는 파일(`.pwl`)도 읽습니다.
- 확장자 `.sp .spi .cir .net .inc .lib .hsp .pwl` 또는 내용에 `I… PWL(`가 있으면 PWL로 판단합니다.
- `.PARAM` 변수나 `'수식'`이 들어간 PWL은 숫자로 풀어 쓴 파일이 필요합니다 (어느 값인지 알려줍니다).

### 데이터 묶음(block) 규칙

시간이 **그 구간의 시작 근처로 되돌아갈 때만** 파일을 여러 묶음으로 나눕니다. 여러 번의 측정, 스코프 세그먼트, sweep,
LTspice `.step`처럼 한 파일에 여러 실행 결과가 이어진 경우입니다.

- 나뉘면 각 묶음의 점 개수와 시간 범위를 보여주며 고르라고 되묻습니다.
  - 번호: 그 묶음만 불러옵니다.
  - `all`: 묶음마다 따로 불러옵니다.
  - `concat`: 시간순으로 이어 붙여 하나로 만듭니다.
- 시간이 **처음 근처까지는 아니고 조금** 뒤로 돌아가는 경우는 나누지 않습니다.
  - 예: timestep을 되돌려 다시 계산한 점이 같이 출력된 경우, 구간이 겹치게 추출된 경우, 출력 반올림
  - 겹친 구간은 **나중에 나온 값**을 쓰고, 그 값에 덮인 앞쪽 점은 버립니다.
  - 몇 곳에서 몇 점을 버렸는지 warnings에 남깁니다.
  - PWL 파일도 같은 방식으로 정리합니다. 원본 PWL은 HSPICE에서 오류가 날 수 있으니, 정리된 파형이 필요하면 export로 다시 저장하세요.

### 원본과 같은 양식으로 저장 (`keep_source_format`)

"원본이랑 같은 양식으로 저장해줘"라고 하면 원본 파일을 틀로 써서 **파형 점 부분만** 바꿉니다.
- HSPICE 넷리스트: subckt 이름·포트, 소스 이름·노드, 다른 소자·문장, 주석, `TD=` 같은 옵션, `+` 이어쓰기 모양,
  한 줄당 점 개수, 구분자(공백/쉼표), 숫자 표기(`5u 1.2m` 또는 `5e-06`)가 원본 그대로입니다. `.DATA` 기반 PWL은 `.DATA` 값 줄만 바뀝니다.
- CSV/TXT: 앞쪽 메타데이터·헤더 줄, 구분자, 단위(예: us, mA), 숫자 표기가 원본 그대로입니다.
- 불러온 원본 파일을 자동으로 씁니다 (transform/align/combine 결과도 원본 정보를 이어받음). 다른 파일을 틀로 쓰려면 `template_path`.
- 이 옵션 없이 `.inc`로 저장하면 `CP_이름` subckt를 새로 만드는 형식입니다.

### 점 추가 (`add_points`)

"5us 밀고 t=0에 0을 찍어서 0~5us는 선형으로 올라가게"처럼 특정 점을 넣고 싶을 때 씁니다.
- 점은 `'시각,전류'`로 씁니다 (예: `0,0`, `5us,1mA`).
- 보간 없이 그 점 하나만 시간 순서 자리에 들어가고 기존 점은 그대로입니다.
- 시간 이동 등 다른 변환을 모두 한 뒤 마지막에 넣습니다. 그래서 위 예는 한 번에 됩니다: 이동 → (0, 0) 추가.
- 같은 시각에 이미 점이 있으면 그 점의 값만 바꿉니다. 원본 점 그대로인 파형에서도 기존 점은 건드리지 않습니다.

### 원본 점을 그대로 두기 (`keep_original_points`)

"원본 포인트는 건드리지 말고 배율만 바꿔서 다시 저장"처럼 점을 보존하고 싶으면 이 옵션으로 불러옵니다.
에이전트에게 "원본 점 그대로 불러와줘"라고 말하면 됩니다.

- 불러올 때 아무것도 고치지 않습니다: 역행 정리, 같은 시각 점 보정, 균일 간격 보정 모두 하지 않음
- 점별 연산은 원본 점 그대로 합니다. 점 개수와 순서가 유지됩니다.
  - 전류 배율·offset, 시간 배율·이동, rezero, 음수 0으로
  - 그래프, 파일 저장
- 시간이 한 방향이어야 하는 계산은 역행을 정리한 **임시 사본**으로 하고, 결과 notes에 그렇게 했다고 적습니다.
  저장된 원본 점은 그대로입니다.
  - 분석(평균, active/idle …), 더하기/빼기/이어붙이기, 자르기, 스무딩, 재샘플링, 반복, 정렬의 edge 찾기
- 시간이 처음 근처로 되돌아가는 진짜 재시작(block)은 이 모드에서도 똑같이 물어봅니다.
- 데이터 중간에 반복된 헤더나 주석 줄이 있으면 건너뛰고 이어서 읽습니다.

---

## 7. 계산 규칙 (결과를 해석할 때)

| 항목 | 규칙 |
|---|---|
| 샘플 사이 | 선형보간 (PWL과 같은 해석) |
| 평균, RMS, 전하량 | **시간가중** 적분 (비균일 간격, PWL에서도 정확) |
| active / idle | threshold 이상 = active. 기본 threshold = 시간가중 5% 레벨(idle)과 95% 레벨(active)의 중간. `min_duration`, `merge_gap`으로 noise 정리 |
| 구간 최대 평균 (`window`) | 길이 w의 모든 구간 중 평균이 가장 큰/작은 구간 |
| 더하기/빼기 | 두 파형의 모든 시간점을 합쳐서 계산(정보 손실 없음). 범위가 다르면 `outside`: zero(범위 밖 0 A, 기본) / hold / crop |
| 반복 / 이어붙이기 | 측정·표 데이터(균일 간격)는 N×dt 주기, PWL은 꺾은점 길이가 주기. `repeat_period`로 직접 지정 가능 |
| 시간 scale | 모든 시각에 곱함 (0초 기준). 시작을 0으로 하려면 `rezero` |
| 재샘플링 | 간격을 키우면 구간 평균(전하량 보존), 줄이면 선형보간 |
| edge 정렬 | `edge`: idle/active 중간 레벨 통과 시점(노이즈에 강함), `max_didt`: di/dt 최대 순간, `xcorr`: 전체 모양 상호상관 |
| HSPICE 저장(`.inc`) | `.SUBCKT CP_이름 P N` / `I1 P N PWL(...)`. `X1 vdd 0 CP_이름`이면 vdd에서 0으로 전류가 흐르는 부하 |

---

## 8. 속도와 제한

| 작업 (테스트 머신 기준) | 시간 |
|---|---|
| HSPICE PWL 10만 점 (`+` 이어쓰기 / 한 줄 / `.DATA`) 불러오기 | 약 0.4초 |
| CSV/TXT 10만 줄 불러오기 | 약 0.5초 |
| CSV 1천만 줄(320 MB) 불러오기 | 약 5초 |
| 1천만 점 분석 / 1ms 구간 최대 평균 포함 분석 | 약 1.6초 / 4.4초 |
| 1천만 점 정렬(align) / 반복 / 그래프(HTML) | 약 1.7초 / 3초 / 1.2초 |
| 1천만 점 CSV / HSPICE .inc 저장 | 약 7.5초 / 8.3초 |

- 스크립트 한 번은 300초(5분) 제한입니다 (`MCP_SCRIPT_TIMEOUT_SEC`로 변경). 위 시간은 테스트 머신 기준이라, 느린 서버나
  네트워크 디스크에서는 몇 배 걸릴 수 있어서 여유 있게 잡았습니다.
- 결과 하나당 최대 2천만 점입니다 (`CP_MAX_POINTS`로 변경). 넘으면 줄이는 방법을 안내하며 되묻습니다.
- 1천만 점 CSV를 읽을 때 메모리를 약 2 GB 씁니다.
- 작업공간 디스크가 차면 "디스크 공간 부족" 안내가 나옵니다. "지워줘"로 정리하거나 `CP_WORKSPACE`를 옮기세요.

---

## 9. 문제 해결

| 증상 | 원인 / 해결 |
|---|---|
| opencode에 tool이 안 보임 | `python3 -c "import MCP"`로 확인. `command`의 python 경로 확인. opencode 재시작 |
| 작업공간이 엉뚱한 곳에 생김 | list 결과의 `workspace` 확인. opencode를 원하는 폴더에서 실행하거나 `CP_WORKSPACE` 지정 |
| "데이터 묶음(block)이 N개" | 시간이 처음 근처로 N−1번 되돌아가는 파일. 목록의 시간 범위를 보고 번호 / `all` / `concat` 선택 |
| "전류 열을 하나로 정할 수 없습니다" / "PWL 소스가 여러 개" | 정상 동작. 에이전트가 목록을 보여주면 어느 것인지 답하면 됩니다 |
| 값이 1000배 다름 | 단위 표기가 없어 A로 가정한 경우. warnings 확인 후 `current_unit='mA'`로 다시 불러오기 |
| 제한 시간 초과 | 파일을 직접 `time python3 scripts/current_profile.py load --path=... --json`으로 실행해 시간 확인. `MCP_SCRIPT_TIMEOUT_SEC`를 늘리거나, 너무 크면 구간을 잘라서 사용. 정확히 60초쯤에서 끊기면 opencode 쪽 제한 시간 확인 |
| `ModuleNotFoundError` | MCP 서버를 실행하는 python에 `requirements.txt` 설치 |

---

## 10. 파일 구성

```
MCP.py                         MCP 서버 (공통 함수 + current profile tool 9개)
scripts/current_profile.py     CLI 진입점 (load/list/analyze/transform/combine/align/plot/export/delete)
scripts/cplib/common.py        단위·숫자 해석, 작업공간, JSON 출력
scripts/cplib/formats.py       CSV/TXT 표, HSPICE PWL 읽기, 열/단위/block 선택
scripts/cplib/ops.py           파형 연산과 통계
scripts/cplib/viewer.py        인터랙티브 HTML 그래프 (viewer_template.html)
scripts/cplib/plot.py          PNG/SVG/PDF 그래프 (matplotlib)
tests/                         자동 테스트 (samples.py: 샘플 파일 생성기)
test_mcp.py                    MCP 연결 수동 테스트 (가이드 5.2절)
opencode.example.json          opencode 설정 예시
```
