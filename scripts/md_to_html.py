#!/usr/bin/env python3
"""
md_to_html.py — 마크다운 문서를 브라우저로 바로 여는 HTML 한 파일로 바꾼다 (외부 패키지·인터넷 불필요).

사용 예:
    python3 scripts/md_to_html.py docs/mcp_tool_registry.md            # → docs/mcp_tool_registry.html
    python3 scripts/md_to_html.py docs/current_profile_mcp.md -o /공유폴더/manual.html

지원: 제목(#), 표, 코드 블록(```), 목록(-, 1.), 인용(>), 구분선(---), **굵게**, `코드`, [링크](주소)
문서 안의 다른 .md 링크는 같은 이름의 .html 링크로 바꾼다.
"""

import argparse
import html
import re
import sys
from pathlib import Path

CSS = """
:root { color-scheme: light dark; --bg:#ffffff; --fg:#191919; --muted:#666666; --line:#e7e7e7; --code:#f5f5f5; --accent:#257de0; }
@media (prefers-color-scheme: dark) { :root { --bg:#191919; --fg:#efefef; --muted:#9c9c9c; --line:#303030; --code:#242424; --accent:#338ced; } }
* { box-sizing: border-box; }
body { margin: 0; background: var(--bg); color: var(--fg); font: 14.5px/1.65 system-ui, -apple-system, "Segoe UI", "Noto Sans KR", "Malgun Gothic", sans-serif; }
main { max-width: 1080px; margin: 0 auto; padding: 24px 28px 64px; }
nav.toc { border: 1px solid var(--line); border-radius: 8px; padding: 10px 16px; margin: 12px 0 20px; font-size: 13.5px; }
nav.toc b { display: block; margin-bottom: 4px; }
nav.toc a { color: var(--accent); text-decoration: none; } nav.toc a:hover { text-decoration: underline; }
nav.toc ul { margin: 0; padding-left: 18px; }
h1 { font-size: 24px; margin: 8px 0 12px; } h2 { font-size: 19px; margin: 32px 0 10px; padding-bottom: 6px; border-bottom: 1px solid var(--line); }
h3 { font-size: 16px; margin: 22px 0 8px; } h4 { font-size: 14.5px; margin: 18px 0 6px; }
a { color: var(--accent); }
code { font: 12.5px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, "D2Coding", monospace; background: var(--code); padding: 1px 5px; border-radius: 4px; }
pre { background: var(--code); border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; overflow-x: auto; }
pre code { background: none; padding: 0; font-size: 12.5px; white-space: pre; }
table { border-collapse: collapse; width: 100%; margin: 10px 0 16px; font-size: 13.5px; display: block; overflow-x: auto; }
th, td { border: 1px solid var(--line); padding: 6px 10px; text-align: left; vertical-align: top; }
th { background: var(--code); font-weight: 600; white-space: nowrap; }
blockquote { margin: 10px 0; padding: 4px 14px; border-left: 3px solid var(--line); color: var(--muted); }
hr { border: 0; border-top: 1px solid var(--line); margin: 28px 0; }
.foot { color: var(--muted); font-size: 12px; margin-top: 40px; }
"""


def _link(m):
    href = re.sub(r"\.md(#|$)", r".html\1", m.group(2))
    return '<a href="' + html.escape(href) + '">' + m.group(1) + "</a>"


def inline(s: str) -> str:
    parts = re.split(r"(`[^`]+`)", s)
    out = []
    for p in parts:
        if p.startswith("`") and p.endswith("`") and len(p) > 1:
            out.append("<code>" + html.escape(p[1:-1]) + "</code>")
            continue
        p = html.escape(p, quote=False)
        p = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", p)
        p = re.sub(r"\[([^\]]+)\]\(([^)\s]+)\)", _link, p)
        out.append(p)
    return "".join(out)


def slug(text: str, used: dict) -> str:
    s = re.sub(r"[^\w가-힣\- ]", "", text).strip().replace(" ", "-").lower() or "sec"
    n = used.get(s, 0)
    used[s] = n + 1
    return s if n == 0 else f"{s}-{n}"


