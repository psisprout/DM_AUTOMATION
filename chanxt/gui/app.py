"""The chanxt window.

1 Ports: signal or termination -> 2 Signal IN/OUT -> 3 Termination
-> 4 Select (facets / matrix / breakdown) -> 5 Output (HTML / CSV)

Tabs 1-3 work the same way: pick ports (search, Ctrl/Shift-click), press a
button.  Port names are split into net + side automatically so the IN and
OUT ports of one net pair up; *Port mapping* (a dialog) is only needed when
the names do not say so.  Every edit writes straight into ``self.project``;
the analysis is rebuilt when it is next needed.
"""

from __future__ import annotations

import copy
import math
import os
import re
import sys
import traceback
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

from .. import correlate, export
from ..analysis import ALL_KINDS, KIND_LABELS, Analysis, Key
from ..project import (
    DIR_IN,
    DIR_LABELS,
    DIR_OUT,
    LOAD_TYPES,
    NAME_RULE_HELP,
    NAME_RULES,
    ROLE_LABELS,
    ROLE_SIGNAL,
    ROLE_TERM,
    TERM_FIELDS,
    TERM_LABELS,
    Project,
    Scenario,
    TermRule,
    auto_regex,
    default_scenario,
    positional_locations,
    positional_nets,
    refresh_auto_scenarios,
)
from ..select import (
    A_MODE_LABELS,
    A_MODES,
    FilterSpec,
    breakdown,
    default_spec,
    matrix,
    matrix_sources,
    preview,
    run_filter,
)
from ..touchstone import TouchstoneError, read_touchstone
from ..units import fmt_si, name_matcher, parse_freq_list, parse_si
from ..touchstone import write_touchstone
from ..workflow import add_model, load_networks, map_ports, rename_model, users_of
from .qtcompat import QtCore, QtGui, QtWidgets, Signal
from .widgets import (
    BAD,
    CheckList,
    combo,
    combo_value,
    heat_colour,
    set_combo,
    small_button,
)

PREVIEW_LIMIT = 3000
EXTRACT_LIMIT = 5000
NAME_RULE_CHOICES = [
    ("auto", "Auto-detect"),
    ("NET_LOC", "NET_LOC  - " + NAME_RULE_HELP["NET_LOC"]),
    ("LOC_NET", "LOC_NET  - " + NAME_RULE_HELP["LOC_NET"]),
    ("NET", "NET  - " + NAME_RULE_HELP["NET"]),
    ("custom", "Custom regex (?P<net>...) (?P<loc>...)"),
]
TINT = {
    ROLE_SIGNAL: QtGui.QColor("#e7f0fb"),
    ROLE_TERM: QtGui.QColor("#f3ece0"),
    DIR_IN: QtGui.QColor("#dcefdc"),
    DIR_OUT: QtGui.QColor("#e3e6fa"),
}
HINT_STYLE = "color:#5d6677"


class NumItem(QtWidgets.QTableWidgetItem):
    """Sorts by the number in UserRole; NaN sorts last."""

    def __init__(self, value: float, text: Optional[str] = None) -> None:
        super().__init__(text if text is not None else ("" if math.isnan(value) else f"{value:.2f}"))
        self.setData(QtCore.Qt.UserRole, value)
        self.setTextAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)

    def __lt__(self, other) -> bool:
        a = self.data(QtCore.Qt.UserRole)
        b = other.data(QtCore.Qt.UserRole)
        try:
            a, b = float(a), float(b)
        except (TypeError, ValueError):
            return super().__lt__(other)
        if math.isnan(a):
            return False
        if math.isnan(b):
            return True
        return a < b


def _exec(obj) -> int:
    """``exec_`` on PyQt5 / PySide2, ``exec`` on Qt 6 bindings."""
    run = getattr(obj, "exec_", None) or getattr(obj, "exec")
    return run()


def _f2(v: float) -> str:
    return f"{v:+.2f}" if isinstance(v, (int, float)) and math.isfinite(v) else "–"


def ro_item(text: str) -> QtWidgets.QTableWidgetItem:
    it = QtWidgets.QTableWidgetItem(text)
    it.setFlags(it.flags() & ~QtCore.Qt.ItemIsEditable)
    return it


def hint(text: str) -> QtWidgets.QLabel:
    lab = QtWidgets.QLabel(text)
    lab.setStyleSheet(HINT_STYLE)
    lab.setWordWrap(True)
    return lab


def find_matcher(text: str):
    """The Find box: a plain word matches as a substring, globs and re: as usual."""
    text = (text or "").strip()
    if text and not text.lower().startswith("re:") and not any(c in text for c in "*?[,"):
        low = text.lower()
        return lambda name: low in name.lower()
    return name_matcher(text)


class PortPicker(QtWidgets.QWidget):
    """A port table you pick from: search selects, Ctrl/Shift-click adds.

    Rows are keyed by port name; columns are Port, Net, Side and any extras.
    """

    selection_changed = Signal()

    def __init__(self, extra: Sequence[str] = (), parent=None,
                 heads: Sequence[str] = ("Port", "Net", "Side"), noun: str = "port") -> None:
        super().__init__(parent)
        self.noun = noun
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Search"))
        self.edit = QtWidgets.QLineEdit()
        self.edit.setPlaceholderText("u1     DQ*_SoC     re:^U1_DQ")
        self.edit.setToolTip("Part of a port name (u1), a glob (DQ*_SoC) or re:regex.\n"
                             "Enter selects every match.")
        self.edit.setMinimumWidth(220)
        row.addWidget(self.edit)
        self.btn_select = small_button("Select matches", "Select every port matching the search")
        self.btn_add = small_button("Add matches", "Add the matches to the current selection")
        self.btn_all = small_button("Select all")
        self.btn_clear = small_button("Clear")
        for b in (self.btn_select, self.btn_add, self.btn_all, self.btn_clear):
            row.addWidget(b)
        self.check_only = QtWidgets.QCheckBox("Show matches only")
        row.addWidget(self.check_only)
        row.addStretch(1)
        lay.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 3 + len(extra))
        self.table.setHorizontalHeaderLabels(list(heads) + list(extra))
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        for c, w in enumerate((220, 140, 90)):
            self.table.setColumnWidth(c, w)
        # the side is read from the name and only labels crosstalk NEXT / FEXT
        self.table.setColumnHidden(2, True)
        lay.addWidget(self.table, 1)
        self.lbl = QtWidgets.QLabel("")
        self.lbl.setStyleSheet(HINT_STYLE)
        lay.addWidget(self.lbl)
        self.rows: List[str] = []
        self.btn_select.clicked.connect(lambda: self.select_matches(add=False))
        self.btn_add.clicked.connect(lambda: self.select_matches(add=True))
        self.edit.returnPressed.connect(lambda: self.select_matches(add=False))
        self.btn_all.clicked.connect(self.select_all)
        self.btn_clear.clicked.connect(self.table.clearSelection)
        self.check_only.toggled.connect(self._apply_filter)
        self.edit.textChanged.connect(self._apply_filter)
        self.table.itemSelectionChanged.connect(self._on_selection)

    # -- content --------------------------------------------------------

    def set_rows(self, rows) -> None:
        """``rows``: (port, net, side, [extra texts], [extra tints or None])."""
        keep = set(self.selected())
        t = self.table
        t.blockSignals(True)
        t.clearContents()
        t.setRowCount(len(rows))
        self.rows = []
        for r, (port, net, side, extras, tints) in enumerate(rows):
            self.rows.append(port)
            for c, text in enumerate([port, net, side] + list(extras)):
                t.setItem(r, c, ro_item(text))
            for c, tint in enumerate(tints, 3):
                if tint is not None:
                    t.item(r, c).setBackground(tint)
        t.blockSignals(False)
        self._select_ports(keep)
        self._apply_filter()

    def set_cell(self, port: str, col: int, text: str, tint=None) -> None:
        r = self.rows.index(port)
        it = ro_item(text)
        if tint is not None:
            it.setBackground(tint)
        self.table.setItem(r, col, it)

    # -- selection ------------------------------------------------------

    def selected(self) -> List[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self.rows[r] for r in rows if r < len(self.rows) and not self.table.isRowHidden(r)]

    def _select_ports(self, ports) -> None:
        t = self.table
        t.blockSignals(True)
        t.clearSelection()
        mode = t.selectionMode()
        t.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
        for r, port in enumerate(self.rows):
            if port in ports:
                t.selectRow(r)
        t.setSelectionMode(mode)
        t.blockSignals(False)
        self._on_selection()

    def matches(self) -> List[str]:
        match = find_matcher(self.edit.text())
        return [p for p in self.rows if match(p)]

    def select_matches(self, add: bool = False) -> None:
        found = set(self.matches()) if self.edit.text().strip() else set()
        if add:
            found |= set(self.selected())
        self._select_ports(found)

    def select_all(self) -> None:
        self._select_ports([p for r, p in enumerate(self.rows) if not self.table.isRowHidden(r)])

    def _apply_filter(self, *_args) -> None:
        only = self.check_only.isChecked() and self.edit.text().strip()
        match = find_matcher(self.edit.text())
        for r, port in enumerate(self.rows):
            self.table.setRowHidden(r, bool(only) and not match(port))
        self._on_selection()

    def _on_selection(self) -> None:
        n = len(self.selected())
        hits = len(self.matches()) if self.edit.text().strip() else 0
        text = f"{n} of {len(self.rows)} {self.noun}(s) selected"
        if hits:
            text += f"   ·   {hits} match the search"
        self.lbl.setText(text)
        self.selection_changed.emit()


class LoadEditor(QtWidgets.QWidget):
    """Type + R / L / C for one termination."""

    changed = Signal()

    def __init__(self, parent=None, with_label: bool = True) -> None:
        super().__init__(parent)
        lay = QtWidgets.QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        self.combo = combo([TERM_LABELS[t] for t in LOAD_TYPES], "short", data=list(LOAD_TYPES))
        lay.addWidget(self.combo)
        self.edits = {}
        for k, unit in (("r", "Ω"), ("l", "H"), ("c", "F")):
            if with_label:
                lay.addWidget(QtWidgets.QLabel(k.upper()))
            e = QtWidgets.QLineEdit()
            e.setMaximumWidth(70)
            e.setPlaceholderText(unit)
            lay.addWidget(e)
            self.edits[k] = e
            e.textChanged.connect(self._changed)
        self.combo.currentIndexChanged.connect(self._changed)
        self._changed()

    def _changed(self, *_args) -> None:
        need = TERM_FIELDS[combo_value(self.combo)]
        for k, e in self.edits.items():
            e.setEnabled(k in need)
        self.changed.emit()

    def set_rule(self, t: TermRule) -> None:
        set_combo(self.combo, t.type)
        for k, e in self.edits.items():
            v = getattr(t, k)
            e.setText(fmt_si(v) if v else "")

    def rule(self) -> Optional[TermRule]:
        """The load, or None (and the bad boxes marked) when a value is missing."""
        t = TermRule(scope="net", type=combo_value(self.combo))
        ok = True
        for k, e in self.edits.items():
            need = k in TERM_FIELDS[t.type]
            good = True
            if need:
                try:
                    v = parse_si(e.text())
                    good = v > 0
                    setattr(t, k, v)
                except ValueError:
                    good = False
            e.setStyleSheet("" if good else "background:#fbe0de")
            ok = ok and good
        return t if ok else None




