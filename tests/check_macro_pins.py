#!/usr/bin/env python3
"""Check generated GDS/LEF pins: python3 tests/check_macro_pins.py macro.gds macro.lef."""
import re
import sys
from pathlib import Path

import klayout.db as kdb

gds, lef = map(Path, sys.argv[1:])
layout = kdb.Layout()
layout.read(str(gds))
top = layout.cell(gds.stem)
assert top is not None, f"missing top cell {gds.stem}"
assert len(layout.top_cells()) == 1, ("unreferenced cells", [c.name for c in layout.top_cells()])

# OpenROAD keeps a half-pitch offset between the SRAM and controller fins.
# Check the whole wrapper, including any devices added to its boundary.
boundary = layout.find_layer(100, 0)
assert boundary is not None, "missing ASAP7 boundary layer"
instances = list(top.each_inst())
arrays = sorted((i.bbox(boundary) for i in instances if i.cell.name.startswith("stacked_colgrp_")),
                key=lambda box: box.bottom)
wrappers = [i.bbox(boundary) for i in instances if i.cell.name == "ctrl_decode_with_filler"]
assert len(arrays) == 2 and len(wrappers) == 1, "missing SRAM halves or controller"
gap = round(0.0675 / layout.dbu)
assert abs(gap * layout.dbu - 0.0675) < 1e-9, "1x SRAM gap is off the GDS grid"
gaps = (wrappers[0].bottom - arrays[0].top, arrays[1].bottom - wrappers[0].top)
assert gaps == (gap, gap), ("controller to array gaps in DBU", gaps)

# Each mirrored outer cap must span the entire macro. A fixed-width
# example block can produce an internal gap even with the right outline.
caps = [i for i in instances if i.cell.name.startswith("FILLER_")]
assert len(caps) == 2, "missing top or bottom cap"
for cap in caps:
    boxes = sorted((i.bbox(boundary) for i in cap.cell.each_inst()), key=lambda b: b.left)
    assert boxes and boxes[0].left == 0, cap.cell.name
    assert boxes[-1].right == top.bbox(boundary).width(), (cap.cell.name, "wrong span")
    for first, second in zip(boxes, boxes[1:]):
        assert first.right == second.left, (cap.cell.name, "gap or overlap", first, second)

lef_text = lef.read_text()
assert re.search(rf'^MACRO\s+{re.escape(top.name)}\s*$', lef_text, re.M)
lef_pins = set(re.findall(r'^\s*PIN\s+(\S+)', lef_text, re.M))
gds_pins = set()
locations = set()
missing_geometry = []
for index in layout.layer_indexes():
    info = layout.get_info(index)
    if info.datatype != 251 or info.layer not in (19, 20, 30, 40, 50, 60, 70, 80, 90):
        continue
    metal = kdb.Region(top.begin_shapes_rec(index))
    drawing = layout.find_layer(info.layer, 0)
    if drawing is not None:
        metal += kdb.Region(top.begin_shapes_rec(drawing))
    for shape in top.shapes(index).each():
        if not shape.is_text():
            continue
        text = shape.text
        gds_pins.add(text.string)
        point = text.trans.disp
        location = (text.string, info.layer, point.x, point.y)
        if location in locations:
            sys.exit(f"duplicate pin label at {location}")
        locations.add(location)
        # Include one DBU around labels on polygon edges.
        probe = kdb.Box(point.x-1, point.y-1, point.x+1, point.y+1)
        if metal.interacting(kdb.Region(probe)).is_empty():
            missing_geometry.append((text.string, info.layer))
assert gds_pins == lef_pins, ("GDS/LEF pin mismatch", gds_pins ^ lef_pins)
assert gds_pins, "no macro pins"
assert not missing_geometry, ("pins without matching metal", missing_geometry)
print(f"PASS: {top.name} {len(gds_pins)} GDS/LEF pins on matching metal layers")
