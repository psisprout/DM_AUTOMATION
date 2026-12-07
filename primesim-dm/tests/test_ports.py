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
from primesim_dm import fdview as fdview_mod  # noqa: E402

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

    def test_lanes_pair_in_then_out(self):
        pl = ports.plan(self.dk, ["x_drv_ca0", "x_drv_ca1", "x_drv_clk0",
                                  "x_rcv_ca0", "x_rcv_ca1", "x_rcv_ckn0",
                                  "x_rcv_ckp0", "x_rcv_cs0"])
        ports.arrange(self.dk, pl)
        self.assertEqual([(i["port"], i["lane"], i["role"], i["net"])
                          for i in pl.info],
                         [(1, "ca0", "IN", "die_ca0"),
                          (2, "ca0", "OUT", "mdie_ca0"),
                          (3, "ca1", "IN", "die_ca1"),
                          (4, "ca1", "OUT", "mdie_ca1"),
                          (5, "ckn0", "IN", "die_ckn0"),
                          (6, "ckn0", "OUT", "mdie_ckn0"),
                          (7, "ckp0", "IN", "die_ckp0"),
                          (8, "ckp0", "OUT", "mdie_ckp0"),
                          (9, "cs0", "OUT", "mdie_cs0")])

    def test_lane_key(self):
        self.assertEqual(ports.lane_key("die_ca0"), "ca0")
        self.assertEqual(ports.lane_key("pad_dq_3"), "dq_3")
        self.assertEqual(ports.lane_key("x_rcv_dqs_t0"), "t0")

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
        self.assertIn("P1 die_ca0 0 port=1 z0=50 dc=0 ac=0   $ ca0 IN  "
                      "x_drv_ca0 pin 1", lines)
        self.assertIn("P2 mdie_ca0 0 port=2 z0=50 dc=0 ac=0   $ ca0 OUT  "
                      "x_rcv_ca0 pin 0", lines)
        self.assertIn("P3 mdie_cs1 0 port=3 z0=50 dc=0 ac=0   $ cs1 OUT  "
                      "x_rcv_wrap pin 0", lines)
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


class TestIncludes(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "io"))
        with open(os.path.join(self.dir, "io", "drv.inc"), "w") as fh:
            fh.write("v_dq0 in0 0 PWL(0 0 1n 1)\n"
                     "x_drv_dq0 in0 die_dq0\n+ vdd 0 drv\n"
                     "x_drv_dq1 in1 die_dq1 vdd 0 drv\n"
                     "v_dq1 in1 0 PWL(0 0 1n 1)\n")
        with open(os.path.join(self.dir, "mid.inc"), "w") as fh:
            fh.write(".include 'io/drv.inc'\n")
        self.top = os.path.join(self.dir, "top.sp")
        with open(self.top, "w") as fh:
            fh.write("* t\n.include 'mid.inc'\n"
                     "x_ch die_dq0 die_dq1 far0 far1 ch\n"
                     "x_rcv_dq0 far0 vdd 0 rcv\n.end\n")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_an_include_with_a_picked_instance_is_copied(self):
        dk = deck.read([self.top])
        pl = ports.plan(dk, ["x_drv_dq0", "x_rcv_dq0"])
        out = os.path.join(self.dir, "top.fd.sp")
        files = ports.build(dk, pl, out)
        mid = os.path.join(self.dir, "mid.fd.inc")
        drv = os.path.join(self.dir, "drv.fd.inc")
        self.assertEqual(list(files), [out, mid, drv])
        self.assertIn(".include '%s'" % mid, files[out])
        self.assertIn(".include '%s'" % drv, files[mid])
        lines = files[drv].splitlines()
        self.assertIn("*fd* x_drv_dq0 in0 die_dq0", lines)
        self.assertIn("*fd* + vdd 0 drv", lines)
        self.assertIn("*fd* v_dq0 in0 0 PWL(0 0 1n 1)", lines)
        self.assertIn("x_drv_dq1 in1 die_dq1 vdd 0 drv", lines)
        self.assertIn("* copied    : %s -> %s"
                      % (os.path.join(self.dir, "io", "drv.inc"), drv),
                      files[out])
        # the originals are untouched
        with open(os.path.join(self.dir, "io", "drv.inc")) as fh:
            self.assertNotIn("*fd*", fh.read())