class MainWindow(QtWidgets.QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("chanxt - channel IL / RL / crosstalk")
        self.resize(1400, 900)
        self.project = Project()
        self.networks: Dict[str, object] = {}
        self.analysis: Optional[Analysis] = None
        self.stale = True
        self.spec: Optional[FilterSpec] = None
        self.selected: List[Key] = []
        self._universe: Dict[str, set] = {}
        self._loading = False
        self._matrix = None
        self._bd_rows = []
        #: tabs 1-3 edit the settings every model shares ("") or one model's own
        self.scope = ""
        self.scope_combos: List[QtWidgets.QComboBox] = []

        self.tabs = QtWidgets.QTabWidget()
        self.setCentralWidget(self.tabs)
        self.tabs.addTab(self._build_nets_tab(), "1 · Ports: signal / termination")
        self.tabs.addTab(self._build_dir_tab(), "2 · Signal IN/OUT")
        self.tabs.addTab(self._build_term_tab(), "3 · Termination")
        self.tabs.addTab(self._build_select_tab(), "4 · Select")
        self.tabs.addTab(self._build_output_tab(), "5 · Output")
        self.tdr_panel = TdrPanel(self)
        self.tabs.addTab(self.tdr_panel, "6 · TDR")
        self.sbr_panel = SbrPanel(self)
        self.tabs.addTab(self.sbr_panel, "7 · SBR")
        self.tabs.currentChanged.connect(self._on_tab)
        self._build_menu()
        self._sel_timer = QtCore.QTimer(self)
        self._sel_timer.setSingleShot(True)
        self._sel_timer.setInterval(250)
        self._sel_timer.timeout.connect(self.apply_filter)
        self.refresh_all()

    # ==================================================================
    # small helpers
    # ==================================================================

    def _status(self, text: str) -> None:
        self.statusBar().showMessage(text, 15000)

    def _warn(self, title: str, text: str) -> None:
        QtWidgets.QMessageBox.warning(self, title, text)

    def _busy(self, on: bool) -> None:
        if on:
            QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
            QtWidgets.QApplication.processEvents()
        else:
            QtWidgets.QApplication.restoreOverrideCursor()

    def mark_stale(self) -> None:
        if self._loading:
            return
        self.stale = True
        self.lbl_compute.setText("Settings changed - Compute to update (done automatically on tab 4/5).")

    def _ask_text(self, title: str, label: str, text: str = "") -> Optional[str]:
        value, ok = QtWidgets.QInputDialog.getText(self, title, label, text=text)
        value = value.strip()
        return value if ok and value else None

    def _scope_row(self) -> QtWidgets.QHBoxLayout:
        """"Apply to: All models / <model>" - the same choice on tabs 1-3."""
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("<b>Apply to</b>"))
        cb = QtWidgets.QComboBox()
        cb.setMinimumWidth(200)
        cb.setToolTip("All models: the setting every model shares (by port name).\n"
                      "A model: that model only - it overrides the shared setting for it.")
        row.addWidget(cb)
        lab = hint("")
        row.addWidget(lab, 1)
        cb._hint = lab
        cb.currentIndexChanged.connect(lambda _i, c=cb: self._on_scope(c))
        self.scope_combos.append(cb)
        return row

    def _fill_scope_combos(self) -> None:
        models = [m for m in self.project.models if m.alias in self.networks or m.analyse]
        if self.scope not in [m.alias for m in models]:
            self.scope = ""
        for cb in self.scope_combos:
            cb.blockSignals(True)
            cb.clear()
            cb.addItem("All models (shared)", "")
            for m in models:
                note = "  (part, not analysed)" if not m.analyse else ""
                cb.addItem(f"{m.alias} only{note}", m.alias)
            cb.setCurrentIndex(cb.findData(self.scope))
            cb.blockSignals(False)
            cb._hint.setText(
                "Settings here apply to every model with these port names; a model's own setting "
                "(Apply to: that model) wins for it." if not self.scope else
                f"Only {self.scope}'s ports are listed, and what you set applies to {self.scope} "
                "only. 'Use the shared setting' undoes it.")

    def _on_scope(self, cb) -> None:
        self.scope = cb.currentData() or ""
        self._fill_scope_combos()
        self._fill_nets_tab()
        self._fill_dir_tab()
        self._fill_term_tab()

    def _set_for(self, own: bool, port: str) -> str:
        """The "Set for" column."""
        if self.scope:
            return "this model" if own else "shared"
        others = self.project.models_with_own(port)
        return "shared" + (f"  (own: {', '.join(others)})" if others else "")

    def _source(self, src: str, port: str, default: str = "shared") -> str:
        """The "Set for" column from where a setting comes: this model, a part
        it was built from ("from pkg"), the shared setting or the default."""
        if not self.scope:
            others = self.project.models_with_own(port)
            base = "shared" if src == "shared" else default
            return base + (f"  (own: {', '.join(others)})" if others else "")
        if src == self.scope:
            return "this model"
        if src in ("shared", "default"):
            return "shared" if src == "shared" else default
        return f"from {src}"

    def _roles_changed(self) -> None:
        """Ports moved between signal and termination: sides and auto scenarios follow."""
        self.project.sync_locations()
        refresh_auto_scenarios(self.project)
        self.mark_stale()

    # ==================================================================
    # menu
    # ==================================================================

    def _build_menu(self) -> None:
        m = self.menuBar().addMenu("&File")
        for text, slot, key in (
            ("&New project", self.on_new, "Ctrl+N"),
            ("&Open project...", self.on_open, "Ctrl+O"),
            ("&Save project", self.on_save, "Ctrl+S"),
            ("Save project &as...", self.on_save_as, None),
        ):
            act = m.addAction(text)
            act.triggered.connect(slot)
            if key:
                act.setShortcut(QtGui.QKeySequence(key))
        m.addSeparator()
        m.addAction("&Quit").triggered.connect(self.close)
        t = self.menuBar().addMenu("&Tools")
        t.addAction("&Port mapping (net / side of each port)...").triggered.connect(self.on_port_mapping)
        t.addAction("&Compute").triggered.connect(self.compute)

    def on_new(self) -> None:
        self.project = Project()
        self.networks = {}
        self.analysis, self.spec, self.selected = None, None, []
        self._universe = {}
        self.stale = True
        self.refresh_all()

    def on_open(self) -> None:
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open project", os.getcwd(),
                                                        "chanxt project (*.json);;All files (*)")
        if path:
            self.open_project(path)

    def open_project(self, path: str) -> None:
        try:
            proj = Project.load(path)
        except (OSError, ValueError) as exc:
            self._warn("Cannot open project", str(exc))
            return
        problems: List[str] = []
        self._busy(True)
        try:
            nets = load_networks(proj, log=lambda *_: None, problems=problems)
        finally:
            self._busy(False)
        self.project, self.networks = proj, nets
        self.analysis, self.selected = None, []
        last = proj.presets.get("_last")
        self.spec = FilterSpec.from_dict(last) if last else None
        self._universe = {}
        self.stale = True
        self.refresh_all()
        self._restore_output_options()
        self.setWindowTitle(f"chanxt - {os.path.basename(path)}")
        if problems:
            self._warn("Some models need attention", "\n".join(problems))
        self._status(f"opened {path}")

    def on_save(self) -> None:
        if not self.project.path:
            self.on_save_as()
            return
        self._save(self.project.path)

    def on_save_as(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save project", self.project.path or os.path.join(os.getcwd(), "chanxt_project.json"),
            "chanxt project (*.json)")
        if path:
            if not path.lower().endswith(".json"):
                path += ".json"
            self._save(path)

    def _save(self, path: str) -> None:
        if self.spec is not None:
            self.project.presets["_last"] = self.spec.to_dict()
        self._store_output_options()
        try:
            self.project.save(path)
        except OSError as exc:
            self._warn("Cannot save", str(exc))
            return
        self.setWindowTitle(f"chanxt - {os.path.basename(path)}")
        self._status(f"saved {path}")

    def on_port_mapping(self) -> None:
        if not self.project.models:
            self._warn("Port mapping", "Add a model first.")
            return
        dlg = PortMapDialog(self, max(self.list_models.currentRow(), 0))
        _exec(dlg)
        self._roles_changed()
        self.refresh_all()

    # ==================================================================
    # tab 1: ports - signal or termination
    # ==================================================================

    def _build_nets_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(w)

        left = QtWidgets.QVBoxLayout()
        left.addWidget(QtWidgets.QLabel("<b>Models</b> (Touchstone files)"))
        self.list_models = QtWidgets.QListWidget()
        left.addWidget(self.list_models, 1)
        row = QtWidgets.QHBoxLayout()
        self.btn_add_model = QtWidgets.QPushButton("Add .sNp...")
        self.btn_del_model = QtWidgets.QPushButton("Remove")
        row.addWidget(self.btn_add_model)
        row.addWidget(self.btn_del_model)
        left.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Alias"))
        self.edit_alias = QtWidgets.QLineEdit()
        self.edit_alias.setToolTip("Short name used in legends and tables, e.g. revA")
        row.addWidget(self.edit_alias)
        self.btn_alias = small_button("Rename")
        row.addWidget(self.btn_alias)
        left.addLayout(row)
        self.check_analyse = QtWidgets.QCheckBox("Analyse this model")
        self.check_analyse.setToolTip("Off: the model stays loaded (e.g. as a part of a "
                                      "connected model) but is left out of tabs 1-5")
        left.addWidget(self.check_analyse)
        self.lbl_model_info = hint("")
        left.addWidget(self.lbl_model_info)
        row = QtWidgets.QHBoxLayout()
        self.btn_connect = QtWidgets.QPushButton("Connect models...")
        self.btn_connect.setToolTip("Join package + board (or more) port to port into one model")
        self.btn_edit_conn = QtWidgets.QPushButton("Edit connections...")
        row.addWidget(self.btn_connect)
        row.addWidget(self.btn_edit_conn)
        left.addLayout(row)
        self.btn_save_snp = QtWidgets.QPushButton("Save connected model as .sNp...")
        left.addWidget(self.btn_save_snp)
        self.btn_save_term = QtWidgets.QPushButton("Save with terminations applied (.sNp)...")
        self.btn_save_term.setToolTip("Termination ports get their loads (tab 3) and are removed; "
                                      "the signal ports are written to a new Touchstone file")
        left.addWidget(self.btn_save_term)
        self.btn_diagram = QtWidgets.QPushButton("Diagram...")
        self.btn_diagram.setToolTip("Draw the selected model: its parts, connections and what "
                                    "every port of it gets in a scenario")
        left.addWidget(self.btn_diagram)
        self.btn_portmap = QtWidgets.QPushButton("Port mapping...")
        self.btn_portmap.setToolTip("Net and side of each port - only needed when the port "
                                    "names do not say so")
        left.addWidget(self.btn_portmap)
        left.addWidget(hint("Net comes from the port name (DQ0_SoC -> DQ0) and pairs each IN "
                            "port with its OUT ports. A side token (SoC, DRAM) in the name, if "
                            "there is one, only labels crosstalk NEXT or FEXT."))
        lw = QtWidgets.QWidget()
        lw.setLayout(left)
        lw.setMaximumWidth(320)
        lay.addWidget(lw)

        right = QtWidgets.QVBoxLayout()
        right.addLayout(self._scope_row())
        right.addWidget(QtWidgets.QLabel(
            "<b>Pick ports, then press Signal or Termination.</b>  Signal ports are analysed "
            "(IN/OUT on tab 2); termination ports get a load (tab 3)."))
        self.pick_role = PortPicker(["Role", "Set for"])
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Selected ports ->"))
        self.btn_role_sig = QtWidgets.QPushButton("Signal")
        self.btn_role_term = QtWidgets.QPushButton("Termination")
        self.btn_role_shared = small_button("Use the shared setting",
                                            "Forget this model's own role for the selected ports")
        row.addWidget(self.btn_role_sig)
        row.addWidget(self.btn_role_term)
        row.addWidget(self.btn_role_shared)
        row.addStretch(1)
        right.addLayout(row)
        right.addWidget(self.pick_role, 1)
        self.lbl_nets = hint("")
        right.addWidget(self.lbl_nets)
        lay.addLayout(right, 1)

        self.btn_add_model.clicked.connect(self.on_add_models)
        self.btn_del_model.clicked.connect(self.on_remove_model)
        self.btn_alias.clicked.connect(self.on_rename_model)
        self.list_models.currentRowChanged.connect(self._show_model_info)
        self.btn_portmap.clicked.connect(self.on_port_mapping)
        self.btn_connect.clicked.connect(lambda: self.on_connect(None))
        self.btn_edit_conn.clicked.connect(lambda: self.on_connect(self._current_model()))
        self.btn_save_snp.clicked.connect(self.on_save_snp)
        self.btn_diagram.clicked.connect(self.on_diagram)
        self.btn_save_term.clicked.connect(lambda: self.on_save_terminated())
        self.check_analyse.toggled.connect(self._on_analyse_toggled)
        self.btn_role_sig.clicked.connect(lambda: self._set_roles(ROLE_SIGNAL))
        self.btn_role_term.clicked.connect(lambda: self._set_roles(ROLE_TERM))
        self.btn_role_shared.clicked.connect(lambda: self._set_roles(""))
        return w

    def _current_model(self):
        r = self.list_models.currentRow()
        return self.project.models[r] if 0 <= r < len(self.project.models) else None

    def on_add_models(self) -> None:
        paths, _ = QtWidgets.QFileDialog.getOpenFileNames(
            self, "Add Touchstone models", os.getcwd(), "Touchstone (*.s*p);;All files (*)")
        self.add_model_files(paths)

    def add_model_files(self, paths: List[str]) -> None:
        errors = []
        self._busy(True)
        try:
            for p in paths:
                try:
                    net = read_touchstone(p)
                except (OSError, TouchstoneError) as exc:
                    errors.append(f"{os.path.basename(p)}: {exc}")
                    continue
                spec = add_model(self.project, net)
                self.networks[spec.alias] = net
        finally:
            self._busy(False)
        if errors:
            self._warn("Some files could not be read", "\n".join(errors))
        if not self.project.scenarios and len(self.project.locations) >= 2:
            self.project.scenarios.append(default_scenario(self.project))
        self.mark_stale()
        self.refresh_all()
        self.list_models.setCurrentRow(len(self.project.models) - 1)

    def on_remove_model(self) -> None:
        spec = self._current_model()
        if spec is None:
            return
        users = users_of(self.project, spec.alias)
        if users:
            self._warn("Remove", f"{spec.alias} is a part of {', '.join(users)}; remove "
                       "that first (or turn 'Analyse this model' off).")
            return
        self.project.models.remove(spec)
        self.project.drop_model_settings(spec.alias)
        self.networks.pop(spec.alias, None)
        self._roles_changed()
        self.refresh_all()

    def on_rename_model(self) -> None:
        spec = self._current_model()
        new = self.edit_alias.text().strip()
        if spec is None or not new or new == spec.alias:
            return
        if any(m.alias == new for m in self.project.models):
            self._warn("Rename", f"{new} is already used")
            return
        if self.spec is not None:
            self.spec.models = [new if m == spec.alias else m for m in self.spec.models]
        rename_model(self.project, self.networks, spec, new)
        self.mark_stale()
        self.refresh_all()

    def _on_analyse_toggled(self, on: bool) -> None:
        spec = self._current_model()
        if spec is None:
            return
        spec.analyse = bool(on)
        self._roles_changed()
        self.refresh_all()

    def on_connect(self, spec=None) -> None:
        if spec is not None and not spec.combined:
            spec = None
        if spec is None and sum(m.alias in self.networks for m in self.project.models) < 2:
            self._warn("Connect models", "Add at least two models (e.g. package and board) first.")
            return
        dlg = ConnectDialog(self, spec)
        if _exec(dlg) != QtWidgets.QDialog.Accepted or dlg.result_spec is None:
            return
        if not self.project.scenarios and len(self.project.locations) >= 2:
            self.project.scenarios.append(default_scenario(self.project))
        self._roles_changed()
        self.refresh_all()
        self.list_models.setCurrentRow(self.project.models.index(dlg.result_spec))
        lines = dlg.report.lines()
        net = self.networks[dlg.result_spec.alias]
        msg = (f"{dlg.result_spec.alias}: {len(dlg.result_spec.links)} connection(s), "
               f"{net.nports} port(s) left")
        self._status(msg)
        if lines:
            QtWidgets.QMessageBox.information(self, "Connected", msg + "\n\n" + "\n".join(lines))

    def on_save_terminated(self, alias: Optional[str] = None, path: Optional[str] = None,
                           ask_add: bool = True) -> Optional[str]:
        """Write ``alias`` with its termination ports loaded and removed."""
        from ..workflow import check_matrix, check_terminated, terminated

        spec = self._current_model() if alias is None else next(
            (m for m in self.project.models if m.alias == alias), None)
        net = self.networks.get(spec.alias) if spec else None
        if net is None:
            self._warn("Save with terminations", "Select a loaded model first.")
            return None
        try:
            out, info = terminated(self.project, spec.alias, net)
        except (ValueError, np.linalg.LinAlgError) as exc:
            self._warn("Save with terminations", str(exc))
            return None
        if not path:
            base = os.path.splitext(spec.path)[0] if spec.path else os.path.join(os.getcwd(), spec.alias)
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, f"Save {spec.alias} with terminations applied",
                f"{base}_term.s{out.nports}p", "Touchstone (*.s*p)")
        if not path:
            return None
        try:
            write_touchstone(out, path)
        except OSError as exc:
            self._warn("Cannot save", str(exc))
            return None
        n_load = len(info["loads"])
        msg = (f"{spec.alias}: {net.nports} -> {out.nports} ports, {n_load} termination port(s) "
               f"loaded and removed; saved {path} ({out.data_format}, {out.freq_unit} - as the original)")
        # read the file back and analyse both: every curve should agree
        self._busy(True)
        try:
            back = read_touchstone(path)
            chk = check_terminated(self.project, spec.alias, net, back)
            mat = check_matrix(self.project, spec.alias, net, back)
            check = ("Check 1 - every analysis curve (the original analysed with its terminations "
                     "vs this file): " + chk.text() +
                     "\nCheck 2 - every matrix element, magnitude and phase (the original "
                     "terminated one port at a time vs this file): " + mat.text())
            ok = chk.max_db < 0.01 and not chk.missing and mat.ok
        except Exception as exc:  # the save itself worked; say why the check did not
            check, ok = f"Check could not run: {exc}", False
        finally:
            self._busy(False)
        self.last_term_check = check
        msg += "\n\n" + check
        self._status(msg.replace("\n\n", "   ·   ").replace("\n", "   ·   "))
        if not ok:
            self._warn("Save with terminations", msg)
        if ask_add and QtWidgets.QMessageBox.question(
                self, "Saved", msg + "\n\nAdd it to the project as a model?") == QtWidgets.QMessageBox.Yes:
            self.add_model_files([path])
        return path

    def on_diagram(self) -> None:
        spec = self._current_model()
        if spec is None or spec.alias not in self.networks:
            self._warn("Diagram", "Select a loaded model first.")
            return
        _exec(DiagramDialog(self, spec.alias))

    def on_save_snp(self) -> None:
        spec = self._current_model()
        net = self.networks.get(spec.alias) if spec else None
        if net is None:
            return
        start = spec.path or os.path.join(os.getcwd(), f"{spec.alias}.s{net.nports}p")
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save connected model", start,
                                                        "Touchstone (*.s*p)")
        if not path:
            return
        try:
            write_touchstone(net, path)
        except OSError as exc:
            self._warn("Cannot save", str(exc))
            return
        spec.path = os.path.abspath(path)
        net.path = spec.path
        self._show_model_info()
        self._status(f"saved {path} ({net.data_format}, {net.freq_unit} - as {spec.parts[0]})")

    def _fill_model_list(self) -> None:
        cur = self.list_models.currentRow()
        self.list_models.blockSignals(True)
        self.list_models.clear()
        for m in self.project.models:
            ok = m.alias in self.networks
            if m.combined:
                text = f"{m.alias}  (= {' + '.join(m.parts)})"
            else:
                text = f"{m.alias}  ({os.path.basename(m.path)})"
            if not ok:
                text += "  [missing]"
            if not m.analyse:
                text += "  [not analysed]"
            it = QtWidgets.QListWidgetItem(text)
            if not m.analyse:
                it.setForeground(QtGui.QColor("#8a8f99"))
            self.list_models.addItem(it)
        self.list_models.blockSignals(False)
        if self.project.models:
            self.list_models.setCurrentRow(min(max(cur, 0), len(self.project.models) - 1))
        self._show_model_info()

    def _show_model_info(self, *_args) -> None:
        spec = self._current_model()
        self.check_analyse.blockSignals(True)
        self.check_analyse.setChecked(bool(spec and spec.analyse))
        self.check_analyse.setEnabled(spec is not None)
        self.check_analyse.blockSignals(False)
        self.btn_edit_conn.setEnabled(bool(spec and spec.combined))
        self.btn_save_snp.setEnabled(bool(spec and spec.combined and spec.alias in self.networks))
        if spec is None:
            self.lbl_model_info.setText("Add one or more .sNp files.")
            self.edit_alias.setText("")
            return
        net = self.networks.get(spec.alias)
        self.edit_alias.setText(spec.alias)
        if spec.combined:
            head = f"connected: {' + '.join(spec.parts)}, {len(spec.links)} connection(s)"
            if spec.path:
                head += f"\nsaved as {spec.path}"
        else:
            head = spec.path
        self.lbl_model_info.setText(head + "\n" + (net.describe() if net else "not loaded"))

    def _port_rows(self, ports: List[str], extras_of):
        rows = []
        for port in ports:
            net, side = self.project.port_info(port, self.scope)
            texts, tints = extras_of(port)
            rows.append((port, net, side, texts, tints))
        return rows

    def _fill_nets_tab(self) -> None:
        proj = self.project
        sc = self.scope
        ports = proj.port_names(sc)
        self.btn_role_shared.setVisible(bool(sc))

        def extras(port):
            role = proj.role_of_port(port, sc)
            src = proj.role_source(port, sc)
            mark = TINT[DIR_IN] if sc and src not in ("shared", "default") else None
            return [ROLE_LABELS[role], self._source(src, port)], [TINT[role], mark]

        self.pick_role.set_rows(self._port_rows(ports, extras))
        n_sig = sum(proj.role_of_port(p, sc) == ROLE_SIGNAL for p in ports)
        no_net = [p for p in ports if proj.role_of_port(p, sc) == ROLE_SIGNAL
                  and not proj.port_info(p, sc)[0]]
        text = f"{len(ports)} ports: {n_sig} signal, {len(ports) - n_sig} termination."
        if no_net:
            text += (f"   ⚠ {len(no_net)} signal port(s) have no net ({', '.join(no_net[:4])}"
                     f"{' ...' if len(no_net) > 4 else ''}) - see Port mapping")
        self.lbl_nets.setText(text)

    def _set_roles(self, role: str) -> None:
        ports = self.pick_role.selected()
        if not ports:
            self._status("select some ports first (search + Enter, or Ctrl/Shift-click)")
            return
        for p in ports:
            if role:
                self.project.set_port_role(p, role, self.scope)
            elif self.scope:
                self.project.clear_port_role(p, self.scope)
        self._roles_changed()
        self._fill_nets_tab()
        self._fill_dir_tab()
        self._fill_term_tab()
        where = f" in {self.scope}" if self.scope else " (all models)"
        self._status(f"{len(ports)} port(s) -> {ROLE_LABELS[role] if role else 'shared setting'}{where}")

    # ==================================================================
    # tab 2: signal ports - IN / OUT per scenario
    # ==================================================================

    def _build_dir_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        outer = QtWidgets.QVBoxLayout(w)
        lay = QtWidgets.QHBoxLayout()
        outer.addLayout(lay, 1)

        mid = QtWidgets.QVBoxLayout()
        mid.addLayout(self._scope_row())
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("<b>Scenario</b>"))
        self.combo_scen = QtWidgets.QComboBox()
        self.combo_scen.setMinimumWidth(120)
        row.addWidget(self.combo_scen)
        self.btn_scen_add = small_button("Add...")
        self.btn_scen_rename = small_button("Rename...")
        self.btn_scen_copy = small_button("Copy...")
        self.btn_scen_del = small_button("Delete")
        for b in (self.btn_scen_add, self.btn_scen_rename, self.btn_scen_copy, self.btn_scen_del):
            row.addWidget(b)
        row.addStretch(1)
        mid.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.lbl_dir_target = QtWidgets.QLabel("Selected ports ->")
        row.addWidget(self.lbl_dir_target)
        self.btn_in = QtWidgets.QPushButton("IN")
        self.btn_out = QtWidgets.QPushButton("OUT")
        self.btn_none = QtWidgets.QPushButton("Neither")
        self.btn_none.setToolTip("Not driving and not received: an idle drop, or a quiet net")
        self.btn_dir_shared = small_button("Use the shared setting",
                                           "Forget this model's own IN/OUT of the selected ports "
                                           "in this scenario")
        for b in (self.btn_in, self.btn_out, self.btn_none, self.btn_dir_shared):
            row.addWidget(b)
        row.addStretch(1)
        mid.addLayout(row)
        self.pick_dir = PortPicker([])
        mid.addWidget(self.pick_dir, 1)
        self.lbl_dir_check = hint("")
        mid.addWidget(self.lbl_dir_check)

        self.box_idle = QtWidgets.QGroupBox(
            "Multi-drop: load on a signal port that is neither IN nor OUT while its net is active")
        v = QtWidgets.QHBoxLayout(self.box_idle)
        self.idle_editor = LoadEditor()
        v.addWidget(self.idle_editor)
        self.btn_idle = small_button("Set for this scenario")
        v.addWidget(self.btn_idle)
        self.lbl_idle = hint("")
        v.addWidget(self.lbl_idle, 1)
        mid.addWidget(self.box_idle)

        self.box_vtf = QtWidgets.QGroupBox(
            "VTF (voltage transfer with real terminations) for this scenario")
        g = QtWidgets.QGridLayout(self.box_vtf)
        self.check_vtf = QtWidgets.QCheckBox("Compute VTF-IL / VTF-RL / VTF-XT / VTF-PSXT")
        self.check_vtf.setToolTip(
            "Each IN port: a 1 V source behind the driver impedance (Ron);\n"
            "driver R || C = Ron from the source, C from the pad to ground.\n"
            "Each OUT port: the receiver load (ODT, optionally || C to ground).\n"
            "VTF = V(victim OUT) / Vs(victim IN); XT-VTF = V(victim OUT) / Vs(aggressor IN).")
        g.addWidget(self.check_vtf, 0, 0, 1, 1)
        self.btn_vtf_save = small_button(
            "Save setup...", "Save every scenario's VTF terminations (on / off, driver, receiver, "
                             "each net's own) to a file, to load into another project")
        self.btn_vtf_load = small_button(
            "Load setup...", "Load a saved VTF setup: it goes to the scenarios of the same name "
                             "(a file of one scenario goes to this scenario when no name matches) "
                             "and replaces their VTF terminations")
        row0 = QtWidgets.QHBoxLayout()
        row0.addStretch(1)
        row0.addWidget(self.btn_vtf_save)
        row0.addWidget(self.btn_vtf_load)
        g.addLayout(row0, 0, 1, 1, 2)
        self.vtf_body = QtWidgets.QWidget()
        g.addWidget(self.vtf_body, 1, 0, 1, 3)
        g = QtWidgets.QGridLayout(self.vtf_body)
        g.setContentsMargins(0, 0, 0, 0)
        lab_tx = QtWidgets.QLabel("Driver (IN ports)")
        lab_tx.setToolTip("R: Ron.  R || C: Ron from the source, C (pad) from the pad to ground.")
        g.addWidget(lab_tx, 1, 0)
        self.vtf_tx_editor = LoadEditor()
        g.addWidget(self.vtf_tx_editor, 1, 1)
        g.addWidget(QtWidgets.QLabel("Receiver (OUT ports)"), 2, 0)
        self.vtf_rx_editor = LoadEditor()
        g.addWidget(self.vtf_rx_editor, 2, 1)
        self.btn_vtf = small_button("Set as the scenario's default")
        g.addWidget(self.btn_vtf, 1, 2, 2, 1)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Nets of the ports selected above ->"))
        self.btn_vtf_net_tx = small_button("Set driver", "These nets get the driver above, "
                                                         "instead of the scenario's default")
        self.btn_vtf_net_rx = small_button("Set receiver", "These nets get the receiver above, "
                                                           "instead of the scenario's default")
        self.btn_vtf_net_clear = small_button("Back to the scenario's", "Forget these nets' own "
                                                                        "driver and receiver")
        for b in (self.btn_vtf_net_tx, self.btn_vtf_net_rx, self.btn_vtf_net_clear):
            row.addWidget(b)
        row.addStretch(1)
        g.addLayout(row, 3, 0, 1, 3)
        self.table_vtf_nets = QtWidgets.QTableWidget(0, 3)
        self.table_vtf_nets.setHorizontalHeaderLabels(["Net with its own", "Driver", "Receiver"])
        self.table_vtf_nets.verticalHeader().setVisible(False)
        self.table_vtf_nets.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_vtf_nets.horizontalHeader().setStretchLastSection(True)
        self.table_vtf_nets.setColumnWidth(0, 130)
        self.table_vtf_nets.setColumnWidth(1, 200)
        self.table_vtf_nets.setMaximumHeight(110)
        g.addWidget(self.table_vtf_nets, 4, 0, 1, 3)
        self.lbl_vtf = hint("")
        g.addWidget(self.lbl_vtf, 5, 0, 1, 3)
        mid.addWidget(self.box_vtf)
        lay.addLayout(mid, 3)

        right = QtWidgets.QVBoxLayout()
        box = QtWidgets.QGroupBox("Speed -> Nyquist (NRZ: Gbps / 2)")
        v = QtWidgets.QVBoxLayout(box)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Default"))
        self.spin_gbps = QtWidgets.QDoubleSpinBox()
        self.spin_gbps.setRange(0.001, 1000.0)
        self.spin_gbps.setDecimals(4)
        self.spin_gbps.setSuffix(" Gbps")
        self.spin_gbps.setMinimumWidth(130)
        row.addWidget(self.spin_gbps)
        self.lbl_nyq = QtWidgets.QLabel("")
        row.addWidget(self.lbl_nyq)
        row.addStretch(1)
        v.addLayout(row)
        v.addWidget(hint("Nets at another speed (e.g. CA): pick their ports on the left, "
                         "then set."))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Selected ->"))
        self.spin_net_gbps = QtWidgets.QDoubleSpinBox()
        self.spin_net_gbps.setRange(0.001, 1000.0)
        self.spin_net_gbps.setDecimals(4)
        self.spin_net_gbps.setValue(2.133)
        self.spin_net_gbps.setSuffix(" Gbps")
        row.addWidget(self.spin_net_gbps)
        self.btn_net_gbps = small_button("Set")
        self.btn_net_gbps_clear = small_button("Default")
        row.addWidget(self.btn_net_gbps)
        row.addWidget(self.btn_net_gbps_clear)
        v.addLayout(row)
        self.table_speed = QtWidgets.QTableWidget(0, 3)
        self.table_speed.setHorizontalHeaderLabels(["Net", "Gbps", "Nyq GHz"])
        self.table_speed.verticalHeader().setVisible(False)
        self.table_speed.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_speed.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.table_speed)
        right.addWidget(box, 1)
        rw = QtWidgets.QWidget()
        rw.setLayout(right)
        rw.setMaximumWidth(380)
        lay.addWidget(rw)

        row = QtWidgets.QHBoxLayout()
        self.btn_compute = QtWidgets.QPushButton("Compute")
        self.btn_compute.setMinimumHeight(32)
        row.addWidget(self.btn_compute)
        self.lbl_compute = QtWidgets.QLabel("")
        row.addWidget(self.lbl_compute, 1)
        outer.addLayout(row)
        self.text_log = QtWidgets.QPlainTextEdit()
        self.text_log.setReadOnly(True)
        self.text_log.setMaximumHeight(80)
        self.text_log.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.FixedFont))
        outer.addWidget(self.text_log)

        self.combo_scen.currentIndexChanged.connect(self._on_scen_changed)
        self.btn_scen_add.clicked.connect(self.on_scen_add)
        self.btn_scen_rename.clicked.connect(self.on_scen_rename)
        self.btn_scen_copy.clicked.connect(self.on_scen_copy)
        self.btn_scen_del.clicked.connect(self.on_scen_delete)
        self.btn_in.clicked.connect(lambda: self._set_dirs(DIR_IN))
        self.btn_out.clicked.connect(lambda: self._set_dirs(DIR_OUT))
        self.btn_none.clicked.connect(lambda: self._set_dirs(""))
        self.btn_dir_shared.clicked.connect(lambda: self._set_dirs(None))
        self.btn_idle.clicked.connect(self.on_set_idle)
        self.btn_vtf.clicked.connect(self.on_set_vtf)
        self.btn_vtf_save.clicked.connect(lambda: self.on_vtf_save())
        self.btn_vtf_load.clicked.connect(lambda: self.on_vtf_load())
        self.btn_vtf_net_tx.clicked.connect(lambda: self._set_vtf_nets("tx"))
        self.btn_vtf_net_rx.clicked.connect(lambda: self._set_vtf_nets("rx"))
        self.btn_vtf_net_clear.clicked.connect(lambda: self._set_vtf_nets(None))
        self.check_vtf.toggled.connect(self._on_vtf_toggled)
        self.spin_gbps.valueChanged.connect(self._on_speed)
        self.btn_net_gbps.clicked.connect(lambda: self._set_net_speed(True))
        self.btn_net_gbps_clear.clicked.connect(lambda: self._set_net_speed(False))
        self.btn_compute.clicked.connect(self.compute)
        return w

    def _scen(self) -> Optional[Scenario]:
        return self.project.scenario(self.combo_scen.currentText())

    def _fill_dir_tab(self) -> None:
        proj = self.project
        cur = self.combo_scen.currentText()
        self.combo_scen.blockSignals(True)
        self.combo_scen.clear()
        self.combo_scen.addItems([s.name for s in proj.scenarios])
        set_combo(self.combo_scen, cur)
        self.combo_scen.blockSignals(False)
        self._on_scen_changed()
        self._fill_speed()

    def _on_scen_changed(self, *_args) -> None:
        """One column per scenario; the chosen one is what the buttons edit."""
        proj = self.project
        scens = proj.scenarios
        sc = self.scope
        self.btn_dir_shared.setVisible(bool(sc))
        ports = [p for p in proj.port_names(sc) if proj.role_of_port(p, sc) == ROLE_SIGNAL]
        t = self.pick_dir.table
        t.setColumnCount(3 + len(scens))
        t.setHorizontalHeaderLabels(["Port", "Net", "Side"] + [s.name for s in scens])
        cur = self._scen()
        bold = QtGui.QFont()
        bold.setBold(True)
        for c, s in enumerate(scens, 3):
            t.setColumnWidth(c, 130 if sc else 90)
            head = t.horizontalHeaderItem(c)
            head.setFont(bold if s is cur else QtGui.QFont())

        def extras(port):
            dirs = [proj.dir_of(s, port, sc) for s in scens]
            srcs = [proj.dir_source(s, port, sc) if sc else "shared" for s in scens]
            texts = []
            for d, src in zip(dirs, srcs):
                if src == sc:
                    texts.append((DIR_LABELS[d] or "neither") + "  (this model)")
                elif sc and src not in ("shared", "default"):
                    texts.append((DIR_LABELS[d] or "neither") + f"  (from {src})")
                else:
                    texts.append(DIR_LABELS[d])
            return texts, [TINT.get(d) for d in dirs]

        self.pick_dir.set_rows(self._port_rows(ports, extras))
        enabled = cur is not None
        for b in (self.btn_in, self.btn_out, self.btn_none, self.btn_scen_rename,
                  self.btn_scen_copy, self.btn_scen_del):
            b.setEnabled(enabled)
        self.lbl_dir_target.setText(f"Selected ports -> in <b>{cur.name}</b>:" if cur else
                                    "Add a scenario first ->")
        multi = any(len(sides) > 2 for sides in proj.signal_nets(sc).values())
        self.box_idle.setVisible(multi)
        if cur is not None:
            self.idle_editor.set_rule(cur.idle if cur.idle.type in LOAD_TYPES else TermRule(type="z0"))
            self.check_vtf.blockSignals(True)
            self.check_vtf.setChecked(cur.vtf)
            self.check_vtf.blockSignals(False)
            self.vtf_tx_editor.set_rule(cur.vtf_tx)
            self.vtf_rx_editor.set_rule(cur.vtf_rx)
            self._show_vtf(cur)
            self.lbl_idle.setText(f"{cur.name}: {cur.idle.describe()}")
        self.box_vtf.setEnabled(cur is not None)
        self._check_dirs()

    def _check_dirs(self) -> None:
        s = self._scen()
        if s is None:
            self.lbl_dir_check.setText("No scenario yet: press Add..., or the LPDDR5X preset.")
            return
        no_in, two_in, no_out, ok = [], [], [], 0
        sc = self.scope
        for net, sides in self.project.signal_nets(sc).items():
            dirs = [self.project.dir_of(s, p, sc) for ports in sides.values() for p in ports]
            n_in, n_out = dirs.count(DIR_IN), dirs.count(DIR_OUT)
            if n_in == 0 and n_out:
                no_in.append(net)
            elif n_in > 1:
                two_in.append(net)
            elif n_in == 1 and n_out == 0:
                no_out.append(net)
            elif n_in == 1:
                ok += 1
        parts = [f"{s.name}: {ok} net(s) with IN and OUT"]
        for label, nets in (("OUT without IN (quiet)", no_in), ("more than one IN", two_in),
                            ("IN without OUT (aggressor only)", no_out)):
            if nets:
                parts.append(f"{label}: {', '.join(nets[:6])}{' ...' if len(nets) > 6 else ''}")
        self.lbl_dir_check.setText("   ·   ".join(parts))

    def _set_dirs(self, direction: str) -> None:
        s = self._scen()
        ports = self.pick_dir.selected()
        if s is None or not ports:
            self._status("select some ports first (search + Enter, or Ctrl/Shift-click)")
            return
        for p in ports:
            if direction is None:
                if self.scope:
                    self.project.clear_port_dir(s, p, self.scope)
            else:
                self.project.set_port_dir(s, p, direction, self.scope)
        self.mark_stale()
        self._on_scen_changed()
        what = "shared setting" if direction is None else (DIR_LABELS[direction] or "neither")
        where = f" in {self.scope}" if self.scope else " (all models)"
        self._status(f"{s.name}: {len(ports)} port(s) -> {what}{where}")

    def on_scen_add(self) -> None:
        name = self._ask_text("Add scenario", "Name (e.g. WRITE, READ, TX):")
        if not name:
            return
        if self.project.scenario(name):
            self._warn("Add scenario", f"{name} exists")
            return
        s = default_scenario(self.project, name)
        s.auto = False
        self.project.scenarios.append(s)
        self.mark_stale()
        self._fill_dir_tab()
        set_combo(self.combo_scen, name)

    def on_scen_copy(self) -> None:
        s = self._scen()
        if not s:
            return
        name = self._ask_text("Copy scenario", "New name:", s.name + "_copy")
        if not name or self.project.scenario(name):
            return
        c = copy.deepcopy(s)
        c.name, c.auto = name, False
        self.project.scenarios.append(c)
        self.mark_stale()
        self._fill_dir_tab()
        set_combo(self.combo_scen, name)

    def on_scen_rename(self) -> None:
        s = self._scen()
        if not s:
            return
        name = self._ask_text("Rename scenario", "New name:", s.name)
        if not name or name == s.name or self.project.scenario(name):
            return
        old = s.name
        s.name, s.auto = name, False
        if self.spec is not None:
            self.spec.scens = [name if x == old else x for x in self.spec.scens]
        self.mark_stale()
        self._fill_dir_tab()
        set_combo(self.combo_scen, name)

    def on_scen_delete(self) -> None:
        s = self._scen()
        if not s:
            return
        self.project.scenarios.remove(s)
        self.mark_stale()
        self._fill_dir_tab()

    def _show_vtf(self, s: Scenario) -> None:
        self.vtf_body.setVisible(s.vtf)
        self.lbl_vtf.setText(
            f"{s.name}: " + (f"VTF on - default driver {s.vtf_tx.describe()}, receiver "
                             f"{s.vtf_rx.describe()}; {len(s.vtf_nets)} net(s) with their own"
                             if s.vtf else "VTF off"))
        from ..units import natural_key

        nets = sorted(s.vtf_nets, key=natural_key)
        t = self.table_vtf_nets
        t.setRowCount(len(nets))
        for r, n in enumerate(nets):
            own = s.vtf_nets[n]
            t.setItem(r, 0, ro_item(n))
            t.setItem(r, 1, ro_item(own["tx"].describe() if "tx" in own else "(default)"))
            t.setItem(r, 2, ro_item(own["rx"].describe() if "rx" in own else "(default)"))

    def _set_vtf_nets(self, which: Optional[str]) -> None:
        s = self._scen()
        if s is None:
            return
        nets = sorted({self.project.port_info(p, self.scope)[0] for p in self.pick_dir.selected()} - {""})
        if not nets:
            self._status("select ports of the nets first in the table above")
            return
        if which is None:
            for n in nets:
                s.set_vtf_net(n, "tx", None)
                s.set_vtf_net(n, "rx", None)
            what = "the scenario's driver / receiver"
        else:
            rule = (self.vtf_tx_editor if which == "tx" else self.vtf_rx_editor).rule()
            if rule is None:
                self._status("give the load a value first")
                return
            for n in nets:
                s.set_vtf_net(n, which, rule)
            what = ("driver " if which == "tx" else "receiver ") + rule.describe()
        s.auto = False
        self._show_vtf(s)
        self.mark_stale()
        self._status(f"{s.name}: {len(nets)} net(s) -> {what}")

    def _on_vtf_toggled(self, on: bool) -> None:
        s = self._scen()
        if s is None:
            return
        s.vtf = bool(on)
        if on:
            self.on_set_vtf()
        self._show_vtf(s)
        self.mark_stale()

    def on_set_vtf(self) -> None:
        s = self._scen()
        tx, rx = self.vtf_tx_editor.rule(), self.vtf_rx_editor.rule()
        if s is None or tx is None or rx is None:
            self._status("give the driver and receiver loads a value first")
            return
        s.vtf_tx, s.vtf_rx = tx, rx
        s.auto = False
        self._show_vtf(s)
        self.mark_stale()

    def _vtf_dir(self, name: str) -> str:
        base = os.path.dirname(self.project.path) if self.project.path else os.getcwd()
        return os.path.join(base, name)

    def on_vtf_save(self, path: Optional[str] = None) -> None:
        if not self.project.scenarios:
            self._status("no scenario to save")
            return
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save VTF setup", self._vtf_dir("vtf_setup.json"), "VTF setup (*.json)")
            if not path:
                return
            if not path.lower().endswith(".json"):
                path += ".json"
        try:
            self.project.save_vtf_setup(path)
        except OSError as exc:
            self._warn("Cannot save the VTF setup", str(exc))
            return
        on = [s.name for s in self.project.scenarios if s.vtf]
        self._status(f"VTF setup of {len(self.project.scenarios)} scenario(s) "
                     f"(on: {', '.join(on) or 'none'}) -> {path}")

    def on_vtf_load(self, path: Optional[str] = None) -> None:
        if path is None:
            path, _ = QtWidgets.QFileDialog.getOpenFileName(
                self, "Load VTF setup", self._vtf_dir(""), "VTF setup (*.json);;All files (*)")
            if not path:
                return
        try:
            notes = self.project.load_vtf_setup(path, self.combo_scen.currentText())
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._warn("Cannot load the VTF setup", str(exc))
            return
        s = self._scen()
        if s is not None:
            self.check_vtf.blockSignals(True)
            self.check_vtf.setChecked(s.vtf)
            self.check_vtf.blockSignals(False)
            self.vtf_tx_editor.set_rule(s.vtf_tx)
            self.vtf_rx_editor.set_rule(s.vtf_rx)
            self._show_vtf(s)
        self.mark_stale()
        self._status(f"loaded {os.path.basename(path)}: " + " | ".join(notes))
        self.lbl_vtf.setText(self.lbl_vtf.text() + "\nLoaded " + os.path.basename(path) + ":\n"
                             + "\n".join(notes))

    def on_set_idle(self) -> None:
        s = self._scen()
        rule = self.idle_editor.rule()
        if s is None or rule is None:
            self._status("give the load a value first")
            return
        s.idle = rule
        s.auto = False
        self.lbl_idle.setText(f"{s.name}: {s.idle.describe()}")
        self.mark_stale()

    # -- speed ---------------------------------------------------------

    def _fill_speed(self) -> None:
        """Default speed, and the nets set to another one."""
        from ..units import natural_key

        proj = self.project
        nets = sorted(proj.net_gbps, key=natural_key)
        self._loading = True
        self.spin_gbps.setValue(proj.default_gbps)
        self.lbl_nyq.setText(f"Nyquist {proj.default_gbps / 2:g} GHz")
        self.table_speed.setRowCount(len(nets))
        for r, n in enumerate(nets):
            self.table_speed.setItem(r, 0, ro_item(n))
            self.table_speed.setItem(r, 1, ro_item(f"{proj.net_gbps[n]:g}"))
            self.table_speed.setItem(r, 2, ro_item(f"{proj.net_gbps[n] / 2:g}"))
        self._loading = False

    def _on_speed(self, value: float) -> None:
        if self._loading:
            return
        self.project.default_gbps = float(value)
        self.lbl_nyq.setText(f"Nyquist {value / 2:g} GHz")
        self.mark_stale()

    def _set_net_speed(self, on: bool) -> None:
        nets = sorted({self.project.port_info(p)[0] for p in self.pick_dir.selected()} - {""})
        if not nets:
            self._status("select ports of the nets first (search + Enter, or Ctrl/Shift-click)")
            return
        for n in nets:
            if on:
                self.project.net_gbps[n] = float(self.spin_net_gbps.value())
            else:
                self.project.net_gbps.pop(n, None)
        self.mark_stale()
        self._fill_speed()
        self._status(f"{len(nets)} net(s) -> " + (f"{self.spin_net_gbps.value():g} Gbps" if on else "default speed"))

    # ==================================================================
    # tab 3: termination ports
    # ==================================================================

    def _build_term_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.addLayout(self._scope_row())
        lay.addWidget(QtWidgets.QLabel(
            "<b>Pick termination ports, choose a load, press Apply.</b>  Only ports marked "
            "Termination on tab 1 are listed."))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Selected ports ->"))
        self.term_editor = LoadEditor()
        row.addWidget(self.term_editor)
        self.btn_term_apply = QtWidgets.QPushButton("Apply")
        self.btn_term_reset = small_button("Back to default", "Forget the load set for these ports")
        row.addWidget(self.btn_term_apply)
        row.addWidget(self.btn_term_reset)
        row.addStretch(1)
        lay.addLayout(row)
        self.pick_term = PortPicker(["Load", "Set by"])
        self.pick_term.table.setColumnWidth(3, 200)
        lay.addWidget(self.pick_term, 1)
        row = QtWidgets.QHBoxLayout()
        self.btn_term_save = QtWidgets.QPushButton("Save the model with these terminations applied (.sNp)...")
        self.btn_term_save.setToolTip("The model of 'Apply to' (or the one selected on tab 1): its "
                                      "termination ports get these loads and are removed")
        row.addWidget(self.btn_term_save)
        row.addStretch(1)
        lay.addLayout(row)
        self.btn_term_save.clicked.connect(
            lambda: self.on_save_terminated(self.scope or None))
        self.lbl_terms = hint("Default loads: names with VDD/VSS/VCC/GND/PWR/VREF = Short, "
                              "NC/UNUSED/DUMMY = Open, anything else you mark Termination = Z0 "
                              "(the port's reference impedance).")
        lay.addWidget(self.lbl_terms)
        self.btn_term_apply.clicked.connect(self.on_term_apply)
        self.btn_term_reset.clicked.connect(self.on_term_reset)
        self.pick_term.selection_changed.connect(self._term_selection_to_editor)
        return w

    def _fill_term_tab(self) -> None:
        proj = self.project
        sc = self.scope
        ports = [p for p in proj.port_names(sc) if proj.role_of_port(p, sc) == ROLE_TERM]
        self.btn_term_reset.setText("Use the shared setting" if sc else "Back to default")

        def extras(port):
            load = proj.load_of_port(port, sc)
            src = proj.load_source(port, sc)
            tint = TINT[DIR_IN] if sc and src not in ("shared", "default") else None
            return [load.describe(), self._source(src, port, "default")], [None, tint]

        self.pick_term.set_rows(self._port_rows(ports, extras))

    def _term_selection_to_editor(self) -> None:
        ports = self.pick_term.selected()
        if len(ports) == 1:
            self.term_editor.set_rule(self.project.load_of_port(ports[0], self.scope))

    def on_term_apply(self) -> None:
        ports = self.pick_term.selected()
        rule = self.term_editor.rule()
        if not ports:
            self._status("select some ports first (search + Enter, or Ctrl/Shift-click)")
            return
        if rule is None:
            self._status("the load needs a value")
            return
        for p in ports:
            self.project.set_port_load(p, rule, self.scope)
        self.mark_stale()
        self._fill_term_tab()
        self._status(f"{len(ports)} port(s) -> {rule.describe()}")

    def on_term_reset(self) -> None:
        for p in self.pick_term.selected():
            self.project.clear_port_load(p, self.scope)
        self.mark_stale()
        self._fill_term_tab()

    # ==================================================================
    # compute
    # ==================================================================

    def compute(self) -> bool:
        if not self.project.models:
            self._warn("Compute", "Add at least one model first.")
            return False
        self._busy(True)
        try:
            self.analysis = Analysis(self.project, self.networks).build(
                progress=lambda m: (self._status(m), QtWidgets.QApplication.processEvents()))
            log = list(self.analysis.messages)
        except Exception as exc:  # show anything unexpected instead of dying
            self._busy(False)
            self._warn("Compute failed", f"{exc}\n\n{traceback.format_exc()}")
            return False
        self._busy(False)
        n = sum(len(m.items) for m in self.analysis.models.values())
        self.stale = False
        self.lbl_compute.setText(f"Computed {n} curves over {len(self.analysis.models)} model(s).")
        self._status(f"computed {n} curves")
        self.text_log.setPlainText("\n".join(log) if log else "No warnings.")
        self._fill_select_facets()
        self.apply_filter()
        return True

    def _ensure_computed(self) -> bool:
        if self.analysis is None or self.stale:
            return self.compute()
        return True

    def _on_tab(self, index: int) -> None:
        if index == 0:
            self._fill_nets_tab()
        elif index == 1:
            self._fill_dir_tab()
        elif index == 2:
            self._fill_term_tab()
        elif index in (3, 4):
            if self.project.models and (self.analysis is None or self.stale):
                self.compute()
        elif index == 5:
            self.tdr_panel.refresh()
        elif index == 6:
            self.sbr_panel.refresh()

    # ==================================================================
    # tab 4: select
    # ==================================================================

    def _build_select_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout()

        facets = QtWidgets.QHBoxLayout()
        self.f_models = CheckList("Models", height=110)
        self.f_scens = CheckList("Scenario", height=110)
        self.f_kinds = CheckList("Metric", height=110)
        self.f_locs = CheckList("Observed at", height=110)
        for f in (self.f_models, self.f_scens, self.f_kinds, self.f_locs):
            facets.addWidget(f)
            f.changed.connect(self._facet_changed)
        lay.addLayout(facets)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Victim name"))
        self.edit_vpat = QtWidgets.QLineEdit()
        self.edit_vpat.setPlaceholderText("DQ[0-3], RDQS*   (glob, comma separated)   or   re:^DQ\\d$")
        row.addWidget(self.edit_vpat, 1)
        lay.addLayout(row)

        box = QtWidgets.QGroupBox("Aggressors - for XT (one curve per aggressor)")
        h = QtWidgets.QHBoxLayout(box)
        v = QtWidgets.QVBoxLayout()
        self.combo_amode = combo([A_MODE_LABELS[m] for m in A_MODES], "topk", data=list(A_MODES))
        v.addWidget(self.combo_amode)
        r2 = QtWidgets.QHBoxLayout()
        r2.addWidget(QtWidgets.QLabel("K"))
        self.spin_k = QtWidgets.QSpinBox()
        self.spin_k.setRange(1, 500)
        self.spin_k.setValue(3)
        r2.addWidget(self.spin_k)
        r2.addWidget(QtWidgets.QLabel("Threshold"))
        self.spin_thr = QtWidgets.QDoubleSpinBox()
        self.spin_thr.setRange(-300, 50)
        self.spin_thr.setValue(-40)
        self.spin_thr.setSuffix(" dB")
        r2.addWidget(self.spin_thr)
        v.addLayout(r2)
        r3 = QtWidgets.QHBoxLayout()
        r3.addWidget(QtWidgets.QLabel("Name"))
        self.edit_apat = QtWidgets.QLineEdit()
        self.edit_apat.setPlaceholderText("glob / re:")
        r3.addWidget(self.edit_apat)
        v.addLayout(r3)
        hint = QtWidgets.QLabel("Ranked by the value at the victim's Nyquist (worst over the selected models).")
        hint.setStyleSheet("color:#5d6677")
        hint.setWordWrap(True)
        v.addWidget(hint)
        h.addLayout(v, 1)
        lay.addWidget(box)

        row = QtWidgets.QHBoxLayout()
        self.lbl_count = QtWidgets.QLabel("")
        self.lbl_count.setStyleSheet("font-weight:600")
        row.addWidget(self.lbl_count, 1)
        self.btn_clear_picks = small_button("Clear manual picks", "Forget rows unticked in the preview "
                                            "and cells picked in the matrix")
        row.addWidget(self.btn_clear_picks)
        row.addWidget(QtWidgets.QLabel("Preset"))
        self.combo_preset = QtWidgets.QComboBox()
        self.combo_preset.setMinimumWidth(160)
        row.addWidget(self.combo_preset)
        self.btn_preset_load = small_button("Load")
        self.btn_preset_save = small_button("Save as...")
        self.btn_preset_del = small_button("Delete")
        for b in (self.btn_preset_load, self.btn_preset_save, self.btn_preset_del):
            row.addWidget(b)
        lay.addLayout(row)

        self.sel_tabs = QtWidgets.QTabWidget()
        self.sel_tabs.addTab(self._build_preview(), "Preview")
        self.sel_tabs.addTab(self._build_matrix(), "Crosstalk matrix")
        self.sel_tabs.addTab(self._build_breakdown(), "Scenario breakdown")
        top = QtWidgets.QWidget()
        top.setLayout(lay)
        split = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        split.addWidget(top)
        split.addWidget(self.sel_tabs)
        split.setStretchFactor(1, 1)
        outer = QtWidgets.QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(split)

        self.edit_vpat.textChanged.connect(self._facet_changed)
        self.edit_apat.textChanged.connect(self._facet_changed)
        self.combo_amode.currentIndexChanged.connect(self._facet_changed)
        self.spin_k.valueChanged.connect(self._facet_changed)
        self.spin_thr.valueChanged.connect(self._facet_changed)
        self.btn_clear_picks.clicked.connect(self._clear_picks)
        self.btn_preset_load.clicked.connect(self.on_preset_load)
        self.btn_preset_save.clicked.connect(self.on_preset_save)
        self.btn_preset_del.clicked.connect(self.on_preset_delete)
        return w

    def _build_preview(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        self.lbl_preview = QtWidgets.QLabel("Untick a row to drop that curve. Click a header to sort.")
        self.lbl_preview.setStyleSheet("color:#5d6677")
        v.addWidget(self.lbl_preview)
        self.table_preview = QtWidgets.QTableWidget(0, 3)
        self.table_preview.verticalHeader().setVisible(False)
        self.table_preview.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table_preview.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_preview.itemChanged.connect(self._on_preview_check)
        v.addWidget(self.table_preview, 1)
        return w

    def _build_matrix(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        row = QtWidgets.QHBoxLayout()
        self.mx_model = QtWidgets.QComboBox()
        self.mx_scen = QtWidgets.QComboBox()
        self.mx_kind = QtWidgets.QComboBox()
        self.mx_obs = QtWidgets.QComboBox()
        self.mx_src = QtWidgets.QComboBox()
        self.mx_lo = QtWidgets.QDoubleSpinBox()
        self.mx_hi = QtWidgets.QDoubleSpinBox()
        for s, val in ((self.mx_lo, -80.0), (self.mx_hi, -20.0)):
            s.setRange(-300, 50)
            s.setValue(val)
            s.setSuffix(" dB")
        for label, wid in (("Model", self.mx_model), ("Scenario", self.mx_scen),
                           ("Observed at", self.mx_obs),
                           ("White", self.mx_lo), ("Red", self.mx_hi)):
            row.addWidget(QtWidgets.QLabel(label))
            row.addWidget(wid)
        self.btn_mx_auto = small_button("Auto range")
        row.addWidget(self.btn_mx_auto)
        row.addStretch(1)
        v.addLayout(row)
        hint = QtWidgets.QLabel("Rows = victims, columns = aggressors; dB at the victim's Nyquist. "
                                "Tick a cell to add that curve (in every selected model); click a "
                                "row / column header to toggle the whole row / column.")
        hint.setStyleSheet("color:#5d6677")
        hint.setWordWrap(True)
        v.addWidget(hint)
        self.table_mx = QtWidgets.QTableWidget(0, 0)
        self.table_mx.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_mx.setSelectionMode(QtWidgets.QAbstractItemView.NoSelection)
        self.table_mx.horizontalHeader().setDefaultSectionSize(74)
        self.table_mx.verticalHeader().setDefaultSectionSize(22)
        self.table_mx.horizontalHeader().setSectionsClickable(True)
        self.table_mx.verticalHeader().setSectionsClickable(True)
        v.addWidget(self.table_mx, 1)
        self.mx_model.currentIndexChanged.connect(self._mx_scen_changed)
        self.mx_scen.currentIndexChanged.connect(self._mx_scen_changed)
        self.mx_kind.currentIndexChanged.connect(self._mx_obs_changed)
        self.mx_obs.currentIndexChanged.connect(self._mx_obs_changed)
        self.mx_src.currentIndexChanged.connect(self.draw_matrix)
        self.mx_lo.valueChanged.connect(self._mx_recolour)
        self.mx_hi.valueChanged.connect(self._mx_recolour)
        self.btn_mx_auto.clicked.connect(self._mx_auto_range)
        self.table_mx.itemChanged.connect(self._on_mx_cell)
        self.table_mx.horizontalHeader().sectionClicked.connect(lambda c: self._mx_toggle(col=c))
        self.table_mx.verticalHeader().sectionClicked.connect(lambda r: self._mx_toggle(row=r))
        return w

    def _build_breakdown(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        row = QtWidgets.QHBoxLayout()
        self.bd_model = QtWidgets.QComboBox()
        self.bd_scen = QtWidgets.QComboBox()
        self.bd_victim = QtWidgets.QComboBox()
        self.bd_victim.setMinimumWidth(110)
        self.bd_obs = QtWidgets.QComboBox()
        self.bd_freq = QtWidgets.QLineEdit()
        self.bd_freq.setPlaceholderText("Nyquist")
        self.bd_freq.setMaximumWidth(90)
        for label, wid in (("Model", self.bd_model), ("Scenario", self.bd_scen),
                           ("Victim", self.bd_victim), ("Observed at", self.bd_obs)):
            row.addWidget(QtWidgets.QLabel(label))
            row.addWidget(wid)
        row.addWidget(QtWidgets.QLabel("at"))
        row.addWidget(self.bd_freq)
        row.addWidget(QtWidgets.QLabel("GHz"))
        row.addStretch(1)
        v.addLayout(row)
        self.lbl_bd = QtWidgets.QLabel("")
        self.lbl_bd.setStyleSheet("font-weight:600")
        v.addWidget(self.lbl_bd)
        self.table_bd = QtWidgets.QTableWidget(0, 6)
        self.table_bd.setHorizontalHeaderLabels(["#", "Aggressor", "Type", "dB", "Share", "Cumulative"])
        self.table_bd.verticalHeader().setVisible(False)
        self.table_bd.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_bd.horizontalHeader().setStretchLastSection(True)
        v.addWidget(self.table_bd, 1)
        row = QtWidgets.QHBoxLayout()
        self.bd_k = QtWidgets.QSpinBox()
        self.bd_k.setRange(1, 200)
        self.bd_k.setValue(3)
        self.btn_bd_topk = QtWidgets.QPushButton("Add top K curves + PSXT to selection")
        self.btn_bd_checked = QtWidgets.QPushButton("Add ticked rows to selection")
        row.addWidget(QtWidgets.QLabel("K"))
        row.addWidget(self.bd_k)
        row.addWidget(self.btn_bd_topk)
        row.addWidget(self.btn_bd_checked)
        row.addStretch(1)
        v.addLayout(row)
        self.bd_model.currentIndexChanged.connect(self._bd_scen_changed)
        self.bd_scen.currentIndexChanged.connect(self._bd_scen_changed)
        self.bd_victim.currentIndexChanged.connect(self._bd_victim_changed)
        self.bd_obs.currentIndexChanged.connect(self.draw_breakdown)
        self.bd_freq.editingFinished.connect(self.draw_breakdown)
        self.btn_bd_topk.clicked.connect(self._bd_add_topk)
        self.btn_bd_checked.clicked.connect(self._bd_add_checked)
        return w

    # -- facets --------------------------------------------------------

    def _facet_values(self) -> Dict[str, tuple]:
        """(values, labels) per facet for the current analysis."""
        a, proj = self.analysis, self.project
        return {
            "models": (list(a.models), None),
            "scens": ([s.name for s in proj.scenarios], None),
            "kinds": (list(ALL_KINDS), KIND_LABELS),
            "locs": (list(proj.locations), None),
        }

    def _facet_widgets(self) -> Dict[str, CheckList]:
        return {"models": self.f_models, "scens": self.f_scens, "kinds": self.f_kinds,
                "locs": self.f_locs}

    def _fill_select_facets(self) -> None:
        if self.analysis is None:
            return
        if self.spec is None:
            self.spec = default_spec(self.analysis)
        values = self._facet_values()
        self._loading = True
        for name, wid in self._facet_widgets().items():
            vals, labels = values[name]
            seen = self._universe.get(name)
            current = getattr(self.spec, name)
            # values new since last time start ticked (except metrics)
            new = [] if (seen is None or name == "kinds") else [x for x in vals if x not in seen]
            checked = [x for x in vals if x in current] + new
            wid.set_items(vals, checked, labels)
            self._universe[name] = set(vals)
        self.edit_vpat.setText(self.spec.v_pattern)
        self.edit_apat.setText(self.spec.a_pattern)
        set_combo(self.combo_amode, self.spec.a_mode)
        self.spin_k.setValue(self.spec.a_k)
        self.spin_thr.setValue(self.spec.a_threshold)
        self._loading = False
        self._fill_presets()
        self._fill_matrix_controls()
        self._fill_breakdown_controls()

    def _spec_from_widgets(self) -> FilterSpec:
        old = self.spec or FilterSpec()
        return FilterSpec(
            models=self.f_models.checked(), scens=self.f_scens.checked(),
            kinds=self.f_kinds.checked(), locs=self.f_locs.checked(),
            v_pattern=self.edit_vpat.text().strip(),
            a_mode=combo_value(self.combo_amode), a_k=self.spin_k.value(),
            a_threshold=self.spin_thr.value(),
            a_pattern=self.edit_apat.text().strip(), add=list(old.add), remove=list(old.remove),
        )

    def _facet_changed(self, *_args) -> None:
        if not self._loading:
            self._sel_timer.start()

    def apply_filter(self) -> None:
        if self.analysis is None:
            return
        self.spec = self._spec_from_widgets()
        try:
            self.selected = run_filter(self.analysis, self.spec)
        except Exception as exc:  # a bad regex in a name filter
            self.lbl_count.setText(f"Filter error: {exc}")
            return
        self._fill_preview()
        if self.sel_tabs.currentIndex() == 1:
            self._mx_sync_checks()

    def _models_in_view(self) -> List[str]:
        return [m for m in (self.spec.models if self.spec else []) if m in self.analysis.models]

    def _fill_preview(self) -> None:
        models = self._models_in_view()
        rows = preview(self.analysis, self.selected, models)
        scen_order = {"": -1}
        scen_order.update({s.name: i for i, s in enumerate(self.project.scenarios)})
        kinds = list(ALL_KINDS)

        def order(r):
            sev = r.worst if r.key.kind == "IL" else -r.worst
            return (scen_order.get(r.key.scen, 99), kinds.index(r.key.kind),
                    math.isnan(r.worst), 0.0 if math.isnan(sev) else sev)

        rows.sort(key=order)
        shown = rows[:PREVIEW_LIMIT]
        t = self.table_preview
        self._loading = True
        t.setSortingEnabled(False)
        t.clear()
        headers = ["Curve", "Nyq GHz"] + [f"{m} dB" for m in models] + ["Worst dB"]
        t.setColumnCount(len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setRowCount(len(shown))
        for r, row in enumerate(shown):
            it = QtWidgets.QTableWidgetItem(row.label)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked)
            it.setData(QtCore.Qt.UserRole, list(row.key))
            t.setItem(r, 0, it)
            t.setItem(r, 1, NumItem(row.nyquist_ghz, f"{row.nyquist_ghz:g}"))
            for c, m in enumerate(models, 2):
                t.setItem(r, c, NumItem(row.values.get(m, float("nan"))))
            t.setItem(r, len(headers) - 1, NumItem(row.worst))
        t.setColumnWidth(0, 380)
        t.horizontalHeader().setSortIndicator(-1, QtCore.Qt.AscendingOrder)
        t.setSortingEnabled(True)
        self._loading = False
        extra = f" (preview shows the first {PREVIEW_LIMIT})" if len(self.selected) > PREVIEW_LIMIT else ""
        self.lbl_count.setText(f"{len(self.selected)} curve(s) selected x {len(models)} model(s){extra}")

    def _on_preview_check(self, item) -> None:
        if self._loading or item.column() != 0 or self.spec is None:
            return
        key = Key(*item.data(QtCore.Qt.UserRole))
        if item.checkState() == QtCore.Qt.Checked:
            self.spec.add_key(key)
            if key not in self.selected:
                self.selected.append(key)
        else:
            self.spec.remove_key(key)
            if key in self.selected:
                self.selected.remove(key)
        self.lbl_count.setText(f"{len(self.selected)} curve(s) selected x {len(self._models_in_view())} model(s)")

    def _clear_picks(self) -> None:
        if self.spec is not None:
            self.spec.add, self.spec.remove = [], []
            self.apply_filter()

    # -- presets -------------------------------------------------------

    def _fill_presets(self) -> None:
        self.combo_preset.clear()
        for name in sorted(n for n in self.project.presets if n != "_last"):
            self.combo_preset.addItem(name)

    def on_preset_save(self) -> None:
        if self.spec is None:
            return
        name = self._ask_text("Save selection preset", "Preset name:", self.combo_preset.currentText())
        if not name or name == "_last":
            return
        self.project.presets[name] = self._spec_from_widgets().to_dict()
        self._fill_presets()
        set_combo(self.combo_preset, name)
        self._status(f"preset {name} saved in the project (save the project to keep it)")

    def on_preset_load(self) -> None:
        name = self.combo_preset.currentText()
        if not name or name not in self.project.presets or self.analysis is None:
            return
        self.spec = FilterSpec.from_dict(self.project.presets[name])
        self._universe = {}
        self._fill_select_facets()
        self.apply_filter()

    def on_preset_delete(self) -> None:
        name = self.combo_preset.currentText()
        if name in self.project.presets:
            del self.project.presets[name]
            self._fill_presets()

    # -- matrix --------------------------------------------------------

    def _fill_matrix_controls(self) -> None:
        a = self.analysis
        self._loading = True
        cur_model = self.mx_model.currentText()
        self.mx_model.clear()
        self.mx_model.addItems(list(a.models))
        set_combo(self.mx_model, cur_model)
        cur = self.mx_scen.currentData()
        self.mx_scen.clear()
        for s in self.project.scenarios:
            self.mx_scen.addItem(s.name, s.name)
        if cur is not None:
            set_combo(self.mx_scen, cur)
        self._loading = False
        self._mx_scen_changed()

    def _mx_scen_changed(self, *_args) -> None:
        if self._loading:
            return
        self._loading = True
        kind = self.mx_kind.currentText()
        self.mx_kind.clear()
        self.mx_kind.addItems(["XT"])
        set_combo(self.mx_kind, kind)
        obs = self.mx_obs.currentText()
        self.mx_obs.clear()
        scen = self.mx_scen.currentData() or ""
        have = {k.obs for k in self.analysis.keys(self.mx_model.currentText())
                if k.scen == scen and k.kind == "XT"} if self.analysis else set()
        locs = self.project.locations
        self.mx_obs.addItems(sorted(have, key=lambda x: (locs.index(x) if x in locs else len(locs), x)))
        set_combo(self.mx_obs, obs)
        self._loading = False
        self._mx_obs_changed()

    def _mx_obs_changed(self, *_args) -> None:
        if self._loading or self.analysis is None:
            return
        self._loading = True
        kind = self.mx_kind.currentText()
        srcs = matrix_sources(self.analysis, self.mx_model.currentText(), self.mx_scen.currentData() or "",
                              kind, self.mx_obs.currentText()) if kind == "FEXT" else []
        cur = self.mx_src.currentText()
        self.mx_src.clear()
        self.mx_src.addItems(srcs or ["-"])
        set_combo(self.mx_src, cur)
        self.mx_src.setEnabled(bool(srcs))
        self._loading = False
        self.draw_matrix()

    def draw_matrix(self, *_args) -> None:
        if self._loading or self.analysis is None:
            return
        kind = self.mx_kind.currentText()
        src = self.mx_src.currentText() if self.mx_src.isEnabled() else ""
        self._matrix = matrix(self.analysis, self.mx_model.currentText(),
                              self.mx_scen.currentData() or "", kind, self.mx_obs.currentText(),
                              src if src != "-" else "")
        mx = self._matrix
        t = self.table_mx
        self._loading = True
        t.clear()
        t.setRowCount(len(mx.victims))
        t.setColumnCount(len(mx.aggressors))
        t.setHorizontalHeaderLabels(mx.aggressors)
        t.setVerticalHeaderLabels(mx.victims)
        chosen = set(self.selected)
        for r, _v in enumerate(mx.victims):
            for c, _a in enumerate(mx.aggressors):
                key = mx.keys[r][c]
                val = mx.values[r][c]
                if key is None:
                    it = QtWidgets.QTableWidgetItem("")
                    it.setFlags(QtCore.Qt.NoItemFlags)
                    it.setBackground(QtGui.QColor("#e8e8e8"))
                else:
                    it = QtWidgets.QTableWidgetItem("" if math.isnan(val) else f"{val:.0f}")
                    it.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
                    it.setCheckState(QtCore.Qt.Checked if key in chosen else QtCore.Qt.Unchecked)
                    it.setToolTip(f"{self.analysis.label(key)}\n{val:.2f} dB at "
                                  f"{self.analysis.nyquist_hz(key) / 1e9:g} GHz")
                t.setItem(r, c, it)
        self._loading = False
        self._mx_recolour()

    def _mx_auto_range(self) -> None:
        if not self._matrix:
            return
        vals = sorted(v for row in self._matrix.values for v in row if not math.isnan(v) and v > -250)
        if not vals:
            return
        hi = round(vals[-1])
        lo = max(round(vals[int(0.1 * (len(vals) - 1))]), hi - 60)
        self.mx_hi.setValue(hi)
        self.mx_lo.setValue(lo)

    def _mx_recolour(self, *_args) -> None:
        mx = self._matrix
        if not mx:
            return
        lo, hi = self.mx_lo.value(), self.mx_hi.value()
        self._loading = True
        for r in range(len(mx.victims)):
            for c in range(len(mx.aggressors)):
                if mx.keys[r][c] is not None:
                    item = self.table_mx.item(r, c)
                    item.setBackground(heat_colour(mx.values[r][c], lo, hi))
        self._loading = False

    def _mx_sync_checks(self) -> None:
        mx = self._matrix
        if not mx:
            return
        chosen = set(self.selected)
        self._loading = True
        for r in range(len(mx.victims)):
            for c in range(len(mx.aggressors)):
                key = mx.keys[r][c]
                if key is not None:
                    self.table_mx.item(r, c).setCheckState(
                        QtCore.Qt.Checked if key in chosen else QtCore.Qt.Unchecked)
        self._loading = False

    def _on_mx_cell(self, item) -> None:
        if self._loading or not self._matrix or self.spec is None:
            return
        key = self._matrix.keys[item.row()][item.column()]
        if key is None:
            return
        if item.checkState() == QtCore.Qt.Checked:
            self.spec.add_key(key)
        else:
            self.spec.remove_key(key)
        self.apply_filter()

    def _mx_toggle(self, row: Optional[int] = None, col: Optional[int] = None) -> None:
        mx = self._matrix
        if not mx or self.spec is None:
            return
        cells = ([mx.keys[row][c] for c in range(len(mx.aggressors))] if row is not None
                 else [mx.keys[r][col] for r in range(len(mx.victims))])
        cells = [k for k in cells if k is not None]
        chosen = set(self.selected)
        turn_on = not all(k in chosen for k in cells)
        for k in cells:
            (self.spec.add_key if turn_on else self.spec.remove_key)(k)
        self.apply_filter()
        self._mx_sync_checks()

    # -- breakdown -----------------------------------------------------

    def _fill_breakdown_controls(self) -> None:
        a = self.analysis
        self._loading = True
        cur_model = self.bd_model.currentText()
        self.bd_model.clear()
        self.bd_model.addItems(list(a.models))
        set_combo(self.bd_model, cur_model)
        cur = self.bd_scen.currentText()
        self.bd_scen.clear()
        self.bd_scen.addItems([s.name for s in self.project.scenarios])
        set_combo(self.bd_scen, cur)
        self._loading = False
        self._bd_scen_changed()

    def _bd_scen_changed(self, *_args) -> None:
        if self._loading or self.analysis is None:
            return
        md = self.analysis.models.get(self.bd_model.currentText())
        roles = md.roles.get(self.bd_scen.currentText(), {}) if md else {}
        from ..select import net_sort_key

        victims = sorted((v for v, r in roles.items() if r[2]), key=net_sort_key(self.analysis))
        self._loading = True
        cur = self.bd_victim.currentText()
        self.bd_victim.clear()
        self.bd_victim.addItems(victims)
        set_combo(self.bd_victim, cur)
        self._loading = False
        self._bd_victim_changed()

    def _bd_victim_changed(self, *_args) -> None:
        if self._loading or self.analysis is None:
            return
        md = self.analysis.models.get(self.bd_model.currentText())
        roles = md.roles.get(self.bd_scen.currentText(), {}) if md else {}
        role = roles.get(self.bd_victim.currentText())
        self._loading = True
        cur = self.bd_obs.currentText()
        self.bd_obs.clear()
        if role:
            self.bd_obs.addItems([loc for loc, _ in role[2]])
        set_combo(self.bd_obs, cur)
        self._loading = False
        self.draw_breakdown()

    def draw_breakdown(self, *_args) -> None:
        if self._loading or self.analysis is None:
            return
        t = self.table_bd
        t.setRowCount(0)
        self._bd_rows = []
        victim, obs = self.bd_victim.currentText(), self.bd_obs.currentText()
        if not victim or not obs:
            self.lbl_bd.setText("Pick a scenario victim.")
            return
        f = None
        text = self.bd_freq.text().strip()
        if text:
            try:
                f = parse_freq_list(text)[0]
            except (ValueError, IndexError):
                self.lbl_bd.setText(f"Bad frequency {text!r}")
                return
        rows, total, f_used = breakdown(self.analysis, self.bd_model.currentText(), self.bd_scen.currentText(),
                                        victim, obs, freq_hz=f)
        self._bd_rows = rows
        t.setRowCount(len(rows))
        for r, row in enumerate(rows):
            it = QtWidgets.QTableWidgetItem(str(row.rank))
            it.setFlags(QtCore.Qt.ItemIsEnabled | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Unchecked)
            t.setItem(r, 0, it)
            t.setItem(r, 1, ro_item(row.name))
            t.setItem(r, 2, ro_item(row.xtype))
            t.setItem(r, 3, NumItem(row.db))
            bar = QtWidgets.QProgressBar()
            bar.setRange(0, 1000)
            bar.setValue(int(round(row.share * 1000)))
            bar.setFormat(f"{row.share * 100:.1f} %")
            t.setCellWidget(r, 4, bar)
            t.setItem(r, 5, NumItem(row.cumulative * 100, f"{row.cumulative * 100:.1f} %"))
        t.setColumnWidth(1, 140)
        t.setColumnWidth(4, 180)
        top = rows[0].share * 100 if rows else 0
        n3 = rows[min(2, len(rows) - 1)].cumulative * 100 if rows else 0
        self.lbl_bd.setText(
            f"{self.bd_scen.currentText()} PSXT@{obs} | {victim} at {f_used / 1e9:g} GHz: "
            f"{total:.2f} dB from {len(rows)} aggressor(s)"
            + (f";  largest {top:.1f} %, top 3 {n3:.1f} %" if rows else ""))

    def _bd_keys(self, rows) -> List[Key]:
        scen, victim, obs = self.bd_scen.currentText(), self.bd_victim.currentText(), self.bd_obs.currentText()
        keys = [Key(scen, "PSXT", obs, victim)]
        for row in rows:
            keys += row.keys
        return keys

    def _bd_add_topk(self) -> None:
        self._bd_add(self._bd_keys(self._bd_rows[: self.bd_k.value()]))

    def _bd_add_checked(self) -> None:
        rows = [row for r, row in enumerate(self._bd_rows)
                if self.table_bd.item(r, 0).checkState() == QtCore.Qt.Checked]
        self._bd_add(self._bd_keys(rows))

    def _bd_add(self, keys: List[Key]) -> None:
        if self.spec is None:
            return
        for k in keys:
            self.spec.add_key(k)
        self.apply_filter()
        self._status(f"added {len(keys)} curve(s) to the selection")

    # ==================================================================
    # tab 5: output
    # ==================================================================

    def _build_output_tab(self) -> QtWidgets.QWidget:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        box = QtWidgets.QGroupBox("HTML plot report")
        g = QtWidgets.QGridLayout(box)
        g.addWidget(QtWidgets.QLabel("Plots to open with"), 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.split_checks = {}
        for d in export.SPLIT_DIMS:
            cb = QtWidgets.QCheckBox(export.SPLIT_LABELS[d])
            cb.setChecked(d == "metric")
            self.split_checks[d] = cb
            row.addWidget(cb)
        row.addWidget(QtWidgets.QLabel("   (the tab 4 selection, one plot per ticked dimension; "
                                       "in the page you add / remove curves and plots freely)"))
        row.addStretch(1)
        g.addLayout(row, 0, 1, 1, 3)
        g.addWidget(QtWidgets.QLabel("Title"), 1, 0)
        self.edit_title = QtWidgets.QLineEdit("Channel S-parameter report")
        g.addWidget(self.edit_title, 1, 1, 1, 3)
        g.addWidget(QtWidgets.QLabel("File"), 2, 0)
        self.edit_html = QtWidgets.QLineEdit(os.path.join(os.getcwd(), "chanxt_report.html"))
        g.addWidget(self.edit_html, 2, 1, 1, 2)
        self.btn_html_browse = small_button("...")
        g.addWidget(self.btn_html_browse, 2, 3)
        self.check_open = QtWidgets.QCheckBox("Open in the browser after saving")
        self.check_open.setChecked(True)
        g.addWidget(self.check_open, 3, 1)
        self.check_all_curves = QtWidgets.QCheckBox("Put every curve in the page (pick them there)")
        self.check_all_curves.setChecked(True)
        self.check_all_curves.setToolTip("Off: only the tab 4 selection goes in (a smaller file)")
        g.addWidget(self.check_all_curves, 4, 1)
        self.btn_html = QtWidgets.QPushButton("Save HTML report")
        self.btn_html.setMinimumHeight(30)
        g.addWidget(self.btn_html, 3, 2, 1, 2)
        lay.addWidget(box)
        lay.addWidget(self._build_eye_box(), 2)

        box = QtWidgets.QGroupBox("Values at frequencies (linear interpolation of the dB curve)")
        v = QtWidgets.QVBoxLayout(box)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Frequencies"))
        self.edit_freqs = QtWidgets.QLineEdit()
        self.edit_freqs.setPlaceholderText("2.67, 5.33, 8   (GHz unless a unit is given: 800MHz)")
        row.addWidget(self.edit_freqs, 1)
        self.check_nyq = QtWidgets.QCheckBox("Each curve's Nyquist")
        self.check_nyq.setChecked(True)
        row.addWidget(self.check_nyq)
        self.btn_extract = QtWidgets.QPushButton("Extract")
        self.btn_csv = QtWidgets.QPushButton("Save CSV...")
        row.addWidget(self.btn_extract)
        row.addWidget(self.btn_csv)
        v.addLayout(row)
        self.table_vals = QtWidgets.QTableWidget(0, 0)
        self.table_vals.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_vals.verticalHeader().setVisible(False)
        v.addWidget(self.table_vals, 1)
        lay.addWidget(box, 1)

        self.btn_html_browse.clicked.connect(self._browse_html)
        self.btn_html.clicked.connect(self.on_save_html)
        self.btn_extract.clicked.connect(self.on_extract)
        self.btn_csv.clicked.connect(self.on_save_csv)
        return w

    def _browse_html(self) -> None:
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "HTML report", self.edit_html.text(),
                                                        "HTML (*.html)")
        if path:
            self.edit_html.setText(path if path.lower().endswith(".html") else path + ".html")

    def _split(self) -> List[str]:
        return [d for d, cb in self.split_checks.items() if cb.isChecked()]

    def _store_output_options(self) -> None:
        self.tdr_panel.store()
        self.sbr_panel.store()
        self.project.eye = self._eye_settings().to_dict()
        self.project.plot = {"split_by": self._split(), "freqs": self.edit_freqs.text().strip(),
                             "title": self.edit_title.text().strip(),
                             "all_curves": self.check_all_curves.isChecked()}

    def _restore_output_options(self) -> None:
        self.tdr_panel.restore()
        self.sbr_panel.restore()
        self._restore_eye()
        plot = self.project.plot or {}
        for d, cb in self.split_checks.items():
            cb.setChecked(d in plot.get("split_by", ["metric"]))
        self.edit_freqs.setText(str(plot.get("freqs", "")))
        self.check_all_curves.setChecked(bool(plot.get("all_curves", True)))
        if plot.get("title"):
            self.edit_title.setText(str(plot["title"]))

    def _ready_for_output(self) -> bool:
        if not self._ensure_computed():
            return False
        if not self.selected:
            self._warn("Nothing selected", "Pick some curves on tab 4 first.")
            return False
        return True

    def on_save_html(self) -> None:
        if self.check_all_curves.isChecked():
            if not self._ensure_computed():
                return
        elif not self._ready_for_output():
            return
        path = self.edit_html.text().strip()
        if not path:
            self._browse_html()
            path = self.edit_html.text().strip()
            if not path:
                return
        self._store_output_options()
        self._busy(True)
        try:
            models = self._models_in_view() or list(self.analysis.models)
            export.write_html(path, self.analysis, self.selected, models,
                              self._split(), self.edit_title.text().strip() or None,
                              include_all=self.check_all_curves.isChecked())
        except OSError as exc:
            self._busy(False)
            self._warn("Cannot write the report", str(exc))
            return
        self._busy(False)
        self._status(f"wrote {path}")
        if self.check_open.isChecked():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.abspath(path)))

    def _extract(self):
        try:
            freqs = parse_freq_list(self.edit_freqs.text())
        except ValueError as exc:
            self._warn("Frequencies", str(exc))
            return None
        return export.extract_table(self.analysis, self.selected, self._models_in_view(), freqs,
                                    include_nyquist=self.check_nyq.isChecked())

    def on_extract(self) -> None:
        if not self._ready_for_output():
            return
        table = self._extract()
        if table is None:
            return
        header, rows = table
        t = self.table_vals
        t.setSortingEnabled(False)
        t.clear()
        t.setColumnCount(len(header))
        t.setHorizontalHeaderLabels(header)
        shown = rows[:EXTRACT_LIMIT]
        t.setRowCount(len(shown))
        for r, row in enumerate(shown):
            for c, v in enumerate(row):
                if isinstance(v, float):
                    t.setItem(r, c, NumItem(v, "" if math.isnan(v) else f"{v:g}"))
                else:
                    t.setItem(r, c, QtWidgets.QTableWidgetItem(str(v)))
        t.setSortingEnabled(True)
        t.resizeColumnsToContents()
        more = f" (showing {EXTRACT_LIMIT}; the CSV has all)" if len(rows) > EXTRACT_LIMIT else ""
        self._status(f"{len(rows)} row(s){more}")

    def on_save_csv(self) -> None:
        if not self._ready_for_output():
            return
        table = self._extract()
        if table is None:
            return
        path, _ = QtWidgets.QFileDialog.getSaveFileName(
            self, "Save values", os.path.join(os.getcwd(), "chanxt_values.csv"), "CSV (*.csv)")
        if not path:
            return
        export.write_csv(path, *table)
        self._status(f"wrote {path} ({len(table[1])} rows)")

    # ------------------------------------------------------------------
    # eye correlation
    # ------------------------------------------------------------------

    def _build_eye_box(self) -> QtWidgets.QGroupBox:
        d = correlate.EyeSettings()
        box = QtWidgets.QGroupBox("Eye correlation - eye data (SPICE / measured) against loss, "
                                  "reflection and crosstalk (IL / RL / PSXT, at Nyquist and weighted)")
        g = QtWidgets.QGridLayout(box)
        g.addWidget(QtWidgets.QLabel("Eye data (CSV)"), 0, 0)
        self.edit_eye = QtWidgets.QLineEdit()
        self.edit_eye.setPlaceholderText(
            "columns: net, eye_ps and / or eye_mv;  optional: scenario, model, byte, rx")
        self.edit_eye.setToolTip(
            "One row per bit.  Column names are read loosely: net / bit / victim, "
            "eye_ps / eye width / EW, eye_mv / eye height / EH, scenario, model, byte, rx.\n"
            "Without a scenario column the project must have one scenario; without a model "
            "column the rows go to the model picked below.  Bytes are guessed from the net "
            "names (DQ n -> n // 8) unless a byte column is given.")
        g.addWidget(self.edit_eye, 0, 1, 1, 5)
        self.btn_eye_browse = small_button("...")
        g.addWidget(self.btn_eye_browse, 0, 6)

        g.addWidget(QtWidgets.QLabel("Metrics"), 1, 0)
        self.combo_eye_basis = combo([correlate.BASIS_LABELS[b] for b in correlate.BASES], d.basis,
                                     data=list(correlate.BASES))
        self.combo_eye_basis.setToolTip("VTF: the scenario's driver / receiver terminations (turn VTF "
                                        "on in tab 2).  S-parameter: the plain IL / RL / PSXT.")
        g.addWidget(self.combo_eye_basis, 1, 1)
        lbl = QtWidgets.QLabel("Rows with no model column")
        g.addWidget(lbl, 1, 2)
        self.combo_eye_model = QtWidgets.QComboBox()
        self.combo_eye_model.setMinimumWidth(160)
        tip = ("Several models are analysed together: the CSV's model column gives each row's "
               "model\n(the name may be part of the alias: revA -> lp5_revA), and all bits go into "
               "one correlation\n(colour by model in the HTML report; in-byte r keeps the models "
               "apart).\nThis choice is only for rows that name no model.")
        lbl.setToolTip(tip)
        self.combo_eye_model.setToolTip(tip)
        g.addWidget(self.combo_eye_model, 1, 3)
        g.addWidget(QtWidgets.QLabel("Mark worst"), 1, 4)
        self.spin_eye_worst = QtWidgets.QSpinBox()
        self.spin_eye_worst.setRange(0, 50)
        self.spin_eye_worst.setSuffix(" bits")
        self.spin_eye_worst.setValue(d.worst)
        g.addWidget(self.spin_eye_worst, 1, 5)

        g.addWidget(QtWidgets.QLabel("Weighting"), 2, 0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("driver edge"))
        self.spin_eye_rise = QtWidgets.QDoubleSpinBox()
        self.spin_eye_rise.setSpecialValueText("off")  # 0: ideal edge, no TX filter
        self.spin_eye_rise.setToolTip(
            "The driver's own edge, without the channel: how fast the data the channel carries "
            "changes.\nVTF metrics with a Driver R || C already hold the Ron x C_io roll-off: give "
            "the edge without the pad C\n(an edge measured at the pad counts that RC twice).  "
            "S-parameter metrics: the edge at the pad.\noff (0) = ideal edge, no transmitter filter")
        row.addWidget(self.spin_eye_rise)
        self.combo_eye_rise_unit = combo(list(correlate.RISE_UNITS), d.rise_unit)
        self.combo_eye_rise_unit.setToolTip(
            "ps: the same edge for every net.\nUI: a fraction of each net's own unit interval "
            "(the speed set per net), so slower nets (CA / CS / CK) get slower edges\nand faster "
            "ones (DQ / DM / DQS / WCK) faster edges.  Each unit keeps its own value.")
        row.addWidget(self.combo_eye_rise_unit)
        self._eye_rise = {"ps": d.rise_ps, "UI": d.rise_ui}
        self._eye_rise_unit = ""
        self._set_eye_rise_unit(d.rise_unit)
        self.combo_eye_rise_unit.currentIndexChanged.connect(
            lambda _i: self._set_eye_rise_unit(combo_value(self.combo_eye_rise_unit)))
        self.combo_eye_rise = combo([f"{r} %" for r in correlate.RISE_DEFS], f"{d.rise_def} %",
                                    data=list(correlate.RISE_DEFS))
        self.combo_eye_rise.setToolTip(
            "What the edge time measures.\n"
            "0-100 %: a linear ramp, used as entered - H_TX = sinc²(f·t_r), so 0.2 UI is "
            "sinc²(0.2 f/f_b).\n"
            "20-80 % or 10-90 % (converted as a Gaussian edge): IEEE 802.3's "
            "1/(1+(f/f_t)⁴), f_t = 0.2365 / t_r(20-80 %).")
        row.addWidget(self.combo_eye_rise)
        row.addWidget(QtWidgets.QLabel("   RX bandwidth f_r ="))
        self.spin_eye_rx = QtWidgets.QDoubleSpinBox()
        self.spin_eye_rx.setRange(0.0, 10.0)
        self.spin_eye_rx.setDecimals(2)
        self.spin_eye_rx.setSingleStep(0.05)
        self.spin_eye_rx.setSuffix(" × f_b")
        self.spin_eye_rx.setSpecialValueText("off")  # 0: no RX filter, not 0 Hz
        self.spin_eye_rx.setValue(d.rx_bw)
        self.spin_eye_rx.setToolTip(
            "The receiver input's bandwidth as a fraction of the bit rate f_b: what lies above it "
            "the receiver does not see\n(IEEE 802.3 uses 0.75; Nyquist is 0.5).\n"
            "off (0) = no receiver filter: the data spectrum alone, up to the file's top "
            "frequency - not 0 Hz")
        row.addWidget(self.spin_eye_rx)
        self.lbl_eye_w = hint("")
        row.addWidget(self.lbl_eye_w, 1)
        self.combo_eye_rise.currentIndexChanged.connect(lambda _i: self._eye_w_hint())
        self._eye_w_hint()
        g.addLayout(row, 2, 1, 1, 6)

        g.addWidget(QtWidgets.QLabel("Victims"), 3, 0)
        row = QtWidgets.QHBoxLayout()
        self.edit_eye_victims = QtWidgets.QLineEdit(d.victims)
        self.edit_eye_victims.setPlaceholderText("all  (e.g. DQ*, DM*   or   re:^(DQ|DMI))")
        self.edit_eye_victims.setToolTip(
            "Which nets are looked at as victims (globs separated by commas or spaces, or re:regex).\n"
            "The aggressors are always every other net the scenario drives (tab 2: nets with an IN "
            "port),\nso CA / CS / CK / WCK driven in the scenario still add their crosstalk to a DQ "
            "victim's PSXT.")
        row.addWidget(self.edit_eye_victims, 1)
        row.addWidget(hint("   aggressors: every other net the scenario drives, whatever the filter"))
        g.addLayout(row, 3, 1, 1, 6)

        row = QtWidgets.QHBoxLayout()
        self.btn_eye = QtWidgets.QPushButton("Correlate")
        self.btn_eye_html = QtWidgets.QPushButton("Save HTML report...")
        self.btn_eye_csv = QtWidgets.QPushButton("Save CSV...")
        self.btn_eye_values = QtWidgets.QPushButton("Save values CSV + HTML (no eye data)...")
        self.btn_eye_values.setToolTip(
            "IL / RL / PSXT at Nyquist and weighted (ICN), and every aggressor's part, for every "
            "victim the filter keeps\nin every analysed model and scenario - no eye data needed.  "
            "Writes <name>.csv and <name>_xt.csv.")
        for b in (self.btn_eye, self.btn_eye_html, self.btn_eye_csv, self.btn_eye_values):
            row.addWidget(b)
        self.lbl_eye = hint("")
        self.lbl_eye.setWordWrap(True)
        row.addWidget(self.lbl_eye, 1)
        g.addLayout(row, 4, 0, 1, 7)

        self.table_eye = QtWidgets.QTableWidget(0, 0)
        self.table_eye.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table_eye.verticalHeader().setVisible(False)
        g.addWidget(self.table_eye, 5, 0, 1, 7)
        g.setRowStretch(5, 1)

        self.eye_result: Optional[correlate.EyeResult] = None
        self.btn_eye_browse.clicked.connect(self._browse_eye)
        self.btn_eye.clicked.connect(lambda: self.on_eye_correlate())
        self.btn_eye_html.clicked.connect(lambda: self.on_eye_html())
        self.btn_eye_csv.clicked.connect(lambda: self.on_eye_csv())
        self.btn_eye_values.clicked.connect(lambda: self.on_eye_values())
        self._fill_eye_models()
        return box

    def _fill_eye_models(self, want: Optional[str] = None) -> None:
        cb = self.combo_eye_model
        keep = want if want is not None else (cb.currentData() or "")
        cb.blockSignals(True)
        cb.clear()
        aliases = [m.alias for m in self.project.models if m.analyse]
        cb.addItem(f"(auto: {aliases[0]})" if len(aliases) == 1 else "(none: use the model column)", "")
        for alias in aliases:
            cb.addItem(alias, alias)
        idx = cb.findData(keep)
        cb.setCurrentIndex(idx if idx >= 0 else 0)
        cb.blockSignals(False)

    def _eye_w_hint(self) -> None:
        """The weighting's formula for the edge definition picked."""
        if combo_value(self.combo_eye_rise) == "0-100":
            tx = "sinc²(f·t_r)   (t_r: the 0-100 % linear ramp, as entered)"
        else:
            tx = "1/(1+(f/f_t)⁴),  f_t = 0.2365 / t_r(20-80 %)   (IEEE 802.3)"
        self.lbl_eye_w.setText(f"   W(f) = sinc²(f/f_b) · H_TX · 1/(1+(f/f_r)⁸),  H_TX = {tx}")

    def _set_eye_rise_unit(self, unit: str) -> None:
        """Show the edge in ``unit``: the spin box keeps one value per unit."""
        sp = self.spin_eye_rise
        if self._eye_rise_unit:
            self._eye_rise[self._eye_rise_unit] = float(sp.value())
        self._eye_rise_unit = unit
        sp.blockSignals(True)
        if unit == "UI":
            sp.setDecimals(3)
            sp.setRange(0.0, 2.0)
            sp.setSingleStep(0.05)
            sp.setSuffix(" UI")
        else:
            sp.setDecimals(1)
            sp.setRange(0.0, 2000.0)
            sp.setSingleStep(1.0)
            sp.setSuffix(" ps")
        sp.setValue(float(self._eye_rise.get(unit, 0.0)))
        sp.blockSignals(False)

    def _eye_settings(self) -> correlate.EyeSettings:
        unit = self._eye_rise_unit or "ps"
        rise = dict(self._eye_rise)
        rise[unit] = float(self.spin_eye_rise.value())
        return correlate.EyeSettings(
            csv=self.edit_eye.text().strip(),
            model=self.combo_eye_model.currentData() or "",
            basis=combo_value(self.combo_eye_basis),
            rise_ps=rise["ps"],
            rise_ui=rise["UI"],
            rise_unit=unit,
            rise_def=combo_value(self.combo_eye_rise),
            rx_bw=float(self.spin_eye_rx.value()),
            worst=int(self.spin_eye_worst.value()),
            victims=self.edit_eye_victims.text().strip(),
        )

    def _restore_eye(self) -> None:
        st = correlate.EyeSettings.from_dict(self.project.eye)
        self.edit_eye.setText(st.csv)
        self._fill_eye_models(st.model)
        set_combo(self.combo_eye_basis, st.basis)
        set_combo(self.combo_eye_rise, st.rise_def)
        self._eye_rise = {"ps": st.rise_ps, "UI": st.rise_ui}
        self._eye_rise_unit = ""
        self.combo_eye_rise_unit.blockSignals(True)
        set_combo(self.combo_eye_rise_unit, st.rise_unit)
        self.combo_eye_rise_unit.blockSignals(False)
        self._set_eye_rise_unit(st.rise_unit)
        self.spin_eye_rx.setValue(st.rx_bw)
        self.spin_eye_worst.setValue(st.worst)
        self.edit_eye_victims.setText(st.victims)
        self.eye_result = None
        self.table_eye.setRowCount(0)
        self.lbl_eye.setText("")

    def _browse_eye(self) -> None:
        start = self.edit_eye.text().strip() or os.getcwd()
        path, _ = QtWidgets.QFileDialog.getOpenFileName(
            self, "Eye data", start, "Tables (*.csv *.tsv *.txt);;All files (*)")
        if path:
            self.edit_eye.setText(path)

    def _run_eye(self) -> bool:
        """Read the eye data, correlate, fill the table; False (after saying why) if it cannot."""
        st = self._eye_settings()
        if not st.csv:
            self._browse_eye()
            st = self._eye_settings()
            if not st.csv:
                return False
        if not self._ensure_computed():
            return False
        try:
            rows = correlate.read_eye_csv(st.csv)
        except (OSError, ValueError) as exc:
            self._warn("Eye data", str(exc))
            return False
        self._busy(True)
        try:
            res = correlate.correlate(self.analysis, rows, st)
        except Exception as exc:  # show anything unexpected instead of dying
            self._busy(False)
            self._warn("Eye correlation failed", f"{exc}\n\n{traceback.format_exc()}")
            return False
        self._busy(False)
        self.project.eye = st.to_dict()
        self.eye_result = res
        self._fill_eye_table(res)
        lines = [correlate.matched_line(res, len(rows)) + f"  Driver edge: {st.describe_edge()}."]
        for cmp in res.compares:
            lines += [x.strip() for x in correlate.compare_lines(res, cmp)[:1]]
        for rk in res.rankings:
            text = correlate.ranking_lines(res, rk)
            lines += [x.strip() for x in text[:2]]
        self.lbl_eye.setText("\n".join(lines + res.messages))
        if not res.bits:
            self._warn("Eye correlation", "\n".join(res.messages) or "No eye row matched a bit.")
            return False
        self._status(lines[0])
        return True

    def _fill_eye_table(self, res: correlate.EyeResult) -> None:
        """One row per candidate, strongest the physical way first, then each reading's fit."""
        basis = res.settings.basis
        header = ["Scenario", "Target", "#", "Candidate", "Mechanism", "r", "95 %", "First in",
                  "ρ", "In-byte r", "Per model", "Slope", "Note"]
        rows = []
        # with sets: which set the eye follows, each set's best first
        for cmp in res.compares:
            tl = correlate.TARGET_LABELS[cmp.target]
            order = sorted(cmp.groups, key=lambda g: -cmp.score[g]
                           if math.isfinite(cmp.score.get(g, float("nan"))) else math.inf)
            for i, g in enumerate(order):
                c = cmp.best.get(g)
                if not c:
                    continue
                method, metric = c.split("|", 1)
                win = cmp.win.get(g, float("nan"))
                note = f"set {cmp.verdict}" if g == cmp.top else ""
                rows.append(([f"{cmp.scenario} - sets", tl, str(i + 1),
                              f"{g}: {correlate.cand_label(basis, method, metric)}",
                              correlate.MECH_OF[metric], _f2(cmp.r[g][c]), "",
                              f"{win * 100:.0f} %" if math.isfinite(win) else "",
                              "", "", "", "", note], g == cmp.top, False))
        for rk in res.rankings:
            scen, target = rk.scenario, rk.target
            tl = correlate.TARGET_LABELS[target]
            unit = correlate.TARGET_UNITS[target]
            for i, c in enumerate(rk.order):
                s = res.stat_by_id(scen, target, c)
                win = s.win
                note = "" if s.sign_ok else "opposite to the expected sign"
                if c == rk.top:
                    note = f"top: {rk.verdict}"
                rows.append(([scen, tl, str(i + 1), correlate.cand_label(basis, s.method, s.metric),
                              s.mech, _f2(s.r), f"{_f2(s.r_lo)} … {_f2(s.r_hi)}",
                              f"{win * 100:.0f} %" if math.isfinite(win) else "",
                              _f2(s.rho), _f2(s.r_byte),
                              ", ".join(f"{m} {_f2(v)}" for m, v in s.r_models.items()),
                              f"{_f2(s.slope)} {unit}/dB", note],
                             c == rk.top, not s.sign_ok))
            for m in correlate.METHODS:
                f = res.fit(scen, target, m)
                if f is None:
                    continue
                if not math.isfinite(f.r2):
                    rows.append(([scen, tl, "", f"3-term fit {correlate.METHOD_SHORT[m]}", "", "",
                                  "", "", "", "", "", "", f.note], False, False))
                    continue
                uniq = ", ".join(f"{correlate.MECH_OF[t]} {f.dr2[t]:.2f}" for t in f.terms
                                 if math.isfinite(f.dr2.get(t, float("nan"))))
                note = (f"ΔR² {uniq}" if uniq else "") + (f"; {f.note}" if f.note else "")
                rows.append(([scen, tl, "", f"3-term fit {correlate.METHOD_SHORT[m]}",
                              "best fit" if rk.best_fit == m else "", f"R² {_f2(f.r2)}",
                              f"LOO {correlate.fmt_q2(f.q2)}", "", "", "", "", "", note],
                             False, False))
        t = self.table_eye
        t.clear()
        t.setColumnCount(len(header))
        t.setHorizontalHeaderLabels(header)
        t.setRowCount(len(rows))
        grey = QtGui.QColor("#8a8f99")
        for r, (cells, top, wrong) in enumerate(rows):
            for c, text in enumerate(cells):
                item = QtWidgets.QTableWidgetItem(text)
                if c in (2, 5, 6, 7, 8, 9, 11):
                    item.setTextAlignment(int(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter))
                if top and c in (3, 5, 7):
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                    item.setBackground(QtGui.QColor("#e3ecfa"))
                elif wrong:
                    item.setForeground(grey)
                t.setItem(r, c, item)
        t.resizeColumnsToContents()

    def on_eye_correlate(self) -> None:
        self._run_eye()

    def _eye_default(self, name: str) -> str:
        base = os.path.dirname(self.edit_eye.text().strip()) or os.getcwd()
        return os.path.join(base, name)

    def on_eye_html(self, path: Optional[str] = None) -> None:
        if not self._run_eye():
            return
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Eye correlation report", self._eye_default("chanxt_eye.html"), "HTML (*.html)")
            if not path:
                return
            if not path.lower().endswith(".html"):
                path += ".html"
        models = sorted({b.model for b in self.eye_result.bits})
        meta = [f"Eye data: {self.edit_eye.text().strip()}", "Models: " + ", ".join(models)]
        if self.project.path:
            meta.append(f"Project: {self.project.path}")
        try:
            correlate.write_html(self.eye_result, path, meta=meta)
        except OSError as exc:
            self._warn("Cannot write the report", str(exc))
            return
        self._status(f"wrote {path}")
        if self.check_open.isChecked():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.abspath(path)))

    def on_eye_csv(self, path: Optional[str] = None) -> None:
        if not self._run_eye():
            return
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Eye correlation table", self._eye_default("chanxt_eye.csv"), "CSV (*.csv)")
            if not path:
                return
        try:
            written = correlate.write_csv(self.eye_result, path)
        except OSError as exc:
            self._warn("Cannot write the table", str(exc))
            return
        self._status("wrote " + ", ".join(written))

    def on_eye_values(self, path: Optional[str] = None) -> None:
        """Every victim's IL / RL / PSXT and aggressor parts, with no eye data."""
        st = self._eye_settings()
        if not self._ensure_computed():
            return
        if path is None:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Channel values", self._eye_default("chanxt_values.csv"), "CSV (*.csv)")
            if not path:
                return
        self._busy(True)
        try:
            res = correlate.extract_values(self.analysis, st)
        except Exception as exc:  # show anything unexpected instead of dying
            self._busy(False)
            self._warn("Values failed", f"{exc}\n\n{traceback.format_exc()}")
            return
        self._busy(False)
        self.project.eye = st.to_dict()
        if not res.bits:
            self._warn("Channel values", "\n".join(res.messages) or "No victim.")
            return
        try:
            written = correlate.write_csv(res, path)
            written += (correlate.write_html(res, os.path.splitext(path)[0] + ".html",
                                             meta=["Channel values (no eye data)", "Models: "
                                                   + ", ".join(sorted({b.model for b in res.bits}))]
                                             + ([f"Project: {self.project.path}"]
                                                if self.project.path else [])),)
        except OSError as exc:
            self._warn("Cannot write the table", str(exc))
            return
        line = (f"{len(res.bits)} victim(s), {sum(len(b.xt) for b in res.bits)} aggressor "
                f"entries - wrote " + ", ".join(written))
        self.lbl_eye.setText("\n".join([line] + res.messages))
        self._status(line)

    # ==================================================================
    # refresh
    # ==================================================================

    def refresh_all(self) -> None:
        self._fill_scope_combos()
        self._fill_eye_models()
        self._fill_model_list()
        self._fill_nets_tab()
        self._fill_dir_tab()
        self._fill_term_tab()
        self.tdr_panel.refresh()
        self.sbr_panel.refresh()


