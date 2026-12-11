# =====================================================================
# primesim-dm tools for the in-house MCP.py
#
# Paste everything below into MCP.py's "TOOL 정의" section (under
# draw_rabbit, above "서버 실행").  Each tool runs its own script from
# scripts/1_primesim_dm/ (DM_SCRIPTS below); put them there with
#   mkdir -p <SCRIPTS_DIR>/1_primesim_dm
#   python3 /proj/tools/primesim-dm/mcp/deploy.py <SCRIPTS_DIR>/1_primesim_dm
#
# Uses what MCP.py already has: mcp, require_user_path, run_script,
# OUTPUT_PATH_DESC, OVERWRITE_DESC, and from typing / pydantic: Annotated,
# Any, Literal, Optional, Field, plus pathlib.Path.  Add an import only if
# MCP.py does not have it yet.
#
# Four tools: SI fan-out, deck errors, the graph, terminations.
# =====================================================================

# The sub-folder of SCRIPTS_DIR the primesim-dm scripts are deployed to;
# run_script joins SCRIPTS_DIR / script_name, so the folder goes in the name.
DM_SCRIPTS = "1_primesim_dm"

# run_script stops a script after 60 s unless told otherwise; a big deck
# takes longer than that to read and draw.
DM_TIMEOUT_SEC = 600

# Site options passed to every primesim-dm script: where the models live,
# which trees to keep out, which nets are power.  Same meaning as the CLI's.
DM_SITE_ARGS = [
    # "--search-dir", "/proj/models",
    # "--skip", "/pdk/",
    # "--opaque", "/io_model/",
    # "--keep-net", "^vdd", "--keep-net", "^vss",
]

DM_DECK_PATH_DESC = ("검사할 SPICE/PrimeSim 덱(.sp) 파일의 절대경로. "
                     "사용자가 직접 말한 경로만 넣는다.")
DM_LIMIT_DESC = ("목록으로 돌려줄 최대 개수. 나머지는 개수만 not_shown 으로 "
                 "알려준다. 사용자가 더 보여 달라고 할 때만 늘린다.")


def _dm_args(deck):
    return ["--deck", deck, "--json"] + DM_SITE_ARGS


@mcp.tool()
def check_dm_si_fanout(
    deck_path: Annotated[Optional[str], Field(
        description=DM_DECK_PATH_DESC)] = None,
    expect: Annotated[int, Field(
        ge=1, le=16,
        description="노드 하나에 붙어야 하는 소자 수. 기본 2 "
                    "(드라이버 1 + 리시버 1).")] = 2,
    keep_net: Annotated[list[str], Field(
        description="검사에서 뺄 노드 이름의 정규식 목록. 예: 전원 노드 "
                    '["^vdd", "^vss"]. 사용자가 말하지 않았으면 비워 둔다.')] = [],
    ignore_passives: Annotated[bool, Field(
        description="true 면 R/C/L 은 세지 않는다. 사용자가 종단 저항까지 "
                    "포함해 2개로 보라고 할 때만 true.")] = False,
    limit: Annotated[int, Field(ge=1, le=200, description=DM_LIMIT_DESC)] = 20,
) -> dict[str, Any]:
    """SI 덱에서 노드마다 붙은 소자 수를 세어, 2개(드라이버+리시버)가 아닌 signal 노드를 찾습니다.

    언제 사용하나:
    - "SI 검사해 줘", "노드 수 검사", "fanout 확인", "stub 있는지 봐 줘",
      "연결 안 된 노드 찾아 줘(SI 덱)", "si node fan out" 같은 요청.

    사용자에게 받아야 하는 값:
    - deck_path(덱 파일 절대경로)는 필수입니다.
      사용자가 말하지 않았으면 호출하지 말고 먼저 물어보세요.

    사용하지 않는 경우:
    - include 누락, 정의 없는 subckt, 포트 수 불일치 같은 문법·구조 에러
      → check_dm_deck_errors 를 쓰세요.
    - 종단(termination)을 달아 달라는 요청 → make_dm_termination.
    - SI 덱이 아닌 경우 (전원·제어 노드는 원래 2개가 아니라 결과가 무의미합니다).

    출력 형식 (JSON):
    - status: "ok"
    - summary: 수행한 작업 한 줄 요약
    - total, too_few, too_many: 위반 노드 수 (1개 이하 / 3개 이상)
    - nets: [{"net", "count", "elements", "where"}]  where 는 "절대경로:줄"
    - not_shown: limit 때문에 목록에서 빠진 개수
    - missing_includes: [{"include", "from", "line"}] 못 읽은 include
    - created / modified: 항상 [] (파일을 만들지 않음)

    사용자에게 답할 때:
    - summary 를 전하고, too_few(연결 누락 의심)와 too_many(분기 의심)를 나눠
      노드 이름·붙은 소자·위치(where)를 알려주세요.
    - vdd/vss 같은 전원 노드가 많이 섞여 있으면 keep_net 으로 빼고 다시 볼지 물어보세요.
    - missing_includes 가 있으면 결과가 불완전하다고 먼저 알려주세요.
    - "[사용자 확인 필요]" 오류를 받으면 그 내용을 설명하고 사용자에게 필요한 값을 물어보세요.
    """
    src = require_user_path(deck_path, param="deck_path", what="검사할 덱 파일")
    args = _dm_args(src) + ["--expect", expect, "--limit", limit]
    for rx in keep_net:
        args += ["--keep-net", rx]
    if ignore_passives:
        args.append("--ignore-passives")
    return run_script(f"{DM_SCRIPTS}/check_dm_si_fanout.py", args,
                      timeout_sec=DM_TIMEOUT_SEC)


