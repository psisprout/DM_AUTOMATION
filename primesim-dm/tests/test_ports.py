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
                     + "r_odt_cs1 mdie_cs1 0 60\nc_odt_cs1 mdie_cs1 0 0.5p\n"
                     + "x_rcv_wrap mdie_cs1 vddq 0\n+ rcv\n"
                     + ".tran 1p 10n\n.end\n")
        self.dk = deck.read([self.deck], follow_includes=False)

    def tearDown(self):
        shutil.rmtree(self.dir)


class TestPlan(Base):
    def test_beyond_each_node_goes(self):
        pl = ports.node_plan(self.dk, ["die_ca0", "die_ckn0", "die_ckp0"],
                             ["mdie_ca0", "mdie_cs1"])
        self.assertEqual(pl.removed, ["x_drv_ca0", "x_drv_clk0", "x_rcv_ca0",
                                      "x_rcv_cs1", "r_odt_cs1", "c_odt_cs1",
                                      "x_rcv_wrap"])
        # its PWL input goes with the driver; the shared supply stops it
        self.assertEqual(pl.stimuli, ["v_ca0", "vincntclk"])
        self.assertEqual(pl.warnings, [])

    def test_lanes_pair_in_then_out(self):
        pl = ports.node_plan(
            self.dk, ["die_ca0", "die_ca1", "die_ckn0", "die_ckp0"],
            ["mdie_ca1", "mdie_ca0", "mdie_ckn0", "mdie_ckp0", "mdie_cs0"])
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
        self.assertEqual(pl.unpaired, ["mdie_cs0"])

    def test_pairs_by_what_is_taken_out_and_by_hand(self):
        dk = deck.read([self._extra("x_drv_q5 in_q5 a_out vddq 0 drv\n"
                                    "v_q5 in_q5 0 PWL(0 0 1n 1)\n"
                                    "x_ch a_out b_in ch\nr_odt_q5 b_in 0 60\n"
                                    )],
                       follow_includes=False)
        pl = ports.node_plan(dk, ["a_out"], ["b_in"])
        self.assertEqual(pl.removed, ["x_drv_q5", "r_odt_q5"])
        self.assertEqual(pl.pairs, [("a_out", "b_in", "instance name")])
        self.assertEqual(pl.info[0]["lane"], "q5")
        pl = ports.node_plan(self.dk, ["die_ca0"], ["mdie_ca1"],
                             pairs=[("die_ca0", "mdie_ca1")])
        self.assertEqual(pl.pairs, [("die_ca0", "mdie_ca1", "by hand")])
        with self.assertRaises(ports.PortsError):
            ports.node_plan(self.dk, ["die_ca0"], ["mdie_ca1"],
                            pairs=[("mdie_ca1", "die_ca0")])

    def _extra(self, text):
        path = os.path.join(self.dir, "x.sp")
        with open(path, "w") as fh:
            fh.write("* x\n" + text + ".end\n")
        return path

    def test_half_a_differential_driver_says_so(self):
        pl = ports.node_plan(self.dk, ["die_ckn0"], ["mdie_ckn0"])
        self.assertNotIn("x_drv_clk0", pl.removed)
        self.assertTrue(any("pick die_ckp0 too" in w for w in pl.warnings))

    def test_keep(self):
        pl = ports.node_plan(self.dk, [], ["mdie_cs1"], keep=["^c_odt"])
        self.assertNotIn("c_odt_cs1", pl.removed)
        self.assertIn("r_odt_cs1", pl.removed)

    def test_bad_nodes(self):
        with self.assertRaises(ports.PortsError):
            ports.node_plan(self.dk, ["nope"], [])
        with self.assertRaises(ports.PortsError) as cm:
            ports.node_plan(self.dk, ["padip"], [])
        self.assertIn("bias", str(cm.exception))
        with self.assertRaises(ports.PortsError):
            ports.node_plan(self.dk, ["die_ca0"], ["die_ca0"])
        # behind the driver: the driver is the channel from here
        pl = ports.node_plan(self.dk, ["in_ca0"], [])
        self.assertEqual(pl.stimuli, ["v_ca0"])
        self.assertEqual(pl.removed, [])
        dk = deck.read([self._extra("r1 lone 0 50\n")],
                       follow_includes=False)
        with self.assertRaises(ports.PortsError) as cm:
            ports.node_plan(dk, ["lone"], [], rails=[r"^0$"])
        self.assertIn("nothing of the channel", str(cm.exception))
        with self.assertRaises(ports.PortsError):
            ports.node_plan(self.dk, [], [])

    def test_drop(self):
        pl = ports.node_plan(self.dk, ["die_ca0"], ["mdie_ca0"],
                             drop=["x_pkgpower", "x_rcv_ca0"])
        # dropped by hand, whatever a port would have taken out anyway
        self.assertEqual(pl.dropped, ["x_pkgpower", "x_rcv_ca0"])
        self.assertNotIn("x_rcv_ca0", pl.removed)
        text = ports.write(self.dk, pl, os.path.join(self.dir, "d.sp"))
        self.assertIn("*fd* x_pkgpower bumpep0", text)
        self.assertIn("* dropped   : x_pkgpower, x_rcv_ca0 (left out by hand)",
                      text)
        with self.assertRaises(ports.PortsError):
            ports.node_plan(self.dk, ["die_ca0"], [], drop=["x_nope"])
        # dropping the block a node meets leaves no channel on it
        with self.assertRaises(ports.PortsError):
            ports.node_plan(self.dk, ["die_ca0"], [], drop=["x_rdl_ch0"])

    def test_lanes_of_different_depth_are_all_ends(self):
        # DQ goes through a memory RDL, CA does not: their far ends meet
        # different blocks, and both are still lane ends
        lines = []
        dq = ["dq%d" % i for i in range(4)]
        ca = ["ca%d" % i for i in range(4)]
        for s in dq + ca:
            lines += ["v_%s in_%s 0 PWL(0 0 1n 1)" % (s, s),
                      "x_drv_%s in_%s die_%s vddq 0 drv" % (s, s, s),
                      "r_odt_%s mdie_%s 0 60" % (s, s)]
        lines.append("x_soc %s soc" % " ".join(
            "die_%s ball_%s" % (s, s) for s in dq + ca))
        lines.append("x_mempkg %s mpkg" % " ".join(
            ["ball_%s rdl_%s" % (s, s) for s in dq] +
            ["ball_%s mdie_%s" % (s, s) for s in ca]))
        lines.append("x_memrdl %s mrdl" % " ".join(
            "rdl_%s mdie_%s" % (s, s) for s in dq))
        dk = deck.read([self._extra("\n".join(lines) + "\n")],
                       follow_includes=False)
        cands = dict((c["net"], c) for c in ports.node_candidates(dk))
        for s in dq + ca:
            self.assertTrue(cands["mdie_" + s]["end"], s)
            self.assertEqual(cands["mdie_" + s]["role"], "OUT")
        self.assertEqual(cands["mdie_dq0"]["block"], "x_memrdl")
        self.assertEqual(cands["mdie_ca0"]["block"], "x_mempkg")

    def test_lane_key(self):
        self.assertEqual(ports.lane_key("die_ca0"), "ca0")
        self.assertEqual(ports.lane_key("pad_dq_3"), "dq_3")
        self.assertEqual(ports.lane_key("x_rcv_dqs_t0"), "t0")

    def test_candidates(self):
        cands = dict((c["net"], c) for c in ports.node_candidates(self.dk))
        self.assertEqual(cands["die_ca0"]["role"], "IN")
        self.assertEqual(cands["die_ca0"]["outside"], ["v_ca0", "x_drv_ca0"])
        self.assertTrue(cands["die_ca0"]["end"])
        self.assertEqual(cands["mdie_cs1"]["role"], "OUT")
        self.assertEqual(cands["mdie_cs1"]["outside"],
                         ["x_rcv_cs1", "r_odt_cs1", "c_odt_cs1",
                          "x_rcv_wrap"])
        self.assertEqual(cands["die_ckn0"]["with"], ["die_ckp0"])
        self.assertFalse(cands["bgavddq"]["end"])
        self.assertNotIn("bump_ca0", cands)            # between two blocks

    def test_pick_by_instance(self):
        ins, outs = ports.instance_nets(self.dk, ["x_drv_clk0", "x_rcv_ca0"])
        self.assertEqual((ins, outs), (["die_ckn0", "die_ckp0"],
                                       ["mdie_ca0"]))
        with self.assertRaises(ports.PortsError):
            ports.instance_nets(self.dk, ["x_nope"])

    def test_numbers(self):
        self.assertEqual(ports.spice_number("1meg"), 1e6)
        self.assertEqual(ports.spice_number("20g"), 2e10)
        self.assertEqual(ports.spice_number("20GHz"), 2e10)
        self.assertEqual(ports.spice_number("50"), 50.0)
        with self.assertRaises(ports.PortsError):
            ports.spice_number("lots")


