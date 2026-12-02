#!/usr/bin/env python3
"""
check_dm_deck_errors.py - 덱의 include 누락과 문법·구조 에러를 찾는다 (연결 수 검사 제외).

사용 예:
    python check_dm_deck_errors.py --deck /proj/sim/lpddr.sp --json
    python check_dm_deck_errors.py --help

MCP.py 의 check_dm_deck_errors tool 이 run_script 로 실행한다.  실제 일은 같은 scripts/
폴더의 primesim_dm_*.py (mcp/deploy.py 가 넣음) 가 하고, 그 파일들은
Path(__file__).parent 기준으로 찾는다 - 작업 폴더나 환경변수는 쓰지 않는다.
"""

import sys
from pathlib import Path

# no __pycache__/ folder: scripts/ holds files only
sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if (HERE / "primesim_dm_tool_cli.py").is_file():
    # deployed: the flat primesim_dm_*.py files sit next to this one
    sys.path.insert(0, str(HERE))
    from primesim_dm_tool_cli import main
else:
    # in the primesim-dm repo: mcp/scripts/ is two folders below the package
    sys.path.insert(0, str(HERE.parent.parent))
    from primesim_dm.tool_cli import main

if __name__ == "__main__":
    sys.exit(main("check_dm_deck_errors"))
