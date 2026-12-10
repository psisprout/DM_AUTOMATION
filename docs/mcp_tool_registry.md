# MCP Tool 등록현황 — current profile (전류 파형)

- MCP 서버: `MCP.py` (서버 이름 `current-profile`) / 실행 스크립트: `scripts/current_profile.py`
- 지원 파일: CSV/TXT 표, HSPICE PWL (넷리스트 `I/V … PWL(...)`, `+` 이어쓰기, `.DATA` 기반 PWL, PWL 값 파일)
- 공통 규칙
  - 파형은 `load`로 불러올 때 붙인 **이름**으로 가리킵니다. 결과는 작업공간(opencode 실행 폴더/`cp_workspace/`)에 새 이름으로 저장되고 원본 파일은 바뀌지 않습니다.
  - 시간·전류 값은 숫자(초, A) 또는 단위를 붙인 문자열로 넣을 수 있습니다: `"5us"`, `"1.5ms"`, `"200mA"`, `"10uA"`.
  - 필수 값이 없거나 애매하면 `[사용자 확인 필요]` 오류로 무엇이 필요한지 되묻습니다.
  - 모든 출력은 JSON이며 `status`, `summary`(한 줄 요약)가 항상 있습니다.

## 요약표

| Tool | 기능 | 주요 Input | Output |
|---|---|---|---|
| `load_current_profile` | 파일을 읽어 이름을 붙여 작업공간에 저장 (양식·열·단위 자동 판별) | `path`(필수), `name`, `current_col`, `time_unit`/`current_unit`, `dt`/`sample_rate`, `shunt_ohm`, `block`, `keep_original_points` | `names`, `profiles`(점 수·구간·평균·최대·최소·읽은 열/단위), `columns`, `warnings`, `workspace` |
| `list_current_profiles` | 작업공간의 파형 목록 | 없음 | `profiles`(이름·점 수·길이·평균·최대·만든 과정), `count`, `workspace` |
| `analyze_current_profile` | 평균·RMS·최대/최소·전하량·di/dt, active/idle 평균·duty·burst, 구간 최대 평균, 전력 | `name`(필수), `t_start`/`t_end`, `threshold`, `min_duration`, `merge_gap`, `window`, `supply_voltage`, `smooth_time` | `basic`, `active_idle`, `window_average`, `power`, `range` |
| `transform_current_profile` | 파형 하나 변환: 자르기, 시간 배율/이동, 전류 배율/offset, 음수 제거, 스무딩, 재샘플링, 반복, 점 추가 | `name`(필수), `t_start`/`t_end`, `rezero`, `time_scale`, `time_shift`, `current_scale`, `current_offset`, `clip_negative`, `smooth_time`, `resample_dt`, `repeat`, `repeat_period`, `repeat_fill`, `add_points`, `result_name` | `result_name`, `applied`(적용 순서대로), `profile`, `notes` |
| `combine_current_profiles` | 여러 파형 가중합(더하기/빼기/평균) 또는 이어붙이기 | `names`(필수), `weights`, `mode`, `outside`, `dt`, `result_name` | `result_name`, `profile`, `notes` |
| `align_current_profiles` | 켜지는 edge(di/dt 큰 곳) 기준으로 target을 시간 이동해 ref에 맞춤 | `ref`, `targets`(필수), `method`, `direction`, `edge_index`, `threshold`, `smooth_time`, `max_shift`, `suffix` | `ref_edge`, `results`(target별 `shift`·`result_name`), `result_names` |
| `plot_current_profiles` | 인터랙티브 HTML 그래프 생성 (신호 목록·여러 패널·끌어다 놓기·창 탭, 확대·축소, 이동평균, 커서, 축 범위) | `names`(필수, 앞쪽이 위에 그려짐), `all_profiles`, `t_start`/`t_end`, `y_min`/`y_max`, `separate`, `moving_average`, `moving_average_raw`, `title`, `output_path` | `plot_path`(.html), `notes`, `created` |
| `export_current_profile` | 파일로 저장: csv / txt / pwl / HSPICE `.inc` / 원본과 같은 양식 | `name`, `output_path`(필수), `format`, `time_unit`, `current_unit`, `keep_source_format`, `template_path`, `template_source`, `include_history` | `output_path`, `format`, `points`, `created`/`modified` |
| `delete_current_profiles` | 작업공간에서 파형 삭제 (원본 파일은 그대로) | `names`(필수) | `deleted`, `missing` |