@mcp.tool()
def check_dm_deck_errors(
    deck_path: Annotated[Optional[str], Field(
        description=DM_DECK_PATH_DESC)] = None,
    limit: Annotated[int, Field(ge=1, le=200, description=DM_LIMIT_DESC)] = 20,
) -> dict[str, Any]:
    """덱의 include 누락과 문법·구조 에러를 한 번에 검사합니다 (노드 연결 수 검사는 제외).

    언제 사용하나:
    - "덱 검사해 줘", "에러 있는지 봐 줘", "lint 돌려 줘", "include 다 읽혔어?",
      "subckt 정의 없는 거 있어?", "포트 수 맞아?" 같은 요청.
    - 찾는 것: include 누락, 정의 없는 subckt, 포트 수 불일치, 이름 중복,
      IBIS/S-parameter 모델 파일 누락, 읽지 못한 줄.

    사용자에게 받아야 하는 값:
    - deck_path(덱 파일 절대경로)는 필수입니다.
      사용자가 말하지 않았으면 호출하지 말고 먼저 물어보세요.

    사용하지 않는 경우:
    - 노드당 소자 수(SI fan-out, stub) 검사 → check_dm_si_fanout.
    - 한쪽만 연결된 노드에 종단 달기 → make_dm_termination.
    - 연결을 그림으로 보기 → draw_dm_deck_graph.

    출력 형식 (JSON):
    - status: "ok"
    - summary: 수행한 작업 한 줄 요약
    - files_read, elements, nets: 읽은 파일 / 소자 / 노드 수
    - errors, warnings: 등급별 개수
    - by_kind: [{"severity", "code", "count"}] 종류별 개수
    - findings: [{"severity", "code", "message", "where"}]  where 는 "절대경로:줄"
    - not_shown: limit 때문에 목록에서 빠진 개수
    - missing_includes: [{"include", "from", "line"}] 못 읽은 include
    - created / modified: 항상 [] (파일을 만들지 않음)

    사용자에게 답할 때:
    - missing_includes 가 있으면 가장 먼저, 덱 일부를 못 읽어 검사가 불완전하다고 알려주세요.
    - errors / warnings 개수와 종류별 개수를 말하고, 에러마다 위치(where)를 알려주세요.
    - "[사용자 확인 필요]" 오류를 받으면 그 내용을 설명하고 사용자에게 필요한 값을 물어보세요.
    """
    src = require_user_path(deck_path, param="deck_path", what="검사할 덱 파일")
    return run_script(f"{DM_SCRIPTS}/check_dm_deck_errors.py",
                      _dm_args(src) + ["--limit", limit],
                      timeout_sec=DM_TIMEOUT_SEC)


@mcp.tool()
def draw_dm_deck_graph(
    deck_path: Annotated[Optional[str], Field(
        description=DM_DECK_PATH_DESC)] = None,
    output_path: Annotated[Optional[str], Field(
        description=OUTPUT_PATH_DESC + " 확장자는 .html.")] = None,
    overwrite: Annotated[bool, Field(description=OVERWRITE_DESC)] = False,
) -> dict[str, Any]:
    """덱의 연결(인스턴스와 노드)을 브라우저로 여는 HTML 그림 파일로 저장합니다.

    언제 사용하나:
    - "연결 그림으로 보여 줘", "그래프 그려 줘", "덱 구조 그림으로", "graph 뽑아 줘" 같은 요청.

    사용자에게 받아야 하는 값:
    - deck_path(덱 파일 절대경로)와 output_path(.html 저장 절대경로)는 필수입니다.
      사용자가 말하지 않은 값이 있으면 호출하지 말고 먼저 물어보세요.

    사용하지 않는 경우:
    - 에러 목록이나 개수만 필요할 때 → check_dm_deck_errors / check_dm_si_fanout.

    출력 형식 (JSON):
    - status: "ok"
    - summary: 수행한 작업 한 줄 요약
    - output: 저장한 html 의 절대경로
    - notes: 그림 머리말 (그린 소자·노드 수, 한쪽만 연결된 노드 수 등)
    - created / modified: 새로 만든 / 덮어쓴 파일의 절대경로 목록

    사용자에게 답할 때:
    - 저장 경로를 알려주고, 브라우저로 열면 빨간 노드가 한쪽만 연결된 노드라고 알려주세요.
    - 컬럼은 드라이버 쪽부터 큰 블록 순서(단계)로 자동 배치됩니다. 컬럼 제목의 숫자가 단계 번호입니다.
    - "[사용자 확인 필요]" 오류를 받으면 그 내용을 설명하고 사용자에게 필요한 값을 물어보세요.
    """
    src = require_user_path(deck_path, param="deck_path", what="그릴 덱 파일")
    dst = require_user_path(output_path)
    args = _dm_args(src) + ["--output", dst]
    if overwrite:
        args.append("--overwrite")
    return run_script(f"{DM_SCRIPTS}/draw_dm_deck_graph.py", args,
                      watch_dirs=[str(Path(dst).parent)],
                      timeout_sec=DM_TIMEOUT_SEC)


