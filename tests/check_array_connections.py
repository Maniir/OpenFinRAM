#!/usr/bin/env python3
"""Check routed 1-bank OpenFinRAM array connections on ASAP7 M1-M5.

Usage: python3 tests/check_array_connections.py macro.gds macro.lef

This checks metal and via continuity at macro interfaces. It does not
extract devices or replace transistor-level LVS or design-rule checks.
"""

import argparse
from pathlib import Path
import re

import klayout.db as db


def require(ok, message):
    if not ok:
        raise ValueError(message)


def labels(cell, index):
    for shape in cell.shapes(index).each():
        if shape.is_text():
            yield shape.text.string, db.Point(shape.text.x, shape.text.y)


def check(gds, lef):
    layout = db.Layout()
    layout.read(str(gds))
    top = layout.top_cell()
    match = re.fullmatch(r"sram_x(\d+)x(\d+)x1", top.name)
    require(match, f"expected a single-bank SRAM, found {top.name}")
    rows, width = map(int, match.groups())
    wrapper, = (i for i in top.each_inst() if i.cell.name == "ctrl_decode_with_filler")
    decoder, = (i for i in wrapper.cell.each_inst() if i.cell.name == "ctrl_decode")
    arrays = sorted((i for i in top.each_inst() if i.cell.name.startswith("stacked_colgrp_")),
                    key=lambda i: i.bbox().bottom)
    require(len(arrays) == 2, "expected a controller between two arrays")

    # Flatten conductors only. Pin markers (datatype 251) locate probes
    # but never participate in the electrical connectivity calculation.
    network = db.LayoutToNetlist("sram", layout.dbu)
    layers = {}
    for layer in (19, 21, 20, 25, 30, 35, 40, 45, 50):
        region = db.Region(top.begin_shapes_rec(layout.layer(layer, 0))).merged()
        layers[layer] = region
        network.register(region, str(layer))
        network.connect(region)
    for lower, via, upper in [(19, 21, 20), (20, 25, 30), (30, 35, 40), (40, 45, 50)]:
        network.connect(layers[lower], layers[via])
        network.connect(layers[via], layers[upper])
    network.extract_netlist()
    net_names, net_ids = {}, {}

    def probe(layer, point, name, source):
        net = network.probe_net(layers[layer], point)
        require(net, f"{source} {name} at {point} has no drawing metal")
        previous = net_names.setdefault(net.cluster_id, name)
        require(previous == name, f"short between {previous} and {name} at {source} {point}")
        expected = net_ids.setdefault(name, net.cluster_id)
        require(expected == net.cluster_id, f"open {name} at {source} {point}")

    # Check every exported rectangle against the actual metal, including
    # multi-rectangle supply pins. Require each rectangle to reach the
    # same net as its corresponding controller or array pin below.
    ports = set()
    macro = lef.read_text()
    require(re.search(rf"^MACRO\s+{re.escape(top.name)}\s*$", macro, re.M), "LEF macro mismatch")
    for name, body in re.findall(r"^\s*PIN\s+(\S+)(.*?)^\s*END\s+\1\s*$", macro, re.M | re.S):
        ports.add(name)
        count, layer = 0, None
        for number, rect in re.findall(r"LAYER M(\d+)\s*;|RECT\s+([^;]+);", body):
            if number:
                layer = int(number) * 10
                continue
            require(layer in layers, f"unknown metal layer in {name}")
            box = db.Box(*(round(float(v) / layout.dbu) for v in rect.split()))
            require((db.Region(box) - layers[layer]).is_empty(), f"{name} lacks LEF metal at {box}")
            probe(layer, box.center(), name, "LEF")
            count += 1
        require(count, f"{name} has no LEF rectangle")

    def bus(name, bits):
        return {f"{name}[{i}]" for i in range(bits)}

    inputs = {"clk", "ce_n", "we_n", "oe_n"} | bus("A", (4 * rows - 1).bit_length()) | bus("sdel", 4)
    expected = inputs | bus("D", width) | bus("Q", width) | {"vdd", "vss"}
    require(ports == expected, f"LEF pin mismatch: {ports ^ expected}")
    ctrl = wrapper.trans * decoder.trans

    # A rail serving only fillers can float without changing the extracted
    # transistor networks. Probe the actual M1 pins, even on those rows.
    m1 = layout.layer(19, 251)
    supplies = set()
    for inst in decoder.cell.each_inst():
        for label, at in labels(inst.cell, m1):
            name = label.lower()
            if name in ("vdd", "vss"):
                for trans in inst.cell_inst.each_trans():
                    probe(19, ctrl * trans * at, name, inst.cell.name)
                supplies.add(name)
    require(supplies == {"vdd", "vss"}, "missing controller M1 supply labels")

    # Outer dummy devices have D=S and disappear from a reduced SPICE
    # comparison. Probe the M1 rail in each corner on both mirrored caps
    # without allowing either the well or the substrate to close a path.
    caps = [i for i in top.each_inst() if i.cell.name.startswith("FILLER_")]
    require(len(caps) == 2, "missing upper or lower array cap")
    rail = db.Point(round(0.054 / layout.dbu), 0)
    for cap in caps:
        corners = [i for i in cap.cell.each_inst() if i.cell.name == "dummy_corner_v2_lr"]
        require(len(corners) == 2, f"missing corner of {cap.cell.name}")
        for corner in corners:
            probe(19, cap.trans * corner.trans * rail, "vss", "array edge")

    # A flush V4 bar makes electrical contact but can escape the KLayout
    # enclosure check. Check the two opposite ends in the assembled macro,
    # including the M5 extensions supplied by the arrays at the outer rails.
    end = round(0.011 / layout.dbu)
    for via in layers[45].each():
        box = via.bbox()
        if box.width() != round(0.120 / layout.dbu) or box.height() != round(0.024 / layout.dbu):
            continue
        for layer, dx, dy in ((40, end, 0), (50, 0, end)):
            require((db.Region(box.enlarged(dx, dy)) - layers[layer]).is_empty(),
                    f"M{layer // 10} lacks 11 nm enclosure of V4 supply bar at {box}")

    seen = set()
    for name, at in labels(decoder.cell, layout.layer(40, 251)):
        probe(40, ctrl * at, name, "controller")
        seen.add(name)
    require(seen == inputs, f"M4 controller input mismatch: {seen ^ inputs}")

    outputs = bus("wlt", rows // 2) | bus("wlb", rows // 2)
    outputs |= {f"{n}[0]" for n in ("blprechtn", "blprechbn", "sae", "saprechn",
                                    "wrena", "wrenan", "oe_out", "oeb_out")}
    for name in ("yselt", "yseltn", "yselb", "yselbn"):
        outputs |= bus(name, 4)
    seen = set()
    m3 = layout.layer(30, 251)
    # A floating stripe can touch both arrays while its driver is open.
    # Require a physical V2 or V3 connection inside every M3 output pin.
    stripes = db.Region(decoder.cell.shapes(m3))
    vias = db.Region(decoder.cell.begin_shapes_rec(layout.layer(25, 0)))
    vias += db.Region(decoder.cell.begin_shapes_rec(layout.layer(35, 0)))
    require(stripes.count() == len(outputs), "unexpected M3 controller stripe count")
    require(stripes.not_interacting(vias).is_empty(), "controller M3 output without a via")
    for name, at in labels(decoder.cell, m3):
        p = ctrl * at
        probe(30, p, name, "controller")
        # Both ends of the full-height rail must reach the same net,
        # through the near and far array rows of both folded halves.
        inset = round(0.3 / layout.dbu)
        for a in arrays:
            for y in (a.bbox().bottom + inset, a.bbox().top - inset):
                probe(30, db.Point(p.x, y), name, "array")
        seen.add(name)
    require(seen == outputs, f"M3 controller output mismatch: {seen ^ outputs}")

    for index, array in enumerate(arrays):
        group, = (i for i in array.cell.each_inst() if i.cell.name.startswith("stacked_colgrp_"))
        transform = array.trans * group.trans
        seen = set()
        for local, at in labels(group.cell, m3):
            bits = re.fullmatch(r"([DQ])\[(\d+)\]", local)
            if bits:
                name = f"{bits[1]}[{int(bits[2]) + index * width // 2}]"
            else:
                name = local.lower()
                if "[" not in name and name not in ("vdd", "vss"):
                    name += "[0]"
            probe(30, transform * at, name, "array pin")
            seen.add(name)
        expected = (outputs - {"oe_out[0]", "oeb_out[0]"}) | {"vdd", "vss"}
        expected |= {f"{p}[{i + index * width // 2}]" for i in range(width // 2) for p in ("D", "Q")}
        require(seen == expected, f"array {index} pin mismatch: {seen ^ expected}")

    print(f"PASS: {top.name} {len(ports)} LEF pins and {len(outputs)} controller outputs "
          f"on {len(net_ids)} distinct nets across both arrays")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gds", type=Path)
    parser.add_argument("lef", type=Path)
    args = parser.parse_args()
    check(args.gds, args.lef)
