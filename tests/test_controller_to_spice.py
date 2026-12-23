#!/usr/bin/env python3
"""OpenROAD controller conversion tests. Requires Python 3 and Yosys on PATH."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from controller_to_spice import convert, read_cdl  # noqa: E402

CDL = ROOT / "tech/cdl/asap7sc7p5t_28_R.cdl"


class ControllerSpiceTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="controller conversion ")
        self.addCleanup(temp.cleanup)
        self.work = Path(temp.name)
        self.verilog = self.work / "netlist_for_lvs.v"
        self.spice = self.work / "netlist_for_lvs.sp"

    def run_netlist(self, ports, body, library=CDL):
        self.verilog.write_text(f"module ctrl_decode({ports});\n{body}\nendmodule\n")
        log = io.StringIO()
        with redirect_stdout(log):
            convert(self.verilog, library, self.spice)
        self.log = log.getvalue()
        self.result = self.spice.read_text()
        self.instances = [line.split()[1:] for line in self.result.splitlines()
                          if line.startswith("X")]

    def test_actual_asap7_cdl(self):
        self.run_netlist("input clk, input [1:0] A, output [0:0] sae", r"""
            wire d;
            wire renamed;
            assign renamed = d;
            AND2x2_ASAP7_75t_R \decode[1].gate (.Y(d), .B(A[0]), .A(A[1]));
            DFFHQNx1_ASAP7_75t_R ff (.QN(sae[0]), .D(renamed), .CLK(clk));
        """)
        self.assertIn(".SUBCKT ctrl_decode clk A[0] A[1] sae[0] VDD VSS", self.result)
        self.assertIn(f'.INCLUDE "{CDL.resolve()}"', self.result)
        self.assertEqual(len(self.instances), 2)
        and_cell, flop = sorted(self.instances, key=lambda c: c[-1])
        self.assertEqual(and_cell, ["A[1]", "A[0]", "VDD", "VSS", flop[1], "AND2x2_ASAP7_75t_R"])
        self.assertEqual(flop, ["clk", and_cell[4], "sae[0]", "VDD", "VSS", "DFFHQNx1_ASAP7_75t_R"])

    def test_supplies_bodies_continuations_and_offsets(self):
        cdl = self.work / "library.cdl"
        cdl.write_text("  .subckt gate VPB A Y\n   + VNB B VDD VSS\n.ENDS gate\n")
        self.run_netlist("input [2:3] A, input VDD, input VSS, output result", """
            gate g(.A(A[2]), .B(A[3]), .Y(result), .VSS(VSS), .VDD(VDD));
        """, cdl)
        self.assertIn(".SUBCKT ctrl_decode A[3] A[2] result VDD VSS", self.result)
        self.assertEqual(self.instances, [["VDD", "A[2]", "result", "VSS", "A[3]", "VDD", "VSS", "gate"]])

    def test_ties_and_alias_ports(self):
        self.run_netlist("input a, output y, z, pass, low", """
            wire h, l;
            TIEHIx1_ASAP7_75t_R hi (.H(h));
            TIELOx1_ASAP7_75t_R lo (.L(l));
            AND2x2_ASAP7_75t_R u0 (.A(h), .B(1'b1), .Y(y));
            OR2x2_ASAP7_75t_R u1 (.A(l), .B(1'b0), .Y(z));
            assign pass = a;
            assign low = 1'b0;
        """)
        self.assertEqual(len(self.instances), 4)
        by_type = {c[-1]: c[:-1] for c in self.instances}
        hi, lo = by_type["TIEHIx1_ASAP7_75t_R"], by_type["TIELOx1_ASAP7_75t_R"]
        self.assertNotEqual(hi[0], lo[0])
        self.assertEqual(by_type["AND2x2_ASAP7_75t_R"], [hi[0], "VDD", "VDD", "VSS", "y"])
        self.assertEqual(by_type["OR2x2_ASAP7_75t_R"], [lo[0], "VSS", "VDD", "VSS", "z"])
        self.assertIn(" pass a 0\n", self.result)
        self.assertIn(" low VSS 0\n", self.result)

    def test_routed_physical_cells_and_dummy_clock_loads(self):
        self.run_netlist("input clk, output y", """
            FILLER_ASAP7_75t_R filler ();
            TAPCELL_ASAP7_75t_R tap ();
            DECAPx1_ASAP7_75t_R decap ();
            BUFx8_ASAP7_75t_R clkload0 (.A(clk));
            BUFx8_ASAP7_75t_R clkload1 (.A(clk));
            INVx1_ASAP7_75t_R inv (.A(clk), .Y(y));
        """)
        self.assertIn("1 FILLER_ASAP7_75t_R", self.log)
        self.assertIn("1 TAPCELL_ASAP7_75t_R", self.result)
        self.assertEqual(len(self.instances), 4)
        loads = [c for c in self.instances if c[-1] == "BUFx8_ASAP7_75t_R"]
        self.assertEqual(len(loads), 2)
        self.assertNotEqual(loads[0][3], loads[1][3])
        self.assertIn(["VDD", "VSS", "DECAPx1_ASAP7_75t_R"], self.instances)

    def test_reject_invalid_cells_without_publishing_partial_output(self):
        for cell in [
                "UNKNOWN g (.A(a), .Y(y));",
                "INVx1_ASAP7_75t_R g (.Y(y));",
                "INVx1_ASAP7_75t_R g (.A(a));",
                "INVx1_ASAP7_75t_R g (.A(a), .Y(y), .BOGUS(a));",
                "INVx1_ASAP7_75t_R g (.A(a), .Y(y), .VSS(1'b1));",
                "INVx1_ASAP7_75t_R g (.A(1'bx), .Y(y));",
                "INVx1_ASAP7_75t_R g (.A({a,a}), .Y(y));",
                "FILLER_ASAP7_75t_R g (.A(a));",
                "assign y = ~a;"]:
            with self.subTest(cell=cell):
                with self.assertRaises(ValueError):
                    self.run_netlist("input a, output y", cell)
                self.assertFalse(self.spice.exists())

    def test_reject_ambiguous_or_truncated_cdl(self):
        cdl = self.work / "bad.cdl"
        for text in [".SUBCKT X A B", ".subckt X A a\n.ends",
                     ".subckt X A B\n.ends\n.subckt x A B\n.ends"]:
            with self.subTest(text=text):
                cdl.write_text(text)
                with self.assertRaises(ValueError):
                    read_cdl(cdl)


if __name__ == "__main__":
    unittest.main()
