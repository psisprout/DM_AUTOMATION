"""The ports window: ``primesim-dm ports deck.sp --gui``.

The nets where the channel meets something small beyond it - a driver and
its source, a receiver model, ODT R and C - each with what a port there
takes out.  Pick IN nodes (the driver end) and OUT nodes (the far end) -
click, Ctrl-click, Shift-click, or a search with *Select matches*, then
*Set IN* / *Set OUT*.  The lanes table shows how IN and OUT paired up
(by net name, by the names of what was taken out, or by hand); select one
IN and one OUT and *Pair these* to fix one.  The sweep is set at the top;
the bottom right shows the lines the copy ends with, and *Save* writes the
frequency-domain deck.

What was picked is kept per deck (QSettings).  The deck itself comes from
:func:`primesim_dm.ports.build`, which needs no Qt.
"""

import json
import os
import sys

from . import ports as ports_mod
from . import stages
from . import termgui
from .qtcompat import QtCore, QtGui, QtWidgets, exec_
from .termqt import _enum, _fixed_font, _shortcut

COLS = ["net", "set", "likely", "block", "beyond it (taken out)"]


class PortsWindow(QtWidgets.QMainWindow):
    def __init__(self, deck, out_path, rails=None, sweep=None, settings=None,
                 overwrite=False, pick=None):
        super(PortsWindow, self).__init__()
        self.deck = deck
        self.drop = []
        self.rails = rails if rails is not None else \
            list(ports_mod.graph_mod.DEFAULT_RAILS)
        self.out_path = out_path
        self.overwrite = overwrite
        self.saved_once = False
        self.analysis = stages.analyze(deck, rails=self.rails)
        self.cands = ports_mod.node_candidates(deck, rails=self.rails,
                                               analysis=self.analysis)
        self.by_net = dict((c["net"], c) for c in self.cands)
        self.signal = stages._signal_nets(deck, self.rails)
        self.ins, self.outs, self.pairs = [], [], []
        sweep = dict(ports_mod.DEFAULTS, **dict(
            (k, v) for k, v in (sweep or {}).items() if v))
        self.settings = settings or QtCore.QSettings("primesim-dm", "ports")
        self.deck_path = os.path.abspath(deck.files[0])
        self.setWindowTitle("ports - %s" % os.path.basename(self.deck_path))
        self.resize(1300, 760)
        self._build(sweep)
        self._fill()
        self._load()
        if pick:
            self._take_pick(pick)
        self._refresh()

    # ---- layout ---------------------------------------------------------
    def _build(self, sweep):
        central = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(central)
        head = QtWidgets.QLabel(
            "<b>%s</b> &nbsp; %d net(s) where the channel meets an IO model "
            "or a termination" % (self.deck_path.replace("&", "&amp;")
                                  .replace("<", "&lt;"), len(self.cands)))
        lay.addWidget(head)

        row = QtWidgets.QHBoxLayout()
        self.find = QtWidgets.QLineEdit()
        self.find.setPlaceholderText("search: die_dq*, re:^mdie_ca[0-3]$ "
                                     "- or any signal net's exact name")
        self.find.returnPressed.connect(self.select_matches)
        self.find.textChanged.connect(self._on_find)
        row.addWidget(self.find, 2)
        b = QtWidgets.QPushButton("Select matches")
        b.clicked.connect(self.select_matches)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Add matches")
        b.clicked.connect(lambda: self.select_matches(add=True))
        row.addWidget(b)
        self.ends = QtWidgets.QCheckBox("lane ends only")
        self.ends.setToolTip("nets with a driver, a receiver or an ODT "
                             "beyond them - not the PDN and the like")
        self.ends.setChecked(False)
        self.ends.toggled.connect(lambda _on: self._on_find())
        row.addWidget(self.ends)
        self.findinfo = QtWidgets.QLabel("")
        row.addWidget(self.findinfo, 1)
        lay.addLayout(row)

        row = QtWidgets.QHBoxLayout()
        for label, tip, fn in (
                ("Set IN", "the selected nets are the driver end (I)",
                 lambda: self.set_role("IN")),
                ("Set OUT", "the selected nets are the receiver / ODT end "
                 "(O)", lambda: self.set_role("OUT")),
                ("As suggested", "IN where a source drives what is beyond, "
                 "OUT elsewhere", self.set_suggested),
                ("Clear", "no port on the selected nets (Delete)",
                 self.clear_selected),
                ("Clear all", "", self.clear_all)):
            b = QtWidgets.QPushButton(label)
            b.setToolTip(tip)
            b.clicked.connect(fn)
            row.addWidget(b)
        row.addStretch(1)
        self.fields = {}
        for key, label, width in (("fstart", "start", 80),
                                  ("fstop", "stop", 80),
                                  ("step", "step (0: log)", 80),
                                  ("points", "points/dec", 60),
                                  ("z0", "z0", 60)):
            row.addWidget(QtWidgets.QLabel(label))
            edit = QtWidgets.QLineEdit(str(sweep[key]))
            edit.setMaximumWidth(width)
            edit.textChanged.connect(lambda _t: self._refresh())
            row.addWidget(edit)
            self.fields[key] = edit
        lay.addLayout(row)

        split = QtWidgets.QSplitter()
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setColumnCount(len(COLS))
        self.tree.setHeaderLabels(COLS)
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(_enum(
            QtWidgets.QAbstractItemView, "SelectionMode.ExtendedSelection"))
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        split.addWidget(self.tree)

        side = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        bar = QtWidgets.QHBoxLayout()
        self.count = QtWidgets.QLabel("")
        bar.addWidget(self.count, 1)
        b = QtWidgets.QPushButton("Pair these")
        b.setToolTip("select one IN and one OUT net (either list) and pair "
                     "them into a lane")
        b.clicked.connect(self.pair_selected)
        bar.addWidget(b)
        b = QtWidgets.QPushButton("Unpair")
        b.setToolTip("drop the hand-made pairs of the selected nets")
        b.clicked.connect(self.unpair_selected)
        bar.addWidget(b)
        self.btn_save = QtWidgets.QPushButton("Save deck")
        self.btn_save.clicked.connect(self.save)
        bar.addWidget(self.btn_save)
        b = QtWidgets.QPushButton("Save as...")
        b.clicked.connect(self.save_as)
        bar.addWidget(b)
        sl.addLayout(bar)
        vs = QtWidgets.QSplitter(_enum(QtCore.Qt, "Orientation.Vertical"))
        self.lanes = QtWidgets.QTreeWidget()
        self.lanes.setColumnCount(5)
        self.lanes.setHeaderLabels(["port", "lane", "IN", "OUT",
                                    "paired by"])
        self.lanes.setRootIsDecorated(False)
        self.lanes.setSelectionMode(_enum(
            QtWidgets.QAbstractItemView, "SelectionMode.ExtendedSelection"))
        vs.addWidget(self.lanes)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(
            _enum(QtWidgets.QPlainTextEdit, "LineWrapMode.NoWrap"))
        self.preview.setFont(_fixed_font())
        vs.addWidget(self.preview)
        sl.addWidget(vs)
        split.addWidget(side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)

        note = QtWidgets.QLabel(
            "click: select · Ctrl-click: add or drop · Shift-click: range · "
            "I / O: set IN / OUT · Del: clear · Ctrl+S: save. A port goes on "
            "each picked net; what is beyond it, away from the channel, is "
            "commented out with *fd* in the copy - the deck is never "
            "changed.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.setCentralWidget(central)

        _shortcut("I", self.tree, lambda: self.set_role("IN"))
        _shortcut("O", self.tree, lambda: self.set_role("OUT"))
        _shortcut("Delete", self, self.clear_selected)
        _shortcut("Ctrl+F", self, lambda: (self.find.setFocus(),
                                           self.find.selectAll()))
        _shortcut("Ctrl+S", self, self.save)
        _shortcut("Escape", self, self.tree.clearSelection)

    def _fill(self):
        self.role = _enum(QtCore.Qt, "ItemDataRole.UserRole")
        self.rows = {}
        for c in self.cands:
            self._row(c["net"])
        for col in range(len(COLS)):
            self.tree.resizeColumnToContents(col)
        self._on_find()

    def _row(self, net):
        c = self.by_net.get(net)
        beyond = stages._names(c["outside"]) if c else "(typed in)"
        if c and c["with"]:
            beyond += "   with " + ", ".join(c["with"])
        item = QtWidgets.QTreeWidgetItem(
            [net, "", c["role"] if c else "", c["block"] if c else "",
             beyond])
        item.setData(0, self.role, net)
        self.tree.addTopLevelItem(item)
        self.rows[net] = item
        return item

    # ---- picking --------------------------------------------------------
    def selected(self):
        nets = []
        for tree in (self.tree, self.lanes):
            for item in tree.selectedItems():
                for col in ((0,) if tree is self.tree else (2, 3)):
                    net = item.data(col, self.role)
                    if net and net not in nets:
                        nets.append(net)
        if not nets:
            typed = self.find.text().strip()
            if typed in self.deck.net_users and self.signal(typed):
                nets = [typed]
        return nets

    def _matches(self):
        pred, err = termgui.name_matcher(self.find.text())
        if pred is None:
            return None, err
        return [c["net"] for c in self.cands
                if pred(c["net"]) or pred(c["block"])
                or any(pred(n) for n in c["outside"])], ""

    def _on_find(self):
        hits, err = self._matches()
        self.find.setStyleSheet("QLineEdit { border: 1px solid #c0392b; }"
                                if err else "")
        self.findinfo.setText("bad regex: %s" % err if err else
                              "" if hits is None else "%d found" % len(hits))
        show = set(hits) if hits is not None else None
        ends_only = self.ends.isChecked()
        picked = set(self.ins) | set(self.outs)
        for net, item in self.rows.items():
            c = self.by_net.get(net)
            hide = net not in picked and (
                (ends_only and c is not None and not c["end"]) or
                (show is not None and net not in show))
            item.setHidden(hide)

    def select_matches(self, add=False):
        hits, err = self._matches()
        if not hits:
            return
        if not add:
            self.tree.clearSelection()
        for net in hits:
            item = self.rows[net]
            if not item.isHidden():
                item.setSelected(True)

    def _with(self, nets):
        """The nets plus the other halves of what is beyond them."""
        out = []
        for n in nets:
            for m in [n] + (self.by_net[n]["with"] if n in self.by_net
                            else []):
                if m not in out:
                    out.append(m)
        return out

    def set_role(self, role, nets=None):
        nets = self._with(nets if nets is not None else self.selected())
        if not nets:
            self.statusBar().showMessage("select nets first", 3000)
            return
        for n in nets:
            if n not in self.rows:
                self._row(n)
        self.ins = [n for n in self.ins if n not in nets]
        self.outs = [n for n in self.outs if n not in nets]
        (self.ins if role == "IN" else self.outs).extend(nets)
        self.pairs = [p for p in self.pairs
                      if p[0] in self.ins and p[1] in self.outs]
        self._changed()

    def set_suggested(self):
        nets = self._with(self.selected())
        for role in ("IN", "OUT"):
            self.set_role(role, [n for n in nets if n in self.by_net
                                 and self.by_net[n]["role"] == role])

    def clear_selected(self):
        drop = set(self.selected())
        self.ins = [n for n in self.ins if n not in drop]
        self.outs = [n for n in self.outs if n not in drop]
        self.pairs = [p for p in self.pairs
                      if p[0] not in drop and p[1] not in drop]
        self._changed()

    def clear_all(self):
        self.ins, self.outs, self.pairs = [], [], []
        self._changed()

    def pair_selected(self):
        nets = self.selected()
        a = [n for n in nets if n in self.ins]
        b = [n for n in nets if n in self.outs]
        if len(a) != 1 or len(b) != 1:
            self.statusBar().showMessage(
                "select exactly one IN net and one OUT net", 4000)
            return
        self.pairs = [p for p in self.pairs
                      if a[0] not in p and b[0] not in p] + [(a[0], b[0])]
        self._changed()

    def unpair_selected(self):
        drop = set(self.selected())
        self.pairs = [p for p in self.pairs
                      if p[0] not in drop and p[1] not in drop]
        self._changed()

    def _take_pick(self, pick):
        """IN / OUT / drop as the graph page saved them."""
        ok = lambda n: n in self.deck.net_users and self.signal(n)
        self.ins = [n for n in pick.get("in", []) if ok(n)]
        self.outs = [n for n in pick.get("out", []) if ok(n)
                     and n not in self.ins]
        self.pairs = [tuple(p) for p in pick.get("pairs", [])
                      if p[0] in self.ins and p[1] in self.outs]
        names = set(el.name for el in self.deck.elements)
        self.drop = [d for d in pick.get("drop", []) if d in names]
        for n in self.ins + self.outs:
            if n not in self.rows:
                self._row(n)
        self._changed()

    def _changed(self):
        self._keep()
        self._on_find()
        self._refresh()

    # ---- what the copy would be -------------------------------------------
    def sweep(self):
        return dict((k, f.text().strip()) for k, f in self.fields.items())

    def build(self, path=None):
        """``(text, plan, error)`` for the picks as they stand."""
        if not self.ins and not self.outs:
            return None, None, "no IN or OUT node picked yet"
        try:
            pl = ports_mod.node_plan(self.deck, self.ins, self.outs,
                                     pairs=self.pairs, rails=self.rails,
                                     analysis=self.analysis, drop=self.drop)
            files = ports_mod.build(self.deck, pl, path or self.out_path,
                                    **self.sweep())
        except (ports_mod.PortsError, ValueError) as exc:
            return None, None, str(exc)
        self.files = files
        return files[os.path.abspath(path or self.out_path)], pl, ""

    def _refresh(self):
        green = QtGui.QBrush(QtGui.QColor("#1f7a4d"))
        blue = QtGui.QBrush(QtGui.QColor("#1f4e9a"))
        for net, item in self.rows.items():
            on = "IN" if net in self.ins else "OUT" if net in self.outs \
                else ""
            item.setText(1, on)
            item.setForeground(1, green if on == "IN" else blue if on
                               else QtGui.QBrush())
        self.tree.resizeColumnToContents(1)
        self.lanes.clear()
        text, pl, err = self.build()
        if err:
            self.preview.setPlainText(err)
            self.count.setText("")
            return
        red = QtGui.QBrush(QtGui.QColor("#c0392b"))
        info = dict((i["net"], i) for i in pl.info)
        for a, b, how in pl.pairs:
            item = QtWidgets.QTreeWidgetItem(
                ["%d, %d" % (info[a]["port"], info[b]["port"]),
                 info[a]["lane"], a, b, how])
            item.setData(2, self.role, a)
            item.setData(3, self.role, b)
            self.lanes.addTopLevelItem(item)
        for n in pl.unpaired:
            i = info[n]
            item = QtWidgets.QTreeWidgetItem(
                [str(i["port"]), i["lane"], n if i["role"] == "IN" else "",
                 n if i["role"] == "OUT" else "", "unpaired"])
            item.setData(2 if i["role"] == "IN" else 3, self.role, n)
            for col in range(5):
                item.setForeground(col, red)
            self.lanes.addTopLevelItem(item)
        for col in range(5):
            self.lanes.resizeColumnToContents(col)
        tail = text[text.index("* ---- primesim-dm ports"):]
        note = ports_mod.left_alone_note(ports_mod.left_alone(
            self.deck, self.cands, pl))
        self.preview.setPlainText(ports_mod.ports_table(pl) +
                                  ("\nnote: " + note if note else "") +
                                  "\n\n" + tail)
        self.count.setText("%d port(s), %d lane(s), %d unpaired, %d "
                           "element(s) out%s"
                           % (len(pl.ports), len(pl.pairs),
                              len(pl.unpaired),
                              len(pl.removed) + len(pl.stimuli),
                              ", %d dropped" % len(pl.dropped)
                              if pl.dropped else ""))

    # ---- keeping the work -------------------------------------------------
    def _key(self):
        return "nodes/" + self.deck_path

    def _keep(self):
        self.settings.setValue(self._key(), json.dumps(
            {"in": self.ins, "out": self.outs, "drop": self.drop,
             "pairs": [list(p) for p in self.pairs]}))
        self.settings.sync()

    def _load(self):
        raw = self.settings.value(self._key(), "")
        try:
            got = json.loads(raw) if raw else {}
        except (TypeError, ValueError):
            got = {}
        if not isinstance(got, dict):
            got = {}
        ok = lambda n: n in self.deck.net_users and self.signal(n)
        self.ins = [n for n in got.get("in", []) if ok(n)]
        self.outs = [n for n in got.get("out", []) if ok(n)
                     and n not in self.ins]
        self.pairs = [tuple(p) for p in got.get("pairs", [])
                      if len(p) == 2 and p[0] in self.ins
                      and p[1] in self.outs]
        names = set(el.name for el in self.deck.elements)
        self.drop = [d for d in got.get("drop", []) if d in names]
        for n in self.ins + self.outs:
            if n not in self.rows:
                self._row(n)
        self._on_find()

    # ---- saving -----------------------------------------------------------
    def write(self, path):
        text, pl, err = self.build(path)
        if err:
            self.statusBar().showMessage(err, 5000)
            return None
        from .cli import write_fd_files
        write_fd_files(self.files, pl, self.deck_path, path)
        self.out_path = path
        self.saved_once = True
        extra = len(self.files) - 1
        self.statusBar().showMessage(
            "wrote %s (%d port(s))%s and the port map" % (
                path, len(pl.ports),
                ", %d include copy(ies)" % extra if extra else ""), 8000)
        return path

    def save(self):
        if os.path.exists(self.out_path) and not (self.saved_once
                                                  or self.overwrite):
            yes = _enum(QtWidgets.QMessageBox, "StandardButton.Yes")
            no = _enum(QtWidgets.QMessageBox, "StandardButton.No")
            if QtWidgets.QMessageBox.question(
                    self, "replace?", "%s already exists. Replace it?"
                    % self.out_path, yes | no) != yes:
                return None
        return self.write(self.out_path)

    def save_as(self):
        path, _f = QtWidgets.QFileDialog.getSaveFileName(
            self, "save frequency-domain deck", self.out_path,
            "SPICE deck (*.sp);;all files (*)")
        return self.write(path) if path else None


def run(deck, out_path, rails=None, sweep=None, overwrite=False, pick=None):
    """Open the window and return when it is closed."""
    app = QtWidgets.QApplication.instance() or \
        QtWidgets.QApplication(sys.argv[:1])
    win = PortsWindow(deck, out_path, rails=rails, sweep=sweep,
                      overwrite=overwrite, pick=pick)
    win.show()
    return exec_(app)