# ======================================================================
# dialogs
# ======================================================================


class PortMapDialog(QtWidgets.QDialog):
    """Which net and side each port is.

    Port names usually say it (DQ0_SoC); this is for the files whose names do
    not, and for fixing the odd port by hand.
    """

    def __init__(self, main: MainWindow, model_index: int = 0) -> None:
        super().__init__(main)
        self.setWindowTitle("Port mapping")
        self.resize(1100, 760)
        self.main = main
        self.project = main.project
        self._loading = False
        lay = QtWidgets.QVBoxLayout(self)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Model"))
        self.combo_model = QtWidgets.QComboBox()
        self.combo_model.addItems([m.alias for m in self.project.models])
        self.combo_model.setCurrentIndex(model_index)
        row.addWidget(self.combo_model)
        self.lbl_info = hint("")
        row.addWidget(self.lbl_info, 1)
        lay.addLayout(row)

        box = QtWidgets.QGroupBox("Port name -> net + side")
        g = QtWidgets.QGridLayout(box)
        self.combo_rule = combo([t for _, t in NAME_RULE_CHOICES], "auto",
                                data=[k for k, _ in NAME_RULE_CHOICES])
        self.edit_regex = QtWidgets.QLineEdit()
        self.edit_regex.setPlaceholderText(r"^(?P<net>.+)_(?P<loc>[^_]+)$")
        self.edit_alias = QtWidgets.QLineEdit(
            ", ".join(f"{k}={v}" for k, v in self.project.loc_alias.items()))
        self.edit_alias.setPlaceholderText("U1=SoC, U2=DRAM   (rename raw side tokens)")
        self.btn_remap = QtWidgets.QPushButton("Re-map this model from port names")
        self.btn_remap_all = QtWidgets.QPushButton("Re-map all models")
        g.addWidget(QtWidgets.QLabel("Rule"), 0, 0)
        g.addWidget(self.combo_rule, 0, 1, 1, 3)
        g.addWidget(QtWidgets.QLabel("Regex"), 1, 0)
        g.addWidget(self.edit_regex, 1, 1, 1, 3)
        g.addWidget(QtWidgets.QLabel("Side alias"), 2, 0)
        g.addWidget(self.edit_alias, 2, 1, 1, 3)
        g.addWidget(self.btn_remap, 3, 1)
        g.addWidget(self.btn_remap_all, 3, 2)
        lay.addWidget(box)

        box = QtWidgets.QGroupBox("No usable names? Fill by port position")
        h = QtWidgets.QHBoxLayout(box)
        self.combo_layout = combo(["Ports 1..N/2 = A, rest = B", "Odd ports = A, even = B"],
                                  "halves", data=["halves", "alternate"])
        self.edit_a = QtWidgets.QLineEdit("SoC")
        self.edit_b = QtWidgets.QLineEdit("DRAM")
        for e in (self.edit_a, self.edit_b):
            e.setMaximumWidth(90)
        self.btn_sides = QtWidgets.QPushButton("Set sides")
        self.btn_paste = QtWidgets.QPushButton("Paste net names...")
        for wid in (self.combo_layout, QtWidgets.QLabel("A"), self.edit_a, QtWidgets.QLabel("B"),
                    self.edit_b, self.btn_sides, self.btn_paste):
            h.addWidget(wid)
        h.addStretch(1)
        lay.addWidget(box)

        split = QtWidgets.QHBoxLayout()
        self.table = QtWidgets.QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["#", "Port name", "Net", "Side", "Role"])
        self.table.verticalHeader().setVisible(False)
        self.table.horizontalHeader().setStretchLastSection(True)
        for c, wdt in enumerate((40, 220, 160, 100)):
            self.table.setColumnWidth(c, wdt)
        split.addWidget(self.table, 3)
        side = QtWidgets.QVBoxLayout()
        side.addWidget(QtWidgets.QLabel("<b>Side order</b> (drag)"))
        self.list_sides = QtWidgets.QListWidget()
        self.list_sides.setDragDropMode(QtWidgets.QAbstractItemView.InternalMove)
        self.list_sides.setMaximumHeight(160)
        side.addWidget(self.list_sides)
        side.addWidget(hint("Basic IL runs from the first side to the later ones; tables and "
                            "new scenarios use this order too."))
        side.addStretch(1)
        split.addLayout(side, 1)
        lay.addLayout(split, 1)
        lay.addWidget(hint("Net and Side are editable. Termination ports need no net or side."))

        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        bb.rejected.connect(self.reject)
        bb.accepted.connect(self.accept)
        lay.addWidget(bb)

        self.combo_model.currentIndexChanged.connect(self.fill)
        self.combo_rule.currentIndexChanged.connect(self._on_rule)
        self.btn_remap.clicked.connect(lambda: self.remap(False))
        self.btn_remap_all.clicked.connect(lambda: self.remap(True))
        self.btn_sides.clicked.connect(self.set_sides)
        self.btn_paste.clicked.connect(self.paste_nets)
        self.table.itemChanged.connect(self._on_edit)
        for sig in (self.list_sides.model().rowsMoved, self.list_sides.model().rowsRemoved):
            sig.connect(lambda *a: QtCore.QTimer.singleShot(0, self._on_sides_moved))
        self.fill()

    def _spec(self):
        i = self.combo_model.currentIndex()
        return self.project.models[i] if 0 <= i < len(self.project.models) else None

    def fill(self, *_args) -> None:
        spec = self._spec()
        self._loading = True
        self.table.setRowCount(0)
        if spec is None:
            self._loading = False
            return
        net = self.main.networks.get(spec.alias)
        set_combo(self.combo_rule, spec.name_rule)
        self.combo_rule.setItemText(0, "Auto-detect")
        if spec.name_rule == "custom":
            regex = spec.name_regex
        elif spec.name_rule == "auto" and spec.combined:
            regex = ""
            self.combo_rule.setItemText(0, "Auto - from the parts (each port keeps its part's "
                                           "side; a connected path takes the last part's net name)")
        elif spec.name_rule == "auto" and net is not None:
            found, regex = auto_regex(net.port_names)
            self.combo_rule.setItemText(0, f"Auto-detect (found {found})")
        else:
            regex = NAME_RULES.get(spec.name_rule, "")
        self.edit_regex.setText(regex)
        self.edit_regex.setReadOnly(spec.name_rule != "custom")
        self.lbl_info.setText(net.describe() if net else "file not loaded")
        names = net.port_names if net else [f"P{i + 1}" for i in range(len(spec.ports))]
        self.table.setRowCount(len(spec.ports))
        for i, pm in enumerate(spec.ports):
            self.table.setItem(i, 0, ro_item(str(i + 1)))
            self.table.setItem(i, 1, ro_item(names[i] if i < len(names) else ""))
            self.table.setItem(i, 2, QtWidgets.QTableWidgetItem(pm.net))
            self.table.setItem(i, 3, QtWidgets.QTableWidgetItem(pm.loc))
            self._fill_role(i, pm)
        self.list_sides.clear()
        for loc in self.project.locations:
            self.list_sides.addItem(loc)
        self._loading = False

    def _fill_role(self, i: int, pm) -> None:
        spec = self._spec()
        role = self.project.role_of_port(self.table.item(i, 1).text(), spec.alias if spec else "")
        it = ro_item(ROLE_LABELS[role])
        if role == ROLE_SIGNAL and not (pm.net and pm.loc):
            it.setBackground(BAD)
            it.setToolTip("A signal port needs a side")
        self.table.setItem(i, 4, it)

    def _on_edit(self, item) -> None:
        if self._loading or item.column() not in (2, 3):
            return
        spec = self._spec()
        if spec is None or item.row() >= len(spec.ports):
            return
        pm = spec.ports[item.row()]
        if item.column() == 2:
            pm.net = item.text().strip()
        else:
            pm.loc = item.text().strip()
        self.project.sync_locations()
        self._loading = True
        self._fill_role(item.row(), pm)
        self._loading = False

    def _on_rule(self, *_args) -> None:
        rule = combo_value(self.combo_rule)
        if rule in NAME_RULES:
            self.edit_regex.setText(NAME_RULES[rule])
        self.edit_regex.setReadOnly(rule != "custom")

    def _parse_alias(self) -> None:
        alias = {}
        for part in self.edit_alias.text().replace(";", ",").split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                if k.strip() and v.strip():
                    alias[k.strip()] = v.strip()
        self.project.loc_alias = alias

    def remap(self, all_models: bool) -> None:
        self._parse_alias()
        rule = combo_value(self.combo_rule)
        targets = self.project.models if all_models else [m for m in [self._spec()] if m]
        for spec in targets:
            net = self.main.networks.get(spec.alias)
            if net is None:
                continue
            spec.name_rule = rule
            spec.name_regex = self.edit_regex.text().strip() if rule == "custom" else ""
            try:
                map_ports(spec, net, self.project.loc_alias, self.project, self.main.networks)
            except Exception as exc:  # a bad custom regex
                self.main._warn("Cannot apply the rule", str(exc))
                return
        # connected models built from a re-mapped part follow it
        for m in self.project.models:
            if m.combined and m.name_rule == "auto" and m.alias in self.main.networks and \
                    any(t.alias in m.parts for t in targets):
                map_ports(m, self.main.networks[m.alias], self.project.loc_alias, self.project,
                          self.main.networks)
        self.project.sync_locations()
        self.fill()

    def set_sides(self) -> None:
        spec = self._spec()
        a, b = self.edit_a.text().strip(), self.edit_b.text().strip()
        if spec is None or not a or not b or a == b:
            self.main._warn("Sides", "Give two different side names.")
            return
        for pm, loc in zip(spec.ports, positional_locations(len(spec.ports),
                                                            combo_value(self.combo_layout), a, b)):
            pm.loc = loc
        self.project.sync_locations()
        self.fill()

    def paste_nets(self) -> None:
        spec = self._spec()
        if spec is None:
            return
        n = len(spec.ports)
        dlg = QtWidgets.QDialog(self)
        dlg.setWindowTitle("Paste net names")
        v = QtWidgets.QVBoxLayout(dlg)
        v.addWidget(QtWidgets.QLabel(
            f"One net per line, in port order: {n} names (one per port) or {n // 2} names "
            "(given to both ends, using the position layout chosen above)."))
        text = QtWidgets.QPlainTextEdit()
        v.addWidget(text)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel)
        bb.accepted.connect(dlg.accept)
        bb.rejected.connect(dlg.reject)
        v.addWidget(bb)
        dlg.resize(420, 500)
        if _exec(dlg) != QtWidgets.QDialog.Accepted:
            return
        self.apply_nets(text.toPlainText().splitlines())

    def apply_nets(self, lines: List[str]) -> None:
        spec = self._spec()
        try:
            nets = positional_nets(len(spec.ports), combo_value(self.combo_layout), lines)
        except ValueError as exc:
            self.main._warn("Paste net names", str(exc))
            return
        for pm, net in zip(spec.ports, nets):
            pm.net = net
        self.project.sync_locations()
        self.fill()

    def _on_sides_moved(self, *_args) -> None:
        if self._loading:
            return
        order = [self.list_sides.item(i).text() for i in range(self.list_sides.count())]
        if sorted(order) == sorted(self.project.locations) and order != self.project.locations:
            self.project.locations = order


