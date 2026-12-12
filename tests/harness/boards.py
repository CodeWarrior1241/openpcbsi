"""Fixture boards for the acceptance tests. Each function builds one board (and its project files) and
returns its path. Coordinates in mm. Every board is small so that a check runs in seconds."""
import os

from gen import Board


def _p(out, name):
    d = os.path.join(out, name)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name + ".kicad_pcb")


def pair_over_plane(out, name="pair", slot=False, fill=True, layers=4, w=0.12, gap=0.15, net="LANE0_TX",
                    version=None, netclass=None, dru=None, length=30.0):
    """A pair on F.Cu over GND planes on In1/In2; `slot` cuts a 0.5 mm gap across In1 at x = 20."""
    b = Board(_p(out, name), layers=layers, size=(length + 10, 20))
    if layers >= 4:
        b.plane("In1.Cu", "GND")
        b.plane("In2.Cu", "GND")
    if slot:
        b.slot("In1.Cu", length / 2 + 4.75, 0, length / 2 + 5.25, 20)
    b.pair("F.Cu", net, 5, 5 + length, 10, w=w, gap=gap)
    if netclass:
        b.netclass(*netclass[:2], **(netclass[2] if len(netclass) > 2 else {}))
    for r in dru or []:
        b.rule(r)
    return b.save(fill=fill, version=version)


