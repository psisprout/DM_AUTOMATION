# DM_AUTOMATION

## chanxt - 채널 S-파라미터 IL / RL / NEXT / FEXT / Power-sum 크로스톡 분석

채널 모델(`.sNp`)을 읽어서, 사용자가 정한 **시나리오(포트별 IN/OUT)** 기준으로 IL, RL,
victim 리시버에서의 power-sum 크로스톡(PSXT)과 aggressor별 기여도(XT, NEXT/FEXT 구분)를 계산합니다. 보고 싶은 곡선만 골라서 HTML 그래프로 보거나,
특정 주파수 값을 CSV로 뽑을 수 있습니다.

```
.sNp (여러 모델) ─▶ 1 포트마다 Signal / Termination ─▶ 2 Signal 포트 IN/OUT ─▶ 3 Termination 포트 부하
                 ─▶ 계산 ─▶ 4 선택 (필터 · 매트릭스 · 성분 분해) ─▶ 5 HTML 그래프 / CSV
```

### 실행

```bash
python -m chanxt.gui                       # GUI
python -m chanxt.gui project.json          # 저장한 프로젝트 열기
python -m chanxt.cli project.json --html out.html --csv out.csv   # GUI 없이
```

필요한 것: **Python 3.8 이상**, `numpy`, Qt 바인딩 하나(PyQt5 / PyQt6 / PySide2 / PySide6).
BBS-SPARA 정합성 체크 툴(`sparabbs`)과 같은 구성입니다. HTML 그래프는 plotly.js를 툴 안에
포함해서 직접 생성하므로 **추가 pip 설치가 없고, 오프라인에서도** 열립니다. CLI는 Qt 없이 동작합니다.

---

### GUI 순서

1~3번 탭은 모두 같은 방식입니다. **포트를 고르고 → 버튼을 누릅니다.**

* **Search**에 이름 일부(`u1`), glob(`DQ*_SoC`), 정규식(`re:^U1_DQ`)을 넣고 Enter(또는 *Select matches*)를 누르면 맞는 포트가 모두 선택됩니다.
  *Add matches*는 지금 선택에 더하고, *Show matches only*는 맞는 포트만 보여줍니다.
* 표에서 **Ctrl/Shift-클릭**으로 직접 여러 개를 고를 수도 있습니다.
* Net 칸은 포트 이름에서 자동으로 나옵니다(`DQ0_SoC` → DQ0). 같은 net의 IN 포트와 OUT 포트를 짝짓는 데만 씁니다.
* 사용자는 **IN/OUT만** 정하면 됩니다. 계산(`S(victim OUT, aggressor IN)`의 power sum)에는 다른 정보가 필요 없고,
  시나리오마다 IN/OUT을 바꾸면 그대로 반영됩니다.
* 이름에 `_SoC` / `_DRAM` 같은 끝 토큰이 있으면 툴이 뒤에서 읽어서 각 기여분에 **NEXT**(같은 쪽 끝) / **FEXT**(반대쪽 끝) 라벨을 붙입니다.
  없으면 라벨만 **XT**로 나오고 값은 같습니다(PSNEXT/PSFEXT 몫 구분만 빠집니다).
* 끝 토큰은 SoC/DRAM이 아니어도 됩니다(`U1`, `U1100` …). 툴은 같은지 다른지만 비교합니다.
  이름에 핀 번호나 고정 꼬리가 섞여 있어도(`U1_A3_DQ0`, `DQ0_U1100_B7`, `sa0_bga_n30_t1` / `sa0_die1_1310_t1`) 자동으로 찾습니다.
  이름 앞뒤로 각각 3개, 합쳐서 4개까지의 고정 토큰 중 하나를 side로 봅니다.
  몇 가지 값이 반복되는 토큰은 끝(refdes)으로 보고, 포트마다 바뀌는 토큰은 핀으로 보고 버립니다.
  무엇을 찾았는지는 *Port mapping...* 창에 `<net>_<side>_<x>_<x>`처럼 표시됩니다(`<x>`는 버린 토큰).
* side를 찾을 때 VDD/VSS/NC 같은 전원·NC 포트는 빼고 봅니다. `VSS_bga_1 … VSS_bga_50`처럼 번호 붙은 ball이 많아도 신호 포트 기준으로 찾고,
  그 다음 전원 포트도 실제 side 토큰을 찾아 다시 읽습니다(`VSS_bga_17` → net VSS, side bga). 그래서 VSS ball도 auto-match로 짝지어집니다.
* 이름으로 net을 못 뽑는 파일(`P1`, `P2` …)만 *Port mapping...* 창에서 채우면 됩니다(net 이름 붙여넣기, 위치로 채우기, 정규식).
* 같은 쪽 끝에 refdes가 여러 개면(SoC `U1` 옆에 커넥터 `J1` 포트가 같이 잡힌 경우 등) side alias `J1=U1`로 묶어 주세요.

**종단 적용한 .sNp 저장** - 1번 탭 *Save with terminations applied (.sNp)...*(선택한 모델) 또는
3번 탭 *Save the model with these terminations applied*(Apply to의 모델, 전체면 1번 탭에서 선택한 모델).

* Termination 포트에 3번 탭 부하(short, open, R, L, C, R‖C, R+C, Z0)를 달고 그 포트를 떼어 낸 S-파라미터를 새 Touchstone으로 씁니다.
  `S' = S_KK + S_KT Γ (I − S_TT Γ)⁻¹ S_TK` (복소수 그대로). Signal 포트는 이름 그대로 Z0 기준으로 남습니다.
* 모델별 설정(Apply to)과 연결 모델의 이어받은 설정을 따릅니다. 포트마다 Z0가 다르면 첫 포트의 Z0로 맞춰 씁니다.
* **저장할 때마다 정합성 검사를 자동으로 합니다**: 저장한 파일을 다시 읽어 프로젝트 사본에 넣고(원래 모델의 net/side와 모델별 설정 그대로),
  원래 모델(분석하면서 종단)과 같은 시나리오로 모든 곡선(IL, RL, XT, PSXT, PSNEXT/PSFEXT, VTF-IL/RL/XT/PSXT …)을 비교해
  가장 큰 차이(dB)와 그 곡선을 알려 줍니다(−150 dB 아래 값은 제외). 0.01 dB를 넘거나 빠진 곡선이 있으면 경고합니다.
  테스트 채널에서는 1368개 곡선이 5×10⁻⁷ dB 안으로 일치했고, 부하 하나를 틀리게 넣은 파일은 27 dB 차이로 바로 잡혔습니다.
  **행렬 전체 비교**도 같이 합니다: 원래 모델을 *포트 하나씩 차례로* 종단하는 다른 계산(`S' = S_KK + S_Kt g S_tK / (1 − g S_tt)`, short/open 정확)으로
  만든 행렬과 저장 파일의 행렬을 **모든 원소(OUT끼리, quiet net 포트 포함), 모든 주파수, 크기와 위상**까지 비교해
  최대 |ΔS|, 최대 dB 차, 최대 위상 차와 그 원소를 알려 줍니다(|ΔS| 1e-6 넘으면 경고). 곡선으로는 안 보이는 위상 오류나
  곡선에 쓰이지 않는 원소의 오류도 잡힙니다. 테스트 채널: 37×37 × 301점에서 |ΔS| 7×10⁻¹³, 위상 3×10⁻¹⁰°.
* 저장 후 프로젝트에 모델로 추가할지 묻습니다. nodal 해석(부하 어드미턴스 + Kron 축소)과도 1e-6 안으로 맞는 것을 테스트로 확인했습니다.
* 시나리오와 무관합니다(IN/OUT, idle 부하, VTF의 Ron/ODT는 넣지 않음).
* **저장 형식은 원본을 따릅니다**: 원본 파일의 숫자 형식(MA / RI / DB)과 주파수 단위(Hz / MHz / GHz …)로 씁니다.
  연결 모델을 .sNp로 저장할 때는 첫 번째 part의 형식을 따릅니다. 유효숫자 12자리라 형식 변환으로 생기는 차이는 무시할 수준입니다.

**Apply to: 전체 모델 / 모델별 설정** - 1~3번 탭 위의 *Apply to*로 설정을 어디에 적용할지 고릅니다(세 탭이 같은 값을 씁니다).

* *All models (shared)*: 포트 이름 기준으로 모든 모델이 같이 쓰는 설정입니다(revA/revB처럼 같은 보드의 버전 비교에 편함).
* *<모델> only*: 그 모델의 포트만 나오고, 여기서 정한 Signal/Termination, IN/OUT, 부하는 **그 모델에만** 적용됩니다.
  그 모델에서는 shared 설정보다 우선합니다. PKG, 보드, PKG+보드처럼 포트 이름이 겹치는 모델을 따로 잡을 때 씁니다.
* *Set for* 칸: 모델 보기에서는 `this model`(그 모델 자체 설정) / `shared`, 전체 보기에서는 자체 설정을 가진 모델이 `own: pkg`처럼 표시됩니다.
  2번 탭은 칸에 `(this model)`이 붙습니다.
* *Use the shared setting*: 고른 포트의 모델 자체 설정을 지우고 shared 설정을 따르게 합니다.
* 모델 이름을 바꾸면 자체 설정도 따라가고, 모델을 지우면 같이 지워집니다. 분석, TDR, 다이어그램 모두 모델별 설정을 씁니다.
* **연결 모델은 part의 설정을 이어받습니다.** 연결 모델의 포트는 어느 part의 어느 포트에서 왔는지 기억하고, 설정을
  `그 모델 자체 → part 자체 → part의 part 자체 … → shared → 이름 기본값` 순서로 찾습니다.
  그래서 *pkg only* / *brd only*로 잡아 둔 Signal/Termination, 부하, IN/OUT이 `ch = pkg + brd`에도, `ch2 = ch + dram`에도
  몇 단계를 붙이든 그대로 적용되고, 연결 모델에서 따로 잡으면 그게 우선합니다. *Set for* 칸에 `from pkg`처럼 출처가 나옵니다.
  part로만 쓰여 분석에서 빠진 모델도 *Apply to* 목록에 `(part, not analysed)`로 나와서 계속 고칠 수 있습니다.

**1 · Ports: signal / termination** - 모델(`.sNp`)을 추가하고, 포트를 골라 **Signal** 또는 **Termination**을 누릅니다.
VDD/VSS/VCC/GND/PWR/VREF, NC/UNUSED/DUMMY가 들어간 포트는 처음부터 Termination이고, 나머지는 Signal입니다.

**다이어그램 (Diagram...)** - 1번 탭에서 고른 모델이 어떻게 구성됐는지 그림으로 보여 줍니다(Connect 창의 *Preview diagram...*도 같음).

* net 하나가 한 줄입니다. PKG+보드면 `DQ0`가 die → bga ─ ball → dram으로 한 줄에 이어지고, 연결은 회색 선입니다.
* 모델의 포트로 남은 끝에는 고른 시나리오에서 분석이 그 포트를 어떻게 다루는지 색으로 적힙니다:
  IN(초록), OUT(파랑), idle drop 부하(보라), quiet net → Z0(회색), Termination 부하(갈색: Short to GND, Open, R …), net 없는 Signal → Z0(주황).
* **빨강**: 다른 part를 향한 쪽(PKG의 ball 쪽, 보드의 ball 쪽)인데 연결되지 않은 포트입니다. 빠진 연결을 찾을 때 씁니다.
  *Only rows with a red end*로 그런 줄만 볼 수 있습니다.
* 같은 net 이름이면 연결이 없어도 같은 줄에 놓여서, 빠진 연결이 양쪽 빨간 끝으로 바로 보입니다.
* *Show nets*로 net 검색(`dq`, `DQS*`, `re:^CA\d`), Ctrl+휠 확대, 드래그 이동, 포트에 마우스를 올리면 상세 정보가 나옵니다. SVG / PNG로 저장할 수 있습니다.
* 연결 모델을 다시 part로 쓴 모델(`ch2 = ch + dram`)은 원래 조각(pkg, brd, dram)을 모두 상자로 그리고,
  안쪽 연결 모델(`ch`)은 파란 점선 틀로 묶어 보여 줍니다. 안쪽 연결과 바깥 연결이 모두 선으로 나옵니다.