class OrderedPortList(QtWidgets.QWidget):
    """One model's ports to connect from, remembering the order they were picked.

    Shift-click picks a run in the direction it was dragged (the clicked row
    last), Ctrl-click appends, *Select matches* takes the search hits in file
    order.  :meth:`ordered` is that order.
    """

    selection_changed = Signal()

    def __init__(self, title: str, parent=None) -> None:
        super().__init__(parent)
        lay = QtWidgets.QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel(f"<b>{title}</b>"))
        self.combo_model = QtWidgets.QComboBox()
        self.combo_model.setMinimumWidth(140)
        row.addWidget(self.combo_model, 1)
        lay.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.edit = QtWidgets.QLineEdit()
        self.edit.setPlaceholderText("search: dq     *_bga_*     re:^DQ\\d+")
        self.edit.setToolTip("Part of a port name, a glob or re:regex. Enter selects every match "
                             "(in file order).")
        row.addWidget(self.edit, 1)
        self.btn_select = small_button("Select matches")
        self.btn_add = small_button("Add matches", "Append the matches to the picked ports")
        self.btn_clear = small_button("Clear")
        for b in (self.btn_select, self.btn_add, self.btn_clear):
            row.addWidget(b)
        lay.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["#", "Port", "Net", "Side"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        for c, w in enumerate((40, 220, 120)):
            self.table.setColumnWidth(c, w)
        lay.addWidget(self.table, 1)
        self.lbl = QtWidgets.QLabel("")
        self.lbl.setStyleSheet(HINT_STYLE)
        lay.addWidget(self.lbl)
        self.rows: List[str] = []
        self.hidden: set = set()
        self.order: List[str] = []
        self.btn_select.clicked.connect(lambda: self.select_matches(add=False))
        self.btn_add.clicked.connect(lambda: self.select_matches(add=True))
        self.edit.returnPressed.connect(lambda: self.select_matches(add=False))
        self.btn_clear.clicked.connect(self.clear)
        self.edit.textChanged.connect(self._refilter)
        self.table.itemSelectionChanged.connect(self._on_selection)

    def set_ports(self, rows, hidden=()) -> None:
        """``rows``: (port, net, side) in file order; ``hidden`` ports are not shown."""
        t = self.table
        t.blockSignals(True)
        t.clearSelection()
        t.clearContents()
        t.setRowCount(len(rows))
        self.rows = [r[0] for r in rows]
        for r, (port, net, side) in enumerate(rows):
            for c, text in enumerate(("", port, net, side)):
                t.setItem(r, c, ro_item(text))
        t.blockSignals(False)
        self.order = []
        self.set_hidden(hidden)

    def set_hidden(self, hidden) -> None:
        self.hidden = set(hidden)
        self._refilter()

    def _refilter(self, *_args) -> None:
        for r, port in enumerate(self.rows):
            self.table.setRowHidden(r, port in self.hidden)
        self._on_selection()

    def matches(self) -> List[str]:
        if not self.edit.text().strip():
            return []
        match = find_matcher(self.edit.text())
        return [p for p in self.rows if p not in self.hidden and match(p)]

    def select_ports(self, ports: Sequence[str]) -> None:
        """Pick ``ports`` in this order."""
        want = [p for p in ports if p in self.rows and p not in self.hidden]
        t = self.table
        t.blockSignals(True)
        t.clearSelection()
        mode = t.selectionMode()
        t.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
        for p in want:
            t.selectRow(self.rows.index(p))
        t.setSelectionMode(mode)
        t.blockSignals(False)
        self.order = list(dict.fromkeys(want))
        self._on_selection()

    def select_matches(self, add: bool = False) -> None:
        found = self.matches()
        self.select_ports((self.ordered() if add else []) + [p for p in found if not add
                                                             or p not in self.ordered()])

    def clear(self) -> None:
        self.select_ports([])

    def ordered(self) -> List[str]:
        return [p for p in self.order if p not in self.hidden]

    def _on_selection(self) -> None:
        t = self.table
        sel = sorted({i.row() for i in t.selectedIndexes()})
        names = {self.rows[r] for r in sel if r < len(self.rows)}
        self.order = [p for p in self.order if p in names]
        known = set(self.order)
        added = [r for r in sel if self.rows[r] not in known]
        cur = t.currentRow()
        if cur < 0:
            cur = added[-1] if added else 0
        # the rows of a Shift run nearest the anchor first, the clicked row last
        added.sort(key=lambda r: -abs(r - cur))
        self.order += [self.rows[r] for r in added]
        pos = {p: i for i, p in enumerate(self.ordered(), 1)}
        t.blockSignals(True)
        for r, port in enumerate(self.rows):
            it = t.item(r, 0)
            if it is not None:
                it.setText(str(pos[port]) if port in pos else "")
        t.blockSignals(False)
        shown = len(self.rows) - len(self.hidden & set(self.rows))
        text = f"{len(pos)} picked of {shown} port(s)"
        if self.hidden:
            text += f"   ·   {len(self.hidden & set(self.rows))} connected port(s) hidden"
        self.lbl.setText(text)
        self.selection_changed.emit()


class ConnectDialog(QtWidgets.QDialog):
    """Connect models (package + board ...) port to port into one model.

    Pick ports on the left and on the right in the order they should pair
    (Shift runs, Ctrl clicks or search) and press *Add connection*; or let
    *Auto-match* pair the same net on two chosen sides.  The connections list
    is edited freely before OK builds the model.
    """

    def __init__(self, main: "MainWindow", spec=None) -> None:
        super().__init__(main)
        self.main = main
        self.project = main.project
        self.spec = spec
        self.setWindowTitle("Connect models" if spec is None else f"Connections of {spec.alias}")
        self.resize(1300, 860)
        self.links: List[List[str]] = [list(x) for x in spec.links] if spec else []
        self.notes: Dict[tuple, tuple] = {}  # link -> (auto-match score, tie)
        self.result_spec = None
        lay = QtWidgets.QVBoxLayout(self)

        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Name"))
        self.edit_name = QtWidgets.QLineEdit(spec.alias if spec else self._default_name())
        self.edit_name.setMaximumWidth(260)
        row.addWidget(self.edit_name)
        row.addSpacing(20)
        row.addWidget(QtWidgets.QLabel("Parts"))
        self.list_parts = QtWidgets.QListWidget()
        self.list_parts.setFlow(QtWidgets.QListView.LeftToRight)
        self.list_parts.setMaximumHeight(46)
        row.addWidget(self.list_parts, 1)
        lay.addLayout(row)
        lay.addWidget(hint("Tick the models to connect. The first ticked one sets the frequency "
                           "points (the others are interpolated onto them inside the range all "
                           "files cover) and the reference impedance (the others are "
                           "re-referenced). Ports left unconnected stay as ports of the new "
                           "model, with their names."))

        split = QtWidgets.QSplitter(QtCore.Qt.Horizontal)
        self.side = []
        for title in ("A", "B"):
            box = QtWidgets.QWidget()
            v = QtWidgets.QVBoxLayout(box)
            v.setContentsMargins(0, 0, 0, 0)
            pl = OrderedPortList(title)
            v.addWidget(pl, 1)
            r = QtWidgets.QHBoxLayout()
            r.addWidget(QtWidgets.QLabel("Auto-match side"))
            sc = QtWidgets.QComboBox()
            sc.setMinimumWidth(100)
            r.addWidget(sc)
            r.addStretch(1)
            v.addLayout(r)
            split.addWidget(box)
            self.side.append((pl, sc))
        lay.addWidget(split, 3)

        row = QtWidgets.QHBoxLayout()
        self.btn_add = QtWidgets.QPushButton("Add connection  (A ↔ B, in pick order)")
        self.btn_auto = QtWidgets.QPushButton("Auto-match: same net, side A ↔ side B")
        self.check_similar = QtWidgets.QCheckBox("Similar net names too")
        self.check_similar.setChecked(True)
        self.check_similar.setToolTip(
            "Also pair nets spelled differently: swckb0 = lp5x_wck0_n, pwck/nwck = wck_t/wck_c,\n"
            "dqs_t0 = DQS0_T, clk = ck, cha_dq3 = DQ3_A. Same index and same leg (t/c, p/n, b)\n"
            "are required. These rows are marked 'similar' - check them.")
        self.check_hide = QtWidgets.QCheckBox("Hide connected ports")
        self.check_hide.setChecked(True)
        self.lbl_pick = hint("")
        row.addWidget(self.btn_add)
        row.addWidget(self.btn_auto)
        row.addWidget(self.check_similar)
        row.addWidget(self.check_hide)
        row.addWidget(self.lbl_pick, 1)
        lay.addLayout(row)

        lay.addWidget(QtWidgets.QLabel("<b>Connections</b>"))
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["#", "Model A", "Port A", "Model B", "Port B",
                                              "Match"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QtWidgets.QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.horizontalHeader().setStretchLastSection(True)
        for c, w in enumerate((40, 120, 240, 120, 240)):
            self.table.setColumnWidth(c, w)
        lay.addWidget(self.table, 2)
        row = QtWidgets.QHBoxLayout()
        self.btn_remove = small_button("Remove selected", "Delete key does the same")
        self.btn_clear = small_button("Clear all")
        self.btn_preview = small_button("Preview diagram...", "Draw the parts with these connections")
        self.lbl_links = hint("")
        row.addWidget(self.btn_remove)
        row.addWidget(self.btn_clear)
        row.addWidget(self.btn_preview)
        row.addWidget(self.lbl_links, 1)
        lay.addLayout(row)

        row = QtWidgets.QHBoxLayout()
        self.check_parts_off = QtWidgets.QCheckBox("Stop analysing the parts on their own")
        self.check_parts_off.setChecked(spec is None)
        self.check_parts_off.setToolTip("The parts stay loaded (the new model needs them) but "
                                        "drop out of tabs 1-5. 'Analyse this model' on tab 1 "
                                        "turns one back on.")
        row.addWidget(self.check_parts_off)
        row.addStretch(1)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Ok
                                        | QtWidgets.QDialogButtonBox.Cancel)
        bb.button(QtWidgets.QDialogButtonBox.Ok).setText("Connect" if spec is None else "Update")
        row.addWidget(bb)
        lay.addLayout(row)

        self._fill_parts()
        for k, (pl, sc) in enumerate(self.side):
            pl.combo_model.currentIndexChanged.connect(lambda _i, k=k: self._fill_side(k))
            pl.selection_changed.connect(self._update_pick)
        self.list_parts.itemChanged.connect(lambda *_: self._parts_changed())
        self.btn_add.clicked.connect(self.add_connection)
        self.btn_auto.clicked.connect(self.auto_match)
        self.check_hide.toggled.connect(lambda *_: self._apply_hidden())
        self.btn_remove.clicked.connect(self.remove_selected)
        self.btn_clear.clicked.connect(self.clear_links)
        self.btn_preview.clicked.connect(self.preview)
        QtWidgets.QShortcut(QtGui.QKeySequence(QtCore.Qt.Key_Delete), self.table,
                            activated=self.remove_selected)
        bb.accepted.connect(self.on_ok)
        bb.rejected.connect(self.reject)
        self._parts_changed()
        self._fill_links()

    # -- parts ------------------------------------------------------------

    def _default_name(self) -> str:
        taken = {m.alias for m in self.project.models}
        n, name = 1, "connected"
        while name in taken:
            n += 1
            name = f"connected_{n}"
        return name

    def _eligible(self) -> List[str]:
        """Models that can be parts: loaded, and not built from this model."""
        me = self.spec.alias if self.spec else None

        def uses_me(alias, seen=()):
            m = next((x for x in self.project.models if x.alias == alias), None)
            if m is None or alias in seen:
                return False
            return me in m.parts or any(uses_me(a, seen + (alias,)) for a in m.parts)

        return [m.alias for m in self.project.models
                if m.alias != me and m.alias in self.main.networks
                and not (me and uses_me(m.alias))]

    def _fill_parts(self) -> None:
        chosen = set(self.spec.parts) if self.spec else set()
        eligible = self._eligible()
        if self.spec is None and len(eligible) == 2:
            chosen = set(eligible)
        self.list_parts.blockSignals(True)
        self.list_parts.clear()
        order = (list(self.spec.parts) if self.spec else []) + [a for a in eligible
                                                                 if not self.spec or a not in self.spec.parts]
        for alias in order:
            if alias not in eligible:
                continue
            it = QtWidgets.QListWidgetItem(alias)
            it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
            it.setCheckState(QtCore.Qt.Checked if alias in chosen else QtCore.Qt.Unchecked)
            self.list_parts.addItem(it)
        self.list_parts.blockSignals(False)

    def parts(self) -> List[str]:
        out = []
        for i in range(self.list_parts.count()):
            it = self.list_parts.item(i)
            if it.checkState() == QtCore.Qt.Checked:
                out.append(it.text())
        return out

    def _parts_changed(self) -> None:
        parts = self.parts()
        for k, (pl, _) in enumerate(self.side):
            cur = pl.combo_model.currentText()
            pl.combo_model.blockSignals(True)
            pl.combo_model.clear()
            pl.combo_model.addItems(parts)
            if cur in parts:
                pl.combo_model.setCurrentText(cur)
            elif len(parts) > k:
                pl.combo_model.setCurrentIndex(k)
            pl.combo_model.blockSignals(False)
            self._fill_side(k)
        self._update_pick()

    def _model(self, alias: str):
        return next((m for m in self.project.models if m.alias == alias), None)

    def _port_rows(self, alias: str):
        spec, net = self._model(alias), self.main.networks.get(alias)
        if spec is None or net is None:
            return []
        rows = []
        for i, name in enumerate(net.port_names):
            pm = spec.ports[i] if i < len(spec.ports) else None
            rows.append((name, pm.net if pm else "", pm.loc if pm else ""))
        return rows

    def _fill_side(self, k: int) -> None:
        pl, sc = self.side[k]
        alias = pl.combo_model.currentText()
        rows = self._port_rows(alias)
        pl.set_ports(rows, self._connected(alias) if self.check_hide.isChecked() else ())
        sides = []
        for _, _, side in rows:
            if side and side not in sides:
                sides.append(side)
        cur = sc.currentText()
        sc.clear()
        sc.addItems(sides)
        if cur in sides:
            sc.setCurrentText(cur)
        elif sides:
            sc.setCurrentIndex(len(sides) - 1 if k == 0 else 0)

    # -- connections ------------------------------------------------------

    def _connected(self, alias: str) -> set:
        out = set()
        for a, pa, b, pb in self.links:
            if a == alias:
                out.add(pa)
            if b == alias:
                out.add(pb)
        return out

    def _apply_hidden(self) -> None:
        for pl, _ in self.side:
            alias = pl.combo_model.currentText()
            pl.set_hidden(self._connected(alias) if self.check_hide.isChecked() else ())

    def _update_pick(self) -> None:
        (la, _), (lb, _) = self.side
        na, nb = len(la.ordered()), len(lb.ordered())
        same = la.combo_model.currentText() == lb.combo_model.currentText()
        text = f"A: {na} picked   B: {nb} picked"
        if na != nb:
            text += "   - pick the same number on both sides"
        if same and la.combo_model.currentText():
            text += "   - A and B show the same model"
        self.lbl_pick.setText(text)
        self.btn_add.setEnabled(na > 0 and na == nb)

    def _add_pairs(self, a: str, b: str, pairs) -> int:
        used = {(x, px) for x, px, _, _ in self.links} | {(y, py) for _, _, y, py in self.links}
        n = 0
        for pa, pb in pairs:
            if (a, pa) in used or (b, pb) in used or (a, pa) == (b, pb):
                continue
            self.links.append([a, pa, b, pb])
            used |= {(a, pa), (b, pb)}
            n += 1
        return n

    def add_connection(self) -> None:
        (la, _), (lb, _) = self.side
        pa, pb = la.ordered(), lb.ordered()
        if not pa or len(pa) != len(pb):
            self.main._status("pick the same number of ports on A and B")
            return
        a, b = la.combo_model.currentText(), lb.combo_model.currentText()
        n = self._add_pairs(a, b, list(zip(pa, pb)))
        skipped = len(pa) - n
        la.clear()
        lb.clear()
        self._fill_links()
        self._apply_hidden()
        self.lbl_links.setText(f"added {n} connection(s)"
                               + (f", {skipped} skipped (port already connected)" if skipped else ""))

    def auto_match(self) -> None:
        from ..connect import match_pairs

        (la, sa), (lb, sb) = self.side
        a, b = la.combo_model.currentText(), lb.combo_model.currentText()
        if not a or not b or a == b:
            self.main._status("choose two different models for A and B")
            return
        free_a, free_b = self._connected(a), self._connected(b)
        rows_a = [r for r in self._port_rows(a) if r[0] not in free_a]
        rows_b = [r for r in self._port_rows(b) if r[0] not in free_b]
        found = match_pairs(rows_a, sa.currentText(), rows_b, sb.currentText(),
                            similar=self.check_similar.isChecked())
        before = len(self.links)
        self._add_pairs(a, b, [(pa, pb) for pa, pb, _, _ in found])
        for pa, pb, score, tie in found:
            self.notes[(a, pa, b, pb)] = (score, tie)
        added = self.links[before:]
        sim = sum(1 for x in added if self.notes.get(tuple(x), (1.0, False))[0] < 1.0)
        ties = sum(1 for x in added if self.notes.get(tuple(x), (1.0, False))[1])
        self._fill_links()
        self._apply_hidden()
        text = (f"auto-match {sa.currentText()} ↔ {sb.currentText()}: {len(added)} connection(s) "
                f"added, {len(added) - sim} exact, {sim} similar")
        if ties:
            text += f" ({ties} had an equally good alternative - check the red rows)"
        elif sim:
            text += " - check the yellow rows"
        self.lbl_links.setText(text)

    def remove_selected(self) -> None:
        rows = sorted({i.row() for i in self.table.selectedIndexes()}, reverse=True)
        for r in rows:
            if r < len(self.links):
                del self.links[r]
        self._fill_links()
        self._apply_hidden()
        if rows:
            self.lbl_links.setText(f"removed {len(rows)} connection(s)")

    def preview(self) -> None:
        parts = self.parts()
        if not parts:
            self.main._status("tick the models to connect first")
            return
        name = self.edit_name.text().strip() or "connected"
        _exec(DiagramDialog(self.main, name, parts=parts, links=[list(x) for x in self.links]))

    def clear_links(self) -> None:
        self.links = []
        self._fill_links()
        self._apply_hidden()

    def _fill_links(self) -> None:
        t = self.table
        t.setRowCount(len(self.links))
        for r, link in enumerate(self.links):
            note = self.notes.get(tuple(link))
            if note is None:
                match, tint = "manual", None
            elif note[0] >= 1.0:
                match, tint = "exact net name", None
            else:
                match = f"similar {note[0]:.2f}" + ("  · tie, check" if note[1] else "")
                tint = QtGui.QColor("#f9d6d3") if note[1] else QtGui.QColor("#fbf0c8")
            for c, text in enumerate([str(r + 1)] + list(link) + [match]):
                it = ro_item(text)
                if tint is not None:
                    it.setBackground(tint)
                t.setItem(r, c, it)
        self.lbl_links.setText(f"{len(self.links)} connection(s)")

    # -- OK -------------------------------------------------------------

    def on_ok(self) -> None:
        from ..workflow import add_combined

        name = self.edit_name.text().strip()
        parts = self.parts()
        if not name:
            self.main._warn("Connect", "Give the new model a name.")
            return
        if any(m.alias == name and m is not self.spec for m in self.project.models):
            self.main._warn("Connect", f"{name} is already used.")
            return
        if len(parts) < 2:
            self.main._warn("Connect", "Tick at least two models as parts.")
            return
        stray = sorted({x for a, _, b, _ in self.links for x in (a, b) if x not in parts})
        if stray:
            self.main._warn("Connect", "Connections use model(s) that are not ticked: "
                            + ", ".join(stray))
            return
        if not self.links:
            self.main._warn("Connect", "Add at least one connection.")
            return
        self.main._busy(True)
        try:
            spec, net, report = add_combined(self.project, self.main.networks, name, parts,
                                             self.links, spec=self.spec)
        except (ValueError, np.linalg.LinAlgError) as exc:
            self.main._busy(False)
            self.main._warn("Cannot connect", str(exc))
            return
        self.main._busy(False)
        if self.check_parts_off.isChecked():
            for m in self.project.models:
                if m.alias in parts:
                    m.analyse = False
        self.result_spec = spec
        self.report = report
        self.accept()


class SpiceWait:
    """A panel's SPICE run: each deck's command started in turn (a queue submit
    returns long before the simulation ends), the decks' outputs read every 2 s in
    the background until each one finishes, fails, or the wait is given up.

    The panel gives ``settings()`` (``command``, ``cpu``, ``timeout_min``),
    ``_log``, ``_add(curves)``, ``btn_run`` / ``btn_stop``, and calls
    :meth:`_init_spice` with its engine module (``read_deck_status``,
    ``LAUNCHER_LOG``)."""

    def _init_spice(self, mod) -> None:
        self._spice_mod = mod
        self._procs: List[object] = []
        self._exited: set = set()  # decks whose launcher has exited
        self._cache: dict = {}  # output file -> parsed (only re-read when it changes)
        self._changed: Dict[str, tuple] = {}  # deck -> (output signature, when it last changed)
        self._quiet_noted: set = set()  # decks that already got the "still waiting" note
        self._job = None  # the background read in flight
        self._pool = None
        self._out_shown = 0.0
        self._queue: List[object] = []
        self._pending: List[tuple] = []  # (deck, launched at)
        self._started = 0.0
        self._timer = QtCore.QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._poll)

    def _start_decks(self, decks) -> None:
        import time

        if not decks:
            return
        self._queue = list(decks)
        self._pending = []
        self._exited, self._changed, self._job = set(), {}, None
        self._quiet_noted = set()
        self._started = time.time()
        self.btn_run.setEnabled(False)
        self.btn_stop.setEnabled(True)
        self._launch_next()
        self._timer.start()

    def _launch_next(self) -> None:
        import shlex
        import time

        if not self._queue:
            return
        deck = self._queue.pop(0)
        st = self.settings()
        folder = os.path.dirname(deck.path)
        text = st.command.format(deck=os.path.basename(deck.path), deck_abs=deck.path,
                                 cpu=st.cpu, dir=folder)
        argv = shlex.split(text)
        self._pending.append((deck, time.time()))
        if not argv:
            self._log("the run command is empty")
            return
        proc = QtCore.QProcess(self)
        proc.setWorkingDirectory(folder)
        proc.setProcessChannelMode(QtCore.QProcess.MergedChannels)
        out_path = os.path.join(folder, self._spice_mod.LAUNCHER_LOG)
        proc.readyReadStandardOutput.connect(lambda p=proc, o=out_path: self._launcher_output(p, o))
        proc.finished.connect(lambda *_a, d=deck: self._launcher_done(d, "exited"))
        proc.errorOccurred.connect(
            lambda err, d=deck: self._launcher_done(d, f"could not run {argv[0]!r}")
            if err == QtCore.QProcess.FailedToStart else None)
        self._procs.append(proc)
        self._log(f"$ {text}   (in {folder})")
        proc.start(argv[0], argv[1:])

    def _launcher_output(self, proc, out_path: str) -> None:
        """Keep the launcher's whole output in a file; show only its latest line."""
        import time

        data = bytes(proc.readAllStandardOutput())
        try:
            with open(out_path, "ab") as fh:
                fh.write(data)
        except OSError:
            pass
        now = time.time()
        if now - self._out_shown > 0.5:
            last = data.decode(errors="replace").strip().splitlines()
            if last:
                self._log("launcher: " + last[-1][:200])
            self._out_shown = now

    def _launcher_done(self, deck, how: str) -> None:
        if deck.path in self._exited:
            return
        self._exited.add(deck.path)
        self._log(f"launcher {how}: {deck.path}")
        self._launch_next()

    #: a deck whose outputs do not change this long gets one "still waiting" note
    #: in the log - the wait itself only ends on a finish line, complete curves,
    #: a failure line, the time limit or Stop waiting (a quiet run is not a finished one)
    QUIET_S = 600.0

    def _poll(self) -> None:
        """Every 2 s: read the decks' outputs in the background, never in the window's thread."""
        import time
        from concurrent.futures import ThreadPoolExecutor

        if self._job is not None:
            if not self._job.done():
                return  # still reading: do not stack reads up
            try:
                results = self._job.result()
            except Exception as exc:  # report and keep waiting
                self._log(f"reading the results failed: {exc}")
                results = []
            self._job = None
            self._take(results)
        st = self.settings()
        if not self._pending and not self._queue:
            self._finish("all decks done")
            return
        if st.timeout_min and time.time() - self._started > st.timeout_min * 60:
            self._finish("gave up waiting")
            return
        if self._pending:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=1)
            jobs = list(self._pending)
            cache = self._cache
            mod = self._spice_mod
            self._job = self._pool.submit(
                lambda: [(d, since, mod.read_deck_status(d, st, since, cache)) for d, since in jobs])

    def _take(self, results) -> None:
        import time

        now = time.time()
        done_paths = set()
        noted = self._quiet_noted
        for deck, since, status in results:
            if status.failed:
                self._add(status.curves)
                self._log(f"{deck.path}: the simulator reports the run FAILED "
                          f"(aborted / terminated) - see its log. {len(status.curves)} of "
                          f"{len(deck.probes)} curve(s) read. {self._seen_text(status)}")
                done_paths.add(deck.path)
                continue
            # finished only once its files held still for one poll (a .pt0 still
            # being written must not be read half-way)
            prev = self._changed.get(deck.path, (None, now))[0]
            if status.done and status.signature != prev:
                self._changed[deck.path] = (status.signature, now)
                continue
            if status.done:
                self._add(status.curves)
                missing = len(deck.probes) - len(status.curves)
                self._log(f"{deck.path}: {len(status.curves)} curve(s) from "
                          f"{', '.join(os.path.basename(f) for f in status.files) or 'no listing'}"
                          + (f" - {missing} probe(s) missing: {self._seen_text(status)}" if missing else ""))
                done_paths.add(deck.path)
                continue
            sig, when = self._changed.get(deck.path, (None, now))
            if status.signature != sig:
                self._changed[deck.path] = (status.signature, now)
                continue
            if now - when > self.QUIET_S and deck.path not in noted:
                noted.add(deck.path)
                self._log(f"{deck.path}: still waiting - nothing changed for {int(now - when) // 60} "
                          f"min and no finish line yet ({len(status.curves)} of "
                          f"{len(deck.probes)} curve(s) so far). {self._seen_text(status)}. "
                          f"If the run really ended, 'Stop waiting' and then "
                          f"'Read results in work dir' reads what is there.")
        self._pending = [(d, s) for d, s in self._pending if d.path not in done_paths]

    @staticmethod
    def _seen_text(status) -> str:
        if not status.seen:
            return "no output file yet"
        return "outputs: " + ", ".join(
            f"{name} ({size / 1e6:.1f} MB, {tables} table(s), {'finish line' if done else 'no finish line'})"
            for name, size, tables, done in status.seen)

    def _finish(self, why: str) -> None:
        self._timer.stop()
        self._job = None  # a read still in flight is dropped
        for deck, _ in self._pending:
            self._log(f"no result yet for {deck.path} - 'Read results in work dir' reads it later")
        self._pending, self._queue = [], []
        self.btn_run.setEnabled(True)
        self.btn_stop.setEnabled(False)
        self._log(why)


