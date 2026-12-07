"""IL / RL / PSXT from the Touchstone file a ``ports`` deck writes.

The port map ``ports`` saves next to the deck (``<deck>.fd.ports.json``)
says which lane each port is and whether it is the IN (driver) or OUT
(receiver) end, so the curves come out per net without asking anything:

* IL   - |S(OUT, IN)| of the lane
* RL   - |S(IN, IN)| of the lane, seen from the driver end
* PSXT - power sum, at the lane's OUT, of every other lane's IN:
  sqrt(sum |S(OUT_victim, IN_aggressor)|^2).  With drivers at the same end
  that is the far-end crosstalk; a read with drivers at both ends mixes in
  the near end the way the receiver sees it.

With the drive and the load given (``--ron``, ``--odt`` and the pad / die
capacitances) it adds the voltage transfer function, worked out from the
same S-parameters - no second run:

* VTF    - V(OUT) / Vs of the lane: a source Vs behind Ron (and the pad C)
  at its IN, the ODT R || C at every OUT, every other IN held by Ron
* VTF XT - power sum, at the lane's OUT, of what every other lane's
  source puts there, over Vs

All in dB.  The page is one file with everything in it - no network, no
plotting library - so it opens from a shared folder the same as the guide.
Standard library only.
"""

import cmath
import html
import json
import math
import os
import re

_UNIT = {"hz": 1.0, "khz": 1e3, "mhz": 1e6, "ghz": 1e9}


class TouchstoneError(ValueError):
    pass


def read_touchstone(path):
    """``(freqs, S, z0)``: S[f][i][j] complex, 0-based ports.

    Touchstone 1.x as simulators write it: ``# <unit> S <RI|MA|DB> R <z0>``,
    data wrapped over as many lines as they like, ``!`` comments.  Two-port
    files keep the format's column order (S11 S21 S12 S22)."""
    m = re.search(r"\.s(\d+)p$", path, re.I)
    if not m:
        raise TouchstoneError("%s: not a .sNp name" % path)
    n = int(m.group(1))
    unit, fmt, z0 = 1e9, "MA", 50.0
    nums = []
    with open(path, encoding="utf-8", errors="replace") as fh:
        for raw in fh:
            line = raw.split("!", 1)[0].strip()
            if not line:
                continue
            if line.startswith("#"):
                toks = line[1:].lower().split()
                for i, t in enumerate(toks):
                    if t in _UNIT:
                        unit = _UNIT[t]
                    elif t in ("ri", "ma", "db"):
                        fmt = t.upper()
                    elif t == "r" and i + 1 < len(toks):
                        z0 = float(toks[i + 1])
                    elif t in ("y", "z", "h", "g"):
                        raise TouchstoneError("%s: %s-parameters, not S"
                                              % (path, t.upper()))
                continue
            if line.startswith("["):
                raise TouchstoneError("%s: Touchstone 2 keywords are not "
                                      "read" % path)
            nums.extend(float(t) for t in line.split())
    per = 1 + 2 * n * n
    if not nums or len(nums) % per:
        raise TouchstoneError("%s: %d numbers do not make whole %d-port "
                              "points" % (path, len(nums), n))
    freqs, S = [], []
    for k in range(0, len(nums), per):
        freqs.append(nums[k] * unit)
        vals = nums[k + 1:k + per]
        mat = [[0j] * n for _ in range(n)]
        for idx in range(n * n):
            a, b = vals[2 * idx], vals[2 * idx + 1]
            if fmt == "RI":
                c = complex(a, b)
            elif fmt == "MA":
                c = cmath.rect(a, math.radians(b))
            else:
                c = cmath.rect(10 ** (a / 20.0), math.radians(b))
            if n == 2:
                i, j = idx % 2, idx // 2
            else:
                i, j = idx // n, idx % n
            mat[i][j] = c
        S.append(mat)
    return freqs, S, z0


def _db(x):
    return 20 * math.log10(max(abs(x), 1e-15))


