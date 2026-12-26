#!/usr/bin/env python3
"""Reintroduce supply faults in disposable copies of a routed 256 x 16 SRAM."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

import klayout.db as db

from check_array_connections import check


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("gds", type=Path)
    parser.add_argument("spice", type=Path)
    args = parser.parse_args()
    lef = args.gds.with_suffix(".lef")
    check(args.gds, lef)

    def compare(gds):
        return subprocess.run([sys.executable, Path(__file__).with_name("check_lvs.py"),
                               gds, args.spice], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True)

    good = compare(args.gds)
    if good.returncode:
        sys.exit(good.stdout)

    def read():
        layout = db.Layout()
        layout.read(str(args.gds))
        return layout

    def reject(layout, reason):
        layout.write(str(copy))
        try:
            check(copy, lef)
        except ValueError as error:
            if reason not in str(error):
                raise
            print(f"Rejected {error}")
        else:
            sys.exit(f"missed {reason}")

    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "fault.gds"

        # Restore the three active areas that touched the neighboring well tap.
        layout = read()
        corner = layout.cell("dummy_corner_lr")
        for shape in corner.shapes(layout.layer(11, 0)).each():
            box = shape.bbox()
            if round(box.bottom * layout.dbu * 1000) in (27, 108, 216):
                shape.box = db.Box(box.left, box.bottom, round(0.143 / layout.dbu), box.top)
        layout.write(str(copy))
        bad = compare(copy)
        if not bad.returncode or "shorted pins" not in bad.stdout or not all(
                name in bad.stdout for name in ("VDD", "VSS")):
            sys.exit(f"expected a supply short, got {bad.stdout}")
        print("Rejected VDD to VSS short")

        # Disconnect both end rails from metal while keeping the taps.
        layout = read()
        corner = layout.cell("dummy_corner_v2_lr")
        strap, = [s for s in corner.shapes(layout.layer(19, 0)).each()
                  if s.bbox() == db.DBox(0.045, 0, 0.063, 0.139).to_itype(layout.dbu)]
        strap.box = db.DBox(0.045, 0.084, 0.063, 0.139).to_itype(layout.dbu)
        reject(layout, "open vss at array edge")

        # Remove the bottom ground stacks, including those in filler-only rows.
        layout = read()
        controller = layout.cell("ctrl_decode")
        for inst in list(controller.each_inst()):
            if inst.cell.name.startswith("VIA_") and inst.trans.disp.y == 0:
                inst.delete()
        reject(layout, "open vss")

        # Leave the via and its built-in metal, remove just the M4 extension.
        layout = read()
        controller = layout.cell("ctrl_decode")
        for shape in list(controller.shapes(layout.layer(40, 0)).each()):
            box = shape.bbox()
            if box.center().y == 0 and box.width() == round(0.142 / layout.dbu):
                shape.delete()
        reject(layout, "M4 lacks 11 nm enclosure")


if __name__ == "__main__":
    main()
