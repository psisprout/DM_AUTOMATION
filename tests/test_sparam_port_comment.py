import io
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import sparam_port_comment as spc  # noqa: E402

# the port-name readers this output is written for
# (chanxt / sparabbs touchstone.py and primesim-dm spice.py)
TOUCHSTONE_READER = re.compile(
    r"^\s*!\s*port\s*[\[#]?\s*(\d+)\s*\]?\s*[:=]?\s+(\S.*?)\s*$", re.IGNORECASE)
NODE_READER = re.compile(r"^\s*\*\s*node\s*(\d+)[\s:=]+(\S+)", re.I)


def names(text):
    ports, _ = spc.parse_ports(text)
    return [n for _, n in ports]


def indexed(text):
    ports, _ = spc.parse_ports(text)
    return ports


class PlainListTest(unittest.TestCase):

    def test_comma_list(self):
        self.assertEqual(names("DQ0_SoC, DQ0_DRAM, DQ1_SoC, VDDQ"),
                         ["DQ0_SoC", "DQ0_DRAM", "DQ1_SoC", "VDDQ"])

    def test_whitespace_and_lines(self):
        self.assertEqual(names("A B\nC\tD; E | F"), list("ABCDEF"))

    def test_korean_sentence(self):
        ports, notes = spc.parse_ports(
            "포트 순서는 DQ0_SoC, DQ0_DRAM 그리고 VDDQ입니다.")
        self.assertEqual([n for _, n in ports], ["DQ0_SoC", "DQ0_DRAM", "VDDQ"])
        self.assertTrue(any("dropped" in n for n in notes))

    def test_english_sentence(self):
        self.assertEqual(names("Ports are DQ0, DQ1 and VDDQ."),
                         ["DQ0", "DQ1", "VDDQ"])

    def test_count_is_not_a_port(self):
        self.assertEqual(names("8 ports: DQ0, DQ1"), ["DQ0", "DQ1"])
        self.assertEqual(names("총 4개 포트: A, B"), ["A", "B"])

    def test_short_names_kept(self):
        self.assertEqual(names("IN, OUT, A"), ["IN", "OUT", "A"])

    def test_remarks_and_quantities_dropped(self):
        self.assertEqual(names("VDDQ (1.1V rail), DQ0, 1.8V"), ["VDDQ", "DQ0"])

    def test_names_with_digits_and_dots(self):
        self.assertEqual(names("3V3_EN U1.A1 P1_SoC"), ["3V3_EN", "U1.A1", "P1_SoC"])

    def test_p_numbers_are_names_in_a_list(self):
        self.assertEqual(names("P1 P2 P3"), ["P1", "P2", "P3"])


class RangeTest(unittest.TestCase):

    def test_tilde(self):
        self.assertEqual(spc.expand("DQ0~DQ3"), ["DQ0", "DQ1", "DQ2", "DQ3"])
        self.assertEqual(spc.expand("DQ0~3"), ["DQ0", "DQ1", "DQ2", "DQ3"])

    def test_tilde_with_suffix(self):
        want = ["DQ0_SoC", "DQ1_SoC", "DQ2_SoC"]
        self.assertEqual(spc.expand("DQ0_SoC~DQ2_SoC"), want)
        self.assertEqual(spc.expand("DQ0~DQ2_SoC"), want)
        self.assertEqual(spc.expand("DQ0_SoC~2"), want)
        self.assertEqual(spc.expand("CA00~02_T1"), ["CA00_T1", "CA01_T1", "CA02_T1"])

    def test_bus(self):
        self.assertEqual(spc.expand("DQ[0:2]"), ["DQ0", "DQ1", "DQ2"])
        self.assertEqual(spc.expand("DQ<2:0>_DRAM"), ["DQ2_DRAM", "DQ1_DRAM", "DQ0_DRAM"])
        self.assertEqual(spc.expand("D[0:1]_T[1:2]"), ["D0_T1", "D0_T2", "D1_T1", "D1_T2"])

    def test_zero_padding(self):
        self.assertEqual(spc.expand("CA08~CA10"), ["CA08", "CA09", "CA10"])

    def test_spaced_range_in_text(self):
        self.assertEqual(names("DQ0 ~ DQ2, CK < 0 : 1 >"),
                         ["DQ0", "DQ1", "DQ2", "CK0", "CK1"])

    def test_bad_range(self):
        with self.assertRaises(spc.PortTextError):
            spc.expand("DQ0~CK3")
        with self.assertRaises(spc.PortTextError):
            spc.expand("DQ0~DQ3~")


