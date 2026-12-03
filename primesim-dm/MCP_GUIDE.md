# primesim-dm MCP 가이드

사내 AI agent에서 primesim-dm을 쓰게 하는 방법입니다.

| tool | 하는 일 |
|---|---|
| `check_dm_si_fanout` | 소자 수가 2개가 아닌 노드 찾기 |
| `check_dm_deck_errors` | include 누락 등 문법 에러 확인 |
| `draw_dm_deck_graph` | 연결 그림 `.html` 저장 |
| `make_dm_termination` | 종단 `.inc` 저장 (C 0.001p) |

---

## 1. 설치

```bash
cd /proj/tools/primesim-dm
python3 mcp/deploy.py <MCP.py 폴더>/scripts
```

`mcp/MCP_tools.py` 내용을 `MCP.py`의 **"TOOL 정의" 구역**에 붙여 넣고 MCP 서버를 재시작합니다.

## 2. 업데이트

```bash
cd /proj/tools/primesim-dm
git pull
python3 mcp/deploy.py <MCP.py 폴더>/scripts --overwrite
```

재시작은 필요 없습니다. (`MCP_tools.py`가 바뀐 경우만 다시 붙여 넣고 재시작)

## 3. 사용

agent에게 덱 **절대 경로**와 함께 부탁합니다.

```
/proj/sim/lpddr.sp 에러 확인해 줘
/proj/sim/lpddr.sp 그래프 그려서 /proj/out/graph.html 로 저장해 줘
```

---

# 부록

| 상황 | 해결 |
|---|---|
| 중간에 끊김 (큰 덱) | `MCP.py`의 `run_script` 시간 제한을 늘림 |
| 노드마다 골라서 종단 | 직접 실행: `primesim-dm terminate /abs/deck.sp --gui` |
| 동작 확인 | `cd <MCP.py 폴더>/scripts` 후 `python3 check_dm_deck_errors.py --deck /abs/deck.sp --json` |
