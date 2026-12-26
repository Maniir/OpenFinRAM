# ASAP7 SRAM Compiler

This is an SRAM compiler designed for the ASAP7 PDK, leveraging the GDSII Tool Kit (GDSTK) to create SRAM layouts.

# Usage

```
# Run in the local OpenFinRAM checkout on codex/asap7.
git submodule update --init --recursive
mkdir build
cd build
cp -r ../tech .
cmake ..
make

./OpenFinRAM --num-wls 2 --num-data-bits 4 --num-banks 1 --single-port --openroad
```

## Open-Source Flow (single-port ASAP7)

```
./OpenFinRAM --num-wls 2 --num-data-bits 4 --num-banks 1 --single-port --openroad
```

This builds a 16-word × 4-bit macro with Yosys, OpenROAD and KLayout.
For 2 KiB use `--num-wls 64 --num-data-bits 32 --num-banks 1`.
The depth in words is twice the wordline count times the 4:1 column mux
ratio for a single bank. The GDS contains two arrays split across the
word width. The controller occupies the band between them.

`--openroad` selects the single-port flow. It converts the final routed
controller Verilog into a Yosys JSON netlist and orders its connections
using the bundled RVT CDL subcircuits. Conversion errors stop the build.
The flow skips Calibre and SiliconSmart. Invoking without `--openroad`
still selects the original commercial flow.

The results folder contains GDS, LEF, an estimated Liberty model and
hierarchical SPICE. Keep the included subcircuits with that SPICE file,
or use the standalone `tmp/sram_flat_<timestamp>.sp`. To install the CLI,
technology and scripts for use with Net-Compiler, run this from the
build directory.

```sh
cmake --install . --prefix "$HOME/.local/opt/openfinram"
```

The standalone generator reads `tech/` in the working directory. For a
fresh run directory link it to the installed `share/OpenFinRAM/tech`.
Use a separate working directory per simultaneous run.

Controller timing uses routed global parasitics at TT. Missing timing
paths, setup or hold failures and electrical violations stop the build.
For read-column timing, see [Xyce and corner Liberty generation](docs/xyce_read_timing.md).
The controller STA and read model cover different portions of the SRAM.
By default the generated Liberty holds the read column only, not the controller
delay. `tech/timing/` has the controller's measured timing for four shapes in three
corners, all with `sdel` = 4; see the same document for how to use and measure it.

**D is not registered.** The other inputs are taken at the rising clock edge, but
D goes straight to a latch in the write driver that closes when the write pulse
starts. In the slow corner D must stay valid for about 0.4 ns after the edge, so
launch it from the falling edge or through a latch that is open while the clock is
low.

The layout is experimental. `tests/check_lvs.py` compares its transistors with
the netlist. In KLayout's ASAP7 deck, the library flop `DFFHQNx1` leaves
LIG.S.4-5 and V1.S.4. The KLayout port also reports SDT.W.3 in every bitcell,
because it drops the exemption for SRAM cells that the PDK's own Calibre deck
has; net-compiler's ASAP7 installer puts it back. In that deck's `deep`
mode, larger macros can crash KLayout and leave an empty report that looks clean,
so check that the log ends with "DRC finished".

## Tests

Run via CTest (requires `iverilog` and `yosys` in `PATH`):

```
cmake -S . -B build && cmake --build build && ctest --test-dir build --output-on-failure
```

- `tests/test_controller_to_spice.py` checks schematic cell and bus mapping.
- `python3 tests/check_sram_spice.py tmp/sram_flat_20*.sp` checks the
  single-port schematic hierarchy, bitcell count, driver and supply wiring.
- `tests/run_decode_check.sh`: exhaustive RTL decode-correctness sweep of
  `ctrl_decode` (Icarus Verilog) over read/write, deselect and no-op cases.
- `tests/run_equiv_check.sh`: post-synthesis formal equivalence (Yosys
  `equiv_*`) between the `ctrl_decode` RTL and the mapped ASAP7 netlist,
  including the production structural signoff assertions. This catches
  synthesis-introduced decode bugs that RTL simulation cannot see.
- `python3 tests/check_macro_pins.py path/to/macro.gds path/to/macro.lef`:
  checks that generated macro pins match the LEF interface and have metal on
  their labeled layers, including routed OpenROAD M4/M5 control/address pins.
