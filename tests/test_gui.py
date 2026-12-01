"""GUI smoke tests - drive the real widgets on Qt's offscreen platform."""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests import make_fixtures as fx  # noqa: E402

try:
    from chanxt.gui.qtcompat import QtCore, QtWidgets  # noqa: E402
    from chanxt.gui.app import MainWindow, PortMapDialog  # noqa: E402
    from chanxt.gui.widgets import set_combo  # noqa: E402

    QT_AVAILABLE = True
except ImportError as exc:  # pragma: no cover - depends on the environment
    QT_AVAILABLE = False
    QT_REASON = str(exc)

from chanxt.analysis import Key  # noqa: E402
from chanxt.project import ROLE_SIGNAL, ROLE_TERM  # noqa: E402
from chanxt.touchstone import read_touchstone  # noqa: E402

DATA = fx.DATA
REV_A = os.path.join(DATA, "lp5_revA.s41p")
REV_B = os.path.join(DATA, "lp5_revB.s41p")
NONAME = os.path.join(DATA, "lp5_noname.s41p")
MULTI = os.path.join(DATA, "multidrop.s9p")


@unittest.skipUnless(QT_AVAILABLE, "no Qt binding installed")
class GuiTests(unittest.TestCase):
    app = None

    @classmethod
    def setUpClass(cls):
        if not all(os.path.exists(p) for p in (REV_A, REV_B, NONAME, MULTI)):
            fx.main()
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.w = MainWindow()
        self.warnings = []
        self.w._warn = lambda t, m: self.warnings.append((t, m))  # no modal dialogs
        self.addCleanup(self.w.deleteLater)

    def _lp5x(self, w=None):
        w = w or self.w
        orig_item, orig_double = QtWidgets.QInputDialog.getItem, QtWidgets.QInputDialog.getDouble
        answers = iter(["SoC", "DRAM"])
        QtWidgets.QInputDialog.getItem = staticmethod(lambda *a, **k: (next(answers), True))
        QtWidgets.QInputDialog.getDouble = staticmethod(lambda *a, **k: (8.0, True))
        try:
            w.on_lp5x()
        finally:
            QtWidgets.QInputDialog.getItem = orig_item
            QtWidgets.QInputDialog.getDouble = orig_double

    def _loaded(self):
        self.w.add_model_files([REV_A, REV_B])
        self._lp5x()
        self.assertTrue(self.w.compute())
        return self.w

    def _row(self, table, net, col=0):
        for r in range(table.rowCount()):
            if table.item(r, col) and table.item(r, col).text() == net:
                return r
        self.fail(f"{net} not in the table")

    def _select(self, table, nets):
        self._select_rows(table, [self._row(table, n) for n in nets])

    def _select_rows(self, table, rows):
        table.clearSelection()
        mode = table.selectionMode()
        table.setSelectionMode(QtWidgets.QAbstractItemView.MultiSelection)
        for r in rows:
            table.selectRow(r)
        table.setSelectionMode(mode)

    def test_nets_tab_classifies_signal_and_termination(self):
        w = self.w
        w.add_model_files([REV_A])
        self.assertEqual(self.warnings, [])
        t = w.table_nets
        self.assertEqual(t.rowCount(), 21)
        self.assertEqual(t.cellWidget(self._row(t, "DQ0"), 3).currentData(), ROLE_SIGNAL)
        self.assertEqual(t.cellWidget(self._row(t, "VDDQ"), 3).currentData(), ROLE_TERM)
        self.assertEqual(t.cellWidget(self._row(t, "NC1"), 3).currentData(), ROLE_TERM)
        self.assertEqual(t.item(self._row(t, "DQ0"), 4).text(), "SoC, DRAM")
        self.assertIn("19 signal, 2 termination", w.lbl_nets.text())
        # a scenario exists from the start: every signal net SoC -> DRAM
        self.assertEqual([s.name for s in w.project.scenarios], ["DEFAULT"])
        d = w.table_dirs
        self.assertEqual(d.rowCount(), 19)
        self.assertEqual(d.cellWidget(self._row(d, "DQ0"), 3).currentText(), "SoC → DRAM")
        self.assertEqual(w.table_terms.rowCount(), 3)  # VDDQ x2, NC1

    def test_role_moves_a_net_between_the_tabs(self):
        w = self.w
        w.add_model_files([REV_A])
        self._select(w.table_nets, ["DQ7", "CA2"])
        w._set_roles(ROLE_TERM)
        self.assertEqual(w.project.role_of("DQ7"), ROLE_TERM)
        w._fill_dir_tab()
        w._fill_term_tab()
        self.assertEqual(w.table_dirs.rowCount(), 17)
        self.assertEqual(w.table_terms.rowCount(), 7)
        # a single role combo works too
        cb = w.table_nets.cellWidget(self._row(w.table_nets, "DQ7"), 3)
        cb.setCurrentIndex(cb.findData(ROLE_SIGNAL))
        self.assertEqual(w.project.role_of("DQ7"), ROLE_SIGNAL)
        self.assertTrue(w.stale)
        # find + select group
        w.nets_tools.edit_find.setText("CA")
        hidden = [w.table_nets.isRowHidden(r) for r in range(w.table_nets.rowCount())]
        self.assertEqual(hidden.count(False), 3)
        w.nets_tools.edit_find.setText("")
        set_combo(w.nets_tools.combo_group, "DQ")
        w.nets_tools.select_group()
        rows = {i.row() for i in w.table_nets.selectedIndexes()}
        self.assertEqual(len(rows), 8)

    def test_port_mapping_dialog_for_an_unnamed_file(self):
        w = self.w
        w.add_model_files([NONAME])
        self.assertIn("P1", w.project.all_nets())
        self.assertEqual(w.project.scenarios, [])  # no sides yet, so no scenario
        names = read_touchstone(REV_A).port_names
        dlg = PortMapDialog(w, 0)
        dlg.edit_a.setText("CTRL")
        dlg.edit_b.setText("MEM")
        dlg.set_sides()
        dlg.apply_nets([n.rsplit("_", 1)[0] for n in names])
        self.assertEqual(dlg.table.item(0, 2).text(), "DQ0")
        self.assertEqual(dlg.table.item(0, 3).text(), "CTRL")
        dlg.table.item(1, 3).setText("MEM2")  # hand edit writes through
        self.assertEqual(w.project.models[0].ports[1].loc, "MEM2")
        dlg.table.item(1, 3).setText("CTRL")
        dlg.close()
        w.project.sync_locations()
        w.refresh_all()
        self.assertEqual(w.project.locations, ["CTRL", "MEM"])
        self.assertEqual(w.table_nets.rowCount(), 21)
        self.assertEqual(w.table_nets.item(self._row(w.table_nets, "DQ3"), 4).text(), "CTRL, MEM")

    def test_signal_in_out_table(self):
        w = self._loaded()
        d = w.table_dirs
        self.assertEqual([d.horizontalHeaderItem(c).text() for c in range(3, d.columnCount())],
                         ["WRITE", "READ"])
        dq0, rdqs = self._row(d, "DQ0"), self._row(d, "RDQS0_t")
        self.assertEqual(d.cellWidget(dq0, 3).currentText(), "SoC → DRAM")
        self.assertEqual(d.cellWidget(dq0, 4).currentText(), "DRAM → SoC")
        self.assertEqual(d.cellWidget(rdqs, 3).currentText(), "DRAM → SoC")
        # one cell
        cb = d.cellWidget(self._row(d, "CA0"), 4)
        cb.setCurrentIndex(cb.findText("Quiet"))
        read = w.project.scenario("READ")
        self.assertTrue(w.project.resolve_direction(read, "CA0").quiet)
        # many rows at once
        set_combo(w.dirs_tools.combo_group, "DQ")
        w.dirs_tools.select_group()
        set_combo(w.combo_bulk_scen, "READ")
        set_combo(w.combo_bulk_dir, "SoC → DRAM")
        w.on_bulk_direction()
        self.assertEqual(w.project.resolve_direction(read, "DQ5").inp, "SoC")
        self.assertEqual(w.table_dirs.cellWidget(self._row(w.table_dirs, "DQ5"), 4).currentText(),
                         "SoC → DRAM")
        set_combo(w.dirs_tools.combo_group, "DQ")
        w.dirs_tools.select_group()
        w.on_swap()
        self.assertEqual(w.project.resolve_direction(read, "DQ5").inp, "DRAM")
        self.assertTrue(w.compute())
        self.assertEqual(w.analysis.slot("lp5_revA", "READ", "XT", "SoC", "CA0"), [])
        self.assertTrue(w.box_idle.isHidden())  # no multi-drop here

    def test_termination_tab(self):
        w = self._loaded()
        t = w.table_terms
        self.assertEqual([t.item(r, 0).text() for r in range(t.rowCount())], ["VDDQ", "VDDQ", "NC1"])
        self.assertEqual(t.item(0, 4).text(), "Short to GND")
        self.assertEqual(t.item(0, 6).text(), "group POWER")
        self._select_rows(t, [0, 1])
        set_combo(w.term_editor.combo, "c")  # C with no value is refused
        w.on_term_apply()
        self.assertEqual(w.project.resolve_term("VDDQ", "SoC").type, "short")
        w.term_editor.edits["c"].setText("10n")
        w.on_term_apply()
        self.assertEqual(w.table_terms.item(0, 4).text(), "C")
        self.assertAlmostEqual(w.project.resolve_term("VDDQ", "DRAM").c, 1e-8)
        self.assertEqual(w.table_terms.item(1, 6).text(), "this port")
        w.table_terms.selectRow(0)
        w.on_term_reset()
        self.assertEqual(w.project.resolve_term("VDDQ", "SoC").type, "short")
        self.assertEqual(w.project.resolve_term("VDDQ", "DRAM").type, "c")

    def test_multidrop_idle_load(self):
        w = self.w
        w.add_model_files([MULTI])
        self.assertEqual(w.project.locations, ["SoC", "DRAM0", "DRAM1"])
        d = w.table_dirs
        self.assertEqual(d.cellWidget(0, 3).currentText(), "SoC → DRAM0, DRAM1")
        self.assertFalse(w.box_idle.isHidden())
        cb = d.cellWidget(self._row(d, "DQ1"), 3)
        cb.setCurrentIndex(cb.findText("SoC → DRAM0"))
        set_combo(w.idle_editor.combo, "open")
        w.on_set_idle()
        self.assertEqual(w.project.scenarios[0].idle.type, "open")
        self.assertTrue(w.compute())
        keys = set(w.analysis.keys("multidrop"))
        self.assertIn(Key("DEFAULT", "PSXT", "DRAM0", "DQ1"), keys)
        self.assertNotIn(Key("DEFAULT", "PSXT", "DRAM1", "DQ1"), keys)
        self.assertIn(Key("DEFAULT", "PSXT", "DRAM1", "DQ0"), keys)

    def test_full_flow_select_matrix_breakdown_output(self):
        w = self._loaded()
        self.assertEqual(self.warnings, [])
        self.assertEqual([x.name for x in w.project.scenarios], ["WRITE", "READ"])
        self.assertIn("Computed", w.lbl_compute.text())
        w.apply_filter()
        n0 = len(w.selected)
        self.assertGreater(n0, 0)
        self.assertFalse(any(k.kind in ("NEXT", "FEXT", "XT") for k in w.selected))

        # facets: add per-aggressor NEXT with worst-2, victims DQ3 only
        w.f_kinds.set_checked(["NEXT"])
        w.edit_vpat.setText("DQ3")
        w.spin_k.setValue(2)
        w.apply_filter()
        self.assertEqual({(k.kind, k.obs) for k in w.selected}, {("NEXT", "SoC"), ("NEXT", "DRAM")})
        self.assertEqual(len(w.selected), 4)
        self.assertEqual(w.table_preview.rowCount(), 4)

        # untick a preview row
        item = w.table_preview.item(0, 0)
        key = Key(*item.data(QtCore.Qt.UserRole))
        item.setCheckState(QtCore.Qt.Unchecked)
        self.assertNotIn(key, w.selected)
        w.apply_filter()
        self.assertNotIn(key, w.selected)

        # matrix: tick a cell, toggle a row
        w.sel_tabs.setCurrentIndex(1)
        w.mx_model.setCurrentIndex(0)
        w.draw_matrix()
        mx = w._matrix
        r, c = mx.victims.index("DQ0"), mx.aggressors.index("DQ7")
        w.table_mx.item(r, c).setCheckState(QtCore.Qt.Checked)
        self.assertIn(mx.keys[r][c], w.selected)
        before = len(w.selected)
        w._mx_toggle(row=mx.victims.index("DQ5"))
        self.assertGreater(len(w.selected), before)
        w._mx_toggle(row=mx.victims.index("DQ5"))
        self.assertEqual(len(w.selected), before)

        # breakdown for WRITE / DQ3
        w.sel_tabs.setCurrentIndex(2)
        w.bd_scen.setCurrentIndex(w.bd_scen.findText("WRITE"))
        w.bd_victim.setCurrentIndex(w.bd_victim.findText("DQ3"))
        self.assertGreater(w.table_bd.rowCount(), 10)
        self.assertIn("WRITE PSXT@DRAM | DQ3", w.lbl_bd.text())
        w.bd_k.setValue(2)
        w._bd_add_topk()
        self.assertIn(Key("WRITE", "PSXT", "DRAM", "DQ3"), w.selected)
        self.assertIn(Key("WRITE", "XT", "DRAM", "DQ3", "DQ2", "SoC"), w.selected)
        w.bd_group.setChecked(True)
        self.assertEqual(w.table_bd.item(0, 1).text(), "DQ")

        # output
        w.edit_freqs.setText("1, 2 GHz")
        w.on_extract()
        self.assertEqual(w.table_vals.rowCount(), 2 * len(w.selected))
        html = os.path.join(self.tmp.name, "r.html")
        w.edit_html.setText(html)
        w.check_open.setChecked(False)
        w.split_checks["model"].setChecked(True)
        w.on_save_html()
        self.assertEqual(self.warnings, [])
        with open(html, encoding="utf-8") as fh:
            page = fh.read()
        data = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>',
                                    page, re.S).group(1))
        self.assertEqual([m["alias"] for m in data["models"]], ["lp5_revA", "lp5_revB"])
        self.assertIn("NEXT · lp5_revA", [p["title"] for p in data["panels"]])

        # save, reopen: the selection comes back
        proj = os.path.join(self.tmp.name, "p.json")
        w._save(proj)
        w2 = MainWindow()
        w2._warn = lambda t, m: self.warnings.append((t, m))
        self.addCleanup(w2.deleteLater)
        w2.open_project(proj)
        self.assertEqual(self.warnings, [])
        self.assertTrue(w2.compute())
        self.assertEqual(sorted(w2.selected), sorted(w.selected))
        self.assertTrue(w2.split_checks["model"].isChecked())
        self.assertEqual(w2.edit_freqs.text(), "1, 2 GHz")

    def test_presets(self):
        w = self._loaded()
        w.f_kinds.set_checked(["IL"])
        w.apply_filter()
        il = list(w.selected)
        w._ask_text = lambda *a, **k: "only IL"
        w.on_preset_save()
        w.f_kinds.set_checked(["RL"])
        w.apply_filter()
        self.assertNotEqual(w.selected, il)
        w.combo_preset.setCurrentIndex(w.combo_preset.findText("only IL"))
        w.on_preset_load()
        self.assertEqual(w.selected, il)

    def test_scenarios_and_speed(self):
        w = self._loaded()
        w._ask_text = lambda *a, **k: "TX"
        w.on_scen_add()
        self.assertIsNotNone(w.project.scenario("TX"))
        self.assertEqual(w.table_dirs.columnCount(), 3 + 3)
        w.spin_gbps.setValue(6.4)
        self.assertAlmostEqual(w.project.default_gbps, 6.4)
        self.assertTrue(w.compute())
        self.assertIn("TX", w.f_scens.values())
        self.assertIn("TX", w.f_scens.checked())  # a new scenario starts ticked
        orig = QtWidgets.QInputDialog.getItem
        QtWidgets.QInputDialog.getItem = staticmethod(lambda *a, **k: ("TX", True))
        try:
            w.on_scen_delete()
        finally:
            QtWidgets.QInputDialog.getItem = orig
        self.assertIsNone(w.project.scenario("TX"))


if __name__ == "__main__":
    unittest.main()
