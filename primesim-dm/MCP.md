# primesim-dm MCP tool 추가 (사내 `MCP_tool_addition.md` 기준)

primesim-dm 기능 4개를 사내 AI agent(codemate / opencode)가 쓰는 tool 로 붙입니다.
사내 가이드의 절차(스크립트 → 단독 테스트 → `MCP.py` 에 tool 추가 → 연결 테스트 → 재시작)를 그대로 따릅니다.

| tool (= 스크립트 이름) | 하는 일 | 파일 쓰기 |
|---|---|---|
| `check_dm_si_fanout` | SI 덱에서 소자 수가 2개가 아닌 signal 노드 (부족 / 초과, 붙은 소자, 위치) | 없음 |
| `check_dm_deck_errors` | include 누락, 정의 없는 subckt, 포트 수 불일치, 이름 중복, 모델 파일 누락, 읽지 못한 줄 | 없음 |
| `draw_dm_deck_graph` | 연결 그림 `.html` 저장 | `output_path` |
| `make_dm_termination` | 열린 노드 전부에 C/R 종단 `.inc` 저장 (기본 C `0.001p`, 인스턴스별) | `output_path` |

노드를 하나하나 골라 다른 값으로 다는 일은 tool 이 아니라 사람이 쓰는 창입니다:
`primesim-dm terminate <덱> --gui` (README 참고). `make_dm_termination` 의 docstring 이 에이전트에게 그렇게 안내하게 되어 있습니다.

---

## 1. 무엇이 어디로 가나

| 저장소 파일 | 사내 위치 | 내용 |
|---|---|---|
| `mcp/MCP_tools.py` | `MCP.py` 의 **"TOOL 정의" 구역** (`draw_rabbit` 아래, "서버 실행" 위) 에 붙여 넣기 | `@mcp.tool()` 함수 4개 + `DM_SITE_ARGS` |
| `mcp/scripts/*.py` (4개) | `scripts/1_primesim_dm/` | tool 마다 하나씩 실행되는 스크립트 |
| `primesim_dm/*.py` | `scripts/1_primesim_dm/primesim_dm_*.py` | 위 스크립트들이 쓰는 검사 코드 (스크립트 옆에 평평한 파일로) |

`scripts/1_primesim_dm/` 로 넣는 건 배포 스크립트 한 줄입니다 (폴더는 먼저 만듦):

```bash
mkdir -p /MCP_TEMP_/scripts/1_primesim_dm
python3 /proj/tools/primesim-dm/mcp/deploy.py /MCP_TEMP_/scripts/1_primesim_dm
# 다시 넣을 때 (primesim-dm 을 고친 뒤)
python3 /proj/tools/primesim-dm/mcp/deploy.py /MCP_TEMP_/scripts/1_primesim_dm --overwrite
```

- 같은 이름 파일이 있으면 아무것도 쓰지 않고 멈춥니다 (`--overwrite` 로만 덮어씀).
- 예전 이름의 primesim-dm 스크립트(`dm_*.py`)가 남아 있으면 이름을 알려줍니다. 지워도 됩니다.
- 실행해도 `__pycache__/` 같은 하위 폴더가 생기지 않습니다.
- `run_script` 는 `SCRIPTS_DIR / script_name` 을 실행하므로, `MCP_tools.py` 는 `DM_SCRIPTS = "1_primesim_dm"` 를 이름 앞에 붙여 넘깁니다 (`run_script(f"{DM_SCRIPTS}/check_dm_si_fanout.py", ...)`).
- 시간 제한은 `run_script` 기본 60초 대신 `DM_TIMEOUT_SEC` (600초) 를 넘깁니다.
- 예전 위치(`/MCP_TMEP/scripts`)에 남은 primesim-dm 파일(스크립트 4개, `primesim_dm_*.py`)은 직접 지우세요.

## 2. Step 1 — 스크립트 규약 (가이드 2장)

