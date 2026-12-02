"""The terminate window: ``primesim-dm terminate deck.sp --gui``.

Every open node, under the instance it hangs off - instances in deck order
on top, their nodes by port - as a tree to pick from the way the channel
tool's port tables work: click, Ctrl-click, Shift-click, or a search
(``DQ*``, ``re:^XIO``) with *Select matches* / *Add matches* / *Show
matches only*.  Give the picked nodes a C or an R and a value, again with
other values for other nodes, and save the .inc next to the deck.

What was assigned is kept per deck (QSettings), so closing the window does
not lose the work.  Needs a Qt binding (see :mod:`primesim_dm.qtcompat`);
the lines it writes come from :func:`primesim_dm.termgui.inc_text`, which
needs none.
"""

import datetime
import json
import os
import sys

from . import termgui
from .qtcompat import QtCore, QtGui, QtWidgets, exec_

C_COLOUR = "#1f7a4d"
R_COLOUR = "#9a4a12"
NODE = 1        # item data: a node, (instance index, net)
INST = 2        # item data: an instance, its index


def _enum(owner, path):
    """``owner.A.B`` on Qt6, ``owner.B`` on Qt5 - whichever exists."""
    obj = owner
    try:
        for part in path.split("."):
            obj = getattr(obj, part)
        return obj
    except AttributeError:
        return getattr(owner, path.split(".")[-1])


def _fixed_font():
    """A fixed-pitch font, so the .inc columns line up as they will in vi.

    The system's fixed font is asked for first; where it comes back
    proportional (a bare X session without a font configured for it), a
    known monospace family is tried instead.
    """
    font = QtGui.QFontDatabase.systemFont(
        _enum(QtGui.QFontDatabase, "SystemFont.FixedFont"))
    if QtGui.QFontInfo(font).fixedPitch():
        return font
    for family in ("DejaVu Sans Mono", "Liberation Mono", "Courier New",
                   "Courier", "Monospace"):
        font = QtGui.QFont(family)
        font.setStyleHint(_enum(QtGui.QFont, "StyleHint.TypeWriter"))
        if QtGui.QFontInfo(font).fixedPitch():
            return font
    return font


def _shortcut(keys, parent, slot):
    cls = getattr(QtGui, "QShortcut", None) or QtWidgets.QShortcut
    sc = cls(QtGui.QKeySequence(keys), parent)
    sc.activated.connect(slot)
    return sc


