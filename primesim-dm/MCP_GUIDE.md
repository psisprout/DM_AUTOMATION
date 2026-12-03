# primesim-dm MCP 가이드

사내 AI agent(codemate / opencode)에서 primesim-dm을 tool로 쓰는 방법입니다. 덱은 수정하지 않습니다.

| tool | 하는 일 | 이렇게 부탁하면 됨 |
|---|---|---|
| `check_dm_si_fanout` | 소자 수가 2개가 아닌 노드 찾기 | "이 덱 SI 노드 수 검사해 줘" |
| `check_dm_deck_errors` | include 누락, 없는 subckt, 포트 수 불일치 등 | "이 덱 에러 확인해 줘" |
| `draw_dm_deck_graph` | 연결 그림 `.html` 저장 (단계 순서로 배치) | "이 덱 그래프 그려 줘" |
| `make_dm_termination` | 열린 노드 전부에 종단 `.inc` 저장 (기본 C 0.001p) | "이 덱 터미네이션 파일 만들어 줘" |

덱과 저장 경로는 **절대 경로**로 알려 주세요. 빠지면 agent가 되묻습니다.

---

## 1. 처음 설치

**1) scripts 넣기**

```bash
cd /proj/tools/primesim-dm
python3 mcp/deploy.py <MCP.py 폴더>/scripts
```

**2) MCP.py에 tool 붙여 넣기**

`mcp/MCP_tools.py` 내용을 공용 `MCP.py`의 **"TOOL 정의" 구역**에 붙여 넣습니다. 다른 곳은 건드리지 않습니다.

**3) MCP 서버 재시작**

## 2. 업데이트

```bash
cd /proj/tools/primesim-dm
git pull
python3 mcp/deploy.py <MCP.py 폴더>/scripts --overwrite
```

- **scripts만 바뀐 경우**: 위 명령이면 끝. 재시작도 필요 없음
- **`MCP_tools.py`가 바뀐 경우**: MCP.py의 해당 부분을 다시 붙여 넣고 서버 재시작

## 3. 알아 둘 것

| 상황 | 동작 |
|---|---|
| 같은 이름 파일이 이미 있음 | 덮어쓰지 않고 되물음. "덮어써도 돼"라고 하면 덮어씀 |
| 큰 덱이라 오래 걸림 | 스크립트 자체 시간 제한 없음. 중간에 끊기면 MCP.py `run_script` 시간 제한을 늘려야 함 |
| 덱 여러 개를 한 번에 | 창 없이 파일만 만듦. GUI는 뜨지 않음 |
| 노드마다 골라서 다른 값으로 종단 | tool이 아니라 직접 실행: `primesim-dm terminate /abs/deck.sp --gui` |
| 그래프 시작 쪽이 반대 | 직접 실행: `primesim-dm graph /abs/deck.sp --tx '^x_drv_' -o graph.html` |

---

# 부록

## A. 사이트 공통 옵션

모든 tool에 같은 옵션을 주려면 `MCP.py`에 붙여 넣은 `DM_SITE_ARGS`의 주석을 풉니다.

```python
DM_SITE_ARGS = [
    "--search-dir", "/proj/models",     # include를 찾을 폴더
    "--skip", "/pdk/",                  # 아예 읽지 않을 파일
]
```

## B. 터미널에서 단독 확인

```bash
cd <MCP.py 폴더>/scripts
python3 check_dm_deck_errors.py --deck /proj/sim/lpddr.sp --json | tail -1
```

마지막 줄에 `"status": "ok"`가 나오면 정상입니다. 실패하면 `"status": "error"`와 이유가 나옵니다.

자세한 규약과 연결 테스트는 primesim-dm 폴더의 `MCP.md`에 있습니다.