- `python3 tests/check_array_connections.py path/to/macro.gds path/to/macro.lef`
  checks the M1–M5 metal and vias of a single bank for opens and shorts
  at the controller and array interfaces. It also probes M1 supply pins
  on controller cells, including filler-only rows, verifies metal returns
  to VSS on both outer dummy rows and checks the M4 and M5
  end enclosures of the controller's V4 power bars in the assembled SRAM.
  Device matching is a separate step.
- `python3 tests/check_lvs.py path/to/macro.gds tmp/sram_flat_<timestamp>.sp`
  extracts the transistors and wiring with KLayout's Python module and compares
  them with the netlist by topology, width and pin name. Supplies that are
  shorted, or joined only through a well or the substrate, fail. Body terminals,
  parasitics and transistor lengths are not compared.
- Run `python3 tests/test_supply_faults.py path/to/sram_x64x16x1.gds tmp/sram_flat_<timestamp>.sp`
  on a fresh 256 × 16 build with the matching LEF beside the GDS. It checks the
  original files, then verifies that temporary copies with the well-tap short,
  disconnected edge rails, missing bottom ground stacks or missing M4 end caps each fail for the right reason.

`scripts/fix_leaf_cells.py` holds the corrections made to the leaf-cell library
`tech/gds/srambank_32b_boundary_2.gds`, with the reason for each.

## Commercial Flow (Cadence / Synopsys, default)

```
./OpenFinRAM --num-wls 2 --num-data-bits 4 --num-banks 1 --single-port
# uses dc_shell + innovus and optional calibre/siliconsmart as before;
# LEF export itself is native and no longer needs Cadence Abstract
```

## External Dependencies

**Build (all flows):** CMake >= 3.22, C++17 compiler, Python 3 (for the
helper scripts in `scripts/`).

**Commercial flow (default):** Synopsys `dc_shell`, Cadence `Innovus`;
optional Calibre (LVS/DRC) and SiliconSmart (.lib characterization).
LEF export is native GDSTK and no longer needs Cadence Abstract or `tcsh`.

**Open-source flow (`--openroad`):**
| Tool | Tested with | Purpose |
|---|---|---|
| [Yosys](https://github.com/YosysHQ/yosys) | 0.55+ | RTL synthesis of `ctrl_decode` |
| [OpenROAD](https://github.com/The-OpenROAD-Project/OpenROAD) | v2.0-15391+ (git master) | P&R, CTS, STA; pin `--openroad-path` |
| ASAP7 platform | OpenROAD `platform/asap7` | LEF/lib/GDS/RC; pin `--platform-path` |
| KLayout Python bindings (`pip install klayout`) | 0.29+ | DEF -> merged GDS streaming (`scripts/def_to_gds.py`) |
| Xyce | 7.10 | Optional read-column characterization. Required for the Net-Compiler job. |

**Tests (`ctest`):**
| Tool | Tested with | Used by |
|---|---|---|
| Icarus Verilog (`iverilog`/`vvp`) | 13.x | `decode_check` (RTL decode sweep) |
| Yosys | 0.55+ | `equiv_check` (post-synthesis equivalence) |
| googletest | submodule | `unit_tests` (TCL generator goldens) |

## TODO / Future Work

- **Array decoupling capacitors**: industrial SRAM macros embed MOSCAP or MOM
  decap in dummy rows/columns and periphery strips to suppress di/dt droop.
  ASAP7 provides no cap device (no MIM layer exists at 7nm; the GF180/Sky130
  style metal-insulator-metal option disappeared after 28nm), so this requires
  characterizing a gate-only NMOS MOSCAP dummy cell or an interdigitated
  M3/M4/M5 MOM cell (DRC + LVS + extraction) before it can be tiled by the
  compiler. The current dummy-fill cells provide the structure but no
  intentional capacitance.

## References

- **ASAP7 PDK**: https://github.com/The-OpenROAD-Project/asap7
- **GDSTK**: https://github.com/heitzmann/gdstk
- **BSG FakeRAM**: https://github.com/bespoke-silicon-group/bsg_fakeram
- **PLOG**: https://github.com/SergiusTheBest/plog

## License

This project is licensed under the BSD 3-Clause License - see the [LICENSE](LICENSE) file for details.