class NumberedTest(unittest.TestCase):

    def test_forms(self):
        text = "\n".join([
            "1: A", "2 = B", "3 C", "port 4 = D", "Port[5] = E", "P6 F",
            "! Port[7] = G", "*node 8 H", "9) I", "10. J", "11 -> K",
            "12 is L", "(13) M", "#14 N",
        ])
        self.assertEqual(names(text), list("ABCDEFGHIJKLMN"))

    def test_korean_forms(self):
        self.assertEqual(
            indexed("포트1은 DQ0_SoC, 포트 2: DQ0_DRAM, 3번 포트는 VDDQ, 4번 - VSS"),
            [(1, "DQ0_SoC"), (2, "DQ0_DRAM"), (3, "VDDQ"), (4, "VSS")])
        self.assertEqual(
            indexed("1번은 DQ0_SoC이고, 2번은 DQ0_DRAM이다. 3번 - VSS"),
            [(1, "DQ0_SoC"), (2, "DQ0_DRAM"), (3, "VSS")])

    def test_order_follows_numbers(self):
        self.assertEqual(indexed("3: C, 1: A, 2: B"), [(1, "A"), (2, "B"), (3, "C")])

    def test_several_on_one_line(self):
        self.assertEqual(names("(1) DQ0 (2) DQ1"), ["DQ0", "DQ1"])
        self.assertEqual(names("Port[1] = A Port[2] = B"), ["A", "B"])
        self.assertEqual(names("1번 A 2번 B"), ["A", "B"])

    def test_name_words_joined(self):
        self.assertEqual(names("1: DQ0 SoC (controller side)"), ["DQ0_SoC"])

    def test_pasted_touchstone_header(self):
        text = ("! Created with some solver\n! Port[1] = A_BGA\n"
                "! Port[2] = A_DIE\n# GHZ S RI R 50\n[Number of Ports] 2\n"
                "1.0 0.1 0.2 0.3 0.4 0.5 0.6 0.7 0.8\n")
        ports, notes = spc.parse_ports(text)
        self.assertEqual(ports, [(1, "A_BGA"), (2, "A_DIE")])
        self.assertTrue(any("ignored" in n for n in notes))

    def test_pasted_node_table(self):
        text = "*node\t1\t\t\tCA0_A_BGA1_G4_T1\n*node 2      CA0_A_DIE1_46_T1\n"
        self.assertEqual(names(text), ["CA0_A_BGA1_G4_T1", "CA0_A_DIE1_46_T1"])

    def test_gap_is_reported(self):
        ports, notes = spc.parse_ports("1: A, 4: D")
        self.assertEqual(ports, [(1, "A"), (4, "D")])
        self.assertIn("no name for port 2-3", notes)

    def test_same_number_twice(self):
        with self.assertRaises(spc.PortTextError):
            spc.parse_ports("1: A, 2: B, 1: C")
        self.assertEqual(names("1: A, 1: A"), ["A"])

    def test_decimal_is_not_a_number_marker(self):
        self.assertEqual(names("1.8V VDDQ"), ["VDDQ"])


class FormatTest(unittest.TestCase):

    def test_touchstone(self):
        self.assertEqual(spc.convert("A, B"), "! Port[1] = A\n! Port[2] = B")

    def test_node(self):
        self.assertEqual(spc.convert("A, B", "node"), "*node 1 A\n*node 2 B")

    def test_align(self):
        out = spc.convert("A0~A9, B").splitlines()
        self.assertEqual(out[0], "! Port[1]  = A0")
        self.assertEqual(out[10], "! Port[11] = B")
        self.assertEqual(spc.convert("A0~A9, B", align=False).splitlines()[0],
                         "! Port[1] = A0")

    def test_duplicate_name_noted(self):
        _, notes = spc.parse_ports("A, B, A")
        self.assertTrue(any("port 1 and port 3" in n for n in notes))

    def test_readers_get_the_names_back(self):
        text = "DQ[0:11]_SoC, VDDQ"
        want = names(text)
        for style, reader in (("touchstone", TOUCHSTONE_READER),
                              ("node", NODE_READER)):
            for align in (True, False):
                got = {}
                for line in spc.convert(text, style, align).splitlines():
                    m = reader.match(line)
                    self.assertIsNotNone(m, line)
                    got[int(m.group(1))] = m.group(2)
                self.assertEqual([got[i] for i in sorted(got)], want)


class CommandLineTest(unittest.TestCase):

    def run_main(self, argv, stdin=None):
        out, err = io.StringIO(), io.StringIO()
        old = sys.stdin
        sys.stdin = io.StringIO(stdin or "")
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = spc.main(argv)
        finally:
            sys.stdin = old
        return code, out.getvalue(), err.getvalue()

    def test_args(self):
        code, out, _ = self.run_main(["DQ0,", "DQ1"])
        self.assertEqual(code, 0)
        self.assertEqual(out, "! Port[1] = DQ0\n! Port[2] = DQ1\n")

    def test_stdin_and_style(self):
        code, out, _ = self.run_main(["-s", "node"], stdin="1: A\n2: B\n")
        self.assertEqual((code, out), (0, "*node 1 A\n*node 2 B\n"))

    def test_nports_mismatch(self):
        code, out, err = self.run_main(["-n", "3", "A B"])
        self.assertEqual(code, 1)
        self.assertIn("expected 3 ports, got 2", err)
        self.assertTrue(out)

    def test_nothing_found(self):
        code, _, err = self.run_main(["그리고"])
        self.assertEqual(code, 2)
        self.assertIn("no port names", err)

    def test_files(self):
        tmp = tempfile.mkdtemp()
        src = os.path.join(tmp, "ports.txt")
        dst = os.path.join(tmp, "ports.inc")
        with io.open(src, "w", encoding="cp949") as fh:
            fh.write(u"포트는 DQ0, DQ1 입니다\n")
        code, out, _ = self.run_main(["-f", src, "-o", dst, "-q"])
        self.assertEqual((code, out), (0, ""))
        with io.open(dst, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "! Port[1] = DQ0\n! Port[2] = DQ1\n")


if __name__ == "__main__":
    unittest.main()
