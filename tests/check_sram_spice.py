#!/usr/bin/env python3
"""Audit OpenFinRAM single-port SPICE after flattening the library includes.

Usage: python3 tests/check_sram_spice.py tmp/sram_flat_20*.sp
Checks connectivity in the schematic. No layout or device models are read.
"""
import argparse
from collections import Counter
from functools import lru_cache
from pathlib import Path
import re

LEF = Path(__file__).resolve().parents[1] / "tech/lef/asap7sc7p5t_28_R.lef"
CONTROLS = "wrena wrenan saprechn sae oeb_out oe_out blprechtn blprechbn".split()
SELECTS = "yseltn yselt yselbn yselb".split()


def check(ok, message):
    if not ok:
        raise ValueError(message)


def parse(deck):
    statements = []
    for line in deck.lower().splitlines():
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("+"):
            statements[-1].extend(line[1:].split())
        else:
            statements.append(line.split())

    definitions = {}
    active = None
    for key, *args in statements:
        if key == ".subckt":
            name, *pins = args
            check(not active and name not in definitions, f"duplicate or nested {name}")
            check(len(set(pins)) == len(pins), f"{name}: duplicate formal pin")
            active = name
            definitions[name] = pins, {}
        elif key == ".ends":
            check(active and (not args or args == [active]), f"mismatched .ends {args}")
            active = None
        else:
            check(active and key[0] in "xmv", f"unexpected SPICE entry {key}")
            check(key not in definitions[active][1], f"{active}: duplicate {key}")
            definitions[active][1][key] = args
    check(not active, f"unterminated subcircuit {active}")
    return definitions


def cell_outputs(lef):
    outputs = set()
    master = pin = None
    for line in lef.lower().splitlines():
        tokens = line.split()
        if tokens[:1] == ["macro"]:
            master = tokens[1]
        elif tokens[:1] == ["pin"]:
            pin = tokens[1]
        elif tokens[:2] == ["direction", "output"]:
            outputs.add((master, pin))
    return outputs


def bus(name, count, start=0):
    return [f"{name}[{i}]" for i in range(start, start + count)]


