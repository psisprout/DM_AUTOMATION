"""The ports window: ``primesim-dm ports deck.sp --gui``.

The instances a port can replace, in deck order, each with the nets its
ports would go on.  Pick the lanes to look at the way the terminate window
works - click, Ctrl-click, Shift-click, or a search with *Select matches* -
and *Take out* puts them on the list.  The sweep (start, stop, points per
decade, z0) is set at the top; the right side shows the ports and the
lines the copy ends with, and *Save* writes the frequency-domain deck.

What was picked is kept per deck (QSettings).  The deck itself comes from
:func:`primesim_dm.ports.write`, which needs no Qt.
"""

import json
import os
import sys

from . import ports as ports_mod
from . import termgui
from .qtcompat import QtCore, QtGui, QtWidgets, exec_
from .termqt import _enum, _fixed_font, _shortcut

INST = 2


class PortsWindow(QtWidgets.QMainWindow):
    def __init__(self, deck, out_path, rails=None, sweep=None, settings=None,
                 overwrite=False):
        super(PortsWindow, self).__init__()
        self.deck = deck
        self.rails = rails if rails is not None else \
            list(ports_mod.graph_mod.DEFAULT_RAILS)
        self.out_path = out_path
        self.overwrite = overwrite
        self.saved_once = False
        self.cands = ports_mod.candidates(deck, rails=self.rails)
        self.picked = []          # instance names, kept in deck order
        sweep = dict(ports_mod.DEFAULTS, **dict(
            (k, v) for k, v in (sweep or {}).items() if v))
        self.settings = settings or QtCore.QSettings("primesim-dm", "ports")
        self.deck_path = os.path.abspath(deck.files[0])
        self.setWindowTitle("ports - %s" % os.path.basename(self.deck_path))
        self.resize(1250, 740)
        self._build(sweep)
        self._fill()
        self._load()
        self._refresh()

    # ---- layout ---------------------------------------------------------
    def _build(self, sweep):
        central = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(central)
        head = QtWidgets.QLabel(
            "<b>%s</b> &nbsp; %d instance(s) a port can replace"
            % (self.deck_path.replace("&", "&amp;").replace("<", "&lt;"),
               len(self.cands)))
        lay.addWidget(head)

        row = QtWidgets.QHBoxLayout()
        self.find = QtWidgets.QLineEdit()
        self.find.setPlaceholderText("search: x_drv_dq*, re:^x_rcv_ca[0-3]$")
        self.find.returnPressed.connect(self.select_matches)
        self.find.textChanged.connect(self._on_find)
        row.addWidget(self.find, 2)
        b = QtWidgets.QPushButton("Select matches")
        b.clicked.connect(self.select_matches)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Add matches")
        b.clicked.connect(lambda: self.select_matches(add=True))
        row.addWidget(b)
        self.ends = QtWidgets.QCheckBox("IO blocks at the ends only")
        self.ends.setToolTip("the drivers and receivers at either end of the "
                             "chain - what a frequency-domain run takes out")
        self.ends.setChecked(any(c["end"] for c in self.cands))
        self.ends.toggled.connect(lambda _on: self._on_find())
        row.addWidget(self.ends)
        self.findinfo = QtWidgets.QLabel("")
        row.addWidget(self.findinfo, 1)
        lay.addLayout(row)

        row = QtWidgets.QHBoxLayout()
        b = QtWidgets.QPushButton("Take out selected")
        b.setToolTip("replace the selected instances with ports (Enter)")
        b.clicked.connect(self.take_out)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Put back")
        b.setToolTip("keep the selected instances in the deck (Delete)")
        b.clicked.connect(self.put_back)
        row.addWidget(b)
        b = QtWidgets.QPushButton("Clear all")
        b.clicked.connect(self.clear_all)
        row.addWidget(b)
        row.addStretch(1)
        self.fields = {}
        for key, label, width in (("fstart", "start", 80),
                                  ("fstop", "stop", 80),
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
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["instance / port net", "pin", "", "at"])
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
        self.btn_save = QtWidgets.QPushButton("Save deck")
        self.btn_save.clicked.connect(self.save)
        bar.addWidget(self.btn_save)
        b = QtWidgets.QPushButton("Save as...")
        b.clicked.connect(self.save_as)
        bar.addWidget(b)
        sl.addLayout(bar)
        self.preview = QtWidgets.QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setLineWrapMode(
            _enum(QtWidgets.QPlainTextEdit, "LineWrapMode.NoWrap"))
        self.preview.setFont(_fixed_font())
        sl.addWidget(self.preview)
        split.addWidget(side)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        lay.addWidget(split, 1)

        note = QtWidgets.QLabel(
            "click: select · Ctrl-click: add or drop · Shift-click: range · "
            "Enter: take out · Del: put back · Ctrl+S: save. The deck is "
            "never changed: the copy comments the taken-out lines with *fd* "
            "and adds the ports, .ac and .lin at the end.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.setCentralWidget(central)

        _shortcut("Return", self.tree, self.take_out)
        _shortcut("Delete", self, self.put_back)
        _shortcut("Ctrl+F", self, lambda: (self.find.setFocus(),
                                           self.find.selectAll()))
        _shortcut("Ctrl+S", self, self.save)
        _shortcut("Escape", self, self.tree.clearSelection)

    def _fill(self):
        bold = QtGui.QFont()
        bold.setBold(True)
        self.role = _enum(QtCore.Qt, "ItemDataRole.UserRole")
        self.heads = {}
        for c in self.cands:
            top = QtWidgets.QTreeWidgetItem(
                ["%s  (%s)" % (c["name"], c["subckt"]),
                 "%d port(s)" % len(c["nets"]), "", c["where"]])
            top.setData(0, self.role, c["name"])
            for col in range(4):
                top.setFont(col, bold)
            for net, pin in zip(c["nets"], c["pins"]):
                child = QtWidgets.QTreeWidgetItem([net, "pin %d" % pin, "",
                                                   ""])
                child.setData(0, self.role, c["name"])
                top.addChild(child)
            self.tree.addTopLevelItem(top)
            self.heads[c["name"]] = top
        self.tree.collapseAll()
        for col in range(4):
            self.tree.resizeColumnToContents(col)
        self._on_find()

    # ---- picking --------------------------------------------------------
    def selected(self):
        names = []
        for item in self.tree.selectedItems():
            name = item.data(0, self.role)
            if name and name not in names:
                names.append(name)
        return names

    def _matches(self):
        pred, err = termgui.name_matcher(self.find.text())
        if pred is None:
            return None, err
        return [c["name"] for c in self.cands
                if pred(c["name"]) or pred(c["subckt"])
                or any(pred(n) for n in c["nets"])], ""

    def _on_find(self):
        hits, err = self._matches()
        self.find.setStyleSheet("QLineEdit { border: 1px solid #c0392b; }"
                                if err else "")
        self.findinfo.setText("bad regex: %s" % err if err else
                              "" if hits is None else "%d found" % len(hits))
        show = set(hits) if hits is not None else None
        ends_only = self.ends.isChecked()
        for c in self.cands:
            hide = (ends_only and not c["end"]) or \
                (show is not None and c["name"] not in show)
            self.heads[c["name"]].setHidden(hide)

    def select_matches(self, add=False):
        hits, err = self._matches()
        if not hits:
            return
        if not add:
            self.tree.clearSelection()
        for name in hits:
            item = self.heads[name]
            if not item.isHidden():
                item.setSelected(True)

    def take_out(self):
        names = self.selected()
        if not names:
            self.statusBar().showMessage("select instances first", 3000)
            return
        order = [c["name"] for c in self.cands]
        self.picked = [n for n in order if n in set(self.picked) | set(names)]
        self._keep()
        self._refresh()

    def put_back(self):
        drop = set(self.selected())
        self.picked = [n for n in self.picked if n not in drop]
        self._keep()
        self._refresh()

    def clear_all(self):
        self.picked = []
        self._keep()
        self._refresh()

    # ---- what the copy would be -------------------------------------------
    def sweep(self):
        return dict((k, f.text().strip()) for k, f in self.fields.items())

    def build(self, path=None):
        """``(text, plan, error)`` for the picks as they stand."""
        if not self.picked:
            return None, None, "nothing taken out yet"
        try:
            pl = ports_mod.plan(self.deck, self.picked, self.rails)
            ports_mod.arrange(self.deck, pl, self.rails)
            files = ports_mod.build(self.deck, pl, path or self.out_path,
                                    **self.sweep())
        except (ports_mod.PortsError, ValueError) as exc:
            return None, None, str(exc)
        self.files = files
        return files[os.path.abspath(path or self.out_path)], pl, ""

    def _refresh(self):
        green = QtGui.QBrush(QtGui.QColor("#1f7a4d"))
        for name, top in self.heads.items():
            on = name in self.picked
            top.setText(2, "→ ports" if on else "")
            top.setForeground(2, green if on else QtGui.QBrush())
        self.tree.resizeColumnToContents(2)
        text, pl, err = self.build()
        if err:
            self.preview.setPlainText(err)
            self.count.setText("")
            return
        tail = text[text.index("* ---- primesim-dm ports"):]
        self.preview.setPlainText(ports_mod.ports_table(pl) + "\n\n" + tail)
        self.count.setText("%d instance(s) out, %d port(s)"
                           % (len(pl.removed), len(pl.ports)))

    # ---- keeping the work -------------------------------------------------
    def _key(self):
        return "picked/" + self.deck_path

    def _keep(self):
        self.settings.setValue(self._key(), json.dumps(self.picked))
        self.settings.sync()

    def _load(self):
        raw = self.settings.value(self._key(), "")
        try:
            names = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            names = []
        self.picked = [c["name"] for c in self.cands if c["name"] in names]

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


def run(deck, out_path, rails=None, sweep=None, overwrite=False):
    """Open the window and return when it is closed."""
    app = QtWidgets.QApplication.instance() or \
        QtWidgets.QApplication(sys.argv[:1])
    win = PortsWindow(deck, out_path, rails=rails, sweep=sweep,
                      overwrite=overwrite)
    win.show()
    return exec_(app)