class TestView(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def snp(self, name, n, rows):
        path = os.path.join(self.dir, name)
        with open(path, "w") as fh:
            fh.write("! test\n# GHz S RI R 50\n")
            for f, mat in rows:
                vals = [f]
                for i in range(n):
                    for j in range(n):
                        v = mat[j][i] if n == 2 else mat[i][j]
                        vals += [v.real, v.imag]
                fh.write(" ".join("%g" % v for v in vals) + "\n")
        return path

    def test_metrics(self):
        def mat(f):
            m = [[0j] * 4 for _ in range(4)]
            m[0][0] = m[2][2] = 0.1                       # RL -20 dB
            m[1][0] = m[3][2] = 0.5                       # IL -6 dB
            m[1][2] = m[3][0] = 0.01                      # FEXT -40 dB
            return m
        path = self.snp("x_fd.s4p", 4, [(1, mat(1)), (10, mat(10))])
        freqs, S, z0 = fdview_mod.read_touchstone(path)
        self.assertEqual(freqs, [1e9, 1e10])
        pmap = [{"port": 1, "lane": "ca0", "role": "IN"},
                {"port": 2, "lane": "ca0", "role": "OUT"},
                {"port": 3, "lane": "ca1", "role": "IN"},
                {"port": 4, "lane": "ca1", "role": "OUT"}]
        rows, single = fdview_mod.metrics(freqs, S, pmap)
        self.assertEqual([r["lane"] for r in rows], ["ca0", "ca1"])
        self.assertAlmostEqual(rows[0]["il"][0], -6.02, places=2)
        self.assertAlmostEqual(rows[0]["rl"][0], -20.0, places=2)
        self.assertAlmostEqual(rows[0]["psxt"][0], -40.0, places=2)
        page = fdview_mod.render(freqs, rows, single, "x", "")
        self.assertIn('"lane":"ca0"', page)
        self.assertNotIn("http", page)

    def test_two_port_column_order(self):
        m = [[0.1, 0.2], [0.5, 0.3]]                      # S21 = 0.5
        path = self.snp("t.s2p", 2, [(1, [[complex(v) for v in r]
                                           for r in m])])
        _f, S, _z = fdview_mod.read_touchstone(path)
        self.assertAlmostEqual(S[0][1][0].real, 0.5)
        self.assertAlmostEqual(S[0][0][1].real, 0.2)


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
        import json
        with open(os.path.join(self.dir, "w.fd.ports.json")) as fh:
            pmap = json.load(fh)
        self.assertEqual([(p["port"], p["lane"], p["role"])
                          for p in pmap["ports"]],
                         [(1, "ca0", "IN"), (2, "ca0", "OUT")])
        self.assertTrue(pmap["touchstone"].endswith("w_fd.s2p"))
        code, out = self.run_cli("--pick", "^x_drv_ca0$")
        self.assertNotEqual(code, 0)
        self.assertIn("--overwrite", out)
        code, out = self.run_cli("--pick", "^x_drv_ca0$", "--overwrite")
        self.assertEqual(code, 0)

    def test_run_waits_for_the_snp_and_draws_it(self):
        fake = os.path.join(self.dir, "fake_sim.py")
        with open(fake, "w") as fh:
            fh.write("import sys, os\n"
                     "d = os.path.dirname(sys.argv[1])\n"
                     "with open(os.path.join(d, 'w_fd.s2p'), 'w') as fh:\n"
                     "    fh.write('# GHz S MA R 50\\n')\n"
                     "    for f in (1, 5, 10):\n"
                     "        fh.write('%d 0.1 0 0.7 -90 0.7 -90 0.1 0\\n'"
                     " % f)\n")
        cli.POLL = 0.01
        code, out = self.run_cli("--pick", "^x_drv_ca0$", "--pick",
                                 "^x_rcv_ca0$", "--run", "--run-cmd",
                                 "%s %s {deck_abs}" % (sys.executable, fake))
        self.assertEqual(code, 0, out)
        page = os.path.join(self.dir, "w_fd.html")
        self.assertTrue(os.path.isfile(page))
        self.assertIn("ca0", out)
        self.assertIn("-3.10", out)                       # IL of 0.7

    def test_fdview_needs_a_map(self):
        path = os.path.join(self.dir, "lonely.s2p")
        with open(path, "w") as fh:
            fh.write("# GHz S MA R 50\n1 0.1 0 0.7 0 0.7 0 0.1 0\n")
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertNotEqual(cli.main(["fdview", path]), 0)
        self.assertIn("--map", err.getvalue())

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