@mcp.tool()
def make_dm_termination(
    deck_path: Annotated[Optional[str], Field(
        description=DM_DECK_PATH_DESC)] = None,
    output_path: Annotated[Optional[str], Field(
        description=OUTPUT_PATH_DESC + " 확장자는 .inc.")] = None,
    kind: Annotated[Literal["C", "R"], Field(
        description="종단 소자 종류. C: 커패시터, R: 저항. "
                    "사용자가 말하지 않았으면 C.")] = "C",
    value: Annotated[Optional[str], Field(
        max_length=20,
        description="소자 값 (SPICE 표기, 예: 0.001p, 5f, 50, 1k). "
                    "비우면 C 는 0.001p, R 은 1T.")] = None,
    to: Annotated[str, Field(
        max_length=60,
        description="종단의 반대쪽 끝을 연결할 노드. 기본 0(접지). "
                    "사용자가 말했을 때만 바꾼다.")] = "0",
    exclude: Annotated[list[str], Field(
        description="종단하지 않을 노드 이름의 정규식 목록. "
                    "사용자가 말하지 않았으면 비워 둔다.")] = [],
    overwrite: Annotated[bool, Field(description=OVERWRITE_DESC)] = False,
) -> dict[str, Any]:
    """한쪽만 연결된(열린) 노드마다 종단 소자(C 또는 R) 한 줄을 만들어 .inc 파일로 저장합니다. 덱은 고치지 않습니다.

    언제 사용하나:
    - "터미네이션 달아 줘", "종단 달아 줘", "term 달아 줘", "열린 노드 막아 줘",
      "floating 노드에 cap 달아 줘" 같은 요청.

    사용자에게 받아야 하는 값:
    - deck_path(덱 파일 절대경로)와 output_path(.inc 저장 절대경로)는 필수입니다.
      사용자가 말하지 않은 값이 있으면 호출하지 말고 먼저 물어보세요.
    - kind 와 value 는 사용자가 말한 대로 넣고, 없으면 기본값(C 0.001p)을 씁니다.

    사용하지 않는 경우:
    - 노드를 하나하나 골라서 다르게 달고 싶다는 요청 → 이 도구는 열린 노드
      전부에 같은 값을 답니다. 사용자에게 터미널에서
      "primesim-dm terminate <덱> --gui" 창을 쓰라고 안내하세요.
    - SI fan-out 검사 → check_dm_si_fanout.
    - 덱 일부를 못 읽은(include 누락) 상태 → 이 도구가 거부합니다. include 를 먼저 고치라고 안내하세요.

    출력 형식 (JSON):
    - status: "ok"
    - summary: 수행한 작업 한 줄 요약
    - count: 만든 종단 줄 수
    - nets: [{"net", "element", "ports", "where"}] 종단한 노드와 매달린 인스턴스·포트
    - not_shown: 목록에서 빠진 개수
    - output: 저장한 .inc 의 절대경로
    - created / modified: 새로 만든 / 덮어쓴 파일의 절대경로 목록

    사용자에게 답할 때:
    - 몇 개를 만들었는지와 저장 경로를 알려주세요.
    - 반드시 내용을 검토한 뒤 덱에 .include 하라고 알려주세요
      (안 쓰는 핀인지 빠뜨린 결선인지 도구는 구분하지 못합니다).
    - "[사용자 확인 필요]" 오류를 받으면 그 내용을 설명하고 사용자에게 필요한 값을 물어보세요.
    """
    src = require_user_path(deck_path, param="deck_path", what="종단할 덱 파일")
    dst = require_user_path(output_path)
    args = _dm_args(src) + ["--output", dst, "--kind", kind, "--to", to]
    if value:
        args += ["--value", value]
    for rx in exclude:
        args += ["--exclude", rx]
    if overwrite:
        args.append("--overwrite")
    return run_script(f"{DM_SCRIPTS}/make_dm_termination.py", args,
                      watch_dirs=[str(Path(dst).parent)],
                      timeout_sec=DM_TIMEOUT_SEC)
