# DM_AUTOMATION

## odt_sweep: 드라이브 스트랭스 / ODT / NT-ODT 조건 탐색 툴

랭크 구성, Tx/Rx의 R/C 조건, 채널을 입력하면 모든 조합을 계산해 가장 나쁜 랭크의 마진이 가장 큰 조건을 찾습니다.
SPICE에 넘길 후보를 빠르게 추리는 용도이며, 최종 검증을 대신하지 않습니다.

### 설치와 실행

```
pip install -r requirements.txt

python -m odt_sweep init --packages 4,4      # 1P2P 8랭크용 입력 파일 생성
python -m odt_sweep run odt_2pkg_8rank.yaml  # 탐색 실행, 결과는 화면과 CSV
```

| 구성 | `--packages` |
|---|---|
| 1P1P 4랭크 | `4` |
| 1P2P 4랭크 | `2,2` |
| 1P2P 8랭크 | `4,4` |

### 입력 (YAML)

| 항목 | 내용 |
|---|---|
| `packages`, `targets`, `modes` | 랭크 구성, 분석할 타겟 랭크, Write/Read |
| `channel` | S-파라미터(`touchstone`, v1 .sNp)와 포트 번호, 또는 확인용 `synthetic` 채널 |
| `write.tx` / `write.rx` | SoC 드라이브 스트랭스 / 타겟 랭크 ODT |
| `read.tx` / `read.rx` | DRAM 드라이브 스트랭스 / SoC ODT |
| `nt_odt.conditions` | 넌타겟 ODT. Write와 Read가 같은 값을 사용 |
| `mask`, `dfe_max_mv` | 수신단 마스크, DFE 탭별 최대 보정량 |
| `corners` | R/C에 곱할 배율. 여러 개면 가장 나쁜 코너로 평가 |

R/C는 두 가지 형식으로 쓸 수 있습니다. C를 R마다 다르게 줄 수도 있습니다.

```yaml
tx: {r: [60, 48, 40], c_pf: 0.8}
tx: [{name: DS1, r: 40, c_pf: 0.8}, {name: DS2, r: 48, c_pf: 0.75}]
```

- S-파라미터에는 Cio와 ODT가 **포함되지 않아야** 합니다. 툴이 R/C를 따로 더하므로 중복 계산됩니다.
- 생성된 파일의 마스크, C, 상승 시간은 예시값입니다. 실제 값으로 바꿔야 결과가 의미를 가집니다.
- C의 산포는 R/C 목록이 아니라 `corners`에 넣으세요. 목록에 넣으면 툴이 유리한 C를 골라 버립니다.
- SoC 설정은 모든 랭크 공용, DRAM 설정은 랭크별이 기본입니다. `tx_per_rank`, `rx_per_rank`로 바꿀 수 있습니다.

### 계산 방식

1. NT-ODT 조합마다 채널에 R/C를 병렬로 달아 회로를 풀고 Tx에서 Rx까지의 전달 함수를 구합니다.
2. 단일 비트 응답에서 최악 비트 패턴의 아이를 구합니다(Peak Distortion Analysis).
3. 마스크 여유를 구합니다. 여유 20%는 마스크의 높이와 폭을 1.2배로 키워도 들어간다는 뜻입니다.
4. NT-ODT마다 Tx/Rx 조건을 최적화하고, 모든 타겟, 모드, 코너 중 가장 나쁜 여유로 순위를 매깁니다.

### 포함하지 않는 것

크로스토크, 지터, 드라이버 비선형성(pull-up/pull-down 차이 포함), 랭크 전환 과도 응답은 계산하지 않습니다.
상위 후보는 SPICE로 확인하세요.

### 테스트

```
pip install pytest
python -m pytest
```