---

## 1. `load_current_profile` — 파일 불러오기

**기능**: CSV/TXT/HSPICE PWL 파일을 읽어 SI 단위 (시간[s], 전류[A]) 파형으로 바꾸고 이름을 붙여 저장합니다. 다른 모든 tool의 시작점입니다.

| Input | 형식 | 기본값 | 설명 |
|---|---|---|---|
| `path` | 문자열 (절대경로) | **필수** | 불러올 파일 |
| `name` | 문자열 | 파일 이름 | 작업공간에서 부를 이름 |
| `current_col` | 이름 / 번호(1부터) / `"all"` | 자동 | 전류 열, 넷리스트면 소스 이름(`"Iload"`) |
| `time_col` | 이름 / 번호 / `"none"` | 자동 | 시간 열 (`none`이면 dt로 시간 생성) |
| `time_unit` | `s ms us ns ps min h` | 자동 | 파일에 단위 표기가 없을 때 |
| `current_unit` | `A mA uA nA pA` | 자동 | 파일에 단위 표기가 없거나 틀릴 때 |
| `dt` / `sample_rate` | `"1us"` / `"1MHz"` | — | 시간 열이 없는 파일 |
| `shunt_ohm` | `"10mohm"` | — | 전압 열 ÷ 션트 저항 = 전류 |
| `block` | 번호 / `"all"` / `"concat"` | — | 시간이 처음으로 되돌아가는 묶음이 여러 개일 때 |
| `keep_original_points` | true/false | false | 점(시간 역행 포함)을 하나도 바꾸지 않고 저장 |
| `overwrite` | true/false | false | 같은 이름이 작업공간에 있을 때 덮어쓰기 |

**Output**: `names`, `profiles[]`(points, t_start, t_end, duration, sampling, mean, max, min, current_column, current_unit, time_unit), `file_format`, `columns`, `warnings`(단위 가정·시간 역행 정리 등), `workspace`

**예시**
```text
"/data/meas/idle.csv 불러와줘"
→ {"path": "/data/meas/idle.csv", "name": "idle"}

"/sim/load.sp에서 Iload PWL을 원본 점 그대로 불러와줘"
→ {"path": "/sim/load.sp", "current_col": "Iload", "name": "sim", "keep_original_points": true}

"전류 값이 mA인 단위 없는 txt야, 시간은 us"
→ {"path": "/data/raw.txt", "time_unit": "us", "current_unit": "mA"}

"시간 열 없이 1MHz로 샘플링한 파일"
→ {"path": "/data/i_only.csv", "sample_rate": "1MHz"}

"션트 10mΩ 전압 파형"
→ {"path": "/data/scope.csv", "shunt_ohm": "10mohm"}

"step 8개를 하나로 이어 붙여서"
→ {"path": "/data/steps.txt", "block": "concat"}
```

---

## 2. `list_current_profiles` — 목록

**기능**: 작업공간에 있는 파형 목록. **Input**: 없음.
**Output**: `profiles[]`(name, points, duration, t_start, mean, max, made_by, saved_at), `count`, `workspace`

```text
"지금 뭐 불러와 있어?" → {}
```

---

## 3. `analyze_current_profile` — 통계

**기능**: 시간가중 평균, RMS, 최대/최소(시각), 피크-피크, 전하량(C, Ah), 최대 상승/하강 di/dt, active/idle 평균·비율·burst 수/길이/주기, 이동 구간 최대·최소 평균, 평균 전력·에너지.

| Input | 형식 | 설명 |
|---|---|---|
| `name` | 문자열 | **필수** |
| `t_start`, `t_end` | `"2ms"` | 분석 구간 |
| `threshold` | `"50mA"` 또는 `"30%"` | active/idle 기준 (기본: idle·active 레벨 중간) |
| `min_duration` | `"5us"` | 이보다 짧은 active는 noise로 무시 |
| `merge_gap` | `"10us"` | 이보다 짧은 idle 틈은 하나의 burst로 |
| `window` | `"1ms"` | 이 길이 구간 평균의 최대/최소 |
| `supply_voltage` | `"3.8V"` | 평균 전력, 에너지 |
| `smooth_time` | `"1us"` | 노이즈 다듬은 뒤 계산 |