def line(out, name="line", w=0.22, layer="F.Cu", length=30.0, net="LINE0", layers=4):
    """One single-ended track over GND planes on In1/In2, with a pad at each end."""
    b = Board(_p(out, name), layers=layers, size=(length + 10, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.track(layer, [(5, 10), (5 + length, 10)], w, net)
    pw = min(1.5 * w, 0.3)
    for ref, x in (("U1", 5), ("U2", 5 + length)):
        b.footprint(ref, "IC", x, 10, [{"num": 1, "net": net, "dx": 0, "dy": 0, "sx": pw}])
    return b.save()


def pair_uncoupled(out, name, net, split_len=3.0, layers=4, netclass=None, dru=None):
    """A pair whose two tracks separate (0.6 mm apart) for `split_len` mm in the middle."""
    b = Board(_p(out, name), layers=layers, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    w, gap, off = 0.12, 0.15, 0.135
    xa, xb = 20 - split_len / 2, 20 + split_len / 2
    for sfx, s in (("_P", -1), ("_N", 1)):
        y0, y1 = 10 + s * off, 10 + s * (off + 0.6)
        b.track("F.Cu", [(5, y0), (xa - 0.5, y0), (xa, y1), (xb, y1), (xb + 0.5, y0), (35, y0)], w, net + sfx)
    if netclass:
        b.netclass(*netclass[:2], **(netclass[2] if len(netclass) > 2 else {}))
    for r in dru or []:
        b.rule(r)
    return b.save()


def planeless(out, name="planeless"):
    """2-layer board, a pair and a single-ended net, no planes at all."""
    b = Board(_p(out, name), layers=2, size=(40, 20))
    b.pair("F.Cu", "LANE0_TX", 5, 35, 8)
    b.track("F.Cu", [(5, 14), (35, 14)], 0.2, "SIG1")
    b.track("B.Cu", [(5, 17), (35, 17)], 0.5, "GND")
    return b.save()


def rail_board(out, name="rail", current_field="1.5A", second_rail=True, unrouted=False, mid_vias=False):
    """+5V entry J1 -> regulator U1 (TPS62xxx) -> +1V8 -> load U2 (4 pins); optional +3V3 from U3 to U4.
    U2 carries a `Current` field when `current_field` is set. `mid_vias`: the +1V8 tracks run 1 mm past
    the two vias instead of ending on them (each via's centre on a track body, no track end on a via),
    which KiCad connects; the copper between the via centres is the same as without."""
    b = Board(_p(out, name), layers=4, size=(40, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("J1", "Conn_01x02", 3, 15, [
        {"num": 1, "net": "+5V", "dx": 0, "dy": -1.27, "sx": 1.7, "kind": "pth", "drill": 1.0},
        {"num": 2, "net": "GND", "dx": 0, "dy": 1.27, "sx": 1.7, "kind": "pth", "drill": 1.0}])
    def reg(ref, x, y, vin, vout):
        b.footprint(ref, "TPS62133", x, y, [
            {"num": 1, "net": vin, "dx": -1, "dy": -1, "sx": 0.6, "func": "VIN", "pintype": "power_in"},
            {"num": 2, "net": "GND", "dx": -1, "dy": 1, "sx": 0.6, "func": "GND", "pintype": "power_in"},
            {"num": 3, "net": vout, "dx": 1, "dy": -1, "sx": 0.6, "func": "VOUT", "pintype": "power_out"},
            {"num": 4, "net": "GND", "dx": 1, "dy": 1, "sx": 0.6, "func": "GND", "pintype": "power_in"}],
            courtyard=(-1.8, -1.8, 1.8, 1.8))
    def load(ref, x, y, net, field):
        pads = [{"num": i + 1, "net": net, "dx": -1.5 + i, "dy": -1, "sx": 0.5} for i in range(4)]
        pads += [{"num": i + 5, "net": "GND", "dx": -1.5 + i, "dy": 1, "sx": 0.5} for i in range(4)]
        b.footprint(ref, "FPGA_LOAD", x, y, pads, fields=({"Current": field} if field else None),
                    courtyard=(-2.5, -2, 2.5, 2))
    reg("U1", 12, 10, "+5V", "+1V8")
    load("U2", 30, 10, "+1V8", current_field)
    if not unrouted:
        b.track("F.Cu", [(3, 13.73), (11, 13.73), (11, 9)], 0.5, "+5V")
        e = 1.0 if mid_vias else 0.0
        b.track("F.Cu", [(13, 9), (18 + e, 9)], 0.3, "+1V8")      # through two vias on B.Cu (via current)
        b.via(18, 9, "+1V8")
        b.track("B.Cu", [(18 - e, 9), (24 + e, 9)], 0.3, "+1V8")
        b.via(24, 9, "+1V8")
        b.track("F.Cu", [(24 - e, 9), (28.5, 9)], 0.3, "+1V8")
        for i in range(4):
            b.track("F.Cu", [(28.5, 9), (28.5 + i, 9)], 0.3, "+1V8")
        for (x, y) in ((11, 11), (13, 11), (28.5, 11), (29.5, 11), (30.5, 11), (31.5, 11), (3, 16.27)):
            b.via(x, y + 0.8 if y == 11 else y, "GND")
            b.track("F.Cu", [(x, y), (x, y + 0.8 if y == 11 else y)], 0.3, "GND")
    if second_rail:
        reg("U3", 12, 22, "+5V", "+3V3")
        load("U4", 30, 22, "+3V3", None)
        if not unrouted:
            b.track("F.Cu", [(11, 13.73), (11, 21)], 0.5, "+5V")
            b.track("F.Cu", [(13, 21), (28.5, 21)], 0.3, "+3V3")
            for i in range(4):
                b.track("F.Cu", [(28.5, 21), (28.5 + i, 21)], 0.3, "+3V3")
    return b.save()


def thermal_part(out, name="thermal"):
    b = Board(_p(out, name), layers=4, size=(30, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("U1", "HOT_IC", 15, 15, [{"num": i + 1, "net": "GND", "dx": -1.5 + i, "dy": 0, "sx": 0.6}
                                        for i in range(4)], fields={"Tj_max": "85"}, courtyard=(-2.5, -2, 2.5, 2))
    return b.save()


def via_grid(out, name="stitch", pitch=3.0, void=(15, 6, 27, 14)):
    """Two GND planes stitched by a via grid at `pitch`, with no vias inside `void` (x0, y0, x1, y1)."""
    b = Board(_p(out, name), layers=4, size=(42, 21))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    x = pitch / 2
    n = 0
    while x < 42:
        y = pitch / 2
        while y < 21:
            if not (void[0] <= x <= void[2] and void[1] <= y <= void[3]):
                b.via(x, y, "GND")
                n += 1
            y += pitch
        x += pitch
    return b.save()


def topology(out, name="topo"):
    """A T net (driver U1 -> two loads) and a fly-by net (driver -> three loads in a row)."""
    b = Board(_p(out, name), layers=4, size=(60, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    one = lambda ref, x, y, net: b.footprint(ref, "R", x, y, [{"num": 1, "net": net, "dx": 0, "dy": 0, "sx": 0.6}])
    one("U1", 5, 10, "TNET")
    one("U2", 40, 5, "TNET")
    one("U3", 40, 15, "TNET")
    b.track("F.Cu", [(5, 10), (25, 10)], 0.2, "TNET")
    b.track("F.Cu", [(25, 10), (25, 5), (40, 5)], 0.2, "TNET")
    b.track("F.Cu", [(25, 10), (25, 15), (40, 15)], 0.2, "TNET")
    one("U4", 5, 24, "FLYBY")
    for i, x in enumerate((25, 37, 49)):
        one(f"U{5 + i}", x, 24, "FLYBY")
    b.track("F.Cu", [(5, 24), (55, 24)], 0.2, "FLYBY")
    return b.save()


def big_board(out, name="big", layers=6):
    """100 x 100 mm, 6 layers, planes on In1..In4, 40 pairs across: for timing budgets."""
    b = Board(_p(out, name), layers=layers, size=(100, 100))
    for l in ("In1.Cu", "In2.Cu", "In3.Cu", "In4.Cu"):
        b.plane(l, "GND")
    for i in range(40):
        b.pair("F.Cu" if i % 2 == 0 else "B.Cu", f"LANE{i}_TX", 5, 95, 3 + i * 2.35)
    return b.save()


# ---- manufacturing review (`openpcbsi dfm`, items 37-46) --------------------------------------
C0402 = "Capacitor_SMD:C_0402_1005Metric"
R0402 = "Resistor_SMD:R_0402_1005Metric"
# KiCad board-setup rules as strict as JLCPCB's figures for every measurand each rule covers
FAB_RULES = {"min_clearance": 0.10, "min_track_width": 0.09, "min_via_annular_width": 0.05, "min_via_diameter": 0.25,
             "min_through_hole_diameter": 0.15, "min_hole_to_hole": 0.45, "min_hole_clearance": 0.30,
             "min_copper_edge_clearance": 0.2, "solder_mask_min_width": 0.1}


def set_rules(board, rules, severities=None):
    """Write board-setup design rules into the board's .kicad_pro (the generator leaves them unset)."""
    import json
    pro = os.path.splitext(board)[0] + ".kicad_pro"
    d = json.load(open(pro))
    ds = d.setdefault("board", {}).setdefault("design_settings", {})
    ds["rules"] = dict(rules)
    ds["rule_severities"] = dict(severities or {})
    json.dump(d, open(pro, "w"), indent=2)
    return board


def acid_board(out, name="acid", planted=True):
    """Copper geometry with a planted defect each, or none:
    a 45 degree track exit from a pad; two tracks of one net 0.15 mm apart; two tracks of different
    nets 0.07 mm apart; a track 0.08 mm from a pad; a track 0.06 mm from a pad that has no net."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("U1", "PAD", 10, 10, [{"num": 1, "net": "SIG", "dx": 0, "dy": 0, "sx": 2.0}])
    if planted:
        b.track("F.Cu", [(10.5, 9.5), (14.5, 13.5)], 0.2, "SIG")
    else:
        b.track("F.Cu", [(10.5, 10), (15, 10)], 0.2, "SIG")
    pitch = 0.45 if planted else 0.65
    b.track("F.Cu", [(23, 5), (20, 5), (20, 5 + pitch), (23, 5 + pitch)], 0.3, "SIG2")
    b.track("F.Cu", [(26, 14), (34, 14)], 0.2, "SP_A")
    b.track("F.Cu", [(26, 14.27 if planted else 14.5), (34, 14.27 if planted else 14.5)], 0.2, "SP_B")
    b.footprint("U2", "PAD", 10, 17, [{"num": 1, "net": "PT_A", "dx": 0, "dy": 0, "sx": 1.0}])
    y = 16.5 - (0.08 if planted else 0.3) - 0.075
    b.track("F.Cu", [(8, y), (12, y)], 0.15, "PT_B")
    b.footprint("FID1", "Fiducial", 30, 5, [{"num": 1, "net": "", "dx": 0, "dy": 0, "sx": 1.0, "shape": "circle"}])
    x = 30.5 + (0.06 if planted else 0.3) + 0.075
    b.track("F.Cu", [(x, 3), (x, 7)], 0.15, "NN")
    return b.save()


def fab_board(out, name="fab", layers=4, w=0.08, copper=None, inner_track=None):
    """A track of width `w` on F.Cu; with `inner_track`, a track of that width on In1.Cu (its copper set by
    `copper`, e.g. {"In1.Cu": 0.07} for 2 oz)."""
    b = Board(_p(out, name), layers=layers, size=(40, 20), copper=copper)
    if layers >= 4:
        b.plane("In1.Cu", "GND")
        b.plane("In2.Cu", "GND")
    b.track("F.Cu", [(5, 10), (35, 10)], w, "SIG")
    b.track("F.Cu", [(5, 14), (35, 14)], 0.2, "SIG3")
    if inner_track:
        b.track("In1.Cu", [(5, 6), (35, 6)], inner_track, "SIG4")
    return b.save()


def mask_board(out, name="mask", planted=True):
    """Pad pairs with a planted solder-mask defect each (see the `kind` in the comments), or none."""
    b = Board(_p(out, name), layers=4, size=(60, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")

    def pair(ref, x, pitch, margin):
        b.footprint(ref, "PADS", x, 10, [
            {"num": 1, "net": ref + "_A", "dx": -pitch / 2, "dy": 0, "sx": 0.5, "mask": margin},
            {"num": 2, "net": ref + "_B", "dx": pitch / 2, "dy": 0, "sx": 0.5, "mask": margin}])
    if planted:
        pair("U1", 8, 0.62, 0.0)        # pad_gap: copper 0.12 mm apart (< 0.15)
        pair("U2", 16, 0.75, 0.09)      # web: 0.25 mm apart, openings leave 0.07 mm (< 0.10)
        pair("U3", 24, 0.70, 0.12)      # no_dam: 0.20 mm apart, openings overlap
    else:
        pair("U1", 8, 0.80, 0.0)
        pair("U2", 16, 0.90, 0.05)
        pair("U3", 24, 1.00, 0.05)
    # one pad with a wide opening and a track of another net beside it
    b.footprint("U4", "PAD", 34, 10, [{"num": 1, "net": "U4_A", "dx": 0, "dy": 0, "sx": 1.0, "mask": 0.15 if planted else 0.0}])
    b.track("F.Cu", [(32, 10.65 if planted else 11.2), (36, 10.65 if planted else 11.2)], 0.1, "OTHER")   # 0.10 mm from the pad
    b.footprint("U5", "PAD", 42, 10, [{"num": 1, "net": "U5_A", "dx": 0, "dy": 0, "sx": 1.0, "mask": 0.05 if planted else 0.0}])
    b.track("F.Cu", [(40, 10.67 if planted else 11.2), (44, 10.67 if planted else 11.2)], 0.1, "OTHER2")  # 0.07 mm from the opening
    # a via in an SMD pad (planted) or beside it on a track
    b.footprint("U6", "PAD", 52, 10, [{"num": 1, "net": "GND", "dx": 0, "dy": 0, "sx": 1.0, "mask": 0.0}])
    if planted:
        b.via(52, 10, "GND", drill=0.3, size=0.5)
    else:
        b.track("F.Cu", [(52, 10), (52, 12)], 0.3, "GND")
        b.via(52, 12, "GND", drill=0.3, size=0.6)
    return b.save()


def drill_board(out, name="drill", planted=True):
    """Holes with a planted defect each, or none: a 0.1 mm via hole; a via ring of 0.03 mm; two holes
    0.12 mm apart wall to wall (0.42 mm centre to centre: noted, not failed); a via hole 0.12 mm from a
    track; a through-hole pad with a 0.1 mm ring; copper 0.1 mm from the board edge; two vias 0.18 mm
    apart centre to centre; two vias that overlap; a slot whose end is 0.25 mm from a track; two
    castellated holes too small (0.4 mm) and too close (0.48 mm edge to edge); copper 1 um beyond the edge clearance (marginal)."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    p = planted
    b.via(6, 6, "A", drill=0.1 if p else 0.3, size=0.4 if p else 0.6)
    b.via(10, 6, "B", drill=0.3, size=0.36 if p else 0.6)
    b.via(14, 6, "GND", drill=0.3, size=0.5)
    b.via(14.42 if p else 15.2, 6, "GND", drill=0.3, size=0.5)
    b.via(20, 6, "C", drill=0.3, size=0.45)
    x = 20.15 + (0.12 if p else 0.4) + 0.075
    b.track("F.Cu", [(x, 3), (x, 9)], 0.15, "D")
    b.footprint("J1", "PIN", 30, 10, [{"num": 1, "net": "E", "dx": 0, "dy": 0, "sx": 1.0 if p else 1.4, "kind": "pth", "drill": 0.8,
                                       "shape": "circle"}])
    y = 0.2 if p else 0.6
    b.track("F.Cu", [(25, y), (35, y)], 0.2, "F")
    # hole spacing judged centre to centre (the owner's reading of JLCPCB's 0.2 mm): 0.15 mm vias
    # 0.18 mm apart centre to centre fail; two 0.3 mm vias cutting into each other fail as such
    b.via(6, 12, "GND", drill=0.15, size=0.3)
    b.via(6.18 if p else 7.0, 12, "GND", drill=0.15, size=0.3)
    b.via(10, 12, "GND", drill=0.3, size=0.5)
    b.via(10.25 if p else 11.0, 12, "GND", drill=0.3, size=0.5)
    # a plated slot (0.6 x 1.6 mm, along y) with a track of another net 0.25 mm beyond the end of its
    # hole: a round hole of the slot's width at the pad centre would put the track 0.75 mm away
    b.footprint("J2", "SLOT", 15, 14, [{"num": 1, "net": "G", "dx": 0, "dy": 0, "sx": 1.0, "sy": 2.0, "kind": "pth", "drill": 0.6,
                                        "drill_y": 1.6}])
    yt = 14 + 0.8 + (0.25 if p else 0.6) + 0.075
    b.track("F.Cu", [(13.8, yt), (16.2, yt)], 0.15, "H")
    # castellated holes (plated holes the board edge cuts): 0.4 mm holes 0.4 mm apart edge to edge,
    # below JLCPCB's 0.5 mm for both
    for k in range(2):
        b.footprint(f"J{3 + k}", "CAST", 40, 8 + k * (0.88 if p else 1.4), [{"num": 1, "net": f"K{k}", "dx": 0, "dy": 0, "sx": 0.71 if p else 1.0,
                                                                             "kind": "pth", "drill": 0.4 if p else 0.6, "shape": "circle"}])
    # copper 1 um beyond the 0.2 mm edge clearance: inside the measuring slack, reported as marginal
    b.track("B.Cu", [(5, 0.301 if p else 0.6), (10, 0.301 if p else 0.6)], 0.2, "M")
    return b.save()


def chip_board(out, name="chips"):
    """Three 0402 capacitors on GND planes, across the belt (pads along y). C1: pad 1 on a thin track, pad 2
    on a short track to a via into the planes. C2: both pads on thin tracks (symmetric). C3: pad 1 in a
    pour, pad 2 on a thin track. A fiducial without a net, so that copper without a net is in the files."""
    b = Board(_p(out, name), layers=4, size=(60, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")

    def chip(ref, x, n1, n2):
        b.footprint(ref, "100n", x, 15, [
            {"num": 1, "net": n1, "dx": 0, "dy": -0.5, "sx": 0.6, "mask": 0.0},
            {"num": 2, "net": n2, "dx": 0, "dy": 0.5, "sx": 0.6, "mask": 0.0}], courtyard=(-0.6, -1.1, 0.6, 1.1), fpid=C0402)
    chip("C1", 12, "SIG1", "GND")
    b.track("F.Cu", [(12, 14.5), (12, 9)], 0.15, "SIG1")
    b.track("F.Cu", [(12, 15.5), (12, 16.3)], 0.3, "GND")
    b.via(12, 16.3, "GND")
    chip("C2", 30, "SIGA", "SIGB")
    b.track("F.Cu", [(30, 14.5), (30, 9)], 0.15, "SIGA")
    b.track("F.Cu", [(30, 15.5), (30, 21)], 0.15, "SIGB")
    chip("C3", 48, "PWR", "SIGC")
    b.zone("F.Cu", [(44, 9), (52, 9), (52, 14.8), (44, 14.8)], "PWR")
    b.track("F.Cu", [(48, 15.5), (48, 21)], 0.15, "SIGC")
    b.footprint("FID1", "Fiducial", 5, 5, [{"num": 1, "net": "", "dx": 0, "dy": 0, "sx": 1.0, "shape": "circle", "mask": 0.5}])
    return b.save()


def reflow_board(out, name="reflow"):
    """A 3 g part (U1, 5 mm tall) on the left, 0402 resistors next to it (R1) and far from it (R2), and a
    QFN with no body data (U2): its body is estimated from its fabrication outline; a QFN with KiCad's 3D model
    (U3): its body comes from the model; a connector with nothing (J9): left out and listed."""
    b = Board(_p(out, name), layers=4, size=(80, 40))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("U1", "HEAVY", 14, 20, [{"num": i + 1, "net": "GND", "dx": -4 + 8 * (i % 2), "dy": -4 + 8 * (i // 2), "sx": 1.5, "mask": 0.0}
                                       for i in range(4)], fields={"Mass": "3", "Height": "5"}, courtyard=(-6, -6, 6, 6))
    b.two_pin("R1", "10k", 23, 20, "N1", "N2", fpid=R0402, mask=0.0)
    b.two_pin("R2", "10k", 70, 20, "N3", "N4", fpid=R0402, mask=0.0)
    b.footprint("U2", "QFN", 45, 20, [{"num": i + 1, "net": "GND", "dx": -2 + 4 * (i % 2), "dy": -2 + 4 * (i // 2), "sx": 0.8, "mask": 0.0}
                                       for i in range(4)], fpid="Package_DFN_QFN:QFN-4_5x5mm_test", fab=(-2.5, -2.5, 2.5, 2.5),
                courtyard=(-3, -3, 3, 3))
    # U3: no body fields, but KiCad's 3D model of a 3 x 3 mm QFN-16: its body comes from the model
    b.footprint("U3", "QFN", 55, 10, [{"num": i + 1, "net": "GND", "dx": -1 + 2 * (i % 2), "dy": -1 + 2 * (i // 2), "sx": 0.5, "mask": 0.0}
                                       for i in range(4)], fpid="Package_DFN_QFN:QFN-16_3x3mm_test", courtyard=(-2, -2, 2, 2),
                model="${KICAD10_3DMODEL_DIR}/Package_DFN_QFN.3dshapes/QFN-16-1EP_3x3mm_P0.5mm_EP1.7x1.7mm.step")
    # J9: a connector with no body data, no model and no package class: left out and listed, not given a body
    b.footprint("J9", "CONN", 65, 30, [{"num": i + 1, "net": "GND", "dx": 1.27 * i, "dy": 0, "sx": 0.6, "sy": 1.5, "mask": 0.0}
                                       for i in range(4)], fpid="Connector:CONN_test", courtyard=(-1, -1.5, 5, 1.5))
    return b.save()


def parts_board(out, name="parts", planted=True):
    """Parts with a planted defect each, or none: a paste aperture too narrow for the stencil; an 0402
    footprint whose pads are 1.4 mm apart; two 0402 parts 0.1 mm apart; an IC with a 0.3 mm pin pitch;
    an 0201 and a part on the back (for the economic service); no fiducial."""
    b = Board(_p(out, name), layers=4, size=(60, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    p = planted
    b.footprint("U1", "IC", 8, 8, [{"num": i + 1, "net": f"P{i}", "dx": i * 1.5, "dy": 0, "sx": 0.14 if p else 0.3, "sy": 0.5, "mask": 0.0}
                                    for i in range(2)])
    b.two_pin("C1", "100n", 20, 8, "A1", "A2", pitch=1.9 if p else 1.0, pad=(0.5, 0.6), fpid=C0402, mask=0.0)
    b.two_pin("C2", "100n", 30, 8, "B1", "B2", fpid=C0402, mask=0.0)
    b.two_pin("C3", "100n", 31.7 if p else 32.5, 8, "B3", "B4", fpid=C0402, mask=0.0)
    pitch = 0.3 if p else 0.5
    b.footprint("U2", "IC8", 42, 8, [{"num": i + 1, "net": f"Q{i}", "dx": (i % 4) * pitch, "dy": 2.0 * (i // 4), "sx": 0.17, "sy": 0.8, "mask": 0.0}
                                      for i in range(8)], fpid="Package_SO:TSSOP-8_3x3mm")
    if p:
        b.two_pin("C4", "100n", 50, 20, "D1", "D2", pitch=0.5, pad=(0.28, 0.3), fpid="Capacitor_SMD:C_0201_0603Metric", mask=0.0)
        b.footprint("C5", "100n", 20, 20, [{"num": 1, "net": "E1", "dx": -0.5, "dy": 0, "sx": 0.6, "mask": 0.0},
                                           {"num": 2, "net": "E2", "dx": 0.5, "dy": 0, "sx": 0.6, "mask": 0.0}], side="B", fpid=C0402)
    else:
        b.footprint("FID1", "Fiducial", 5, 25, [{"num": 1, "net": "", "dx": 0, "dy": 0, "sx": 1.0, "shape": "circle", "mask": 0.5}])
    return b.save()


def custom_pad_board(out, name="custom"):
    """The pilot's U10 land pattern in miniature: a custom pad (0.2 mm anchor, 1.72 x 1.32 mm copper), a
    paste-only custom aperture (1.2 x 0.75 mm), a rectangular pad with a negative paste margin. Positive
    controls: a custom pad whose copper really is 0.2 x 0.2 mm (U2), and a paste-only custom aperture of
    0.2 x 0.2 mm (U3)."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("U1", "QFN", 10, 10, [
        {"num": 3, "net": "GND", "dx": 0, "dy": 0, "sx": 0.2, "sy": 0.2, "shape": "custom", "prims": [(-0.86, -0.66, 0.86, 0.66)], "mask": 0.0},
        {"num": "", "dx": 0, "dy": 2.5, "sx": 0.2, "sy": 0.2, "shape": "custom", "only": "paste", "prims": [(-0.6, -0.375, 0.6, 0.375)]},
        {"num": 1, "net": "A", "dx": -3, "dy": 0, "sx": 0.8, "sy": 0.4, "mask": 0.0, "paste_margin": -0.05}],
        fpid="Package_DFN_QFN:QFN-9_test", courtyard=(-4, -1.5, 1.5, 3.5))
    b.footprint("U2", "QFN", 25, 10, [
        {"num": 1, "net": "B", "dx": 0, "dy": 0, "sx": 0.2, "sy": 0.2, "shape": "custom", "prims": [(-0.1, -0.1, 0.1, 0.1)], "mask": 0.0}],
        fpid="Package_DFN_QFN:QFN-1_test", courtyard=(-1, -1, 1, 1))
    b.footprint("U3", "QFN", 32, 10, [
        {"num": 1, "net": "C", "dx": 0, "dy": 0, "sx": 1.0, "sy": 1.0, "mask": 0.0},
        {"num": "", "dx": 0, "dy": 0, "sx": 0.2, "sy": 0.2, "shape": "custom", "only": "paste", "prims": [(-0.1, -0.1, 0.1, 0.1)]}],
        fpid="Package_DFN_QFN:QFN-1b_test", courtyard=(-1, -1, 1, 1))
    return b.save()


def order_board(out, name="order", layers=6, ic_pitch=None, chips=("0402",), via_in_pad=True):
    """For the order options (plan phase 4): 0402-class chips (`chips` gives their EIA sizes), an IC with
    `ic_pitch` mm pin pitch if given, and a via in one chip pad when `via_in_pad`."""
    b = Board(_p(out, name), layers=layers, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    dims = {"01005": (0.4, 0.2, 0.2), "0201": (0.6, 0.3, 0.3), "0402": (1.0, 0.5, 0.5), "0603": (1.6, 0.8, 0.8)}
    lib = {"01005": "Capacitor_SMD:C_01005_0402Metric", "0201": "Capacitor_SMD:C_0201_0603Metric",
           "0402": C0402, "0603": "Capacitor_SMD:C_0603_1608Metric"}
    for k, code in enumerate(chips):
        L_, W_, _ = dims[code]
        b.two_pin(f"C{k + 1}", "100n", 6 + 5 * k, 6, f"N{k}", "GND", pitch=L_, pad=(L_ / 2, W_), fpid=lib[code], mask=0.0)
    if via_in_pad:
        L_ = dims[chips[0]][0]
        b.via(6 - L_ / 2, 6, "N0", drill=0.3, size=0.6)   # the pilot's vias in pads: 0.3 mm drill, 0.6 mm pad
    if ic_pitch:
        b.footprint("U1", "IC", 25, 12, [{"num": i + 1, "net": f"Q{i}", "dx": (i % 8) * ic_pitch, "dy": 2.0 * (i // 8),
                                           "sx": ic_pitch / 2, "sy": 0.8, "mask": 0.0} for i in range(16)],
                    fpid="Package_DFN_QFN:QFN-16_test", courtyard=(-0.6, -0.8, 8 * ic_pitch, 2.8))
    b.footprint("FID1", "Fiducial", 3, 17, [{"num": 1, "net": "", "dx": 0, "dy": 0, "sx": 1.0, "shape": "circle", "mask": 0.5}])
    return b.save()


def class_board(out, name="classes"):
    """Plan phase 5. C1: an 0402 whose pads are 1.05 mm apart (beyond the 1.0 mm body); C2: 0.95 mm (fine).
    U1: a part named 'XYZ_123' from KiCad's Package_DFN_QFN library; U2: 'MYPART' with 8 pads on two sides
    (classified by its pads); U3: a QFN-like part whose body (F.Fab, 6 x 6 mm) overhangs its pads by
    1 mm, with C3 0.6 mm from the body and 1.6 mm from the pads."""
    b = Board(_p(out, name), layers=4, size=(60, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.two_pin("C1", "100n", 6, 6, "A1", "A2", pitch=1.05 + 0.5, pad=(0.5, 0.5), fpid=C0402, mask=0.0)
    b.two_pin("C2", "100n", 12, 6, "B1", "B2", pitch=0.95 + 0.5, pad=(0.5, 0.5), fpid=C0402, mask=0.0)
    b.footprint("U1", "IC", 22, 6, [{"num": i + 1, "net": f"P{i}", "dx": (i % 4) * 0.5, "dy": 2.0 * (i // 4), "sx": 0.25, "sy": 0.6, "mask": 0.0}
                                     for i in range(8)], fpid="Package_DFN_QFN:XYZ_123", courtyard=(-0.5, -0.6, 2.0, 2.6))
    b.footprint("U2", "IC", 32, 6, [{"num": i + 1, "net": f"Q{i}", "dx": (i % 4) * 0.65, "dy": 3.0 * (i // 4), "sx": 0.35, "sy": 1.0, "mask": 0.0}
                                     for i in range(8)], fpid="MyLib:MYPART", courtyard=(-0.5, -0.8, 2.5, 3.8))
    pads = [{"num": k + 1, "net": f"R{k}", "dx": -2 + (k % 5), "dy": -2 + 4 * (k // 5), "sx": 0.3, "sy": 0.6, "mask": 0.0} for k in range(10)]
    b.footprint("U3", "IC", 45, 15, pads, fpid="Package_DFN_QFN:QFN-10_6x6mm", fab=(-3, -3, 3, 3), courtyard=(-3.2, -3.2, 3.2, 3.2))
    b.two_pin("C3", "100n", 45 + 3 + 0.6 + 0.75, 15, "S1", "S2", pitch=1.0, pad=(0.5, 0.5), fpid=C0402, mask=0.0)
    return b.save()


def reader_board(out, name="reader"):
    """Every shape the readers must agree on with KiCad: padstacks (front/inner/back and custom, rotated),
    oval, rounded, trapezoid, chamfered and round pads at odd angles, a custom pad, paste-only and
    mask-only pads, arc tracks, vias filled, capped and plugged, and a rounded board outline."""
    b = Board(_p(out, name), layers=4, size=(40, 20), corner_r=2.0)
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("J1", "STACK", 8, 6, [
        {"num": 1, "net": "A", "dx": 0, "dy": 0, "sx": 1.6, "sy": 1.6, "kind": "pth", "drill": 0.6, "rot": 30,
         "stack": {"mode": "front_inner_back", "layers": {"Inner": {"shape": "circle", "sx": 0.9},
                                                           "B.Cu": {"shape": "roundrect", "sx": 1.4, "sy": 1.2, "rratio": 0.25}}}},
        {"num": 2, "net": "B", "dx": 3, "dy": 0, "sx": 1.5, "sy": 1.5, "kind": "pth", "drill": 0.6, "shape": "circle",
         "stack": {"mode": "custom", "layers": {"In1.Cu": {"shape": "circle", "sx": 0.8}, "In2.Cu": {"shape": "oval", "sx": 1.3, "sy": 0.9},
                                                "B.Cu": {"shape": "rect", "sx": 1.2, "sy": 1.0}}}}],
        fpid="Connector:STACK_test")
    b.footprint("U2", "SHAPES", 22, 6, [
        {"num": 1, "net": "C", "dx": 0, "dy": 0, "sx": 1.2, "sy": 0.6, "shape": "oval", "rot": 30, "mask": 0.05},
        {"num": 2, "net": "D", "dx": 2.5, "dy": 0, "sx": 1.1, "sy": 0.7, "shape": "roundrect", "rratio": 0.3, "rot": 45, "mask": 0.05},
        {"num": 3, "net": "E", "dx": 5, "dy": 0, "sx": 1.0, "sy": 0.8, "shape": "trapezoid", "delta": (0.2, 0.0), "rot": 15, "mask": 0.05},
        {"num": 4, "net": "F", "dx": 7.5, "dy": 0, "sx": 1.0, "sy": 1.0, "shape": "chamfered_rect", "rratio": 0.0, "chamfer": (0.2, 1 | 4),
         "mask": 0.05},
        {"num": 9, "net": "F2", "dx": 7.5, "dy": 2.0, "sx": 0.5, "sy": 0.5, "shape": "chamfered_rect", "rratio": 0.5, "chamfer": (0.0, 1 | 4), "mask": 0.0},   # a net tie's pad: listed corners square, the rest round
        {"num": 10, "net": "F3", "dx": 9.0, "dy": 2.0, "sx": 0.8, "sy": 0.6, "shape": "chamfered_rect", "rratio": 0.25, "chamfer": (0.2, 2), "mask": 0.0, "rot": 30},
        {"num": 5, "net": "G", "dx": 10, "dy": 0, "sx": 0.9, "shape": "circle", "mask": 0.05},
        {"num": 6, "net": "H", "dx": 12.5, "dy": 0, "sx": 0.2, "sy": 0.2, "shape": "custom", "prims": [(-0.5, -0.3, 0.5, 0.3), (-0.1, -0.7, 0.1, 0.7)],
         "mask": 0.0},
        {"num": "", "dx": 12.5, "dy": 2.0, "sx": 0.6, "sy": 0.4, "only": "paste"},
        {"num": "", "dx": 15, "dy": 2.0, "sx": 0.8, "sy": 0.8, "only": "mask"}],
        fpid="Package_SO:SHAPES_test", courtyard=(-1, -1, 16, 3))
    b.arc("F.Cu", (5, 14), (8, 11.5), (11, 14), 0.2, "K")
    b.arc("B.Cu", (20, 15), (22, 13), (24, 15), 0.25, "L")
    b.via(30, 14, "K", fill=True, cap=True)
    b.via(32, 14, "L", plug=(True, False))
    b.via(34, 14, "K", fill=False)
    b.via(36, 14, "L")
    # graphics and text on copper (no net): a line, text turned 30 degrees, text on the back
    b.graphic_line("F.Cu", 30, 3, 36, 4, 0.2)
    b.text("F.Cu", "OPENPCBSI 1.0", 20, 17.5, size=1.0, thickness=0.15, angle=30)
    b.text("B.Cu", "REV C", 30, 9, size=1.2, thickness=0.2)
    # justified text: KiCad moves left- and right-justified stroke text inwards by its pen width / 1.52
    import pcbnew
    for k, (just, ang, bold) in enumerate((("left", 0, False), ("right", 90, True))):
        t = b.text("F.Cu", "Rev 1.0.1", 6 + 8 * k, 3.5, size=0.7, thickness=0.15, angle=ang)
        t.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT if just == "left" else pcbnew.GR_TEXT_H_ALIGN_RIGHT)
        t.SetBold(bold)
    tm = b.text("B.Cu", "MIRROR", 30, 15, size=0.8, thickness=0.15)
    tm.SetHorizJustify(pcbnew.GR_TEXT_H_ALIGN_LEFT)
    tm.SetMirrored(True)
    # two lines, top- and bottom-aligned (KiCad's line pitch is 1.61 x the height); a title-block variable
    for k, vj in enumerate((pcbnew.GR_TEXT_V_ALIGN_TOP, pcbnew.GR_TEXT_V_ALIGN_BOTTOM)):
        t2 = b.text("F.Cu", "Board\nRev. ${REVISION}", 22 + 8 * k, 3.0, size=0.6, thickness=0.12)
        t2.SetVertJustify(vj)
    tb = b.b.GetTitleBlock()
    tb.SetRevision("1.3.4")
    b.b.SetTitleBlock(tb)
    return b.save()


def limit_board(out, name="limit"):
    """Copper at exactly the hole-to-copper limit and 0.5 um inside it, for every kind of item: a straight
    track, an arc track and a rounded-rectangle pad turned 30 degrees (its corner arc) against vias
    (0.2 mm), and an inner-layer track against the end of a plated slot (0.3 mm). Vias of 0.3 mm holes on a 4-layer board; the passing places in row y = 5, the failing
    ones in row y = 12. Returns the board path; boards.LIMIT_CASES names each place."""
    b = Board(_p(out, name), layers=4, size=(50, 18))
    r = 0.15                                   # via hole radius
    for row, gap in ((5.0, 0.2), (12.0, 0.1995)):
        tag = "P" if gap == 0.2 else "F"
        # straight track, width 0.2: centreline at r + gap + 0.1 from the via centre
        b.via(5, row, f"V1{tag}", drill=0.3, size=0.45)
        x = 5 + r + gap + 0.1
        b.track("F.Cu", [(x, row - 2), (x, row + 2)], 0.2, f"T1{tag}")
        # arc track, width 0.2, centred on the via: radius r + gap + 0.1
        b.via(15, row, f"V2{tag}", drill=0.3, size=0.45)
        R = r + gap + 0.1
        b.arc("In1.Cu", (15 - R, row), (15, row - R), (15 + R, row), 0.2, f"T2{tag}")
        # rounded-rectangle pad (1.0 x 0.6, corner radius 0.15), turned 30 degrees, its corner arc
        # toward the via: the via sits on the corner's diagonal, r + gap + 0.15 from the corner centre
        import math
        a = math.radians(30)
        cxl, cyl = 0.5 - 0.15, 0.3 - 0.15          # corner centre in the pad frame
        px, py = 25.0, row
        ccx, ccy = px + cxl * math.cos(a) + cyl * math.sin(a), py - cxl * math.sin(a) + cyl * math.cos(a)
        dirx, diry = math.cos(a) * 0.7071 + math.sin(a) * 0.7071, -math.sin(a) * 0.7071 + math.cos(a) * 0.7071
        dd = r + gap + 0.15
        b.via(ccx + dd * dirx, ccy + dd * diry, f"V3{tag}", drill=0.3, size=0.45)
        b.footprint(f"U{tag}", "RR", px, py, [{"num": 1, "net": f"T3{tag}", "dx": 0, "dy": 0, "sx": 1.0, "sy": 0.6, "shape": "roundrect",
                                               "rratio": 0.25, "rot": 30}], fpid="Package_SO:RR_test")
        # plated slot 0.6 x 1.6 (along y) against an inner-layer track: a slot is a pad hole, whose inner
        # limit is 0.3 mm; the track's edge 0.3 mm (or 0.2995 mm) beyond the end of the slot
        b.footprint(f"J{tag}", "SLOT", 35, row, [{"num": 1, "net": f"S{tag}", "dx": 0, "dy": 0, "sx": 1.0, "sy": 2.0, "kind": "pth",
                                                  "drill": 0.6, "drill_y": 1.6}])
        yt = row + 0.8 + 0.3 + (gap - 0.2) + 0.1
        b.track("In2.Cu", [(34, yt), (36, yt)], 0.2, f"T4{tag}")
    return b.save()


def spacing_board(out, name="spacing"):
    """Spacing against the 0.09 mm multilayer limit: pairs of 0.1 mm parallel tracks at 0.090 (legal),
    0.088, 0.085 and 0.080 mm on F.Cu (nets A0/B0 ... A3/B3, x = 5, 10, 15, 20); a graphic line on F.Cu,
    not a track, 0.04 mm from track C (x = 25); a track with no net 0.04 mm from track D (x = 30); board
    text on B.Cu whose stroke edge is 0.04 mm from track E (y = 15); and the same three at 0.2 mm (legal)
    on the right half (x = 35, 40; y = 17)."""
    b = Board(_p(out, name), layers=4, size=(50, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    w = 0.1
    for k, gap in enumerate((0.090, 0.088, 0.085, 0.080)):
        x = 5 + 5 * k
        b.track("F.Cu", [(x, 3), (x, 9)], w, f"A{k}")
        b.track("F.Cu", [(x + w + gap, 3), (x + w + gap, 9)], w, f"B{k}")
    for x, gap, tag in ((25, 0.04, ""), (35, 0.2, "_ok")):
        b.track("F.Cu", [(x, 3), (x, 9)], w, f"C{tag}")
        b.graphic_line("F.Cu", x + w + gap, 3, x + w + gap, 9, w)            # 0.1 mm wide: its edge `gap` from C's
    for x, gap, tag in ((30, 0.04, ""), (40, 0.2, "_ok")):
        b.track("F.Cu", [(x, 3), (x, 9)], w, f"D{tag}")
        b.track("F.Cu", [(x + w + gap, 3), (x + w + gap, 9)], w, "")            # no net
    # text "I" (a vertical stroke 0.15 mm wide, centred on x) beside track E
    for x, gap, tag in ((10, 0.04, ""), (20, 0.2, "_ok")):
        b.text("B.Cu", "I", x, 15, size=1.0, thickness=0.15)
        b.track("B.Cu", [(x + 0.075 + gap + w / 2, 13), (x + 0.075 + gap + w / 2, 17)], w, f"E{tag}")
    return b.save()


# ---- the service, hole, silkscreen, edge, thermal-relief and assembler-table checks (#72-#78) -------------

def service_board(out, name="service"):
    """A 6-layer board 10 x 10 mm (below Sierra's Web PCB minimum of 12.7 mm), a blind via F.Cu-In1.Cu, and
    21 through-hole parts (the Web PCB assembles at most 20)."""
    b = Board(_p(out, name), layers=6, size=(10, 10))
    b.plane("In2.Cu", "GND")
    b.via(1.5, 1.5, "SIG", drill=0.2, size=0.45, kind="blind", top="F.Cu", bottom="In1.Cu")
    for k in range(21):
        x, y = 2.5 + 1.3 * (k % 6), 3.0 + 1.6 * (k // 6)
        b.footprint(f"R{k + 1}", "1k", x, y, [{"num": 1, "net": f"N{k}", "dx": 0, "dy": 0, "sx": 0.8, "kind": "pth", "drill": 0.4}],
                    fpid="Resistor_THT:R_test", ref_at="hide")
    return b.save()


def holes_board(out, name="holes", planted=True):
    """Hole rules: a via whose wall is 0.13 mm from the board edge; a via back-drilled from the bottom up to In1.Cu with a
    track of another net on In2.Cu whose edge is 0.42 mm from the via's centre (0.27 mm from the hole wall, 0.17 mm from a
    0.5 mm back drill); a 0.2 mm via through a 2.3 mm board (aspect ratio 11.5); a 0.155 mm microvia F.Cu-In1.Cu through
    0.12 mm of dielectric (0.77:1). Clean: all moved or opened out."""
    st = [("dielectric 1", "prepreg", 0.12, 4.2, 0.02), ("dielectric 2", "core", 1.95, 4.5, 0.02),
          ("dielectric 3", "prepreg", 0.12, 4.2, 0.02)]
    b = Board(_p(out, name), layers=4, size=(40, 20), stackup=st)
    p = planted
    # a via whose wall is 0.13 mm from the left edge (its pad's copper too close to the edge as well)
    b.via(0.28 if p else 1.5, 10, "A", drill=0.3, size=0.51)
    b.via(10, 10, "BD", drill=0.3, size=0.55, backdrill_bottom="In1.Cu")
    w = 0.15
    e = 0.42 if p else 0.6
    b.track("In2.Cu", [(9, 10 + e + w / 2), (11, 10 + e + w / 2)], w, "OTHER")
    b.via(20, 10, "AR", drill=0.2 if p else 0.25, size=0.5)
    b.via(30, 10, "MV", drill=0.155 if p else 0.2, size=0.45, kind="micro", top="F.Cu", bottom="In1.Cu")
    return b.save()


def silk_board(out, name="silk", planted=True):
    """Silkscreen: a 0.1 mm line; text 0.5 mm high; a line 0.05 mm from a pad's mask opening; a line across a via's hole.
    Clean: 0.2 mm lines, 1.2 mm text, all away from pads and holes."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    p = planted
    b.footprint("U1", "PAD", 20, 10, [{"num": 1, "net": "S1", "dx": 0, "dy": 0, "sx": 1.0, "sy": 1.0, "mask": 0.05}], ref_at="hide")
    b.graphic_line("F.SilkS", 3, 3, 10, 3, 0.1 if p else 0.2)
    b.text("F.SilkS", "TXT", 6, 15, size=0.5 if p else 1.2, thickness=0.15 if p else 0.2)
    gap = 0.05 if p else 0.5
    b.graphic_line("F.SilkS", 20.55 + gap + 0.1, 8, 20.55 + gap + 0.1, 12, 0.2)
    b.via(32, 10, "V1", drill=0.3, size=0.6)
    b.graphic_line("F.SilkS", 30, 10 if p else 13, 34, 10 if p else 13, 0.2)
    return b.save()


def edge_board(out, name="edge", planted=True):
    """Parts and fiducials near the board edge: an 0603 whose body is 1.0 mm from the edge (0.4 mm in its pads); a 1 mm
    fiducial with a 1 mm mask opening, 2.0 mm from the edge. Two vertical pin headers 1.5 mm apart; an SMD pad 0.1 mm
    from a via's hole wall. Clean: all moved away."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    p = planted
    y = 1.0 + 0.4 if p else 6.0
    b.footprint("C1", "1u", 10, y, [{"num": 1, "net": "E1", "dx": 0, "dy": -0.75, "sx": 0.9, "sy": 0.8, "mask": 0.0},
                                    {"num": 2, "net": "E2", "dx": 0, "dy": 0.75, "sx": 0.9, "sy": 0.8, "mask": 0.0}],
                fpid="Capacitor_SMD:C_0603_1608Metric", fab=(-0.4, -0.4, 0.4, 0.8 + 0.4), courtyard=(-0.7, -1.4, 0.7, 1.4), ref_at="hide")
    fy = 2.0 + 0.5 if p else 6.0
    b.footprint("FID1", "Fiducial", 20, fy, [{"num": 1, "net": "", "dx": 0, "dy": 0, "sx": 1.0, "shape": "circle",
                                              "mask": 0.0 if p else 0.5}], fpid="Fiducial:Fiducial_1mm", ref_at="hide")
    hx = 1.27
    for k, x0 in enumerate((28.0, 28.0 + 2.54 + 1.5 + 0.0 if p else 28.0 + 2.54 + 4.0)):
        b.footprint(f"J{k + 1}", "HDR", x0, 12, [{"num": n + 1, "net": f"H{k}{n}", "dx": 0, "dy": n * 2.54, "sx": 1.7, "kind": "pth", "drill": 1.0}
                                                 for n in range(2)], fpid="Connector_PinHeader_2.54mm:PinHeader_1x02_P2.54mm_Vertical",
                    fab=(-hx, -hx, hx, 2.54 + hx), courtyard=(-1.8, -1.8, 1.8, 4.3), ref_at="hide")
    b.footprint("U1", "PAD", 20, 14, [{"num": 1, "net": "P1", "dx": 0, "dy": 0, "sx": 1.0, "sy": 1.0, "mask": 0.0}], ref_at="hide")
    b.via(20 + 0.5 + 0.1 + 0.15 if p else 20 + 0.5 + 0.6 + 0.15, 14, "VV", drill=0.3, size=0.45)
    return b.save()


def thermal_board(out, name="thermal_relief"):
    """A through-hole pad (1.8 mm, 1.0 mm drill) on GND joined to In1.Cu by thermal spokes and to In2.Cu solid."""
    b = Board(_p(out, name), layers=4, size=(30, 20))
    b.plane("In1.Cu", "GND", connect="thermal")
    b.plane("In2.Cu", "GND", connect="full")
    b.footprint("J1", "PIN", 15, 10, [{"num": 1, "net": "GND", "dx": 0, "dy": 0, "sx": 1.8, "kind": "pth", "drill": 1.0, "shape": "circle"}],
                fpid="Connector_Pin:Pin_1", ref_at="hide")
    return b.save()


def thermal_rail_board(out, name="thermal_rail", connect="thermal"):
    """2 layers; a +28V pour on F.Cu joined to every pad by `connect` (thermal spokes or solid), GND on B.Cu.
    Entry J1 (through-hole pin) at one end, load U1 (two SMD pads) at the other, no tracks: the pour is the only
    copper between them. Known answer: J1 and U1 are connected (KiCad connects through the spokes), and the drop
    with spokes is at least the drop with solid joins, by little more than the spokes' own resistance."""
    b = Board(_p(out, name), layers=2, size=(40, 20))
    b.plane("F.Cu", "+28V", connect=connect)
    b.plane("B.Cu", "GND", connect=connect)
    b.footprint("J1", "Conn_01x02", 4, 10, [
        {"num": 1, "net": "+28V", "dx": 0, "dy": -1.27, "sx": 1.7, "kind": "pth", "drill": 1.0},
        {"num": 2, "net": "GND", "dx": 0, "dy": 1.27, "sx": 1.7, "kind": "pth", "drill": 1.0}])
    b.footprint("U1", "LOAD", 34, 10, [{"num": 1, "net": "+28V", "dx": 0, "dy": -1.5, "sx": 1.5, "sy": 1.5},
                                       {"num": 2, "net": "+28V", "dx": 0, "dy": 1.5, "sx": 1.5, "sy": 1.5}])
    return b.save()


def netted_shape_board(out, name="netted_shape"):
    """A copper graphic polygon that carries a net, as KiCad 10 writes one: SIG1 runs on F.Cu from (5, 14) to
    (35, 14) and its east end lands in a filled F.Cu polygon on SIG1. Known answer: the polygon is SIG1 copper,
    and only the west end of the track dangles (KiCad connects the track to the netted polygon)."""
    p = planeless(out, name)
    s = open(p).read()
    poly = ('\t(gr_poly\n\t\t(pts (xy 34 13) (xy 36 13) (xy 36 15) (xy 34 15))\n\t\t(stroke (width 0) (type solid))\n'
            '\t\t(fill yes)\n\t\t(layer "F.Cu")\n\t\t(net "SIG1")\n\t\t(uuid "5e1f0000-0000-4000-8000-000000000001")\n\t)\n')
    k = s.rindex("\t(embedded_fonts")
    open(p, "w").write(s[:k] + poly + s[k:])
    return p


def footprint_thermal_vias_board(out, name="fp_thermal_vias"):
    """U1 has a 3 x 3 mm SMD exposed pad (9) on GND and four plated through-hole pads, also numbered 9 and on GND,
    inside it: the footprint's own thermal vias. No board via. Known answer: four vias in the pad."""
    b = Board(_p(out, name), layers=4, size=(30, 20))
    b.plane("In1.Cu", "GND")
    pads = [{"num": 9, "net": "GND", "dx": 0, "dy": 0, "sx": 3.0, "sy": 3.0}]
    pads += [{"num": 9, "net": "GND", "dx": dx, "dy": dy, "sx": 0.6, "kind": "pth", "drill": 0.3, "shape": "circle"}
             for dx in (-0.75, 0.75) for dy in (-0.75, 0.75)]
    pads += [{"num": k + 1, "net": "SIG%d" % k, "dx": -2.5, "dy": -1.5 + k, "sx": 0.6, "sy": 0.4} for k in range(4)]
    b.footprint("U1", "PWR_IC", 15, 10, pads, courtyard=(-3.2, -2.2, 3.2, 2.2))
    # U2: no exposed pad; its largest GND pad is a 0.2 x 0.6 mm pin beside 1.05 x 0.4 mm power pins
    mux = [{"num": n, "net": net, "dx": dx, "dy": -0.7, "sx": 0.4, "sy": 1.05} for n, net, dx in ((1, "VOUT", 0.35), (2, "VIN", -0.35))]
    mux += [{"num": n, "net": "GND", "dx": -1.0, "dy": dy, "sx": 0.6, "sy": 0.2} for n, dy in ((3, 0.0), (4, 0.5))]
    b.footprint("U2", "MUX", 24, 10, mux, courtyard=(-1.6, -1.6, 1.6, 1.6))
    return b.save()


def layout_quality_board(out, name="lq", variant="ref"):
    """One small 2-layer design with a known answer for every layout-quality measure. Three layouts of it:
    `ref`, `worse` (C2 and the crystal moved away from U1, the rest unchanged) and `unfinished` (ref without XO's
    tracks). A GND pour fills B.Cu except a notch (x 18-28, y 24-40) under the SIGB track. Writes
    <board>.expected.json with the figures the construction gives.
      U1  8 pads: 1 +3V3 power_in (5, 13.5), 2 GND, 3 SIG2, 4 XI (5, 16.5), 5 XO (15, 16.5), 6 SIG, 7 +3V3 input
          (an enable tied to the rail: not a supply pin), 8 +3V3 power_in (15, 13.5)
      C1  +3V3 pad 1.5 mm from pin 1, its GND pad 1 mm from a ground via: loop 2.5 mm, wired directly
      C2  ref: the same beside pin 8 (loop 2.5 mm) but joined to it by an 18.5 mm detour (not wired directly);
          worse: 12.59 mm from pin 8, so C1 is pin 8's nearest (loop 11.5 + 1 = 12.5 mm), wired directly by C2
      Y1  crystal on XI / XO: 7.11 mm from U1 (worse: 18.07 mm); XI runs 0.5 mm (centres) beside a SIG track for 4 mm
      U3  buck: VIN pin 1.5 mm from C5, C5's GND pad 2.69 mm from U3's GND pin: input loop 4.19 mm; SW track
          2 x 1 mm (2.79 mm2 of copper) to L1; C6, C7 on +5V"""
    import json
    import math
    b = Board(_p(out, name), layers=2, size=(50, 40))
    b.zone("B.Cu", [(0, 0), (50, 0), (50, 40), (28, 40), (28, 24), (18, 24), (18, 40), (0, 40)], "GND")
    sig = []                                           # (net, points, width): the signal tracks, for the share

    def tr(pts, w, net, signal=True):
        b.track("F.Cu", pts, w, net)
        if signal:
            sig.append((net, pts, w))

    def via(x, y):
        b.via(x, y, "GND", drill=0.3, size=0.6)
    u1 = [(1, "+3V3", -5, -1.5, "power_in"), (2, "GND", -5, -0.5, "power_in"), (3, "SIG2", -5, 0.5, "passive"),
          (4, "XI", -5, 1.5, "input"), (5, "XO", 5, 1.5, "output"), (6, "SIG", 5, 0.5, "passive"),
          (7, "+3V3", 5, -0.5, "input"), (8, "+3V3", 5, -1.5, "power_in")]
    b.footprint("U1", "MCU", 10, 15, [{"num": n, "net": net, "dx": dx, "dy": dy, "sx": 0.6, "sy": 0.4, "pintype": t}
                                      for n, net, dx, dy, t in u1], courtyard=(-5.6, -2.2, 5.6, 2.2))
    tr([(15, 13.5), (15, 14.5)], 0.25, "+3V3")         # pin 7 (enable) to pin 8
    b.two_pin("C1", "100n", 3.0, 13.5, "GND", "+3V3")  # GND (2.5, 13.5), +3V3 (3.5, 13.5)
    tr([(5, 13.5), (3.5, 13.5)], 0.25, "+3V3")
    tr([(2.5, 13.5), (2.5, 12.5)], 0.25, "GND", False)
    via(2.5, 12.5)
    tr([(5, 14.5), (3.8, 14.5)], 0.25, "GND", False)   # U1 pin 2 to its via
    via(3.8, 14.5)
    tr([(3.5, 13.5), (3.5, 3), (16.5, 3), (16.5, 5 if variant != "worse" else 13.5)], 0.25, "+3V3")   # C1 to C2's side
    if variant == "worse":
        b.two_pin("C2", "100n", 17.0, 26.0, "+3V3", "GND")       # +3V3 (16.5, 26), GND (17.5, 26)
        tr([(15, 13.5), (16.5, 13.5), (16.5, 26)], 0.25, "+3V3")
        tr([(17.5, 26), (17.5, 27)], 0.25, "GND", False)
        via(17.5, 27)
        u1_loop, yy = 11.5 + 1.0, 34.0
    else:
        b.two_pin("C2", "100n", 17.0, 13.5, "+3V3", "GND")       # +3V3 (16.5, 13.5), GND (17.5, 13.5)
        tr([(15, 13.5), (15, 5), (16.5, 5), (16.5, 13.5)], 0.25, "+3V3")   # the detour
        tr([(17.5, 13.5), (17.5, 12.5)], 0.25, "GND", False)
        via(17.5, 12.5)
        u1_loop, yy = 2.5, 22.0
    # crystal: XI from pin 4 down x = 5, XO from pin 5 down x = 15; Y1's pads at (9.5, yy) and (10.5, yy)
    b.two_pin("Y1", "16MHz", 10.0, yy, "XI", "XO")
    tr([(5, 16.5), (5, yy), (9.5, yy)], 0.2, "XI")
    if variant != "unfinished":
        tr([(15, 16.5), (15, yy), (10.5, yy)], 0.2, "XO")
    b.track("F.Cu", [(4.5, 17.5), (4.5, 21.5)], 0.2, "SIG")    # beside XI (one pad on SIG: not a signal net here)
    # buck converter
    u3 = [(1, "VIN", -1.5, -1), (2, "GND", -1.5, 0), (3, "SW", 1.5, -1), (4, "FB", 1.5, 0), (5, "VIN", -1.5, 1),
          (6, "BOOT", 1.5, 1)]
    b.footprint("U3", "BUCK", 40, 10, [{"num": n, "net": net, "dx": dx, "dy": dy, "sx": 0.6, "sy": 0.4} for n, net, dx, dy in u3],
                courtyard=(-2.1, -1.6, 2.1, 1.6))
    b.two_pin("C5", "10u", 36.5, 9.0, "GND", "VIN")    # GND (36, 9), VIN (37, 9)
    b.footprint("J1", "VIN", 37.0, 7.2, [{"num": 1, "net": "VIN", "dx": 0, "dy": 0, "sx": 0.6, "sy": 0.6}])
    tr([(38.5, 9), (37, 9)], 0.25, "VIN")
    tr([(38.5, 11), (37, 11), (37, 9)], 0.25, "VIN")
    tr([(37, 7.2), (37, 9)], 0.25, "VIN")
    tr([(36, 9), (36, 8)], 0.25, "GND", False)
    via(36, 8)
    tr([(38.5, 10), (39.6, 10)], 0.25, "GND", False)
    via(39.6, 10)
    b.two_pin("L1", "4u7", 44.0, 9.0, "SW", "+5V")     # SW (43.5, 9), +5V (44.5, 9)
    tr([(41.5, 9), (43.5, 9)], 1.0, "SW")
    b.two_pin("C6", "22u", 47.0, 9.0, "+5V", "GND")
    b.two_pin("C7", "22u", 47.0, 11.0, "+5V", "GND")
    tr([(44.5, 9), (46.5, 9)], 0.25, "+5V")
    tr([(46.5, 9), (46.5, 11)], 0.25, "+5V")
    for y in (9, 11):
        tr([(47.5, y), (48.5, y)], 0.25, "GND", False)
        via(48.5, y)
    # SIGB over the notch: the only signal copper with no plane under it
    for ref, x in (("TP1", 20.0), ("TP2", 26.0)):
        b.footprint(ref, "TP", x, 30.0, [{"num": 1, "net": "SIGB", "dx": 0, "dy": 0, "sx": 0.8, "sy": 0.8}])
    tr([(20, 30), (26, 30)], 0.2, "SIGB")
    path = b.save()
    seg = [(net, math.hypot(x2 - x1, y2 - y1) * w) for net, pts, w in sig for (x1, y1), (x2, y2) in zip(pts, pts[1:])]
    total = sum(a for _, a in seg)
    bare = sum(a for net, a in seg if net == "SIGB")
    exp = {"decap_U1": u1_loop, "decap_U3_VIN": 3.5, "hot_loop": 1.5 + math.hypot(2.5, 1.0),
           "switch_area": 2.0 + math.pi * 0.25, "crystal": math.hypot(4.5, yy - 16.5),
           "xi_length": (yy - 16.5) + 4.5, "ground_share": (total - bare) / total,
           "c2_wired": variant == "worse"}
    json.dump(exp, open(path + ".expected.json", "w"), indent=1)
    return path


def cutout_board(out, name="cutout"):
    """A 40 x 30 mm board with a 16 x 14 mm cut-out over its centre (as a module that sits in the board), one
    part beside it and no tracks. Known answer: one outline polygon with two rings, 1200 - 224 = 976 mm2."""
    b = Board(_p(out, name), layers=4, size=(40, 30))
    b.outline([(12, 8), (28, 8), (28, 22), (12, 22)])
    b.two_pin("C1", "100n", 6.0, 15.0, "GND", "+3V3")
    return b.save()


def pad_shapes_board(out, name="pad_shapes"):
    """U1: a rectangle 1.2 x 0.8, a rounded rectangle 1.4 x 0.9, an oval 1.5 x 1.0 and a 1.7 mm round through-hole
    pad, whose inscribed discs are min(w, h) exactly, and an L-shaped custom pad (two 2.0 x 0.6 arms) whose disc is
    smaller than its 2.0 x 2.0 extent. J1..J30: 40 round 1.7 mm through-hole pads each (1,200 pads)."""
    b = Board(_p(out, name), layers=2, size=(110, 60))
    b.footprint("U1", "SHAPES", 10, 10, [
        {"num": 1, "net": "A", "dx": -6, "dy": 0, "sx": 1.2, "sy": 0.8, "shape": "rect"},
        {"num": 2, "net": "B", "dx": -3, "dy": 0, "sx": 1.4, "sy": 0.9, "shape": "roundrect"},
        {"num": 3, "net": "C", "dx": 0, "dy": 0, "sx": 1.5, "sy": 1.0, "shape": "oval"},
        {"num": 4, "net": "D", "dx": 3, "dy": 0, "sx": 1.7, "sy": 1.7, "shape": "circle", "kind": "pth", "drill": 1.0},
        {"num": 5, "net": "E", "dx": 7, "dy": 0, "sx": 0.6, "sy": 0.6, "shape": "custom",
         "prims": [(-1.0, -1.0, 1.0, -0.4), (-1.0, -1.0, -0.4, 1.0)]}])
    for k in range(30):
        x, y = 20 + (k % 6) * 15, 8 + (k // 6) * 10
        b.footprint(f"J{k + 1}", "HDR", x, y, [{"num": n + 1, "net": f"N{k}_{n}", "dx": (n % 8) * 1.8 - 6.3,
                                                "dy": (n // 8) * 1.8 - 3.6, "sx": 1.7, "sy": 1.7, "shape": "circle",
                                                "kind": "pth", "drill": 1.0} for n in range(40)])
    return b.save()


def adi_test_board(out, w, h, vias=True):
    """ADI's uModule thermal test board as its datasheets describe it: 95 x 76 mm, 1.6 mm, four layers, 2 oz outer
    and 1 oz inner copper. Every layer is a plane (ADI's demo boards are copper on all layers); the module at the
    centre is one pad of its package size (w x h mm); with `vias`, a 1.27 mm grid of 0.3 mm vias under it."""
    name = f"adi_{w:g}x{h:g}" + ("" if vias else "_novias")
    b = Board(_p(out, name), layers=4, size=(95, 76), copper={"F.Cu": 0.070, "B.Cu": 0.070, "In1.Cu": 0.035, "In2.Cu": 0.035})
    for lay in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu"):
        b.plane(lay, "GND", margin=0.3)
    cx, cy = 47.5, 38.0
    b.footprint("U1", "MODULE", cx, cy, [{"num": 1, "net": "GND", "dx": 0, "dy": 0, "sx": w, "sy": h}],
                courtyard=(-w / 2, -h / 2, w / 2, h / 2))
    if vias:
        nx, ny = int(w / 1.27), int(h / 1.27)
        for i in range(nx):
            for j in range(ny):
                b.via(cx - (nx - 1) * 0.635 + i * 1.27, cy - (ny - 1) * 0.635 + j * 1.27, "GND", drill=0.3, size=0.6)
    return b.save()


def regulators_board(out, name="regs"):
    """Rail voltages the board itself gives (feedback dividers, fixed-output parts) and one only a schematic gives.
      U1 TPS54360 (Vref 0.8 V) -> SW_A -> L1 -> VOUT_A, divider R1 31.6k / R2 10k: 3.328 V; load U10
      U2 AMS1117-3.3 (fixed) +12V -> VCC_IO: 3.3 V; load U11
      U3 TPS54360 -> SW_B -> L2 -> +5V with the same divider: the name says 5 V, the divider 3.328 V; load U12
      U4 XYZ123 (in no table) +12V -> VDD_AUX: no voltage on the board; load U13"""
    b = Board(_p(out, name), layers=4, size=(80, 40))
    b.plane("In1.Cu", "GND")
    b.footprint("J2", "Conn_01x02", 3, 20, [
        {"num": 1, "net": "+12V", "dx": 0, "dy": -1.27, "sx": 1.7, "kind": "pth", "drill": 1.0},
        {"num": 2, "net": "GND", "dx": 0, "dy": 1.27, "sx": 1.7, "kind": "pth", "drill": 1.0}], fpid="Connector:Conn_01x02")

    def ic(ref, value, x, y, pins):
        b.footprint(ref, value, x, y, [{"num": i + 1, "net": net, "dx": -1.5 + i, "dy": 1.2, "sx": 0.5, "sy": 0.8, "func": fn,
                                       "pintype": "power_in" if fn in ("VIN", "GND", "VDD") else "power_out" if fn in ("SW", "VOUT") else "input"}
                                      for i, (net, fn) in enumerate(pins)], courtyard=(-2.2, -1.8, 2.2, 1.8))

    def two(ref, value, x, y, a, c):
        b.footprint(ref, value, x, y, [{"num": 1, "net": a, "dx": -0.5, "dy": 0, "sx": 0.6, "sy": 0.6},
                                       {"num": 2, "net": c, "dx": 0.5, "dy": 0, "sx": 0.6, "sy": 0.6}],
                    fpid="Resistor_SMD:R_0402_1005Metric" if ref.startswith("R") else
                    "Capacitor_SMD:C_0402_1005Metric" if ref.startswith("C") else "Inductor_SMD:L_1210_3225Metric")

    for k, (sw, fb, outn, y) in enumerate((("SW_A", "FB_A", "VOUT_A", 8), ("SW_B", "FB_B", "+5V", 30))):
        u, l, rt, rb, c, ld = (f"U{1 + 2 * k}", f"L{1 + k}", f"R{1 + 2 * k}", f"R{2 + 2 * k}", f"C{1 + k}", f"U{10 + 2 * k}")
        ic(u, "TPS54360BDDAR", 12, y, [("+12V", "VIN"), ("GND", "GND"), (sw, "SW"), (fb, "VFB")])
        two(l, "4.7uH", 20, y, sw, outn)
        two(rt, "31.6k", 26, y - 3, outn, fb)
        two(rb, "10k", 30, y - 3, fb, "GND")
        two(c, "22u", 26, y + 3, outn, "GND")
        ic(ld, "MCU", 36, y, [(outn, "VDD"), ("GND", "GND"), (outn, "VDD"), ("SIG%d" % k, "IO")])
    ic("U2", "AMS1117-3.3", 50, 8, [("+12V", "VIN"), ("GND", "GND"), ("VCC_IO", "VOUT")])
    two("C3", "10u", 56, 11, "VCC_IO", "GND")
    ic("U11", "MCU", 62, 8, [("VCC_IO", "VDD"), ("GND", "GND"), ("VCC_IO", "VDD"), ("SIG2", "IO")])
    ic("U4", "XYZ123", 50, 30, [("+12V", "VIN"), ("GND", "GND"), ("VDD_AUX", "VOUT")])
    two("C4", "10u", 56, 33, "VDD_AUX", "GND")
    two("C5", "10u", 58, 33, "VDD_AUX", "GND")
    ic("U13", "MCU", 62, 30, [("VDD_AUX", "VDD"), ("GND", "GND"), ("VDD_AUX", "VDD"), ("SIG3", "IO")])
    return b.save()


def plane_pair_board(out, name="cavity", w=60.0, h=40.0):
    """A w x h mm four-layer board: GND on In1, +3V3 on In2 (one 1.13 mm core between them), a source U1 and a load
    U2 at opposite corners joined to the planes by vias, no capacitors. Its plane resonances are the rectangular
    cavity's modes."""
    b = Board(_p(out, name), layers=4, size=(w, h))
    b.plane("In1.Cu", "GND", margin=0.3)
    b.plane("In2.Cu", "+3V3", margin=0.3)
    for ref, x, y in (("U1", 5.0, 5.0), ("U2", w - 5.0, h - 5.0)):
        b.footprint(ref, "IC", x, y, [{"num": 1, "net": "+3V3", "dx": -0.6, "dy": 0, "sx": 0.6, "sy": 0.6},
                                      {"num": 2, "net": "GND", "dx": 0.6, "dy": 0, "sx": 0.6, "sy": 0.6}],
                    courtyard=(-1.2, -0.8, 1.2, 0.8))
        b.via(x - 0.6, y + 1.2, "+3V3")
        b.track("F.Cu", [(x - 0.6, y), (x - 0.6, y + 1.2)], 0.3, "+3V3")
        b.via(x + 0.6, y + 1.2, "GND")
        b.track("F.Cu", [(x + 0.6, y), (x + 0.6, y + 1.2)], 0.3, "GND")
    return b.save()


KICAD6_BOARD = """(kicad_pcb (version 20221018) (generator pcbnew)
  (general (thickness 1.6))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (36 "B.SilkS" user "B.Silkscreen")
    (37 "F.SilkS" user "F.Silkscreen")
    (38 "B.Mask" user)
    (39 "F.Mask" user)
    (34 "B.Paste" user)
    (35 "F.Paste" user)
    (44 "Edge.Cuts" user)
    (49 "F.Fab" user)
  )
  (setup (pad_to_mask_clearance 0))
  (net 0 "")
  (net 1 "+1V8")
  (net 2 "GND")
{fps}
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
)
"""
KICAD6_FP = """  (footprint "Capacitor_SMD:C_0402_1005Metric" (layer "F.Cu") (at {x} 10)
    (fp_text reference "{ref}" (at 0 -1.2) (layer "F.SilkS") (effects (font (size 1 1) (thickness 0.15))))
    (fp_text value "{value}" (at 0 1.2) (layer "F.Fab") (effects (font (size 1 1) (thickness 0.15))))
    (pad "1" smd roundrect (at -0.48 0) (size 0.56 0.62) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25) (net 1 "+1V8"))
    (pad "2" smd roundrect (at 0.48 0) (size 0.56 0.62) (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25) (net 2 "GND"))
  )"""


def kicad6_board(out, name="kicad6"):
    """A board in the KiCad 6 file format (version 20221018): references and values as `fp_text`, values in
    Antmicro's library-name style (C_47u_0805 ...). Known answer: the parts' references and values."""
    parts = [("C1", "C_47u_0805"), ("C2", "C_10u_25V_0603"), ("C3", "100n"), ("C4", "C_0603")]
    p = _p(out, name)
    with open(p, "w") as f:
        f.write(KICAD6_BOARD.replace("{fps}", "\n".join(KICAD6_FP.format(x=5 + 6 * i, ref=r, value=v)
                                                        for i, (r, v) in enumerate(parts))))
    return p, parts


def som_board(out, name="som"):
    """A module carrier's 5 V input, shaped like a Kria carrier: buck U1 (TPS565208, pin functions with a pin-number
    suffix as some symbols have: SW_2, VIN_3) -> switch node SW_5V -> inductor L1 (3.3 uH) -> +5V_SOM -> the
    Samtec ADM6 socket J1 (six pads on +5V_SOM), with a voltage supervisor U3 (TPS3840) and C1 on the rail.
    Known answer: one rail +5V_SOM from L1 (switch node not a rail, U3 not a regulator), its load J1 in the
    connector library (1.4 nH per contact / 6 pads)."""
    b = Board(_p(out, name), layers=4, size=(40, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.footprint("J2", "Conn_01x02", 3, 10, [
        {"num": 1, "net": "+12V", "dx": 0, "dy": -1.27, "sx": 1.7, "kind": "pth", "drill": 1.0},
        {"num": 2, "net": "GND", "dx": 0, "dy": 1.27, "sx": 1.7, "kind": "pth", "drill": 1.0}], fpid="Connector:Conn_01x02")
    b.footprint("U1", "TPS565208DDCR", 9, 10, [
        {"num": 1, "net": "GND", "dx": -0.95, "dy": 1.2, "sx": 0.6, "func": "GND_1", "pintype": "power_in"},
        {"num": 2, "net": "SW_5V", "dx": 0, "dy": 1.2, "sx": 0.6, "func": "SW_2", "pintype": "power_out"},
        {"num": 3, "net": "+12V", "dx": 0.95, "dy": 1.2, "sx": 0.6, "func": "VIN_3", "pintype": "power_in"},
        {"num": 4, "net": "FB", "dx": 0.95, "dy": -1.2, "sx": 0.6, "func": "VFB_4", "pintype": "input"}],
        courtyard=(-1.8, -1.8, 1.8, 1.8), fpid="Package_TO_SOT_SMD:SOT-23-6")
    b.footprint("L1", "3.3uH", 15, 12, [
        {"num": 1, "net": "SW_5V", "dx": -1.5, "dy": 0, "sx": 1.2, "sy": 2.0},
        {"num": 2, "net": "+5V_SOM", "dx": 1.5, "dy": 0, "sx": 1.2, "sy": 2.0}], fpid="Inductor_SMD:L_1210_3225Metric")
    b.footprint("C1", "10u", 20, 9, [
        {"num": 1, "net": "+5V_SOM", "dx": -0.48, "dy": 0, "sx": 0.56, "sy": 0.62},
        {"num": 2, "net": "GND", "dx": 0.48, "dy": 0, "sx": 0.56, "sy": 0.62}], fpid="Capacitor_SMD:C_0402_1005Metric")
    b.footprint("U3", "TPS3840DL41DBVRQ1", 22, 18, [
        {"num": 1, "net": "RST_L", "dx": -0.95, "dy": 1.2, "sx": 0.6, "func": "~{RESET}_1", "pintype": "output"},
        {"num": 2, "net": "+5V_SOM", "dx": 0, "dy": 1.2, "sx": 0.6, "func": "VDD_2", "pintype": "power_in"},
        {"num": 3, "net": "GND", "dx": 0.95, "dy": 1.2, "sx": 0.6, "func": "GND_3", "pintype": "power_in"}],
        courtyard=(-1.8, -1.8, 1.8, 1.8), fpid="Package_TO_SOT_SMD:SOT-23-5")
    pads = [{"num": i + 1, "net": "+5V_SOM", "dx": -1.6 + 0.635 * i, "dy": -0.6, "sx": 0.35, "sy": 0.8} for i in range(6)]
    pads += [{"num": i + 7, "net": "GND", "dx": -1.6 + 0.635 * i, "dy": 0.6, "sx": 0.35, "sy": 0.8} for i in range(6)]
    b.footprint("J1", "K26_SOM240_1", 30, 10, pads, courtyard=(-3, -2, 3, 2), fpid="kria-carrier:Samtec_ADM6-60-01.5-L-4-2-A")
    b.track("F.Cu", [(3, 8.73), (9.95, 8.73), (9.95, 11.2)], 0.5, "+12V")
    b.track("F.Cu", [(9, 11.2), (9, 12), (13.5, 12)], 0.5, "SW_5V")
    b.track("F.Cu", [(16.5, 12), (19.52, 12), (19.52, 9)], 0.5, "+5V_SOM")
    b.track("F.Cu", [(19.52, 12), (22, 12), (22, 19.2)], 0.3, "+5V_SOM")
    b.track("F.Cu", [(19.52, 9.4), (28.4 + 0.635 * 5, 9.4)], 0.3, "+5V_SOM")   # along J1's six +5V_SOM pads
    for (x, y) in ((8.05, 11.2), (20.48, 9), (22.95, 19.2), (3, 11.27)) + tuple((28.4 + 0.635 * i, 10.6) for i in range(6)):
        b.via(x, y + 0.8, "GND")
        b.track("F.Cu", [(x, y), (x, y + 0.8)], 0.25, "GND")
    return b.save()


def own_via_board(out, name="own_via"):
    """LANE1 on F.Cu from x = 5 to its own via at (20, 10), then on B.Cu to x = 35, over GND planes on In1
    and In2. Known answer: the own via's clearance hole is no fail; another net's via N1 at (19.35, 10.35) has a
    hole that merges with it and reaches under the centre line between x ~19.1 and the own hole (a fail);
    a slot across In1 at x = 10-10.5 (a fail); via N3 at (14, 10.75) whose hole reaches only the side margin
    (a margin warning, not a fail)."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.slot("In1.Cu", 10.0, 0, 10.5, 20)
    b.track("F.Cu", [(5, 10), (20, 10)], 0.15, "LANE1")
    b.via(20, 10, "LANE1", drill=0.3, size=0.6)
    b.track("B.Cu", [(20, 10), (35, 10)], 0.15, "LANE1")
    b.via(19.35, 10.35, "N1", drill=0.2, size=0.45)
    b.via(14, 10.75, "N3", drill=0.3, size=0.6)
    for ref, x, lay in (("U1", 5, "F"), ("U2", 35, "B")):
        b.footprint(ref, "IC", x, 10, [{"num": 1, "net": "LANE1", "dx": 0, "dy": 0, "sx": 0.2}], side=lay)
    return b.save()


def connect_board(out, name="connect"):
    """+1V8 joins U3 (F.Cu) and U4 (B.Cu) only through its In2 plane, by two vias that end on F.Cu and B.Cu
    (an inner plane reached by a via's barrel, not its end layers); OPEN's two pads are not joined at all.
    Known answer, as KiCad's DRC finds: OPEN is the only incomplete net."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "+1V8")
    for ref, x, side, net in (("U3", 8, "F", "+1V8"), ("U4", 32, "B", "+1V8"), ("U5", 8, "F", "OPEN"), ("U6", 32, "F", "OPEN")):
        y = 6 if net == "+1V8" else 14
        b.footprint(ref, "IC", x, y, [{"num": 1, "net": net, "dx": 0, "dy": 0, "sx": 0.8}], side=side)
    b.track("F.Cu", [(8, 6), (10, 6)], 0.3, "+1V8")
    b.via(10, 6, "+1V8")
    b.track("B.Cu", [(30, 6), (32, 6)], 0.3, "+1V8")
    b.via(30, 6, "+1V8")
    return b.save()


def supply_gap_board(out, name="supply_gap"):
    """LANE1 changes from F.Cu (over GND on In1) to B.Cu (over the +3V3 plane on In2) through a via that sits in a
    3 x 3 mm gap of the +3V3 fill (no copper within 0.5 mm of it); a GND via 0.6 mm away joins In1. Known answer: In2
    is a supply layer (its only zone is +3V3), so the return via needs to join In1 only: no return_via fail."""
    b = Board(_p(out, name), layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "+3V3")
    b.slot("In2.Cu", 18.5, 8.5, 21.5, 11.5)
    b.track("F.Cu", [(5, 10), (20, 10)], 0.15, "LANE1")
    b.via(20, 10, "LANE1", drill=0.3, size=0.6)
    b.track("B.Cu", [(20, 10), (35, 10)], 0.15, "LANE1")
    b.via(20, 10.6, "GND", drill=0.3, size=0.45)
    for ref, x, side in (("U1", 5, "F"), ("U2", 35, "B")):
        b.footprint(ref, "IC", x, 10, [{"num": 1, "net": "LANE1", "dx": 0, "dy": 0, "sx": 0.2}], side=side)
    return b.save()


def stitched_supply_board(out, name="stitched_supply"):
    """Six layers, In2 a signal layer between In1 (GND plane) and In3 (+3V3 plane), In4 GND; 96 GND stitching vias
    whose pads on In3 make more than 2 % of In3 ground copper. Known answer: In3 has no ground zone, so In2's
    reference is In1 alone (by zone fills, not by via pads)."""
    b = Board(_p(out, name), layers=6, size=(40, 20))
    b.plane("In1.Cu", "GND")
    b.plane("In3.Cu", "+3V3")
    b.plane("In4.Cu", "GND")
    for i in range(16):
        for j in range(6):
            b.via(3 + 2.2 * i, 2.5 + 3 * j, "GND", drill=0.4, size=0.8)
    b.track("In2.Cu", [(5, 11.25), (35, 11.25)], 0.15, "LANE1")
    return b.save()


def two_class_board(out, name="two_class"):
    """Three pairs on F.Cu at w 0.12 / gap 0.15 over GND: LANE0_TX (class HS, 20 mm), USB1_D (class U, 5 mm), and
    USB0_D (class U) with only 0.6 mm in that geometry and 10 mm at w 0.2. Known answer: the 0.12 / 0.15 geometry is
    judged for HS on LANE0_TX and for U on USB1_D only (USB0_D's 0.6 mm is below 1 mm of its own)."""
    b = Board(_p(out, name), layers=4, size=(40, 30))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.pair("F.Cu", "LANE0_TX", 5, 25, 5, w=0.12, gap=0.15)
    b.pair("F.Cu", "USB1_D", 5, 10, 12, w=0.12, gap=0.15)
    b.pair("F.Cu", "USB0_D", 5, 5.6, 20, w=0.12, gap=0.15)
    b.pair("F.Cu", "USB0_D", 8, 18, 20, w=0.2, gap=0.15)
    return b.save()


def thieving_board(out, name="thieving"):
    """MF26: a 60 x 40 mm 4-layer board with a known answer for each density figure. In1.Cu and In2.Cu are GND
    planes. F.Cu: a GND pour over x 0.5-20 (dense), the 50-ohm net RF0 (0.2 mm, y = 20, x 30-55) alone in the
    empty part, an island of copper without a net (a 2 x 1 mm capsule centred at (40, 21.0): 0.4 mm from RF0's
    edge), a rule area (22-28, 2-8) and a non-plated hole of 3 mm at (25, 32). B.Cu: no copper (its largest empty
    circle has a radius of 20 mm, half the board's height). A config beside the board gives RF0 its class."""
    b = Board(_p(out, name), layers=4, size=(60, 40))
    b.plane("In1.Cu", "GND")
    b.plane("In2.Cu", "GND")
    b.zone("F.Cu", [(0.5, 0.5), (20, 0.5), (20, 39.5), (0.5, 39.5)], "GND")
    b.track("F.Cu", [(30, 20), (55, 20)], 0.2, "RF0")
    b.graphic_line("F.Cu", 39.5, 21.0, 40.5, 21.0, 1.0)
    b.rule_area(["F.Cu"], [(22, 2), (28, 2), (28, 8), (22, 8)])
    b.footprint("H1", "hole", 25, 32, [{"num": "", "kind": "npth", "dx": 0, "dy": 0, "sx": 3.0, "sy": 3.0, "drill": 3.0, "shape": "circle"}])
    b.save()
    with open(b.path.replace(".kicad_pcb", ".openpcbsi.toml"), "w") as f:
        f.write('[board]\nreference_nets = ["GND"]\n[classes.rf]\npatterns = ["RF0"]\nz_se = 50.0\n')
    return b.path


def quoted_text_board(out, name="quoted_text"):
    """Footprints whose descriptions hold s-expression-like text: J1's says "(pad centres 6.80mm from the edge)" and
    "(net \"X\")", J2's ends in a backslash (written as an escaped one). J1 is on the back, turned 90 degrees, as the
    header that showed the second reader's mistake. Pads: J1 1 SIG_A, 2 SIG_B, 3 GND; J2 1 SIG_A, 2 GND."""
    b = Board(_p(out, name), layers=2, size=(40, 20))
    b.footprint("J1", "hdr", 15, 10, [{"num": n, "net": net, "dx": dx, "dy": 0, "sx": 1.27, "sy": 3.18}
                                      for n, net, dx in ((1, "SIG_A", -2.54), (2, "SIG_B", 0.0), (3, "GND", 2.54))],
                side="B", descr='Header (pad centres 6.80mm from the edge) (net "X") (pad "9" smd rect)')
    b.footprint("J2", "hdr", 28, 10, [{"num": n, "net": net, "dx": dx, "dy": 0, "sx": 1.0, "sy": 1.5}
                                      for n, net, dx in ((1, "SIG_A", -1.27), (2, "GND", 1.27))], descr="path C:\\")
    b.track("F.Cu", [(10, 4), (30, 4)], 0.2, "SIG_B")
    b.save()
    return b.path