def convert(md: str):
    lines = md.replace("\r\n", "\n").split("\n")
    out, toc, used = [], [], {}
    k = 0
    title = None
    while k < len(lines):
        ln = lines[k]
        if ln.startswith("```"):
            buf = []
            k += 1
            while k < len(lines) and not lines[k].startswith("```"):
                buf.append(lines[k])
                k += 1
            out.append("<pre><code>" + html.escape("\n".join(buf)) + "</code></pre>")
            k += 1
            continue
        m = re.match(r"^(#{1,6})\s+(.*)$", ln)
        if m:
            lv, text = len(m.group(1)), m.group(2).strip()
            sid = slug(text, used)
            if lv == 1 and title is None:
                title = re.sub(r"[`*]", "", text)
            if lv in (2, 3):
                toc.append((lv, sid, text))
            out.append(f'<h{lv} id="{sid}">{inline(text)}</h{lv}>')
            k += 1
            continue
        if re.match(r"^\s*(-{3,}|\*{3,})\s*$", ln):
            out.append("<hr>")
            k += 1
            continue
        if ln.lstrip().startswith("|") and k + 1 < len(lines) and re.match(r"^\s*\|?[\s:\-|]+\|[\s:\-|]*$", lines[k + 1]):
            def cells(row):
                row = row.strip().strip("|")
                return [c.strip() for c in re.split(r"(?<!\\)\|", row)]
            head = cells(ln)
            rows = []
            k += 2
            while k < len(lines) and lines[k].lstrip().startswith("|"):
                rows.append(cells(lines[k]))
                k += 1
            t = ["<table><thead><tr>" + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>"]
            for r in rows:
                t.append("<tr>" + "".join(f"<td>{inline(c.replace(chr(92) + '|', '|'))}</td>" for c in r) + "</tr>")
            out.append("".join(t) + "</tbody></table>")
            continue
        if re.match(r"^\s*([-*]|\d+\.)\s+", ln):
            ordered = bool(re.match(r"^\s*\d+\.", ln))
            items = []   # (indent, text)
            while k < len(lines) and (re.match(r"^\s*([-*]|\d+\.)\s+", lines[k]) or
                                      (lines[k].startswith("  ") and lines[k].strip() and items)):
                mm = re.match(r"^(\s*)([-*]|\d+\.)\s+(.*)$", lines[k])
                if mm:
                    items.append([len(mm.group(1)), mm.group(3)])
                else:
                    items[-1][1] += " " + lines[k].strip()
                k += 1
            out.append(render_list(items, ordered))
            continue
        if ln.startswith(">"):
            buf = []
            while k < len(lines) and lines[k].startswith(">"):
                buf.append(lines[k][1:].strip())
                k += 1
            out.append("<blockquote>" + inline(" ".join(buf)) + "</blockquote>")
            continue
        if not ln.strip():
            k += 1
            continue
        buf = []
        while k < len(lines) and lines[k].strip() and not re.match(r"^(#{1,6}\s|```|\s*\||\s*([-*]|\d+\.)\s|>)", lines[k]):
            buf.append(lines[k].strip())
            k += 1
        out.append("<p>" + inline(" ".join(buf)) + "</p>")
    return title, toc, "\n".join(out)


def render_list(items, ordered):
    tag = "ol" if ordered else "ul"
    html_out, stack = [], []
    for ind, text in items:
        while stack and ind < stack[-1]:
            html_out.append(f"</li></{tag}>")
            stack.pop()
        if not stack or ind > stack[-1]:
            html_out.append(f"<{tag}>")
            stack.append(ind)
        else:
            html_out.append("</li>")
        html_out.append("<li>" + inline(text))
    while stack:
        html_out.append(f"</li></{tag}>")
        stack.pop()
    return "".join(html_out)


def main(argv=None):
    ap = argparse.ArgumentParser(description="마크다운 → 단독 HTML")
    ap.add_argument("md")
    ap.add_argument("-o", "--output")
    a = ap.parse_args(argv)
    src = Path(a.md)
    if not src.is_file():
        print(f"파일이 없습니다: {src}", file=sys.stderr)
        return 2
    title, toc, body = convert(src.read_text(encoding="utf-8"))
    title = title or src.stem
    toc_html = ""
    if len(toc) > 2:
        lis = "".join(f'<li style="margin-left:{(lv - 2) * 14}px"><a href="#{sid}">{inline(t)}</a></li>' for lv, sid, t in toc)
        toc_html = f'<nav class="toc"><b>목차</b><ul>{lis}</ul></nav>'
    first_h1_end = body.find("</h1>")
    if first_h1_end >= 0:
        body = body[:first_h1_end + 5] + toc_html + body[first_h1_end + 5:]
    else:
        body = toc_html + body
    page = (f'<!DOCTYPE html>\n<html lang="ko">\n<head>\n<meta charset="utf-8">\n'
            f'<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>{html.escape(title)}</title>\n'
            f'<style>{CSS}</style>\n</head>\n<body>\n<main>\n{body}\n'
            f'<div class="foot">원본: {html.escape(src.name)} (scripts/md_to_html.py로 생성)</div>\n</main>\n</body>\n</html>\n')
    out = Path(a.output) if a.output else src.with_suffix(".html")
    out.write_text(page, encoding="utf-8")
    print(f"저장: {out.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
