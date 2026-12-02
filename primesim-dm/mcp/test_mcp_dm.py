"""Call the four primesim-dm tools through MCP.py, as guide section 5.2 does.

    python test_mcp_dm.py <MCP.py> <deck.sp (absolute)> <output folder> 2>/dev/null

No agent involved: it starts MCP.py over stdio, lists the tools and calls
each one, including the calls that must come back as "[사용자 확인 필요]".
Works with mcp 1.x and 2.x.  Files are written into <output folder> only.
"""

import asyncio
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TOOLS = ["check_dm_si_fanout", "check_dm_deck_errors", "draw_dm_deck_graph",
         "make_dm_termination"]


def tests(deck, out):
    inc = os.path.join(out, "dm_term_test.inc")
    html = os.path.join(out, "dm_graph_test.html")
    return [
        # (tool, values, should it fail asking the user)
        ("check_dm_si_fanout", {}, True),
        ("check_dm_si_fanout", {"deck_path": deck}, False),
        ("check_dm_si_fanout", {"deck_path": deck,
                                "keep_net": ["^vdd", "^vss"], "limit": 5},
         False),
        ("check_dm_deck_errors", {"deck_path": "relative/deck.sp"}, True),
        ("check_dm_deck_errors", {"deck_path": deck}, False),
        ("draw_dm_deck_graph", {"deck_path": deck}, True),
        ("draw_dm_deck_graph", {"deck_path": deck, "output_path": html},
         False),
        ("make_dm_termination", {"deck_path": deck, "output_path": inc},
         False),
        # the same file again, no overwrite: the user has to decide
        ("make_dm_termination", {"deck_path": deck, "output_path": inc},
         True),
        ("make_dm_termination", {"deck_path": deck, "output_path": inc,
                                 "kind": "R", "value": "50",
                                 "overwrite": True}, False),
    ]


async def main(mcp_path, deck, out):
    for path in (os.path.join(out, "dm_term_test.inc"),
                 os.path.join(out, "dm_graph_test.html")):
        if os.path.exists(path):
            os.remove(path)
    params = StdioServerParameters(command=sys.executable, args=[mcp_path])
    bad = 0
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = [t.name for t in (await session.list_tools()).tools]
            missing = [t for t in TOOLS if t not in listed]
            print("tool 목록에 없음:" if missing else "tool 4개 모두 보임",
                  missing or "")
            bad += len(missing)
            for name, args, should_ask in tests(deck, out):
                result = await session.call_tool(name, args)
                is_error = getattr(result, "is_error",
                                   getattr(result, "isError", None))
                text = result.content[0].text if result.content else ""
                asked = bool(is_error) and "[사용자 확인 필요]" in text
                ok = asked if should_ask else not is_error
                bad += not ok
                print("\n== %s %s %s\n오류 여부: %s\n%s"
                      % ("OK  " if ok else "FAIL", name, args, is_error,
                         text[:600]))
    print("\n%s" % ("all as expected" if not bad else "%d unexpected" % bad))
    return 1 if bad else 0


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    sys.exit(asyncio.run(main(*sys.argv[1:])))
