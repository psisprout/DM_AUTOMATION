#!/usr/bin/env python3
"""Rebuild GUIDE.html from GUIDE.md: one page that opens offline.

    python3 make_guide_html.py            # GUIDE.md -> GUIDE.html, next to it
    python3 make_guide_html.py MCP_GUIDE.md   # -> MCP_GUIDE.html

Run it after every change to GUIDE.md, so the two never disagree.  Handles
the Markdown the guide uses and nothing more: headings, paragraphs, pipe
tables, fenced code, bullet lists (one level of nesting), ``---``, inline
code, bold and links.  No external fonts or scripts, so the page works from
a file:// link on a network that reaches nothing.
"""

import html
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def inline(t):
    parts = re.split(r"(`[^`]+`)", t)
    out = []
    for p in parts:
        if p.startswith("`") and p.endswith("`") and len(p) > 1:
            out.append("<code>%s</code>" % html.escape(p[1:-1]))
        else:
            out.append(html.escape(p))
    t = "".join(out)
    t = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", t)
    return re.sub(r"\[(.+?)\]\(([^)\s]+)\)", r'<a href="\2">\1</a>', t)


def cells(row):
    row = row.strip().strip("|")
    return [c.strip().replace("\\|", "|")
            for c in re.split(r"(?<!\\)\|", row)]


def slug(t):
    return re.sub(r"[^\w가-힣]+", "-", t).strip("-").lower()


CSS = """
:root{--bg:#fbfbfa;--fg:#1f2328;--muted:#5f6670;--line:#e3e4e2;--card:#fff;
--code:#f1f1ef;--accent:#2f6fb3;--out:#f6f7f9;--outfg:#2b3138}
@media (prefers-color-scheme:dark){:root{--bg:#17191c;--fg:#e6e7e9;
--muted:#9aa1aa;--line:#2c3036;--card:#1e2125;--code:#2a2e34;
--accent:#7fb2ea;--out:#121417;--outfg:#d3d7dc}}
*{box-sizing:border-box}
html{scroll-behavior:smooth}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.65
-apple-system,"Segoe UI","Malgun Gothic","Apple SD Gothic Neo","Noto Sans KR",
sans-serif}
.wrap{display:grid;grid-template-columns:220px minmax(0,780px);gap:48px;
max-width:1100px;margin:0 auto;padding:40px 24px 80px}
nav{position:sticky;top:24px;align-self:start;font-size:13px;
border-left:1px solid var(--line);padding-left:14px}
nav a{display:block;color:var(--muted);text-decoration:none;padding:3px 0}
nav a:hover{color:var(--accent)}
nav a.l1{font-weight:600;color:var(--fg);margin-top:12px}
main{min-width:0}
h1{font-size:28px;margin:0 0 6px;letter-spacing:-.01em}
h1.part{font-size:22px;margin-top:56px;padding-top:24px;
border-top:1px solid var(--line)}
h2{font-size:20px;margin:40px 0 12px}
h3{font-size:16px;margin:28px 0 8px}
h1,h2,h3{scroll-margin-top:16px}
p{margin:10px 0}
hr{border:0;border-top:1px solid var(--line);margin:36px 0}
a{color:var(--accent)}
code{font:13px/1.5 ui-monospace,"SF Mono",Consolas,"D2Coding",monospace;
background:var(--code);padding:1px 5px;border-radius:4px}
pre{background:var(--code);border-radius:8px;padding:12px 14px;
overflow-x:auto;margin:12px 0}
pre code{background:none;padding:0;font-size:13px}
pre.out{background:var(--out);color:var(--outfg);border:1px solid var(--line)}
.tbl{overflow-x:auto;margin:12px 0}
table{border-collapse:collapse;width:100%;background:var(--card);
border:1px solid var(--line);border-radius:8px;overflow:hidden;font-size:14px}
th,td{text-align:left;padding:8px 12px;border-bottom:1px solid var(--line);
vertical-align:top}
th{font-weight:600;background:var(--code)}
tr:last-child td{border-bottom:0}
ul,ol{padding-left:22px;margin:10px 0}
li{margin:4px 0}
@media (max-width:820px){.wrap{grid-template-columns:1fr;gap:0;
padding:24px 16px 60px}nav{position:static;border:0;padding:0 0 16px;
margin-bottom:8px;border-bottom:1px solid var(--line)}}
@media print{nav{display:none}.wrap{display:block}}
"""

