"""A page for terminating open nodes by hand: ``terminate --gui -o term.html``.

``terminate`` on its own puts the same element on every one-sided node.
This is for the other way of working: see every open node, under the
instance it hangs off, pick the ones to terminate (click, ctrl-click,
shift-click, a search), give them a C or an R and a value - different
groups different values if need be - and save the .inc that results.

The list is a two-level tree: instances in deck order on top, their open
nodes under them in port order, which is how the review goes - one block at
a time, against its pin list.  The page writes the same lines ``terminate``
writes, each noting the instance and port it came from.

One self-contained file, like the graph viewer: no library, no network,
opens from file://.  What has been assigned is remembered in the browser
for this deck, so closing the tab does not throw the work away.
"""

import json
import os

DEFAULTS = {"C": "0.001p", "R": "1T"}


def model(deck, floating, source=""):
    """The page's data: instances in deck order, each with its open nodes."""
    order = dict((id(el), i) for i, el in enumerate(deck.elements))
    groups = {}
    for net, el, idx in floating:
        g = groups.setdefault(id(el), {
            "name": el.name, "sub": (el.subckt if el.kind == "X" else None)
            or el.kind, "where": el.where(), "seq": order.get(id(el), 0),
            "nodes": []})
        g["nodes"].append({"net": net, "port": idx})
    instances = sorted(groups.values(), key=lambda g: g["seq"])
    for g in instances:
        g["nodes"].sort(key=lambda n: (n["port"], n["net"]))
        del g["seq"]
    return {"deck": source,
            "name": os.path.basename(source) or "deck",
            "taken": sorted(set(el.name.lower() for el in deck.elements)),
            "defaults": dict(DEFAULTS),
            "instances": instances}


def render(data):
    state = json.dumps(data).replace("</", "<\\/")
    title = _esc(data["name"]) + " - terminate"
    return PAGE % {"title": title, "css": CSS, "js": JS, "state": state,
                   "name": _esc(data["name"]), "deck": _esc(data["deck"])}


