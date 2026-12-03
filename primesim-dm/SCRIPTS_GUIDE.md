# primesim-dm scripts 가이드

MCP `scripts/` 폴더의 스크립트 4개를 터미널에서 직접 쓰는 방법입니다. 덱은 절대 경로로 줍니다.

```bash
cd <MCP.py 폴더>/scripts
```

| 스크립트 | 하는 일 |
|---|---|
| `check_dm_si_fanout.py` | 소자 수가 2개가 아닌 노드 찾기 |
| `check_dm_deck_errors.py` | include 누락 등 문법 에러 확인 |
| `draw_dm_deck_graph.py` | 연결 그림 `.html` 저장 |
| `make_dm_termination.py` | 종단 `.inc` 저장 |

---

## 1. SI 노드 수

```bash
python3 check_dm_si_fanout.py --deck /proj/sim/lpddr.sp
```

## 2. 에러 확인

```bash
python3 check_dm_deck_errors.py --deck /proj/sim/lpddr.sp
```

## 3. 그래프

```bash
python3 draw_dm_deck_graph.py --deck /proj/sim/lpddr.sp --output /proj/out/graph.html
```

## 4. 종단

```bash
python3 make_dm_termination.py --deck /proj/sim/lpddr.sp --output /proj/out/term.inc
```

| 옵션 | 기본 | 설명 |
|---|---|---|
| `--kind C` / `R` | `C` | 커패시터 / 저항 |
| `--value` | C `0.001p`, R `1T` | 값 |

---

# 부록

| 옵션 | 설명 |
|---|---|
| `--overwrite` | 같은 이름 파일이 있으면 덮어씀 (없으면 멈춤) |
| `--json` | 결과를 JSON 한 줄로 (MCP가 쓰는 형식) |
| `--limit N` | 목록을 N개까지 (기본 20) |
| `--keep-net REGEX` | 검사에서 뺄 노드 (`'^vdd'`) |
| `--exclude REGEX` | 종단하지 않을 노드 |
| `--search-dir DIR` | include를 찾을 폴더 추가 |