class TestWrite(Base):
    def text(self, ins, outs=(), out=None, **kw):
        pl = ports.node_plan(self.dk, ins, list(outs))
        return ports.write(self.dk, pl, out or os.path.join(self.dir,
                                                            "w.fd.sp"), **kw)

    def test_the_copy(self):
        text = self.text(["die_ca0"], ["mdie_ca0", "mdie_cs1"])
        lines = text.splitlines()
        self.assertIn("*fd* x_drv_ca0 in_ca0 die_ca0 padep padip padeg drv_ca",
                      lines)
        self.assertIn("*fd* v_ca0 in_ca0 0 PWL(0 0 1n 1.1)", lines)
        self.assertIn("*fd* r_odt_cs1 mdie_cs1 0 60", lines)
        # a + line goes with its statement
        self.assertIn("*fd* + rcv", lines)
        self.assertIn("*fd* .tran 1p 10n", lines)
        self.assertIn("x_drv_ca1 in_ca1 die_ca1 padep padip padeg drv_ca",
                      lines)
        self.assertIn("P1 die_ca0 0 port=1 z0=50 dc=0 ac=0   $ ca0 IN  "
                      "was x_drv_ca0", lines)
        self.assertIn("P2 mdie_ca0 0 port=2 z0=50 dc=0 ac=0   $ ca0 OUT  "
                      "was x_rcv_ca0", lines)
        self.assertIn("P3 mdie_cs1 0 port=3 z0=50 dc=0 ac=0   $ cs1 OUT  "
                      "was x_rcv_cs1, r_odt_cs1, c_odt_cs1 +1", lines)
        self.assertIn("* sweep     : linear, 1000 points, 20 MHz step", lines)
        self.assertIn(".ac lin 1000 20meg 20g", lines)
        self.assertIn(".lin sparcalc=1 format=touchstone filename='w_fd'",
                      lines)
        self.assertEqual(lines[-1], ".end")
        self.assertEqual(sum(1 for l in lines if l.strip() == ".end"), 1)
        # same folder: the include stays as written
        self.assertIn(".include 'models/x.inc'", lines)

    def test_sweep_can_change(self):
        text = self.text(["die_ca0"], fstart="10meg", fstop="40g",
                         points=50, z0="40", step="0")
        self.assertIn(".ac dec 50 10meg 40g", text)
        self.assertIn("z0=40", text)
        text = self.text(["die_ca0"], fstart="10meg", fstop="10g",
                         step="10meg")
        self.assertIn(".ac lin 1000 10meg 10g", text)
        # a step that does not divide the span says what it really is
        text = self.text(["die_ca0"], fstart="1meg", fstop="20g")
        self.assertIn(".ac lin 1001 1meg 20g", text)
        self.assertIn("19.999 MHz step (20 MHz asked", text)
        with self.assertRaises(ports.PortsError):
            self.text(["die_ca0"], fstart="1g", fstop="2g", step="5g")
        with self.assertRaises(ports.PortsError):
            self.text(["die_ca0"], fstart="20g", fstop="1g")
        with self.assertRaises(ports.PortsError):
            self.text(["die_ca0"], fstart="0", fstop="1g")

    def test_another_folder_makes_includes_absolute(self):
        os.makedirs(os.path.join(self.dir, "fd"))
        text = self.text(["die_ca0"],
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
        pl = ports.node_plan(dk, ["die_dq0"], ["far0"], rails=[r"^0$",
                                                                r"^vdd"])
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


class TestLibSections(unittest.TestCase):
    """A termination inside an .inc that a .lib section brings in."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.dir, "lib", "odt"))
        with open(os.path.join(self.dir, "lib", "term.lib"), "w") as fh:
            fh.write(".lib odt_40\n.inc 'odt/odt40.inc'\n.endl odt_40\n"
                     ".lib odt_60\n.inc 'odt/odt60.inc'\n.endl odt_60\n"
                     ".lib tt\n.lib 'corner.lib' tt\n.endl tt\n")
        with open(os.path.join(self.dir, "lib", "corner.lib"), "w") as fh:
            fh.write(".lib tt\n.param k=1\n.endl tt\n")
        for v in (40, 60):
            with open(os.path.join(self.dir, "lib", "odt",
                                   "odt%d.inc" % v), "w") as fh:
                fh.write("r_odt far0 0 %d\nc_die far0 0 0.5p\n" % v)
        self.top = os.path.join(self.dir, "top.sp")
        with open(self.top, "w") as fh:
            fh.write("* t\n.lib 'lib/term.lib' odt_40\n"
                     ".lib 'lib/term.lib' tt\n"
                     "v1 in 0 PWL(0 0 1n 1)\nx_drv in near vdd 0 drv\n"
                     "x_ch near far0 a b c d e f ch\n.end\n")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_sections_are_not_paths(self):
        dk = deck.read([self.top])
        pl = ports.node_plan(dk, ["near"], ["far0"])
        self.assertEqual(pl.removed, ["x_drv", "r_odt", "c_die"])
        os.makedirs(os.path.join(self.dir, "fd"))
        out = os.path.join(self.dir, "fd", "top.fd.sp")
        files = ports.build(dk, pl, out)
        lib = os.path.join(self.dir, "fd", "term.fd.lib")
        inc = os.path.join(self.dir, "fd", "odt40.fd.inc")
        self.assertEqual(list(files), [out, lib, inc])
        top = files[out].splitlines()
        self.assertIn(".lib '%s' odt_40" % lib, top)
        # the other call of the same file is not the copied one
        self.assertIn(".lib '%s' tt" % os.path.join(self.dir, "lib",
                                                     "term.lib"), top)
        lines = files[lib].splitlines()
        # section lines stay as they are
        for kept in (".lib odt_40", ".endl odt_40", ".lib odt_60",
                     ".endl odt_60", ".lib tt", ".endl tt"):
            self.assertIn(kept, lines)
        self.assertIn(".inc '%s'" % inc, lines)
        self.assertIn(".inc '%s'" % os.path.join(self.dir, "lib", "odt",
                                                 "odt60.inc"), lines)
        self.assertIn(".lib '%s' tt" % os.path.join(self.dir, "lib",
                                                     "corner.lib"), lines)
        self.assertIn("*fd* r_odt far0 0 40", files[inc].splitlines())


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

    def test_vtf(self):
        f = [1e6, 1e9]
        thru = [[[0j, 1 + 0j], [1 + 0j, 0j]] for _ in f]
        pmap = [{"port": 1, "lane": "a", "role": "IN"},
                {"port": 2, "lane": "a", "role": "OUT"}]

        def run(ron, **kw):
            rows, _s = fdview_mod.metrics(f, thru, pmap)
            fdview_mod.vtf(f, thru, 50.0, pmap, rows, ron, **kw)
            return rows[0]["vtf"]
        # an ideal line, open at the far end: the full source voltage
        self.assertAlmostEqual(run(50)[0], 0.0, places=6)
        # matched: half, or 0 dB counted against Vs / 2
        self.assertAlmostEqual(run(50, odt=50)[0], -6.0206, places=3)
        self.assertAlmostEqual(run(50, odt=50, ref="2vs")[0], 0.0, places=6)
        # a lossless line at DC is a divider: 100 / (25 + 100)
        self.assertAlmostEqual(run(25, odt=100)[0], 20 * __import__(
            "math").log10(0.8), places=6)
        # the die C pulls the far end down at high frequency
        v = run(50, odt=50, cdie=10e-12)
        self.assertLess(v[1], v[0] - 3)

    def test_vtf_crosstalk(self):
        # lane b's IN couples 0.1 into lane a's OUT
        m = [[0j] * 4 for _ in range(4)]
        m[1][0] = m[0][1] = m[3][2] = m[2][3] = 1 + 0j
        m[1][2] = m[2][1] = 0.1 + 0j
        pmap = [{"port": 1, "lane": "a", "role": "IN"},
                {"port": 2, "lane": "a", "role": "OUT"},
                {"port": 3, "lane": "b", "role": "IN"},
                {"port": 4, "lane": "b", "role": "OUT"}]
        rows, _s = fdview_mod.metrics([1e9], [m], pmap)
        fdview_mod.vtf([1e9], [m], 50.0, pmap, rows, 50, odt=50)
        self.assertLess(rows[0]["vtfx"][0], rows[0]["vtf"][0] - 15)
        self.assertGreater(rows[0]["vtfx"][0], -60)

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
        self.assertIn("* IN   die_ca0", out)
        self.assertIn("v_ca0, x_drv_ca0", out)
        self.assertIn("--in REGEX --out REGEX", out)

    def test_writes_next_to_the_deck_and_will_not_overwrite(self):
        code, out = self.run_cli("--in", "die_ca0", "--out", "mdie_ca0",
                                 "--fstop", "40g")
        self.assertEqual(code, 0, out)
        path = os.path.join(self.dir, "w.fd.sp")
        with open(path) as fh:
            self.assertIn(".ac lin 2000 20meg 40g", fh.read())
        self.assertIn("2 port(s)", out)
        import json
        with open(os.path.join(self.dir, "w.fd.ports.json")) as fh:
            pmap = json.load(fh)
        self.assertEqual([(p["port"], p["lane"], p["role"])
                          for p in pmap["ports"]],
                         [(1, "ca0", "IN"), (2, "ca0", "OUT")])
        self.assertTrue(pmap["touchstone"].endswith("w_fd.s2p"))
        code, out = self.run_cli("--in", "die_ca0")
        self.assertNotEqual(code, 0)
        self.assertIn("--overwrite", out)
        code, out = self.run_cli("--in", "die_ca0", "--overwrite")
        self.assertEqual(code, 0)

    def test_in_out_regex_pair_and_pick(self):
        # matched from the start: die_ca is not mdie_ca
        code, out = self.run_cli("--in", "die_ca[01]$", "--out",
                                 "mdie_ca[01]$", "--out", "mdie_cs1",
                                 "--pair", "die_ca1=mdie_cs1")
        self.assertEqual(code, 0, out)
        self.assertIn("5 port(s)", out)
        self.assertIn("2 lane(s), 1 unpaired", out)
        self.assertIn("by hand", out)
        code, out = self.run_cli("--pick", "^x_drv_clk0$", "--pick",
                                 "^x_rcv_ck", "-o",
                                 os.path.join(self.dir, "c.sp"))
        self.assertEqual(code, 0, out)
        self.assertIn("4 port(s)", out)
        self.assertIn("2 lane(s), 0 unpaired", out)
        code, out = self.run_cli("--pair", "die_ca0", "--in", "die_ca0")
        self.assertNotEqual(code, 0)
        self.assertIn("IN=OUT", out)
        code, out = self.run_cli("--in", "nothing_like_it")
        self.assertNotEqual(code, 0)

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
        code, out = self.run_cli("--in", "die_ca0", "--out", "mdie_ca0",
                                 "--run", "--run-cmd",
                                 "%s %s {deck_abs}" % (sys.executable, fake))
        self.assertEqual(code, 0, out)
        page = os.path.join(self.dir, "w_fd.html")
        self.assertTrue(os.path.isfile(page))
        self.assertIn("ca0", out)
        self.assertIn("-3.10", out)                       # IL of 0.7

    def test_fdview_vtf(self):
        self.run_cli("--in", "die_ca0", "--out", "mdie_ca0")
        snp = os.path.join(self.dir, "w_fd.s2p")
        with open(snp, "w") as fh:
            fh.write("# GHz S MA R 50\n")
            for f in (1, 5, 10):
                fh.write("%d 0.1 0 0.7 -90 0.7 -90 0.1 0\n" % f)
        with contextlib.redirect_stdout(io.StringIO()) as out, \
                contextlib.redirect_stderr(io.StringIO()):
            code = cli.main(["fdview", snp, "--ron", "40", "--odt", "60",
                             "--cdie", "0.5p", "--at", "5g"])
        self.assertEqual(code, 0)
        self.assertIn("VTF(dB)", out.getvalue())
        self.assertIn("Ron 40 ohm", out.getvalue())
        with open(os.path.join(self.dir, "w_fd.html")) as fh:
            self.assertIn('"vtf":[', fh.read())
        with contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertNotEqual(cli.main(["fdview", snp, "--odt", "60"]), 0)
        self.assertIn("--ron", err.getvalue())

    def test_from_a_graph_pick(self):
        pick = os.path.join(self.dir, "w.pick.json")
        with open(pick, "w") as fh:
            fh.write('{"version": 1, "in": ["die_ca0"], "out": ["mdie_ca0"],'
                     ' "drop": ["x_pkgpower"]}')
        code, out = self.run_cli("--from", pick, "--in", "die_ca1")
        self.assertEqual(code, 0, out)
        self.assertIn("3 port(s)", out)
        self.assertIn("dropped by hand: x_pkgpower", out)
        with open(pick, "w") as fh:
            fh.write('{"in": "die_ca0"}')
        code, out = self.run_cli("--from", pick, "--overwrite")
        self.assertNotEqual(code, 0)
        self.assertIn("should be a list", out)

    def test_ends_left_with_models_are_noted(self):
        code, out = self.run_cli("--in", "die_ca0", "--out", "mdie_ca0")
        self.assertIn("lane end(s) with no port keep their IO models", out)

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
        self.assertIn("no IN or OUT node", w.preview.toPlainText())
        w.find.setText("*ca0, *ckn0")
        w.select_matches()
        w.set_suggested()
        # the other half of the clock driver comes along
        self.assertEqual(w.ins, ["die_ca0", "die_ckn0", "die_ckp0"])
        self.assertEqual(w.outs, ["mdie_ca0", "mdie_ckn0"])
        self.assertIn("5 port(s), 2 lane(s), 1 unpaired", w.count.text())
        # a net that is no candidate, typed in
        w.tree.clearSelection()
        w.find.setText("mdie_ckp0")
        w.set_role("OUT")
        self.assertIn("6 port(s), 3 lane(s), 0 unpaired", w.count.text())
        # pair by hand
        w.find.setText("")
        w.tree.clearSelection()
        w.rows["die_ca0"].setSelected(True)
        w.rows["mdie_ckn0"].setSelected(True)
        w.pair_selected()
        self.assertEqual(w.pairs, [("die_ca0", "mdie_ckn0")])
        self.assertEqual(w.lanes.topLevelItem(0).text(4), "by hand")
        w.fields["fstop"].setText("30g")
        self.assertIn(".ac lin 1500 20meg 30g", w.preview.toPlainText())
        w.fields["step"].setText("0")
        self.assertIn(".ac dec 100 20meg 30g", w.preview.toPlainText())
        self.assertEqual(w.write(out), out)
        # the picks come back for the same deck
        w2 = portsqt.PortsWindow(self.dk, out, settings=settings)
        self.assertEqual((w2.ins, w2.outs, w2.pairs),
                         (w.ins, w.outs, w.pairs))
        w2.tree.clearSelection()
        w2.rows["die_ca0"].setSelected(True)
        w2.clear_selected()
        self.assertEqual(w2.ins, ["die_ckn0", "die_ckp0"])
        self.assertEqual(w2.pairs, [])


if __name__ == "__main__":
    unittest.main()
