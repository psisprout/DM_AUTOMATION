"""ports: a frequency-domain copy of a deck, IO models swapped for ports."""

import contextlib
import io
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import stage_decks  # noqa: E402
from primesim_dm import cli, deck, ports  # noqa: E402

try:
    from primesim_dm.qtcompat import QtCore  # noqa: E402
    from primesim_dm import portsqt  # noqa: E402
    QT = True
except ImportError:  # depends on the environment
    QT = False


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.deck = os.path.join(self.dir, "w.sp")
        with open(self.deck, "w") as fh:
            fh.write("* lp5x write\n.include 'models/x.inc'\n"
                     + stage_decks.lp5x_write_pi()
                     + "x_rcv_wrap mdie_cs1 vddq 0\n+ rcv\n"
                     + ".tran 1p 10n\n.end\n")
        self.dk = deck.read([self.deck], follow_includes=False)

    def tearDown(self):
        shutil.rmtree(self.dir)


class TestPlan(Base):
    def test_ports_go_where_the_channel_goes_on(self):
        pl = ports.plan(self.dk, ["x_drv_ca0", "x_drv_clk0", "x_rcv_ca0"])
        self.assertEqual([(n, i) for n, i, _k in pl.ports],
                         [("die_ca0", "x_drv_ca0"),
                          ("die_ckn0", "x_drv_clk0"),
                          ("die_ckp0", "x_drv_clk0"),
                          ("mdie_ca0", "x_rcv_ca0")])
        # its PWL input goes with the driver; the shared supply does not
        self.assertEqual(pl.stimuli, ["v_ca0", "vincntclk"])
        why = dict((n, w) for _i, _k, n, w in pl.skipped)
        self.assertEqual(why["in_ca0"], "stimulus input")
        self.assertIn("driver supply", why["padep"])
        self.assertIn("bias", why["padip"])

    def test_candidates_mark_the_end_blocks(self):
        cands = dict((c["name"], c) for c in ports.candidates(self.dk))
        self.assertTrue(cands["x_drv_ca0"]["end"])
        self.assertTrue(cands["x_rcv_ca0"]["end"])
        self.assertFalse(cands["x_brd"]["end"])
        self.assertEqual(cands["x_drv_clk0"]["nets"], ["die_ckn0", "die_ckp0"])

    def test_unknown_or_empty(self):
        with self.assertRaises(ports.PortsError):
            ports.plan(self.dk, ["x_nope"])
        with self.assertRaises(ports.PortsError):
            ports.plan(self.dk, [])

    def test_numbers(self):
        self.assertEqual(ports.spice_number("1meg"), 1e6)
        self.assertEqual(ports.spice_number("20g"), 2e10)
        self.assertEqual(ports.spice_number("20GHz"), 2e10)
        self.assertEqual(ports.spice_number("50"), 50.0)
        with self.assertRaises(ports.PortsError):
            ports.spice_number("lots")