* 연결 모델이 아닌 모델은 상자 하나에 포트를 side별로 왼쪽/오른쪽에 그려서 Termination과 IN/OUT을 확인하는 데 씁니다.

**PKG + 보드 연결 (Connect models...)** - 1번 탭 모델 목록 아래 *Connect models...*로 여러 모델을 포트끼리 이어 한 모델로 만듭니다.

* 위쪽 *Parts*에서 이을 모델을 체크합니다(2개 이상, die → PKG → 보드처럼 3개 이상도 가능).
* 왼쪽(A)과 오른쪽(B)에서 각각 모델을 고르고 포트를 **고른 순서대로** 잡은 뒤 *Add connection*을 누르면 그 순서대로 짝이 생깁니다.
  * Shift-클릭: 드래그한 방향 순서(위→아래로 잡으면 오름차순, 아래→위면 내림차순)
  * Ctrl-클릭: 클릭한 순서
  * 검색 + Enter(*Select matches*): 파일 순서. *Add matches*는 지금 고른 것 뒤에 붙입니다.
  * 고른 순서는 `#` 칸에 번호로 보입니다. 양쪽 개수가 같아야 *Add connection*이 켜집니다.
* *Auto-match*: 양쪽에서 side 토큰을 하나씩 고르면(예: PKG `bga` ↔ 보드 `ball`) **net 이름이 같은 포트**끼리 이어 줍니다.
  한 net에 같은 side 포트가 여러 개면(VSS 등) 파일 순서대로 짝짓습니다.
* *Similar net names too*(기본 켜짐): 철자가 달라도 같은 net이면 이어 줍니다. 이름이 완전히 같은 net을 먼저 잇고, 남은 net끼리 유사도가 높은 순으로 1:1로 짝짓습니다.
  * 번호(index)와 차동 극성이 같아야 합니다. `swck/swckb` = `wck_t/wck_c` = `wck_p/wck_n` = `pwck/nwck` = `wck0t/wck0c` = `dqs_t0/dqs_c0`
    (`b`는 짝이 되는 이름이 파일에 있을 때만 극성으로 봅니다. 그래서 `DQ3_A`/`DQ3_B`의 B는 채널로 남습니다. 짝 없는 `_n`은 `reset_n`처럼 active-low로 봅니다.)
  * 앞에 붙은 짧은 접두어(`s`dq0, `p`wck)와 `lp5x_` 같은 태그는 무시합니다. `lp5x`의 5는 번호로 보지 않습니다. `cha_dq3` ↔ `DQ3_A`처럼 채널 문자도 맞춥니다.
  * 같은 이름으로 보는 단어: `clk`=`ck`, `rst`=`reset`, `dm`=`dmi`
  * 뒤가 다른 단어는 다른 net입니다: `dq`≠`dqs`, `ck`≠`cke`, `ca`≠`cab`
  * 연결 목록의 *Match* 칸에 `exact net name` / `similar 0.86` / `manual`이 표시됩니다. similar는 노란색으로 표시되니 확인하고, 후보가 동점이었던 행은 빨간색이니 꼭 확인하세요.
  * 틀린 행은 지우고 손으로 잡아 넣으면 됩니다.
* 연결 목록에서 행을 골라 *Remove selected*(Delete 키)로 빼고, 다시 잡아 넣으면 됩니다. 이미 연결된 포트는 기본으로 목록에서 숨깁니다.
* *Connect*를 누르면 새 모델이 생기고, 이어지지 않은 포트는 원래 이름 그대로 새 모델의 포트가 됩니다
  (두 파일에 같은 이름이 있으면 `이름~모델` 꼬리가 붙습니다). 그래서 기존 Signal/Termination, IN/OUT 설정이 그대로 적용됩니다.
* *Stop analysing the parts on their own*(기본 켜짐): PKG/보드 단품은 로드는 되지만 1~5번 탭 분석에서는 빠집니다.
  모델별로 *Analyse this model*로 다시 켤 수 있습니다.
* 주파수: 첫 번째 part의 주파수 점을 쓰고, 다른 파일은 모든 파일이 공통으로 덮는 구간 안에서 그 점들로 보간합니다
  (|S|와 unwrap한 위상을 각각 선형 보간). 공통 구간 밖 점은 버립니다. 보간·버림이 있었으면 연결 후 알려 줍니다.
* 기준 임피던스: 첫 번째 part의 Z0로 맞춥니다. 다른 Z0 파일은 자동으로 재정규화합니다.
* *Edit connections...*로 나중에 연결을 고칠 수 있고, *Save connected model as .sNp...*로 결과를 Touchstone 파일로 저장할 수 있습니다.
  프로젝트에는 연결 목록만 저장되고, 열 때 part 파일에서 다시 계산합니다.
* 연결 모델의 포트 net / side는 이름을 다시 읽지 않고 **각 part의 매핑을 그대로 이어받습니다**
  (PKG의 `sa0_die1_1310_t1`은 side `die1`, 보드의 `U1100_B3_DQ0`은 side `U1100`).
  PKG와 보드는 이름 규칙이 달라서 섞어 읽으면 `DM0`, `N`, `P` 같은 토큰을 side로 잘못 잡기 때문입니다.
  연결로 이어진 경로는 net 이름 하나로 묶이고, **마지막 part(보드)의 net 이름**을 씁니다(PKG `sa0` ↔ 보드 `DQ0` → 양 끝 모두 `DQ0`).
  그래서 die 쪽과 U1100 쪽이 같은 net의 IN/OUT으로 짝지어집니다. part의 Port mapping을 고치면 연결 모델도 따라 바뀌고,
  예전 버전으로 저장한 프로젝트도 열 때 다시 계산됩니다. 연결 모델의 Port mapping에서 규칙을 직접 고르면 그 규칙을 씁니다.
* 연결 안 된 포트는 Connect 단계에서 종단하지 않습니다. 새 모델의 포트로 남고, 다른 포트처럼 1~3번 탭 설정으로 처리됩니다.
  (Termination 포트는 그 부하, Signal 포트는 시나리오의 IN/OUT, idle 부하, 또는 Z0.)
  보드와 붙어야 할 PKG ball이 연결에서 빠지면 그 자리가 Z0 / short / open으로 계산되니 아래 다이어그램으로 확인하세요.
* 계산: 모든 part를 block-diagonal S로 놓고, 연결된 포트 C와 나머지 K에 대해
  `S' = S_KK + S_KC (I − P S_CC)⁻¹ P S_CK` (P는 연결 쌍을 맞바꾸는 행렬). 독립적인 nodal 해석(노드 병합 + Kron 축소)과 비교해 검증했습니다.

**2 · Signal IN/OUT** - Signal 포트만 나옵니다. 위에서 시나리오를 고르고, 포트를 골라 **IN / OUT / Neither**를 누릅니다.
표에는 시나리오마다 열이 하나씩 있어서 WRITE와 READ를 나란히 볼 수 있습니다.

* 모델을 처음 추가하면 `DEFAULT` 시나리오가 생깁니다(이름에 끝 토큰이 있으면 첫 쪽 = IN, 나머지 = OUT). 손대기 전까지는 포트 역할이 바뀌면 따라서 다시 채워집니다.
* WRITE / READ 같은 시나리오는 *Add...*로 만들고 검색으로 채웁니다. 예를 들어 READ에서는
  `re:^U1100_.*DQ` → IN, `re:^U1_.*DQ` → OUT 처럼 지정합니다. 툴은 이름으로 DQ/CA 같은 분류를 하지 않습니다.
* 같은 net의 IN 포트가 victim의 드라이버, OUT 포트가 리시버입니다.
  IN이 없는 net은 그 시나리오에서 쉬는(quiet) net이고, 표 아래에 확인 결과(OUT만 있음, IN이 둘 등)가 나옵니다.
* **Multi-drop**(3개 이상 side가 있는 net이 있을 때만 보임): IN도 OUT도 아닌 drop 포트에 걸 부하를 시나리오별로 정합니다. 예를 들어 rank1은 Open입니다.
* **Speed**: 기본 Gbps 하나를 정합니다. CA처럼 속도가 다른 net은 그 포트를 골라 *Set*으로 따로 줍니다
  (예: LPDDR5X에서 CA, CK = DQ/4, CS = DQ/8). Nyquist = Gbps / 2 (NRZ).
* *Compute*로 계산합니다. 4/5번 탭을 열 때 설정이 바뀌었으면 자동으로 다시 계산합니다.

**3 · Termination** - Termination 포트만 나옵니다. 포트를 골라 부하를 정하고 **Apply**를 누릅니다.

| 종류 | 의미 |
|---|---|
| Z0 | 기준 임피던스로 종단 (포트 제거) |
| Short | GND에 단락 |
| Open | 개방 |
| R / L / C | 해당 소자로 종단 (값은 `40`, `1p`, `2.2n`, `1meg` 형식) |
| R + C 직렬, R ∥ C | RC 조합 |

* 기본값: VDD/VSS/… = Short, NC/UNUSED/… = Open, 그 밖에 Termination으로 바꾼 포트 = Z0.
  *Back to default*로 되돌립니다.
* 계산식은 `S' = S_KK + S_KT Γ (I − S_TT Γ)⁻¹ S_TK`입니다. C와 L은 주파수마다 Γ를 다시 계산합니다.

**4 · Select** - 곡선을 하나씩 고르지 않고 **조건으로** 고릅니다.

* 차원별 체크: 모델 × 시나리오 × 지표 × 관측 위치,
  그리고 victim 이름(glob `DQ[0-3]`, `RDQS*` 또는 `re:정규식`).
* 개별 aggressor 곡선(NEXT, FEXT, 시나리오 XT)은 수가 많으므로 아래 방식으로 줄입니다.
  * victim마다 **최악 K개**
  * **dB 임계값** 이상
  * 전부
  * 없음(매트릭스에서만 선택)
  * aggressor 이름 필터도 함께 걸 수 있습니다.
* **Preview**: 선택 결과입니다. 지표별로 묶고 그 안에서 Nyquist 최악값 순으로 정렬합니다(IL은 낮은 값이 나쁨).
  체크를 끄면 그 곡선이 빠집니다.
* **Crosstalk matrix**: victim(행) × aggressor(열) 히트맵입니다. 값은 victim Nyquist 기준 dB입니다.
  셀을 체크해 추가하고, 행/열 헤더 클릭으로 한 줄을 통째로 켜고 끕니다.
* **Scenario breakdown**: victim 하나의 시나리오 PSXT를 aggressor별 값, power 기여율 %,
  누적 %로 보여줍니다. 상위 K개나 체크한 행을 그래프 선택에 추가할 수 있습니다.
* 선택 조건은 **프리셋**으로 프로젝트에 저장됩니다. 마지막 선택도 자동 저장됩니다.
* 고른 곡선은 모델과 무관한 키로 저장됩니다. 그래서 한 번 고르면 선택된 모든 모델에서 같은 곡선이 나와 겹쳐 그려집니다.

**5 · Output**