| 규약 | primesim-dm 스크립트 |
|---|---|
| 위치 `scripts/`, `.py` | `scripts/1_primesim_dm/check_dm_si_fanout.py` 등 4개 |
| 입력은 argparse 옵션만, `input()` 금지 | 모두 옵션. 스크립트마다 자기 tool 에 필요한 옵션만 받음 (`--help`) |
| `--json` 이면 stdout 마지막 줄에 JSON 한 줄 | `json.dumps(..., ensure_ascii=False)` 한 줄 |
| 성공 JSON | `status`, `summary`(무엇을 했고 결과가 어디에), `created`, `modified` 항상 포함 |
| 실패 JSON | `{"status": "error", "needs_user_input": true/false, "error": "..."}` |
| 로그는 stderr | `[primesim-dm] ...` |
| 종료 코드 | 성공 0, 실패 2 |
| 결과의 경로는 절대경로 | `deck`, `output`, `where`(`절대경로:줄`), `missing_includes[].from` |
| 덮어쓰기 기본 금지 | `--overwrite` 있을 때만. 저장 폴더가 없으면 만들지 않고 되물음 |
| 실행 시간 | 스크립트 자체 제한 없음. `MCP_tools.py` 가 `run_script(..., timeout_sec=DM_TIMEOUT_SEC)` 로 600초를 넘김 (안 넘기면 60초). 큰 덱이면 `DM_TIMEOUT_SEC` 를 늘리세요. `--timeout SEC` 를 주면 그 시간에 스스로 멈추고 JSON 으로 이유를 답함 |
| 상대경로 금지 / 자기 리소스는 `Path(__file__).parent` | 상대경로 덱·저장경로는 거부. 검사 코드는 `Path(__file__).parent` 의 `primesim_dm_*.py` |
| 한글 깨짐 (LANG=C) | stdout/stderr 를 UTF-8 로 맞춤 |
| 결과를 크게 만들지 않기 | 목록은 기본 20개(`limit`), 나머지는 `not_shown` 개수만. 결과는 대략 2~3천 자 |

`needs_user_input: true` 인 경우 (사용자가 값을 바꿔야 해결됨):
덱 경로가 없거나 상대경로, 덱 파일 없음, 저장 폴더 없음, 같은 이름 파일 있음(덮어쓰기 안 함), 확장자 다름,
쓸 권한 없음, include 를 못 읽은 덱에 종단을 달려고 함. 그 밖(시간 초과, 내부 오류)은 `false`.

## 3. Step 2 — 터미널에서 단독 테스트 (가이드 3장)

```bash
cd /MCP_TEMP_/scripts/1_primesim_dm

# 1) 사람이 보는 모드
python check_dm_si_fanout.py --deck /proj/sim/lpddr.sp

# 2) JSON 모드: 마지막 줄이 올바른 JSON 인지
python check_dm_deck_errors.py --deck /proj/sim/lpddr.sp --json | tail -1 | python -m json.tool

# 3) 오류: needs_user_input 이 true, 종료 코드가 0 이 아닌지
python check_dm_deck_errors.py --deck /없는/덱.sp --json; echo "exit=$?"
python make_dm_termination.py --deck /proj/sim/lpddr.sp --output /tmp/t.inc --json
python make_dm_termination.py --deck /proj/sim/lpddr.sp --output /tmp/t.inc --json; echo "exit=$?"   # 이미 있는 파일
```

## 4. Step 3 — `MCP.py` 에 tool 추가 (가이드 4장)

`mcp/MCP_tools.py` 의 내용을 `MCP.py` 의 "TOOL 정의" 구역에 붙여 넣습니다. 공통 함수·서버 실행부는 건드리지 않습니다.

- `MCP.py` 에 이미 있는 것을 씁니다: `mcp`, `require_user_path`, `run_script`, `OUTPUT_PATH_DESC`, `OVERWRITE_DESC`,
  `Annotated`, `Any`, `Literal`, `Optional`, `Field`, `Path`. 이 중 import 가 없는 것만 추가하세요.
- tool 함수는 가이드 형식 그대로입니다: `동사_대상` 이름, 모든 파라미터에 `Field(description=...)`,
  필수 경로는 `Optional[str] = None` + `require_user_path()`, 선택지는 `Literal["C", "R"]`, 숫자는 `ge`/`le`,
  docstring 6개 부분(요약 / 언제 사용하나 / 사용자에게 받아야 하는 값 / 사용하지 않는 경우 / 출력 형식 / 사용자에게 답할 때),
  인자에 항상 `"--json"`, 파일을 쓰는 tool 은 `watch_dirs=[저장 폴더]`. `print()` 없음.
- 사이트 옵션은 붙여 넣은 코드 맨 위 `DM_SITE_ARGS` 에 한 번 적으면 모든 tool 에 붙습니다.

  ```python
  DM_SITE_ARGS = ["--skip", "/pdk/", "--opaque", "/io_model/",
                  "--keep-net", "^vdd", "--keep-net", "^vss"]
  ```

## 5. Step 4 — MCP 연결 테스트 (가이드 5장)

