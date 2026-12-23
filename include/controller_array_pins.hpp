#pragma once

#include <cmath>
#include <ostream>

namespace OpenFinRAM {

// OpenROAD's ordinary pin placer cannot represent a single pin spanning
// two edges. Use one fixed OpenDB pin per output so the controller router
// can connect to the full rail and cannot reuse it for unrelated nets.
inline void place_array_pins(std::ostream& file, int wordlines, int banks,
                             double col_width, double bitcell_width,
                             double width, double height, int addr_width) {
    file << R"ARRAY(# Both folded arrays abut this controller. Their M3 buses cross the
# controller vertically, with 150 nm overlap at each end. Keep the
# entire metal fixed during power-grid generation and signal routing.
proc array_stripe {name x0} {
    set block [ord::get_db_block]
    set term [$block findBTerm $name]
    if {$term eq "NULL"} { error "Missing controller output: $name" }
    set m3 [[ord::get_db_tech] findLayer M3]
    set pin [odb::dbBPin_create $term]
    $pin setPlacementStatus FIRM
    set y1 [expr {[[$block getDieArea] yMax] + 150}]
    odb::dbBox_create $pin $m3 $x0 -150 [expr {$x0 + 18}] $y1
}
proc pin_array {wls banks bank_pitch cell_pitch} {
    # ASAP7 DBU = 1 nm. The two wordline arrays are mirrors about the
    # controller centre. The central I/O cell is 2376 nm wide.
    for {set bank 0} {$bank < $banks} {incr bank} {
        set x0 [expr {$bank * $bank_pitch}]
        set x1 [expr {$x0 + $bank_pitch - $cell_pitch}]
        for {set i 0} {$i < $wls} {incr i} {
            set idx [expr {$bank * $wls + $i}]
            set dx [expr {2 * $cell_pitch + $i * $cell_pitch}]
            array_stripe [format {wlt[%d]} $idx] [expr {$x0 + $dx - 9}]
            array_stripe [format {wlb[%d]} $idx] [expr {$x1 - $dx - 9}]
        }
        # Offsets to the left edge of each 18 nm M3 rail in
        # iocolgrp_sram_6t122_v2. The T selectors run in reverse order.
        set io [expr {($x0 + $x1 - 2376) / 2}]
        foreach {port x} {blprechtn 42 wrena 639 saprechn 711 sae 747 wrenan 783 oeb_out 1618 oe_out 1839 blprechbn 2316} {
            array_stripe [format {%s[%d]} $port $bank] [expr {$io + $x}]
        }
        foreach {port x dx} {yseltn 222 -36 yselt 366 -36 yselb 1992 36 yselbn 2136 36} {
            for {set i 0} {$i < 4} {incr i} {
                set idx [expr {4 * $bank + $i}]
                array_stripe [format {%s[%d]} $port $idx] [expr {$io + $x + $i * $dx}]
            }
        }
    }
}
)ARRAY";
    file << "pin_array " << wordlines << ' ' << banks << ' '
         << std::lround(col_width * 1000) << ' ' << std::lround(bitcell_width * 1000) << "\n";
    // Leave the top and bottom edges clear for the two arrays.
    file << "set_io_pin_constraint -direction input -region right:*\n";
    file << "place_pins -hor_layers M4 -ver_layers M5";
    // Wide controllers fan out across many M3 wordlines. Spread the
    // inputs on M4 when there is space for all address pins, eight
    // controls, and an extra slot at each corner.
    if (width > height && height >= 0.048 * 5 * (addr_width + 10)) {
        // Slightly wide controllers have room for another track.
        // Reserve more vertical escape space on long, thin controllers.
        const int spacing = width < 2 * height && height >= 0.048 * 6 * (addr_width + 10) ? 6 : 5;
        file << " -min_distance " << spacing << " -min_distance_in_tracks";
    }
    file << "\n\n";
}

}  // namespace OpenFinRAM