**Output**: `range`, `basic`(mean, rms, max/max_at, min/min_at, peak_to_peak, charge, max_rise_didt, max_fall_didt), `active_idle`(threshold, active_mean, idle_mean, active_ratio, bursts{count, duration_*, period_*, first_bursts}), `window_average`(max_avg, max_avg_start, min_avg …), `power`(mean_power, energy)

**예시**
```text
"burst 평균이랑 피크 알려줘"                → {"name": "burst"}
"2ms~5ms 구간 active/idle 평균"            → {"name": "burst", "t_start": "2ms", "t_end": "5ms"}
"20mA 기준으로 active 나눠줘"               → {"name": "burst", "threshold": "20mA"}
"1ms 최대 평균 전류, 3.8V 기준 전력도"       → {"name": "burst", "window": "1ms", "supply_voltage": "3.8V"}
```

---

## 4. `transform_current_profile` — 변환

**기능**: 파형 하나를 변환해 새 이름으로 저장. 여러 옵션을 함께 주면 **이 순서**로 적용:
자르기 → rezero → time_scale → time_shift → current_scale → current_offset → clip_negative → smooth_time → resample_dt → repeat → add_points

| Input | 형식 | 설명 |
|---|---|---|
| `name` | 문자열 | **필수** |
| `t_start`, `t_end` | `"1ms"` | 구간 자르기 |
| `rezero` | true | 시작을 0초로 |
| `time_scale` | `2` | 모든 시각 × 2 (길게), `0.5` = 짧게 |
| `time_shift` | `"5us"`, `"-100us"` | 시간 이동 |
| `current_scale` | `1.5`, `-1` | 전류 배율 |
| `current_offset` | `"2mA"` | 전류 더하기 |
| `clip_negative` | true | 음수 → 0 |
| `smooth_time` | `"10us"` | 이동평균으로 다듬기 |
| `resample_dt` | `"1us"` | 균일 간격으로 다시 샘플링 |
| `repeat`, `repeat_period`, `repeat_fill` | `5`, `"10ms"`, `hold`/`zero` | 반복 (주기가 길면 빈 구간 채우기) |
| `add_points` | `["0,0", "20us,0"]` | `'시각,전류'` 점을 보간 없이 끼워 넣기 (마지막에 적용) |
| `result_name`, `overwrite` | 문자열, bool | 결과 이름 |

**Output**: `result_name`, `applied`(실제 적용한 변환 목록), `profile`(points, t_start, t_end, mean, max, min), `notes`

**예시**
```text
"시간 2배로 늘리고 3번 반복"          → {"name": "burst", "time_scale": 2, "repeat": 3}
"전류 1.2배, 2mA 올려줘"              → {"name": "burst", "current_scale": 1.2, "current_offset": "2mA"}
"1ms~3ms만 잘라서 0초부터 시작하게"    → {"name": "meas", "t_start": "1ms", "t_end": "3ms", "rezero": true}
"10ms 주기로 5번 반복, 사이는 0A"      → {"name": "burst", "repeat": 5, "repeat_period": "10ms", "repeat_fill": "zero"}
"5us 밀고 t=0에 0 찍어서 선형으로 올라가게"
                                     → {"name": "cl", "time_shift": "5us", "add_points": ["0,0"]}
"1us 간격으로 리샘플링해서 sim_1us로" → {"name": "sim", "resample_dt": "1us", "result_name": "sim_1us"}
```

---

## 5. `combine_current_profiles` — 더하기 / 빼기 / 이어붙이기

| Input | 형식 | 설명 |
|---|---|---|
| `names` | `["A", "B"]` | **필수** (순서 중요) |
| `weights` | `[1, -1]` | 계수 (기본 모두 1) |
| `mode` | `sum` / `concat` | 같은 시각끼리 더하기 / A 끝난 뒤 B |
| `outside` | `zero` / `hold` / `crop` | 시간 범위가 다를 때: 범위 밖 0A / 끝값 유지 / 공통 구간만 |
| `dt` | `"1us"` | 결과를 균일 간격으로 |
| `result_name`, `overwrite` | | |

**Output**: `result_name`, `profile`, `notes`