PAGE = """<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title>
<style>%(css)s</style>
</head>
<body>
<div class="wrap">
<nav>%(nav)s</nav>
<main>
<h1>%(title)s</h1>
%(body)s
</main>
</div>
</body>
</html>
"""

_LIST = re.compile(r"\s*(- |\d+\. )")


def _list(items):
    """``[(indent, ordered, text)]`` as nested <ul>/<ol>, one level deep."""
    out, opened = [], []
    for ind, ordered, text in items:
        depth = 1 if ind else 0
        tag = "ol" if ordered else "ul"
        while len(opened) > depth + 1:
            out.append("</%s></li>" % opened.pop())
        if len(opened) < depth + 1:
            if opened:
                out[-1] = out[-1][:-len("</li>")]
            out.append("<%s>" % tag)
            opened.append(tag)
        out.append("<li>%s</li>" % inline(text))
    while opened:
        closing = opened.pop()
        out.append("</%s>%s" % (closing, "</li>" if opened else ""))
    return "".join(out)


def convert(text):
    lines = text.splitlines()
    body, toc, title = [], [], "guide"
    i = 0
    while i < len(lines):
        ln = lines[i]
        if ln.startswith("```"):
            lang = ln[3:].strip()
            i += 1
            buf = []
            while i < len(lines) and not lines[i].startswith("```"):
                buf.append(lines[i])
                i += 1
            cls = ' class="out"' if lang in ("", "spice") else ""
            body.append("<pre%s><code>%s</code></pre>"
                        % (cls, html.escape("\n".join(buf))))
        elif ln.startswith("#"):
            lvl = len(ln) - len(ln.lstrip("#"))
            text_ = ln[lvl:].strip()
            if lvl == 1 and title == "guide" and not body:
                title = text_
            else:
                sid = slug(text_)
                if lvl <= 2:
                    toc.append((lvl, sid, text_))
                cls = ' class="part"' if lvl == 1 else ""
                body.append('<h%d%s id="%s">%s</h%d>'
                            % (lvl, cls, sid, inline(text_), lvl))
        elif ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append(cells(lines[i]))
                i += 1
            i -= 1
            head = "".join("<th>%s</th>" % inline(c) for c in rows[0])
            rest = "".join("<tr>%s</tr>" % "".join(
                "<td>%s</td>" % inline(c) for c in r) for r in rows[2:])
            body.append('<div class="tbl"><table><thead><tr>%s</tr></thead>'
                        "<tbody>%s</tbody></table></div>" % (head, rest))
        elif _LIST.match(ln):
            items = []
            while i < len(lines) and (_LIST.match(lines[i])):
                raw = lines[i]
                ind = len(raw) - len(raw.lstrip())
                m = _LIST.match(raw)
                items.append((ind, m.group(1)[0].isdigit(),
                               raw[m.end():].strip()))
                i += 1
            i -= 1
            body.append(_list(items))
        elif ln.strip() == "---":
            body.append("<hr>")
        elif ln.strip():
            buf = [ln]
            while (i + 1 < len(lines) and lines[i + 1].strip()
                   and not re.match(r"(#|\||```|---)", lines[i + 1])
                   and not _LIST.match(lines[i + 1])):
                i += 1
                buf.append(lines[i])
            body.append("<p>%s</p>" % inline(" ".join(buf)))
        i += 1
    nav = "".join('<a class="l%d" href="#%s">%s</a>' % (l, s, html.escape(t))
                  for l, s, t in toc)
    return PAGE % {"title": html.escape(title), "css": CSS, "nav": nav,
                   "body": "\n".join(body)}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    src = Path(argv[0]).resolve() if argv else HERE / "GUIDE.md"
    dst = src.with_suffix(".html")
    with open(dst, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(convert(src.read_text(encoding="utf-8")))
    print(dst)
    return 0


if __name__ == "__main__":
    sys.exit(main())
