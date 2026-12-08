# DM_AUTOMATION

## sparam_port_comment.py - 줄글 포트 목록 → S-parameter 포트 주석

포트 이름을 적어 둔 아무 텍스트(쉼표 목록, 한 줄에 하나, 번호 붙인 목록, 한국어 문장)를
Touchstone 헤더의 포트 주석으로 바꿉니다. 표준 라이브러리만 쓰고 Python 3.8 이상에서 돕니다.

```
$ python sparam_port_comment.py "포트 순서는 DQ0~DQ3_SoC, DQ0_DRAM, VDDQ 입니다."
note: dropped: 포트 순서는 입니다
! Port[1] = DQ0_SoC
! Port[2] = DQ1_SoC
! Port[3] = DQ2_SoC
! Port[4] = DQ3_SoC
! Port[5] = DQ0_DRAM
! Port[6] = VDDQ
```

`-s node`를 주면 `.subckt` 위에 붙는 `*node` 표로 나옵니다.

```
$ python sparam_port_comment.py -s node "1번은 CA0_BGA, 2번은 CA0_DIE"
*node 1 CA0_BGA
*node 2 CA0_DIE
```

### 입력

| 쓴 방식 | 예 |
|---|---|
| 그냥 나열 (순서대로 1, 2, 3 ...) | `DQ0, DQ1 VDDQ` · 줄바꿈 · `;` `\|` `、` |
| 번호를 붙여서 | `1: DQ0` `2 = DQ1` `port 3 = X` `Port[4] = X` `P5 X` `(6) X` `7. X` `8 -> X` |
| 한국어 번호 | `포트1은 DQ0` `2번 포트는 DQ1` `3번 - VSS` |
| 범위 | `DQ0~DQ7` `DQ0~7` `DQ0~DQ7_SoC` `DQ[0:7]` `DQ<7:0>` (뒤가 크면 내림차순) |
| 이미 있는 헤더 붙여넣기 | `! Port[1] = X`, `*node 1 X` - 다른 주석, `#` 옵션 줄, 데이터 줄은 무시 |

- 번호가 붙은 항목이 하나라도 있으면 번호대로 넣고, 번호 없는 나머지는 무시한 뒤 무엇을 무시했는지 알려 줍니다.
- 번호가 없으면 나온 순서대로 번호를 붙입니다. 한국어 단어, `and` `ports` 같은 말, `8 ports`의 `8` 같은 개수, `1.8V` 같은 값, 괄호 속 설명은 빠집니다.
- 이름에 붙은 조사(`DQ0는`, `VDDQ입니다`)는 떼어 냅니다.
- 번호 뒤 이름이 여러 단어면 `_`로 잇습니다: `1: DQ0 SoC` → `DQ0_SoC`.

빠진 번호, 같은 이름이 두 포트에, 무시하거나 뺀 단어는 stderr에 `note:`로 나옵니다.
한 번호에 다른 이름이 두 번 붙거나 범위를 읽을 수 없으면 에러(종료 코드 2)입니다.

### 옵션

| 옵션 | 뜻 |
|---|---|
| `TEXT ...` | 변환할 텍스트. 없으면 `-f`, 그것도 없으면 표준입력(붙여넣고 Ctrl-D, Windows는 Ctrl-Z Enter) |
| `-f FILE` | 파일에서 읽기 (UTF-8, 안 되면 CP949) |
| `-s touchstone\|node` | `! Port[1] = X` (기본) 또는 `*node 1 X` |
| `-n N` | 포트 수 확인. 다르면 note를 내고 종료 코드 1 |
| `-o FILE` | stdout 대신 파일에 쓰기 |
| `--no-align` | 번호 자릿수를 맞추는 공백을 넣지 않음 (`! Port[1]  = X` → `! Port[1] = X`) |
| `-q` | note를 출력하지 않음 |

### 코드에서

```python
import sparam_port_comment as spc

ports, notes = spc.parse_ports("DQ0~DQ3, VDDQ")   # [(1, 'DQ0'), ..., (5, 'VDDQ')]
print(spc.format_comments(ports, "touchstone"))
print(spc.convert("1: A, 2: B", style="node"))
```

### 테스트

```
python -m unittest tests.test_sparam_port_comment
```
