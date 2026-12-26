#pragma once

#include <algorithm>
#include <cmath>
#include <fstream>
#include <set>
#include <sstream>
#include <string>
#include <tuple>
#include <vector>

#include "cell_utils.hpp"
#include "plog/Log.h"

namespace OpenFinRAM {

// Preserve net assignments from the routed DEF. In particular, the last
// stripe pair can be incomplete and neither array orientation nor ordering
// of the M4 straps can be inferred from alternating coordinates.
struct ArrayRail {
    std::string net;
    double y;
};

inline bool connect_macro_power(gdstk::Cell& top, const CellSize& size,
                                const std::vector<ArrayRail>& rails,
                                const std::string& def) {
    std::ifstream in(def);
    std::string line, net;
    double units = 0;
    unsigned vdd = 0, vss = 0;
    std::set<std::tuple<std::string, double, double>> stripes;
    bool special = false;
    auto rect = [&](uint32_t layer, double x0, double y0, double x1, double y1) {
        auto* shape = static_cast<gdstk::Polygon*>(gdstk::allocate_clear(sizeof(gdstk::Polygon)));
        *shape = gdstk::rectangle({x0, y0}, {x1, y1}, gdstk::make_tag(layer, 0));
        top.polygon_array.append(shape);
    };

    while (std::getline(in, line)) {
        std::istringstream tokens(line);
        std::string cmd, key;
        if (!(tokens >> cmd >> key)) continue;
        if (cmd == "UNITS" && key == "DISTANCE") {
            std::string scale;
            tokens >> scale >> units;
        }
        if (cmd == "SPECIALNETS") special = true;
        if (!special) continue;
        if (cmd == "END" && key == "SPECIALNETS") break;
        if (cmd == "-") net = key;
        if (net != "VDD" && net != "VSS") continue;
        if (cmd == "+" && key == "ROUTED") tokens >> key;
        if (key != "M5" || line.find("SHAPE STRIPE") == std::string::npos) continue;
        // OpenROAD writes NEW M5 <width> + SHAPE STRIPE ( x y ) ( x y ).
        double width, x, y, x2, y2;
        std::string skip;
        if (!(tokens >> width >> skip >> skip >> skip >> skip >> x >> y >> skip >> skip >> x2 >> y2)
            || units <= 0 || x != x2 || y == y2 || width <= 0) {
            LOGE << "Malformed controller power stripe: " << line;
            return false;
        }
        // The bottom VSS repair can extend an existing DEF segment by
        // 1 nm. Both segments project onto the same full-height macro
        // strap, so emit its label, metal and array vias only once.
        if (!stripes.emplace(net, x, width).second) continue;
        x /= units;
        const double half = width / (2 * units);
        if (x - half < size.min.x || x + half > size.max.x) return false;
        const bool power = net == "VDD";
        ++(power ? vdd : vss);
        rect(50, x - half, size.min.y + 0.048, x + half, size.max.y - 0.048);
        auto* label = static_cast<gdstk::Label*>(gdstk::allocate_clear(sizeof(gdstk::Label)));
        label->init(power ? "vdd" : "vss");
        label->origin = {x, size.min.y + 0.096};
        label->tag = gdstk::make_tag(50, 251);
        label->magnification = 0.02;
        top.label_array.append(label);
        // Match the 24 nm M4 height and the M5 strap width at the crossing.
        unsigned taps = 0;
        for (const auto& rail : rails) {
            if (rail.net != net) continue;
            rect(45, x - half, rail.y - 0.012, x + half, rail.y + 0.012);
            ++taps;
        }
        if (taps < 2 || 2 * taps != rails.size()) {
            LOGE << "Unbalanced array power taps for " << net;
            return false;
        }
    }
    if (!vdd || !vss) {
        LOGE << "Missing M5 controller supply stripes in " << def;
        return false;
    }
    // The parent cannot land a via through the M4/M5 obstructions on
    // internal M3 data pins. Escape horizontally to the boundary on M4.
    // Keep every external port on the controller's actual 48 nm track grid.
    double phase = -1;
    for (uint64_t i = 0; i < top.label_array.count; ++i) {
        auto* label = top.label_array[i];
        if (gdstk::get_layer(label->tag) != 40 || !label->text) continue;
        const auto pos = label->origin;
        if (std::string(label->text) == "clk") phase = pos.y;
        if (size.max.x - pos.x < 0.18) {
            rect(40, pos.x - 0.024, pos.y - 0.012, size.max.x, pos.y + 0.012);
            label->origin.x = size.max.x - 0.012;
        }
    }
    if (phase < 0) {
        LOGE << "Missing M4 clock pin";
        return false;
    }
    gdstk::Array<gdstk::Polygon*> metal = {};
    top.get_polygons(true, true, -1, true, gdstk::make_tag(30, 0), metal);
    std::vector<double> occupied;
    for (const auto& rail : rails) occupied.push_back(rail.y);
    bool ok = true;
    for (uint64_t i = 0; i < top.label_array.count; ++i) {
        auto* label = top.label_array[i];
        if (gdstk::get_layer(label->tag) != 30 || !label->text) continue;
        const std::string name(label->text);
        const bool left = name.rfind("D[", 0) == 0;
        if (!left && name.rfind("Q[", 0) != 0) continue;
        bool routed = false;
        for (uint64_t j = 0; j < metal.count && !routed; ++j) {
            auto* p = metal[j];
            if (!p->contain(label->origin)) continue;
            gdstk::Vec2 lo, hi;
            p->bounding_box(lo, hi);
            const double x = (lo.x + hi.x) / 2;
            const int first = std::ceil((lo.y + 0.018 - phase) / 0.048);
            for (int n = first; phase + n * 0.048 < hi.y - 0.017; ++n) {
                const double y = phase + n * 0.048;
                if (std::any_of(occupied.begin(), occupied.end(),
                                [y](double track) { return std::abs(y - track) < 0.04799; })) continue;
                rect(35, x - 0.009, y - 0.012, x + 0.009, y + 0.012);
                rect(40, left ? size.min.x : x - 0.024, y - 0.012,
                         left ? x + 0.024 : size.max.x, y + 0.012);
                label->origin = {left ? size.min.x + 0.012 : size.max.x - 0.012, y};
                label->tag = gdstk::make_tag(40, 251);
                occupied.push_back(y);
                routed = true;
                break;
            }
        }
        if (!routed) {
            LOGE << "Cannot access M3 storage column pin " << name;
            ok = false;
        }
    }
    for (uint64_t i = 0; i < metal.count; ++i) {
        metal[i]->clear();
        gdstk::free_allocation(metal[i]);
    }
    metal.clear();
    if (!ok) return false;

    // The DEF stream-out path places instances by the LEF lower-left.
    // Give the actual GDS the same origin so readers that ignore FOREIGN
    // still place every supply, data, control and address pin correctly.
    const gdstk::Vec2 offset = {-size.min.x, -size.min.y};
    for (uint64_t i = 0; i < top.polygon_array.count; ++i) top.polygon_array[i]->translate(offset);
    for (uint64_t i = 0; i < top.label_array.count; ++i) top.label_array[i]->origin += offset;
    for (uint64_t i = 0; i < top.reference_array.count; ++i) top.reference_array[i]->origin += offset;
    LOGI << "M5 supplies: " << vdd << " VDD, " << vss << " VSS, " << rails.size() << " M4 rails";
    return true;
}

}  // namespace OpenFinRAM
