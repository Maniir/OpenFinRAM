#!/usr/bin/env python3
"""Compare the transistors of a macro with its generated SPICE netlist.

Extracts the FinFETs and the wiring from the GDS, including wells and taps,
flattens both sides and compares them by topology, width and pin name.

    python3 tests/check_lvs.py macro.gds tmp/sram_flat_<timestamp>.sp

Left out on both sides, because they cannot conduct a signal: transistors that
are always off, have drain and source on one net, or have an open drain or
source. The order of parts in series does not count, as in A-B-C against C-A-B,
also when a part is several transistors in parallel. Body terminals and gate
lengths are not compared. A well or substrate contact that joins two
supplies is found as a short, but wells and substrate do not count as wiring: a
rail that reaches its supply only through them is an open.
"""
import argparse
import collections
import sys

import klayout.db as kdb

FLAVORS = {"rvt": None, "lvt": 98, "slvt": 97, "sram": 110}
MODELS = {f"{t}MOS_{f.upper()}" for t in "NP" for f in FLAVORS}
FIN_PITCH = 0.027


def extract(gds, wells):
    """The macro's netlist with pin names. With wells, only the nets, to find shorts."""
    layout = kdb.Layout()
    layout.read(str(gds))
    tops = [c for c in layout.top_cells() if c.name.startswith("sram_x")]
    if len(tops) != 1:
        raise ValueError(f"expected one SRAM macro in {gds}")
    top = tops[0]
    l2n = kdb.LayoutToNetlist(kdb.RecursiveShapeIterator(layout, top, []))
    l2n.threads = 4

    def layer(number, name):
        return l2n.make_layer(layout.layer(number, 0), name)

    well, nsel, psel = layer(1, "well"), layer(12, "nsel"), layer(13, "psel")
    active = layer(11, "active")
    poly = layer(7, "gate") - layer(10, "gcut")
    channel, sd = poly & active, active - poly
    markers = {f: layer(n, f) for f, n in FLAVORS.items() if n}
    any_marker = markers["lvt"] + markers["slvt"] + markers["sram"]
    substrate = l2n.make_polygon_layer(layout.layer(255, 9), "substrate")
    substrate.insert(top.bbox().enlarged(4000, 4000))
    substrate -= well
    ptap, ntap = (sd & psel) - well, sd & nsel & well
    metal = {n: layer(q, n) for n, q in {
        "lig": 16, "lisd": 17, "v0": 18, "m1": 19, "v1": 21, "m2": 20, "v2": 25,
        "m3": 30, "v3": 35, "m4": 40, "v4": 45, "m5": 50}.items()}
    for name, region in (("poly", poly), ("sd", sd), ("ptap", ptap), ("ntap", ntap), ("sub", substrate)):
        l2n.register(region, name)

    for kind, select in () if wells else (("N", nsel), ("P", psel)):
        for flavor in FLAVORS:
            gate = channel & select
            gate = gate & markers[flavor] if flavor in markers else gate - any_marker
            l2n.extract_devices(kdb.DeviceExtractorMOS3Transistor(f"{kind}MOS_{flavor.upper()}"),
                                {"SD": sd, "G": gate, "tS": sd, "tD": sd, "tG": poly})

    for region in (poly, sd, ptap, ntap, well, substrate, *metal.values()):
        l2n.connect(region)
    lisd, lig, v0 = metal["lisd"], metal["lig"], metal["v0"]
    if wells:
        l2n.connect(ptap, substrate)
        l2n.connect(ntap, well)
    for a, b in ((sd, lisd), (ptap, lisd), (ntap, lisd), (poly, lig),
                 (lig, lisd), (lisd, v0), (lig, v0), (v0, metal["m1"])):
        l2n.connect(a, b)
    stack = ["m1", "v1", "m2", "v2", "m3", "v3", "m4", "v4", "m5"]
    for a, b in zip(stack, stack[1:]):
        l2n.connect(metal[a], metal[b])
    l2n.extract_netlist()
    netlist = l2n.netlist()
    circuit = netlist.circuit_by_name(top.name)
    pins = collections.defaultdict(set)
    for number, name in ((40, "m4"), (50, "m5")):
        for shape in top.shapes(layout.layer(number, 251)).each():
            if shape.is_text():
                net = l2n.probe_net(metal[name], shape.bbox().center(), None, circuit)
                if net is None:
                    raise ValueError(f"pin {shape.text_string} is not on metal")
                pins[net.cluster_id].add(shape.text_string.upper())
    shorts = [sorted(names) for names in pins.values() if len(names) > 1]
    if shorts:
        raise ValueError(f"shorted pins: {shorts}")
    for net in list(circuit.each_net()):
        net.name = next(iter(pins.get(net.cluster_id, [""])))
    return netlist.dup(), top.name


