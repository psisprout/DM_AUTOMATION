"""The terminate window, driven on Qt's offscreen platform.

Skipped where no Qt binding is installed, like the channel tool's GUI tests.
"""

import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from primesim_dm import check, deck, termgui  # noqa: E402

try:
    from primesim_dm.qtcompat import QtCore, QtWidgets  # noqa: E402
    from primesim_dm import termqt  # noqa: E402
    QT = True
except ImportError:  # depends on the environment
    QT = False

try:
    from PyQt5.QtTest import QTest  # noqa: E402
except ImportError:  # other bindings: clicks are not driven
    QTest = None

DECK = """* t
XIO_DQ0  pad_dq0 txd0 rxd0 odt0 vdd 0 io
XIO_DQ1  pad_dq1 txd1 rxd1 odt1 vdd 0 io
XPKG_DQ0 pad_dq0 ball_dq0 pkg
XPKG_DQ1 pad_dq1 ball_dq1 pkg
"""


@unittest.skipUnless(QT, "no Qt binding installed")
class TestTermWindow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or \
            QtWidgets.QApplication([])

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.deck = os.path.join(self.dir, "lpddr.sp")
        with open(self.deck, "w") as fh:
            fh.write(DECK)
        dk = deck.read([self.deck])
        self.data = termgui.model(dk, check.Checker(dk).floating_nets(),
                                  source=self.deck)
        self.ini = os.path.join(self.dir, "settings.ini")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def window(self, out=None):
        settings = QtCore.QSettings(self.ini,
                                    termqt._enum(QtCore.QSettings,
                                                 "Format.IniFormat"))
        w = termqt.TermWindow(self.data, out_path=out, settings=settings)
        w.show()
        return w

    def nets(self, w):
        return sorted(net for _i, net in w.selected_keys())

    def test_tree_is_instances_then_ports(self):
        w = self.window()
        self.assertEqual([t.text(0) for t in w.heads],
                         ["XIO_DQ0  (io)", "XIO_DQ1  (io)",
                          "XPKG_DQ0  (pkg)", "XPKG_DQ1  (pkg)"])
        self.assertEqual([w.heads[0].child(j).text(0) for j in range(3)],
                         ["txd0", "rxd0", "odt0"])
        self.assertEqual(w.heads[0].child(0).text(1), "port 1")

    def test_an_instance_brings_its_nodes(self):
        w = self.window()
        w.heads[1].setSelected(True)
        self.assertEqual(self.nets(w), ["odt1", "rxd1", "txd1"])

    @unittest.skipUnless(QTest, "clicks driven with PyQt5's QTest")
    def test_ctrl_and_shift_clicks(self):
        w = self.window()
        view = w.tree.viewport()
        left = QtCore.Qt.LeftButton

        def click(item, mod=QtCore.Qt.NoModifier):
            rect = w.tree.visualItemRect(item)
            QTest.mouseClick(view, left, mod, rect.center())

        click(w.items[(0, "txd0")])
        click(w.items[(0, "odt0")], QtCore.Qt.ShiftModifier)
        self.assertEqual(self.nets(w), ["odt0", "rxd0", "txd0"])
        click(w.items[(2, "ball_dq0")], QtCore.Qt.ControlModifier)
        click(w.items[(0, "rxd0")], QtCore.Qt.ControlModifier)
        self.assertEqual(self.nets(w), ["ball_dq0", "odt0", "txd0"])

    def test_search_select_add_and_filter(self):
        w = self.window()
        w.find.setText("txd*")
        w.select_matches()
        self.assertEqual(self.nets(w), ["txd0", "txd1"])
        w.find.setText("re:^ball")
        w.select_matches(add=True)
        self.assertEqual(self.nets(w),
                         ["ball_dq0", "ball_dq1", "txd0", "txd1"])
        self.assertEqual(w.findinfo.text(), "2 found")
        w.only.setChecked(True)
        self.assertTrue(w.items[(0, "rxd0")].isHidden())
        self.assertFalse(w.items[(2, "ball_dq0")].isHidden())
        self.assertTrue(w.heads[0].isHidden())
        w.find.setText("re:[")
        self.assertIn("bad regex", w.findinfo.text())

    def test_apply_different_values_then_save(self):
        out = os.path.join(self.dir, "lpddr.term.inc")
        w = self.window(out=out)
        w.heads[0].setSelected(True)
        w.apply()                                   # C 0.001p, the default
        w.clear_selection()
        w.find.setText("ball*")
        w.select_matches()
        w.kind.setCurrentIndex(1)                   # R
        self.assertEqual(w.value.text(), "1T")
        w.value.setText("50")
        w.apply()
        w.clear_selection()
        w.items[(0, "rxd0")].setSelected(True)
        w.remove()
        self.assertEqual(w.items[(0, "txd0")].text(2), "C 0.001p")
        self.assertEqual(w.items[(2, "ball_dq0")].text(2), "R 50")
        self.assertEqual(w.items[(0, "rxd0")].text(2), "—")
        self.assertEqual(w.heads[0].text(2), "2 / 3")
        self.assertIn("4 of 8", w.count.text())
        self.assertEqual(w.save(), out)
        with open(out) as fh:
            body = [l.split()[:4] for l in fh if l[:1] in "RC"]
        self.assertEqual(body, [["Cterm_1", "txd0", "0", "0.001p"],
                                ["Cterm_2", "odt0", "0", "0.001p"],
                                ["Rterm_1", "ball_dq0", "0", "50"],
                                ["Rterm_2", "ball_dq1", "0", "50"]])
        self.assertIn("Rterm_1", w.preview.toPlainText())

    def test_voltage_source(self):
        w = self.window()
        w.kind.setCurrentIndex([w.kind.itemData(i) for i in
                                range(w.kind.count())].index("V"))
        self.assertEqual(w.value.text(), "0")       # followed the switch
        w.value.setText("0.6")
        w.items[(0, "odt0")].setSelected(True)
        w.apply()
        self.assertEqual(w.items[(0, "odt0")].text(2), "V 0.6")
        self.assertIn("Vterm_1", w.preview.toPlainText())
        # typed by hand: switching kind keeps it
        w.kind.setCurrentIndex(0)
        self.assertEqual(w.value.text(), "0.6")
        w.close()
        again = self.window()
        self.assertEqual(again.items[(0, "odt0")].text(2), "V 0.6")

    def test_work_comes_back_when_reopened(self):
        w = self.window()
        w.items[(1, "odt1")].setSelected(True)
        w.apply()
        w.close()
        again = self.window()
        self.assertEqual(again.items[(1, "odt1")].text(2), "C 0.001p")
        self.assertIn("1 of 8", again.count.text())

    def test_default_save_path_is_next_to_the_deck(self):
        w = self.window()
        self.assertEqual(w.default_path(),
                         os.path.join(self.dir, "lpddr.term.inc"))


if __name__ == "__main__":
    unittest.main()
