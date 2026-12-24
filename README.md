# DM_AUTOMATION

## pkg_rl: 패키지 S-parameter R/L 비교

포트 구성이 같은 패키지 Touchstone 파일(최대 8개)에서 bump-to-decap, bump-to-ball의 loop R/L을 뽑아 비교합니다.
Python 3.9 이상과 numpy만 필요합니다.

```sh
# 1. 포트 이름으로 포트 맵 초안을 만들고, type과 net을 확인·수정
python pkg_rl.py ports PKG_A.s20p -o ports.csv

# 2. 비교 (첫 번째 파일이 기준)
python pkg_rl.py compare PKG_A.s20p PKG_B.s20p --ports ports.csv --freqs 1M,10M,100M -o result
```

| 결과 | 내용 |
|---|---|
| `report.html` | 비교 표와 주파수별 R/L 그래프 (오프라인에서 열림) |
| `summary.csv` | 지정 주파수의 R/L과 기준 대비 % |
| `sweep.csv` | 전체 주파수의 R/L |

### 포트 맵

```csv
port,name,type,net
1,BUMP_VDD_1,bump,VDD
2,VDD_C1,decap,VDD
3,BALL_VDD,ball,VDD
```

`type`은 `bump`, `decap`, `ball`, `ignore` 중 하나입니다. `ignore` 포트는 open으로 둡니다.
`net`이 같은 포트끼리만 경로를 만듭니다. 끝 숫자는 포트 번호로 보고 떼므로, `BUMP_VDD_1`과 `BUMP_VDD_2`가
서로 다른 rail이면 초안의 net을 직접 고쳐야 합니다.

Ball 하나에 bump가 여러 개로 나뉜 경우에는 그 bump들과 ball의 `net`을 같게 적습니다. 예를 들어 이름이
`BUMP_VDD_A`, `BUMP_VDD_B`, `BUMP_VDD_C`, `BALL_VDD`라면 초안의 net이 서로 다르므로 모두 `VDD`로 고칩니다.

### 계산 정의

- R = Re(Zin), L = Im(Zin) / 2πf 입니다.
- 묶음 값(`all`): bump를 모두 묶고, 대상 포트(decap 또는 ball)를 모두 동시에 short, 나머지는 open.
- bump별: bump 하나만 구동하고 다른 bump는 open, 대상 포트는 모두 short.
- 대상별: bump를 모두 묶고, 대상 포트 하나만 short, 나머지는 open.
- `--no-individual`은 bump별, 대상별 값을 생략합니다.
- 각 포트가 power-ground 사이에 정의되어 있다고 가정하므로, 결과에는 ground return이 포함됩니다.
- Decap 자체의 ESR/ESL은 포함하지 않습니다.

### 주의

- 공진 근처나 그 위에서는 L이 유효 인덕턴스가 아닙니다. 그래프가 평탄한 구간의 값을 비교하세요.
- S-parameter의 유효 숫자가 적으면 mΩ 이하의 R이 부정확합니다. 50 Ω 기준에서 S 오차 1e-6은 약 25 µΩ입니다.
- 기준 임피던스는 option line(`R 50`)이나 `[Reference]`에서만 읽습니다. 주석에만 포트 임피던스가 있는
  비정규화 파일은 renormalize해서 다시 뽑아야 합니다.
- 지정 주파수가 시뮬레이션 범위 밖이면 외삽하지 않고 빈칸으로 둡니다.
- 포트 수나 포트 이름이 파일끼리 다르면 중단합니다. 순서가 같은 것이 확실하면 `--ignore-names`를 쓰세요.

테스트: `python -m pytest`