class Reader(kdb.NetlistSpiceReaderDelegate):
    def wants_subcircuit(self, name):
        return name.upper() in MODELS

    def element(self, circuit, kind, name, model, value, nets, params):
        if model.upper() not in MODELS:
            return super().element(circuit, kind, name, model, value, nets, params)
        cls = circuit.netlist().device_class_by_name(model.upper())
        if cls is None:
            cls = kdb.DeviceClassMOS3Transistor()
            cls.name = model.upper()
            circuit.netlist().add(cls)
        device = circuit.create_device(cls, name)
        for terminal, net in zip("DGS", nets):
            device.connect_terminal(terminal, net)
        width = params["NFIN"] * FIN_PITCH if "NFIN" in params else params["W"] * 1e6
        device.set_parameter("W", width * params.get("M", 1))
        device.set_parameter("L", 0.02)
        return True


def flatten(netlist, name):
    names = [c.name for c in netlist.each_circuit() if c.name.upper() == name.upper()]
    if len(names) != 1:
        raise ValueError(f"no circuit {name}")
    netlist.flatten()
    for circuit in list(netlist.each_circuit()):
        if circuit.name != names[0]:
            netlist.remove(circuit)
    return netlist.circuit_by_name(names[0])


def transistors(circuit):
    """(model, end, end, gate, width) for each transistor, with net numbers; parallel ones added."""
    at, names = {}, {}
    for number, net in enumerate(circuit.each_net()):
        names[number] = net.name.upper()
        for ref in net.each_terminal():
            at[ref.device().id(), ref.terminal_id()] = number
    ports = {i for i, n in names.items() if n in PORTS}
    supply = {n: next(i for i in ports if names[i] == n) for n in ("VDD", "VSS")}
    fresh = iter(range(-1, -10**9, -1))

    parts = []
    for device in circuit.each_device():
        # MOS3 terminals: 0 source, 1 gate, 2 drain
        s, g, d = [at[device.id(), i] if (device.id(), i) in at else next(fresh) for i in range(3)]
        parts.append((device.device_class().name.upper(), *sorted((d, s)), g, round(device.parameter("W"), 4)))
    count = len(parts)
    while True:
        use = collections.Counter(n for _, a, b, g, _ in parts for n in (a, b, g))
        merged = collections.Counter()
        for model, a, b, g, width in parts:
            off = supply["VSS"] if model[0] == "N" else supply["VDD"]
            if a == b or off == g or any(use[n] < 2 and n not in ports for n in (a, b)):
                continue
            merged[model, a, b, g] += width
        new = [(m, a, b, g, round(w, 4)) for (m, a, b, g), w in merged.items()]
        if len(new) == len(parts):
            return new, names, ports, count
        parts = new


PORTS = set()


def signature(circuit):
    """The circuit as networks of series and parallel transistors between nets.

    A network is (model, end, end, form, width). Its form is a gate net, or
    ("s" or "p", ((form, relative width), ...)) for parts in series or parallel.
    """
    parts, names, ports, count = transistors(circuit)
    gates = {g for _, _, _, g, _ in parts}

    def join(kind, items):
        if len(items) == 1:
            return items[0]
        width = min(w for _, w in items)
        flat = []
        for form, w in items:
            if isinstance(form, tuple) and form[0] == kind:
                flat += [(f, round(r * w / width, 3)) for f, r in form[1]]
            else:
                flat.append((form, round(w / width, 3)))
        return (kind, tuple(sorted(flat, key=repr))), width

    while True:
        beside = collections.defaultdict(collections.Counter)
        for model, a, b, form, width in parts:
            beside[model, a, b][form] += width
        alive = {i: (m, a, b, *join("p", [(f, round(w, 4)) for f, w in forms.items()]))
                 for i, ((m, a, b), forms) in enumerate(beside.items())}
        use = collections.defaultdict(list)
        for index, part in alive.items():
            use[part[1]].append(index)
            use[part[2]].append(index)
        before = len(alive)
        for net, users in use.items():
            if net in ports or net in gates or len(users) != 2 or users[0] == users[1]:
                continue
            one, two = alive[users[0]], alive[users[1]]
            ends = [n for p in (one, two) for n in p[1:3] if n != net]
            if one[0] != two[0] or len(ends) != 2 or ends[0] == ends[1]:
                continue
            alive[users[0]] = (one[0], *sorted(ends), *join("s", [one[3:], two[3:]]))
            del alive[users[1]]
            for end in ends:
                use[end] = [users[0] if u == users[1] else u for u in use[end]]
        parts = list(alive.values())
        if len(parts) == before:
            return parts, names, ports, count


