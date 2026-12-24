#!/usr/bin/env python3
"""Measure an OpenFinRAM single-port read column at one ASAP7 RVT corner."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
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


CONTROLLER_KEYS = ("sense_ps", "min_period_ns", "setup_ns", "hold_ns",
                   "data_setup_ns", "data_hold_ns")


def load_controller(path: Path, macro: str, corner: str) -> dict:
    """Timing of the macro's own controller, measured on the finished macro."""
    ctrl = json.loads(path.read_text())
    if ctrl.get("macro") != macro or ctrl.get("corner") != corner:
        raise ValueError(f"{path} is for {ctrl.get('macro')} {ctrl.get('corner')}")
    for key in CONTROLLER_KEYS:
        value = ctrl.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{path}: {key} must be a number")
    if ctrl["sense_ps"] <= 0 or ctrl["min_period_ns"] <= 0:
        raise ValueError(f"{path}: sense_ps and min_period_ns must be positive")
    if not isinstance(ctrl.get("source"), str) or not ctrl["source"].strip():
        raise ValueError(f"{path}: source must say how the numbers were measured")
    return ctrl


def flat_constraints(setup: float, hold: float) -> dict:
    """One number for every slew: the controller is measured at one input slew."""
    tables = {f"{kind}_{edge}": [[value] * 2] * 2
              for kind, value in (("setup", setup), ("hold", hold))
              for edge in ("rise", "fall")}
    return {"index_1": [0.009, 0.227], "index_2": [0.009, 0.227], **tables}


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
    parser.add_argument("--controller", type=Path,
                        help="JSON with the finished macro's sense time, setup, hold and "
                             "shortest cycle (see docs/xyce_read_timing.md)")
    args = parser.parse_args()
    depth = bitline_depth(args.macro)
    if args.output.exists():
        parser.error(f"refusing to overwrite {args.output}")
    controller = load_controller(args.controller, args.macro, args.corner) if args.controller else None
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
        doc = read.sweep_document(depth, include, desc, args.sim_exe, work, temp,
                                  controller["sense_ps"] if controller else None)

    doc["macro"] = args.macro
    doc["corner"] = args.corner
    doc["model_sha256"] = hashlib.sha256(card.read_bytes()).hexdigest()
    if controller:
        doc["comment"] = (
            f"MEASURED XYCE SWEEP of a read column ({depth} cells, {doc['source'].split(', ', 1)[1]}) "
            f"with the sense enable at the controller's {controller['sense_ps']:g} ps. "
            f"Setup, hold and minimum period: {controller['source']} "
            "Pin caps estimated. Power unmodeled.")
        doc["controller"] = controller
        doc["clock_min_period"] = controller["min_period_ns"]
        doc["timing"]["constraints"] = flat_constraints(controller["setup_ns"], controller["hold_ns"])
        doc["timing"]["data_constraints"] = flat_constraints(
            controller["data_setup_ns"], controller["data_hold_ns"])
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