def metrics(freqs, S, ports):
    """``[{lane, in, out, il, rl, psxt}]`` per lane with both ends; the
    curves are lists of dB values over ``freqs``.  ``ports`` is the port
    map's list (1-based ``port``)."""
    lanes = {}
    order = []
    nets = {}
    for p in ports:
        if p["lane"] not in lanes:
            lanes[p["lane"]] = {}
            order.append(p["lane"])
        lanes[p["lane"]].setdefault(p["role"], p["port"] - 1)
        nets[p["port"] - 1] = p.get("net", "")
    full = [(k, lanes[k]["IN"], lanes[k]["OUT"]) for k in order
            if "IN" in lanes[k] and "OUT" in lanes[k]]
    ins = [i for _k, i, _o in full]
    out = []
    for k, i, o in full:
        il, rl, ps = [], [], []
        for mat in S:
            il.append(_db(mat[o][i]))
            rl.append(_db(mat[i][i]))
            p = sum(abs(mat[o][a]) ** 2 for a in ins if a != i)
            ps.append(10 * math.log10(p) if p > 0 else -300.0)
        out.append({"lane": k, "in": i + 1, "out": o + 1,
                    "in_net": nets.get(i, ""), "out_net": nets.get(o, ""),
                    "il": il,
                    "rl": rl, "psxt": ps})
    single = [k for k in order if k not in set(f[0] for f in full)]
    return out, single


def _shunt(r, c, w):
    """R || C as an impedance at angular frequency ``w``; None is open."""
    y = 0j
    if r:
        y += 1.0 / r
    if c:
        y += 1j * w * c
    return None if y == 0 else 1.0 / y


def _gamma(z, z0):
    return 1.0 if z is None else (z - z0) / (z + z0)


def _solve(a, b):
    """``x`` of ``a x = b``, ``b`` a list of columns; complex Gaussian
    elimination with partial pivoting (numpy when it is there)."""
    try:
        import numpy as np
    except ImportError:
        np = None
    if np is not None:
        x = np.linalg.solve(np.array(a), np.array(b).T)
        return x.T.tolist()
    n, m = len(a), len(b)
    w = [list(a[i]) + [b[k][i] for k in range(m)] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(w[r][col]))
        w[col], w[piv] = w[piv], w[col]
        d = w[col][col]
        if d == 0:
            raise ZeroDivisionError("singular")
        row = w[col]
        for r in range(n):
            if r != col and w[r][col] != 0:
                k = w[r][col] / d
                wr = w[r]
                for c in range(col, n + m):
                    wr[c] -= k * row[c]
    return [[w[i][n + k] / w[i][i] for i in range(n)] for k in range(m)]


VTF_REFS = ("vs", "2vs", "dc")


def vtf(freqs, S, z0, ports, rows, ron, odt=None, cpad=None, cdie=None,
        ref="vs"):
    """Add ``vtf`` and ``vtfx`` (dB) to each of ``rows`` from
    :func:`metrics`.

    The network is closed the way the bus runs: each IN port behind Ron
    (with ``cpad`` from it to ground), each OUT port loaded by ``odt`` ||
    ``cdie`` (either may be None: no ODT is open).  One lane's source at a
    time drives 1 V; the voltage at every OUT port is read from the waves:
    ``a = (I - G S)^-1 c``, ``V = sqrt(z0) (a + S a)``.

    ``ref`` scales it: ``vs`` V(OUT)/Vs, ``2vs`` 2 V(OUT)/Vs (0 dB for a
    matched lossless line), ``dc`` each curve over its own first point.
    """
    if ref not in VTF_REFS:
        raise ValueError("ref is one of %s" % ", ".join(VTF_REFS))
    n = len(S[0])
    role = {}
    for p in ports:
        role[p["port"] - 1] = p["role"]
    srcs = [r["in"] - 1 for r in rows]
    rt = math.sqrt(z0)
    curves = [([], []) for _ in rows]
    for fi, f in enumerate(freqs):
        w = 2 * math.pi * f
        zs = _shunt(ron, cpad, w)                 # Thevenin of Ron || Cpad
        es = 1.0 if not cpad else 1.0 / (1 + 1j * w * cpad * ron)
        zl = _shunt(odt, cdie, w)
        g = [_gamma(zs if role.get(k) == "IN" else zl, z0) for k in range(n)]
        mat = S[fi]
        a = [[(1.0 if i == j else 0j) - g[i] * mat[i][j] for j in range(n)]
             for i in range(n)]
        cols = []
        for i in srcs:
            c = [0j] * n
            c[i] = es * rt / (z0 + zs)
            cols.append(c)
        waves = _solve(a, cols)
        volts = []
        for av in waves:
            volts.append([rt * (av[k] + sum(mat[k][j] * av[j]
                                             for j in range(n)))
                          for k in range(n)])
        for li, r in enumerate(rows):
            o = r["out"] - 1
            v = abs(volts[li][o])
            x = sum(abs(volts[aj][o]) ** 2 for aj in range(len(rows))
                    if aj != li)
            curves[li][0].append(v)
            curves[li][1].append(math.sqrt(x))
    for li, r in enumerate(rows):
        main, xt = curves[li]
        scale = 2.0 if ref == "2vs" else 1.0
        if ref == "dc":
            scale = 1.0 / main[0] if main[0] > 0 else 1.0
        r["vtf"] = [_db(v * scale) for v in main]
        r["vtfx"] = [_db(v * scale) if v > 0 else -300.0 for v in xt]
    return rows


