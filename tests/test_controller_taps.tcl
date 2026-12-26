# Run with openroad -exit tests/test_controller_taps.tcl.
# RunTclMatchesGolden checks this proc against the current C++ generator.
set tests [file dirname [file normalize [info script]]]
set fd [open [file join $tests golden openroad_run_ref.tcl]]
set script [read $fd]
close $fd
set begin [string first "proc complete_controller_taps " $script]
set end [string first "\ncomplete_controller_taps\n" $script $begin]
if {$begin < 0 || $end <= $begin} { error "Missing generated controller tap procedure" }
eval [string range $script $begin $end]

set lef [file join $tests .. tech lef]
read_lef [file join $lef asap7_tech.lef]
read_lef [file join $lef asap7sc7p5t_28_R.lef]
set fd [file tempfile def]
puts $fd {VERSION 5.8 ;
DESIGN ctrl_decode ;
UNITS DISTANCE MICRONS 1000 ;
DIEAREA ( 0 0 ) ( 540 1620 ) ;
ROW ROW_0 asap7sc7p5t 0 0 N DO 10 BY 1 STEP 54 0 ;
ROW ROW_1 asap7sc7p5t 0 270 FS DO 10 BY 1 STEP 54 0 ;
ROW ROW_2 asap7sc7p5t 0 540 N DO 10 BY 1 STEP 54 0 ;
ROW ROW_3 asap7sc7p5t 0 810 FS DO 10 BY 1 STEP 54 0 ;
ROW ROW_4 asap7sc7p5t 0 1080 N DO 10 BY 1 STEP 54 0 ;
ROW ROW_5 asap7sc7p5t 0 1350 FS DO 10 BY 1 STEP 54 0 ;
COMPONENTS 5 ;
- existing TAPCELL_ASAP7_75t_R + FIXED ( 54 0 ) N ;
- leave FILLER_ASAP7_75t_R + PLACED ( 216 270 ) FS ;
- edge FILLER_ASAP7_75t_R + PLACED ( 0 540 ) N ;
- middle FILLER_ASAP7_75t_R + PLACED ( 216 810 ) FS ;
- narrow FILLERxp5_ASAP7_75t_R + PLACED ( 54 1350 ) FS ;
END COMPONENTS
END DESIGN}
close $fd
try { read_def $def } finally { file delete $def }
set block [ord::get_db_block]

# The last row pair has no two-site filler. Failure must leave other rows alone.
if {![catch complete_controller_taps msg] ||
    ![string match "PERIPHERY_STRUCTURE: no tap site for VDD rail at y=1350" $msg]} {
    error "Expected a missing two-site filler, got $msg"
}
if {[$block findInst middle] eq "NULL"} { error "Partial replacement before failure" }

# Supply a site for the missing rail. Preserve the existing tap and choose the
# centered filler in the mirrored row, with its original XY and orientation.
set fill [[ord::get_db] findMaster FILLER_ASAP7_75t_R]
set extra [odb::dbInst_create $block $fill extra]
$extra setLocation 108 1080
$extra setPlacementStatus PLACED
complete_controller_taps
complete_controller_taps
foreach name {existing leave edge narrow} {
    if {[$block findInst $name] eq "NULL"} { error "Unexpected change to $name" }
}
foreach {name x y orient} {CTRL_TAP_810 216 810 MX CTRL_TAP_1350 108 1080 R0} {
    set inst [$block findInst $name]
    if {$inst eq "NULL" || [[$inst getMaster] getName] ne "TAPCELL_ASAP7_75t_R" ||
        [[$inst getBBox] xMin] != $x || [[$inst getBBox] yMin] != $y ||
        [$inst getOrient] ne $orient} { error "Bad replacement $name" }
}
if {[llength [$block getInsts]] != 6} { error "Unexpected instance count" }
puts "PASS: Controller taps preserve existing coverage, sites, and row orientations"