def _esc(text):
    return (str(text).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


CSS = r"""
:root {
  --bg: #f6f7f9; --panel: #ffffff; --fg: #1b2431; --muted: #5c6b80;
  --line: #dde3ea; --hover: #eef3f9; --sel: #dcebff; --selbar: #2f6fb5;
  --hit: #fff3c4; --c: #1f7a4d; --r: #9a4a12; --inst: #f0f3f7;
  --code: #f3f5f8;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #12161c; --panel: #171d25; --fg: #e2e8f0; --muted: #93a3b8;
    --line: #2b3541; --hover: #1e2732; --sel: #24405e; --selbar: #8fb4d9;
    --hit: #4a3f16; --c: #6fd39f; --r: #f0a46a; --inst: #1b222c;
    --code: #10151b;
  }
}
* { box-sizing: border-box; }
html, body { height: 100%; }
body { margin: 0; background: var(--bg); color: var(--fg);
  font: 13px/1.45 -apple-system, "Segoe UI", "Malgun Gothic",
  "Noto Sans KR", sans-serif; display: flex; flex-direction: column; }
button, select, input { font: inherit; color: inherit; }
button { background: var(--panel); border: 1px solid var(--line);
  border-radius: 5px; padding: 3px 9px; cursor: pointer; }
button:hover { background: var(--hover); }
button.primary { background: var(--selbar); color: #fff;
  border-color: var(--selbar); }
input[type=text], select { background: var(--panel);
  border: 1px solid var(--line); border-radius: 5px; padding: 3px 7px; }
input.bad { border-color: #c0392b; }
header { padding: 10px 14px 6px; display: flex; gap: 12px;
  align-items: baseline; flex-wrap: wrap; }
header h1 { font-size: 15px; margin: 0; }
header .deck { color: var(--muted); word-break: break-all; }
.bar { display: flex; gap: 8px; align-items: center; flex-wrap: wrap;
  padding: 6px 14px; border-top: 1px solid var(--line); }
.bar .grow { flex: 1; }
.bar .info { color: var(--muted); }
#find { width: 260px; }
#value { width: 80px; }
#to { width: 60px; }
main { flex: 1; display: flex; min-height: 0;
  border-top: 1px solid var(--line); }
#tree { flex: 1; overflow: auto; background: var(--panel);
  user-select: none; }
#side { width: 44%; display: flex; flex-direction: column;
  border-left: 1px solid var(--line); min-width: 0; }
#side .head { display: flex; gap: 8px; align-items: center;
  padding: 6px 10px; border-bottom: 1px solid var(--line); }
#side .head .grow { flex: 1; color: var(--muted); }
#preview { flex: 1; margin: 0; padding: 10px; overflow: auto;
  background: var(--code); font: 12px/1.45 ui-monospace, Consolas,
  "D2Coding", monospace; white-space: pre; }
.row { display: flex; align-items: center; gap: 10px; padding: 3px 12px;
  border-bottom: 1px solid var(--line); cursor: default; }
.row:hover { background: var(--hover); }
.row.inst { background: var(--inst); font-weight: 600; }
.row.inst .caret { width: 14px; color: var(--muted); cursor: pointer; }
.row.inst .sub, .row .muted { color: var(--muted); font-weight: 400; }
.row.node { padding-left: 38px; }
.row.node .net { min-width: 180px; }
.row.node .port { color: var(--muted); min-width: 60px; }
.row .term { margin-left: auto; font-family: ui-monospace, Consolas,
  monospace; font-size: 12px; min-width: 120px; text-align: right; }
.row .term.C { color: var(--c); }
.row .term.R { color: var(--r); }
.row .term.none { color: var(--muted); }
.row.sel { background: var(--sel); box-shadow: inset 3px 0 0 var(--selbar); }
.row.hit .net, .row.inst.hit .name { background: var(--hit);
  border-radius: 3px; }
.row.gone { display: none; }
.empty { padding: 20px; color: var(--muted); }
.note { padding: 6px 14px 10px; color: var(--muted); font-size: 12px; }
@media (max-width: 820px) {
  main { flex-direction: column; }
  #side { width: auto; border-left: 0; border-top: 1px solid var(--line);
    height: 40%; }
  #find { width: 100%; }
}
"""

PAGE = """<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>%(title)s</title>
<style>%(css)s</style>
</head>
<body>
<header>
  <h1>terminate · %(name)s</h1>
  <span class="deck">%(deck)s</span>
  <span class="deck" id="stats"></span>
</header>
<div class="bar">
  <input id="find" type="text" placeholder="search: name, or /regex/">
  <button id="selfound" title="select every node the search finds (an instance that matches brings all its nodes)">select found</button>
  <button id="selall" title="select every open node (ctrl+A)">select all</button>
  <button id="clear" title="select nothing (Esc)">clear</button>
  <span class="info" id="findinfo"></span>
  <span class="grow"></span>
  <span class="info" id="selinfo"></span>
</div>
<div class="bar">
  <label>type <select id="kind">
    <option value="C">C capacitor</option>
    <option value="R">R resistor</option>
  </select></label>
  <label>value <input id="value" type="text"></label>
  <label>to <input id="to" type="text" value="0"></label>
  <button id="apply" class="primary" title="give the selected nodes this termination (Enter)">apply to selected</button>
  <button id="remove" title="take the termination off the selected nodes (Delete)">remove</button>
  <span class="grow"></span>
  <button id="expand">expand all</button>
  <button id="collapse">collapse all</button>
</div>
<main>
  <div id="tree"></div>
  <div id="side">
    <div class="head">
      <span class="grow" id="termcount"></span>
      <button id="save" class="primary">save .inc</button>
      <button id="copy">copy</button>
    </div>
    <pre id="preview"></pre>
  </div>
</main>
<div class="note">click: select · ctrl/⌘-click: add or drop · shift-click:
range · click an instance: all its nodes · Esc: clear · Enter: apply ·
Delete: remove. Review before including: a one-sided net is as often a
forgotten wire as an unused pin.</div>
<script>window.TERM = %(state)s;</script>
<script>%(js)s</script>
</body>
</html>
"""

JS = r"""
(function () {
  var T = window.TERM;
  var tree = document.getElementById('tree');
  var find = document.getElementById('find');
  var findinfo = document.getElementById('findinfo');
  var selinfo = document.getElementById('selinfo');
  var kind = document.getElementById('kind');
  var value = document.getElementById('value');
  var to = document.getElementById('to');
  var preview = document.getElementById('preview');
  var termcount = document.getElementById('termcount');

  // nodes in display order; each knows its instance
  var nodes = [], insts = [];
  T.instances.forEach(function (inst, i) {
    var ids = [];
    inst.nodes.forEach(function (n) {
      var id = 'n' + nodes.length;
      nodes.push({ id: id, net: n.net, port: n.port, inst: i });
      ids.push(id);
    });
    insts.push({ name: inst.name, sub: inst.sub, where: inst.where,
                 ids: ids, open: true });
  });
  var byId = {};
  nodes.forEach(function (n) { byId[n.id] = n; });

  var sel = {}, anchor = null, terms = {}, hits = {};
  var KEY = 'primesim-dm-term:' + T.deck;

  // what was assigned survives closing the tab - per deck, in this browser
  function load() {
    try {
      var saved = JSON.parse(localStorage.getItem(KEY) || '{}');
      nodes.forEach(function (n) {
        var t = saved[n.inst + ':' + n.net];
        if (t) terms[n.id] = t;
      });
    } catch (e) { /* no storage: start empty */ }
  }
  function keep() {
    try {
      var out = {};
      Object.keys(terms).forEach(function (id) {
        var n = byId[id]; out[n.inst + ':' + n.net] = terms[id];
      });
      localStorage.setItem(KEY, JSON.stringify(out));
    } catch (e) { /* not kept, still works */ }
  }

  // ---- the tree ---------------------------------------------------------
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined) e.textContent = text;
    return e;
  }

  function termText(t) {
    return t ? t.kind + ' ' + t.value + (t.to !== '0' ? ' → ' + t.to : '')
             : '—';
  }

  function build() {
    tree.textContent = '';
    if (!nodes.length) {
      tree.appendChild(el('div', 'empty',
        'no open nodes: every net in this deck has two or more elements on it'));
      return;
    }
    insts.forEach(function (inst, i) {
      var head = el('div', 'row inst');
      head.dataset.inst = i;
      var caret = el('span', 'caret', inst.open ? '▾' : '▸');
      caret.onclick = function (e) {
        e.stopPropagation(); inst.open = !inst.open; build();
      };
      head.appendChild(caret);
      head.appendChild(el('span', 'name', inst.name));
      head.appendChild(el('span', 'sub', inst.sub));
      head.appendChild(el('span', 'muted', inst.ids.length + ' open'));
      head.appendChild(el('span', 'muted', inst.where));
      var done = inst.ids.filter(function (id) { return terms[id]; }).length;
      head.appendChild(el('span', 'term' + (done ? '' : ' none'),
        done ? done + ' / ' + inst.ids.length + ' terminated' : ''));
      head.onclick = function (e) { clickInst(i, e); };
      tree.appendChild(head);
      inst.ids.forEach(function (id) {
        var n = byId[id];
        var row = el('div', 'row node' + (inst.open ? '' : ' gone'));
        row.id = id;
        row.appendChild(el('span', 'net', n.net));
        row.appendChild(el('span', 'port', 'port ' + n.port));
        var t = terms[id];
        row.appendChild(el('span', 'term ' + (t ? t.kind : 'none'),
                           termText(t)));
        row.onclick = function (e) { clickNode(id, e); };
        tree.appendChild(row);
      });
    });
    paint();
  }

  function paint() {
    nodes.forEach(function (n) {
      var row = document.getElementById(n.id);
      if (!row) return;
      row.classList.toggle('sel', !!sel[n.id]);
      row.classList.toggle('hit', !!hits[n.id]);
    });
    Array.prototype.forEach.call(tree.querySelectorAll('.row.inst'),
      function (row) {
        var inst = insts[+row.dataset.inst];
        var all = inst.ids.length && inst.ids.every(function (id) {
          return sel[id]; });
        row.classList.toggle('sel', all);
        row.classList.toggle('hit', !!hits['i' + row.dataset.inst]);
      });
    var n = Object.keys(sel).length;
    selinfo.textContent = n ? n + ' node(s) selected' : '';
    render();
  }

  // ---- picking ----------------------------------------------------------
  function visible() {
    var out = [];
    insts.forEach(function (inst) {
      if (inst.open) out = out.concat(inst.ids);
    });
    return out;
  }

  function range(a, b) {
    var list = visible(), i = list.indexOf(a), j = list.indexOf(b);
    if (i < 0 || j < 0) return [b];
    if (i > j) { var k = i; i = j; j = k; }
    return list.slice(i, j + 1);
  }

  function clickNode(id, e) {
    if (e.shiftKey && anchor) {
      if (!(e.ctrlKey || e.metaKey)) sel = {};
      range(anchor, id).forEach(function (x) { sel[x] = true; });
    } else if (e.ctrlKey || e.metaKey) {
      if (sel[id]) delete sel[id]; else sel[id] = true;
      anchor = id;
    } else {
      sel = {}; sel[id] = true; anchor = id;
    }
    paint();
  }

  function clickInst(i, e) {
    var ids = insts[i].ids;
    if (e.shiftKey && anchor) {
      if (!(e.ctrlKey || e.metaKey)) sel = {};
      range(anchor, ids[ids.length - 1]).forEach(function (x) {
        sel[x] = true; });
      ids.forEach(function (x) { sel[x] = true; });
    } else if (e.ctrlKey || e.metaKey) {
      var all = ids.every(function (x) { return sel[x]; });
      ids.forEach(function (x) { if (all) delete sel[x]; else sel[x] = true; });
    } else {
      sel = {};
      ids.forEach(function (x) { sel[x] = true; });
    }
    anchor = ids[0];
    paint();
  }

  // the same rule as the graph viewer's find box: plain text unless it is
  // wrapped in /.../, matched without regard to case
  function matcher(text) {
    text = text.trim();
    if (!text) return null;
    var mo = /^\/(.*)\/([a-z]*)$/.exec(text);
    if (mo) {
      try {
        var rx = new RegExp(mo[1], mo[2].indexOf('i') >= 0 ? mo[2] : mo[2] + 'i');
        return function (s) { return rx.test(s); };
      } catch (err) { return { bad: String(err.message || err) }; }
    }
    var low = text.toLowerCase();
    return function (s) { return s.toLowerCase().indexOf(low) >= 0; };
  }

  function search() {
    hits = {};
    var m = matcher(find.value);
    find.classList.toggle('bad', !!(m && m.bad));
    if (!m || m.bad) {
      findinfo.textContent = m && m.bad ? 'bad regex: ' + m.bad : '';
      paint();
      return [];
    }
    var found = [];
    insts.forEach(function (inst, i) {
      var whole = m(inst.name) || m(inst.sub);
      if (whole) hits['i' + i] = true;
      inst.ids.forEach(function (id) {
        if (whole || m(byId[id].net)) { hits[id] = true; found.push(id); }
      });
      if (found.length && inst.ids.some(function (id) { return hits[id]; }))
        inst.open = true;
    });
    findinfo.textContent = found.length + ' found';
    build();
    return found;
  }

  find.oninput = search;
  document.getElementById('selfound').onclick = function () {
    var found = search();
    if (!found.length) return;
    sel = {};
    found.forEach(function (id) { sel[id] = true; });
    anchor = found[0];
    paint();
  };
  document.getElementById('selall').onclick = function () {
    sel = {}; nodes.forEach(function (n) { sel[n.id] = true; }); paint();
  };
  document.getElementById('clear').onclick = function () {
    sel = {}; paint();
  };
  document.getElementById('expand').onclick = function () {
    insts.forEach(function (i) { i.open = true; }); build();
  };
  document.getElementById('collapse').onclick = function () {
    insts.forEach(function (i) { i.open = false; }); build();
  };

  // ---- assigning --------------------------------------------------------
  value.value = T.defaults.C;
  kind.onchange = function () {
    // a value still at the other kind's default follows the switch; one
    // somebody typed is theirs to keep
    var other = kind.value === 'C' ? 'R' : 'C';
    if (!value.value.trim() || value.value.trim() === T.defaults[other])
      value.value = T.defaults[kind.value];
  };

  function apply() {
    var ids = Object.keys(sel);
    if (!ids.length) { alert('select the nodes to terminate first'); return; }
    var t = { kind: kind.value,
              value: value.value.trim() || T.defaults[kind.value],
              to: to.value.trim() || '0' };
    ids.forEach(function (id) { terms[id] = t; });
    keep(); build();
  }

  function remove() {
    Object.keys(sel).forEach(function (id) { delete terms[id]; });
    keep(); build();
  }

  document.getElementById('apply').onclick = apply;
  document.getElementById('remove').onclick = remove;

  document.addEventListener('keydown', function (e) {
    var typing = e.target.tagName === 'INPUT' || e.target.tagName === 'SELECT';
    if (e.key === 'Enter' && e.target !== find) { apply(); e.preventDefault(); }
    else if (e.key === 'Enter' && e.target === find) {
      document.getElementById('selfound').click(); e.preventDefault();
    }
    else if (typing) return;
    else if (e.key === 'Escape') { sel = {}; paint(); }
    else if ((e.key === 'a' || e.key === 'A') && (e.ctrlKey || e.metaKey)) {
      document.getElementById('selall').click(); e.preventDefault();
    }
    else if (e.key === 'Delete') {
      remove(); e.preventDefault();
    }
  });

  // ---- the .inc ---------------------------------------------------------
  function pad(s, n) { s = String(s); while (s.length < n) s += ' '; return s; }

  function stamp() {
    var d = new Date(), z = function (v) { return (v < 10 ? '0' : '') + v; };
    return d.getFullYear() + '-' + z(d.getMonth() + 1) + '-' + z(d.getDate())
      + ' ' + z(d.getHours()) + ':' + z(d.getMinutes()) + ':'
      + z(d.getSeconds());
  }

  function incText() {
    var picked = nodes.filter(function (n) { return terms[n.id]; });
    var rule = '*' + new Array(75).join('=');
    var out = [rule,
      '* termination for ' + picked.length + ' node(s), picked by hand',
      '* source: ' + T.deck,
      '* generated by primesim-dm terminate --gui at ' + stamp(),
      '*',
      '* REVIEW BEFORE USING. A one-sided net is just as often a',
      '* connection someone forgot as a pin nobody uses; the port',
      '* each line came from is noted so you can tell them apart.',
      rule];
    if (!picked.length) {
      out.push('* nothing terminated yet');
      return { text: out.join('\n') + '\n', count: 0 };
    }
    var taken = {}, next = { C: 0, R: 0 }, group = null;
    T.taken.forEach(function (n) { taken[n] = true; });
    picked.forEach(function (n) {
      var inst = insts[n.inst], t = terms[n.id];
      if (n.inst !== group) {
        group = n.inst;
        var mine = picked.filter(function (p) { return p.inst === group; });
        var head = '*--- ' + inst.name + '  (' + mine.length + ' node(s)) ';
        out.push('*');
        out.push(head + new Array(Math.max(4, 75 - head.length) + 1).join('-'));
      }
      var name;
      do { next[t.kind] += 1; name = t.kind + 'term_' + next[t.kind]; }
      while (taken[name.toLowerCase()]);
      taken[name.toLowerCase()] = true;
      out.push(pad(name, 14) + ' ' + pad(n.net, 28) + ' ' + pad(t.to, 8)
               + ' ' + pad(t.value, 8) + ' $ ' + inst.name + ' port '
               + n.port + ' (' + inst.where + ')');
    });
    return { text: out.join('\n') + '\n', count: picked.length };
  }

  function render() {
    var r = incText();
    preview.textContent = r.text;
    termcount.textContent = r.count + ' of ' + nodes.length
      + ' open node(s) terminated';
  }

  function flash(msg) {
    var was = termcount.textContent;
    termcount.textContent = msg;
    setTimeout(function () { termcount.textContent = was; }, 1400);
  }

  document.getElementById('save').onclick = function () {
    var r = incText();
    if (!r.count) { alert('nothing terminated yet'); return; }
    var a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([r.text], { type: 'text/plain' }));
    a.download = T.name.replace(/\.[^.]*$/, '') + '.term.inc';
    document.body.appendChild(a); a.click(); a.remove();
    setTimeout(function () { URL.revokeObjectURL(a.href); }, 1000);
    flash('saved ' + r.count + ' termination(s)');
  };

  document.getElementById('copy').onclick = function () {
    var r = incText();
    if (!r.count) { alert('nothing terminated yet'); return; }
    var done = function () { flash('copied ' + r.count + ' termination(s)'); };
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(r.text).then(done, fallback);
    } else { fallback(); }
    function fallback() {
      // a file:// page often has no clipboard permission
      var ta = document.createElement('textarea');
      ta.value = r.text; ta.style.position = 'fixed'; ta.style.top = '40px';
      ta.style.left = '10px'; ta.style.width = '60%'; ta.style.height = '60%';
      document.body.appendChild(ta); ta.select();
      try { document.execCommand('copy'); done(); } catch (err) { /* shown */ }
      ta.onblur = function () { ta.remove(); };
    }
  };

  document.getElementById('stats').textContent = nodes.length
    + ' open node(s) on ' + insts.length + ' instance(s)';
  window.__incText = function () { return incText().text; };
  load();
  build();
})();
"""