* **HTML 리포트** - 파일 하나로 공유할 수 있는 **플롯 빌더**입니다.
  * 기본으로 **모든 곡선**(모든 모델의 IL/RL/PSXT/PSNEXT/PSFEXT/XT)이 페이지에 들어갑니다.
    4번 탭 선택은 처음 열 때의 그래프 창으로만 쓰입니다(*Plots to open with*에서 체크한 차원별로 창 하나).
    *Put every curve in the page*를 끄면 선택한 곡선만 넣어 파일이 작아집니다.
  * **+ New plot**으로 빈 그래프 창을 만들고, 창을 클릭해 대상으로 고른 뒤(파란 테두리, 왼쪽 위 *Adding to*),
    왼쪽 곡선 목록에서 곡선을 클릭하면 넣고, 다시 클릭하면 뺍니다. Shift-클릭은 마지막 클릭부터 범위 전체를 넣습니다.
  * 목록은 검색(단어 AND, `/정규식/`)과 Scenario / Metric / Observed at / Models 칩으로 좁히고,
  * **검색 문법**: 단어는 모두 맞아야 하고(AND), 쉼표는 "또는"입니다.
    * `←` `→` 대신 `<-` `->`로 칩니다. `|`, `<-`, `->`로 이어진 단어는 한 덩어리(구)이고, 그 옆의 net 이름은 **이름 전체**로 맞춥니다:
      `DQ10 <-` = victim이 DQ10, `<- DQ10` = aggressor가 DQ10, `| DQ10` = DQ10 자신의 곡선(DQ100은 안 잡힘).
    * `@rx` / `@tx`: 그 시나리오에서 victim이 받는 쪽 / 구동하는 쪽(`@DRAM`처럼 위치 이름도 됨). IL은 `tx->rx`.
    * 예: `VTF-XT@rx | DQ10 <-`(DQ10이 받는 VTF 크로스톡 전부, WRITE는 DRAM 쪽 · READ는 SoC 쪽),
      `VTF-XT DQ10 <- CA0`, `VTF-RL@tx | DQ10`, `/^WRITE VTF-PSXT.*DQ[0-3]$/`(정규식의 `^ $`는 곡선 이름의 처음과 끝).
    *Add listed* / *Remove listed*로 보이는 곡선을 한꺼번에 넣거나 뺍니다.
  * 기본은 **모두 실선**이고, 색은 창 안의 곡선(모델 포함) 순서대로 같은 팔레트(파랑, 빨강, 초록, 주황 …)입니다.
  * **곡선 고르기(ADS / 파형 뷰어처럼)**: 그래프에서 곡선을 클릭하거나 범례 항목을 클릭하면 그 곡선이 선택되고,
    **Ctrl(⌘)-클릭**으로 더하거나 빼고, **Shift-클릭**으로 범위(곡선 순서)를 고릅니다. 고르지 않은 곡선은 흐려집니다.
    선택하면 그래프 바로 위에 막대가 나옵니다: 색 견본(한 번 클릭) / 아무 색 / width / style / *Show* / *Hide* / *Reset* /
    *Remove* / *copy to… / move to…* / *All*(창의 곡선 전부) / ✕(선택 해제, **Esc**도 됨). 모두 선택한 곡선 전부에 적용됩니다.
    * 범례 항목 **더블클릭**은 그 곡선을 숨기기 / 보이기입니다.
    * 범례에는 곡선들이 **서로 다른 부분만** 나오고(`CA0 (FEXT) [revA]`), 같은 부분(`WRITE VTF-XT@DRAM | DQ3 ← …`)은 범례 제목으로 갑니다.
      마우스를 올리면 전체 이름이 나옵니다.
    * *click on plot adds*(커서)를 켜 두거나 Alt를 누른 채 클릭하면 그래프 클릭은 커서를 놓습니다.
  * 창 아래 *Traces* 목록도 같은 선택을 씁니다: 이름 클릭 = 그것만, Ctrl-클릭 = 더하기/빼기, Shift-클릭 = 범위, *all* = 전체.
    곡선마다 **색 / 굵기 / 선 스타일**, 숨기기(●), 테마 값으로(↺), 빼기(×)도 있습니다. 이름은 줄여 쓰지 않고 줄바꿈하며
    서로 다른 부분은 굵게, 같은 부분은 흐리게 나옵니다. 목록 칸은 오른쪽 아래를 끌어 늘릴 수 있습니다.
    이 목록은 범례 역할도 합니다. 그래프 안 범례는 *Legend: Auto*일 때 곡선 12개 이하인 창에만 나옵니다.
    창 폭이 좁으면(열 4개 등) 범례는 그래프 아래로 가고, 그래프 크기가 줄지 않게 창이 그만큼 길어집니다.
  * 모델 이름은 서로 다른 부분만 짧게 씁니다(`board_…_revA` → `revA`). 전체 이름은 페이지 위 설명줄에 있습니다.
  * **여러 창 한꺼번에**: 창을 클릭하면 그 창만 대상, **Ctrl(⌘)-클릭**으로 창을 더하고 빼고, **Shift-클릭**으로 사이 창을 모두 고릅니다
    (*Select all plots*는 전체). 고른 창은 파란 테두리이고, 곡선 목록을 클릭하면 **고른 창 모두에** 넣습니다(모두에 이미 있으면 모두에서 뺌).
    *Add listed* / *Remove listed*도 고른 창 모두에 적용됩니다. 일부 창에만 있는 곡선은 목록에서 반쯤 칠해진 체크로 보입니다.
  * 위쪽 *Selected plots* 막대: 고른 창들의 **X 최소/최대, X linear/log, Y 최소/최대**를 한 번에 *Apply axes*(빈 칸 = 자동),
    *Clear curves*(곡선 모두 빼기), *Delete plots*(창 삭제). 축 설정은 창마다 저장되고 레이아웃 Save/Load에도 들어갑니다.
  * 창마다 제목, Y 최소/최대, *Copy*(창 복제), *CSV*, *Clear*, ×(창 삭제)가 있습니다. 열 수 / 높이 / Nyquist 표시선 / 라이트·다크 테마도 바꿀 수 있습니다.
  * **그래프 CSV**: 창의 *CSV*는 **그 창에 보이는 곡선**을 내려받습니다(`<페이지 제목>_<창 제목>.csv`, 엑셀에서 바로 열리게 UTF-8 BOM).
    * 곡선들의 X가 같으면 `X, 곡선1, 곡선2, …`(X 열 하나 + 곡선마다 한 열), 다르면(예: 내장 엔진과 SPICE) 곡선마다 `이름 | X`, `이름` 두 열입니다.
    * **지금 보이는 X 범위만** 들어갑니다: 확대(zoom)했거나 X 범위를 정했으면 그 구간, 아니면 전체. 숨긴 곡선은 빠집니다.
    * 값은 페이지에 들어 있는 값 그대로입니다(Y는 0.01 단위; TDR / SBR 페이지는 곡선당 최대 4000점으로 줄인 것). 전체 해상도는 GUI의 *Save CSV*로 받습니다.
    * 위쪽 *Selected plots* 막대의 *Export curves*는 고른 창 모두를 한 파일로(창마다 `제목, Y 이름` 줄 + 표 + 빈 줄) 내려받습니다.
  * 만든 창과 스타일은 브라우저에 자동 저장되어 같은 파일을 다시 열면 그대로입니다.
    *Layout → Save*로 JSON을 받아 두면 다른 리포트(예: revC 모델로 다시 만든 리포트)에서 *Load*로 같은 구성을 불러옵니다.
    곡선은 이름(모델 + 시나리오/지표/위치/victim/aggressor)으로 찾으므로 없는 곡선만 빠집니다. *Reset*은 처음 구성으로 돌아갑니다.
  * **바구니(Picks) — 검색해서 담고, 한 번에 넣기/빼기**: 검색창에 `IL DQ` 입력 → **Enter**(또는 *+ Pick listed*) → `IL DM` → Enter …
    이렇게 여러 번 담으면 검색창 아래에 담은 묶음이 `IL DQ 144 ×`처럼 쌓입니다(×로 묶음 빼기). 그다음
    *Add picks to plot*(선택된 창 모두에 한 번에 넣기), *Remove picks from plot*(한 번에 빼기), *Show picks*(담은 곡선만 목록에),
    *Clear picks*. *Make plots*도 *from the picks*로 담은 곡선만 나눠 그릴 수 있습니다(첫 묶음을 담으면 자동으로 바뀜).
    * 검색은 글자 포함이라 `DQ`는 `DQS`도 잡습니다. DQ만 원하면 `/DQ\d/`처럼 정규식(슬래시로 감쌈)을 쓰거나 Net group 칩을 쓰세요.
  * **모델 이름 줄이기**: 자동으로 모든 모델에 공통인 앞·뒤·가운데 부분을 빼고 보여 줍니다
    (`SoC_LP5X_PKG_typA_rev3_board_v2_ch0_extracted` → `typA_ch0`). 직접 정하려면 위 막대의 *Model names*에서
    모델마다 짧은 이름을 적습니다(목록, 칩, 범례, 창 제목에 쓰이고 자동 저장·레이아웃 Save/Load에 들어감). 전체 이름은 맨 위 *model names*를 펼치면 보입니다.
  * **한 번에 많이 그리기 (Make plots)** — 왼쪽 목록 위 파란 상자:
    1. 칩으로 거릅니다. **칩 클릭 = 켜기/끄기, 더블클릭 = 그것만**(다시 더블클릭 = 모두), 줄 끝 *all* = 모두 켜기.
       *Net group* 칩(CA/CK/WCK/DQS/DQ/DM …)과 *Channel* 칩은 net 이름에서 자동으로 만듭니다
       (`LP5X_DQ3_A` → DQ / A, `swckb0` → WCK, `CH1_DM0` → DM / 1). 검색창에서 쉼표는 "또는"입니다(`DQ, DM`).
    2. 모델 이름이 같은 개수의 부분으로 나뉘면(`pkgA_ch0` … `pkgD_ch3`) *Model part 1*(pkgA..D), *Model part 2*(ch0..3) 칩도 생깁니다.
    3. *one plot per*에서 나눌 기준을 고르고(Model, Model part, Metric, Scenario, Observed at, Net group, Channel, Curve)
       *colour by*로 같은 값끼리 같은 색을 고른 뒤 *Make plots* → 조합마다 창이 하나씩 **새 시트**(또는 이 시트)에 생깁니다.
    * 예) DQ·DM만, IL만 → *Model* 기준 → 모델마다 창 1개(16개). *Model part 2* 기준 + *colour by Model part 1* → 채널마다 창 1개에 패키지 4종이 색별로.
  * **시트(페이지)**: 위의 *Sheets* 줄에서 *+ Sheet*로 시트를 더하고, 탭을 눌러 오가고, **더블클릭으로 이름을 바꾸고**, 현재 시트의 ×로 지웁니다.
    시트마다 그래프 창이 따로 있고, 새 시트는 빈 창 하나로 시작합니다. 탭 옆 숫자는 그 시트의 창 수입니다.
    * **창을 다른 시트로**: 창의 제목줄(제목칸 바깥 빈 곳)을 **끌어 시트 탭에 놓으면 이동**, **Ctrl(⌘)을 누른 채 놓으면 복사**입니다
      (그 창이 선택돼 있으면 선택된 창들이 같이 갑니다). *Selected plots* 막대의 *Copy plots to sheet… / Move plots to sheet…*로도 되고,
      *(new sheet…)*를 고르면 이름을 묻고 새 시트를 만들어 보냅니다. 복사는 곡선·스타일·축·커서를 모두 가져갑니다.
    * Clean view에서는 시트 탭이 숨고, 시트가 여러 개면 페이지 제목 아래에 지금 시트 이름이 나옵니다.
    * 시트는 브라우저 자동 저장과 레이아웃 Save/Load에 들어갑니다(예전 레이아웃 파일은 시트 하나로 열립니다).
  * **곡선을 다른 창으로**: 곡선을 고르고 선택 막대의 *copy to… / move to…*에서 대상 창을 고릅니다(다른 시트의 창도 됨,
    *(new plot)*은 바로 옆에 새 창). 색·굵기·선 모양이 그대로 가고, 대상 창에 이미 있는 곡선은 그대로 둡니다.
  * **커서**: 창마다 그래프 아래 *Cursors* 칸에서 X값을 넣고 *Add*(Enter)하면 세로 점선 커서가 생깁니다.
    **마우스로**: 커서 선(±6 px)이나 위의 `C1: x` 라벨을 잡고 **끌면** 옮겨지고, 끄는 동안 점과 값 표가 따라 바뀝니다(선 근처에서 포인터가 ↔로 바뀜).
    그래프 위를 **Alt+클릭**하면(또는 *click on plot adds*를 켜 두면 그냥 클릭) 그 X에 새 커서가 생기고, 버튼을 누른 채 끌어 자리를 잡을 수 있습니다.
    마지막으로 잡은 커서는 파란 굵은 선으로 표시되고, **←/→**로 첫 번째 보이는 곡선의 샘플 하나씩(Shift: 10개), **Delete**로 지웁니다.
    다른 곳을 클릭하거나 Esc를 누르면 놓입니다. 커서가 아닌 곳을 끄는 것은 지금처럼 확대(zoom)입니다.
    커서 위에 `C1: x값`, 커서와 각 곡선이 만나는 점에 점이 찍히고, 아래 표에 **곡선별 커서 위치 값**(선형 보간)이 나옵니다.
    커서가 2개면 `C2 − C1` 차이 열도 나옵니다. 표 머리의 X칸을 고치면 커서가 그 값으로 가고, ×로 지웁니다(숨긴 곡선은 빠짐).
    **정렬**: 표 머리의 `C1 ⇅`, `C2 ⇅`, `C2 − C1 ⇅`를 클릭하면 그 값이 **높은 순(▼) → 낮은 순(▲) → 원래 순서**로 바뀝니다
    (이름 열은 가나다순). *top* 칸에 숫자를 넣으면 정렬한 뒤 위에서 그만큼만 보여 줍니다(`… 11 more`). Clean view와 인쇄에도
    그대로 적용되고, 정렬·top은 창마다 따로 브라우저 자동 저장과 레이아웃 Save/Load에 들어갑니다.
    *Export CSV*는 `plot, trace, cursor, X, Y` 형식으로 표의 순서대로(top과 상관없이 전체) 내려받습니다(엑셀에서 바로 열리게 UTF-8 BOM).
    위쪽 *Selected plots* 막대의 *Cursor X → Add cursor / Clear cursors / Export cursors*는 **고른 창 모두에** 적용됩니다.
    커서는 창 복제(*Copy*), 브라우저 자동 저장, 레이아웃 Save/Load에 같이 들어갑니다.
    Clean view(와 인쇄)에서는 입력칸·버튼만 숨고 커서 선, 값 점, **값 표**(커서 X는 글자로)가 그대로 보입니다. 커서가 없는 창은 표 자리 없이 그래프만 나옵니다.
  * **Clean view**(캡처용): 위 막대의 *Clean view* 버튼 또는 키보드 **C**를 누르면 컨트롤 막대, 곡선 목록, 창별 제목칸·Y칸·버튼,
    곡선 목록(트레이스 표), Plotly 툴바, 빈 창이 모두 숨겨지고 **페이지 제목과 그래프(그래프 제목·축·범례)만** 남습니다.
    곡선 목록 자리까지 그래프가 넓어집니다. **Esc**나 **C**를 다시 누르면 돌아오고, 오른쪽 위 구석에 마우스를 올리면 *Show controls* 버튼도 보입니다.
    브라우저 인쇄(Ctrl+P, PDF 저장)도 자동으로 같은 깔끔한 모양으로 나옵니다.
  * 화면 밖 그래프는 그리지 않아 창이 많아도 무겁지 않습니다. 곡선 값은 0.01 dB 단위로 압축해 넣습니다.
  * TDR 리포트(6번 탭 *Save HTML...*)도 같은 페이지입니다(처음 창: 전체 포트 + 포트별).
