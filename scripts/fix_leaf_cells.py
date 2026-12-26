#!/usr/bin/env python3
"""Correct design rule errors in the SRAM leaf cells.

Reads the leaf cell library (tech/gds/srambank_32b_boundary_2.gds) and writes
it with the corrections below. Every correction names the exact shapes it
expects, so it stops if the library is not the one it was written for, or was
corrected before. The rules are those of the ASAP7 KLayout deck.

    python3 scripts/fix_leaf_cells.py original.gds corrected.gds
"""
import sys

import klayout.db as kdb

GATE_CONTACT, SOURCE_DRAIN, V0, M1, M2, V1, V2 = 16, 17, 18, 19, 20, 21, 25
ACTIVE, SDT = 11, 88


def edit(layout, cell_name, layer, old, new, count=1):
    """Replace every box `old` (micrometers) in a cell; `new` None deletes it."""
    cell = layout.cell(cell_name)
    if cell is None:
        raise ValueError(f"no cell {cell_name}")
    shapes = cell.shapes(layout.layer(layer, 0))
    wanted = kdb.DBox(*old).to_itype(layout.dbu)
    found = [s for s in shapes.each()
             if (s.is_box() or s.is_polygon() or s.is_path())
             and s.polygon.is_box() and s.bbox() == wanted]
    if len(found) != count:
        raise ValueError(f"{cell_name}: expected {count} of {old} on layer {layer}, found {len(found)}")
    for shape in found:
        shapes.erase(shape)
    if new is not None:
        shapes.insert(kdb.DBox(*new).to_itype(layout.dbu))


def fix(layout):
    # V0.LIG.A.1, V0.LISD.EN.3: two contacts half on the gate contacts. Both sit
    # on one M1 strap, so the source/drain metal becomes one piece as well, and
    # one contact below the gate contacts replaces them.
    for cell in ("dummy_vertical_6t122_lr", "dummy_corner_lr"):
        edit(layout, cell, V0, (0.072, 0.113, 0.090, 0.131), (0.072, 0.084, 0.090, 0.102))
        edit(layout, cell, V0, (0.072, 0.166, 0.090, 0.184), None)
        edit(layout, cell, M1, (0.072, 0.108, 0.090, 0.189), (0.072, 0.079, 0.090, 0.189))
        edit(layout, cell, SOURCE_DRAIN, (0.069, 0.081, 0.093, 0.1315), (0.069, 0.081, 0.093, 0.189))
        edit(layout, cell, SOURCE_DRAIN, (0.069, 0.1655, 0.093, 0.189), None)

    # A short from VDD to VSS, not a design rule error. The transistor beside the
    # tap cell reached 8 nm into it, under the n+ implant of the well tap, so its
    # drain on VSS made a contact to the well on VDD. The active area now ends
    # one gate earlier, as in the dummy cell beside the tap cells of the array.
    for y0, y1, x0 in ((0.108, 0.135, 0.073), (0.027, 0.081, 0.019), (0.216, 0.243, 0.019)):
        edit(layout, "dummy_corner_lr", ACTIVE, (x0, y0, 0.143, y1), (x0, y0, 0.089, y1))
    for y0, y1 in ((0.108, 0.135), (0.027, 0.0725), (0.216, 0.243)):
        edit(layout, "dummy_corner_lr", SDT, (0.123, y0, 0.147, y1), None)

    # Extend the corner's M1 ground strap to the outer rail. Without this
    # return, edge diffusion reaches ground only through the substrate.
    edit(layout, "dummy_corner_v2_lr", M1, (0.045, 0.084, 0.063, 0.139), (0.045, 0, 0.063, 0.139))

    # LIG.LISD.S.7: 14.4 nm from the corner of the dummy cell beside it.
    edit(layout, "tapcell_sram_6t122", GATE_CONTACT, (0.017, 0.1605, 0.054, 0.1765), (0.019, 0.1605, 0.054, 0.1765))
    edit(layout, "tapcell_sram_6t122", GATE_CONTACT, (0.054, 0.1605, 0.091, 0.1765), (0.054, 0.1605, 0.089, 0.1765))

    # V1.S.4: 25.5 nm from corner to corner, 27 needed.
    for cell in ("sram_prech_ymux_6t112_v1", "sram_prech_ymux_6t112_v2"):
        edit(layout, cell, V1, (0.063, 0.097, 0.081, 0.115), (0.063, 0.100, 0.081, 0.118))
        edit(layout, cell, V2, (0.042, 0.097, 0.060, 0.115), (0.042, 0.100, 0.060, 0.118))
        edit(layout, cell, M2, (0.037, 0.097, 0.086, 0.115), (0.037, 0.100, 0.086, 0.118))

    # V0.S.1: 26.5 nm from corner to corner, 27 needed.
    for cell in ("TBUF_0", "TBUF_0_2"):
        edit(layout, cell, V0, (0.8295, 0.688, 0.8475, 0.706), (0.828, 0.688, 0.846, 0.706))
        edit(layout, cell, M1, (0.8245, 0.688, 0.8615, 0.706), (0.823, 0.688, 0.8615, 0.706))

    # LIG.S.4-5: three gate contacts above each other, 19 nm apart, 31 needed.
    # The middle one stays, the others move 12 nm away from it. The vias to M2
    # stay as well, so the M1 between contact and via becomes upright. The metal
    # of the drain above them makes room.
    cell = "write_draslatch_02"
    for old_y, new_y, m1_y in ((0.147, 0.135, (0.129, 0.169)), (0.217, 0.229, (0.211, 0.251))):
        edit(layout, cell, GATE_CONTACT, (0.216, old_y, 0.270, old_y + 0.016), (0.216, new_y, 0.270, new_y + 0.016))
        edit(layout, cell, V0, (0.234, old_y - 0.001, 0.252, old_y + 0.017), (0.234, new_y - 0.001, 0.252, new_y + 0.017))
        edit(layout, cell, M1, (0.225, old_y - 0.001, 0.261, old_y + 0.017), (0.234, m1_y[0], 0.252, m1_y[1]))
    edit(layout, cell, SOURCE_DRAIN, (0.145, 0.249, 0.228, 0.273), (0.145, 0.262, 0.228, 0.286))
    edit(layout, cell, SOURCE_DRAIN, (0.204, 0.249, 0.228, 0.378), (0.204, 0.262, 0.228, 0.378))
    edit(layout, cell, GATE_CONTACT, (0.124, 0.253, 0.162, 0.269), (0.124, 0.266, 0.162, 0.282))

    # ACTIVE.W.2, SDT.W.3: the deck allows twelve fins at most, this well tap
    # had thirteen. It now starts where the transistors beside it start.
    edit(layout, "senseamp_sram_6t122", ACTIVE, (-0.062, 0, -0.046, 0.351), (-0.062, 0.027, -0.046, 0.351))
    edit(layout, "senseamp_sram_6t122", SDT, (-0.066, 0, -0.042, 0.351), (-0.066, 0.027, -0.042, 0.351))


def main():
    source, target = sys.argv[1:]
    layout = kdb.Layout()
    layout.read(source)
    fix(layout)
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    layout.write(target, options)


if __name__ == "__main__":
    main()