class TdrPanel(SpiceWait, QtWidgets.QWidget):
    """Tab 6: TDR of chosen ports, one driven port at a time.

    Built-in: an FFT of each port's reflection (no simulator).  SPICE: decks
    with one copy of the channel per driven port, run with the site's
    PrimeSim command; the window keeps watching for the listing because a
    queue submit command returns long before the simulation ends.
    """

    def __init__(self, main: "MainWindow") -> None:
        super().__init__(main)
        from .. import tdr as tdr_mod

        self.tdr = tdr_mod
        self.main = main
        self.curves: Dict[tuple, object] = {}  # (model, port, engine) -> TdrCurve
        self._init_spice(tdr_mod)

        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        self.f_models = CheckList("Models", height=90)
        left.addWidget(self.f_models)

        box = QtWidgets.QGroupBox("Step")
        g = QtWidgets.QFormLayout(box)
        self.spin_rise = QtWidgets.QDoubleSpinBox()
        self.spin_rise.setRange(1, 2000)
        self.spin_rise.setSuffix(" ps")
        self.spin_rise.setToolTip("10-90 % rise time of the step")
        self.spin_stop = QtWidgets.QDoubleSpinBox()
        self.spin_stop.setRange(0.05, 1000)
        self.spin_stop.setDecimals(2)
        self.spin_stop.setSuffix(" ns")
        self.spin_z0 = QtWidgets.QDoubleSpinBox()
        self.spin_z0.setRange(0, 1000)
        self.spin_z0.setSuffix(" Ω")
        self.spin_z0.setSpecialValueText("model Z0")
        self.spin_z0.setToolTip("Source / reference impedance (0 = the file's Z0)")
        self.combo_others = combo(["Z0 (matched)", "Open"], "z0", data=["z0", "open"])
        self.spin_lead = QtWidgets.QDoubleSpinBox()
        self.spin_lead.setRange(0, 5000)
        self.spin_lead.setSuffix(" ps")
        self.spin_lead.setSpecialValueText("none")
        self.spin_lead.setToolTip("Ideal Z0 line (one-way delay) between the source and the port.\n"
                                  "The curve shows the edge and a flat Z0 before the port (t < 0),\n"
                                  "so the port's own start is not hidden under the edge. 0 = none.")
        g.addRow("Rise time (10-90 %)", self.spin_rise)
        g.addRow("Lead-in line", self.spin_lead)
        g.addRow("Show up to", self.spin_stop)
        g.addRow("Source Z0", self.spin_z0)
        g.addRow("Other signal ports", self.combo_others)
        g.addRow(hint("Termination ports keep their loads (tab 3). Exactly one port is driven "
                      "per run, so no crosstalk mixes into the reflection."))
        left.addWidget(box)

        box = QtWidgets.QGroupBox("Engine")
        g = QtWidgets.QFormLayout(box)
        self.combo_engine = combo([tdr_mod.ENGINE_LABELS[e] for e in tdr_mod.ENGINES], "builtin",
                                  data=list(tdr_mod.ENGINES))
        g.addRow(self.combo_engine)
        row = QtWidgets.QHBoxLayout()
        self.edit_dir = QtWidgets.QLineEdit()
        self.edit_dir.setPlaceholderText("working directory for decks and results")
        self.btn_dir = small_button("...")
        row.addWidget(self.edit_dir)
        row.addWidget(self.btn_dir)
        g.addRow("Work dir", row)
        self.edit_cmd = QtWidgets.QLineEdit()
        self.edit_cmd.setToolTip("{deck}, {deck_abs}, {cpu} and {dir} are substituted")
        g.addRow("Command", self.edit_cmd)
        self.spin_cpu = QtWidgets.QSpinBox()
        self.spin_cpu.setRange(1, 256)
        g.addRow("CPU", self.spin_cpu)
        self.spin_per = QtWidgets.QSpinBox()
        self.spin_per.setRange(0, 10000)
        self.spin_per.setSpecialValueText("all in one deck")
        self.spin_per.setToolTip("Driven ports per deck. Each deck still gives every driven port "
                                 "its own copy of the channel; more decks = more jobs in parallel.")
        g.addRow("Ports per deck", self.spin_per)
        self.spin_step = QtWidgets.QDoubleSpinBox()
        self.spin_step.setRange(0.01, 100)
        self.spin_step.setSuffix(" ps")
        g.addRow(".tran step", self.spin_step)
        self.edit_opts = QtWidgets.QPlainTextEdit()
        self.edit_opts.setMaximumHeight(48)
        g.addRow("Options", self.edit_opts)
        self.spin_wait = QtWidgets.QDoubleSpinBox()
        self.spin_wait.setRange(0, 100000)
        self.spin_wait.setSuffix(" min")
        self.spin_wait.setSpecialValueText("no limit")
        g.addRow("Wait for result", self.spin_wait)
        row = QtWidgets.QHBoxLayout()
        self.btn_decks = small_button("Write decks only")
        self.btn_load = small_button("Read results in work dir",
                                     "Read the listings of an earlier run (decks under the work dir)")
        row.addWidget(self.btn_decks)
        row.addWidget(self.btn_load)
        g.addRow(row)
        self.spice_box = box
        left.addWidget(box)

        row = QtWidgets.QHBoxLayout()
        self.btn_run = QtWidgets.QPushButton("Run TDR")
        self.btn_stop = QtWidgets.QPushButton("Stop waiting")
        self.btn_stop.setEnabled(False)
        row.addWidget(self.btn_run)
        row.addWidget(self.btn_stop)
        left.addLayout(row)
        left.addStretch(1)
        lw = QtWidgets.QWidget()
        lw.setLayout(left)
        lw.setMaximumWidth(400)
        lay.addWidget(lw)

        right = QtWidgets.QVBoxLayout()
        right.addWidget(QtWidgets.QLabel("<b>Pick the ports to drive, then press Drive.</b>  "
                                         "Each is stepped on its own."))
        row = QtWidgets.QHBoxLayout()
        self.btn_drive = QtWidgets.QPushButton("Drive")
        self.btn_nodrive = QtWidgets.QPushButton("Don't drive")
        row.addWidget(QtWidgets.QLabel("Selected ports ->"))
        row.addWidget(self.btn_drive)
        row.addWidget(self.btn_nodrive)
        row.addSpacing(16)
        self.combo_scen = QtWidgets.QComboBox()
        self.btn_scen_in = small_button("Drive the IN ports of", "Mark every IN port of the scenario")
        row.addWidget(self.btn_scen_in)
        row.addWidget(self.combo_scen)
        row.addStretch(1)
        right.addLayout(row)
        self.pick = PortPicker(["Driven"])
        right.addWidget(self.pick, 3)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("<b>Results</b>"))
        row.addStretch(1)
        self.btn_html = small_button("Save HTML...")
        self.btn_csv = small_button("Save CSV...",
                                    "The waveforms (time, then each curve's impedance and voltage):\n"
                                    "the rows selected below, or every one when none is selected")
        self.btn_clear = small_button("Clear results")
        for b in (self.btn_html, self.btn_csv, self.btn_clear):
            row.addWidget(b)
        right.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(["Model", "Port", "Engine", "Z min (Ω)", "Z max (Ω)",
                                              "Z end (Ω)"])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(1, 200)
        right.addWidget(self.table, 2)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)  # a chatty launcher must not slow the window
        self.log.setMaximumHeight(130)
        right.addWidget(self.log)
        lay.addLayout(right, 1)

        self.btn_dir.clicked.connect(self._browse)
        self.combo_engine.currentIndexChanged.connect(lambda *_: self._engine_changed())
        self.btn_drive.clicked.connect(lambda: self._drive(True))
        self.btn_nodrive.clicked.connect(lambda: self._drive(False))
        self.btn_scen_in.clicked.connect(self._drive_scenario)
        self.btn_run.clicked.connect(self.run)
        self.btn_stop.clicked.connect(lambda: self._finish("stopped waiting"))
        self.btn_decks.clicked.connect(self.write_decks)
        self.btn_load.clicked.connect(self.load_results)
        self.btn_html.clicked.connect(self.save_html)
        self.btn_csv.clicked.connect(self.save_csv)
        self.btn_clear.clicked.connect(self.clear_results)
        self.restore()

    # -- settings <-> project -------------------------------------------

    @property
    def project(self):
        return self.main.project

    def settings(self):
        st = self.tdr.TdrSettings.from_dict(self.project.tdr)
        st.rise_ps = self.spin_rise.value()
        st.stop_ns = self.spin_stop.value()
        st.lead_ps = self.spin_lead.value()
        st.z0 = self.spin_z0.value()
        st.others = combo_value(self.combo_others)
        st.engine = combo_value(self.combo_engine)
        st.work_dir = self.edit_dir.text().strip()
        st.command = self.edit_cmd.text().strip() or self.tdr.DEFAULT_COMMAND
        st.cpu = self.spin_cpu.value()
        st.ports_per_deck = self.spin_per.value()
        st.step_ps = self.spin_step.value()
        st.options = self.edit_opts.toPlainText()
        st.timeout_min = self.spin_wait.value()
        if self.f_models.values():
            st.models = self.f_models.checked()
        return st

    def store(self) -> None:
        self.project.tdr = self.settings().to_dict()

    def restore(self) -> None:
        st = self.tdr.TdrSettings.from_dict(self.project.tdr)
        self.spin_rise.setValue(st.rise_ps)
        self.spin_stop.setValue(st.stop_ns)
        self.spin_lead.setValue(st.lead_ps)
        self.spin_z0.setValue(st.z0)
        set_combo(self.combo_others, st.others)
        set_combo(self.combo_engine, st.engine)
        self.edit_dir.setText(st.work_dir)
        self.edit_cmd.setText(st.command)
        self.spin_cpu.setValue(st.cpu)
        self.spin_per.setValue(st.ports_per_deck)
        self.spin_step.setValue(st.step_ps)
        self.edit_opts.setPlainText(st.options)
        self.spin_wait.setValue(st.timeout_min)
        self._engine_changed()
        self.refresh()

    def _engine_changed(self) -> None:
        spice = combo_value(self.combo_engine) == "spice"
        for w in self.spice_box.findChildren(QtWidgets.QWidget):
            if w is not self.combo_engine:
                w.setEnabled(spice)

    def refresh(self) -> None:
        proj = self.project
        st = self.tdr.TdrSettings.from_dict(proj.tdr)
        models = [m.alias for m in proj.models if m.analyse and m.alias in self.main.networks]
        keep = [m for m in st.models if m in models] if st.models else models
        self.f_models.set_items(models, keep or models)
        driven = set(st.ports)
        rows = []
        for port in proj.port_names():
            net, side = proj.port_info(port)
            on = port in driven
            rows.append((port, net, side, ["drive" if on else ""], [TINT[DIR_IN] if on else None]))
        self.pick.set_rows(rows)
        cur = self.combo_scen.currentText()
        self.combo_scen.clear()
        self.combo_scen.addItems([s.name for s in proj.scenarios])
        if cur:
            self.combo_scen.setCurrentText(cur)

    def _set_driven(self, ports) -> None:
        st = self.settings()
        st.ports = [p for p in self.project.port_names() if p in set(ports)]
        self.project.tdr = st.to_dict()
        self.refresh()
        self.main._status(f"{len(st.ports)} port(s) will be driven")

    def _drive(self, on: bool) -> None:
        sel = set(self.pick.selected())
        if not sel:
            self.main._status("select some ports first (search + Enter, or Ctrl/Shift-click)")
            return
        cur = set(self.tdr.TdrSettings.from_dict(self.project.tdr).ports)
        self._set_driven(cur | sel if on else cur - sel)

    def _drive_scenario(self) -> None:
        scen = self.project.scenario(self.combo_scen.currentText())
        if scen is None:
            return
        cur = set(self.tdr.TdrSettings.from_dict(self.project.tdr).ports)
        proj = self.project
        ins = {name for m, _, name, _, _ in proj.ports() if proj.dir_of(scen, name, m.alias) == DIR_IN}
        self._set_driven(cur | ins)

    def _browse(self) -> None:
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "TDR working directory",
                                                       self.edit_dir.text() or os.getcwd())
        if d:
            self.edit_dir.setText(d)

    def _log(self, text: str) -> None:
        self.log.appendPlainText(text)

    # -- running ---------------------------------------------------------

    def _ready(self):
        st = self.settings()
        self.project.tdr = st.to_dict()
        if not st.ports:
            self.main._warn("TDR", "Pick the ports to drive first (select them, press Drive).")
            return None
        if not st.models:
            self.main._warn("TDR", "Tick at least one model.")
            return None
        return st

    def run(self) -> None:
        st = self._ready()
        if st is None:
            return
        if st.engine == "builtin":
            self.main._busy(True)
            try:
                curves = self.tdr.run_builtin(self.project, self.main.networks, st, st.models,
                                              log=self._log)
            except (ValueError, np.linalg.LinAlgError) as exc:
                self.main._busy(False)
                self.main._warn("TDR failed", str(exc))
                return
            self.main._busy(False)
            self._add(curves)
            self._log(f"done: {len(curves)} curve(s)")
            return
        self._start_decks(self.write_decks())

    def write_decks(self):
        st = self._ready()
        if st is None:
            return []
        try:
            decks = self.tdr.write_decks(self.project, self.main.networks, st, st.models,
                                         log=self._log)
        except (OSError, ValueError) as exc:
            self.main._warn("TDR decks", str(exc))
            return []
        if not decks:
            self.main._warn("TDR decks", "None of the driven ports is in the ticked models.")
        return decks

    def load_results(self) -> None:
        st = self.settings()
        if not st.work_dir:
            self.main._warn("TDR", "Set the work dir first.")
            return
        n = 0
        for path in self.tdr.load_deck_dir(st.work_dir):
            deck = self.tdr.deck_from_file(path)
            if deck is None:
                continue
            curves, files, _ = self.tdr.read_deck_results(deck, st)
            self._add(curves)
            n += len(curves)
            self._log(f"{path}: {len(curves)} of {len(deck.probes)} curve(s)")
        self._log(f"read {n} curve(s)")

    # -- results ---------------------------------------------------------

    def _add(self, curves) -> None:
        for c in curves:
            self.curves[(c.model, c.port, c.source)] = c
        self._fill_table()

    def clear_results(self) -> None:
        self.curves = {}
        self._fill_table()

    def _fill_table(self) -> None:
        t = self.table
        t.setSortingEnabled(False)
        t.setRowCount(len(self.curves))
        for r, c in enumerate(self.curves.values()):
            lo, hi, end = c.summary(0.0)
            t.setItem(r, 0, ro_item(c.model))
            t.setItem(r, 1, ro_item(c.port))
            t.setItem(r, 2, ro_item(c.source))
            for col, v in ((3, lo), (4, hi), (5, end)):
                t.setItem(r, col, NumItem(v))
        t.setSortingEnabled(True)

    def save_html(self, path: Optional[str] = None) -> None:
        if not self.curves:
            self.main._warn("TDR", "Run TDR first.")
            return
        if not path:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save TDR report",
                                                            os.path.join(os.getcwd(), "tdr.html"),
                                                            "HTML (*.html)")
        if not path:
            return
        self.tdr.write_html(list(self.curves.values()), path, settings=self.settings(),
                            project=self.project)
        self.main._status(f"saved {path}")

    def save_csv(self, path: Optional[str] = None) -> None:
        if not self.curves:
            self.main._warn("TDR", "Run TDR first.")
            return
        curves = self._selected_curves()
        if not path:
            what = f"{len(curves)} selected" if len(curves) < len(self.curves) else "every"
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, f"Save TDR waveforms ({what})",
                                                            os.path.join(os.getcwd(), "tdr.csv"),
                                                            "CSV (*.csv)")
        if not path:
            return
        self.tdr.write_csv(curves, path)
        self.main._status(f"saved {path} ({len(curves)} curve(s))")

    def _selected_curves(self) -> list:
        """The curves of the rows selected in the table, in its order; all without a selection."""
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        keys = [tuple(self.table.item(r, c).text() for c in range(3)) for r in rows]
        picked = [self.curves[k] for k in keys if k in self.curves]
        return picked or list(self.curves.values())