class TestWrite(Base):
    def text(self, names, out=None, **kw):
        pl = ports.plan(self.dk, names)
        return ports.write(self.dk, pl, out or os.path.join(self.dir,
                                                            "w.fd.sp"), **kw)

    def test_the_copy(self):
        text = self.text(["x_drv_ca0", "x_rcv_ca0", "x_rcv_wrap"])
        lines = text.splitlines()
        self.assertIn("*fd* x_drv_ca0 in_ca0 die_ca0 padep padip padeg drv_ca",
                      lines)
        self.assertIn("*fd* v_ca0 in_ca0 0 PWL(0 0 1n 1.1)", lines)
        # a + line goes with its statement
        self.assertIn("*fd* + rcv", lines)
        self.assertIn("*fd* .tran 1p 10n", lines)
        self.assertIn("x_drv_ca1 in_ca1 die_ca1 padep padip padeg drv_ca",
                      lines)
        self.assertIn("P1 die_ca0 0 port=1 z0=50 dc=0 ac=0   $ x_drv_ca0 "
                      "port 1", lines)
        self.assertIn("P3 mdie_cs1 0 port=3 z0=50 dc=0 ac=0   $ x_rcv_wrap "
                      "port 0", lines)
        self.assertIn(".ac dec 100 1meg 20g", lines)
        self.assertIn(".lin sparcalc=1 format=touchstone filename='w_fd'",
                      lines)
        self.assertEqual(lines[-1], ".end")
        self.assertEqual(sum(1 for l in lines if l.strip() == ".end"), 1)
        # same folder: the include stays as written
        self.assertIn(".include 'models/x.inc'", lines)

    def test_sweep_can_change(self):
        text = self.text(["x_drv_ca0"], fstart="10meg", fstop="40g",
                         points=50, z0="40")
        self.assertIn(".ac dec 50 10meg 40g", text)
        self.assertIn("z0=40", text)
        with self.assertRaises(ports.PortsError):
            self.text(["x_drv_ca0"], fstart="20g", fstop="1g")
        with self.assertRaises(ports.PortsError):
            self.text(["x_drv_ca0"], fstart="0", fstop="1g")

    def test_another_folder_makes_includes_absolute(self):
        os.makedirs(os.path.join(self.dir, "fd"))
        text = self.text(["x_drv_ca0"],
                         out=os.path.join(self.dir, "fd", "w.fd.sp"))
        self.assertIn(".include '%s'" % os.path.join(self.dir, "models",
                                                    "x.inc"), text)

    def test_only_the_top_file_is_copied(self):
        top = os.path.join(self.dir, "top.sp")
        with open(top, "w") as fh:
            fh.write(".include 'w.sp'\n.end\n")
        dk = deck.read([top])
        pl = ports.plan(dk, ["x_drv_ca0"])
        with self.assertRaises(ports.PortsError) as err:
            ports.write(dk, pl, os.path.join(self.dir, "o.sp"))
        self.assertIn("included file", str(err.exception))


class TestCli(Base):
    def run_cli(self, *argv):
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()) as err:
            code = cli.main(["ports", self.deck, "--no-includes"] + list(argv))
        return code, out.getvalue() + err.getvalue()

    def test_lists_without_a_pick(self):
        code, out = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("* x_drv_ca0", out)
        self.assertIn("--pick", out)

    def test_writes_next_to_the_deck_and_will_not_overwrite(self):
        code, out = self.run_cli("--pick", "^x_drv_ca0$", "--pick",
                                 "^x_rcv_ca0$", "--fstop", "40g")
        self.assertEqual(code, 0, out)
        path = os.path.join(self.dir, "w.fd.sp")
        with open(path) as fh:
            self.assertIn(".ac dec 100 1meg 40g", fh.read())
        self.assertIn("2 port(s)", out)
        code, out = self.run_cli("--pick", "^x_drv_ca0$")
        self.assertNotEqual(code, 0)
        self.assertIn("--overwrite", out)
        code, out = self.run_cli("--pick", "^x_drv_ca0$", "--overwrite")
        self.assertEqual(code, 0)

    def test_pick_that_matches_nothing(self):
        code, out = self.run_cli("--pick", "^nope$")
        self.assertNotEqual(code, 0)


@unittest.skipUnless(QT, "no Qt binding installed")
class TestWindow(Base):
    def test_pick_and_save(self):
        from primesim_dm.qtcompat import QtWidgets
        self.app = QtWidgets.QApplication.instance() or \
            QtWidgets.QApplication([])
        settings = QtCore.QSettings(os.path.join(self.dir, "s.ini"),
                                    QtCore.QSettings.IniFormat)
        out = os.path.join(self.dir, "w.fd.sp")
        w = portsqt.PortsWindow(self.dk, out, settings=settings)
        self.assertIn("nothing taken out", w.preview.toPlainText())
        w.find.setText("*_ca0, *clk*")
        w.select_matches()
        w.take_out()
        self.assertEqual(w.picked, ["x_drv_ca0", "x_drv_clk0", "x_rcv_ca0"])
        self.assertIn("4 port(s)", w.count.text())
        w.fields["fstop"].setText("30g")
        self.assertIn(".ac dec 100 1meg 30g", w.preview.toPlainText())
        self.assertEqual(w.write(out), out)
        # the picks come back for the same deck
        w2 = portsqt.PortsWindow(self.dk, out, settings=settings)
        self.assertEqual(w2.picked, w.picked)
        w2.tree.clearSelection()
        w2.heads["x_drv_clk0"].setSelected(True)
        w2.put_back()
        self.assertEqual(w2.picked, ["x_drv_ca0", "x_rcv_ca0"])


if __name__ == "__main__":
    unittest.main()
