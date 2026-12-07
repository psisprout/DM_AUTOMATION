# primesim-dm 사용 가이드

PrimeSim 덱의 연결을 확인하는 도구입니다. 덱은 수정하지 않습니다.
**`primesim-dm` 폴더에서** 실행하고, 덱은 **절대 경로**로 줍니다.

```bash
cd /proj/tools/primesim-dm
```

| 명령 | 하는 일 |
|---|---|
| `lint --si` | 소자 수가 2개가 아닌 노드 찾기 |
| `graph` | 연결 그림 (단계 순서로 배치) |
| `terminate` | 열린 노드에 종단 파일 만들기 |
| `ports` | IN/OUT 노드에 port를 단 주파수 영역 덱, IL/RL/PSXT 그래프 |

---

## 1. lint --si

```bash
primesim-dm lint /proj/sim/lpddr.sp --si -o report.txt
```

| 노드에 붙은 소자 | 뜻 |
|---|---|
| 1개 | 연결 누락 / 오타 |
| 2개 | 정상 |
| 3개 이상 | 의도하지 않은 분기 |

## 2. graph

```bash
primesim-dm graph /proj/sim/lpddr.sp -o graph.html
```

- 드라이버 쪽부터 큰 블록 순서로 왼쪽→오른쪽 배치
- **빨간 노드** = 한쪽만 연결된 노드
- 검색창에 이름 입력, 클릭하면 연결된 것만 강조

| 옵션 | 설명 |
|---|---|
| `--tx '^x_drv_'` | 시작 쪽(왼쪽) 지정 |
| `--analyze` | 그림 대신 단계 순서만 출력 |

## 3. terminate

```bash
primesim-dm terminate /proj/sim/lpddr.sp -o term.inc
```

열린 노드마다 **C 0.001pF**를 인스턴스별로 만듭니다. 확인 후 덱에 `.include 'term.inc'`.

| 옵션 | 설명 |
|---|---|
| `--value2 5f` | C 값 |
| `--type rload --value 50` | R로, 값 50 |

**골라서 달기 (창)**

```bash
primesim-dm terminate /proj/sim/lpddr.sp --gui
```

Ctrl/Shift 클릭이나 검색으로 노드 선택 → C / R / V와 값 지정 → `Apply` → `Save .inc`

## 4. ports (주파수 영역)

```bash
primesim-dm ports /proj/sim/lpddr.sp --gui
```

IN 노드와 OUT 노드에 port를 달고, 그 바깥(드라이버+PWL, ODT R/C, 수신 모델)을 뗀 사본 `lpddr.fd.sp`를 만듭니다. 원본은 그대로입니다.

**그래프에서 고르기 (추천)**

```bash
primesim-dm graph /proj/sim/lpddr.sp -o lpddr.html
primesim-dm ports /proj/sim/lpddr.sp --from lpddr.pick.json
```

그래프 페이지에서 `edit layout`을 누르고 net을 골라 `port IN` / `port OUT`을 누릅니다. 새 덱에서 뺄 인스턴스(전원 모델 등)는 골라서 `drop`을 누릅니다. 그다음 `save pick.json`으로 저장합니다.

**창에서 고르기** (`--gui`)

1. IN 노드(드라이버 쪽)를 골라 `Set IN`, OUT 노드(ODT 쪽)를 골라 `Set OUT` (`As suggested`면 자동)
2. 오른쪽 lane 표에서 IN/OUT 짝 확인. 틀리면 IN 하나 OUT 하나 골라 `Pair these`
3. 위 칸에서 스윕 확인 (기본 20meg ~ 20g, 20MHz 간격 선형. step을 0으로 하면 decade당 점 수로 로그 스윕)
4. `Save deck` → PrimeSim으로 돌리면 Touchstone(`.sNp`) 생성

창 없이: `--in 'die_ca0$' --out 'mdie_ca0$'` (net 이름 앞에서부터), 짝 직접 지정은 `--pair die_ca0=mdie_ca0`, 범위는 `--fstart 10meg --fstop 40g`

port는 lane마다 IN → OUT 순서입니다 (P1/P2 = ca0, P3/P4 = ca1 ...). 어느 port가 어느 net인지는 덱의 P 줄 주석과 `lpddr.fd.ports.json`에 있습니다.

**돌리고 그래프까지**

```bash
primesim-dm ports /proj/sim/lpddr.sp --in die_ --out mdie_ --run
```

PrimeSim(`primesim_sub`)으로 돌리고 `.sNp`가 나올 때까지 기다린 뒤 lane별 **IL / RL / PSXT** 그래프(`lpddr_fd.html`)를 만듭니다.
직접 돌렸으면 `primesim-dm fdview /proj/sim/lpddr_fd.s16p`.

VTF도 같은 `.sNp`에서 계산합니다 (다시 안 돌림): `--ron 40 --odt 60 --cdie 0.5p` 를 `fdview`나 `ports --run`에 붙이면 VTF와 VTF 크로스토크 그래프가 추가됩니다.

port를 안 단 lane의 IO 모델은 남아서 그 lane을 종단하고, 크로스토크(PSXT, VTF XT)에는 port가 있는 lane만 들어갑니다. 크로스토크를 보려면 주변 lane도 같이 고르세요.

---

# 부록

| 상황 | 해결 |
|---|---|
| 전원 노드가 lint에 잡힘 | `--keep-net '^vdd'` |
| `missing-include` | `--search-dir /proj/models` |
| 그래프 단계가 이상함 | `--analyze --explain '^블록이름$'` 결과 확인 |
| 예전 그래프 배치 | `--old-layout` |
| Qt가 없어 창이 안 뜸 | `--gui html -o term.html` 후 브라우저로 열기 |
| 사내 실행 명령이 다름 | `--run-cmd 'primesim -i {deck}'` 처럼 지정 |

자세한 내용은 `README.md`에 있습니다.