def at(freqs, values, f):
    """The value at frequency ``f``, linear in log f between points."""
    if f <= freqs[0]:
        return values[0]
    for k in range(1, len(freqs)):
        if freqs[k] >= f:
            x0, x1 = math.log10(freqs[k - 1]), math.log10(freqs[k])
            t = (math.log10(f) - x0) / (x1 - x0) if x1 > x0 else 0
            return values[k - 1] + t * (values[k] - values[k - 1])
    return values[-1]


def summary(freqs, rows, f):
    has = bool(rows) and "vtf" in rows[0]
    lines = ["lane        IL(dB)   RL(dB)  PSXT(dB)%s   @ %s"
             % ("   VTF(dB)  VTFXT(dB)" if has else "", _fmt_hz(f))]
    for r in rows:
        line = "%-10s %8.2f %8.2f %9.2f" % (
            r["lane"], at(freqs, r["il"], f), at(freqs, r["rl"], f),
            at(freqs, r["psxt"], f))
        if has:
            line += " %9.2f %10.2f" % (at(freqs, r["vtf"], f),
                                       at(freqs, r["vtfx"], f))
        lines.append(line)
    return "\n".join(lines)


def spice_hz(text):
    from .ports import spice_number
    return spice_number(text)


def _fmt_hz(f):
    for scale, unit in ((1e9, "GHz"), (1e6, "MHz"), (1e3, "kHz")):
        if f >= scale:
            return "%g %s" % (round(f / scale, 4), unit)
    return "%g Hz" % f


def render(freqs, rows, single, title, note="", vtf_note=""):
    data = {"f": freqs, "lanes": rows, "single": single, "vtf": vtf_note}
    return PAGE % {"title": html.escape(title), "note": html.escape(note),
                   "data": json.dumps(data, separators=(",", ":"))
                   .replace("</", "<\\/")}