class SbrPanel(SpiceWait, QtWidgets.QWidget):
    """Tab 7: single bit response under the VTF terminations.

    The nets you pick each send one bit, 010 or 101, the others stay quiet; the
    waveforms are read at every IN / OUT port of the scenario (the driven nets'
    own receivers and drivers, and the crosstalk at the quiet nets' both ends).
    Built-in: an FFT of the VTF.  SPICE: one PrimeSim deck per model, watched as
    the TDR tab watches its decks; both engines' waveforms can be on show together.
    """

    BIT_TINT = {"010": QtGui.QColor("#dcefdc"), "101": QtGui.QColor("#e3e6fa")}
    SPLIT_TINT = QtGui.QColor("#fbeed5")
    BCOLS = ["Model", "Net", "Side", "IN/OUT", "Role", "Part", "Driver", "Bit", "Base (mV)",
             "Peak (mV)", "t peak (ps)", "At t_ref (mV)", "t_ref (ps)"]
    COLS = ["Model", "Net", "Side", "IN/OUT", "Role", "Base (mV)", "Peak (mV)", "t peak (ps)",
            "Max (mV)", "Min (mV)", "h0 (mV)", "t0 (ps)", "h-1 (mV)", "h+1 (mV)", "h+2 (mV)",
            "ISI Σ|hk| (mV)", "Engine"]

    def __init__(self, main: "MainWindow") -> None:
        super().__init__(main)
        from .. import sbr as sbr_mod

        self.sbr = sbr_mod
        self.main = main
        self.curves: List[object] = []  # what is on show, both engines
        self._store: Dict[tuple, object] = {}  # (model, net, loc, engine) -> SbrCurve
        self._ran_with: Dict[str, object] = {}  # engine -> the settings of its waveforms
        self._init_spice(sbr_mod)

        lay = QtWidgets.QHBoxLayout(self)
        left = QtWidgets.QVBoxLayout()
        self.f_models = CheckList("Models", height=90)
        left.addWidget(self.f_models)

        box = QtWidgets.QGroupBox("Bit")
        g = QtWidgets.QFormLayout(box)
        self.combo_scen = QtWidgets.QComboBox()
        self.combo_scen.setToolTip("The scenario's IN / OUT ports and its VTF driver (Ron) and "
                                   "receiver (ODT), tab 3")
        g.addRow("Scenario", self.combo_scen)
        self.spin_rate = QtWidgets.QDoubleSpinBox()
        self.spin_rate.setRange(0, 1000)
        self.spin_rate.setDecimals(3)
        self.spin_rate.setSuffix(" Gb/s")
        self.spin_rate.setSpecialValueText("each net's own")
        self.spin_rate.setToolTip("0 = each net at its own rate (the project's speed settings)")
        g.addRow("Rate", self.spin_rate)
        self.spin_rise = QtWidgets.QDoubleSpinBox()
        self.spin_rise.setRange(0, 1)
        self.spin_rise.setDecimals(3)
        self.spin_rise.setSingleStep(0.05)
        self.spin_rise.setSuffix(" UI")
        self.spin_rise.setToolTip("0-100 % time of the linear-ramp edges, in the net's own UI")
        g.addRow("Edge 0-100 % (linear)", self.spin_rise)
        self.spin_swing = QtWidgets.QDoubleSpinBox()
        self.spin_swing.setRange(0.001, 100)
        self.spin_swing.setDecimals(3)
        self.spin_swing.setSuffix(" V")
        self.spin_swing.setToolTip("The source's step, open circuit behind Ron (the VTF's source is 1 V)")
        g.addRow("Source swing", self.spin_swing)
        self.spin_rx = QtWidgets.QDoubleSpinBox()
        self.spin_rx.setRange(0, 10)
        self.spin_rx.setDecimals(2)
        self.spin_rx.setSingleStep(0.05)
        self.spin_rx.setSuffix(" x rate")
        self.spin_rx.setSpecialValueText("off")
        self.spin_rx.setToolTip("4th-order Butterworth at this many times the receiving net's "
                                "rate, at OUT ports only (0 = off)")
        g.addRow("RX filter", self.spin_rx)
        self.lbl_term = hint("")
        g.addRow(self.lbl_term)
        left.addWidget(box)

        box = QtWidgets.QGroupBox("Show")
        g = QtWidgets.QFormLayout(box)
        self.check_out = QtWidgets.QCheckBox("Receivers (OUT)")
        self.check_in = QtWidgets.QCheckBox("Drivers (IN)")
        self.check_src = QtWidgets.QCheckBox("Inputs (source)")
        self.check_src.setToolTip("Each driven net's bit as put in: the source before Ron\n"
                                  "(open circuit), shown as <net>@src, role input")
        g.addRow("Ports", self.check_out)
        g.addRow("", self.check_in)
        g.addRow("", self.check_src)
        self.spin_window = QtWidgets.QDoubleSpinBox()
        self.spin_window.setRange(0, 100000)
        self.spin_window.setDecimals(1)
        self.spin_window.setSuffix(" UI")
        self.spin_window.setSpecialValueText("auto")
        self.spin_window.setToolTip("How long after the edge, in UI of the fastest driven net.\n"
                                    "auto: until every driven net's receiver has settled")
        g.addRow("After the edge", self.spin_window)
        self.spin_min = QtWidgets.QDoubleSpinBox()
        self.spin_min.setRange(0, 100000)
        self.spin_min.setDecimals(2)
        self.spin_min.setSuffix(" mV")
        self.spin_min.setSpecialValueText("keep all")
        self.spin_min.setToolTip("Quiet ports whose waveform never moves this far are left out")
        g.addRow("Skip quiet ports under", self.spin_min)
        self.combo_x = combo(["Time (ns)", "Time (UI)"], "ns", data=list(sbr_mod.X_UNITS))
        g.addRow("HTML time axis", self.combo_x)
        left.addWidget(box)

        box = QtWidgets.QGroupBox("Engine")
        bl = QtWidgets.QVBoxLayout(box)
        self.combo_engine = combo([sbr_mod.ENGINE_LABELS[e] for e in sbr_mod.ENGINES], "builtin",
                                  data=list(sbr_mod.ENGINES))
        self.combo_engine.setToolTip(
            "Built-in: an FFT of the VTF, no simulator.\n"
            "SPICE: one deck per model, every driven net at once, under\n"
            "<work dir>/<model>/sbr/sbr.sp, run with the command below and read back\n"
            "as it finishes. The RX filter is applied to the waveforms read back.\n"
            "Both engines' waveforms stay on show together (Model: <model> (SPICE)).")
        bl.addWidget(self.combo_engine)
        self.spice_fields = QtWidgets.QWidget()
        g = QtWidgets.QFormLayout(self.spice_fields)
        g.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.edit_dir = QtWidgets.QLineEdit()
        self.edit_dir.setPlaceholderText("working directory for decks and results")
        self.btn_dir = small_button("...")
        row.addWidget(self.edit_dir)
        row.addWidget(self.btn_dir)
        g.addRow("Work dir", row)
        self.edit_cmd = QtWidgets.QLineEdit()
        self.edit_cmd.setToolTip("{deck}, {deck_abs}, {cpu} and {dir} are substituted")
        g.addRow("Command", self.edit_cmd)
        self.spin_cpu = QtWidgets.QSpinBox()
        self.spin_cpu.setRange(1, 256)
        g.addRow("CPU", self.spin_cpu)
        self.spin_step = QtWidgets.QDoubleSpinBox()
        self.spin_step.setRange(0, 100)
        self.spin_step.setDecimals(3)
        self.spin_step.setSuffix(" ps")
        self.spin_step.setSpecialValueText("as built-in")
        self.spin_step.setToolTip("SPICE .tran step - also the waveforms' time step.\n"
                                  "as built-in: the built-in engine's step (UI / 32 or finer), "
                                  "so the two engines' waveforms share their time points")
        g.addRow(".tran step", self.spin_step)
        self.edit_opts = QtWidgets.QPlainTextEdit()
        self.edit_opts.setFixedHeight(46)
        g.addRow("Options", self.edit_opts)
        self.spin_wait = QtWidgets.QDoubleSpinBox()
        self.spin_wait.setRange(0, 100000)
        self.spin_wait.setSuffix(" min")
        self.spin_wait.setSpecialValueText("no limit")
        g.addRow("Wait for result", self.spin_wait)
        row = QtWidgets.QHBoxLayout()
        self.btn_decks = small_button("Write decks only")
        self.btn_load = small_button("Read results in work dir",
                                     "Read the listings of an earlier run (decks under the work dir)")
        row.addWidget(self.btn_decks)
        row.addWidget(self.btn_load)
        g.addRow(row)
        bl.addWidget(self.spice_fields)
        left.addWidget(box)

        row = QtWidgets.QHBoxLayout()
        self.btn_run = QtWidgets.QPushButton("Run SBR")
        self.btn_run.setMinimumHeight(30)
        self.btn_stop = QtWidgets.QPushButton("Stop waiting")
        self.btn_stop.setEnabled(False)
        row.addWidget(self.btn_run)
        row.addWidget(self.btn_stop)
        left.addLayout(row)
        left.addWidget(hint("t = 0 is the 50 % point of the bit's first edge at the source. "
                            "The quiet nets' drivers hold their level behind Ron."))
        left.addStretch(1)
        lw = QtWidgets.QWidget()
        lw.setLayout(left)
        scroll = QtWidgets.QScrollArea()
        scroll.setWidget(lw)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(lw.sizeHint().width() + 16)
        scroll.setMaximumWidth(420)
        lay.addWidget(scroll)

        right = QtWidgets.QVBoxLayout()
        right.addWidget(QtWidgets.QLabel("<b>Pick the nets to drive and their bit</b> - "
                                         "every other net stays quiet."))
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Selected nets ->"))
        self.btn_010 = small_button("010", "A single 1 among 0s")
        self.btn_101 = small_button("101", "A single 0 among 1s")
        self.btn_quiet = small_button("Quiet")
        self.btn_all_quiet = small_button("All quiet")
        for b in (self.btn_010, self.btn_101, self.btn_quiet):
            row.addWidget(b)
        row.addSpacing(16)
        row.addWidget(self.btn_all_quiet)
        row.addSpacing(24)
        self.btn_split = small_button(
            "Break down", "Split the selected nets' waveforms into their own net's part and each\n"
                          "driven aggressor's part (what each would give alone); they add up to\n"
                          "the waveform. Built-in engine only.")
        self.btn_nosplit = small_button("No breakdown")
        row.addWidget(self.btn_split)
        row.addWidget(self.btn_nosplit)
        row.addStretch(1)
        right.addLayout(row)
        self.pick = PortPicker(["Receiver (OUT)", "Rate (Gb/s)", "Bit", "Break down"],
                               heads=("Net", "Driver (IN)", "Side"), noun="net")
        self.pick.edit.setPlaceholderText("DQ3     DQ*     re:^DQ[0-7]$")
        self.pick.edit.setToolTip("Part of a net name, a glob (DQ*) or re:regex.\n"
                                  "Enter selects every match.")
        for c, wd in ((0, 140), (1, 170), (3, 220), (4, 90), (5, 90)):
            self.pick.table.setColumnWidth(c, wd)
        right.addWidget(self.pick, 3)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("<b>Results</b>"))
        self.lbl_run = QtWidgets.QLabel("")
        self.lbl_run.setStyleSheet(HINT_STYLE)
        row.addWidget(self.lbl_run, 1)
        right.addLayout(row)
        row = QtWidgets.QHBoxLayout()
        self.check_open = QtWidgets.QCheckBox("Open the HTML after saving")
        self.check_open.setChecked(True)
        self.btn_html = small_button("Save HTML...")
        self.btn_csv = small_button("Save waveforms CSV...")
        self.btn_table = small_button("Save table CSV...")
        self.btn_btable = small_button("Save breakdown CSV...")
        self.btn_clear = small_button("Clear results")
        for b in (self.btn_html, self.btn_csv, self.btn_table, self.btn_btable, self.btn_clear):
            row.addWidget(b)
        row.addWidget(self.check_open)
        row.addStretch(1)
        right.addLayout(row)
        self.table = QtWidgets.QTableWidget(0, len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.table.setSortingEnabled(True)
        self.btable = QtWidgets.QTableWidget(0, len(self.BCOLS))
        self.btable.setHorizontalHeaderLabels(self.BCOLS)
        self.btable.verticalHeader().setVisible(False)
        self.btable.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.btable.setToolTip(
            "Each broken-down waveform: total = own + every aggressor (each read from its own\n"
            "base). Part 'own': only its net sends its bit; 'aggressor': only that net sends\n"
            "its bit. t_ref: the main cursor at a driven net's receiver, else the largest swing.")
        self.res_tabs = QtWidgets.QTabWidget()
        self.res_tabs.addTab(self.table, "Waveforms")
        self.res_tabs.addTab(self.btable, "Breakdown")
        right.addWidget(self.res_tabs, 2)
        self.log = QtWidgets.QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(500)
        self.log.setMaximumHeight(80)
        right.addWidget(self.log)
        lay.addLayout(right, 1)

        self.combo_scen.currentIndexChanged.connect(lambda *_: self._scen_changed())
        self.btn_010.clicked.connect(lambda: self._set_bits("010"))
        self.btn_101.clicked.connect(lambda: self._set_bits("101"))
        self.btn_quiet.clicked.connect(lambda: self._set_bits(""))
        self.btn_split.clicked.connect(lambda: self._set_split(True))
        self.btn_nosplit.clicked.connect(lambda: self._set_split(False))
        self.btn_all_quiet.clicked.connect(self._all_quiet)
        self.pick.table.cellDoubleClicked.connect(self._cycle)
        self.btn_run.clicked.connect(self.run)
        self.btn_stop.clicked.connect(lambda: self._finish("stopped waiting"))
        self.combo_engine.currentIndexChanged.connect(lambda *_: self._engine_changed())
        self.btn_dir.clicked.connect(self._browse)
        self.btn_decks.clicked.connect(lambda: self._write(self._ready()))
        self.btn_load.clicked.connect(self.load_results)
        self.btn_html.clicked.connect(lambda: self.save_html())
        self.btn_csv.clicked.connect(lambda: self.save_csv())
        self.btn_table.clicked.connect(lambda: self.save_table())
        self.btn_btable.clicked.connect(lambda: self.save_breakdown())
        self.btn_clear.clicked.connect(self.clear_results)
        self.restore()

    # -- settings <-> project -------------------------------------------

    @property
    def project(self):
        return self.main.project

    def settings(self):
        st = self.sbr.SbrSettings.from_dict(self.project.sbr)
        st.scenario = self.combo_scen.currentText()
        st.gbps = self.spin_rate.value()
        st.rise_ui = self.spin_rise.value()
        st.swing = self.spin_swing.value()
        st.rx_bw = self.spin_rx.value()
        st.show_out = self.check_out.isChecked()
        st.show_in = self.check_in.isChecked()
        st.show_src = self.check_src.isChecked()
        st.window_ui = self.spin_window.value()
        st.min_mv = self.spin_min.value()
        st.x_unit = combo_value(self.combo_x)
        st.engine = combo_value(self.combo_engine)
        st.work_dir = self.edit_dir.text().strip()
        st.command = self.edit_cmd.text().strip()
        st.cpu = self.spin_cpu.value()
        st.step_ps = self.spin_step.value()
        st.options = self.edit_opts.toPlainText()
        st.timeout_min = self.spin_wait.value()
        if self.f_models.values():
            st.models = self.f_models.checked()
        return st

    def store(self) -> None:
        self.project.sbr = self.settings().to_dict()

    def restore(self) -> None:
        st = self.sbr.SbrSettings.from_dict(self.project.sbr)
        self.spin_rate.setValue(st.gbps)
        self.spin_rise.setValue(st.rise_ui)
        self.spin_swing.setValue(st.swing)
        self.spin_rx.setValue(st.rx_bw)
        self.check_out.setChecked(st.show_out)
        self.check_in.setChecked(st.show_in)
        self.check_src.setChecked(st.show_src)
        self.spin_window.setValue(st.window_ui)
        self.spin_min.setValue(st.min_mv)
        set_combo(self.combo_x, st.x_unit)
        set_combo(self.combo_engine, st.engine)
        self.edit_dir.setText(st.work_dir)
        self.edit_cmd.setText(st.command)
        self.spin_cpu.setValue(st.cpu)
        self.spin_step.setValue(st.step_ps)
        self.edit_opts.setPlainText(st.options)
        self.spin_wait.setValue(st.timeout_min)
        self._engine_changed()
        self.refresh()

    def _engine_changed(self) -> None:
        self.spice_fields.setVisible(combo_value(self.combo_engine) == "spice")

    def _browse(self) -> None:
        d = QtWidgets.QFileDialog.getExistingDirectory(self, "SBR working directory",
                                                       self.edit_dir.text() or os.getcwd())
        if d:
            self.edit_dir.setText(d)

    # -- nets -------------------------------------------------------------

    def _scenario(self):
        return self.project.scenario(self.combo_scen.currentText())

    def _nets(self) -> Dict[str, Tuple[List[str], List[str]]]:
        """net -> (driver ports, receiver ports) in the scenario, over the ticked models."""
        proj, scen = self.project, self._scenario()
        out: Dict[str, Tuple[List[str], List[str]]] = {}
        if scen is None:
            return out
        models = set(self.f_models.checked()) if self.f_models.values() else None
        for m, _, name, net, _loc in proj.ports():
            if not net or (models is not None and m.alias not in models):
                continue
            if proj.role_of_port(name, m.alias) != ROLE_SIGNAL:
                continue
            d = proj.dir_of(scen, name, m.alias)
            if d not in (DIR_IN, DIR_OUT):
                continue
            ins, outs = out.setdefault(net, ([], []))
            lst = ins if d == DIR_IN else outs
            if name not in lst:
                lst.append(name)
        return {n: v for n, v in out.items() if v[0]}

    def refresh(self) -> None:
        proj = self.project
        st = self.sbr.SbrSettings.from_dict(proj.sbr)
        models = [m.alias for m in proj.models if m.analyse and m.alias in self.main.networks]
        keep = [m for m in st.models if m in models] if st.models else models
        self.f_models.set_items(models, keep or models)
        names = [s.name for s in proj.scenarios]
        cur = st.scenario if st.scenario in names else self.combo_scen.currentText()
        self.combo_scen.blockSignals(True)
        self.combo_scen.clear()
        self.combo_scen.addItems(names)
        if cur in names:
            self.combo_scen.setCurrentText(cur)
        self.combo_scen.blockSignals(False)
        self._fill_nets()

    def _scen_changed(self) -> None:
        st = self.settings()
        self.project.sbr = st.to_dict()
        self._fill_nets()

    def _fill_nets(self) -> str:
        from ..units import natural_key

        proj = self.project
        st = self.sbr.SbrSettings.from_dict(proj.sbr)
        scen = self._scenario()
        if scen is not None:
            tx, rx = scen.vtf_tx.describe(), scen.vtf_rx.describe()
            who = (f"every net but the {len(scen.vtf_nets)} with their own driver / receiver"
                   if scen.vtf_nets else "every net")
            self.lbl_term.setText(f"Driver {tx}, receiver {rx} for {who} "
                                  "(the scenario's VTF setup, tab 3)")
        else:
            self.lbl_term.setText("No scenario yet (tab 2)")
        nets = self._nets()
        rows = []
        for net in sorted(nets, key=natural_key):
            ins, outs = nets[net]
            bit = st.bits.get(net, "")
            rate = st.gbps if st.gbps > 0 else proj.gbps_of(net)
            split = net in st.split
            rows.append((net, ", ".join(ins), "", [", ".join(outs), f"{rate:g}", bit or "quiet",
                                                   "yes" if split else ""],
                         [None, None, self.BIT_TINT.get(bit), self.SPLIT_TINT if split else None]))
        self.pick.set_rows(rows)
        driven = [n for n in nets if st.bits.get(n)]
        others = [n for n in st.bits if n not in nets]
        text = f"{len(driven)} net(s) driven"
        n_split = len([n for n in st.split if n in nets])
        if n_split:
            text += f", {n_split} broken down"
        if others:
            text += f" ({len(others)} more not in this scenario: {', '.join(sorted(others)[:4])}...)"
        if not self.curves:
            self.lbl_run.setText(text)
        return text

    def _set_bits(self, bit: str, nets: Optional[Sequence[str]] = None) -> None:
        nets = list(nets) if nets is not None else self.pick.selected()
        if not nets:
            self.main._status("select some nets first (search + Enter, or Ctrl/Shift-click)")
            return
        st = self.settings()
        for n in nets:
            if bit:
                st.bits[n] = bit
            else:
                st.bits.pop(n, None)
        self.project.sbr = st.to_dict()
        self.main._status(self._fill_nets())

    def _set_split(self, on: bool, nets: Optional[Sequence[str]] = None) -> None:
        nets = list(nets) if nets is not None else self.pick.selected()
        if not nets:
            self.main._status("select some nets first (search + Enter, or Ctrl/Shift-click)")
            return
        st = self.settings()
        keep = [n for n in st.split if n not in nets]
        st.split = keep + (list(nets) if on else [])
        self.project.sbr = st.to_dict()
        self.main._status(self._fill_nets())

    def _all_quiet(self) -> None:
        st = self.settings()
        st.bits = {}
        self.project.sbr = st.to_dict()
        self._fill_nets()

    def _cycle(self, row: int, col: int) -> None:
        """Double-click: quiet -> 010 -> 101 -> quiet (on Break down: on / off)."""
        if row >= len(self.pick.rows):
            return
        net = self.pick.rows[row]
        if col == 6:
            st = self.sbr.SbrSettings.from_dict(self.project.sbr)
            self._set_split(net not in st.split, [net])
            return
        cur = self.sbr.SbrSettings.from_dict(self.project.sbr).bits.get(net, "")
        nxt = {"": "010", "010": "101", "101": ""}[cur]
        self._set_bits(nxt, [net])

    # -- run ----------------------------------------------------------------

    def _log(self, text: str) -> None:
        self.log.appendPlainText(text)

    def _ready(self):
        """The settings of a run (bits only for the nets in the scenario), or None."""
        st = self.settings()
        self.project.sbr = st.to_dict()
        nets = self._nets()
        st.bits = {n: b for n, b in st.bits.items() if n in nets}
        if not st.bits:
            self.main._warn("SBR", "Give some nets a bit first: select them, press 010 or 101.")
            return None
        if self.f_models.values() and not st.models:
            self.main._warn("SBR", "Tick at least one model.")
            return None
        if not self.main._ensure_computed():
            return None
        return st

    def run(self) -> None:
        st = self._ready()
        if st is None:
            return
        if st.engine == "spice":
            if [n for n in st.split if n in self._nets()]:
                self._log("the breakdown is the built-in engine's: the SPICE waveforms come whole")
            decks = self._write(st)
            if decks:
                self._begin(st, "spice")
                self._start_decks(decks)
            return
        self.main._busy(True)
        try:
            curves = self.sbr.run(self.main.analysis, st, st.models or None, log=self._log)
        except (ValueError, KeyError) as exc:
            self.main._busy(False)
            self.main._warn("SBR", str(exc))
            return
        self.main._busy(False)
        self._begin(st, "builtin")
        self._add(curves)
        self.main._status(f"SBR: {len(curves)} waveform(s)")

    def _write(self, st):
        """The SPICE decks of ``st`` (written now), or []."""
        if st is None:
            return []
        try:
            return self.sbr.write_decks(self.main.analysis, st, st.models or None, log=self._log)
        except (OSError, ValueError, KeyError) as exc:
            self.main._warn("SBR decks", str(exc))
            return []

    @staticmethod
    def _setup_key(st) -> tuple:
        return (st.scenario, tuple(sorted(st.bits.items())), st.gbps, st.rise_ui, st.swing)

    def _begin(self, st, engine: str) -> None:
        """A new run of ``engine``: its old waveforms go, and the other engine's too
        unless they came from the same bits, rate, edge and swing."""
        other = "spice" if engine == "builtin" else "builtin"
        prev = self._ran_with.get(other)
        drop = prev is not None and self._setup_key(prev) != self._setup_key(st)
        if drop and any(c.source == other for c in self._store.values()):
            self._log(f"the {other} waveforms of another bit setup are cleared")
        self._store = {k: c for k, c in self._store.items()
                       if c.source != engine and not (drop and c.source == other)}
        if drop:
            self._ran_with.pop(other, None)
        self._ran_with[engine] = st
        self._show()

    def _add(self, curves) -> None:
        for c in self.sbr.loud(curves, self.settings()):
            self._store[(c.model, c.net, c.loc, c.source)] = c
        self._show()

    def _show(self) -> None:
        self.curves = list(self._store.values())
        self._fill_table()
        self._fill_breakdown()
        if not self.curves:
            self.lbl_run.setText("")
            return
        n_sp = sum(c.source == "spice" for c in self.curves)
        st = self._ran_with.get("builtin") or self._ran_with.get("spice")
        text = f"{len(self.curves)} waveform(s)"
        if n_sp:
            text += f" ({n_sp} from SPICE)" if n_sp < len(self.curves) else " from SPICE"
        if st is not None:
            text += f" - {len(st.bits)} net(s) driven in {st.scenario}"
        self.lbl_run.setText(text)

    def load_results(self) -> None:
        st = self.settings()
        if not st.work_dir:
            self.main._warn("SBR", "Set the work dir first.")
            return
        curves = self.sbr.read_dir(st.work_dir, st, log=self._log)
        self._store = {k: c for k, c in self._store.items() if c.source != "spice"}
        self._ran_with.pop("spice", None)  # their bits are the decks', not known here
        self._add(curves)
        self._log(f"read {len(curves)} waveform(s)")

    def _fill_table(self) -> None:
        t = self.table
        t.setSortingEnabled(False)
        rows = self.sbr.summary_rows(self.curves)
        t.setRowCount(len(rows))
        for r, row in enumerate(rows):
            row[0] = self.curves[r].tag  # "<model> (SPICE)" for the SPICE waveforms
            for c, v in enumerate(row):
                if isinstance(v, float):
                    ps = self.COLS[c].endswith("(ps)")
                    t.setItem(r, c, NumItem(v, "" if math.isnan(v) else
                                            f"{v:.1f}" if ps else f"{v:.2f}"))
                else:
                    t.setItem(r, c, ro_item(str(v)))
        t.setSortingEnabled(True)
        t.resizeColumnsToContents()

    def _fill_breakdown(self) -> None:
        t = self.btable
        tags = {(c.model, c.net, c.loc): c.tag for c in self.curves}
        rows = self.sbr.breakdown_rows(self.curves)
        t.setRowCount(len(rows))
        bold = QtGui.QFont()
        bold.setBold(True)
        for r, row in enumerate(rows):
            row = list(row)
            row[0] = tags.get((row[0], row[1], row[2]), row[0])
            for c, v in enumerate(row):
                if isinstance(v, float):
                    ps = self.BCOLS[c].endswith("(ps)")
                    text = "" if math.isnan(v) else f"{v:.1f}" if ps else f"{v:.2f}"
                    it = NumItem(v, "0.00" if text == "-0.00" else text)
                else:
                    it = ro_item(str(v))
                if row[5] == "total":
                    it.setFont(bold)
                elif row[5] == "own":
                    it.setBackground(self.SPLIT_TINT)
                t.setItem(r, c, it)
        t.resizeColumnsToContents()
        n = len({(x[0], x[1], x[2]) for x in rows})
        self.res_tabs.setTabText(1, f"Breakdown ({n})" if n else "Breakdown")

    def clear_results(self) -> None:
        self._store = {}
        self._ran_with = {}
        self._show()

    def _path(self, title: str, name: str, filt: str, path: Optional[str]) -> str:
        if not self.curves:
            self.main._warn("SBR", "Run SBR first.")
            return ""
        if path:
            return path
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, title, os.path.join(os.getcwd(), name),
                                                        filt)
        return path or ""

    def save_html(self, path: Optional[str] = None) -> None:
        path = self._path("Save SBR report", "sbr.html", "HTML (*.html)", path)
        if not path:
            return
        import dataclasses

        st = dataclasses.replace(self._ran_with.get("builtin") or self._ran_with.get("spice")
                                 or self.settings())
        st.x_unit = combo_value(self.combo_x)
        st.engine = "spice" if {c.source for c in self.curves} == {"spice"} else "builtin"
        self.sbr.write_html(self.curves, path, settings=st, project=self.project)
        self.main._status(f"saved {path}")
        if self.check_open.isChecked():
            QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(os.path.abspath(path)))

    def save_csv(self, path: Optional[str] = None) -> None:
        path = self._path("Save SBR waveforms", "sbr.csv", "CSV (*.csv)", path)
        if path:
            self.sbr.write_csv(self.curves, path)
            self.main._status(f"saved {path}")

    def save_table(self, path: Optional[str] = None) -> None:
        path = self._path("Save SBR table", "sbr_table.csv", "CSV (*.csv)", path)
        if path:
            self.sbr.write_summary_csv(self.curves, path)
            self.main._status(f"saved {path}")

    def save_breakdown(self, path: Optional[str] = None) -> None:
        if self.curves and not any(c.parts for c in self.curves):
            self.main._warn("SBR", "No breakdown: mark nets with Break down and run the built-in engine.")
            return
        path = self._path("Save SBR breakdown", "sbr_breakdown.csv", "CSV (*.csv)", path)
        if path:
            self.sbr.write_breakdown_csv(self.curves, path)
            self.main._status(f"saved {path}")