**예시**
```text
"idle이랑 burst 더해줘"              → {"names": ["idle", "burst"]}
"meas에서 sim 빼줘 (겹치는 구간만)"   → {"names": ["meas", "sim"], "weights": [1, -1], "outside": "crop"}
"두 측정 평균"                       → {"names": ["m1", "m2"], "weights": [0.5, 0.5]}
"boot 다음에 idle 이어 붙여"          → {"names": ["boot", "idle"], "mode": "concat"}
```

---

## 6. `align_current_profiles` — edge 정렬

| Input | 형식 | 설명 |
|---|---|---|
| `ref` | 문자열 | **필수**, 기준(움직이지 않음) |
| `targets` | `["sim"]` | **필수**, 움직일 파형 |
| `method` | `edge` / `max_didt` / `xcorr` | 중간 레벨 통과(노이즈에 강함) / di/dt 최대 순간 / 모양 전체 상호상관 |
| `direction` | `rising` / `falling` | 켜지는 / 꺼지는 edge |
| `edge_index` | `1`, `-1` | 여러 edge 중 몇 번째 (기본: 가장 가파른 것) |
| `threshold`, `smooth_time`, `max_shift`, `suffix` | `"50mA"`, `"1us"`, `"100us"`, `"_aligned"` | |

**Output**: `ref_edge`(time, edge, edge_slope, threshold), `results[]`(target, result_name, shift, target_edge), `result_names`

**예시**
```text
"측정이랑 시뮬 켜지는 부분 맞춰줘"       → {"ref": "meas", "targets": ["sim"]}
"꺼지는 edge 기준, 두 번째 edge로"       → {"ref": "meas", "targets": ["sim"], "direction": "falling", "edge_index": 2}
"모양 전체로 맞춰줘"                    → {"ref": "meas", "targets": ["sim"], "method": "xcorr"}
```

---

## 7. `plot_current_profiles` — 그래프 (인터랙티브 HTML)

**기능**: 브라우저로 여는 `.html` 한 파일 생성(인터넷 불필요). 화면은 파형 뷰어(SX WaveView 비슷)처럼 왼쪽 신호 목록(파일별 트리) · 여러 패널 · 창 탭 · 오른쪽 정보창.
신호를 여러 개 골라 패널로 끌어다 놓기, 패널 사이 옮기기(Ctrl = 복사), 패널 추가·삭제·이름 바꾸기·높이 조절·접기·크게 보기, 창 추가·이름 바꾸기, 되돌리기(Ctrl+Z),
휠/드래그 확대·축소, 이동, 신호 숨기기·순서·색, 이동평균 선, 보이는 구간 통계, A/B 커서, 측정 커서(값이 그래프에 고정 → 캡처에 찍힘), 커서 시각 입력·끌어서 옮기기·고정, 축 범위 입력, 다크 모드, PNG 저장, 파일 열기.

| Input | 형식 | 설명 |
|---|---|---|
| `names` | `["meas", "sim"]` | **필수** (앞쪽 파형이 위에 그려짐) |
| `all_profiles` | true | 작업공간의 다른 파형도 왼쪽 신호 목록에 넣기 (처음엔 그리지 않음, HTML 최대 64개) |
| `t_start`, `t_end` | `"0.5ms"` | 처음 보여줄 시간 범위 |
| `y_min`, `y_max` | `"0"`, `"200mA"` | 처음 Y축 범위 (둘 다) |
| `separate` | true | 처음부터 파형마다 패널 하나씩 (기본은 한 패널에 겹쳐서) |
| `moving_average`, `moving_average_raw` | `"50us"`, `dim`/`show`/`hide` | 이동평균 선을 켠 채로 열기, 원본 표시 방식 |
| `title`, `output_path`, `overwrite` | `"/data/plot.html"` | 경로 없으면 작업공간 `plots/`에 저장. `.png/.svg/.pdf`면 그림 한 장 |

**Output**: `plot_path`, `notes`(큰 파형 표시용 축약 안내 등), `created`

**예시**
```text
"meas랑 sim 겹쳐서 그려줘"                     → {"names": ["meas", "sim"]}
"sim이 위로 오게, Y축 0~200mA"                 → {"names": ["sim", "meas"], "y_min": "0", "y_max": "200mA"}
"50us 이동평균도 같이, 원본은 숨기고"           → {"names": ["meas"], "moving_average": "50us", "moving_average_raw": "hide"}
"작업공간 거 다 넣어서 골라 보게"               → {"names": ["meas"], "all_profiles": true}
"meas, sim, diff 따로따로 위아래로"            → {"names": ["meas", "sim", "diff"], "separate": true}
"1~2ms 확대해서 /data/zoom.html로"             → {"names": ["meas"], "t_start": "1ms", "t_end": "2ms", "output_path": "/data/zoom.html"}
```