def load_map(snp, map_path=None):
    """The port map for ``snp``: the given file, else ``*.ports.json``
    beside it with the same stem."""
    cands = [map_path] if map_path else []
    stem = os.path.splitext(snp)[0]
    cands += [stem + ".ports.json",
              os.path.join(os.path.dirname(snp),
                           os.path.basename(stem).replace("_fd", ".fd")
                           + ".ports.json")]
    for c in cands:
        if c and os.path.isfile(c):
            with open(c, encoding="utf-8") as fh:
                return json.load(fh), c
    return None, None


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>%(title)s - frequency domain</title>
<style>
body{margin:0;font:13px system-ui,sans-serif;color:#1b2431;background:#fafafa;display:flex;height:100vh}
#side{width:330px;border-right:1px solid #ddd;padding:10px;overflow:auto;background:#fff}
#main{flex:1;overflow:auto;padding:10px 16px}
h1{font-size:16px;margin:0 0 4px}
.note{color:#667;margin-bottom:8px}
input[type=search]{width:100%%;box-sizing:border-box;padding:4px;margin:6px 0}
label{display:block;white-space:nowrap;cursor:pointer}
.sw{display:inline-block;width:10px;height:10px;margin-right:5px;border-radius:2px}
.plot{background:#fff;border:1px solid #e3e3e3;border-radius:6px;margin-bottom:12px}
.plot text{font:11px system-ui,sans-serif;fill:#556}
.plot .t{font-weight:600;font-size:13px;fill:#1b2431}
button{margin:2px 2px 2px 0}
#tip{position:fixed;pointer-events:none;background:#1b2431;color:#fff;padding:4px 6px;border-radius:4px;font-size:12px;display:none;white-space:pre}
table{border-collapse:collapse;margin-top:6px}td,th{padding:2px 8px;text-align:right;}td:nth-child(2),td:nth-child(3),th:nth-child(2),th:nth-child(3){text-align:left}td,th{border-bottom:1px solid #eee}th:first-child,td:first-child{text-align:left}
</style></head><body>
<div id="side">
<h1>%(title)s</h1><div class="note">%(note)s</div>
<input id="find" type="search" placeholder="lanes: ca*, re:^dq[0-3]$">
<button id="all">all</button><button id="none">none</button><button id="found">only found</button>
<div id="list"></div>
<div class="note" id="single"></div>
</div>
<div id="main">
<div>at <input id="fq" size="8" value="">
<span class="note">GHz - the table follows; click a plot to set it</span>
&nbsp; <label style="display:inline"><input type=checkbox id="logx"> log frequency axis</label></div>
<div id="plots"></div>
<table id="tab"></table>
</div>
<div id="tip"></div>
<script>
const D=%(data)s;
const C=["#1f77b4","#d62728","#2ca02c","#9467bd","#ff7f0e","#17becf","#8c564b","#e377c2","#7f7f7f","#bcbd22"];
const on=new Set(D.lanes.map(l=>l.lane));
const K=[["il","Insertion loss  |S(OUT,IN)|"],["rl","Return loss  |S(IN,IN)|"],["psxt","Power-sum crosstalk at OUT"]];
if(D.lanes.length&&D.lanes[0].vtf){K.push(["vtf","VTF  "+D.vtf]);K.push(["vtfx","VTF crosstalk, power sum at OUT  "+D.vtf])}
let W=900;const H=260,L=56,R=12,T=24,B=30;
const lf=D.f.map(Math.log10);let logx=false,x0,x1;
function xv(f){return logx?Math.log10(f):f}
function fx(a){return logx?Math.pow(10,a):a}
function span(){x0=xv(D.f[0]);x1=xv(D.f[D.f.length-1])}span();
let mark=null;
function X(v){return L+(v-x0)/(x1-x0||1)*(W-L-R)}
function ticks(){const t=[];if(logx){for(let e=Math.ceil(x0);e<=Math.floor(x1);e++)for(let m=1;m<10;m++){const v=e+Math.log10(m);if(v>=x0&&v<=x1)t.push([v,m==1])}return t}
 const r=x1-x0,raw=r/8,p=Math.pow(10,Math.floor(Math.log10(raw||1))),st=[1,2,2.5,5,10].map(k=>k*p).find(k=>r/k<=10)||10*p;
 for(let v=Math.ceil(x0/st)*st;v<=x1+st*1e-6;v+=st)t.push([v,true]);return t}
function hz(f){return f>=1e9?(f/1e9).toPrecision(4)/1+" GHz":f>=1e6?(f/1e6).toPrecision(4)/1+" MHz":f>=1e3?(f/1e3).toPrecision(4)/1+" kHz":f+" Hz"}
function match(q){q=q.trim();if(!q)return null;
 if(q.startsWith("re:")){try{const r=new RegExp(q.slice(3),"i");return s=>r.test(s)}catch(e){return null}}
 const pats=q.split(/[\s,]+/).filter(Boolean).map(p=>new RegExp("^"+p.replace(/[.+^${}()|[\]\\]/g,"\\$&").replace(/\*/g,".*").replace(/\?/g,".")+"$","i"));
 return s=>pats.some(r=>r.test(s))}
function list(){const q=match(document.getElementById("find").value);let h="";
 D.lanes.forEach((l,i)=>{if(q&&!q(l.lane))return;
  h+=`<label><input type=checkbox data-l="${l.lane}" ${on.has(l.lane)?"checked":""}><span class=sw style="background:${C[i%%C.length]}"></span>${l.lane} <span class=note title="${l.in_net} -> ${l.out_net}">P${l.in} ${l.in_net} &rarr; P${l.out} ${l.out_net}</span></label>`});
 document.getElementById("list").innerHTML=h;
 document.querySelectorAll("#list input").forEach(b=>b.onchange=()=>{b.checked?on.add(b.dataset.l):on.delete(b.dataset.l);draw()})}
function plot(key,title){
 const ls=D.lanes.map((l,i)=>[l,i]).filter(([l])=>on.has(l.lane));
 let lo=Infinity,hi=-Infinity;ls.forEach(([l])=>l[key].forEach(v=>{if(v>-250){lo=Math.min(lo,v);hi=Math.max(hi,v)}}));
 if(!isFinite(lo)){lo=-60;hi=0}if(hi-lo<1){hi+=0.5;lo-=0.5}
 const st=[1,2,5,10,20,50,100].find(s=>(hi-lo)/s<=8)||100;lo=Math.floor(lo/st)*st;hi=Math.ceil(hi/st)*st;
 const Y=v=>T+(hi-Math.max(v,lo))/(hi-lo)*(H-T-B);
 let s=`<svg class=plot width=${W} height=${H} data-k=${key}><text class=t x=${L} y=16>${title} (dB)</text>`;
 for(let v=lo;v<=hi+1e-9;v+=st)s+=`<line x1=${L} x2=${W-R} y1=${Y(v)} y2=${Y(v)} stroke=#eee /><text x=${L-6} y=${Y(v)+4} text-anchor=end>${v}</text>`;
 ticks().forEach(([v,major])=>{s+=`<line x1=${X(v)} x2=${X(v)} y1=${T} y2=${H-B} stroke=${major?"#ddd":"#f3f3f3"} />`;
  if(major)s+=`<text x=${X(v)} y=${H-B+16} text-anchor=middle>${hz(fx(v))}</text>`});
 ls.forEach(([l,i])=>{s+=`<polyline fill=none stroke=${C[i%%C.length]} stroke-width=1.4 points="${l[key].map((v,k)=>X(xv(D.f[k])).toFixed(1)+","+Y(v).toFixed(1)).join(" ")}" />`});
 if(mark)s+=`<line x1=${X(xv(mark))} x2=${X(xv(mark))} y1=${T} y2=${H-B} stroke=#c0392b stroke-dasharray=4,3 />`;
 return s+"</svg>"}
function val(arr,f){const v=Math.log10(f);if(v<=lf[0])return arr[0];for(let k=1;k<lf.length;k++)if(lf[k]>=v){const t=(v-lf[k-1])/((lf[k]-lf[k-1])||1);return arr[k-1]+t*(arr[k]-arr[k-1])}return arr[arr.length-1]}
function table(){if(!mark){document.getElementById("tab").innerHTML="";return}
 let h=`<tr><th>lane @ ${hz(mark)}</th><th>IN net</th><th>OUT net</th>${K.map(([k])=>"<th>"+k.toUpperCase()+"</th>").join("")}</tr>`;
 D.lanes.filter(l=>on.has(l.lane)).forEach(l=>{h+=`<tr><td>${l.lane}</td><td>${l.in_net}</td><td>${l.out_net}</td>${K.map(([k])=>"<td>"+val(l[k],mark).toFixed(2)+"</td>").join("")}</tr>`});
 document.getElementById("tab").innerHTML=h}
function draw(){W=Math.max(500,document.getElementById("main").clientWidth-40);document.getElementById("plots").innerHTML=K.map(([k,t])=>plot(k,t)).join("");table();
 document.querySelectorAll("svg.plot").forEach(svg=>{const key=svg.dataset.k;
  svg.onmousemove=e=>{const r=svg.getBoundingClientRect(),px=e.clientX-r.left;if(px<L||px>W-R){tip.style.display="none";return}
   const f=fx(x0+(px-L)/(W-L-R)*(x1-x0));let t=hz(f);
   D.lanes.filter(l=>on.has(l.lane)).slice(0,12).forEach(l=>t+=`\n${l.lane}: ${val(l[key],f).toFixed(2)} dB`);
   tip.textContent=t;tip.style.display="block";tip.style.left=(e.clientX+14)+"px";tip.style.top=(e.clientY+10)+"px"};
  svg.onmouseleave=()=>tip.style.display="none";
  svg.onclick=e=>{const r=svg.getBoundingClientRect(),px=e.clientX-r.left;if(px<L)return;
   mark=fx(x0+(px-L)/(W-L-R)*(x1-x0));document.getElementById("fq").value=(mark/1e9).toPrecision(4)/1;draw()}})}
const tip=document.getElementById("tip");
document.getElementById("find").oninput=list;
document.getElementById("all").onclick=()=>{D.lanes.forEach(l=>on.add(l.lane));list();draw()};
document.getElementById("none").onclick=()=>{on.clear();list();draw()};
document.getElementById("found").onclick=()=>{const q=match(document.getElementById("find").value);if(!q)return;on.clear();D.lanes.forEach(l=>{if(q(l.lane))on.add(l.lane)});list();draw()};
document.getElementById("fq").onchange=e=>{const v=parseFloat(e.target.value);mark=v>0?v*1e9:null;draw()};
if(D.single.length)document.getElementById("single").textContent="one end only (no IL/PSXT): "+D.single.join(", ");
document.getElementById("logx").onchange=e=>{logx=e.target.checked;span();draw()};
list();draw();window.onresize=draw;
</script></body></html>
"""