class ZoomView(QtWidgets.QGraphicsView):
    """Ctrl + wheel zooms, drag pans."""

    def __init__(self, scene, parent=None) -> None:
        super().__init__(scene, parent)
        self.setDragMode(QtWidgets.QGraphicsView.ScrollHandDrag)
        self.setRenderHint(QtGui.QPainter.Antialiasing)
        self.setRenderHint(QtGui.QPainter.TextAntialiasing)
        self.setTransformationAnchor(QtWidgets.QGraphicsView.AnchorUnderMouse)

    def wheelEvent(self, ev) -> None:
        if ev.modifiers() & QtCore.Qt.ControlModifier:
            f = 1.15 if ev.angleDelta().y() > 0 else 1 / 1.15
            self.scale(f, f)
            ev.accept()
        else:
            super().wheelEvent(ev)


class DiagramDialog(QtWidgets.QDialog):
    """How a model is put together: parts, connections and what each end gets.

    One row per net.  The coloured text at a free end is what the analysis
    does with that port in the chosen scenario; red marks a port that faces
    another part but is not connected to it.
    """

    def __init__(self, main: "MainWindow", alias: str, parts=None, links=None) -> None:
        super().__init__(main)
        from .. import diagram as dg

        self.dg = dg
        self.main = main
        self.alias = alias
        self.parts, self.links = parts, links
        self.setWindowTitle(f"Diagram - {alias}" + (" (preview)" if parts is not None else ""))
        self.resize(1300, 860)
        lay = QtWidgets.QVBoxLayout(self)
        row = QtWidgets.QHBoxLayout()
        row.addWidget(QtWidgets.QLabel("Scenario"))
        self.combo_scen = QtWidgets.QComboBox()
        self.combo_scen.addItem("(none)")
        self.combo_scen.addItems([s.name for s in main.project.scenarios])
        if main.project.scenarios:
            self.combo_scen.setCurrentIndex(1)
        row.addWidget(self.combo_scen)
        row.addWidget(QtWidgets.QLabel("Show nets"))
        self.edit_filter = QtWidgets.QLineEdit()
        self.edit_filter.setPlaceholderText("dq     DQS*     re:^CA\\d")
        self.edit_filter.setMaximumWidth(220)
        row.addWidget(self.edit_filter)
        self.check_problems = QtWidgets.QCheckBox("Only rows with a red (not connected) end")
        row.addWidget(self.check_problems)
        row.addStretch(1)
        for text, slot in (("Fit", self.fit), ("100 %", self.actual), ("Save SVG...", self.save_svg),
                           ("Save PNG...", self.save_png)):
            b = small_button(text)
            b.clicked.connect(slot)
            row.addWidget(b)
        lay.addLayout(row)
        c = dg.COLORS
        legend = "   ".join(f'<span style="color:{c[k]}">■ {t}</span>' for k, t in (
            ("in", "IN"), ("out", "OUT"), ("idle", "idle drop (scenario load)"),
            ("quiet", "quiet net (Z0)"), ("term", "termination load"),
            ("nonet", "signal without net (Z0)"), ("dangling", "faces another part, NOT connected"),
            ("wire", "connection")))
        lab = QtWidgets.QLabel(legend + "   ·   Ctrl + wheel zooms, drag pans, hover a port for details")
        lab.setWordWrap(True)
        lay.addWidget(lab)
        self.lbl_summary = QtWidgets.QLabel("")
        self.lbl_summary.setStyleSheet("font-weight:600")
        lay.addWidget(self.lbl_summary)
        self.scene = QtWidgets.QGraphicsScene(self)
        self.view = ZoomView(self.scene)
        lay.addWidget(self.view, 1)
        self._timer = QtCore.QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self.redraw)
        self.edit_filter.textChanged.connect(lambda *_: self._timer.start())
        self.combo_scen.currentIndexChanged.connect(lambda *_: self.redraw())
        self.check_problems.toggled.connect(lambda *_: self.redraw())
        self.diagram = None
        self.redraw()
        QtCore.QTimer.singleShot(0, self.fit)

    def _scenario(self):
        return self.main.project.scenario(self.combo_scen.currentText())

    def build(self):
        d = self.dg.for_model(self.main.project, self.main.networks, self.alias, self._scenario(),
                              self.edit_filter.text(), links=self.links, parts=self.parts)
        if self.check_problems.isChecked():
            bad = {p.net or p.name for p in d.ports if p.status == "dangling"}
            names = sorted(bad)
            pattern = "re:^(" + "|".join(re.escape(n) for n in names) + ")$" if names else "re:^$"
            d2 = self.dg.for_model(self.main.project, self.main.networks, self.alias,
                                   self._scenario(), pattern, links=self.links, parts=self.parts)
            d2.summary = d.summary + "   (showing the rows with a red end)"
            d = d2
        return d

    def redraw(self) -> None:
        d = self.diagram = self.build()
        dg = self.dg
        sc = self.scene
        sc.clear()
        font = QtGui.QFont()
        font.setPixelSize(11)
        bold = QtGui.QFont(font)
        bold.setBold(True)
        bold.setPixelSize(13)
        sc.addRect(0, 0, d.width, d.height, QtGui.QPen(QtCore.Qt.NoPen), QtGui.QBrush(QtGui.QColor("#ffffff")))
        for y, h in d.bands:
            sc.addRect(0, y, d.width, h, QtGui.QPen(QtCore.Qt.NoPen), QtGui.QBrush(QtGui.QColor("#f3f5f8")))

        def text(s, x, y, color, anchor="start", f=font, tip=""):
            it = QtWidgets.QGraphicsSimpleTextItem(s)
            it.setFont(f)
            it.setBrush(QtGui.QBrush(QtGui.QColor(color)))
            r = it.boundingRect()
            dx = {"start": 0, "middle": -r.width() / 2, "end": -r.width()}[anchor]
            it.setPos(x + dx, y - r.height() / 2)
            if tip:
                it.setToolTip(tip)
            sc.addItem(it)
            return it

        text(d.title, 12, 20, "#1d2330", f=bold)
        text(d.summary, 12, 40, "#5d6677")
        group_pen = QtGui.QPen(QtGui.QColor("#1f5fbf"))
        group_pen.setWidthF(1.2)
        group_pen.setStyle(QtCore.Qt.DashLine)
        gfont = QtGui.QFont(font)
        gfont.setBold(True)
        for g in d.groups:
            fr = sc.addRect(g.x, g.y, g.w, g.h, group_pen)
            fr.setToolTip(f"{g.title}: a connected model used as a part here")
            text(g.title, g.x + 8, g.y - 9, "#1f5fbf", f=gfont)
        box_pen = QtGui.QPen(QtGui.QColor("#4a5568"))
        box_pen.setWidthF(1.5)
        for b in d.boxes:
            sc.addRect(b.x, b.y, b.w, b.h, box_pen)
            text(f"{b.title}  ({b.sub})", b.x + b.w / 2, b.y - 10, "#1d2330", "middle")
        wire_pen = QtGui.QPen(QtGui.QColor(dg.COLORS["wire"]))
        wire_pen.setWidthF(1.2)
        for w in d.wires:
            ln = sc.addLine(w.x1, w.y1, w.x2, w.y2, wire_pen)
            ln.setToolTip(w.tip)
        for p in d.ports:
            col = dg.COLORS["wire"] if p.status == "connected" else dg.COLORS[p.kind]
            name_col = dg.COLORS["dangling"] if p.status == "dangling" else "#1d2330"
            if p.edge == "L":
                text(p.name, p.x + 6, p.y, name_col, "start", tip=p.tip)
            else:
                text(p.name, p.x - 6, p.y, name_col, "end", tip=p.tip)
            mk = sc.addRect(p.x - 3, p.y - 3, 6, 6, QtGui.QPen(QtCore.Qt.NoPen),
                            QtGui.QBrush(QtGui.QColor(col)))
            mk.setToolTip(p.tip)
            if p.status != "connected":
                pen = QtGui.QPen(QtGui.QColor(col))
                pen.setWidthF(1.2)
                ox = p.x - 14 if p.edge == "L" else p.x + 14
                sc.addLine(p.x, p.y, ox, p.y, pen)
                if p.edge == "L":
                    text(p.text, ox - 4, p.y, col, "end", tip=p.tip)
                else:
                    text(p.text, ox + 4, p.y, col, "start", tip=p.tip)
        sc.setSceneRect(0, 0, d.width, d.height)
        self.lbl_summary.setText(d.summary)
        self.lbl_summary.setStyleSheet("font-weight:600" + (";color:#d62728" if d.counts.get("dangling")
                                                            else ""))

    def fit(self) -> None:
        r = self.scene.sceneRect()
        if r.isEmpty():
            return
        self.view.resetTransform()
        vw = max(1, self.view.viewport().width())
        k = min(1.0, vw / r.width())
        self.view.scale(k, k)  # fit the width; scroll down through the nets
        self.view.centerOn(r.center().x(), 0)

    def actual(self) -> None:
        self.view.resetTransform()

    def save_svg(self, path: Optional[str] = None) -> None:
        if not path:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save diagram", os.path.join(os.getcwd(), f"{self.alias}_diagram.svg"), "SVG (*.svg)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(self.dg.to_svg(self.diagram))
        self.main._status(f"saved {path}")

    def save_png(self, path: Optional[str] = None) -> None:
        if not path:
            path, _ = QtWidgets.QFileDialog.getSaveFileName(
                self, "Save diagram", os.path.join(os.getcwd(), f"{self.alias}_diagram.png"), "PNG (*.png)")
        if not path:
            return
        r = self.scene.sceneRect()
        img = QtGui.QImage(int(r.width() * 2), int(r.height() * 2), QtGui.QImage.Format_ARGB32)
        img.fill(QtGui.QColor("#ffffff"))
        painter = QtGui.QPainter(img)
        painter.setRenderHint(QtGui.QPainter.Antialiasing)
        painter.setRenderHint(QtGui.QPainter.TextAntialiasing)
        self.scene.render(painter, QtCore.QRectF(0, 0, img.width(), img.height()), r)
        painter.end()
        img.save(path)
        self.main._status(f"saved {path}")