* **값 추출**: 주파수를 여러 개 입력(`2.67, 5.33, 800MHz`)하고 *각 곡선의 Nyquist* 열을 넣을 수 있습니다.
  데이터 사이 값은 dB 곡선을 선형 보간하고, 범위 밖은 빈칸입니다. CSV는 Excel에서 바로 열립니다(UTF-8 BOM).
* **Eye correlation** - SPICE(또는 실측) eye 데이터가 비트별로 **손실(IL), 반사(RL), 크로스톡(PSXT)** 중
  무엇을 가장 잘 따르는지 판정하고, PSXT를 **aggressor별 기여**로 나눠 보여 줍니다.
  비트 = 시나리오의 victim net 하나(IL은 IN → OUT, RL은 IN 포트(@TX), PSXT는 OUT 포트(@RX)).
  * **eye 데이터 CSV**: 한 줄에 비트 하나. 필수는 `net`과 `eye_ps`(eye width) 또는 `eye_mv`(eye height) 중 하나 이상,
    선택은 `scenario`, `model`, `byte`, `rx`. 열 이름은 느슨하게 읽습니다
    (`Bit`, `Eye Width (ps)`, `EW`, `EH [mV]` 등, 대소문자·공백·단위 무시). 쉼표/세미콜론/탭, UTF-8 / CP949(Excel 한글) 모두 됩니다.
    ```
    model,scenario,net,eye_ps,eye_mv
    revA,WRITE,DQ0,52.3,61
    revA,WRITE,DQ1,49.8,58
    ```
    * **여러 모델을 한 번에** 봅니다: `model` 열이 줄마다 모델을 정하고, 모든 모델의 비트가 한 상관 분석에 들어갑니다
      (HTML 리포트에서 모델별 색, in-byte r은 모델을 따로 묶음). 모델 이름은 별칭의 일부여도 됩니다
      (`revA` → `lp5_revA`, `lp5_revA_x16` → `lp5_revA`; 둘 이상에 맞으면 그 줄은 건너뛰고 알려 줍니다).
      숫자는 이어 붙여 읽지 않습니다(`ch1`은 `ch10`에 맞지 않음).
    * **묶음(set) 비교 - PKG / 보드 / 전체 채널**: eye는 `ch0`~`ch3`로 적고, S-parameter를 `pkg_ch0`~`pkg_ch3`,
      `board_ch0`~`board_ch3`, `full_ch0`~`full_ch3`처럼 넣어 두면 `ch0`은 묶음마다 하나씩(pkg_ch0, board_ch0, full_ch0)
      맞습니다. 이때는 건너뛰지 않고 **묶음마다 따로** 상관을 계산하고(각 묶음 안에서 ch0~ch3을 함께), 묶음끼리 비교합니다.
      ```
      model,scenario,net,eye_ps
      ch0,WRITE,DQ0,52.3
      ch1,WRITE,DQ0,49.8
      ```
      * 묶음 이름은 모델 이름에서 eye가 적은 부분을 뺀 나머지입니다(`pkg_ch0` - `ch0` → `pkg`, `SoC_PKG_ch0_ext` → `SoC_PKG_ext`).
        모델 이름의 순서나 구분자는 상관없고, 그 나머지가 채널마다 같아야 한 묶음이 됩니다.
      * 줄 대부분이 모델 하나를 적은 경우(`revA`, `revB` …)는 묶음으로 보지 않습니다. 이때 여러 모델에 맞는 줄은 예전처럼
        건너뛰고 알려 줍니다. 묶음 모드에서 `full_ch1`처럼 모델 하나를 적은 줄은 그 모델의 묶음에만 들어갑니다.
      * 어떤 묶음에서 net 이름이 맞지 않으면(PKG 단품의 net 이름이 `sa0`처럼 다를 때) 그 묶음의 줄만 `[pkg_ch0]` 표시와 함께
        건너뛰었다고 알려 줍니다. 1번 탭에서 net 이름을 맞추면 들어갑니다.
      * **판정**: 묶음마다 6개 후보(IL/RL/PSXT × @Nyq/@wtd) 중 가장 강한 것(물리 방향의 r)을, 모든 묶음에 있는 같은 줄에서 비교합니다.
        줄을 1000번 다시 뽑아 매번 가장 강한 묶음이 이기는 비율(*first in*)과, 1·2위 차이의 95 % 구간으로
        *clear / leads, not settled / tie / nothing follows / too few bits*를 정합니다.
        두 묶음의 같은 값이 줄마다 함께 움직이면(r ≥ 0.9) eye로는 둘을 구분할 수 없다고 메모를 남깁니다.
      * **해석**: PKG 단품, 보드 단품의 VTF는 반대쪽 끝을 시나리오의 VTF 종단으로 계산한 값이지 나머지 채널을 붙인 값이 아닙니다.
        단품이 전체 채널보다 앞서면 eye가 따르는 차이가 그 부분에서 온다는 뜻입니다. 전체 채널이 앞서면 두 부분이 합쳐진 결과를 따른다는 뜻입니다.
      * **결과**: HTML 리포트 위쪽에 *Which set the eye follows* 카드가 생깁니다. 묶음별 best, r, first in, 각 묶음 자체의 판정,
        6개 후보의 r이 나오고, 후보마다 가장 강한 묶음이 표시됩니다(마우스를 올리면 재표본 중 그 묶음이 가장 강했던 비율).
        행을 누르거나 위 막대의 *Set*에서 묶음을 고르면 아래 표와 그래프가 그 묶음으로 바뀝니다.
        강조(Highlight)는 `ch1 DQ3`처럼 eye가 적은 이름으로 걸려서, 묶음을 바꿔도 유지됩니다.
        GUI 표 맨 위, CLI 요약 맨 앞에도 묶음 비교가 나옵니다.
        CSV에는 `set`, `row_model` 열이 추가되고, `_stats.csv`에는 `set` 열과 `set_compare` 행이 추가됩니다.
    * `model` 열이 없는 줄은 *Rows with no model column*에서 고른 모델로 봅니다. 분석 모델이 하나면 자동(`(auto: …)`)이고,
      여럿이면 모델 열을 넣거나 여기서 하나를 골라야 합니다.
    * `scenario` 열이 없으면 프로젝트 시나리오가 하나여야 합니다.
    * net 이름은 대소문자와 side 토큰(`DQ0_DRAM`)을 무시하고 맞춥니다. 못 맞춘 줄은 이유별로 알려 줍니다.
    * `byte` 열이 없으면 이름에서 추정합니다(DQ n → n // 8, DMI/DQS/RDQS/WCK n → n, 채널 문자 앞에: `A0`).
  * **두 가지로 읽습니다** (표에서 `@Nyq`, `@wtd`)
    * *at Nyquist*: 각 net 속도의 Nyquist에서 dB 값.
    * *data-spectrum weighted*: 전체 주파수를 데이터 스펙트럼으로 가중합니다(IEEE 802.3 ICN 가중치).
      `W(f) = sinc²(f/f_b) · H_TX(f) · 1/(1+(f/f_r)⁸)`, `f_r = (RX bandwidth) × f_b`.
      * `H_TX`(driver edge)는 에지 정의에 따라 다릅니다.
        * **0–100 %**: 선형 램프를 **입력값 그대로** 씁니다. `H_TX = sinc²(f·t_r)`, 0.2 UI면 `sinc²(0.2·f/f_b)`(20–80 % 환산 없음).
          RX off면 `W_k(f) = sinc²(f/f_b,k)·sinc²(0.2 f/f_b,k)`입니다.
        * **20–80 %**(10–90 %는 Gaussian으로 20–80 % 환산): IEEE 802.3의 `H_TX = 1/(1+(f/f_t)⁴)`, `f_t = 0.2365 / t_r(20–80 %)`.
      * IL, RL: `10·log10(Σ W|M|²Δf / Σ W Δf)`(가중 전력 평균).
      * **PSXT @wtd = ICN**: `10·log10(Σ_a (2/f_b,a) Σ W_a |XT_a|² Δf)`. aggressor마다 **자기 속도의 sinc²와 자기 에지**로
        가중하고(CA/CS처럼 느린 aggressor는 느린 스펙트럼), 리시버 필터는 victim의 것(`f_r = RX bandwidth × victim f_b`)입니다.
        802.3 ICN의 제곱(소스 스윙 대비 RMS 크로스톡 잡음 전력)이라 aggressor별 몫을 더하면 정확히 전체가 됩니다.
        속도가 모두 같으면 예전 가중 평균과 상수(`10·log10(2 Σ W Δf / f_b)`)만 다르므로 순위와 r은 같습니다.
      * `sinc²`: 랜덤 NRZ 데이터의 스펙트럼(f_b = 비트레이트, f_b에서 0). 클록(CK/WCK)도 입력한 속도의 랜덤 데이터로 봅니다.
      * *driver edge*: 채널 없이 본 드라이버 자체의 에지(데이터가 얼마나 빨리 바뀌는지). 10–90 %, 0–100 %(선형 램프)로 줘도 됩니다. 0(화면에 *off*)이면 TX 필터를 뺍니다.
        단위는 **ps**(모든 net에 같은 시간) 또는 **UI**(net마다 자기 속도의 UI 배수: 1번 탭에서 net별 속도를 넣었으면
        CA/CS/CK처럼 느린 net은 느린 에지, DQ/DM/DQS/WCK처럼 빠른 net은 빠른 에지)로 줍니다. 단위마다 값을 따로 기억합니다.
        예: SPICE 소스가 tr = 0.2 UI 선형 램프면 *0.2 UI*, *0-100 %* - 7 Gb/s net은 28.6 ps, 3.5 Gb/s net은 57.1 ps의 램프 그대로 들어갑니다.
        리포트 머리와 비트 표(`driver_edge_0-100_ps`, 20–80 %/10–90 %로 주면 `driver_edge_20-80_ps`)에 net별로 쓴 에지가 나옵니다.
        VTF에서 Driver를 R‖C로 주면 Ron·C_io 롤오프가 이미 VTF에 있으므로 **패드 C를 뺀 에지**를 줍니다(패드에서 잰 에지는 그 RC를 두 번 셉니다).
        S-parameter 기준이면 패드에서 잰 에지가 맞습니다.
      * *RX bandwidth f_r*: 리시버 입력의 대역폭(f_b의 배수). 802.3은 0.75(Nyquist는 0.5). 0(화면에 *off*)이면 RX 필터를 빼고 파일 최고 주파수까지만 봅니다. 가중치의 5 % 넘게 파일 최고 주파수 밖에 있으면 경고합니다.
    * 이 가중은 **PSXT에는 근거가 있고**(크로스톡을 랜덤 aggressor 데이터의 잡음으로 보면 잡음 전력 = ∫ 데이터 스펙트럼 × |XT|²),
      **IL과 RL에는 근사**입니다. IL은 Nyquist 값이 표준적인 읽기입니다.
  * **Victims**(victim 필터): `DQ*, DMI*`처럼 넣으면 그 net만 비트(행)로 봅니다. **aggressor는 필터와 상관없이 시나리오에서
    구동되는 모든 net**(2번 탭에서 IN 포트가 있는 net)이라, DQ/DM만 봐도 CA/CS/CK/WCK의 크로스톡이 PSXT에 더해집니다.
    그러려면 그 net들이 시나리오에서 구동(IN)되어 있어야 합니다. 비워 두면 모든 net입니다.
  * **크로스톡 기여표**: 비트마다 aggressor별 `XT @Nyq`, Nyquist에서의 몫(%), ICN 몫(dB, %), 누적 %를 큰 순서로 냅니다.
    공격자 종류(NEXT/FEXT)와 그 aggressor의 속도도 같이 나옵니다.
    리포트에서는 같은 분해를 **주파수 그래프**로도 봅니다(비트를 고르고 *Show*로 전환, 기본은 ICN 몫이 큰 8개, 범례 클릭으로 켜고 끔):
    * *|XT| (dB)*: aggressor별 크로스톡 곡선과 그 전력 합(PSXT).
    * *ICN density (dB re 1/GHz)*: `(2/f_b,a)·W_a(f)·|XT_a|²` - aggressor 자기 속도·에지, victim의 리시버. 곡선 아래 넓이가
      그 aggressor의 ICN 몫이라, 잡음이 **어느 주파수에서** 오는지 보입니다.
    * *cumulative ICN (%)*: DC부터 f까지의 넓이, 비트 전체 ICN 대비 %. 오른쪽 끝이 각 aggressor의 몫입니다
      (그래프는 곡선을 300점으로 줄여 그리므로 표와 0.몇 % 다를 수 있습니다).
    * 점선: victim의 Nyquist(파선)와 리시버 대역폭(점선).
  * **Save values CSV + HTML (no eye data)**: eye 데이터 없이 필터에 맞는 모든 victim의 IL/RL/PSXT @Nyq·@wtd 값과 기여표,
    그리고 같은 이름의 HTML(크로스톡 기여표·주파수 그래프·비트 표만, 비트는 ICN이 큰 순서)을 씁니다.
  * **판정**(시나리오 × 대상(eye_ps / eye_mv)마다): 후보 6개(IL, RL, PSXT × @Nyq, @wtd)를
    **물리적 부호로 돌린 r**(손실·반사·크로스톡이 적을수록 eye가 큼)로 줄 세우고,
    * 비트를 1000번 다시 뽑아(bootstrap, 시드 고정) 후보마다 1등 한 비율(*first in*)과, 메커니즘(손실 / 반사 / 크로스톡)끼리
      1등 비율을 셉니다. 1등과 2등의 r 차이 95 % 구간도 냅니다.
    * eye를 비트에 대해 1000번 섞어, 6개 중 최고 점수가 관측값만큼 나오는 비율(*chance p*)을 봅니다. 후보가 많으면
      하나쯤은 우연히 r이 높게 나오므로, 1등의 구간만 보는 것보다 엄격합니다.
    * **clear**: 1등이 75 % 이상 1등이고 2등과의 차이 구간이 0 위. **lead**: 50 % 이상. **tie**: 그 아래(같은 메커니즘의 읽기끼리는
      거의 같이 움직여서 흔합니다 - 그때는 메커니즘 판정을 보세요). **none**: 물리적 부호가 아니거나, 구간에 0이 있거나,
      chance p > 0.05. **models**(between models only): 모델이 둘 이상이고, 1등 후보가 모델마다 평균을 뺀 뒤(pooled within-model r)에는
      물리적 부호가 아니거나 구간에 0이 있음 - eye 차이가 모델 차이뿐이라 모델 사이에서 다른 지표는 모두 따라가므로
      메커니즘을 말할 수 없습니다(모델 안의 비트를 보거나 모델을 더 넣으세요). **few**: 모든 읽기가 있는 비트가 6개 미만.
      메커니즘 판정도 같은 기준입니다.
    * 주의 문구: byte 안에서 부호가 반대(in-byte r), 모델 안에서 따르지 않음(모델 차이에서 온 r), Spearman과 Pearson이 많이 다름
      (이상치), 비트 사이에서 거의 안 변하는 지표, 부호가 반대인 강한 후보(원인이 아니라 같이 움직이는 것).
  * **결과**(시나리오 × 대상 × 읽는 방법마다)
    * 지표별 Pearson r과 95 % 구간(Fisher z), Spearman ρ(순위), 기울기(ps/dB, mV/dB), 모델별 r(4비트 이상인 모델이 둘 이상일 때), 지표의 표준편차.
    * **in-byte r**: byte마다 평균 eye와 평균 지표를 뺀 뒤의 r. byte가 공유하는 것(Vref, strobe)을 빼고 봅니다.
      byte는 모델별입니다(revA의 byte 0과 revB의 byte 0은 다른 묶음).
    * 세 메커니즘 동시 선형 회귀(읽기마다 `eye ≈ a + b·IL + c·RL + d·PSXT`):
      계수, 표준화 β, **ΔR²**(그 항을 빼면 잃는 R² = 그 메커니즘만 설명하는 몫), R², adj R², **LOO R²**(leave-one-out,
      −1 아래는 `< -1`), **VIF**(지표끼리 같이 움직이면 커짐), 지표끼리의 r. 한 비트가 회귀를 좌우하면(leverage > 0.8) 그 비트를 적어 줍니다.
      LOO R²가 가장 좋은 읽기를 판정에 같이 적습니다.
  * GUI: 5번 탭 *Eye correlation* - *Correlate*는 판정 두 줄(1등과 메커니즘)과 후보 순위 표(+ 읽기별 회귀)를 보여 주고,
    *Save HTML report...*는 리포트(판정 카드와 메커니즘별 1등 비율, 순위 표, 읽기별 회귀와 ΔR², 2 읽기 × (3 지표 + 회귀)
    산점도, 워스트 비트 표시, byte/모델별 색, 비트 표, **Who makes the crosstalk**: 비트를 골라 aggressor별 몫 막대),
    *Save CSV...*는 비트 표(`<이름>.csv`), 기여표(`<이름>_xt.csv`), 통계(`<이름>_stats.csv`: `verdict`, `mechanism`, `single`, `fit`,
    `metric_vs_metric` 행)를 씁니다. *Save values CSV + HTML (no eye data)...*는 앞의 두 개와 리포트(eye 부분 없이)를 씁니다.
    CLI는 같은 판정을 출력합니다. 설정(victim 필터 포함)은 프로젝트에 저장됩니다.
  * **리포트에서 비트 강조**(Mark worst와 별도로, 원하는 비트를 모든 산점도에서 크게 + 이름 + 나머지는 흐리게):
    * 비트 표의 행 클릭 = 그 비트만, **Ctrl(⌘)-클릭** = 더하기/빼기, **Shift-클릭** = 표 순서대로 범위.
    * 산점도의 점 클릭(Ctrl로 더하기), 또는 그래프 모서리 메뉴의 Box / Lasso Select로 영역을 끌어 한꺼번에 고르기.
    * 위 막대 *Highlight* 칸: `DQ1*, DMI0`(둘 중 하나), `revB DQ*`(둘 다) - net, 모델, `byte 1`에 `*` `?` 와일드카드.
      Enter = 그것만, Shift+Enter = 더하기. *Clear* 또는 **Esc**로 해제.
    * 강조는 모델 + net 단위라 시나리오(WRITE / READ)를 바꿔도 유지되고, 리포트를 다시 열어도 남습니다(브라우저 저장).
      크로스톡 섹션은 마지막으로 클릭한 비트를 보여 줍니다.
    * 판정 표(*What the eye follows*)의 후보 행을 클릭하면 그 산점도로 이동합니다.
  * **값 고정(pin)**: 마우스를 올리면 나오는 값 상자를 그래프에 고정해 캡처할 수 있습니다.
    위 막대 *Click*을 *pins values*로 바꾸고 점을 클릭하면(또는 어느 모드에서나 **Alt-클릭**) 그 점의 net · 모델 · byte, X값, eye 값이
    상자로 고정됩니다. 상자는 끌어서 옮기고, **상자를 클릭하면 지워집니다**. *Unpin all*은 전부 지웁니다.
    크로스톡 주파수 그래프에서도 곡선을 클릭하면 그 곡선 이름, 주파수, 값이 고정됩니다.
    고정한 값은 그래프마다, 시나리오·대상마다 따로이고 리포트를 다시 열어도 남습니다. 그래프 오른쪽 위 카메라 버튼(PNG 저장)에도 같이 찍힙니다.
  * **채널 켜기/끄기**: 위 막대 *Channels*의 버튼(묶음 비교면 `ch0`, `ch1` …, 아니면 모델 이름)을 누르면 그 채널의 bit를 빼고
    **리포트 안에서 통계를 다시 계산**합니다. 다시 계산하는 것은 r과 95 % 구간, ρ, in-byte r, 모델별 r, 3항 fit(R², LOO R², β, VIF, ΔR²),
    판정(재표본 1000번과 우연 검사), 묶음 비교, 판정 문장, 그래프의 r·추세선·fit 값, bit 표, 크로스톡 목록입니다.
    Ctrl/⌘-클릭은 그 채널만 남기고, *All*(또는 노란 안내줄의 *All channels on*)은 모두 켭니다. 마지막 하나는 꺼지지 않습니다.
    모두 켜져 있으면 Python이 계산한 원래 값을 그대로 보여 주고, 끈 채널은 리포트를 다시 열어도 유지됩니다.
    * 계산은 Python과 같습니다(테스트에서 r, 구간, fit, 순위, 메모, 문장을 비교). 다만 재표본 난수가 달라서 *first in*은 몇 % 다를 수 있습니다.
      그래서 경계에 걸린 판정(예: lead 구간 하한이 0 근처)은 clear ↔ lead처럼 바뀔 수 있습니다.
    * CSV와 GUI는 그대로 모든 채널을 씁니다. 끈 채널 없이 CSV를 만들려면 eye 데이터에서 그 줄을 빼고 다시 돌리세요.
  * **그리는 순서**: 버튼을 누르면 버튼과 안내줄이 바로 바뀌고, 다시 계산하는 동안 카드가 잠깐 흐려집니다.
    그래프는 **화면에 보이는 것부터** 한 프레임에 하나씩 새로 그리고, 화면 밖 그래프는 스크롤해서 보일 때 그립니다(아직 안 그린 그래프는 흐리게 보입니다).
    그래프는 지우고 새로 만들지 않고 그 자리에서 바꾸므로, 강조만 바꿀 때는 확대(zoom)가 유지됩니다. 데이터가 바뀌면 확대는 처음으로 돌아갑니다.
    한 번 계산한 채널 조합은 기억해 두어서 다시 누르면 바로 나옵니다. 인쇄(PDF 저장)할 때는 모든 그래프를 먼저 그립니다.
  * *Metrics*에서 *S-parameter*를 고르면 VTF 대신 IL / RL / PSXT(Z0 기준)로 같은 분석을 합니다. VTF로 하려면 2번 탭에서 시나리오의 VTF를 켜야 합니다.
  * 비트 수가 적으면 r의 구간이 넓습니다(18비트에서 r = 0.5면 95 % 구간 0.04 – 0.79). 모델(rev, rank)을 합치면 표본이 늘어납니다.

---

**6 · TDR** - 고른 포트에 step을 넣고 반사를 임피던스(Ω) vs 시간으로 봅니다.

* 포트 고르기는 1~3번 탭과 같습니다(검색, Ctrl/Shift → *Drive*). *Drive the IN ports of*는 시나리오의 IN 포트를 한 번에 고릅니다.
* **한 번에 포트 하나만 구동합니다.** 여러 포트에 동시에 step을 넣으면 서로의 크로스톡이 반사에 섞이기 때문입니다.
  * Built-in: 포트마다 따로 계산합니다.
  * SPICE: 덱 안에서 **구동 포트마다 채널을 한 벌씩 따로 복사**합니다(S element를 포트 수만큼 두고 `.model`은 하나를 공유).
    복사본끼리는 노드를 공유하지 않아 step이 절대 섞이지 않습니다. 한 덱에서 한 번에 돌아가고, *Ports per deck*로 덱(=job)을 나눌 수 있습니다.
* 구동하지 않는 포트: Termination 포트는 3번 탭의 부하(short는 S element 노드를 `0`에 연결), 다른 Signal 포트는 Z0(또는 *Open*)입니다.
* 소스: 1 V step + 직렬 Z0(기본은 파일 Z0). 포트 전압 `v = 0.5(1+ρ)` → `Z = Z0(1+ρ)/(1−ρ)`. 시간 0은 step의 50 % 지점이 **포트에 닿는** 때입니다.
* **Lead-in line**(기본 100 ps, 편도): 소스와 포트 사이에 Z0와 같은 **이상적인 선로**를 넣고, 그 선로 입구에서 봅니다(실제 TDR처럼).
  그래서 곡선이 `t = −2×lead`에서 에지로 올라와 **Z0로 평평하다가 `t = 0`부터 포트(DUT)** 가 나옵니다.
  포트 시작이 에지에 묻히지 않고, DUT 부분의 시간축은 lead가 없을 때와 같습니다. 0이면 넣지 않습니다.
  SPICE 덱에서는 `Tlead<k> in<k> 0 <포트> 0 Z0=… TD=…`로 들어가고, 결과 표의 Z min/max/end는 `t ≥ 0`(DUT)만 봅니다.
* Rise time은 10-90 % 기준입니다(SPICE에서는 같은 10-90 %를 갖는 선형 PWL 램프).
* **Built-in (FFT)**: 다른 포트를 모두 부하로 묶은 반사 S'(f)를 DC부터 균일 격자로 보간(DC는 첫 점의 크기, 위상 0/π),
  Gaussian edge를 곱하고 IFFT 후 누적합으로 step 응답을 만듭니다. 시뮬레이터 없이 바로 나옵니다.
  40 Ω→70 Ω 이상 선로 모델로 계단 값이 맞는지 검증했습니다.
* **SPICE (PrimeSim)**: sparabbs와 같은 방식으로 실행합니다. 명령 템플릿 기본값은 `primesim_sub -spice -cpu {cpu} -i {deck}`이고
  `{deck}`, `{deck_abs}`, `{cpu}`, `{dir}`가 치환됩니다. 덱은 `work dir/<모델>/tdr*/tdr.sp`에 생깁니다.
  연결 모델(PKG+보드)은 `.sNp`로 먼저 써서 S element가 읽게 합니다.
  * 채널: `S<k> c<k>_1 … c<k>_N mname=chan` + `.model chan S tstonefile='…'`
  * 측정: 각 복사본의 구동 노드를 `Etdr<k>`로 `tdr<k>`에 복사하고 `.print tran v(tdr1) v(tdr2) …`
  * **submit 명령이 끝나도 시뮬레이션이 끝난 게 아니므로** 각 덱 폴더를 2초마다 보며 결과 파일을 읽습니다.
    * **PrimeSim**: `.print` 결과가 `tdr.pt0`(`.pt1` …)에 `time v(tdr1) v(tdr2) …` 헤더 + 숫자 행의 표로 나오고,
      끝은 `tdr.log`의 `PrimeSim successfully completed …`로 압니다. 헤더가 중간에 다시 나오면 표가 나뉜 것으로 읽습니다.
    * **HSPICE**: `.lis` 안의 `x` … `y` 블록 표(`499.9m` 같은 SPICE 단위), 끝은 `job concluded`.
    * 그 밖에 .print/.out/.csv/.txt도 봅니다. 바이너리 파형(`.tr0` 등)은 읽지 않습니다.
    * **완료 판정**: 정확한 끝 문구(`PrimeSim successfully completed`, `job concluded`)가 보이거나,
      **모든 probe가 있고 모든 곡선이 `.tran` 끝 시간까지 와 있을 때**만 완료입니다. 그리고 파일이 한 번(2초) 더 그대로여야 읽습니다.
      `License checked out successfully`, `loading netlist completed`, `analysis completed` 같은 중간 문구는 끝으로 보지 않습니다.
      PrimeSim은 `.pt0`에 헤더(모든 probe)를 먼저 쓰고 행을 계속 붙이므로 "probe가 다 있다"만으로는 완료가 아닙니다.
    * `job aborted`, `PrimeSim … terminated/aborted/failed`가 보이면 **실패**로 로그에 남기고 그 덱의 기다림을 끝냅니다.
  * *Wait for result*로 대기 시간을 제한할 수 있고, 나중에 *Read results in work dir*로 이전 실행 결과를 다시 읽을 수 있습니다.
  * 결과 읽기는 **백그라운드 스레드**에서 하고, 크기·시간이 바뀐 파일만 다시 읽습니다(표 블록만 스트리밍으로 파싱, 끝 표시는 파일 마지막 256 kB에서 찾음).
    그래서 기다리는 동안 창이 멈추지 않습니다.
  * 조용하다고 끝난 걸로 보지 않습니다. **10분 넘게 출력이 그대로면** 로그에 한 번 "still waiting" 안내
    (본 파일, 크기, 찾은 표 수, 끝 표시 유무)만 남기고 계속 기다립니다. 정말 끝났는데 문구가 다르면
    *Stop waiting* 후 *Read results in work dir*로 읽으면 됩니다.
  * 런처 콘솔 출력은 덱 폴더의 `chanxt_launcher.log`에 모두 저장하고, 화면에는 마지막 줄만 보여 줍니다.
  * *Options* 칸(기본 `.option probe post=1`)은 덱 앞부분에 그대로 들어갑니다.
* Built-in과 SPICE 결과는 따로 저장되어 같은 포트에 겹쳐 볼 수 있습니다(교차 검증용).
* 결과 표: 모델 / 포트 / 엔진 / Z min / Z max / Z end. *Save HTML...*은 전체 겹침 그래프 + 포트별 그래프(모델 겹침, 검색 필터),
  *Save CSV...*는 엑셀에서 바로 그릴 수 있는 형식입니다: `time_ps`, 곡선마다 `<포트> Z (Ω)`, 그 다음 곡선마다 `<포트> V`(포트 전압).
  모델이나 엔진이 섞이면 이름 앞에 `모델|`, `모델 (SPICE)|`이 붙고, 시간 간격이 다르면 가장 촘촘한 간격의 한 시간축에 맞춥니다(곡선이 없는 구간은 빈칸).
  아래 결과 표에서 **행을 골라 두면 그 곡선만**, 안 고르면 전부 저장합니다.
* `Z = Z0(1+ρ)/(1−ρ)`는 단일 반사 근사입니다. 불연속이 여러 개면 뒤쪽 구간 값에 앞쪽 반사가 섞여 보입니다(일반 TDR과 같음).

---

**7 · SBR** - 고른 net에만 single bit(`010` 또는 `101`)를 넣고, VTF 종단 조건에서 모든 핀의 파형을 봅니다.

* **구동 net 고르기**: 표에서 net을 고르고(검색, Ctrl/Shift) **010** / **101** / **Quiet**를 누릅니다. 행을 더블클릭하면 quiet → 010 → 101 순으로 바뀝니다.
  여러 net을 같이 구동할 수 있고, net마다 패턴을 다르게 줄 수 있습니다(예: victim 010 + 양옆 101). 나머지 net은 모두 **quiet**입니다(driver가 Ron 뒤에서 레벨 유지).
* **종단은 VTF와 같습니다**: 시나리오의 IN 포트는 소스 + Ron, OUT 포트는 ODT(3번 탭 VTF 설정), 나머지 포트는 자기 부하입니다.
  * 3번 탭에서 net별 driver / receiver를 따로 준 net은 그 값을, 나머지 net은 기본 driver / receiver를 씁니다(쪽마다 따로: driver만 준 net의 receiver는 기본값).
    탭의 안내 문구가 "Driver …, receiver … for every net but the N with their own driver / receiver"로 보여 줍니다.
  * 같은 net에서 IN도 OUT도 아닌 포트(multi-drop idle drop)는 시나리오의 idle 부하, 시나리오에 IN이 없는 net의 포트는 Z0입니다.
  * 시나리오의 VTF 체크와 상관없이 이 종단을 씁니다. 소스는 0 V ↔ *Source swing*(기본 1 V, Ron 뒤 개방 전압)입니다.
* **비트**: UI = 1 / rate(기본은 net마다 프로젝트 속도, 예: CA는 1/4). 에지는 **0–100 % 선형 램프**(기본 0.2 UI, 자기 UI 기준).
  비트 스펙트럼은 `UI·sinc(f·UI)·sinc(f·t_r)·e^(−jπf·UI)`이고, 소스에서 첫 에지의 50 % 지점이 **t = 0**, 두 번째 에지의 50 %가 t = UI입니다.
  예: 7 Gb/s → UI = 142.86 ps. 에지 0.2 UI(28.57 ps)면 소스 파형은 −14.29 ps에서 올라가기 시작해 +14.29 ps에 top,
  128.57 ps부터 내려가 157.14 ps에 끝납니다(50 % 폭 = 1 UI, top 폭 = UI − t_r, 바닥 폭 = UI + t_r).
* **RX filter**(기본 off): 받는 net의 rate × 값에서 4차 Butterworth(`|H|² = 1/(1+(f/f_r)^8)`, eye correlation 가중과 같은 형태). **OUT 포트에만** 적용합니다.
* **계산**: 선형 회로라 중첩으로 구합니다. 포트 k에서
  `v_k(t) = Σ_d V·p_kd(t)` (010 driver) `+ Σ_d V·[H_kd(0) − p_kd(t)]` (101 driver).
  `H_kd(f)`는 VTF(`V_k / Vs_d`)이고, DC부터 균일 격자로 보간(크기·unwrap 위상, DC는 첫 점의 크기에 위상 0/π)해 비트 스펙트럼을 곱합니다.
  파일 대역 위쪽 10 %는 Hann taper를 걸고 IFFT 합니다. 시간 간격은 가장 빠른 구동 net의 UI / 32(이상)이고, 창 길이는 파일 주파수 간격이 허용하는 만큼입니다.
  * 이상 선로(Ron = ODT = Z0)에서 수신 파형이 "절반 높이, td만큼 늦은 비트"로 나오는지, 파일 주파수에서 직접 계산한 푸리에 합과 같은지,
    펄스 면적이 `H(0)·UI·V`인지, 101이 `기준선 − 010`인지, 여러 driver의 합이 각각의 합인지 테스트로 확인했습니다.
* **보이는 핀**과 역할:
  * `input` 구동 net의 **입력 파형** 자체(`DQ3@src`): Ron 앞 소스의 개방 전압, 즉 넣은 비트 그대로(0 ↔ swing, 0–100 % 선형 에지)입니다.
    채널 부하가 걸리지 않은 기준 파형이라 thru / driver와 겹쳐 보면 손실·지연·반사가 바로 보입니다(Ron = ODT = Z0인 이상 선로면 thru = input의 절반, td 뒤).
  * `thru` 구동 net의 수신 핀(OUT), `driver` 구동 net의 자기 driver 핀(IN, Ron 뒤 패드 전압)
  * `NEXT` / `FEXT` quiet net의 구동 쪽 / 반대쪽 핀(구동 net들의 IN이 여러 쪽에 있거나 쪽을 모르면 `XT`)
  * *Ports*로 Receivers (OUT) / Drivers (IN) / Inputs (source)를 고르고, *Skip quiet ports under*로 거의 안 움직이는 quiet 핀을 뺄 수 있습니다.
  * *After the edge*는 보여 줄 길이(가장 빠른 구동 net의 UI)입니다. auto는 모든 thru 파형이 main cursor의 1 % 안으로 들어올 때까지 + 4 UI입니다.
* **결과 표**: Base(비트 전 레벨), Peak(기준선에서 가장 크게 벗어난 값, 부호 포함)와 시각, Max / Min,
  그리고 thru에만 **h0**(비트 방향으로 가장 큰 값: 010은 위, 101은 아래)와 시각 t0, **h−1 / h+1 / h+2**(t0 ± k·UI, 자기 UI), **ISI Σ|hk|**(창 안의 k ≠ 0).
  모두 Base 기준입니다. 평평한 top이면 h0는 top의 ripple이 가장 큰 곳에 잡힐 수 있습니다.
* **성분 분해(Break down, 내장 엔진만)**: 표에서 net을 고르고 *Break down*을 누르거나(*No breakdown*으로 해제) *Break down* 칸을 더블클릭하면,
  그 net 핀의 파형을 **구동한 net마다의 몫**으로 나눕니다. 중첩으로 계산하므로 몫을 다 더하면 파형과 정확히 같습니다.
  * `own`: 자기 net만 자기 비트를 넣고 나머지는 quiet일 때의 파형(= "DQ10만 토글"),
    `aggressor`: 그 net 하나만 자기 비트(010/101)를 넣었을 때 이 핀에 오는 파형(= "그 aggressor만 토글"), `aggressors`: aggressor 몫의 합.
  * 101 driver의 몫에는 그 DC 레벨 `V·H_kd(0)`이 들어 있습니다(자기 net이 101이면 Base, 크로스톡은 보통 ≈ 0).
  * 예: DQ10 = 010, 나머지 DQ = 101로 두고 DQ10만 *Break down* → DQ10 수신 파형 = own(DQ10) + DQ9 몫 + DQ11 몫 + …
  * 결과의 *Breakdown* 탭: 핀마다 `total`(굵게), `own`, aggressor(큰 것부터), `aggressors`(합) 행.
    Peak(자기 Base 기준 최대 변화)와 시각, 그리고 **At t_ref**(같은 시각에서 읽은 값)입니다. t_ref는 구동 net 수신 핀(thru)이면 main cursor 시각, 아니면 가장 크게 벗어난 시각입니다.
    그래서 thru에서는 `total = own + aggressors`가 main cursor에서 그대로 성립합니다(예: 597.2 = 585.7 + 11.5 mV).
    수신 핀(OUT)이 driver 핀(IN)보다 먼저 나옵니다. quiet net을 나누면 own이 없고 total이 곧 aggressor 합입니다.
  * *Save breakdown CSV...*: 이 표(`model, net, loc, side, role, part, driver, bit, base_mV, peak_mV, t_peak_ps, at_t_ref_mV, t_ref_ps`).
  * *Skip quiet ports under*로 나눈 핀은 빠지지 않습니다. SPICE 엔진에서는 분해하지 않습니다(파형 전체만).
* *Save HTML...*: 1~5번 탭과 같은 플롯 빌더 페이지(mV vs ns, 또는 *HTML time axis*에서 UI)입니다. 처음 창은
  thru / input / (나눈 핀마다) `핀 = own + aggressors`: total, own, 큰 aggressor 8개, aggressor 합 / driver 핀 / OUT 크로스톡 큰 8개 / IN 크로스톡 큰 8개이고,
  나머지는 목록(Role, Side, Net group 필터; 성분은 Role `breakdown`)에서 바로 추가합니다.
  모델이 하나면 main cursor 시각에 점선이 그려지고, 커서로 아무 시각의 값을 읽을 수 있습니다.
* *Save waveforms CSV...*: `time_ps` + 핀마다 mV 한 열(모델이 여럿이거나 두 엔진이 섞이면 `모델|핀 (역할)`, SPICE는 `모델 (SPICE)|…`),
  그 뒤에 성분 열(`DQ3@DRAM ← DQ3 (own, 010)`, `DQ3@DRAM ← DQ2 (101)`, `DQ3@DRAM ← aggressors (sum)`).
  시간축은 하나로 맞춥니다(가장 촘촘한 간격, 값이 없는 곳은 빈칸). *Save table CSV...*: 결과 표 그대로(마지막 열 `engine`)입니다.
* **Engine**: *Built-in (FFT, no simulator)* 또는 *SPICE (PrimeSim)*.
  * SPICE는 모델마다 덱 하나(`<work dir>/<model>/sbr/sbr.sp`)에 **구동 net을 모두 한 번에** 넣습니다(SBR은 중첩이 목적이라 TDR처럼 채널을 복사하지 않음).
    * 채널은 S element(`.model chan S tstonefile=…`, 연결 모델처럼 파일이 없으면 .sNp로 먼저 씀). Short 부하 포트는 노드 0입니다.
    * 구동 net: 비트 PWL 소스 + 그 net의 Ron. R‖C driver는 VTF와 같이 소스–R–패드, 패드–C–GND입니다(R+C 직렬, L도 그대로; C만 / open driver는 VTF처럼 구동 없음).
    * PWL은 내장 엔진과 같은 사다리꼴입니다(50 % 지점 t = 0, UI; 에지 0–100 % t_r, 최소 `.tran` 한 스텝. 에지가 UI보다 길면 full swing에 못 감). 101은 swing에서 빼서 만듭니다.
    * quiet net의 driver는 Ron을 GND로, OUT은 ODT, 나머지 포트는 자기 부하(idle 부하, Z0)입니다.
    * 보이는 핀(*Ports*)마다 `E` probe(`v(sbr1)`…)를 걸고 `.print tran`으로 받습니다. input은 각 구동 net의 소스 노드(Ron 앞)에 probe를 겁니다.
    * 시간 이동(t = 0의 시뮬레이터 시각)은 `.tran` 간격의 정수배라, 시뮬레이터 시각이 그대로 파형의 시각입니다. 덱 주석에 net / 위치 / 역할 / UI / 시간 이동이 있어 나중에 덱만으로 다시 읽습니다.
  * `.tran` 간격은 기본 **내장 엔진과 같은 간격**(가장 빠른 UI / 32 이상)이라 두 엔진 파형이 같은 시각에 놓입니다. 길이는 *After the edge*, auto면 내장 엔진의 auto 창과 같습니다.
  * 실행·대기는 6번 탭 TDR과 같습니다: *Command*(기본 `primesim_sub -spice -cpu {cpu} -i {deck}`), 출력 파일을 백그라운드에서 읽고
    끝 문구 또는 모든 probe가 `.tran` 끝까지 와야 완료, 실패 문구, 10분 무변화 안내, *Wait for result*, *Stop waiting*, *Write decks only*, *Read results in work dir*.
  * 읽은 파형은 `.tran` 간격의 균일 격자로 옮기고, 비트 전 레벨(Base)은 시뮬레이터의 operating point(t = 0 값)입니다.
    **RX filter는 덱에 넣지 않고 읽은 파형에 적용**합니다(OUT만, 같은 4차 Butterworth). 그래서 RX filter만 바꿔 *Read results in work dir*로 다시 읽어도 됩니다.
  * 두 엔진 결과가 같이 남아 표에서 Model이 `모델 (SPICE)`, HTML에서는 모델 겹침으로 비교됩니다.
    한 엔진을 다시 돌리면 그 엔진 결과는 새로 바뀌고, 다른 엔진 결과는 비트·속도·에지·swing 설정이 같을 때만 남습니다.
  * 테스트: 주파수에 따라 안 변하는 저항 네트워크 + R‖C driver/ODT를 작은 과도 해석기(`tests/spice_lite.py`, PrimeSim 대신)로 돌려
    내장 엔진과 비교합니다. Base는 같고, 파형 차이는 swing의 1.2 % 이내(내장 엔진의 대역 제한 ripple), RX filter를 켜면 0.2 mV 이내입니다.
* 설정과 구동 net은 프로젝트에 저장됩니다(엔진과 SPICE 설정 포함).

### 지표 정의

모든 지표는 시나리오별입니다. `@X`는 victim을 그 OUT 포트(위치 X)에서 본 값, `←`는 aggressor입니다.

| 이름 | 정의 |
|---|---|
| `READ IL \| DQ3 DRAM→SoC` | S(DQ3 OUT, DQ3 IN) |
| `READ RL@SoC \| DQ3` | IN 포트와 OUT 포트 각각의 반사 |
| `READ XT@SoC \| DQ3 ← CA0 (NEXT)` | S(DQ3 OUT, CA0 IN): aggressor IN이 victim OUT과 같은 쪽 끝이면 NEXT, 반대쪽이면 FEXT |
| `READ PSXT@SoC \| DQ3` | victim OUT에 들어오는 모든 XT의 power sum = 토탈 크로스톡 |
| `READ PSNEXT@SoC \| DQ3`, `READ PSFEXT@SoC \| DQ3` | 그중 NEXT 몫, FEXT 몫 |

**VTF (Voltage Transfer Function)** - 2번 탭의 시나리오별 *VTF* 상자에서 켭니다.
위 지표는 포트가 Z0(50 Ω)로 끝난 S-파라미터 기준이고, VTF는 실제 종단으로 본 전압 전달입니다.

* 그 시나리오의 모든 IN 포트: 1 V 이상 전압원 + 드라이버 임피던스(*Driver*, 예: Ron 40 Ω).
  Driver를 **R ‖ C**로 주면 전원 → Ron → 패드, 그리고 **패드에서 GND로 C**(드라이버 패드 용량)입니다
  (Thevenin으로 Zs = R‖C, 전원 Vs/(1+jωRC)).
* 모든 OUT 포트: 리시버 부하(*Receiver*, 예: ODT 60 Ω ‖ C 0.5 pF, C는 패드에서 GND). R, R‖C, R+C, C, L, short, open 중 선택
* Termination 포트와 idle drop은 S-파라미터 지표와 같은 부하, IN/OUT 없는 quiet net 포트는 Z0

* **net별 Ron / ODT**: 위 Driver/Receiver는 시나리오 기본값입니다. 위 포트 표에서 포트를 고르고
  *Set driver* / *Set receiver*를 누르면 그 포트들의 net만 편집기에 넣은 값을 씁니다(예: CA = Ron 48 / ODT 80, DQ = 40 / 60‖C).
  *Back to the scenario's*로 되돌리고, net별 값은 아래 표에 나옵니다. VTF를 끄면 이 설정 칸은 접힙니다.

S-파라미터 지표와 짝을 맞춘 VTF 지표:

| 이름 | 짝 | 정의 |
|---|---|---|
| `WRITE VTF-IL \| DQ3 SoC→DRAM` | IL | V(DQ3 OUT) / Vs(DQ3 IN). 짧은 선로의 DC 값은 ODT/(Ron+ODT) (40/60 Ω면 −4.4 dB) |
| `WRITE VTF-RL@SoC \| DQ3` | RL | IN·OUT 포트에서 채널 쪽을 본 반사(다른 포트는 모두 실제 종단), **그 포트의 Ron / ODT 저항 기준** `(Zin − R)/(Zin + R)` |
| `WRITE VTF-XT@DRAM \| DQ3 ← DQ4 (FEXT)` | XT | V(DQ3 OUT) / Vs(DQ4 IN), NEXT/FEXT 구분은 XT와 같음 |
| `WRITE VTF-PSXT@DRAM \| DQ3` | PSXT | 모든 VTF-XT의 power sum |
| `WRITE VTF-PSNEXT@DRAM \| DQ3`, `VTF-PSFEXT` | PSNEXT/PSFEXT | 그중 NEXT 몫, FEXT 몫 |

VTF-RL의 기준 저항은 종단의 R 값입니다(R, R‖C, R+C). C/L/short/open만 있는 종단은 Z0 기준입니다.

계산은 포트 부하의 반사계수 Γ로 `b = (I − SΓ)⁻¹ S c`, `V = √Z0 (1+Γ) b`입니다(VTF-RL은 같은 해에서 `M_kk = S'_kk/(1 − Γ_k S'_kk)`로 들여다본 반사를 구함). VTF-IL / VTF-XT(net별 Ron·ODT 포함), VTF-RL 모두 같은 채널을 nodal 해석(Y 행렬 + Norton 전원 + 부하 어드미턴스, 입력 임피던스)으로 푼 값과 0.001 dB 안으로 맞는 것을 테스트로 확인했습니다.
VTF 항목은 4번 탭 Metric, HTML, CSV에서 IL/XT와 똑같이 고르고 볼 수 있습니다. Driver/Receiver 값은 시나리오마다 따로라서 WRITE(SoC Ron → DRAM ODT)와 READ(DRAM Ron → SoC ODT)를 다르게 줄 수 있습니다.

**VTF 종단 설정 파일** - VTF 상자 오른쪽 위 *Save setup...*은 모든 시나리오의 VTF 설정(켜짐/꺼짐, 기본 Driver/Receiver,
net별 값)을 JSON 하나로 저장하고, *Load setup...*은 그 파일을 다른 프로젝트에 넣습니다.
* 파일의 시나리오는 **이름이 같은 시나리오**(대소문자 무시)로 들어가고, 그 시나리오의 VTF 설정을 통째로 바꿉니다.
  이름이 맞는 게 없고 파일에 시나리오가 하나뿐이면 지금 고른 시나리오에 넣습니다.
* net별 값은 net 이름(대소문자 무시)으로 맞추고, 이 프로젝트에 없는 net은 건너뛰고 알려 줍니다.
* 프로젝트에 없는 시나리오는 넣지 않고 알려 줍니다. 불러온 결과는 VTF 상자 아래에 나옵니다.
* CLI: `--vtf-setup vtf_setup.json`은 그 실행에서만 프로젝트의 VTF 설정을 바꿉니다(프로젝트 파일은 그대로).

IN/OUT이 아닌 포트(Quiet net, multi-drop의 idle drop)는 계산에서 정한 부하로 종단됩니다.
차동 신호(`_t/_c`)는 각각 single-ended net으로 다룹니다.

### CLI

```bash
python -m chanxt.cli project.json --preset "DQ WRITE" --list
python -m chanxt.cli project.json --html out.html --split metric,model   # 모든 곡선 + 선택을 처음 창으로
python -m chanxt.cli project.json --html small.html --html-selected-only    # 선택한 곡선만
python -m chanxt.cli project.json --csv vals.csv --freqs "2.67, 5.33 GHz"
python -m chanxt.cli project.json --model revB=/path/new_revB.s96p --html cmp.html
python -m chanxt.cli project.json --vtf-setup vtf_setup.json --html vtf.html   # 저장해 둔 VTF 종단으로
python -m chanxt.cli project.json --eye eye.csv --eye-html eye.html --eye-csv eye_bits.csv \
       --rise-ui 0.2 --rise-def 0-100 --rx-bw 0.75           # eye correlation (에지는 --rise-ps 30처럼 ps로도; 빠진 옵션은 프로젝트 설정)
python -m chanxt.cli project.json --eye-values vals.csv --victims "DQ*, DMI*"   # eye 데이터 없이 값 + 크로스톡 기여표(vals_xt.csv) + vals.html
python -m chanxt.cli project.json --sbr "DQ3=010, DQ4=101" --sbr-scenario WRITE \
       --sbr-html sbr.html --sbr-csv sbr.csv --sbr-table sbr_table.csv  # single bit response (빠진 설정은 7번 탭 저장값)
python -m chanxt.cli project.json --sbr "DQ3=010" --sbr-decks run/      # SBR SPICE 덱만 씀 (run/<model>/sbr/sbr.sp, 직접 실행)
python -m chanxt.cli project.json --sbr-read run/ --sbr-html sbr_spice.html   # 그 실행 결과를 읽어 같은 출력
python -m chanxt.cli project.json --sbr "DQ10=010, DQ*=101" --sbr-split DQ10 --sbr-breakdown bd.csv
       # 패턴(이름이 패턴보다 우선), DQ10 파형을 own + aggressor별로 나눠 출력/저장
```

선택은 `--preset`, 없으면 GUI에서 마지막으로 쓴 선택, 그것도 없으면 기본 보기(IL / RL / PS*)를 씁니다.

### 프로젝트 파일 (JSON)

모델 경로(같은 폴더 아래면 상대 경로), 포트 이름과 net/side, 포트별 역할(Signal/Termination)과 부하,
시나리오별 포트 IN/OUT과 multi-drop 부하, 속도, 선택 프리셋, 출력 옵션, 연결 모델의 part와 연결 목록, TDR 설정과 구동 포트, SBR 설정과 구동 net·패턴, eye correlation 설정(eye CSV 경로는 같은 폴더 아래면 상대 경로)이 모두 들어갑니다.
설정은 포트 이름 기준이라, 이름이 같은 다른 버전 모델을 추가하면 그대로 적용됩니다.
같은 보드의 다른 버전 파일에는 *Add .sNp*로 모델만 추가하면 같은 설정이 그대로 적용됩니다.

### 구조

```
chanxt/
  touchstone.py   Touchstone v1/v2 읽기(큰 파일은 청크 단위 numpy 변환)/쓰기
  project.py      프로젝트 설정: 포트별 역할·부하·IN/OUT, 이름 → net/side, net별 속도
  terminate.py    터미네이션 Γ와 포트 축소 (|S|²을 float32로 보관)
  analysis.py     곡선 카탈로그(Key), 곡선, Nyquist 값, 라벨
  select.py       필터, 최악 K / 임계값, 매트릭스, 성분 분해
  export.py       HTML 리포트, CSV
  tdr.py          TDR: 내장 FFT 엔진, PrimeSim 덱(포트별 채널 복사), listing/CSV 읽기, HTML/CSV
  sbr.py          single bit response: VTF 종단에서 고른 net에 010/101, 중첩, main cursor / h±k / ISI, PrimeSim 덱/읽기, HTML/CSV
  correlate.py    eye 데이터 vs 손실·반사·크로스톡: Nyquist / 데이터 스펙트럼 가중(aggressor별 ICN), 상관·회귀, 크로스톡 기여표, 순위 판정, CSV/HTML
  diagram.py      모델 구성 그림(파트, 연결, 포트별 처리) 레이아웃 + SVG
  connect.py      모델 연결(PKG + 보드): 주파수 맞춤, Z0 재정규화, 포트 연결, net 이름 자동 매칭
  workflow.py     모델 로드/매핑/연결 (CLI와 GUI 공통)
  cli.py          GUI 없는 실행
  web/            plot_template.html (플롯 빌더), eye_template.html (eye 상관 리포트), plotly.min.js (v2.35.3, MIT)
  gui/            qtcompat.py (sparabbs와 동일), widgets.py, app.py
tests/
  make_fixtures.py  RLC 래더 + 결합 C로 만든 LP5X 유사 채널, multi-drop 채널
  test_engine.py    엔진 테스트 (터미네이션은 독립적인 nodal 해석과 비교)
  test_connect.py   모델 연결 테스트 (nodal 병합과 비교, 3개 체인, 다른 주파수/Z0, 프로젝트 저장)
  test_vtf.py       VTF 테스트 (nodal 해석과 비교)
  test_tdr.py       TDR 테스트 (이상 선로 임피던스, 덱 구조, listing 읽기)
  test_sbr.py       SBR 테스트 (이상 선로, 직접 푸리에 합, 중첩, 펄스 면적, RX 필터, 성분 분해, 출력, SPICE 덱 vs 내장 엔진, CLI)
  spice_lite.py     테스트용 작은 과도 해석기 (R, C, PWL V, E, 주파수 무관 S element; PrimeSim처럼 .pt0/.log 출력)
  test_correlate.py eye correlation 테스트 (통계, 가중치, eye CSV 읽기, 곡선과 같은 값, 선형 eye 복원, 순위 판정, CLI)
  test_gui.py       offscreen Qt로 GUI 전체 흐름
  test_compat.py    Python 3.8에서 안 되는 문법/API 검사
```

### 테스트

```bash
python tests/make_fixtures.py
QT_QPA_PLATFORM=offscreen python -m unittest discover -s tests -t .
sh tests/run_on_py38.sh        # Python 3.8 환경을 만들어 전체 실행
```

Python 3.8.20 + numpy 1.24.4 + PyQt5 5.15.11에서 검증했습니다.

### 알아둘 점

* 원격 세션(VNC, ssh -X, 배치 노드, su 이후)에서 Qt가 `QStandardPaths: error creating runtime directory /run/user/<uid> ... permission denied`를
  출력할 수 있습니다. 동작에는 영향이 없는 경고이고, chanxt는 시작할 때 쓸 수 있는 `XDG_RUNTIME_DIR`이 없으면
  `/tmp/runtime-<사용자>`(권한 700)를 만들어 Qt에 넘겨서 이 경고가 나오지 않게 합니다.

* 모든 지표가 크기(dB)라서, 터미네이션을 적용한 네트워크는 |S|²(float32)만 보관합니다. 위상은 보지 않습니다.
* Nyquist는 NRZ 기준(Gbps / 2)입니다. PAM4 등은 Gbps 칸에 등가 값을 넣어 주세요.
* 너무 작은 값은 −300 dB로 잘라서 표시합니다.
* 메모리: 원본 S(complex128)에 터미네이션 조합마다 |S|² 한 벌이 더 필요합니다.
  96포트 × 1000포인트 기준 원본이 약 150 MB이고, 시나리오 하나당 약 40 MB 이하입니다.