class TermWindow(QtWidgets.QMainWindow):
    def __init__(self, data, out_path=None, settings=None):
        super(TermWindow, self).__init__()
        self.data = data
        self.out_path = out_path
        self.saved_once = False
        self.terms = {}           # (instance index, net) -> {kind, value, to}
        self.settings = settings or QtCore.QSettings("primesim-dm",
                                                     "terminate")
        self.setWindowTitle("terminate - %s" % data["name"])
        self.resize(1200, 720)
        self._build()
        self._fill()
        self._load()
        self._refresh()

    # ---- layout ---------------------------------------------------------
    def _build(self):
        central = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(central)

        total = sum(len(i["nodes"]) for i in self.data["instances"])
        head = QtWidgets.QLabel(
            "<b>%s</b> &nbsp; %d open node(s) on %d instance(s)"
            % (self.data["deck"].replace("&", "&amp;").replace("<", "&lt;"),
               total, len(self.data["instances"])))
        head.setTextInteractionFlags(
            _enum(QtCore.Qt, "TextInteractionFlag.TextSelectableByMouse"))
        lay.addWidget(head)

        row = QtWidgets.QHBoxLayout()
        self.find = QtWidgets.QLineEdit()
        self.find.setPlaceholderText("search: DQ*, txd0 rxd0, re:^XIO_DQ")
        self.find.setToolTip("globs (comma or space separated, whole name), "
                             "or re:<regex> / /<regex>/; an instance that "
                             "matches brings all its nodes")
        self.find.returnPressed.connect(self.select_matches)
        self.find.textChanged.connect(self._on_find)
        row.addWidget(self.find, 2)
        self.btn_select = QtWidgets.QPushButton("Select matches")
        self.btn_select.clicked.connect(self.select_matches)
        self.btn_add = QtWidgets.QPushButton("Add matches")
        self.btn_add.clicked.connect(lambda: self.select_matches(add=True))
        self.only = QtWidgets.QCheckBox("Show matches only")
        self.only.toggled.connect(lambda _on: self._on_find())
        btn_all = QtWidgets.QPushButton("Select all")
        btn_all.clicked.connect(self.select_all)
        btn_clear = QtWidgets.QPushButton("Clear")
        btn_clear.clicked.connect(self.clear_selection)
        for w in (self.btn_select, self.btn_add, self.only, btn_all,
                  btn_clear):
            row.addWidget(w)
        self.findinfo = QtWidgets.QLabel("")
        row.addWidget(self.findinfo, 1)
        lay.addLayout(row)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("type"))
        self.kind = QtWidgets.QComboBox()
        self.kind.addItem("C capacitor", "C")
        self.kind.addItem("R resistor", "R")
        self.kind.currentIndexChanged.connect(self._on_kind)
        row.addWidget(self.kind)
        row.addWidget(QtWidgets.QLabel("value"))
        self.value = QtWidgets.QLineEdit(self.data["defaults"]["C"])
        self.value.setMaximumWidth(110)
        self.value.returnPressed.connect(self.apply)
        row.addWidget(self.value)
        row.addWidget(QtWidgets.QLabel("to"))
        self.to = QtWidgets.QLineEdit("0")
        self.to.setMaximumWidth(80)
        self.to.returnPressed.connect(self.apply)
        row.addWidget(self.to)
        self.btn_apply = QtWidgets.QPushButton("Apply to selected")
        self.btn_apply.setToolTip("give the selected nodes this termination "
                                  "(Enter in value/to)")
        self.btn_apply.clicked.connect(self.apply)
        self.btn_remove = QtWidgets.QPushButton("Remove")
        self.btn_remove.setToolTip("take the termination off the selected "
                                   "nodes (Delete)")
        self.btn_remove.clicked.connect(self.remove)
        row.addWidget(self.btn_apply)
        row.addWidget(self.btn_remove)
        row.addStretch(1)
        btn = QtWidgets.QPushButton("Expand all")
        btn.clicked.connect(lambda: self.tree.expandAll())
        row.addWidget(btn)
        btn = QtWidgets.QPushButton("Collapse all")
        btn.clicked.connect(lambda: self.tree.collapseAll())
        row.addWidget(btn)
        lay.addLayout(row)

        split = QtWidgets.QSplitter()
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setColumnCount(4)
        self.tree.setHeaderLabels(["instance / node", "port", "termination",
                                   "at"])
        self.tree.setSelectionMode(_enum(
            QtWidgets.QAbstractItemView, "SelectionMode.ExtendedSelection"))
        self.tree.setUniformRowHeights(True)
        self.tree.setAlternatingRowColors(True)
        self.tree.itemSelectionChanged.connect(self._on_selection)
        split.addWidget(self.tree)

        side = QtWidgets.QWidget()
        sl = QtWidgets.QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 0)
        bar = QtWidgets.QHBoxLayout()
        self.count = QtWidgets.QLabel("")
        bar.addWidget(self.count, 1)
        self.btn_save = QtWidgets.QPushButton("Save .inc")
        self.btn_save.clicked.connect(self.save)
        self.btn_saveas = QtWidgets.QPushButton("Save as...")
        self.btn_saveas.clicked.connect(self.save_as)
        self.btn_copy = QtWidgets.QPushButton("Copy")
        self.btn_copy.clicked.connect(self.copy)
        for w in (self.btn_save, self.btn_saveas, self.btn_copy):
            bar.addWidget(w)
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
            "an instance: all its nodes · Del: remove · Ctrl+F: search · "
            "Ctrl+S: save. Review before including: a one-sided net is as "
            "often a forgotten wire as an unused pin.")
        note.setWordWrap(True)
        lay.addWidget(note)
        self.setCentralWidget(central)

        _shortcut("Delete", self, self.remove)
        _shortcut("Ctrl+F", self, lambda: (self.find.setFocus(),
                                           self.find.selectAll()))
        _shortcut("Ctrl+S", self, self.save)
        _shortcut("Escape", self, self.clear_selection)

    def _fill(self):
        bold = QtGui.QFont()
        bold.setBold(True)
        role = _enum(QtCore.Qt, "ItemDataRole.UserRole")
        self.role = role
        self.items = {}           # key -> node item
        self.heads = []           # instance items, by index
        for i, inst in enumerate(self.data["instances"]):
            top = QtWidgets.QTreeWidgetItem(
                ["%s  (%s)" % (inst["name"], inst["sub"]),
                 "%d open" % len(inst["nodes"]), "", inst["where"]])
            top.setData(0, role, [INST, i])
            for col in range(4):
                top.setFont(col, bold)
            for node in inst["nodes"]:
                child = QtWidgets.QTreeWidgetItem(
                    [node["net"], "port %d" % node["port"], "—", ""])
                child.setData(0, role, [NODE, i, node["net"]])
                top.addChild(child)
                self.items[(i, node["net"])] = child
            self.tree.addTopLevelItem(top)
            self.heads.append(top)
        self.tree.expandAll()
        for col in range(4):
            self.tree.resizeColumnToContents(col)

    # ---- what is picked ---------------------------------------------------
    def _key(self, item):
        d = item.data(0, self.role)
        if d and d[0] == NODE:
            return (int(d[1]), d[2])
        return None

    def selected_keys(self):
        keys = []
        for item in self.tree.selectedItems():
            k = self._key(item)
            if k is not None and k not in keys:
                keys.append(k)
        return keys

    def _on_selection(self):
        # an instance picked is all of its nodes picked
        self.tree.blockSignals(True)
        for top in self.heads:
            if top.isSelected():
                for j in range(top.childCount()):
                    top.child(j).setSelected(True)
        self.tree.blockSignals(False)
        n = len(self.selected_keys())
        self.statusBar().showMessage("%d node(s) selected" % n if n else "")

    def select_all(self):
        self.tree.blockSignals(True)
        for item in self.items.values():
            if not item.isHidden():
                item.setSelected(True)
        self.tree.blockSignals(False)
        self._on_selection()

    def clear_selection(self):
        self.tree.clearSelection()

    def _matches(self):
        pred, err = termgui.name_matcher(self.find.text())
        if pred is None:
            return None, err
        hits = []
        for i, inst in enumerate(self.data["instances"]):
            whole = pred(inst["name"]) or pred(inst["sub"])
            for node in inst["nodes"]:
                if whole or pred(node["net"]):
                    hits.append((i, node["net"]))
        return hits, ""

    def _on_find(self):
        hits, err = self._matches()
        bad = bool(err)
        self.find.setStyleSheet("QLineEdit { border: 1px solid #c0392b; }"
                                if bad else "")
        if bad:
            self.findinfo.setText("bad regex: %s" % err)
        elif hits is None:
            self.findinfo.setText("")
        else:
            self.findinfo.setText("%d found" % len(hits))
        show = set(hits or [])
        filtering = self.only.isChecked() and hits is not None
        for key, item in self.items.items():
            item.setHidden(filtering and key not in show)
        for top in self.heads:
            kids = [top.child(j) for j in range(top.childCount())]
            top.setHidden(filtering and all(k.isHidden() for k in kids))

    def select_matches(self, add=False):
        hits, err = self._matches()
        if not hits:
            self.findinfo.setText("bad regex: %s" % err if err
                                  else "0 found" if hits == [] else "")
            return
        self.tree.blockSignals(True)
        if not add:
            self.tree.clearSelection()
        for key in hits:
            item = self.items[key]
            item.setSelected(True)
            item.parent().setExpanded(True)
        self.tree.blockSignals(False)
        self.tree.scrollToItem(self.items[hits[0]])
        self._on_selection()

    # ---- assigning --------------------------------------------------------
    def _on_kind(self, _index=None):
        # a value still at the other kind's default follows the switch; one
        # somebody typed is theirs to keep
        kind = self.kind.currentData()
        other = "R" if kind == "C" else "C"
        text = self.value.text().strip()
        if not text or text == self.data["defaults"][other]:
            self.value.setText(self.data["defaults"][kind])

    def apply(self):
        keys = self.selected_keys()
        if not keys:
            self.statusBar().showMessage(
                "select the nodes to terminate first", 3000)
            return
        kind = self.kind.currentData()
        t = {"kind": kind,
             "value": self.value.text().strip()
             or self.data["defaults"][kind],
             "to": self.to.text().strip() or "0"}
        for key in keys:
            self.terms[key] = dict(t)
        self._keep()
        self._refresh()
        self.statusBar().showMessage(
            "%s %s on %d node(s)" % (t["kind"], t["value"], len(keys)), 3000)

    def remove(self):
        keys = self.selected_keys()
        for key in keys:
            self.terms.pop(key, None)
        self._keep()
        self._refresh()

    def _refresh(self):
        for key, item in self.items.items():
            t = self.terms.get(key)
            if t:
                text = "%s %s" % (t["kind"], t["value"])
                if t.get("to", "0") != "0":
                    text += " → %s" % t["to"]
                item.setText(2, text)
                item.setForeground(2, QtGui.QBrush(QtGui.QColor(
                    C_COLOUR if t["kind"] == "C" else R_COLOUR)))
            else:
                item.setText(2, "—")
                item.setForeground(2, QtGui.QBrush())
        for i, top in enumerate(self.heads):
            done = sum(1 for n in self.data["instances"][i]["nodes"]
                       if (i, n["net"]) in self.terms)
            top.setText(2, "%d / %d" % (done, top.childCount())
                        if done else "")
        text, count = self.inc_text()
        self.preview.setPlainText(text)
        total = len(self.items)
        self.count.setText("%d of %d open node(s) terminated"
                           % (count, total))

    def inc_text(self):
        stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        return termgui.inc_text(self.data, self.terms, stamp=stamp)

    # ---- keeping the work -------------------------------------------------
    def _settings_key(self):
        return "terms/" + self.data["deck"]

    def _keep(self):
        names = [inst["name"] for inst in self.data["instances"]]
        rows = [[names[i], net, t["kind"], t["value"], t.get("to", "0")]
                for (i, net), t in sorted(self.terms.items())]
        self.settings.setValue(self._settings_key(), json.dumps(rows))
        self.settings.sync()

    def _load(self):
        raw = self.settings.value(self._settings_key(), "")
        try:
            rows = json.loads(raw) if raw else []
        except (TypeError, ValueError):
            rows = []
        index = dict((inst["name"], i)
                     for i, inst in enumerate(self.data["instances"]))
        for name, net, kind, value, to in rows:
            key = (index.get(name), net)
            if key in self.items and kind in ("C", "R"):
                self.terms[key] = {"kind": kind, "value": value, "to": to}

    # ---- saving -----------------------------------------------------------
    def default_path(self):
        deck = self.data["deck"]
        stem = os.path.splitext(os.path.basename(deck))[0] or "deck"
        return os.path.join(os.path.dirname(deck), stem + ".term.inc")

    def write(self, path):
        text, count = self.inc_text()
        with open(path, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        self.out_path = path
        self.saved_once = True
        self.statusBar().showMessage("wrote %s (%d termination(s))"
                                     % (path, count), 5000)
        return path

    def save(self):
        if not self.terms:
            self.statusBar().showMessage("nothing terminated yet", 3000)
            return None
        if not self.out_path:
            return self.save_as()
        if os.path.exists(self.out_path) and not self.saved_once:
            yes = _enum(QtWidgets.QMessageBox, "StandardButton.Yes")
            no = _enum(QtWidgets.QMessageBox, "StandardButton.No")
            if QtWidgets.QMessageBox.question(
                    self, "replace?", "%s already exists. Replace it?"
                    % self.out_path, yes | no) != yes:
                return None
        return self.write(self.out_path)

    def save_as(self):
        if not self.terms:
            self.statusBar().showMessage("nothing terminated yet", 3000)
            return None
        path, _filter = QtWidgets.QFileDialog.getSaveFileName(
            self, "save terminations", self.out_path or self.default_path(),
            "SPICE include (*.inc);;all files (*)")
        if not path:
            return None
        return self.write(path)

    def copy(self):
        text, count = self.inc_text()
        QtWidgets.QApplication.clipboard().setText(text)
        self.statusBar().showMessage("copied %d termination(s)" % count, 3000)


def run(data, out_path=None):
    """Open the window and return when it is closed."""
    app = QtWidgets.QApplication.instance() or \
        QtWidgets.QApplication(sys.argv[:1])
    win = TermWindow(data, out_path=out_path)
    win.show()
    return exec_(app)
