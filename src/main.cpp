#include "cell_utils.hpp"
#include "filler_generator.hpp"
#include "gdstk/gdstk.hpp"
#include "layermap.hpp"
#include "spice_generator.hpp"
#include "synthesis_manager.hpp"
#include "yosys_manager.hpp"
#include "spice_converter.hpp"
#include "spice_integrator.hpp"
#include "spice_include_resolver.hpp"
#include "spice_simulator.hpp"
#include "innovus_tcl_generator.hpp"
#include "innovus_manager.hpp"
#include "openroad_manager.hpp"
#include "siliconsmart_generator.hpp"
#include "siliconsmart_manager.hpp"
#include "lvs_runner.hpp"
#include "lvs_manager.hpp"
#include "lef_extractor.hpp"
#include "lef_manager.hpp"
#include "liberty_estimator.hpp"
#include "layout_generator.hpp"
#include "main_config_helpers.hpp"
#include "main_flow_helpers.hpp"
#include "main_layout_helpers.hpp"
#include "utils.hpp"
#include "plog/Appenders/ColorConsoleAppender.h"
#include "plog/Formatters/TxtFormatter.h"
#include "plog/Init.h"
#include "plog/Log.h"

#include <algorithm>
#include <cfloat>
#include <filesystem>
#include <fstream>
#include <cmath>
#include <string>
#include <vector>

// ============================================================================
// Global layer map instance
// ============================================================================
static OpenFinRAM::LayerMap g_layer_map;


// ============================================================================
// Main
// ============================================================================
int main(int argc, char **argv) {
    // Initialize plog
    static plog::ColorConsoleAppender<plog::TxtFormatter> consoleAppender;
    plog::init(plog::debug, &consoleAppender);

    LOGI << "Starting OpenFinRAM application";

    // Parse CLI options
    MainCliOptions cli_options = parseMainCliOptions(argc, argv);
    // The open flow must never silently launch a licensed tool. Use the
    // optional measured JSON for timing, or emit an explicitly estimated model.
    if (cli_options.openroad_only || !cli_options.liberty_from_json.empty()) {
        cli_options.skip_characterization = true;
    }
    std::string liberty_error;
    OpenFinRAM::CharacterizationData char_data;
    const auto* timing = cli_options.liberty_from_json.empty() ? nullptr : &char_data;
    if (timing && !OpenFinRAM::load_characterization_json(
            cli_options.liberty_from_json, char_data, &liberty_error)) {
        LOGE << "Invalid characterization JSON: " << liberty_error;
        return 1;
    }
    const std::string cell_name =
        "sram_x" + std::to_string(cli_options.num_wls * 2) + "x" +
        std::to_string(cli_options.num_data_bits) + "x" +
        std::to_string(cli_options.num_banks);
    auto write_liberty = [&](const std::string& lef, const std::string& lib) {
        if (!OpenFinRAM::export_estimated_liberty(cli_options, lef, lib, &liberty_error, timing)) {
            LOGE << "Liberty export failed: " << liberty_error;
            return false;
        }
        return true;
    };
    if (!cli_options.liberty_only_lef.empty()) {
        // Export additional corners against the exact same layout. Reject
        // unrelated LEFs rather than silently borrowing their area.
        std::ifstream input(cli_options.liberty_only_lef);
        std::string token, name;
        while (input >> token && token != "MACRO") {}
        if (!(input >> name) || name != cell_name) {
            LOGE << "Expected LEF for " << cell_name << " at " << cli_options.liberty_only_lef;
            return 1;
        }
        if (std::filesystem::exists(cli_options.output_lib)) {
            LOGE << "Refusing to overwrite " << cli_options.output_lib;
            return 1;
        }
        return write_liberty(cli_options.liberty_only_lef, cli_options.output_lib) ? 0 : 1;
    }

    // Generate SPICE netlist
    LOGI << "=== Generating SPICE Netlist ===";
    OpenFinRAM::SpiceGenerator gen(cli_options);
    if (gen.generate()) {
        LOGI << "SPICE netlist generation completed successfully.";
    } else {
        LOGE << "SPICE netlist generation failed.";
        return 1;
    }

    // Run synthesis flow (open-source Yosys or commercial Design Compiler)
    if (cli_options.use_yosys || cli_options.openroad_only) {
        LOGI << "=== Running Yosys Synthesis (OpenROAD single-port ASAP7) ===";
        YosysManager yosys_manager(cli_options);
        if (!yosys_manager.run_synthesis()) {
            LOGE << "Yosys periphery synthesis/signoff failed.";
            return 1;
        }
    } else {
        SynthesisManager synth_manager(cli_options);
        if (!synth_manager.run_synthesis()) {
            LOGW << "Synthesis flow failed, skipping due to missing EDA tools.";
        }
    }

    // Run P&R flow (OpenROAD or Innovus)
    if (cli_options.use_openroad || cli_options.openroad_only) {
        LOGI << "=== Running OpenROAD P&R (single-port ASAP7, platform/asap7) ===";
        OpenRoadManager openroad_manager(cli_options);
        if (!openroad_manager.run_openroad_flow()) {
            LOGE << "OpenROAD periphery implementation/STA failed.";
            return 1;
        }
    } else {
        InnovusManager innovus_manager(cli_options);
        if (!innovus_manager.run_innovus_flow()) {
            LOGW << "Innovus flow failed, skipping due to missing EDA tools.";
        }
    }

    SpiceIntegrator integrator(cli_options);
    if (!integrator.integrate_sram()) {
        if (cli_options.use_openroad) {
            LOGE << "Incomplete SRAM SPICE integration.";
            return 1;
        }
        LOGW << "SRAM integration failed, skipping.";
    }

    // Run siliconsmart characterization
    SiliconSmartManager sis_manager(cli_options);
    const bool characterization_ok = sis_manager.run_siliconsmart();
    if (!characterization_ok) {
        LOGW << "SiliconSmart characterization failed, skipping.";
    }

    // Initialize ASAP7 Layer Map (hardcoded)
    LOGI << "Initializing ASAP7 layermap (hardcoded)...";
    g_layer_map.init_asap7_layermap();
    
    if (g_layer_map.empty()) {
        LOGE << "Failed to initialize layer map!";
        return 1;
    }

    LayoutGenerator layout_gen(cli_options, g_layer_map);
    if (!layout_gen.gen_layout()) {
        LOGE << "Layout generation failed!";
        return 1;
    }

    // Run LVS (create lvs folder, generate _run_control.svrf, run calibre)
    if (cli_options.use_openroad) {
        LOGW << "OpenROAD flow: Calibre LVS not run. Layout is unverified.";
    } else {
        LvsManager lvs_manager(cli_options);
        if (!lvs_manager.run_lvs()) {
            LOGW << "LVS failed, skipping.";
        }
    }

    // Export LEF file for the generated SRAM layout
    LefManager lef_manager(cli_options);
    if (!lef_manager.export_lef()) {
        LOGE << "LEF export failed!";
        return 1;
    }

    // Leave a usable early-PPA timing model when characterization was
    // explicitly skipped or could not run. A successful SiliconSmart model is
    // never overwritten by this estimated fallback.
    if (cli_options.single_port && (cli_options.skip_characterization || !characterization_ok)) {
        const auto base = "./results/" + cell_name + "_" + get_run_timestamp() + "/" + cell_name;
        if (!write_liberty(base + ".lef", base + ".lib")) return 1;
    }
    return 0;
}
