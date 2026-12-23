#!/usr/bin/env python3
"""Measure an OpenFinRAM single-port read column at one ASAP7 RVT corner."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile

import characterize_read as read

# Match the ORFS ASAP7 RVT NLDM standard-cell operating conditions.
CORNERS = {"TT": (0.70, 25), "SS": (0.63, 100), "FF": (0.77, 0)}


def bitline_depth(macro: str) -> int:
    """Each colgrp has two separately selected WLT/WLB arrays per bank."""
    match = re.fullmatch(r"sram_x([1-9]\d*)x([1-9]\d*)x([1-9]\d*)", macro)
    if not match:
        raise ValueError("expected sram_x<2*num_wls>x<num_data_bits>x<num_banks>")
    rows, bits, banks = map(int, match.groups())
    if rows % 4 or bits % 2 or banks & (banks - 1):
        raise ValueError("expected even wordline and data counts and power-of-two banks")
    return rows // 2


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--macro", required=True, help="e.g. sram_x128x32x1")
    parser.add_argument("--corner", choices=CORNERS, default="TT")
    parser.add_argument("--output", type=Path, required=True,
                        help="new JSON for OpenFinRAM --liberty-from")
    parser.add_argument("--workdir", type=Path, help="keep decks in this new directory")
    parser.add_argument("--sim-exe", default=read.XYCE_DEFAULT,
                        help="Xyce binary (default $XYCE or Xyce on PATH)")
    parser.add_argument("--parasitics-json", type=Path,
                        help="override estimated 0.06 fF/cell bitline load")
    args = parser.parse_args()
    depth = bitline_depth(args.macro)
    if args.output.exists():
        parser.error(f"refusing to overwrite {args.output}")
    card = (Path(__file__).resolve().parents[1] / "tech" / "models" / "hspice" /
            f"7nm_{args.corner}.pm")
    read.VDD, temp = CORNERS[args.corner]
    if args.parasitics_json:
        read.CBL_PER_CELL_F = read.load_parasitics_json(str(args.parasitics_json))

    with tempfile.TemporaryDirectory(prefix="ofr-xyce-") as tmp:
        work = args.workdir or Path(tmp)
        if args.workdir:
            work.mkdir(parents=True)
        include, desc = read.prep_models(card, "xyce", work)
        doc = read.sweep_document(depth, include, desc, args.sim_exe, work, temp)

    doc["macro"] = args.macro
    doc["corner"] = args.corner
    doc["model_sha256"] = hashlib.sha256(card.read_bytes()).hexdigest()
    doc["comment"] = f"{args.macro} {args.corner}. " + doc["comment"]
    doc["column"]["load_source"] = (
        args.parasitics_json.name if args.parasitics_json else "estimated")
    payload = json.dumps(doc, indent=2, allow_nan=False) + "\n"
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x") as output:
        output.write(payload)
    print(f"{args.output}: {doc['comment']}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError) as exc:
        print(f"Characterization failed: {exc}", file=sys.stderr)
        sys.exit(1)
