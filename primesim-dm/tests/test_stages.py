import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

import stage_decks  # noqa: E402
from primesim_dm import deck, stages  # noqa: E402


class Harness(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def analyze(self, name, **kw):
        path = os.path.join(self.dir, name + ".sp")
        with open(path, "w") as fh:
            fh.write(getattr(stage_decks, name)())
        return stages.analyze(deck.read([path]), **kw)

    def hubs_only(self, a):
        """The stages that are big blocks, without the IO lane stages."""
        return [st for i, st in enumerate(a.stages, 1)
                if i not in a.lane_stages]


class TestStages(Harness):
    def test_split_block_is_one_stage(self):
        a = self.analyze("lpddr_split")
        self.assertEqual(self.hubs_only(a),
                         [["X_RDL_TX"], ["X_PKG_TX"],
                          ["X_BRD_G0", "X_BRD_G1", "X_BRD_G2"],
                          ["X_PKG_RX"], ["X_RDL_RX"]])
        self.assertEqual(a.direction, "sources")
        self.assertEqual([(g["piece"], g["stage"], g["lanes"], g["label"])
                          for g in a.groups],
                         [("X_BRD_G0", 4, 8, "dq"), ("X_BRD_G1", 4, 8, "dq"),
                          ("X_BRD_G2", 4, 6, "ca")])

    def test_bitwise_io_at_both_ends_are_stages(self):
        a = self.analyze("lpddr_split")
        self.assertEqual(a.lane_stages, [1, 7])
        self.assertEqual(len(a.stages[0]), 22)
        self.assertTrue(all(n.startswith("XTX_") for n in a.stages[0]))
        self.assertTrue(all(n.startswith("XRX_") for n in a.stages[-1]))
        self.assertEqual(a.lanes, [])

    def test_merged_channel(self):
        a = self.analyze("lpddr_merged")
        self.assertEqual(self.hubs_only(a), [["X_CH"]])
        # one block: the drivers in front of it, the receivers behind
        self.assertIn("XTX_dq0", a.stages[0])
        self.assertIn("XRX_dq0", a.stages[-1])

    def test_one_lane_wired_differently(self):
        a = self.analyze("lpddr_odd_lane")
        odd = [r for r in a.lanes if r["odd"]]
        self.assertEqual(len(odd), 1)
        self.assertEqual(odd[0]["example"], "R_dq3")
        # and the receivers that are alike still make the last stage
        self.assertEqual(len(a.stages[-1]), 21)

    def test_another_model_is_not_flagged(self):
        a = self.analyze("lpddr_with_clock")
        self.assertFalse(any(r["odd"] for r in a.lanes), a.lanes)

    def test_lone_clock_driver_joins_the_first_stage(self):
        a = self.analyze("lpddr_with_clock")
        self.assertIn("XTX_ck", a.stages[0])
        self.assertEqual(a.drivers, {1: 23})              # one end only
        self.assertNotIn("both ends", stages.render(a))

    def test_few_drivers_are_named(self):
        text = stages.render(self.analyze("lp5x_4rank_read"))
        line = [l for l in text.splitlines() if l.startswith("drivers")][0]
        self.assertNotIn("(", line)                       # 8 and 4: counts only
        a = self.analyze("lp5x_4rank_read")
        a.drivers = {1: 8, 7: 1}
        a.driver_names = {1: [], 7: ["x_tx1_dq0"]}
        self.assertIn("1 at stage 7 (x_tx1_dq0)", stages.render(a))

    def test_fan_out_at_the_end_is_stacked(self):
        a = self.analyze("nand_1p4p")
        self.assertEqual(a.stages[-1],
                         ["X_DIE0", "X_DIE1", "X_DIE2", "X_DIE3"])
        self.assertEqual(a.branches, {})

    def test_dies_off_a_flyby_are_branches(self):
        a = self.analyze("flyby_4rank")
        self.assertEqual([s[0] for s in self.hubs_only(a)],
                         ["X_PKG", "X_SEG0", "X_RANK0", "X_SEG1", "X_RANK1",
                          "X_SEG2", "X_RANK2", "X_SEG3", "X_RANK3"])
        self.assertEqual(a.branches, {"X_RANK%d" % r: ["X_DIE_R%d" % r]
                                      for r in range(4)})
        # the VTT the terminators share does not join the lanes into one
        self.assertNotIn("R x6", [r["shape"] for r in a.lanes])

    def test_wide_interposer(self):
        a = self.analyze("hbm")
        self.assertEqual(self.hubs_only(a), [["X_INTERPOSER"], ["X_BASE"]])
        self.assertEqual(len(a.stages[0]), 64)

    def test_no_source_falls_back_and_tx_overrides(self):
        a = self.analyze("no_sources")
        self.assertEqual(a.direction, "deck order")
        a = self.analyze("no_sources", tx=["^XTX_"])
        self.assertEqual(a.direction, "--tx")
        self.assertIn("XTX_dq0", a.stages[0])
        self.assertIn("XRX_dq0", a.stages[-1])

    def test_hub_overrides(self):
        a = self.analyze("flyby_4rank", not_hub=["dram_die"])
        self.assertNotIn("X_DIE_R0", a.hubs)
        a = self.analyze("lpddr_merged", hub=["^XRX_dq0$"])
        self.assertIn("XRX_dq0", a.hubs)

    def test_render_names_everything(self):
        text = stages.render(self.analyze("flyby_4rank"))
        self.assertIn("(+ branch X_DIE_R0)", text)
        text = stages.render(self.analyze("lpddr_odd_lane"))
        self.assertIn("X_BRD_G[0:2]  <- 3 pieces, stacked", text)
        self.assertIn("XRX_dq[0:2,4:15]", text)       # dq3 is the odd one
        self.assertIn("differs from the others", text)


class TestSupplies(Harness):
    """DC sources hold supplies and bias; only waveforms start a signal."""

    def test_nand_read_with_pdn(self):
        a = self.analyze("nand_read_pdn")
        self.assertEqual(a.stages,
                         [["x_io_dq%d" % i for i in range(8)] + ["x_io_dqs0"],
                          ["x_socrdl"], ["x_soc_pkg_signal"], ["x_brd_model"],
                          ["x_mempkg_sig"]])
        self.assertEqual(a.direction, "deck order")
        self.assertEqual(a.stimuli, 0)
        self.assertGreater(a.bias_nets, 0)
        # the PDN models are off the signal chain
        self.assertNotIn("x_io_pdn", [h for st in a.stages for h in st])
        self.assertNotIn("x_mempkg_pdn", [h for st in a.stages for h in st])

    def test_pwl_sets_the_driver_end(self):
        a = self.analyze("nand_read_pdn_pwl")
        self.assertEqual(a.direction, "sources")
        self.assertEqual(a.stimuli, 9)
        self.assertIn("x_drv_dq0", a.stages[0])
        self.assertIn("x_io_dq0", a.stages[-1])

    def test_explain_says_why_a_net_is_not_signal(self):
        path = os.path.join(self.dir, "n.sp")
        with open(path, "w") as fh:
            fh.write(stage_decks.nand_read_pdn())
        text = stages.explain(deck.read([path]), ["^x_io_dq0$"])
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("x_io_dq0  (io_rcv)"))
        self.assertIn("die_dq0", lines[1])
        self.assertIn("signal", lines[1])
        self.assertIn("x_socrdl", lines[1])
        self.assertIn("bias: DC source vin_cnt_dq0", lines[3])
        self.assertIn("bias: DC source vpad_ip", lines[4])
        self.assertIn("+4", lines[4])                 # long lists are cut
        self.assertIn("no instance matches",
                      stages.explain(deck.read([path]), ["^nope$"]))

    def test_ranks_of_a_read_stack_whichever_end_starts(self):
        ranks = ["x_rdl_rank%d_byte%d" % (r, b)
                 for r in range(1, 5) for b in range(2)]
        mem = self.analyze("lp5x_4rank_read")             # memory end leads
        soc = self.analyze("lp5x_4rank_read", tx=["^x_drv_"])
        for a in (mem, soc):
            hubs = self.hubs_only(a)
            self.assertIn(ranks, hubs)
            self.assertEqual(a.branches, {})
            self.assertEqual(len(a.drivers), 2)          # both ends drive
            self.assertTrue(all(g["lanes"] == 8 for g in a.groups), a.groups)
        order = lambda a: [st[0] for st in self.hubs_only(a)]
        self.assertEqual(order(mem), list(reversed(order(soc))))
        self.assertEqual(order(soc), ["x_rdl_ch0", "x_soc_pkg_sig", "x_brd",
                                      "x_mempkg_cha", ranks[0], "x_dram1"])

    def test_supply_the_drivers_share_is_not_signal(self):
        a = self.analyze("lp5x_write_pi")
        self.assertEqual(a.stages[0], ["x_drv_ca0", "x_drv_ca1", "x_drv_ca2",
                                       "x_drv_ca3", "x_drv_cs0", "x_drv_cs1",
                                       "x_drv_clk0"])
        self.assertEqual(a.drivers, {1: 7})
        self.assertEqual(a.branches, {"x_rdl_ch0": ["x_pkgpower"]})
        path = os.path.join(self.dir, "lp5x_write_pi.sp")
        text = stages.explain(deck.read([path]), ["^x_drv_clk0$"])
        self.assertIn("driver supply: 7 drivers share only this", text)

    def test_dies_on_one_bus_keep_their_nets(self):
        # 1P4P read: each die drives, and the four share every DQ
        lines = []
        for k in range(4):
            lines.append("v_d%d in%d 0 PWL(0 0 1n 1)" % (k, k))
            lines.append("x_die%d in%d dq0 dq1 dq2 dq3 vccq 0 die" % (k, k))
        lines.append("x_pkg dq0 dq1 dq2 dq3 b0 b1 b2 b3 pkg")
        path = os.path.join(self.dir, "p.sp")
        with open(path, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        text = stages.explain(deck.read([path]), ["^x_die0$"])
        self.assertNotIn("driver supply", text)

    def test_packages_on_one_ball_stack_and_the_board_does_not(self):
        for tx in (["^x_io_"], ["^x_soc_"]):
            a = self.analyze("nand_1p2p_read", tx=tx)
            hubs = self.hubs_only(a)
            self.assertIn(["x_mempkg_rcv1", "x_mempkg_rcv2"], hubs)
            self.assertIn(["x_brd_model"], hubs)
            self.assertEqual(a.branches, {})

    def test_idle_die_pdn_is_a_supply_like_the_active_one(self):
        a = self.analyze("nand_1p2p_read_pdn")
        self.assertIn(["x_mempkg_rcv1", "x_mempkg_rcv2"], self.hubs_only(a))
        path = os.path.join(self.dir, "nand_1p2p_read_pdn.sp")
        text = stages.explain(deck.read([path]), ["^x_memiopdn_die2$"])
        self.assertIn("supply: port 0 of x_memiopdn_die1", text)

    def test_stage_layout_draws_left_to_right(self):
        from primesim_dm import graph as graph_mod
        path = os.path.join(self.dir, "w.sp")
        with open(path, "w") as fh:
            fh.write(stage_decks.lp5x_write_pi())
        dk = deck.read([path])
        layout = stages.to_layout(dk, stages.analyze(dk))
        g = graph_mod.build(dk)
        svg = graph_mod.render_svg(g, layout=layout)
        col = dict((b.name, b.layer // 2) for b in g.boxes)
        chain = ["x_drv_ca0", "x_rdl_ch0", "x_soc_pkg_sig", "x_brd",
                 "x_mempkg_cha", "x_rcv_ca0"]
        self.assertEqual([col[n] for n in chain], sorted(col[n] for n in chain))
        self.assertEqual(len(set(col[n] for n in chain)), len(chain))
        # the stimulus sits in front of its driver, the PDN beside the RDL
        self.assertLess(col["v_ca0"], col["x_drv_ca0"])
        self.assertTrue(col["x_rdl_ch0"] < col["x_pkgpower"]
                        < col["x_soc_pkg_sig"])
        self.assertNotIn("unplaced", g.columns)
        self.assertIn("2  x_rdl_ch0", svg)

    def test_graph_lays_out_by_stage_unless_asked_not_to(self):
        import contextlib, io
        from primesim_dm import cli
        path = os.path.join(self.dir, "w.sp")
        with open(path, "w") as fh:
            fh.write(stage_decks.lp5x_write_pi())
        for extra, expect in (([], True), (["--old-layout"], False)):
            out = os.path.join(self.dir, "g.svg")
            with contextlib.redirect_stdout(io.StringIO()) as buf:
                self.assertEqual(cli.main(["graph", path, "-o", out] + extra),
                                 0)
            with open(out) as fh:
                svg = fh.read()
            self.assertEqual("2  x_rdl_ch0" in svg, expect)
            self.assertEqual("columns by stage" in buf.getvalue(), expect)

    def test_as_many_drivers_at_both_ends_does_not_fold(self):
        for name, hubs in (("both_ends_tie", 2), ("both_ends_tie_3", 3)):
            a = self.analyze(name)
            self.assertEqual(self.hubs_only(a),
                             [["x_hub%d" % k] for k in range(hubs)])
            self.assertTrue(all(n.startswith("xa_") for n in a.stages[0]))
            self.assertTrue(all(n.startswith("xb_") for n in a.stages[-1]))
            self.assertEqual(len(a.drivers), 2)

    def test_waveforms(self):
        lines = ["V1 a 0 PWL(0 0 1n 1.2)", "V2 b 0 DC 1.2", "V3 c 0 1.1",
                 "V4 d 0 pwl file='x.pwl'", "V5 e 0 PULSE 0 1 0 1p",
                 "V6 f 0 PAT (1 0 0 1p 1p 1n b0101)", "V7 g 0 DC 0 AC 1",
                 "I1 h 0 PWL(0 0 1n 1m)", "I2 i 0 1m"]
        path = os.path.join(self.dir, "w.sp")
        with open(path, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        found = dict((el.name, stages.is_stimulus(el))
                     for el in deck.read([path]).elements)
        self.assertEqual(found, {"V1": True, "V2": False, "V3": False,
                                 "V4": True, "V5": True, "V6": True,
                                 "V7": False, "I1": True, "I2": False})


if __name__ == "__main__":
    unittest.main()