```bash
cd <MCP.py 폴더>
python -c "import MCP" && echo OK

# 가이드 5.2 의 test_mcp.py 와 같은 방식. 4개 tool 을 정상/오류 케이스로 10번 호출합니다.
python /proj/tools/primesim-dm/mcp/test_mcp_dm.py MCP.py /proj/sim/lpddr.sp /tmp/dm_test 2>/dev/null
```

마지막 줄이 `all as expected` 면 됩니다. 확인하는 것:
tool 4개가 목록에 보이는지, 경로가 빠지거나 상대경로면 `[사용자 확인 필요]` 로 실패하는지,
이미 있는 파일에 다시 쓰면 `[사용자 확인 필요]` 로 막히는지, 정상 호출의 결과에 `summary` 와 절대경로가 있는지.
(`/tmp/dm_test` 폴더는 미리 만들어 두세요. 저장할 폴더가 없으면 tool 이 되묻는 것이 정상 동작입니다.)

에이전트 대화로 확인 (가이드 5.3):

| 요청 예 | 기대 동작 |
|---|---|
| "/proj/sim/lpddr.sp SI 검사해 줘" | `check_dm_si_fanout` 실행, 부족/초과 노드를 위치와 함께 |
| "덱 검사해 줘" (경로 없음) | 실행하지 않고 덱 절대경로를 먼저 물어봄 |
| "/proj/sim/lpddr.sp 에러 있어?" | `check_dm_deck_errors` |
| "/proj/sim/lpddr.sp 그래프 /proj/sim/g.html 로" | `draw_dm_deck_graph`, 저장 경로 안내 |
| "/proj/sim/lpddr.sp 열린 노드에 텀 달아서 /proj/sim/t.inc 로" | `make_dm_termination` (C 0.001p), 검토 후 include 하라고 안내 |
| 같은 요청을 한 번 더 | 덮어쓸지 다른 경로로 할지 물어봄 |
| "노드 골라서 다르게 달고 싶어" | `terminate --gui` 창을 쓰라고 안내 |

## 6. Step 5 — 반영 (가이드 6장)

| 바꾼 것 | 재시작 |
|---|---|
| primesim-dm 코드만 (`deploy.py --overwrite` 로 다시 넣음) | 불필요 |
| `MCP.py` 의 tool 정의 | 필요 (에이전트 MCP 재연결 또는 재시작) |

## 7. 제출 전 체크리스트 (가이드 8장)

스크립트 — `scripts/` 안 · 이름 중복 없음 · argparse 만 · `--json` 마지막 줄 JSON 한 줄 ·
`status`/`summary`/`created`/`modified` · 절대경로 · `needs_user_input` 구분, 종료 코드 2 · stderr 로그 ·
덮어쓰기 기본 금지 · 실행 시간은 서버 제한을 따름(스크립트 자체 제한 없음) · 단독 테스트: **저장소 테스트(`tests/test_tool_cli.py`, `tests/test_deploy.py`)로 확인**

tool 함수 — `@mcp.tool()` · `동사_대상` 이름 · 모든 파라미터 `Field(description=...)` · 필수 값 `None` + 검사 ·
docstring 6개 부분 · `"--json"` · 파일 tool 은 `watch_dirs` · 오류는 `require_user_path`(`ToolError`) · `print()` 없음 ·
`import MCP` / `test_mcp_dm.py`: **가이드대로 만든 대역 `MCP.py` 에서 mcp 1.30 / 2.3 둘 다 통과.
사내 `MCP.py` 에서 한 번 더 돌려 주세요.**

## 8. 구조

```
mcp/MCP_tools.py            MCP.py 에 붙일 tool 정의 4개
mcp/scripts/*.py            scripts/ 에 들어갈 tool 별 스크립트 4개 (몇 줄짜리 입구)
mcp/deploy.py               배포: 스크립트 복사 + primesim_dm/ 을 primesim_dm_*.py 평평한 파일로
mcp/test_mcp_dm.py          가이드 5.2 방식의 연결 테스트
primesim_dm/tool_cli.py     스크립트들의 본체: 옵션, JSON 규약, 덮어쓰기·폴더·시간 제한
primesim_dm/tools.py        검사 4개. dict 반환, stdlib 만
```

기능을 더하려면 `tools.py` 에 함수 → `tool_cli.py` 의 `SCRIPTS` 에 이름과 옵션 →
`mcp/scripts/<이름>.py` (기존 것을 복사해 이름만 바꿈) → `MCP_tools.py` 에 `@mcp.tool()` 순서로 넣습니다.
