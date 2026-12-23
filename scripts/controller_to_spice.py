#!/usr/bin/env python3
"""Write the flat OpenROAD ctrl_decode netlist in ASAP7 CDL pin order.

Yosys resolves escaped identifiers, slices, concatenations and assigns. No
synthesis or optimization passes are run. Each electrical cell gets one X
line. The output records counts for unconnected, layout-only masters.
The enclosing SRAM includes the resulting subcircuit. This is a schematic
conversion, not a layout extraction or a connectivity signoff.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


# The bundled RVT CDL has VDD/VSS and ties the transistor bodies internally.
# In variants with separate wells, PMOS bodies are high and NMOS bodies low.
SUPPLY = {"VDD": "VDD", "VSS": "VSS", "VPB": "VDD", "VNB": "VSS",
          "VNW": "VDD", "VPW": "VSS"}
# Yosys JSON loses the distinction between [0:0] and scalar ports. These
# controller outputs are indexed by bank even in a single-bank datapath.
BANK_PORTS = {"blprechtn", "blprechbn", "sae", "saprechn", "wrena",
              "wrenan", "oeb_out", "oe_out"}
# These four LEF masters have no devices in the bundled CDL. OpenROAD
# write_verilog can emit empty instances for every filler in the DEF.
PHYSICAL_ONLY = {"FILLER_ASAP7_75t_R", "FILLERxp5_ASAP7_75t_R",
                 "TAPCELL_ASAP7_75t_R", "TAPCELL_WITH_FILLER_ASAP7_75t_R"}


def read_cdl(path):
    """Return the ordered physical pins of each .SUBCKT in the cell library."""
    statements = []
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("*"):
            continue
        if line.startswith("+"):
            if not statements:
                raise ValueError("orphan CDL continuation")
            statements[-1] += " " + line[1:]
        else:
            statements.append(line)

    library = {}
    names = set()
    current = None
    for line in statements:
        keyword, *fields = line.split()
        if keyword.lower() == ".subckt":
            if current or len(fields) < 2:
                raise ValueError(f"invalid CDL declaration: {line}")
            current, *pins = fields
            if current.upper() in names or len(set(p.upper() for p in pins)) != len(pins):
                raise ValueError(f"duplicate CDL definition or pin: {line}")
            if not all(re.fullmatch(r"[A-Za-z_][a-zA-Z0-9_]*", f) for f in fields):
                raise ValueError(f"unsupported CDL declaration: {line}")
            names.add(current.upper())
            library[current] = pins
        elif keyword.lower() == ".ends":
            if not current or (fields and fields[0].upper() != current.upper()):
                raise ValueError(f"mismatched CDL .ENDS: {line}")
            current = None
    if current or not library:
        raise ValueError(f"incomplete or empty CDL: {path}")
    return library


def read_controller(verilog):
    # Keep filenames out of Yosys command syntax, even in builds under paths
    # containing whitespace. The OpenROAD output is a single standalone file.
    with tempfile.TemporaryDirectory() as work:
        shutil.copyfile(verilog, Path(work, "controller.v"))
        subprocess.run(["yosys", "-q", "-p",
                        "read_verilog -sv -noautowire controller.v; write_json netlist.json"],
                       cwd=work, check=True)
        modules = json.loads(Path(work, "netlist.json").read_text())["modules"]
    if set(modules) != {"ctrl_decode"}:
        raise ValueError("expected a flat ctrl_decode module")
    controller = modules["ctrl_decode"]
    if not controller["cells"] or not controller["ports"] or controller.get("memories"):
        raise ValueError("empty or unmapped ctrl_decode")
    return controller


def port_bits(module):
    for name, port in module["ports"].items():
        bits = port["bits"]
        offset = port.get("offset", 0)
        indexed = len(bits) > 1 or offset or name in BANK_PORTS
        for i, bit in enumerate(bits):
            # JSON lists wires from the least significant bit upwards.
            index = offset + (len(bits) - 1 - i if port.get("upto") else i)
            pin = f"{name}[{index}]" if indexed else name
            if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_]*(\[\d+\])?", pin):
                raise ValueError(f"unsafe SPICE port {pin!r}")
            yield pin, bit, port["direction"]


def render(module, library):
    # A JSON bit number uniquely identifies a wire, including all internal
    # aliases. Literal 0/1 refer to rails, *not* SPICE global ground.
    nodes = {"0": "VSS", "1": "VDD"}
    ports = []
    used = {"VDD", "VSS"}
    rails = set()
    outputs = {}
    aliases = []
    for pin, bit, direction in port_bits(module):
        key = pin.upper()
        if key in {"VDD", "VSS"}:
            if key in rails or (bit in nodes and nodes[bit] != key):
                raise ValueError(f"invalid supply port {pin}")
            rails.add(key)
            nodes[bit] = key
            continue
        if key in used or bit in ("x", "z"):
            raise ValueError(f"duplicate or undefined controller port {pin}")
        ports.append(pin)
        used.add(key)
        if direction == "output":
            outputs[pin] = bit
        elif direction == "input" and bit not in nodes:
            nodes[bit] = pin
        else:
            raise ValueError(f"unsupported or shorted input {pin}")

    for pin, bit in outputs.items():
        if bit in nodes:
            # An output assigned from a primary input, another output or a
            # literal still needs its own formal pin. A 0 V probe is an ideal
            # short, preserving the wire without inventing a buffer cell.
            aliases.append(f"Vlink{len(aliases)} {pin} {nodes[bit]} 0")
        else:
            nodes[bit] = pin
    ports += ["VDD", "VSS"]
    lines = [".SUBCKT ctrl_decode " + " ".join(ports[:8])]
    for start in range(8, len(ports), 8):
        lines.append("+ " + " ".join(ports[start:start + 8]))
    lines += aliases

    connected = set()
    skipped = Counter()
    for number, (instance, cell) in enumerate(module["cells"].items()):
        master = cell["type"]
        if (master in PHYSICAL_ONLY and master not in library
                and not cell["connections"] and not cell.get("parameters")):
            skipped[master] += 1
            continue
        if master not in library or cell.get("parameters"):
            raise ValueError(f"{instance}: unknown or parameterized cell {master}")
        pins = library[master]
        connections = cell["connections"]
        extra = set(connections) - set(pins)
        if extra:
            raise ValueError(f"{instance}: unknown pins on {master}: {sorted(extra)}")
        ordered = []
        for pin in pins:
            supply = SUPPLY.get(pin.upper())
            if pin not in connections and supply:
                ordered.append(supply)
                continue
            bits = connections.get(pin, [])
            # OpenROAD CTS balances branches with dummy clock loads. It
            # deliberately omits Y from clkloadN, retaining the input cap.
            # Keep each real buffer and give its output a private open net.
            if (pin == "Y" and not bits and re.fullmatch(r"clkload\d+", instance)
                    and re.fullmatch(r"(INV|BUF)x\w+_ASAP7_75t_R", master)):
                floating = f"cts_open_{number}"
                if floating.upper() in used:
                    raise ValueError(f"controller port collides with {floating}")
                ordered.append(floating)
                continue
            if len(bits) != 1 or bits[0] in ("x", "z"):
                raise ValueError(f"{instance}: missing or invalid {master}.{pin}")
            bit = bits[0]
            if supply and nodes.get(bit) != supply:
                raise ValueError(f"{instance}: {pin} must be connected to {supply}")
            if bit not in nodes:
                node = f"net_{bit}"
                while node.upper() in used:
                    node = "_" + node
                nodes[bit] = node
            connected.add(bit)
            ordered.append(nodes[bit])
        # Numeric instance IDs also keep escaped names and identifiers that
        # differ only in case distinct in case-insensitive SPICE readers.
        lines.append(f"* X{number} {instance}")
        lines.append(" ".join([f"X{number}", *ordered, master]))

    if sum(skipped.values()) == len(module["cells"]):
        raise ValueError("no electrical cells in controller")
    for master, count in sorted(skipped.items()):
        lines.append(f"* Layout only, no electrical pins: {count} {master}")
    for pin, bit in outputs.items():
        if bit not in connected and nodes[bit] == pin:
            raise ValueError(f"unconnected output {pin}")
    lines.append(".ENDS ctrl_decode")
    return "\n".join(lines) + "\n", skipped


def convert(verilog, cdl, output):
    if output.resolve() in {verilog.resolve(), cdl.resolve()}:
        raise ValueError("output must differ from input paths")
    if any(c in str(cdl.resolve()) for c in '"\r\n'):
        raise ValueError("CDL path cannot be represented as a SPICE include")
    controller = read_controller(verilog)
    text, skipped = render(controller, read_cdl(cdl))
    # SpiceIntegrator copies the library once when flattening and skips this
    # nested .INCLUDE. The hierarchical netlist also works on its own.
    header = f'* OpenFinRAM ASAP7 controller\n.INCLUDE "{cdl.resolve()}"\n'
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        result = Path(work, "controller.sp")
        result.write_text(header + text)
        result.replace(output)
    for master, count in sorted(skipped.items()):
        print(f"Layout only, no electrical pins: {count} {master}")
    count = len(controller["cells"]) - sum(skipped.values())
    print(f"Converted {count} ctrl_decode instances to {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--verilog", type=Path, required=True)
    parser.add_argument("--cdl", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        convert(args.verilog, args.cdl, args.output)
    except (OSError, subprocess.CalledProcessError, ValueError) as error:
        parser.exit(1, f"Controller SPICE conversion failed: {error}\n")


if __name__ == "__main__":
    main()