---

**그래프 안에서 파일 열기**: 만들어진 HTML(그리고 파형 없는 `current_profile_viewer.html`)의 '파일 열기' 버튼이나 끌어다 놓기로
CSV/TXT 표(`time, value1, value2 …` → 열마다 파형), HSPICE PWL(넷리스트 I/V PWL, `+` 이어쓰기, `.DATA`), ADS 출력(`10 nsec`, `1.2 mA`처럼
단위가 붙은 값)을 opencode 없이 바로 띄울 수 있습니다. 빈 뷰어는 `python3 scripts/current_profile.py viewer --output=/경로/viewer.html`로 만듭니다.

---

## 8. `export_current_profile` — 파일로 저장

| Input | 형식 | 설명 |
|---|---|---|
| `name` | 문자열 | **필수** |
| `output_path` | 절대경로 | **필수**. 확장자로 형식 결정: `.csv` `.txt` `.pwl` `.inc`/`.sp` |
| `format` | `auto csv txt pwl hspice` | 직접 지정 |
| `time_unit`, `current_unit` | `us`, `mA` | csv/txt 단위 (pwl/hspice는 항상 s, A) |
| `keep_source_format` | true | **원본과 같은 양식**: 원본을 틀로 점만 바꿈 (subckt·포트·소스 이름·노드·주석·옵션·헤더·구분자·단위 그대로) |
| `template_path`, `template_source` | 경로, `"Icpu"` | 다른 파일을 틀로 쓸 때 / 틀 넷리스트의 소스 이름 |
| `include_history` | false | csv/txt 맨 앞 `#` 이력 주석 빼기 |
| `overwrite` | true | 같은 파일이 있을 때 덮어쓰기 (사용자가 허락했을 때만) |

**Output**: `output_path`, `format`, `points`, `subckt`(hspice 형식일 때), `notes`, `created`/`modified`

**예시**
```text
"결과 csv로, ms·mA 단위로"           → {"name": "r", "output_path": "/data/r.csv", "time_unit": "ms", "current_unit": "mA"}
"HSPICE용 .inc로 저장"               → {"name": "r", "output_path": "/sim/r.inc"}
                                       (→ .SUBCKT CP_r P N 생성, X1 vdd 0 CP_r 로 사용)
"원본이랑 같은 양식으로 저장"          → {"name": "cl_sh_pts", "output_path": "/sim/new.sp", "keep_source_format": true}
"a.sp를 틀로 Icpu 점만 바꿔서"         → {"name": "r", "output_path": "/sim/b.sp", "template_path": "/sim/a.sp", "template_source": "Icpu"}
```

---

## 9. `delete_current_profiles` — 삭제

**기능**: 작업공간의 사본만 삭제 (원본 파일 그대로). **Input**: `names`(필수). **Output**: `deleted`, `missing`

```text
"tmp1, tmp2 지워줘" → {"names": ["tmp1", "tmp2"]}
```

---

## 대화 한 번에 여러 tool이 이어지는 예

```text
"/sim/load.sp의 Iload를 원본 점 그대로 불러와서 5us 밀고 t=0에 0 찍은 다음, 원본이랑 같은 양식으로 /sim/load_new.sp에 저장해줘"
 1) load_current_profile      {"path": "/sim/load.sp", "current_col": "Iload", "name": "load", "keep_original_points": true}
 2) transform_current_profile {"name": "load", "time_shift": "5us", "add_points": ["0,0"]}        → result_name "load_sh_pts"
 3) export_current_profile    {"name": "load_sh_pts", "output_path": "/sim/load_new.sp", "keep_source_format": true}

"측정이랑 시뮬 맞춰서 차이 그래프 보여줘"
 1) align_current_profiles    {"ref": "meas", "targets": ["sim"]}                                 → "sim_aligned"
 2) combine_current_profiles  {"names": ["meas", "sim_aligned"], "weights": [1, -1], "outside": "crop"}
 3) plot_current_profiles     {"names": ["meas", "sim_aligned", "meas-sim_aligned"], "separate": true}
```