def ensure_runtime_dir(env=None) -> str:
    """Give Qt a usable XDG_RUNTIME_DIR before it starts.

    On remote sessions (VNC, ssh -X, batch nodes, after su) the usual
    /run/user/<uid> is often missing or not ours, and Qt prints
    "QStandardPaths: error creating runtime directory ... permission denied"
    (harmless, but noisy).  Keep a usable one; else make a private one under
    the temp directory.  Returns the directory used ("" when none could be made).
    """
    import stat
    import tempfile

    env = os.environ if env is None else env
    if os.name != "posix":
        return env.get("XDG_RUNTIME_DIR", "")

    def usable(path: str) -> bool:
        try:
            st = os.stat(path)
        except OSError:
            return False
        return (stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid()
                and (st.st_mode & 0o077) == 0 and os.access(path, os.W_OK | os.X_OK))

    cur = env.get("XDG_RUNTIME_DIR", "")
    if cur and usable(cur):
        return cur
    user = env.get("USER") or env.get("LOGNAME") or str(os.getuid())
    path = os.path.join(tempfile.gettempdir(), f"runtime-{user}")
    try:
        os.makedirs(path, mode=0o700, exist_ok=True)
        if os.stat(path).st_uid == os.getuid():
            os.chmod(path, 0o700)
    except OSError:
        return ""
    if not usable(path):
        return ""
    env["XDG_RUNTIME_DIR"] = path
    return path


def main(argv=None) -> int:
    ensure_runtime_dir()
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication(sys.argv if argv is None else argv)
    win = MainWindow()
    args = (sys.argv[1:] if argv is None else argv[1:])
    for a in args:
        if a.lower().endswith(".json"):
            win.open_project(a)
        elif os.path.exists(a):
            win.add_model_files([a])
    win.show()
    return _exec(app)
