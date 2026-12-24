# ASAP7 read-column timing with Xyce

Use `scripts/characterize_macro.py` to produce a Liberty input for one
OpenFinRAM single-port macro at one process corner. It uses the Python 3
standard library, Xyce with BSIM-CMG support (tested with open-source
7.10.0), and the bundled `tech/models/hspice/7nm_*.pm` cards.
Set `XYCE` to the executable path if `Xyce` is outside your PATH.

## Reuse a generated LEF

Run from any directory. Set `OFR` to the CMake installation prefix. Set `LEF` to the corresponding
single-port macro LEF. Each invocation creates a new file. Use a fresh output
directory when repeating a run.

```sh
set -e
mkdir -p timing
for corner in TT SS FF; do
    base="timing/sram_x4x4x1.$corner"
    python3 "$OFR/share/OpenFinRAM/scripts/characterize_macro.py" \
        --macro sram_x4x4x1 --corner "$corner" --output "$base.json"
    "$OFR/bin/OpenFinRAM" --single-port --num-wls 2 --num-data-bits 4 --num-banks 1 \
        --liberty-only "$LEF" --liberty-from "$base.json" --output-lib "$base.lib"
done
```

For the initial layout run, the same JSON can go directly to
`--liberty-from`. The compiler rejects a macro name mismatch.
Use `--workdir <new-directory>` on the Python command to retain adapted model
cards, decks and Xyce `.mt0` files for inspection. The original cards stay
unchanged. A simulator failure or incomplete read leaves no new macro JSON.

The macro name encodes `sram_x<2*num_wls>x<num_data_bits>x<num_banks>`.
A read selects one of two arrays. The **bitline depth is num_wls**.
For instance, `sram_x128x32x1` uses 64 cells per bitline.
The model checks the width and bank count against the target name but
does not simulate width-dependent decoding, bank routing or wordline RC.

## Interpretation

The corner voltages and temperatures match the ORFS ASAP7 RVT NLDM files.

| Corner | Supply | Temperature |
| --- | ---: | ---: |
| TT | 0.70 V | 25 °C |
| SS | 0.63 V | 100 °C |
| FF | 0.77 V | 0 °C |

Xyce simulates a representative 6T read column with two addressed cells,
a precharge/mux stage, sense amplifier, output latch and tristate buffer.
The rest of the column is represented by a lumped load of 0.06 fF per
cell. `--parasitics-json` accepts a positive `bl_wire_ff_per_cell` or the
midpoint of `bl_wire_ff_per_cell_low` and `bl_wire_ff_per_cell_high`.
A separate transient measures the time to develop a 100 mV differential.
The model adds an assumed 85 ps guard to trigger sense enable. The actual
decoder, programmable delay chain, routed parasitics, write path and
process variation are outside this model.

The four measured tables are rising and falling read delays and output
transitions on a 3 × 3 grid. Slew uses 10–90% thresholds and delay uses
50% crossings. Without `--controller`, setup, hold, minimum period and pin
capacitances retain the compiler's coarse defaults. Power is unmodeled. Use this data for
early comparison only. It cannot establish the macro's operating frequency
or signoff timing.

JSON and Liberty use ns and pF. Load the ASAP7 standard-cell library
first in OpenSTA for commands expressed in ps and fF. At a 50 ps input
slew and 46.08 fF output load, compare `cell_rise[1][1] * 1000` in the
JSON against a rising path through a macro output. For the default
`sram_x4x4x1` TT run with Xyce 7.10.0, OpenSTA 2.7.0 reported 167.806 ps.
That check verifies units and table selection.

## Timing of the whole macro

`scripts/simulate_macro.py` writes a transistor deck of the finished, routed
controller with two real data bits, one beside the controller and one at the far
end. It writes and reads back to back, and `--check` compares each read with what
was written. It needs the run directory of the macro and that of a 16 x 4 macro,
which supplies the cells:

```bash
python3 scripts/simulate_macro.py --run big --small small --num-wls 32 \
    --num-data-bits 128 --corner SS --period 1.2 --sdel 4 \
    --data-window 0 0.4 --output deck.cir
Xyce deck.cir && python3 scripts/simulate_macro.py --check deck.csv
```

`tech/timing/<macro>_<corner>.json` holds the results. With
`characterize_macro.py --controller <file>`, the read column fires its sense
amplifier when the real controller does, and the Liberty gets the measured setup,
hold and minimum period. D has its own setup and hold. The minimum period is the
shortest cycle that was simulated, not the limit.

The files belong to these macros built with the tools of this version. Measure
again after a change to the controller, its drivers or the placement.

Slow corner, `sdel` = 4, D held 0.35 to 0.40 ns after the edge, 1.2 ns cycle:

| Words x bits | Sense enable | Amplifier sees | Clock to data, 5 / 46 fF |
| --- | ---: | ---: | ---: |
| 128 x 128 | 0.51 ns | 490 mV | 0.60 / 0.63 ns |
| 256 x 128 | 0.55 ns | 500 mV | 0.63 / 0.66 ns |
| 512 x 32 | 0.51 ns | 480 mV | 0.59 / 0.62 ns |
| 1024 x 128 | 0.59 ns | 170 mV | 0.67 / 0.70 ns |

Not covered: device mismatch, supply drop, coupling, extracted parasitics (wire
loads are estimates), and all data bits at once. With `sdel` = 0 the 256 x 128
macro also worked, but its amplifier saw only 100 to 120 mV.
