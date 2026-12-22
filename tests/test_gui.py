"""GUI smoke tests - drive the real widgets on Qt's offscreen platform."""

from __future__ import annotations

import json
import os

import numpy as np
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
    from chanxt.gui.widgets import combo_value, set_combo  # noqa: E402

    QT_AVAILABLE = True
except ImportError as exc:  # pragma: no cover - depends on the environment
    QT_AVAILABLE = False
    QT_REASON = str(exc)

from chanxt.analysis import Key  # noqa: E402
from chanxt.project import DIR_IN, DIR_OUT, ROLE_TERM  # noqa: E402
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

    def _loaded(self):
        self.w.add_model_files([REV_A, REV_B])
        fx.lp5_scenarios(self.w.project, "SoC", "DRAM", gbps=8.0)  # WRITE / READ by port name
        self.w.refresh_all()
        self.assertTrue(self.w.compute())
        return self.w

    def _pick(self, picker, search):
        picker.edit.setText(search)
        picker.select_matches()
        return picker.selected()

    def _cell(self, picker, port, col):
        return picker.table.item(picker.rows.index(port), col).text()

    def test_ports_tab_signal_or_termination(self):
        w = self.w
        w.add_model_files([REV_A])
        self.assertEqual(self.warnings, [])
        pk = w.pick_role
        self.assertEqual(pk.table.rowCount(), 41)
        self.assertEqual(self._cell(pk, "DQ0_SoC", 3), "Signal")
        self.assertEqual(self._cell(pk, "VDDQ_SoC", 3), "Termination")
        self.assertEqual(self._cell(pk, "NC1_DRAM", 3), "Termination")
        self.assertEqual((self._cell(pk, "DQ0_SoC", 1), self._cell(pk, "DQ0_SoC", 2)), ("DQ0", "SoC"))
        self.assertIn("38 signal, 3 termination", w.lbl_nets.text())
        # search selects every match; a button sets them all
        self.assertEqual(len(self._pick(pk, "ca")), 6)  # CA0..2 at both sides
        w._set_roles(ROLE_TERM)
        self.assertEqual(w.project.role_of_port("CA1_DRAM"), ROLE_TERM)
        self.assertEqual(len(pk.selected()), 6)  # the selection survives the refresh
        w._fill_dir_tab()
        w._fill_term_tab()
        self.assertEqual(w.pick_dir.table.rowCount(), 32)
        self.assertEqual(w.pick_term.table.rowCount(), 9)
        # add matches, glob and regex
        self._pick(pk, "DQ7*")
        pk.edit.setText("re:^DMI")
        pk.select_matches(add=True)
        self.assertEqual(sorted(pk.selected()), ["DMI0_DRAM", "DMI0_SoC", "DQ7_DRAM", "DQ7_SoC"])
        pk.check_only.setChecked(True)
        shown = [r for r in range(pk.table.rowCount()) if not pk.table.isRowHidden(r)]
        self.assertEqual(len(shown), 2)
        # a scenario exists from the start: the first side drives
        self.assertEqual([s.name for s in w.project.scenarios], ["DEFAULT"])
        self.assertEqual(w.project.scenarios[0].ports["DQ0_SoC"], DIR_IN)
        self.assertNotIn("CA1_SoC", w.project.scenarios[0].ports)  # now a termination

    def test_port_mapping_dialog_for_an_unnamed_file(self):
        w = self.w
        w.add_model_files([NONAME])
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
        w._roles_changed()
        w.refresh_all()
        self.assertEqual(w.project.locations, ["CTRL", "MEM"])
        self.assertEqual(self._cell(w.pick_role, "P4", 2), "CTRL")
        self.assertEqual(self._cell(w.pick_role, "P4", 1), "DQ3")

    def test_signal_in_out(self):
        w = self._loaded()
        pk = w.pick_dir
        heads = [pk.table.horizontalHeaderItem(c).text() for c in range(3, pk.table.columnCount())]
        self.assertEqual(heads, ["WRITE", "READ"])
        self.assertEqual(self._cell(pk, "DQ0_SoC", 3), "IN")
        self.assertEqual(self._cell(pk, "DQ0_SoC", 4), "OUT")
        self.assertEqual(self._cell(pk, "RDQS0_t_DRAM", 3), "IN")
        # READ: make CA quiet (neither), then reverse the DQs
        set_combo(w.combo_scen, "READ")
        self._pick(pk, "CA0")
        w._set_dirs("")
        read = w.project.scenario("READ")
        self.assertNotIn("CA0_SoC", read.ports)
        self.assertEqual(self._cell(pk, "CA0_SoC", 4), "")
        self._pick(pk, "re:^DQ\\d+_SoC")
        w._set_dirs(DIR_IN)
        self._pick(pk, "re:^DQ\\d+_DRAM")
        w._set_dirs(DIR_OUT)
        self.assertEqual(read.ports["DQ5_SoC"], DIR_IN)
        self.assertIn("18 net(s) with IN and OUT", w.lbl_dir_check.text())  # CA0 is quiet
        self._pick(pk, "CA1_DRAM")
        w._set_dirs("")  # CA1 now has IN but no OUT
        self.assertIn("IN without OUT", w.lbl_dir_check.text())
        self.assertTrue(w.compute())
        self.assertEqual(w.analysis.slot("lp5_revA", "READ", "XT", "DRAM", "CA0"), [])
        self.assertEqual(w.analysis.slot("lp5_revA", "READ", "XT", "SoC", "DQ5"), [])
        self.assertTrue(w.analysis.slot("lp5_revA", "READ", "XT", "DRAM", "DQ5"))
        self.assertTrue(w.box_idle.isHidden())  # no multi-drop here

    def test_settings_per_model(self):
        w = self._loaded()  # lp5_revA and lp5_revB: the same port names
        self.assertEqual(w.scope, "")
        self.assertEqual([w.scope_combos[0].itemData(i) for i in range(3)], ["", "lp5_revA", "lp5_revB"])
        # tab 1, revB only: DQ7 becomes a termination there, revA keeps it as signal
        set_combo(w.scope_combos[0], "lp5_revB")
        self.assertEqual(w.scope, "lp5_revB")
        self.assertEqual(w.scope_combos[2].currentData(), "lp5_revB")  # same on tabs 2 and 3
        self._pick(w.pick_role, "re:^DQ7_")
        w._set_roles(ROLE_TERM)
        p = w.project
        self.assertEqual(p.role_of_port("DQ7_SoC", "lp5_revB"), ROLE_TERM)
        self.assertEqual(p.role_of_port("DQ7_SoC", "lp5_revA"), "signal")
        self.assertEqual(self._cell(w.pick_role, "DQ7_SoC", 4), "this model")
        # tab 3, revB only: short them
        self.assertIn("DQ7_SoC", w.pick_term.rows)
        self._pick(w.pick_term, "re:^DQ7_")
        set_combo(w.term_editor.combo, "short")
        w.on_term_apply()
        self.assertEqual(p.load_of_port("DQ7_SoC", "lp5_revB").type, "short")
        self.assertEqual(p.load_of_port("DQ7_SoC").type, "z0")
        # tab 2, revB only: DQ5 does not drive in WRITE there
        set_combo(w.combo_scen, "WRITE")
        self._pick(w.pick_dir, "DQ5_SoC")
        w._set_dirs("")
        wr = p.scenario("WRITE")
        self.assertEqual(p.dir_of(wr, "DQ5_SoC", "lp5_revB"), "")
        self.assertEqual(p.dir_of(wr, "DQ5_SoC", "lp5_revA"), "in")
        self.assertIn("this model", self._cell(w.pick_dir, "DQ5_SoC", 3 + p.scenarios.index(wr)))
        self.assertTrue(w.compute())
        a = w.analysis
        self.assertTrue(a.slot("lp5_revA", "WRITE", "XT", "DRAM", "DQ7"))
        self.assertEqual(a.slot("lp5_revB", "WRITE", "XT", "DRAM", "DQ7"), [])
        self.assertEqual(a.slot("lp5_revB", "WRITE", "XT", "DRAM", "DQ5"), [])
        self.assertTrue(a.slot("lp5_revA", "WRITE", "XT", "DRAM", "DQ5"))
        # the shared view says which models have their own setting
        set_combo(w.scope_combos[0], "")
        self.assertIn("own: lp5_revB", self._cell(w.pick_role, "DQ7_SoC", 4))
        # back to the shared setting, and saved / reopened
        set_combo(w.scope_combos[1], "lp5_revB")
        self._pick(w.pick_dir, "DQ5_SoC")
        w._set_dirs(None)
        self.assertEqual(p.dir_of(wr, "DQ5_SoC", "lp5_revB"), "in")
        path = os.path.join(self.tmp.name, "scoped.json")
        w._save(path)
        from chanxt.project import Project

        q = Project.load(path)
        self.assertEqual(q.role_of_port("DQ7_DRAM", "lp5_revB"), ROLE_TERM)
        self.assertEqual(q.load_of_port("DQ7_DRAM", "lp5_revB").type, "short")
        self.assertEqual(q.role_of_port("DQ7_DRAM", "lp5_revA"), "signal")
        # renaming / removing a model carries / drops its own settings
        w.list_models.setCurrentRow(1)
        w.edit_alias.setText("revB2")
        w.on_rename_model()
        self.assertEqual(p.role_of_port("DQ7_SoC", "revB2"), ROLE_TERM)
        w.on_remove_model()
        self.assertNotIn("revB2", p.model_role)

    def test_eye_correlation(self):
        w = self._loaded()
        for s in w.project.scenarios:
            s.vtf = True
        w.mark_stale()
        aliases = [m.alias for m in w.project.models]
        eye = os.path.join(self.tmp.name, "eye.csv")
        with open(eye, "w", encoding="utf-8") as fh:
            fh.write("Model,Scenario,Bit,Eye Width (ps),EH (mV)\n")
            for i, a in enumerate(aliases):
                for s in ("WRITE", "READ"):
                    for k, n in enumerate(["DQ0", "DQ1", "DQ2", "DQ3", "DQ4", "DQ5", "DQ6", "DQ7",
                                           "DMI0"]):
                        fh.write(f"{a},{s},{n},{50 + 3 * i + 0.5 * k},{70 - k}\n")
        w.tabs.setCurrentIndex(4)
        w.edit_eye.setText(eye)
        w.spin_eye_rise.setValue(30)
        set_combo(w.combo_eye_rise, "10-90")
        w.spin_eye_rx.setValue(0.6)
        w.check_open.setChecked(False)
        w.on_eye_correlate()
        self.assertEqual(self.warnings, [])
        self.assertEqual(len(w.eye_result.bits), 36)
        self.assertIn("36 bit(s) matched of 36 row(s) - 2 models analysed together",
                      w.lbl_eye.text())
        self.assertEqual(w.combo_eye_model.itemText(0), "(none: use the model column)")
        # 2 scenarios x 2 targets x (6 ranked readings + a fit per reading)
        self.assertEqual(w.table_eye.rowCount(), 2 * 2 * (6 + 2))
        self.assertEqual(w.table_eye.item(0, 2).text(), "1")
        self.assertEqual(w.table_eye.item(0, 12).text()[:4], "top:")
        self.assertEqual(w.table_eye.item(6, 3).text(), "3-term fit @Nyq")
        self.assertIn("by mechanism:", w.lbl_eye.text())
        self.assertEqual(w.combo_eye_rise.count(), 3)
        csv_path = os.path.join(self.tmp.name, "eye_out.csv")
        w.on_eye_csv(csv_path)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "eye_out_stats.csv")))
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "eye_out_xt.csv")))
        # values only, for the victims the filter keeps; every driven net still aggresses
        w.edit_eye_victims.setText("DQ1, DMI*")
        vals = os.path.join(self.tmp.name, "vals.csv")
        w.on_eye_values(vals)
        self.assertEqual(self.warnings, [])
        with open(vals, encoding="utf-8") as fh:
            self.assertEqual(len(fh.read().strip().splitlines()) - 1, 2 * 2 * 2)
        self.assertTrue(os.path.exists(os.path.join(self.tmp.name, "vals_xt.csv")))
        with open(os.path.join(self.tmp.name, "vals.html"), encoding="utf-8") as fh:
            self.assertIn("Who makes the crosstalk", fh.read())
        self.assertFalse(os.path.exists(os.path.join(self.tmp.name, "vals_stats.csv")))
        html = os.path.join(self.tmp.name, "eye.html")
        w.on_eye_html(html)
        with open(html, encoding="utf-8") as fh:
            page = fh.read()
            self.assertIn("Eye against each metric", page)
            self.assertIn("What the eye follows", page)
            self.assertIn("Who makes the crosstalk", page)
        # the settings are saved with the project and come back
        proj = os.path.join(self.tmp.name, "p.json")
        w._save(proj)
        w2 = MainWindow()
        w2._warn = lambda t, m: self.warnings.append((t, m))
        self.addCleanup(w2.deleteLater)
        w2.open_project(proj)
        self.assertEqual(w2.edit_eye.text(), eye)
        self.assertEqual(combo_value(w2.combo_eye_rise), "10-90")
        self.assertAlmostEqual(w2.spin_eye_rx.value(), 0.6)
        self.assertAlmostEqual(w2.spin_eye_rise.value(), 30.0)
        # the edge in UI: each unit keeps its own value
        self.assertEqual(combo_value(w2.combo_eye_rise_unit), "ps")
        set_combo(w2.combo_eye_rise_unit, "UI")
        self.assertEqual(w2.spin_eye_rise.suffix(), " UI")
        self.assertEqual(w2.spin_eye_rise.text(), "off")
        w2.spin_eye_rise.setValue(0.2)
        set_combo(w2.combo_eye_rise_unit, "ps")
        self.assertAlmostEqual(w2.spin_eye_rise.value(), 30.0)
        set_combo(w2.combo_eye_rise_unit, "UI")
        self.assertAlmostEqual(w2.spin_eye_rise.value(), 0.2)
        st = w2._eye_settings()
        self.assertEqual((st.rise_unit, st.rise_ui, st.rise_ps), ("UI", 0.2, 30.0))
        w2._save(proj)
        w3 = MainWindow()
        self.addCleanup(w3.deleteLater)
        w3.open_project(proj)
        self.assertEqual(combo_value(w3.combo_eye_rise_unit), "UI")
        self.assertAlmostEqual(w3.spin_eye_rise.value(), 0.2)
        self.assertEqual(w3.spin_eye_rise.suffix(), " UI")
        # a bad file is reported, not raised
        w2.edit_eye.setText(os.path.join(self.tmp.name, "missing.csv"))
        w2.on_eye_correlate()
        self.assertEqual(self.warnings[-1][0], "Eye data")

    def test_eye_correlation_sets(self):
        """pkg_ / full_ ch0 / ch1 loaded, the eye rows naming ch0 / ch1: two sets compared."""
        import shutil

        paths = []
        for alias, src in (("pkg_ch0", REV_A), ("pkg_ch1", REV_B), ("full_ch0", REV_B),
                           ("full_ch1", REV_A)):
            paths.append(os.path.join(self.tmp.name, alias + ".s41p"))
            shutil.copy(src, paths[-1])
        w = self.w
        w.add_model_files(paths)
        fx.lp5_scenarios(w.project, "SoC", "DRAM", gbps=8.0)
        for s in w.project.scenarios:
            s.vtf = True
        w.refresh_all()
        self.assertTrue(w.compute())
        eye = os.path.join(self.tmp.name, "eye.csv")
        with open(eye, "w", encoding="utf-8") as fh:
            fh.write("Channel,Scenario,Bit,Eye Width (ps)\n")
            for i, ch in enumerate(("ch0", "ch1")):
                for k, n in enumerate(["DQ0", "DQ1", "DQ2", "DQ3", "DQ4", "DQ5", "DQ6", "DQ7"]):
                    fh.write(f"{ch},WRITE,{n},{50 + 3 * i + 0.5 * k}\n")
        w.tabs.setCurrentIndex(4)
        w.edit_eye.setText(eye)
        w.check_open.setChecked(False)
        w.on_eye_correlate()
        self.assertEqual(self.warnings, [])
        self.assertEqual(w.eye_result.groups, ["pkg", "full"])
        self.assertIn("16 row(s) matched of 16 - 2 sets", w.lbl_eye.text())
        self.assertIn("WRITE - Eye width (ps) - sets pkg, full:", w.lbl_eye.text())
        t = w.table_eye
        self.assertEqual([t.item(r, 0).text() for r in range(2)], ["WRITE - sets"] * 2)
        self.assertEqual(sorted(t.item(r, 3).text().split(":")[0] for r in range(2)), ["full", "pkg"])
        self.assertTrue(t.item(0, 12).text().startswith("set "))
        self.assertEqual(t.item(2, 0).text(), "WRITE · pkg")
        self.assertEqual(t.rowCount(), 2 + 2 * (6 + 2))

    def test_vtf_in_a_scenario(self):
        w = self._loaded()
        set_combo(w.combo_scen, "WRITE")
        w.vtf_tx_editor.edits["r"].setText("40")
        set_combo(w.vtf_rx_editor.combo, "rc_parallel")
        w.vtf_rx_editor.edits["r"].setText("60")
        w.vtf_rx_editor.edits["c"].setText("0.5p")
        w.check_vtf.setChecked(True)
        s = w.project.scenario("WRITE")
        self.assertTrue(s.vtf)
        self.assertEqual((s.vtf_rx.type, s.vtf_rx.r, s.vtf_rx.c), ("rc_parallel", 60.0, 0.5e-12))
        self.assertIn("VTF on", w.lbl_vtf.text())
        self.assertTrue(w.compute())
        keys = w.analysis.keys("lp5_revA")
        self.assertTrue(any(k.kind == "VTF" and k.scen == "WRITE" for k in keys))
        self.assertFalse(any(k.kind == "VTF" and k.scen == "READ" for k in keys))
        self.assertIn("VTF", w.f_kinds.values())
        html = os.path.join(self.tmp.name, "vtf.html")
        w.edit_html.setText(html)
        w.check_open.setChecked(False)
        w.on_save_html()
        with open(html, encoding="utf-8") as fh:
            self.assertIn("WRITE VTF-IL | DQ3 SoC\\u2192DRAM", fh.read())
        # CA nets get their own Ron / ODT
        self._pick(w.pick_dir, "re:^CA")
        w.vtf_tx_editor.edits["r"].setText("48")
        set_combo(w.vtf_tx_editor.combo, "r")
        w._set_vtf_nets("tx")
        set_combo(w.vtf_rx_editor.combo, "r")
        w.vtf_rx_editor.edits["r"].setText("80")
        w._set_vtf_nets("rx")
        self.assertEqual(s.vtf_tx_of("CA1").r, 48.0)
        self.assertEqual(s.vtf_rx_of("CA1").r, 80.0)
        self.assertEqual(s.vtf_rx_of("DQ1").type, "rc_parallel")  # the default is untouched
        self.assertEqual(w.table_vtf_nets.rowCount(), 3)
        self.assertTrue(w.compute())
        self.assertTrue(any(k.kind == "VTF_RL" for k in w.analysis.keys("lp5_revA")))
        self._pick(w.pick_dir, "CA1")
        w._set_vtf_nets(None)
        self.assertNotIn("CA1", s.vtf_nets)
        # the VTF setup goes to a file and back into a project without it
        setup = os.path.join(self.tmp.name, "vtf_setup.json")
        w.on_vtf_save(setup)
        for x in w.project.scenarios:
            x.vtf, x.vtf_nets = False, {}
        w.on_vtf_load(setup)
        self.assertEqual(self.warnings, [])
        self.assertTrue(s.vtf)
        self.assertFalse(w.project.scenario("READ").vtf)
        self.assertEqual(s.vtf_tx_of("CA0").r, 48.0)
        self.assertTrue(w.check_vtf.isChecked() == w._scen().vtf)
        self.assertIn("Loaded vtf_setup.json", w.lbl_vtf.text())

    def test_save_with_terminations_applied(self):
        w = self._loaded()
        out = os.path.join(self.tmp.name, "revA_term.s38p")
        w.list_models.setCurrentRow(0)
        got = w.on_save_terminated(path=out, ask_add=False)
        self.assertEqual(got, out)
        net = read_touchstone(out)
        self.assertEqual(net.nports, 41 - 3)  # VDDQ x2 and NC1 removed
        self.assertNotIn("VDDQ_SoC", net.port_names)
        self.assertIn("DQ0_SoC", net.port_names)
        self.assertIn("largest difference", w.last_term_check)
        self.assertIn("full matrix 38x38", w.last_term_check)
        self.assertEqual(self.warnings, [])  # the check passed
        # from tab 3 with a model chosen under Apply to
        set_combo(w.scope_combos[2], "lp5_revB")
        out2 = os.path.join(self.tmp.name, "revB_term.s38p")
        self.assertEqual(w.on_save_terminated(w.scope, path=out2, ask_add=False), out2)

    def test_termination_tab(self):
        w = self._loaded()
        pk = w.pick_term
        self.assertEqual(pk.rows, ["VDDQ_SoC", "VDDQ_DRAM", "NC1_DRAM"])
        self.assertEqual(self._cell(pk, "VDDQ_SoC", 3), "Short to GND")
        self.assertEqual(self._cell(pk, "VDDQ_SoC", 4), "default")
        self._pick(pk, "vddq")
        set_combo(w.term_editor.combo, "c")  # C with no value is refused
        w.on_term_apply()
        self.assertEqual(w.project.load_of_port("VDDQ_SoC").type, "short")
        w.term_editor.edits["c"].setText("10n")
        w.on_term_apply()
        self.assertEqual(self._cell(pk, "VDDQ_SoC", 3), "C C=10n")
        self.assertAlmostEqual(w.project.load_of_port("VDDQ_DRAM").c, 1e-8)
        self.assertEqual(self._cell(pk, "VDDQ_DRAM", 4), "shared")
        self._pick(pk, "VDDQ_SoC")
        w.on_term_reset()
        self.assertEqual(w.project.load_of_port("VDDQ_SoC").type, "short")
        self.assertEqual(w.project.load_of_port("VDDQ_DRAM").type, "c")

    def test_multidrop_idle_load(self):
        w = self.w
        w.add_model_files([MULTI])
        self.assertEqual(w.project.locations, ["SoC", "DRAM0", "DRAM1"])
        self.assertFalse(w.box_idle.isHidden())
        pk = w.pick_dir
        self.assertEqual(self._cell(pk, "DQ1_DRAM1", 3), "OUT")
        self._pick(pk, "DQ1_DRAM1")
        w._set_dirs("")  # write to rank 0 only for DQ1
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
        self.assertFalse(any(k.kind == "XT" for k in w.selected))
        self.assertFalse(any(not k.scen for k in w.selected))  # scenario curves only

        # facets: per-aggressor XT, worst-2, victims DQ3 only
        w.f_kinds.set_checked(["XT"])
        w.edit_vpat.setText("DQ3")
        w.spin_k.setValue(2)
        w.apply_filter()
        self.assertEqual({(k.scen, k.obs) for k in w.selected}, {("READ", "SoC"), ("WRITE", "DRAM")})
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
        set_combo(w.mx_scen, "WRITE")
        set_combo(w.mx_obs, "DRAM")  # WRITE victims DQ/DM are received at DRAM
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
        self.assertEqual(w.table_bd.item(0, 2).text(), "FEXT")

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
        self.assertIn("WRITE XT · lp5_revA", [p["title"] for p in data["panes"]])
        self.assertGreater(len(data["keys"]), len(w.selected))  # every curve is in the page
        w.check_all_curves.setChecked(False)
        w.on_save_html()
        with open(html, encoding="utf-8") as fh:
            small = json.loads(re.search(r'<script type="application/json" id="data">(.*?)</script>',
                                         fh.read(), re.S).group(1))
        self.assertEqual(len(small["keys"]), len(w.selected))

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
        self.assertEqual(w.combo_scen.currentText(), "TX")
        self.assertEqual(w.pick_dir.table.columnCount(), 3 + 3)
        w.spin_gbps.setValue(6.4)
        self.assertAlmostEqual(w.project.default_gbps, 6.4)
        # another speed for the nets of the selected ports
        self._pick(w.pick_dir, "re:^CS")
        w.spin_net_gbps.setValue(1.6)
        w._set_net_speed(True)
        self.assertEqual(w.project.net_gbps["CS0"], 1.6)
        self.assertEqual(w.table_speed.item(w.table_speed.rowCount() - 1, 0).text(), "CS0")
        self.assertAlmostEqual(w.project.nyquist_hz("CS0"), 0.8e9)
        w._set_net_speed(False)
        self.assertNotIn("CS0", w.project.net_gbps)
        self.assertTrue(w.compute())
        self.assertIn("TX", w.f_scens.values())
        self.assertIn("TX", w.f_scens.checked())  # a new scenario starts ticked
        w.on_scen_delete()
        self.assertIsNone(w.project.scenario("TX"))

    # -- connecting package + board ------------------------------------

    def _pkg_board(self):
        import importlib

        import numpy as np

        from chanxt.gui import qtcompat
        from chanxt.touchstone import Network, write_touchstone, y_to_s
        from tests.test_connect import rc_y

        f = np.linspace(1e8, 10e9, 41)
        nets = ["DQ0", "DQ1", "DQ2"]
        out = []
        for nm, sides, seed in (("pkg", ("die", "bga"), 7), ("brd", ("ball", "dram"), 8)):
            names = [f"{n}_{s}" for s in sides for n in nets]
            z = np.full(len(names), 50.0)
            path = os.path.join(self.tmp.name, f"{nm}.s6p")
            write_touchstone(Network(freq=f, s=y_to_s(rc_y(f, 6, seed), z), z0=z,
                                     port_names=names), path)
            out.append(path)
        self.QtTest = importlib.import_module(qtcompat.BINDING + ".QtTest")
        return out

    def _click(self, table, row, mod=None):
        it = table.item(row, 1)
        pos = table.visualItemRect(it).center()
        mod = mod if mod is not None else QtCore.Qt.NoModifier
        self.QtTest.QTest.mouseClick(table.viewport(), QtCore.Qt.LeftButton, mod, pos)

    def test_connect_dialog(self):
        from chanxt.gui.app import ConnectDialog

        pkg, brd = self._pkg_board()
        w = self.w
        w.add_model_files([pkg, brd])
        dlg = ConnectDialog(w)
        self.assertEqual(dlg.parts(), ["pkg", "brd"])
        (la, sa), (lb, sb) = dlg.side
        self.assertEqual(la.combo_model.currentText(), "pkg")
        self.assertEqual(lb.combo_model.currentText(), "brd")
        # Shift run dragged upwards on A: picked bottom to top
        self._click(la.table, 5)
        self._click(la.table, 3, QtCore.Qt.ShiftModifier)
        self.assertEqual(la.ordered(), ["DQ2_bga", "DQ1_bga", "DQ0_bga"])
        # Ctrl clicks on B: click order
        self._click(lb.table, 2)
        self._click(lb.table, 0, QtCore.Qt.ControlModifier)
        self._click(lb.table, 1, QtCore.Qt.ControlModifier)
        self.assertEqual(lb.ordered(), ["DQ2_ball", "DQ0_ball", "DQ1_ball"])
        self.assertTrue(dlg.btn_add.isEnabled())
        dlg.add_connection()
        self.assertEqual(dlg.links, [["pkg", "DQ2_bga", "brd", "DQ2_ball"],
                                     ["pkg", "DQ1_bga", "brd", "DQ0_ball"],
                                     ["pkg", "DQ0_bga", "brd", "DQ1_ball"]])
        self.assertTrue(la.table.isRowHidden(3))  # connected ports are hidden
        # fix the two crossed ones: remove, then auto-match by net
        dlg.table.selectRow(1)
        self.QtTest.QTest.keyClick(dlg.table, QtCore.Qt.Key_Down, QtCore.Qt.ShiftModifier)
        dlg.remove_selected()
        self.assertEqual(len(dlg.links), 1)
        self.assertEqual(sa.currentText(), "bga")
        self.assertEqual(sb.currentText(), "ball")
        dlg.auto_match()
        self.assertEqual(dlg.table.item(1, 5).text(), "exact net name")
        self.assertEqual(dlg.table.item(0, 5).text(), "manual")
        self.assertEqual(sorted(dlg.links), [["pkg", "DQ0_bga", "brd", "DQ0_ball"],
                                             ["pkg", "DQ1_bga", "brd", "DQ1_ball"],
                                             ["pkg", "DQ2_bga", "brd", "DQ2_ball"]])
        # search picks in file order
        dlg.check_hide.setChecked(False)
        la.edit.setText("_die")
        la.select_matches()
        self.assertEqual(la.ordered(), ["DQ0_die", "DQ1_die", "DQ2_die"])
        dlg.edit_name.setText("ch")
        dlg.on_ok()
        self.assertEqual(self.warnings, [])
        spec = dlg.result_spec
        self.assertEqual(spec.alias, "ch")
        self.assertEqual(w.networks["ch"].nports, 6)
        self.assertEqual([m.analyse for m in w.project.models], [False, False, True])
        self.assertEqual(w.project.port_names(), w.networks["ch"].port_names)
        # a part cannot be removed while used
        w.list_models.setCurrentRow(0)
        w.on_remove_model()
        self.assertEqual(len(w.project.models), 3)
        self.assertTrue(self.warnings)
        # renaming a part follows into the connections; save and reopen
        w.edit_alias.setText("package")
        w.on_rename_model()
        self.assertEqual(w.project.models[2].parts, ["package", "brd"])
        self.assertTrue(all(link[0] == "package" for link in spec.links))
        path = os.path.join(self.tmp.name, "proj.json")
        w._save(path)
        w2 = MainWindow()
        self.addCleanup(w2.deleteLater)
        w2._warn = w._warn
        w2.open_project(path)
        self.assertIn("ch", w2.networks)
        self.assertTrue(w2.compute())
        self.assertEqual(list(w2.analysis.models), ["ch"])
        # editing reopens the same connections
        dlg2 = ConnectDialog(w2, w2.project.models[2])
        self.assertEqual(len(dlg2.links), 3)
        self.assertEqual(dlg2.parts(), ["package", "brd"])
        # the diagram: one row per net, a wire per connection, nothing dangling
        from chanxt.gui.app import DiagramDialog

        w2.list_models.setCurrentRow(2)
        dd = DiagramDialog(w2, "ch")
        self.assertEqual(dd.diagram.counts["connections"], 3)
        self.assertEqual(dd.diagram.counts["nets"], 3)
        self.assertEqual(dd.diagram.counts["dangling"], 0)
        self.assertEqual(len(dd.diagram.boxes), 2)
        dd.edit_filter.setText("DQ1")
        dd.redraw()
        self.assertEqual(dd.diagram.counts["nets"], 1)
        svg = os.path.join(self.tmp.name, "d.svg")
        png = os.path.join(self.tmp.name, "d.png")
        dd.save_svg(svg)
        dd.save_png(png)
        self.assertTrue(os.path.getsize(svg) > 500 and os.path.getsize(png) > 1000)
        # a preview from the Connect dialog with one connection taken out
        dlg2.links = dlg2.links[1:]
        pv = DiagramDialog(w2, "ch", parts=dlg2.parts(), links=dlg2.links)
        self.assertEqual(pv.diagram.counts["dangling"], 2)
        pv.check_problems.setChecked(True)
        self.assertEqual(pv.diagram.counts["nets"], 1)

    # -- TDR ---------------------------------------------------------------

    def test_sbr_tab(self):
        """Tab 7: pick nets, give them a bit, run, save; the choice is kept in the project."""
        w = self._loaded()
        w.tabs.setCurrentIndex(6)
        sp = w.sbr_panel
        sp.combo_scen.setCurrentText("WRITE")
        self.assertIn("DQ3", sp.pick.rows)
        self.assertEqual(self._cell(sp.pick, "DQ3", 1), "DQ3_SoC")
        self.assertEqual(self._cell(sp.pick, "DQ3", 3), "DQ3_DRAM")
        self.assertEqual(self._cell(sp.pick, "CA0", 4), "2")  # its own rate, a quarter
        self._pick(sp.pick, "DQ3")
        sp._set_bits("010")
        self._pick(sp.pick, "re:^DQ[45]$")
        sp._set_bits("101")
        self.assertEqual(self._cell(sp.pick, "DQ4", 5), "101")
        sp._cycle(sp.pick.rows.index("DQ5"), 5)  # 101 -> quiet
        self.assertEqual(w.project.sbr["bits"], {"DQ3": "010", "DQ4": "101"})
        sp.spin_rise.setValue(0.2)
        sp.spin_rx.setValue(0.75)
        sp.f_models.set_checked(["lp5_revA"])
        sp.run()
        self.assertEqual(self.warnings, [])
        self.assertTrue(sp.curves)
        self.assertEqual({c.model for c in sp.curves}, {"lp5_revA"})
        self.assertEqual(sp.table.rowCount(), len(sp.curves))
        roles = {(c.net, c.loc): c.role for c in sp.curves}
        self.assertEqual(roles[("DQ3", "DRAM")], "thru")
        self.assertEqual(roles[("DQ4", "SoC")], "driver")
        self.assertEqual(roles[("DQ2", "SoC")], "NEXT")
        html = os.path.join(self.tmp.name, "sbr.html")
        sp.check_open.setChecked(False)
        sp.save_html(html)
        sp.save_csv(os.path.join(self.tmp.name, "sbr.csv"))
        sp.save_table(os.path.join(self.tmp.name, "sbr_table.csv"))
        for name in ("sbr.html", "sbr.csv", "sbr_table.csv"):
            self.assertTrue(os.path.getsize(os.path.join(self.tmp.name, name)) > 0, name)
        # saved and loaded with the project
        path = os.path.join(self.tmp.name, "p.json")
        sp.spin_rx.setValue(0.5)  # not stored until the project is saved
        w._save(path)
        with open(path) as fh:
            saved = json.load(fh)
        self.assertEqual(saved["sbr"]["bits"], {"DQ3": "010", "DQ4": "101"})
        self.assertEqual(saved["sbr"]["rx_bw"], 0.5)
        sp.spin_rx.setValue(0.0)
        w.open_project(path)
        self.assertEqual(w.sbr_panel.spin_rx.value(), 0.5)
        self.assertEqual(self._cell(w.sbr_panel.pick, "DQ3", 5), "010")
        # breakdown: mark DQ3 (button) and DQ4 (double-click on its Break down cell)
        sp = w.sbr_panel
        sp.f_models.set_checked(["lp5_revA"])
        self._pick(sp.pick, "DQ3")
        sp._set_split(True)
        sp._cycle(sp.pick.rows.index("DQ4"), 6)
        self.assertEqual(self._cell(sp.pick, "DQ4", 6), "yes")
        self.assertEqual(w.project.sbr["split"], ["DQ3", "DQ4"])
        sp._cycle(sp.pick.rows.index("DQ4"), 6)
        self.assertEqual(w.project.sbr["split"], ["DQ3"])
        sp.run()
        self.assertEqual(sp.res_tabs.tabText(1), "Breakdown (2)")  # DQ3 at DRAM and SoC
        bt = sp.btable
        self.assertEqual([bt.item(r, 5).text() for r in range(3)], ["total", "own", "aggressor"])
        self.assertEqual((bt.item(0, 1).text(), bt.item(0, 2).text()), ("DQ3", "DRAM"))
        self.assertEqual(bt.item(2, 6).text(), "DQ4")
        total, own = float(bt.item(0, 11).text()), float(bt.item(1, 11).text())
        aggr = next(float(bt.item(r, 11).text()) for r in range(bt.rowCount())
                    if bt.item(r, 5).text() == "aggressors")
        self.assertAlmostEqual(total, own + aggr, delta=0.02)
        out = os.path.join(self.tmp.name, "bd.csv")
        sp.save_breakdown(out)
        self.assertTrue(os.path.getsize(out) > 100)
        sp._all_quiet()
        self.assertEqual(w.project.sbr["bits"], {})
        sp.run()
        self.assertTrue(self.warnings and self.warnings[-1][0] == "SBR")

    def test_sbr_spice(self):
        """Tab 7 with the SPICE engine: decks run by a stand-in simulator, read back while
        the window waits, shown next to the built-in waveforms."""
        import time

        from chanxt.touchstone import write_touchstone
        from tests.test_sbr import resistive_net, resistive_scenario

        path = os.path.join(self.tmp.name, "rn.s7p")
        write_touchstone(resistive_net(), path)
        w = self.w
        w.add_model_files([path])
        w.project.scenarios = [resistive_scenario()]
        w.project.default_gbps = 8.0
        w.stale = True
        w.tabs.setCurrentIndex(6)
        sp = w.sbr_panel
        sp.refresh()
        sp.combo_scen.setCurrentText("W")
        self.assertIn("every net but the 1 with their own driver / receiver", sp.lbl_term.text())
        sp._set_bits("010", ["A"])
        sp._set_bits("101", ["B"])
        self.assertFalse(sp.spice_fields.isVisibleTo(sp))
        sp.run()
        self.assertEqual(self.warnings, [])
        n = len(sp.curves)
        self.assertEqual(n, 8)  # A and B: input, driver, thru; C: NEXT, FEXT
        src = next(c for c in sp.curves if c.net == "A" and c.role == "input")
        self.assertEqual((src.port, src.side, src.base), ("A@src", "SRC", 0.0))
        self.assertEqual([sp.table.item(r, 4).text() for r in range(sp.table.rowCount())].count(
            "input"), 2)
        set_combo(sp.combo_engine, "spice")
        self.assertTrue(sp.spice_fields.isVisibleTo(sp))
        sp.edit_dir.setText(os.path.join(self.tmp.name, "run"))
        sim = os.path.join(os.path.dirname(os.path.abspath(__file__)), "spice_lite.py")
        sp.edit_cmd.setText(f"{sys.executable} {sim} {{deck}}")
        sp.run()
        self.assertEqual(self.warnings, [])
        self.assertTrue(sp._timer.isActive())
        self.assertFalse(sp.btn_run.isEnabled())
        t0 = time.time()
        while sp._timer.isActive() and time.time() - t0 < 30:
            self.app.processEvents()
            time.sleep(0.05)
        self.assertFalse(sp._timer.isActive(), sp.log.toPlainText())
        self.assertTrue(sp.btn_run.isEnabled())
        self.assertEqual(sorted({c.source for c in sp.curves}), ["builtin", "spice"])
        self.assertEqual(len(sp.curves), 2 * n)
        self.assertEqual(sp.table.rowCount(), 2 * n)
        self.assertIn("8 from SPICE", sp.lbl_run.text())
        cs = {(c.net, c.loc, c.source): c for c in sp.curves}
        a, b = cs[("A", "DRAM", "spice")], cs[("A", "DRAM", "builtin")]
        np.testing.assert_allclose(a.volt, b.volt[:len(a.volt)], atol=0.012)
        a, b = cs[("B", "src", "spice")], cs[("B", "src", "builtin")]
        np.testing.assert_allclose(a.volt, b.volt[:len(a.volt)], atol=1e-8)
        out = os.path.join(self.tmp.name, "sbr.html")
        sp.check_open.setChecked(False)
        sp.save_html(out)
        with open(out, encoding="utf-8") as fh:
            self.assertIn("rn (SPICE)", fh.read())
        # saved with the project
        pj = os.path.join(self.tmp.name, "p.json")
        w._save(pj)
        with open(pj) as fh:
            d = json.load(fh)
        self.assertEqual((d["sbr"]["engine"], d["sbr"]["work_dir"]),
                         ("spice", os.path.join(self.tmp.name, "run")))
        # an earlier run read back from the work dir
        sp.clear_results()
        self.assertEqual(sp.table.rowCount(), 0)
        sp.load_results()
        self.assertEqual(len(sp.curves), n)
        # other bits: the built-in run drops the SPICE waveforms of the old setup (read
        # back from the work dir their bits are not known, so a SPICE run's are used)
        set_combo(sp.combo_engine, "builtin")
        st = sp.settings()
        st.bits = {"A": "010", "B": "101"}
        sp._ran_with["spice"] = st
        sp._set_bits("010", ["C"])
        sp.run()
        self.assertEqual({c.source for c in sp.curves}, {"builtin"})

    def test_tdr_builtin_and_spice(self):
        import time

        from chanxt.touchstone import write_touchstone
        from tests.test_tdr import two_lines

        net = two_lines()
        path = os.path.join(self.tmp.name, "lines.s4p")
        write_touchstone(net, path)
        w = self.w
        w.add_model_files([path])
        w.tabs.setCurrentIndex(5)
        tp = w.tdr_panel
        self.assertEqual(tp.f_models.values(), ["lines"])
        self._pick(tp.pick, "_SoC")
        tp._drive(True)
        self.assertEqual(tp.settings().ports, ["A_SoC", "B_SoC"])
        tp.spin_rise.setValue(20)
        tp.spin_stop.setValue(1.0)
        tp.run()
        self.assertEqual(self.warnings, [])
        self.assertEqual(tp.table.rowCount(), 2)
        c = tp.curves[("lines", "A_SoC", "builtin")]
        self.assertAlmostEqual(float(np.interp(100e-12, c.time, c.ohm)), 40.0, delta=1.0)
        # SPICE path with a stand-in simulator that prints a matched (0.5 V) table
        fake = os.path.join(self.tmp.name, "fakesim.py")
        with open(fake, "w") as fh:
            fh.write(FAKE_SIM)
        set_combo(tp.combo_engine, "spice")
        tp.edit_dir.setText(os.path.join(self.tmp.name, "run"))
        tp.edit_cmd.setText(f"{sys.executable} {fake} {{deck}}")
        tp.spin_per.setValue(1)
        tp.run()
        self.assertTrue(tp._timer.isActive())
        t0 = time.time()
        while tp._timer.isActive() and time.time() - t0 < 20:
            self.app.processEvents()
            time.sleep(0.05)
        self.assertFalse(tp._timer.isActive())
        self.assertIn(("lines", "B_SoC", "spice"), tp.curves)
        s = tp.curves[("lines", "B_SoC", "spice")]
        self.assertAlmostEqual(float(s.ohm[len(s.ohm) // 2]), 50.0, delta=0.01)
        self.assertEqual(tp.table.rowCount(), 4)
        # CSV: every curve, or only the rows selected
        out = os.path.join(self.tmp.name, "tdr.csv")
        tp.save_csv(out)
        with open(out, encoding="utf-8-sig") as fh:
            head = fh.readline().strip().split(",")
        self.assertEqual(len(head), 1 + 2 * 4)
        self.assertIn("lines (SPICE)|B_SoC Z (Ω)", head)
        tp.table.clearSelection()
        row = next(r for r in range(4) if (tp.table.item(r, 1).text(), tp.table.item(r, 2).text())
                   == ("A_SoC", "builtin"))
        tp.table.setRangeSelected(QtWidgets.QTableWidgetSelectionRange(row, 0, row, 5), True)
        tp.save_csv(out)
        with open(out, encoding="utf-8-sig") as fh:
            head = fh.readline().strip().split(",")
        self.assertEqual(head, ["time_ps", "A_SoC Z (Ω)", "A_SoC V"])
        tp.table.clearSelection()
        out = os.path.join(self.tmp.name, "tdr.html")
        tp.save_html(out)
        self.assertTrue(os.path.getsize(out) > 1000)
        # settings and driven ports are saved with the project
        pj = os.path.join(self.tmp.name, "p.json")
        w._save(pj)
        with open(pj) as fh:
            d = json.load(fh)
        self.assertEqual(d["tdr"]["ports"], ["A_SoC", "B_SoC"])
        self.assertEqual(d["tdr"]["engine"], "spice")
        # an earlier run's listings can be read back
        tp.clear_results()
        tp.load_results()
        self.assertEqual(tp.table.rowCount(), 2)

    def test_runtime_dir_for_qt(self):
        from chanxt.gui.app import ensure_runtime_dir

        if os.name != "posix":
            self.skipTest("POSIX only")
        # a runtime dir we cannot use (the /run/user/<uid> case): a private one is made
        missing = os.path.join(self.tmp.name, "no", "such", "dir")
        env = {"XDG_RUNTIME_DIR": missing, "USER": "chanxt_test"}
        got = ensure_runtime_dir(env)
        self.assertTrue(got.endswith("runtime-chanxt_test"))
        self.assertEqual(env["XDG_RUNTIME_DIR"], got)
        self.assertEqual(os.stat(got).st_mode & 0o777, 0o700)
        # one others can read is not used either (Qt wants 0700)
        open_dir = os.path.join(self.tmp.name, "open")
        os.makedirs(open_dir)
        os.chmod(open_dir, 0o755)
        env = {"XDG_RUNTIME_DIR": open_dir, "USER": "chanxt_test"}
        self.assertEqual(ensure_runtime_dir(env), got)
        # a usable one is kept as it is
        mine = os.path.join(self.tmp.name, "rt")
        os.makedirs(mine, mode=0o700)
        os.chmod(mine, 0o700)
        env = {"XDG_RUNTIME_DIR": mine}
        self.assertEqual(ensure_runtime_dir(env), mine)
        # unset: made as well
        env = {"USER": "chanxt_test"}
        self.assertEqual(ensure_runtime_dir(env), got)

    def _run_and_watch(self, tp, seconds):
        """Run the TDR panel's SPICE path; return the longest the window went without
        processing events (its responsiveness) and whether it finished."""
        import time

        gaps, last = [0.0], [time.time()]

        def beat():
            now = time.time()
            gaps.append(now - last[0])
            last[0] = now

        hb = QtCore.QTimer()
        hb.setInterval(50)
        hb.timeout.connect(beat)
        hb.start()
        tp.run()
        t0 = time.time()
        while tp._timer.isActive() and time.time() - t0 < seconds:
            self.app.processEvents()
            time.sleep(0.01)
        hb.stop()
        return max(gaps), not tp._timer.isActive()

    def _tdr_ready(self, script):
        from chanxt.touchstone import write_touchstone
        from tests.test_tdr import two_lines

        path = os.path.join(self.tmp.name, "lines.s4p")
        write_touchstone(two_lines(), path)
        w = self.w
        w.add_model_files([path])
        tp = w.tdr_panel
        self._pick(tp.pick, "_SoC")
        tp._drive(True)
        fake = os.path.join(self.tmp.name, "sim.py")
        with open(fake, "w") as fh:
            fh.write(script)
        set_combo(tp.combo_engine, "spice")
        tp.edit_dir.setText(os.path.join(self.tmp.name, "run"))
        tp.edit_cmd.setText(f"{sys.executable} {fake} {{deck}}")
        return tp

    def test_tdr_window_stays_responsive_when_the_listing_is_not_understood(self):
        """No finish line and no curves: the wait goes on (a quiet run is not a
        finished one), with one "still waiting" note, and the window stays usable."""
        tp = self._tdr_ready(BIG_UNREADABLE_SIM)
        tp.QUIET_S = 3.0
        worst, finished = self._run_and_watch(tp, 12)
        self.assertFalse(finished, "a run with no finish line must not be taken as done")
        self.assertLess(worst, 1.0, f"the window froze for {worst:.1f} s")
        log = tp.log.toPlainText()
        self.assertEqual(log.count("still waiting"), 1)
        self.assertIn("tdr.lis", log)
        self.assertIn("0 table(s)", log)
        tp.btn_stop.click()
        self.assertFalse(tp._timer.isActive())
        self.assertIn("stopped waiting", tp.log.toPlainText())

    def test_tdr_failed_run(self):
        tp = self._tdr_ready(FAILED_SIM)
        worst, finished = self._run_and_watch(tp, 30)
        self.assertTrue(finished)
        self.assertIn("FAILED", tp.log.toPlainText())

    def test_tdr_primesim_pt0_and_log(self):
        """PrimeSim: the .print table in tdr.pt0 (no x / y), the end in tdr.log."""
        tp = self._tdr_ready(PRIMESIM_SIM)
        worst, finished = self._run_and_watch(tp, 40)
        self.assertTrue(finished)
        self.assertEqual(sorted(p for _, p, _ in tp.curves), ["A_SoC", "B_SoC"])
        c = tp.curves[("lines", "B_SoC", "spice")]
        self.assertAlmostEqual(float(c.ohm[len(c.ohm) // 2]), 50.0, delta=0.01)
        self.assertIn("tdr.pt0", tp.log.toPlainText())
        # read again later from the work dir
        tp.clear_results()
        tp.load_results()
        self.assertEqual(tp.table.rowCount(), 2)

    def test_tdr_chatty_launcher(self):
        tp = self._tdr_ready(CHATTY_SIM)
        worst, finished = self._run_and_watch(tp, 40)
        self.assertTrue(finished)
        self.assertLess(worst, 1.0, f"the window froze for {worst:.1f} s")
        self.assertEqual(len(tp.curves), 2)
        out = os.path.join(self.tmp.name, "run", "lines", "tdr", "chanxt_launcher.log")
        self.assertGreater(os.path.getsize(out), 10_000_000)  # the full output is kept


# a run that finishes but writes a big listing this reader does not understand
BIG_UNREADABLE_SIM = """import os, sys
base = os.path.splitext(sys.argv[1])[0]
with open(base + ".lis", "w") as fh:
    for i in range(600000):
        fh.write("  step %d  time= %.6e  dt= 1.000e-12  iter= 3  newton converged\\n" % (i, i * 1e-12))
    fh.write("  bye\\n")
"""

# PrimeSim stops half-way: a partial .pt0 and "terminated" in the log
FAILED_SIM = """import os, re, sys
deck = open(sys.argv[1]).read()
base = os.path.splitext(sys.argv[1])[0]
probes = re.findall(r"v\\((tdr\\d+)\\)", deck)
with open(base + ".pt0", "w") as fh:
    fh.write("time " + " ".join("v(%s)" % p for p in probes) + "\\n")
    for i in range(20):
        fh.write("%.6e " % (i * 1e-11) + " ".join("5.000000e-01" for _ in probes) + "\\n")
with open(base + ".log", "w") as fh:
    fh.write("License checked out successfully\\nPrimeSim loading netlist completed\\n"
             "PrimeSim terminated abnormally at Thu Dec 10 09:12:33 2026\\n")
"""

# what PrimeSim leaves: <deck>.pt0 with a plain "time v(tdr1) ..." table, and the
# end of the run in <deck>.log
PRIMESIM_SIM = """import os, re, sys
deck = open(sys.argv[1]).read()
base = os.path.splitext(sys.argv[1])[0]
probes = re.findall(r"v\\((tdr\\d+)\\)", deck)
with open(base + ".log", "w") as fh:
    fh.write("PrimeSim SPICE\\n  ... transient analysis ...\\n")
with open(base + ".pt0", "w") as fh:
    fh.write("time " + " ".join("v(%s)" % p for p in probes) + "\\n")
    for i in range(300):
        fh.write("%.6e " % (i * 1e-11) + " ".join("5.000000e-01" for _ in probes) + "\\n")
with open(base + ".log", "a") as fh:
    fh.write("PrimeSim successfully completed at Thu Dec 10 09:12:33 2026\\n")
"""

# a launcher that floods its console, then leaves a proper listing
CHATTY_SIM = """import os, re, sys
deck = open(sys.argv[1]).read()
for i in range(200000):
    sys.stdout.write("chatter line %d ......................................................................\\n" % i)
sys.stdout.flush()
probes = re.findall(r"v\\((tdr\\d+)\\)", deck)
rows = ["x", "", "  time  " + "  ".join("voltage" for _ in probes), "        " + "  ".join(probes)]
for i in range(200):
    rows.append("  %.3fp " % (i * 10.0) + " ".join("500.0000m" for _ in probes))
rows += ["y", "  ***** job concluded"]
open(os.path.splitext(sys.argv[1])[0] + ".lis", "w").write("\\n".join(rows) + "\\n")
"""


FAKE_SIM = """import os, re, sys
deck = open(sys.argv[1]).read()
probes = re.findall(r"v\\((tdr\\d+)\\)", deck)
rows = ["x", "", "  time  " + "  ".join("voltage" for _ in probes), "        " + "  ".join(probes)]
for i in range(200):
    rows.append("  %.3fp " % (i * 10.0) + " ".join("500.0000m" for _ in probes))
rows += ["y", "  ***** job concluded"]
open(os.path.splitext(sys.argv[1])[0] + ".lis", "w").write("\\n".join(rows) + "\\n")
"""


if __name__ == "__main__":
    unittest.main()