def audit(deck, lef):
    defs = parse(deck)
    outputs = cell_outputs(lef)
    tops = [n for n in defs if re.fullmatch(r"sram_x\d+x\d+x\d+", n)]
    check(len(tops) == 1, f"expected one SRAM top, got {tops}")
    top = tops[0]
    rows, width, banks = map(int, top.split("x")[1:])
    words = rows * 4 * banks
    inputs = ["clk", *bus("sdel", 4), "ce_n", "we_n", "oe_n", *bus("a", (words - 1).bit_length())]
    top_ports = ["vdd", "vss", *inputs, *bus("d", width), *bus("q", width)]
    check(defs[top][0] == top_ports, f"{top}: unexpected top pin order")
    signals = bus("wlt", rows * banks // 2) + bus("wlb", rows * banks // 2)
    for name in CONTROLS:
        signals.extend(bus(name, banks))
    for name in SELECTS:
        signals.extend(bus(name, 4 * banks))
    ctrl_pins, ctrl_cells = defs["ctrl_decode"]
    check(set(ctrl_pins) == set(inputs + signals + ["vdd", "vss"]), "controller interface mismatch")
    check(defs[top][1]["xctrl"] == ctrl_pins + ["ctrl_decode"], "controller pin order mismatch")

    stack = f"stacked_colgrp_x{rows}x{width // 2}x{banks}"
    stack_ports, columns = defs[stack]
    for side, offset in [("top", 0), ("bottom", width // 2)]:
        mapping = dict(zip(bus("d", width // 2), bus("d", width // 2, offset)))
        mapping.update(zip(bus("q", width // 2), bus("q", width // 2, offset)))
        expected = [mapping.get(p, p) for p in stack_ports] + [stack]
        check(defs[top][1][f"xdata_{side}"] == expected, f"{side}: data or control pin order mismatch")
    column_ports = bus("wlt", rows // 2) + bus("wlb", rows // 2)
    for name in SELECTS:
        column_ports.extend(bus(name, 4))
    column_ports.extend(["d", "q", *CONTROLS, "vdd", "vss"])
    formal, instances = defs["colgrp_sram_6t122"]
    check(formal == column_ports, "column group pin order mismatch")
    for index, side in enumerate(["t", "b"]):
        expected = bus("wl" + side, rows // 2) + bus("bl" + side + "n", 4) + bus("bl" + side, 4)
        expected += ["vdd", "vss", "array_sram_6t122"]
        check(instances[f"x{index}"] == expected, f"array {side}: word or bit line pin order mismatch")
    check(instances["x2"][:-1] == defs["iocolgrp_sram_6t122_v2"][0], "column I/O pin order mismatch")
    row_ports = bus("wl", rows // 2)
    check(defs["array_sram_6t122"][0] == row_ports + bus("bln", 4) + bus("bl", 4) + ["vdd", "vss"],
          "array pin order mismatch")
    for lane in range(4):
        actual = defs["array_sram_6t122"][1][f"x{lane + 4}"]
        expected = row_ports + [f"bln[{lane}]", f"bl[{lane}]", "vdd", "vss", "sram_cell_row"]
        check(actual == expected, f"column mux lane {lane}: bit line pin order mismatch")
    row_pins, cells = defs["sram_cell_row"]
    check(row_pins == row_ports + ["bln", "bl", "vdd", "vss"], "row pin order mismatch")
    for row in range(rows // 2):
        expected = [f"wl[{row}]", "bln", "bl", "vdd", "vss", "sram_cell_6t_122"]
        check(cells[f"x{row}"] == expected, f"row {row}: storage cell pin order mismatch")
    for bank in range(banks):
        expected = bus("wlt", rows // 2, bank * rows // 2) + bus("wlb", rows // 2, bank * rows // 2)
        for name in SELECTS:
            expected.extend(bus(name, 4, 4 * bank))
        for bit in range(width // 2):
            tail = [f"d[{bit}]", f"q[{bit}]", *(f"{s}[{bank}]" for s in CONTROLS),
                    "vdd", "vss", "colgrp_sram_6t122"]
            check(columns[f"x{bank}_{bit}"] == expected + tail, f"bank {bank} bit {bit}: incorrect wiring")

    visited = set()
    active = set()
    dangling = set()

    @lru_cache(None)
    def count_bits(name):
        check(name not in active, f"recursive instance of {name}")
        active.add(name)
        visited.add(name)
        ports, devices = defs[name]
        refs = Counter(ports)
        drivers = Counter(inputs + ["vdd", "vss"])
        count = int(name == "sram_cell_6t_122")
        for instance, args in devices.items():
            context = f"{name}/{instance}"
            if instance.startswith("m"):
                d, g, s, body, model = args[:5]
                check((model.startswith("nmos") and body == "vss") or
                      (model.startswith("pmos") and body == "vdd"), f"{context}: wrong body connection")
                refs.update((d, g, s, body))
            elif instance.startswith("v"):
                check(name == "ctrl_decode" and args[2:] == ["0"], f"{context}: unknown voltage source")
                refs.update(args[:2])
                drivers[args[0]] += 1
            else:
                *actual, master = args
                check(master in defs, f"{context}: undefined subcircuit {master}")
                formal = defs[master][0]
                check(len(actual) == len(formal), f"{context}: pin count mismatch for {master}")
                for pin, net in zip(formal, actual):
                    if pin in {"vdd", "vss"}:
                        check(net == pin, f"{context}: {pin} connected to {net}")
                    if name == "ctrl_decode" and (master, pin) in outputs:
                        drivers[net] += 1
                refs.update(actual)
                count += count_bits(master)
        for net, uses in refs.items():
            if name == "ctrl_decode":
                check(drivers[net] == 1, f"{name}/{net}: {drivers[net]} drivers")
            if uses == 1:
                # Intentional unconnected diffusions on dummy transistors,
                # and CTS gate loads with their outputs left open.
                permitted = (name, net) in {("dummy_sram_6t122", "qb"),
                                            ("dummy_topbot_v1", "6"), ("dummy_topbot_v2", "6")}
                permitted |= name == "ctrl_decode" and net.startswith("cts_open_")
                check(permitted, f"{name}/{net}: dangling net")
                dangling.add(f"{name}/{net}")
        active.remove(name)
        return count

    bits = count_bits(top)
    check(bits == words * width, f"{bits} bit cells, expected {words * width}")
    print(f"{top}: {words} x {width}, {bits} 6T cells, {len(visited)} reachable subcircuits, "
          f"{len(ctrl_cells)} controller devices, {len(signals)} shared control signals")
    print("Intentional open terminals:", ", ".join(sorted(dangling)))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("decks", nargs="+", type=Path)
    parser.add_argument("--lef", type=Path, default=LEF)
    args = parser.parse_args()
    for path in args.decks:
        audit(path.read_text(), args.lef.read_text())