def leaves(form):
    """The gate nets of a network."""
    return [form] if not isinstance(form, tuple) else [g for f, _ in form[1] for g in leaves(f)]


def paint(form, color):
    """A hash of a network's form with its gates' colors."""
    if not isinstance(form, tuple):
        return color[form]
    return hash((form[0], tuple(sorted([(paint(f, color), r) for f, r in form[1]]))))


def refine(sides):
    """Give nets of both sides equal colors as long as their surroundings are equal.

    The surroundings of a net are summed up as 64-bit hashes, so that a bitline
    with hundreds of cells costs no more than its devices.
    """
    color = [{} for _ in sides]
    for side, (parts, names, ports, _) in enumerate(sides):
        for _, a, b, form, _ in parts:
            for n in (a, b, *leaves(form)):
                color[side][n] = hash(names[n]) if n in ports else 0
        for n in ports:
            color[side][n] = hash(names[n])

    def mark(form, context, c, seen):
        if not isinstance(form, tuple):
            seen[form] += hash(context)
            return
        for f, r in form[1]:
            mark(f, (hash(context), form[0], paint(f, c), r), c, seen)

    kinds = 0
    while True:
        table, result = {}, []
        for side, (parts, _, _, _) in enumerate(sides):
            c = color[side]
            seen = dict.fromkeys(c, 0)
            for model, a, b, form, width in parts:
                kind, ca, cb = hash((model, width)), c[a], c[b]
                whole = paint(form, c)
                seen[a] += hash((kind, 1, cb, whole))
                seen[b] += hash((kind, 1, ca, whole))
                mark(form, (kind, 2, *sorted((ca, cb)), whole), c, seen)
            result.append({n: table.setdefault((c[n], seen[n]), len(table) + 1) for n in c})
        color = result
        # Stop at the first difference: later rounds would only spread it.
        counts = [collections.Counter(c.values()) for c in color]
        if len(table) == kinds or counts[0] != counts[1]:
            return color
        kinds = len(table)


def compare(sides):
    """Differences between the colored sides, as readable lines."""
    # Nets with equal colors have equal surroundings, however far one looks. Two
    # different circuits can in theory still look alike that way; this only
    # concerns the nets counted as "up to symmetry".
    color = refine(sides)
    problems = []
    groups = [collections.defaultdict(list) for _ in sides]
    for side in (0, 1):
        for net, c in color[side].items():
            groups[side][c].append(net)
    for c in set(groups[0]) | set(groups[1]):
        a, b = groups[0].get(c, []), groups[1].get(c, [])
        if len(a) != len(b):
            problems += [f"{where} only: net {sides[side][1].get(n) or n}"
                         for side, where, nets in ((0, "layout", a), (1, "netlist", b)) for n in nets[:3]]
    kinds = []
    for side in (0, 1):
        c = color[side]
        kinds.append(collections.Counter((m, tuple(sorted((c[a], c[b]))), paint(form, c), w)
                                         for m, a, b, form, w in sides[side][0]))
    for where, extra in (("layout", kinds[0] - kinds[1]), ("netlist", kinds[1] - kinds[0])):
        problems += [f"{where} only: {n} x {k[0]} width {k[3]}" for k, n in extra.items()]
    alike = sum(len(g) for g in groups[0].values() if len(g) > 1)
    return problems, alike


def main():
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("gds")
    parser.add_argument("spice")
    args = parser.parse_args()
    extract(args.gds, wells=True)
    layout, name = extract(args.gds, wells=False)
    schematic = kdb.Netlist()
    reader = Reader()
    schematic.read(args.spice, kdb.NetlistSpiceReader(reader))
    tops = [c for c in schematic.each_circuit() if c.name.upper() == name.upper()]
    PORTS.update(p.name().upper() for p in tops[0].each_pin())
    sides = [signature(flatten(n, name)) for n in (layout, schematic)]
    missing = PORTS - {sides[0][1][i] for i in sides[0][2]}
    if missing:
        raise ValueError(f"pins without a net in the layout: {sorted(missing)}")
    problems, alike = compare(sides)
    if problems:
        print(f"FAIL: {name} layout and netlist differ", *problems[:20], sep="\n  ")
        return 1
    print(f"PASS: {name} {sides[0][3]} transistors in the layout, {sides[1][3]} in the netlist, "
          f"{len(sides[0][0])} networks and {len(PORTS)} pins match, {alike} nets only up to symmetry")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except ValueError as error:
        sys.exit(f"FAIL: {error}")
