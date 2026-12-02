import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from primesim_dm import check, deck


class Harness(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write(self, name, text):
        p = os.path.join(self.dir, name)
        with open(p, "w") as fh:
            fh.write(text)
        return p

    def lint(self, text, name="d.sp", **kw):
        path = self.write(name, text)
        dk = deck.read([path], search_dirs=[self.dir])
        c = check.Checker(dk, **kw)
        return dk, c, c.run()

    def codes(self, findings):
        return [f.code for f in findings]


class TestNodeSplitting(Harness):
    def nodes_of(self, line, name, profile=deck.DEFAULT_PROFILE):
        path = self.write("d.sp", line + "\n")
        dk = deck.read([path], search_dirs=[self.dir], profile=profile)
        for el in dk.elements:
            if el.name.lower() == name.lower():
                return el.nodes
        raise AssertionError("no element %s (unparsed: %s, off profile: %s)"
                             % (name, dk.unparsed, dk.off_profile))

    def test_two_terminal(self):
        self.assertEqual(self.nodes_of("R1 a b 1k", "R1"), ["a", "b"])
        self.assertEqual(self.nodes_of("C1 a b 1f", "C1"), ["a", "b"])
        self.assertEqual(self.nodes_of("V1 a 0 DC 1.1", "V1"), ["a", "0"])

    def test_subckt_call(self):
        self.assertEqual(self.nodes_of("X1 a b c mysub p=1", "X1"),
                         ["a", "b", "c"])

    def test_mosfet_keeps_four_nodes(self):
        self.assertEqual(
            self.nodes_of("M1 nd ng ns nb nch w=1u l=30n", "M1",
                          profile="full"),
            ["nd", "ng", "ns", "nb"])

    def test_bjt_three_or_four(self):
        self.assertEqual(self.nodes_of("Q1 nc nb ne npn", "Q1",
                                       profile="full"),
                         ["nc", "nb", "ne"])
        self.assertEqual(self.nodes_of("Q2 nc nb ne ns npn", "Q2",
                                       profile="full"),
                         ["nc", "nb", "ne", "ns"])

    def test_s_element_stops_at_first_param(self):
        self.assertEqual(self.nodes_of("S1 n1 n2 n3 n4 mname=smod", "S1"),
                         ["n1", "n2", "n3", "n4"])

    def test_ibis_b_element(self):
        self.assertEqual(
            self.nodes_of("b nd_pu nd_pd nd_out nd_in nd_en nd_o "
                          "file='x.ibs' type =slow power = off", "b"),
            ["nd_pu", "nd_pd", "nd_out", "nd_in", "nd_en", "nd_o"])

    def test_w_element_uses_N(self):
        self.assertEqual(
            self.nodes_of("W1 i1 i2 iref o1 o2 oref N=2 RLGCfile='x.rlgc'",
                          "W1"),
            ["i1", "i2", "iref", "o1", "o2", "oref"])

    def test_unsplittable_line_is_recorded_not_guessed(self):
        dk, _c, _f = self.lint("Yweird a b c d\n")
        self.assertEqual(dk.elements, [])
        self.assertEqual(len(dk.unparsed), 1)
        self.assertIn("Yweird", dk.unparsed[0][2])

    def test_elements_inside_subckt_are_not_top_level(self):
        dk, _c, _f = self.lint(
            ".subckt s a b\nR1 a b 1k\n.ends\nR2 x y 1k\n")
        self.assertEqual([e.name for e in dk.elements], ["R2"])


class TestIncludeFollowing(Harness):
    def test_relative_include_is_followed(self):
        os.makedirs(os.path.join(self.dir, "models"))
        with open(os.path.join(self.dir, "models", "m.inc"), "w") as fh:
            fh.write(".subckt io a b c\nR1 a b 1k\n.ends\n")
        os.makedirs(os.path.join(self.dir, "sim"))
        p = os.path.join(self.dir, "sim", "d.sp")
        with open(p, "w") as fh:
            fh.write(".include '../models/m.inc'\nX1 x y z io\nR9 x y 1k\n")
        dk = deck.read([p])
        self.assertEqual(len(dk.files), 2)
        self.assertIn("io", dk.subckts)
        self.assertEqual(dk.missing_includes, [])
        codes = [f.code for f in check.Checker(dk).run()]
        self.assertNotIn("undefined-subckt", codes)
        self.assertNotIn("port-count", codes)

    def test_missing_relative_include_is_reported(self):
        _dk, _c, f = self.lint(".include '../nope/m.inc'\nR1 a b 1k\n"
                               "R2 a b 1k\n")
        self.assertIn("missing-include", [x.code for x in f])

    def test_bare_lib_section_is_not_a_missing_file(self):
        _dk, _c, f = self.lint(".lib tt\nR1 a b 1k\nR2 a b 1k\n")
        self.assertEqual([x for x in f if x.code == "missing-include"], [])

    def test_no_includes_flag(self):
        with open(os.path.join(self.dir, "m.inc"), "w") as fh:
            fh.write(".subckt io a b\n.ends\n")
        p = self.write("d.sp", ".include 'm.inc'\nR1 a b 1k\nR2 a b 1k\n")
        dk = deck.read([p], follow_includes=False)
        self.assertEqual(len(dk.files), 1)
        self.assertEqual(dk.missing_includes, [])


class TestIncompleteNetlist(Harness):
    """A '.include' inside a library is often relative to the run directory,
    not to the library - and when one cannot be read, everything the checker
    concludes about connectivity is downstream of that."""

    def test_include_resolves_against_the_top_deck_directory(self):
        os.makedirs(os.path.join(self.dir, "run", "DB"))
        os.makedirs(os.path.join(self.dir, "lib"))
        with open(os.path.join(self.dir, "lib", "ch.lib"), "w") as fh:
            fh.write(".include './DB/inst.sp'\n")
        with open(os.path.join(self.dir, "run", "DB", "inst.sp"), "w") as fh:
            fh.write(".subckt rdl a b\nR1 a b 0.1\n.ends\n")
        top = os.path.join(self.dir, "run", "top.sp")
        with open(top, "w") as fh:
            fh.write(".include '../lib/ch.lib'\nX1 n1 n2 rdl\nR9 n1 n2 1k\n")
        dk = deck.read([top])
        self.assertEqual(dk.missing_includes, [])
        self.assertIn("rdl", dk.subckts)

    def test_connectivity_checks_are_skipped_when_a_file_is_missing(self):
        _dk, _c, f = self.lint(".include 'gone.inc'\n"
                               "X1 a b c io\nR1 z z2 1k\n")
        codes = [x.code for x in f]
        self.assertIn("missing-include", codes)
        self.assertIn("checks-skipped", codes)
        # the noise these would have produced is suppressed
        self.assertNotIn("floating-net", codes)
        self.assertNotIn("isolated-instance", codes)

    def test_force_connectivity_runs_them_anyway(self):
        _dk, _c, f = self.lint(".include 'gone.inc'\n"
                               "X1 a b c io\nR1 z z2 1k\n",
                               force_connectivity=True)
        codes = [x.code for x in f]
        self.assertIn("floating-net", codes)
        self.assertNotIn("checks-skipped", codes)

    def test_complete_netlist_still_runs_them(self):
        _dk, _c, f = self.lint("R1 a b 1k\nR2 b c 1k\n")
        codes = [x.code for x in f]
        self.assertIn("floating-net", codes)
        self.assertNotIn("checks-skipped", codes)


CORNERS = """\
.lib tt
.subckt ch a b
Rtt a b 0.10
.ends
Xtt_only p q ch
.endl tt
.lib ff
.subckt ch a b
Rff a b 0.08
.ends
Xff_only p q ch
.endl ff
"""


class TestLibSections(Harness):
    """`.lib file tt` activates the tt section only. Reading the whole file
    pulls every corner in at once, which shows up as the same subckt and the
    same element names defined over and over."""

    def test_only_the_named_section_is_read(self):
        self.write("corners.lib", CORNERS)
        p = self.write("top.sp", ".lib 'corners.lib' tt\n"
                                 "X1 n1 n2 ch\nR9 n1 n2 1k\n")
        dk = deck.read([p])
        self.assertEqual(len(dk.subckts), 1)
        names = sorted(e.name for e in dk.elements)
        self.assertIn("Xtt_only", names)
        self.assertNotIn("Xff_only", names)
        self.assertEqual([f.code for f in check.Checker(dk).run()
                          if f.code == "duplicate-name"], [])

    def test_other_section_gives_the_other_content(self):
        self.write("corners.lib", CORNERS)
        p = self.write("top.sp", ".lib 'corners.lib' ff\nR9 n1 n2 1k\n")
        dk = deck.read([p])
        self.assertIn("Xff_only", [e.name for e in dk.elements])
        self.assertNotIn("Xtt_only", [e.name for e in dk.elements])

    def test_same_file_twice_under_two_sections(self):
        self.write("corners.lib", CORNERS)
        p = self.write("top.sp", ".lib 'corners.lib' tt\n"
                                 ".lib 'corners.lib' ff\nR9 n1 n2 1k\n")
        dk = deck.read([p])
        names = [e.name for e in dk.elements]
        self.assertIn("Xtt_only", names)
        self.assertIn("Xff_only", names)

    def test_plain_include_activates_no_section(self):
        self.write("corners.lib", CORNERS)
        p = self.write("top.sp", ".include 'corners.lib'\nR9 n1 n2 1k\n")
        dk = deck.read([p])
        self.assertEqual(dk.subckts, {})
        self.assertEqual([e.name for e in dk.elements], ["R9"])

    def test_content_outside_any_section_is_always_read(self):
        self.write("mixed.lib", ".subckt always a b\nR1 a b 1k\n.ends\n"
                                + CORNERS)
        p = self.write("top.sp", ".lib 'mixed.lib' tt\nR9 n1 n2 1k\n")
        dk = deck.read([p])
        self.assertIn("always", dk.subckts)
        self.assertIn("ch", dk.subckts)

    def test_line_numbers_survive_the_blanking(self):
        self.write("corners.lib", CORNERS)
        p = self.write("top.sp", ".lib 'corners.lib' ff\nR9 n1 n2 1k\n")
        dk = deck.read([p])
        xff = [e for e in dk.elements if e.name == "Xff_only"][0]
        self.assertEqual(xff.line, 11)      # its real line in corners.lib


class TestBoundaries(Harness):
    """A DM check has no business reading a transistor-level IO model or the
    PDK underneath it. Interfaces yes, insides no."""

    IO_SPF = (".subckt io_cell VDD VSS PAD DIN\n"
              "Xm1 n1 DIN VSS VSS nch w=1u\n"
              "Cp1 n1 VSS 1.2f\n.ends\n")
    TOP = ("X1 vdd vss pad din io_cell\nR9 pad vss 1k\n"
           "V2 vdd 0 DC 1.1\nV3 vss 0 DC 0\nV4 din 0 DC 0\n")

    def test_spf_is_opaque_by_default(self):
        self.write("io.spf", self.IO_SPF)
        p = self.write("top.sp", ".include 'io.spf'\n" + self.TOP)
        dk = deck.read([p])
        self.assertEqual(len(dk.opaque_files), 1)
        self.assertEqual(len(dk.files), 1)          # the spf is not listed
        self.assertIn("io_cell", dk.subckts)        # but its ports are known
        codes = [f.code for f in check.Checker(dk).run()]
        self.assertNotIn("undefined-subckt", codes)
        self.assertNotIn("port-count", codes)

    def test_opaque_still_catches_a_port_count_error(self):
        self.write("io.spf", self.IO_SPF)
        p = self.write("top.sp", ".include 'io.spf'\n"
                                 "X1 vdd vss pad io_cell\nR9 pad vss 1k\n")
        dk = deck.read([p])
        self.assertIn("port-count", [f.code for f in check.Checker(dk).run()])

    def test_opting_out_reads_the_spf(self):
        self.write("io.spf", self.IO_SPF)
        p = self.write("top.sp", ".include 'io.spf'\n" + self.TOP)
        dk = deck.read([p], opaque=[])
        self.assertEqual(dk.opaque_files, [])
        self.assertEqual(len(dk.files), 2)

    def test_skip_does_not_open_the_file(self):
        self.write("pdk.lib", ".model nch nmos level=54\n")
        self.write("io.inc", ".include 'pdk.lib'\n" + self.IO_SPF)
        p = self.write("top.sp", ".include 'io.inc'\n" + self.TOP)
        dk = deck.read([p], skip=[r"pdk\.lib$"])
        self.assertEqual(len(dk.skipped_files), 1)
        self.assertEqual(dk.missing_includes, [])   # skipped is not missing
        self.assertIn("io_cell", dk.subckts)

    def test_max_depth_stops_the_walk(self):
        self.write("deep.inc", ".subckt deep a b\nR1 a b 1k\n.ends\n")
        self.write("mid.inc", ".include 'deep.inc'\n" + self.IO_SPF)
        p = self.write("top.sp", ".include 'mid.inc'\n" + self.TOP)

        full = deck.read([p])
        self.assertIn("deep", full.subckts)

        capped = deck.read([p], max_depth=1)
        self.assertNotIn("deep", capped.subckts)
        self.assertIn("io_cell", capped.subckts)
        self.assertEqual(len(capped.depth_limited), 1)

    def test_a_full_path_is_matched_literally(self):
        # a pasted path is not a safe regex - '+' and '()' would make it
        # match nothing at all
        odd = os.path.join(self.dir, "a+b(1)")
        os.makedirs(odd)
        with open(os.path.join(odd, "pdk.lib"), "w") as fh:
            fh.write(".model nch nmos\n")
        self.write("io.inc", ".include '%s'\n%s"
                   % (os.path.join(odd, "pdk.lib"), self.IO_SPF))
        p = self.write("top.sp", ".include 'io.inc'\n" + self.TOP)
        dk = deck.read([p], skip=[os.path.join(odd, "pdk.lib")])
        self.assertEqual(len(dk.skipped_files), 1)
        self.assertEqual(dk.unused_filters, [])

    def test_a_directory_skips_everything_under_it(self):
        sub = os.path.join(self.dir, "pdk")
        os.makedirs(sub)
        for i in (1, 2):
            with open(os.path.join(sub, "m%d.lib" % i), "w") as fh:
                fh.write(".model nch nmos\n")
        self.write("io.inc", ".include '%s'\n.include '%s'\n%s"
                   % (os.path.join(sub, "m1.lib"),
                      os.path.join(sub, "m2.lib"), self.IO_SPF))
        p = self.write("top.sp", ".include 'io.inc'\n" + self.TOP)
        dk = deck.read([p], skip=[sub])
        self.assertEqual(len(dk.skipped_files), 2)

    def test_a_pattern_that_matches_nothing_is_reported(self):
        p = self.write("top.sp", self.TOP)
        dk = deck.read([p], skip=["/no/such/path.lib"])
        self.assertEqual(len(dk.unused_filters), 1)
        codes = [f.code for f in check.Checker(dk).run()]
        self.assertIn("filter-unused", codes)

    def test_a_regex_that_matches_is_not_reported_unused(self):
        self.write("io.spf", self.IO_SPF)
        p = self.write("top.sp", ".include 'io.spf'\n" + self.TOP)
        dk = deck.read([p], skip=[r"\.spf$"])
        self.assertEqual(dk.unused_filters, [])

    def test_the_top_deck_is_never_skipped_or_made_opaque(self):
        p = self.write("top.spf", self.TOP)
        dk = deck.read([p], skip=[r"\.spf$"])
        self.assertEqual(dk.skipped_files, [])
        self.assertEqual(len(dk.elements), 5)


class TestChecks(Harness):
    SUB = ".subckt io_cell VDD VSS PAD DIN\nR1 PAD DIN 1k\n.ends\n"

    def test_port_count_mismatch(self):
        _dk, _c, f = self.lint(
            self.SUB + "X1 vdd vss pad io_cell\nR9 pad vss 1k\n")
        self.assertIn("port-count", self.codes(f))

    def test_correct_port_count_is_quiet(self):
        _dk, _c, f = self.lint(
            self.SUB + "X1 vdd vss pad din io_cell\n"
            "R9 pad vss 1k\nR8 din vss 1k\nR7 vdd vss 1k\n")
        self.assertNotIn("port-count", self.codes(f))

    def test_undefined_subckt(self):
        _dk, _c, f = self.lint("X1 a b nosuch\nR1 a b 1k\n")
        self.assertIn("undefined-subckt", self.codes(f))

    def test_duplicate_element_name(self):
        _dk, _c, f = self.lint("R1 a b 1k\nR1 b c 1k\nR2 c a 1k\n")
        self.assertIn("duplicate-name", self.codes(f))

    def test_missing_include(self):
        _dk, _c, f = self.lint(".include 'nope.inc'\nR1 a b 1k\nR2 a b 1k\n")
        self.assertIn("missing-include", self.codes(f))

    def test_floating_net(self):
        _dk, _c, f = self.lint("R1 a b 1k\nR2 b c 1k\n")
        floating = [x.message for x in f if x.code == "floating-net"]
        self.assertTrue(any("net a " in m for m in floating))
        self.assertTrue(any("net c " in m for m in floating))

    def test_ground_and_globals_are_not_floating(self):
        _dk, _c, f = self.lint(".global vddq\nR1 a 0 1k\nR2 a vddq 1k\n")
        self.assertEqual([x for x in f if x.code == "floating-net"], [])

    def test_keep_net_exempts(self):
        _dk, _c, f = self.lint("R1 probe_x b 1k\nR2 b c 1k\n",
                               keep_nets=["^probe_", "^c$"])
        self.assertEqual([x for x in f if x.code == "floating-net"], [])

    def test_zero_ohm_resistor_reported_as_merged(self):
        _dk, c, f = self.lint("Rs a b 0\nR1 a x 1k\nR2 b y 1k\n"
                              "R3 x y 1k\n")
        merged = [x for x in f if x.code == "merged-net"]
        self.assertEqual(len(merged), 1)
        self.assertIn("a and b", merged[0].message)
        self.assertEqual(c.merged[0][2], "Rs = 0 ohm")

    def test_normal_resistor_is_not_merged(self):
        _dk, _c, f = self.lint("Rs a b 50\nR1 a x 1k\nR2 b y 1k\nR3 x y 1k\n")
        self.assertEqual([x for x in f if x.code == "merged-net"], [])

    def test_dot_connect_is_merged(self):
        _dk, _c, f = self.lint(".connect a b\nR1 a x 1k\nR2 b x 1k\n"
                               "R3 x 0 1k\n")
        self.assertIn("merged-net", self.codes(f))

    def test_isolated_instance(self):
        _dk, _c, f = self.lint(
            self.SUB + "X1 p q r s io_cell\nR1 m n 1k\nR2 n o 1k\n")
        self.assertIn("isolated-instance", self.codes(f))

    def test_case_folding_joins_nets(self):
        _dk, dk_c, f = self.lint("R1 PAD_DQ0 b 1k\nR2 pad_dq0 c 1k\n"
                                 "R3 b c 1k\n")
        self.assertEqual([x for x in f if x.code == "floating-net"], [])


class TestPortability(Harness):
    """Reads must not depend on the machine's locale, writes must not depend
    on its line-ending convention - decks get made on one box and run on
    another."""

    def test_cp949_bytes_do_not_crash_the_parser(self):
        p = os.path.join(self.dir, "m.inc")
        with open(p, "wb") as fh:
            fh.write("* \uc0c1\ud0dc \uc8fc\uc11d\n".encode("cp949"))
            fh.write(b".subckt io a b\nR1 a b 1k\n.ends\n")
        d = self.write("d.sp", ".include 'm.inc'\nX1 x y io\nR9 x y 1k\n")
        dk = deck.read([d])
        self.assertIn("io", dk.subckts)
        self.assertEqual([f.code for f in check.Checker(dk).run()
                          if f.code == "undefined-subckt"], [])

    def test_crlf_deck_parses(self):
        p = os.path.join(self.dir, "d.sp")
        with open(p, "wb") as fh:
            fh.write(b".subckt io a b\r\nR1 a b 1k\r\n.ends\r\n"
                     b"X1 x y io\r\nR9 x y 1k\r\n")
        dk = deck.read([p])
        self.assertEqual(sorted(e.name for e in dk.elements), ["R9", "X1"])
        self.assertEqual(dk.unparsed, [])


class TestValueParsing(unittest.TestCase):
    def test_suffixes(self):
        self.assertEqual(check.parse_value("0"), 0.0)
        self.assertEqual(check.parse_value("1k"), 1e3)
        self.assertEqual(check.parse_value("1meg"), 1e6)
        self.assertEqual(check.parse_value("1m"), 1e-3)
        self.assertEqual(check.parse_value("1T"), 1e12)
        self.assertEqual(check.parse_value("2.5n"), 2.5e-9)
        self.assertEqual(check.parse_value("1e3"), 1e3)
        self.assertIsNone(check.parse_value("'r_expr'"))
        self.assertIsNone(check.parse_value(None))


if __name__ == "__main__":
    unittest.main()


class TestTerminationOutput(Harness):
    """Emitting terminations for one-sided nets - the nets a deck forgot, or
    the pins it genuinely does not use."""

    SUB = ".subckt io VDD VSS PAD DIN EN\nR1 PAD DIN 1k\n.ends\n"
    DECK = (SUB + "XIO vdd vss pad din en io\nXRX vdd vss pad rx en2 io\n"
            "Vd vdd 0 DC 1.1\nVs vss 0 DC 0\nVi din 0 DC 0\n"
            "Ve en 0 DC 1.1\n")

    def floating_of(self, text=None, **kw):
        dk = deck.read([self.write("d.sp", text or self.DECK)])
        return dk, check.Checker(dk, **kw).floating_nets()

    def test_finds_the_one_sided_nets(self):
        _dk, floating = self.floating_of()
        self.assertEqual(sorted(n for n, _e, _i in floating), ["en2", "rx"])

    def test_resistor_lines(self):
        dk, floating = self.floating_of()
        text = check.render_terminations(dk, floating, kind="rload",
                                         value="1T", to="0")
        lines = [l for l in text.splitlines() if l.startswith("Rterm_")]
        self.assertEqual(len(lines), 2)
        self.assertIn("1T", lines[0])
        self.assertTrue(lines[0].split()[2] == "0")

    def test_capacitor_lines(self):
        dk, floating = self.floating_of()
        text = check.render_terminations(dk, floating, kind="cload",
                                         value2="5f", to="vss",
                                         prefix="Rterm_")
        lines = [l for l in text.splitlines() if l.startswith("Cterm_")]
        self.assertEqual(len(lines), 2)
        self.assertIn("5f", lines[0])

    def test_rc_emits_both(self):
        dk, floating = self.floating_of()
        text = check.render_terminations(dk, floating, kind="rc")
        self.assertEqual(len([l for l in text.splitlines()
                              if l.startswith("Rterm_")]), 2)
        self.assertEqual(len([l for l in text.splitlines()
                              if l.startswith("Cterm_")]), 2)

    def test_nodes_only_generates_no_elements(self):
        dk, floating = self.floating_of()
        text = check.render_terminations(dk, floating, kind="none")
        self.assertEqual([l for l in text.splitlines()
                          if not l.startswith("*")], [])
        self.assertIn("rx", text)
        self.assertIn("en2", text)

    def test_every_line_names_its_port(self):
        dk, floating = self.floating_of()
        text = check.render_terminations(dk, floating)
        for line in text.splitlines():
            if line.startswith("Rterm_"):
                self.assertIn("$", line)
                self.assertIn("port", line)

    def test_generated_names_avoid_existing_elements(self):
        text = self.DECK + "Rterm_1 a b 1k\nRterm_2 b c 1k\nRterm_3 c a 1k\n"
        dk, floating = self.floating_of(text)
        out = check.render_terminations(dk, floating)
        made = [l.split()[0].lower() for l in out.splitlines()
                if l.startswith("Rterm_")]
        existing = set(e.name.lower() for e in dk.elements)
        self.assertEqual([m for m in made if m in existing], [])

    def test_keep_net_removes_it_from_the_list(self):
        _dk, floating = self.floating_of(keep_nets=["^en2$"])
        self.assertEqual([n for n, _e, _i in floating], ["rx"])

    def test_nothing_to_do_is_not_an_error(self):
        dk, floating = self.floating_of("R1 a b 1k\nR2 b a 1k\n")
        self.assertEqual(floating, [])
        self.assertIn("nothing to terminate",
                      check.render_terminations(dk, floating))


class TestSamePinTwice(Harness):
    """A net an instance passes to two of its own pins is not connected.

    SPICE says the two pins are one node, and that is true; it is just not
    what a DM check is asked.  "Is this node wired to anything?" is about
    other elements, and an instance reaching a node twice still leaves that
    node ending inside it.
    """

    DECK = """* t
.subckt rdl a b c d
R1 a b 0.1
R2 c d 0.1
.ends
.subckt drv p q
R1 p q 1k
.ends
X_RDL bump_vssi_3 bump_vssi_3 pad_a lone rdl
X_DRV pad_a other drv
.end
"""

    def test_a_doubly_tied_net_is_still_one_sided(self):
        _dk, _c, findings = self.lint(self.DECK)
        floating = [f for f in findings if f.code == "floating-net"]
        nets = sorted(f.message.split()[1] for f in floating)
        self.assertIn("bump_vssi_3", nets)
        self.assertIn("lone", nets)
        self.assertNotIn("pad_a", nets)     # two elements really do touch it

    def test_the_message_names_both_ports(self):
        _dk, _c, findings = self.lint(self.DECK)
        msg = [f.message for f in findings
               if f.code == "floating-net" and "bump_vssi_3" in f.message][0]
        self.assertIn("X_RDL and nothing else, at ports 0, 1", msg)

    def test_one_port_still_reads_the_old_way(self):
        _dk, _c, findings = self.lint(self.DECK)
        msg = [f.message for f in findings
               if f.code == "floating-net" and " lone " in f.message][0]
        self.assertIn("(port 3)", msg)

    def test_touching_counts_elements_not_ports(self):
        dk, _c, _f = self.lint(self.DECK)
        self.assertEqual(len(dk.net_users["bump_vssi_3"]), 2)   # two ports
        self.assertEqual(check.touching(dk.net_users["bump_vssi_3"]), 1)
        self.assertEqual(check.touching(dk.net_users["pad_a"]), 2)

    def test_terminate_offers_it(self):
        # it was invisible to the termination pass for the same reason
        _dk, c, _f = self.lint(self.DECK)
        self.assertIn("bump_vssi_3", [n for n, _el, _i in c.floating_nets()])

    def test_an_instance_reaching_only_itself_is_isolated(self):
        _dk, _c, findings = self.lint("""* t
.subckt rdl a b
R1 a b 0.1
.ends
X_ALONE selfnet selfnet rdl
.end
""")
        self.assertIn("isolated-instance", self.codes(findings))


class TestTerminationOrder(Harness):
    DECK = """* t
.subckt io a b c d
R1 a b 1k
R2 c d 1k
.ends
.subckt pkg p q
R1 p q 1
.ends
XIO_1  pad1 zz_late aa_early mid1 io
XPKG_1 ball1 pad1 pkg
XIO_0  pad0 zz_first aa_second mid0 io
.end
"""

    def render(self, **kw):
        dk, c, _f = self.lint(self.DECK)
        kw.setdefault("kind", "rload")
        return check.render_terminations(dk, c.floating_nets(), **kw)

    def nets_in(self, text):
        out = []
        for line in text.splitlines():
            if line.startswith("Rterm_"):
                out.append(line.split()[1])
        return out

    def test_by_instance_is_the_default(self):
        self.assertEqual(self.render(), self.render(sort="instance"))

    def test_by_net_on_request(self):
        nets = self.nets_in(self.render(sort="net"))
        self.assertEqual(nets, sorted(nets))

    def test_default_is_a_tiny_capacitor(self):
        dk, c, _f = self.lint(self.DECK)
        text = check.render_terminations(dk, c.floating_nets())
        first = [l for l in text.splitlines() if l.startswith("Cterm_")][0]
        self.assertEqual(first.split()[1:4], ["zz_late", "0", "0.001p"])
        self.assertNotIn("Rterm_", text)

    def test_by_instance_follows_the_deck_then_the_ports(self):
        text = self.render(sort="instance")
        # deck order: XIO_1 before XPKG_1 before XIO_0, and within an
        # instance the pins come in the order they are written
        # pad1 joins XIO_1 to XPKG_1 so it is not one-sided; pad0 has no
        # partner, which is why XIO_0 brings four
        self.assertEqual(self.nets_in(text),
                         ["zz_late", "aa_early", "mid1",
                          "ball1", "pad0", "zz_first", "aa_second", "mid0"])

    def test_each_instance_gets_a_heading_with_its_count(self):
        text = self.render(sort="instance")
        self.assertIn("*--- XIO_1  (3 node(s))", text)
        self.assertIn("*--- XPKG_1  (1 node(s))", text)
        self.assertIn("*--- XIO_0  (4 node(s))", text)
        self.assertEqual(text.count("*--- "), 3)

    def test_the_listing_form_groups_too(self):
        text = self.render(sort="instance", kind="none")
        self.assertIn("*--- XIO_1  (3 node(s))", text)
        self.assertNotIn("Rterm_", text)

    def test_numbering_follows_whatever_order_was_asked_for(self):
        text = self.render(sort="instance")
        first = [l for l in text.splitlines() if l.startswith("Rterm_")][0]
        self.assertTrue(first.startswith("Rterm_1 "))
        self.assertIn("zz_late", first)


class TestReferenceFiles(Harness):
    """Is the deck simulating with the pattern and options it should be?

    Matched on content, never on path: the same file copied somewhere else
    under another name is still the same file, and that is the whole point
    of the check.
    """

    PATTERN = "* pattern\n.param tpat=1n\nVPAT pat 0 PWL 0 0 1n 1.1\n"
    OPTIONS = ".option post=2 accurate\n.temp 25\n"

    def deck_with(self, *includes):
        lines = ["* d"]
        for inc in includes:
            lines.append(".include '%s'" % inc)
        lines.append("XA a b sub")
        lines.append(".end")
        return "\n".join(lines) + "\n"

    def run_with(self, deck_text, patterns=(), options=(), **kw):
        from primesim_dm import check as check_mod
        old = (check_mod.REFERENCE_PATTERN_FILES,
               check_mod.REFERENCE_OPTION_FILES)
        check_mod.REFERENCE_PATTERN_FILES = list(patterns)
        check_mod.REFERENCE_OPTION_FILES = list(options)
        try:
            return self.lint(deck_text, **kw)
        finally:
            (check_mod.REFERENCE_PATTERN_FILES,
             check_mod.REFERENCE_OPTION_FILES) = old

    def test_nothing_configured_says_nothing(self):
        _dk, _c, findings = self.run_with(self.deck_with())
        codes = self.codes(findings)
        self.assertNotIn("improper-pattern", codes)
        self.assertNotIn("improper-option", codes)

    def test_blank_entries_are_ignored(self):
        _dk, _c, findings = self.run_with(self.deck_with(),
                                          patterns=["", "   "])
        self.assertNotIn("improper-pattern", self.codes(findings))

    def test_a_copy_under_another_name_counts_as_a_match(self):
        ref = self.write("golden.pat", self.PATTERN)
        self.write("somebody_elses_copy.pat", self.PATTERN)
        _dk, _c, findings = self.run_with(
            self.deck_with("somebody_elses_copy.pat"), patterns=[ref])
        self.assertNotIn("improper-pattern", self.codes(findings))
        note = [f for f in findings if f.code == "reference-file"][0]
        self.assertIn("somebody_elses_copy.pat", note.message)

    def test_different_content_warns(self):
        ref = self.write("golden.inc", self.OPTIONS)
        self.write("local.inc", ".option post=1\n.temp 85\n")
        _dk, _c, findings = self.run_with(
            self.deck_with("local.inc"), options=[ref])
        bad = [f for f in findings if f.code == "improper-option"]
        self.assertEqual(len(bad), 1)
        self.assertIn("golden.inc", bad[0].message)

    def test_a_deck_that_reads_it_not_at_all_warns(self):
        ref = self.write("golden.pat", self.PATTERN)
        _dk, _c, findings = self.run_with(self.deck_with(), patterns=[ref])
        self.assertIn("improper-pattern", self.codes(findings))

    def test_line_endings_and_trailing_space_do_not_count(self):
        # the same file checked out on Windows and on the farm
        ref = self.write("golden.inc", self.OPTIONS)
        path = os.path.join(self.dir, "crlf.inc")
        with open(path, "wb") as fh:
            fh.write(self.OPTIONS.replace("\n", "   \r\n").encode())
        _dk, _c, findings = self.run_with(
            self.deck_with("crlf.inc"), options=[ref])
        self.assertNotIn("improper-option", self.codes(findings))

    def test_a_skipped_file_still_counts(self):
        # --skip is pointed at exactly the sort of directory these live in,
        # and "you skipped it" is no reason to report it missing
        from primesim_dm import check as check_mod
        ref = self.write("golden.inc", self.OPTIONS)
        self.write("pdk_opt.inc", self.OPTIONS)
        path = self.write("d.sp", self.deck_with("pdk_opt.inc"))
        dk = deck.read([path], search_dirs=[self.dir], skip=["pdk_opt"])
        self.assertTrue(dk.skipped_files)       # it really was skipped
        old = check_mod.REFERENCE_OPTION_FILES
        check_mod.REFERENCE_OPTION_FILES = [ref]
        try:
            findings = check_mod.Checker(dk).run()
        finally:
            check_mod.REFERENCE_OPTION_FILES = old
        self.assertNotIn("improper-option", self.codes(findings))

    def test_an_unreadable_reference_is_reported_not_passed(self):
        missing = os.path.join(self.dir, "not_there.pat")
        _dk, _c, findings = self.run_with(self.deck_with(),
                                          patterns=[missing])
        bad = [f for f in findings if f.code == "improper-pattern"]
        self.assertEqual(len(bad), 1)
        self.assertIn("cannot be read", bad[0].message)

    def test_both_kinds_report_under_their_own_code(self):
        pat = self.write("p.pat", self.PATTERN)
        opt = self.write("o.inc", self.OPTIONS)
        _dk, _c, findings = self.run_with(self.deck_with(),
                                          patterns=[pat], options=[opt])
        codes = self.codes(findings)
        self.assertIn("improper-pattern", codes)
        self.assertIn("improper-option", codes)


class TestSiNodeRule(Harness):
    """SI decks: a signal node joins one driver and one receiver, no more."""

    DECK = """* t
.subckt blk i o
R1 i o 50
.ends
XDRV  din  mid  blk
XRCV  mid  dout blk
XSTUB mid  spur blk
XLONE alone lonelier blk
Rterm dout 0 50
.end
"""

    def si(self, text=None, **kw):
        from primesim_dm import check as check_mod
        path = self.write("d.sp", text or self.DECK)
        dk = deck.read([path], search_dirs=[self.dir])
        c = check_mod.Checker(dk, si=True, **kw)
        return [f for f in c.run() if f.code == "si-node-fanout"]

    def nets_flagged(self, findings):
        return sorted(f.message.split()[1] for f in findings)

    def test_off_unless_asked_for(self):
        _dk, _c, findings = self.lint(self.DECK)
        self.assertNotIn("si-node-fanout", self.codes(findings))

    def test_a_node_joining_two_passes(self):
        # mid has three, but dout has XRCV and Rterm - exactly two
        self.assertNotIn("dout", self.nets_flagged(self.si()))

    def test_three_is_a_failure_not_only_one(self):
        flagged = self.nets_flagged(self.si())
        self.assertIn("mid", flagged)        # three
        self.assertIn("spur", flagged)       # one
        self.assertIn("alone", flagged)      # one

    def test_it_is_an_error_so_the_run_fails(self):
        self.assertTrue(all(f.severity == check.SEV_ERROR for f in self.si()))

    def test_the_message_names_what_is_on_the_net(self):
        msg = [f.message for f in self.si() if f.message.split()[1] == "mid"][0]
        self.assertIn("joins 3 element(s)", msg)
        for name in ("XDRV", "XRCV", "XSTUB"):
            self.assertIn(name, msg)

    def test_passives_can_be_left_out_of_the_count(self):
        # driver + receiver + a termination is still a two-element node to
        # an SI reviewer, so this has to be a choice rather than a verdict
        with_r = self.nets_flagged(self.si())
        without = self.nets_flagged(self.si(si_ignore_passives=True))
        self.assertNotIn("dout", with_r)
        self.assertIn("dout", without)       # now only XRCV counts

    def test_ground_and_globals_are_left_alone(self):
        text = "* t\n.global vdd\nXA vdd 0 n1 blk3\nXB vdd 0 n1 blk3\n.end\n"
        flagged = self.nets_flagged(self.si(text))
        self.assertNotIn("vdd", flagged)
        self.assertNotIn("0", flagged)

    def test_keep_net_exempts_a_node(self):
        self.assertIn("mid", self.nets_flagged(self.si()))
        self.assertNotIn("mid", self.nets_flagged(self.si(keep_nets=["^mid$"])))

    def test_the_expected_count_can_be_changed(self):
        flagged = self.nets_flagged(self.si(si_expect=3))
        self.assertNotIn("mid", flagged)     # three is right now
        self.assertIn("dout", flagged)       # two is not
