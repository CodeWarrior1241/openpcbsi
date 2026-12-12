"""Board generator: small KiCad 10 boards built through pcbnew with a known answer by construction (a
clean board and the same board with one planted defect). Used by the acceptance tests and by
`validate --3d`; runs in KiCad's system python3 (pcbnew).

    b = Board("x.kicad_pcb", layers=4, size=(40, 20))
    gnd = b.net("GND")
    b.plane("In1.Cu", gnd)
    b.pair("F.Cu", "LANE0_TX", x0=5, x1=35, y=10, w=0.12, gap=0.15)
    b.slot("In1.Cu", 19.75, 0, 20.25, 20)
    b.save()

The stackup is written into the file as text (KiCad 10's SWIG API does not expose it).
"""
import json
import os
import re

import pcbnew

MM = pcbnew.FromMM

# a symmetric stackup per copper count: (layer name, thickness mm, er, tan d) for dielectrics
STACKUPS = {
    2: [("dielectric 1", "core", 1.51, 4.5, 0.02)],
    4: [("dielectric 1", "prepreg", 0.12, 4.2, 0.02), ("dielectric 2", "core", 1.13, 4.5, 0.02),
        ("dielectric 3", "prepreg", 0.12, 4.2, 0.02)],
    6: [("dielectric 1", "prepreg", 0.12, 4.2, 0.02), ("dielectric 2", "core", 0.3, 4.4, 0.02),
        ("dielectric 3", "prepreg", 0.4, 4.0, 0.02), ("dielectric 4", "core", 0.3, 4.4, 0.02),
        ("dielectric 5", "prepreg", 0.12, 4.2, 0.02)],
}
OUTER_CU, INNER_CU, MASK = 0.035, 0.0175, (0.025, 3.8)

LAYER = {"F.Cu": pcbnew.F_Cu, "B.Cu": pcbnew.B_Cu, "In1.Cu": pcbnew.In1_Cu, "In2.Cu": pcbnew.In2_Cu,
         "In3.Cu": pcbnew.In3_Cu, "In4.Cu": pcbnew.In4_Cu, "In5.Cu": pcbnew.In5_Cu, "In6.Cu": pcbnew.In6_Cu,
         "Edge.Cuts": pcbnew.Edge_Cuts, "F.CrtYd": pcbnew.F_CrtYd, "B.CrtYd": pcbnew.B_CrtYd,
         "F.SilkS": pcbnew.F_SilkS, "B.SilkS": pcbnew.B_SilkS, "F.Fab": pcbnew.F_Fab, "B.Fab": pcbnew.B_Fab}


def V(x, y):
    return pcbnew.VECTOR2I(MM(x), MM(y))


class Board:
    def __init__(self, path, layers=4, size=(40.0, 20.0), stackup=None, copper=None, corner_r=0.0):
        """`copper` overrides the finished copper thickness (mm) of named layers, e.g. {"In1.Cu": 0.07};
        `corner_r` rounds the outline's corners with arcs of that radius."""
        self.path, self.n_layers, self.size = os.path.abspath(path), layers, size
        self.copper = copper or {}
        self.stackup = stackup or STACKUPS[layers]
        self.b = pcbnew.NewBoard(self.path)
        self.b.SetCopperLayerCount(layers)
        self.nets = {}
        self.netclass_patterns = []        # (netclass, pattern) for the .kicad_pro
        self.netclasses = {}               # name -> settings dict for the .kicad_pro
        self.dru = []                      # custom rule texts for the .kicad_dru
        w, h = size
        if corner_r:
            self.rounded_outline(w, h, corner_r)
        else:
            self.outline([(0, 0), (w, 0), (w, h), (0, h)])

    # ---- primitives ---------------------------------------------------------------------------
    def net(self, name):
        if name not in self.nets:
            n = pcbnew.NETINFO_ITEM(self.b, name)
            self.b.Add(n)
            self.nets[name] = n
        return self.nets[name]

    def outline(self, pts):
        for (x1, y1), (x2, y2) in zip(pts, pts[1:] + pts[:1]):
            s = pcbnew.PCB_SHAPE(self.b)
            s.SetShape(pcbnew.SHAPE_T_SEGMENT)
            s.SetLayer(pcbnew.Edge_Cuts)
            s.SetStart(V(x1, y1))
            s.SetEnd(V(x2, y2))
            s.SetWidth(MM(0.05))
            self.b.Add(s)

    def rounded_outline(self, w, h, r):
        import math
        k = r * (1 - math.sqrt(0.5))
        for (x1, y1), (x2, y2) in (((r, 0), (w - r, 0)), ((w, r), (w, h - r)), ((w - r, h), (r, h)), ((0, h - r), (0, r))):
            self.outline_segment(x1, y1, x2, y2)
        for (sx, sy), (mx, my), (ex, ey) in ((((w - r, 0), (w - k, k), (w, r))), (((w, h - r), (w - k, h - k), (w - r, h))),
                                             (((r, h), (k, h - k), (0, h - r))), (((0, r), (k, k), (r, 0)))):
            a = pcbnew.PCB_SHAPE(self.b)
            a.SetShape(pcbnew.SHAPE_T_ARC)
            a.SetLayer(pcbnew.Edge_Cuts)
            a.SetArcGeometry(V(sx, sy), V(mx, my), V(ex, ey))
            a.SetWidth(MM(0.05))
            self.b.Add(a)

    def outline_segment(self, x1, y1, x2, y2):
        s = pcbnew.PCB_SHAPE(self.b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetLayer(pcbnew.Edge_Cuts)
        s.SetStart(V(x1, y1))
        s.SetEnd(V(x2, y2))
        s.SetWidth(MM(0.05))
        self.b.Add(s)

    def graphic_line(self, layer, x1, y1, x2, y2, w):
        """A graphic line (not a track) on any layer, copper included."""
        s = pcbnew.PCB_SHAPE(self.b)
        s.SetShape(pcbnew.SHAPE_T_SEGMENT)
        s.SetLayer(LAYER[layer])
        s.SetStart(V(x1, y1))
        s.SetEnd(V(x2, y2))
        s.SetWidth(MM(w))
        self.b.Add(s)
        return s

    def text(self, layer, txt, x, y, size=1.0, thickness=0.15, angle=0.0):
        """Board text on any layer (stroke font, centred)."""
        t = pcbnew.PCB_TEXT(self.b)
        t.SetText(txt)
        t.SetLayer(LAYER[layer])
        t.SetPosition(V(x, y))
        t.SetTextSize(pcbnew.VECTOR2I(MM(size), MM(size)))
        t.SetTextThickness(MM(thickness))
        t.SetTextAngleDegrees(angle)
        self.b.Add(t)
        return t

    def track(self, layer, pts, w, net):
        """`net` "" or None draws a track with no net."""
        if net in ("", None):
            net = self.b.GetNetInfo().GetNetItem(0)
        ni = self.net(net) if isinstance(net, str) else net
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            t = pcbnew.PCB_TRACK(self.b)
            t.SetLayer(LAYER[layer])
            t.SetWidth(MM(w))
            t.SetNet(ni)
            t.SetStart(V(x1, y1))
            t.SetEnd(V(x2, y2))
            self.b.Add(t)

    def arc(self, layer, start, mid, end, w, net):
        """An arc track through three points."""
        a = pcbnew.PCB_ARC(self.b)
        a.SetLayer(LAYER[layer])
        a.SetWidth(MM(w))
        a.SetNet(self.net(net) if isinstance(net, str) else net)
        a.SetStart(V(*start))
        a.SetMid(V(*mid))
        a.SetEnd(V(*end))
        self.b.Add(a)
        return a

    def via(self, x, y, net, drill=0.3, size=0.6, kind="through", top="F.Cu", bottom="B.Cu", backdrill_bottom=None,
            fill=None, cap=None, plug=(None, None)):
        v = pcbnew.PCB_VIA(self.b)
        v.SetPosition(V(x, y))
        v.SetDrill(MM(drill))
        v.SetWidth(MM(size))
        v.SetViaType({"through": pcbnew.VIATYPE_THROUGH, "blind": pcbnew.VIATYPE_BLIND,
                      "buried": pcbnew.VIATYPE_BURIED, "micro": pcbnew.VIATYPE_MICROVIA}[kind])
        v.SetLayerPair(LAYER[top], LAYER[bottom])
        v.SetNet(self.net(net) if isinstance(net, str) else net)
        if backdrill_bottom:                     # drilled out from the bottom up to this layer
            v.SetBackdrillMode(pcbnew.BACKDRILL_MODE_BACKDRILL_BOTTOM)
            v.SetBottomBackdrillLayer(LAYER[backdrill_bottom])
            v.SetBottomBackdrillSize(MM(drill + 0.2))
        # via protection (KiCad 10): None leaves the board's default
        if fill is not None:
            v.SetFillingMode(pcbnew.FILLING_MODE_FILLED if fill else pcbnew.FILLING_MODE_NOT_FILLED)
        if cap is not None:
            v.SetCappingMode(pcbnew.CAPPING_MODE_CAPPED if cap else pcbnew.CAPPING_MODE_NOT_CAPPED)
        for val, setter in zip(plug, (v.SetFrontPluggingMode, v.SetBackPluggingMode)):
            if val is not None:
                setter(pcbnew.PLUGGING_MODE_PLUGGED if val else pcbnew.PLUGGING_MODE_NOT_PLUGGED)
        self.b.Add(v)
        return v

    def zone(self, layer, poly, net, priority=0, clearance=0.2, connect="full", spoke=0.3, gap=0.4):
        """`connect` = "full" (pads joined solid) or "thermal" (spokes `spoke` mm wide across a `gap` mm relief)."""
        z = pcbnew.ZONE(self.b)
        z.SetLayer(LAYER[layer])
        z.SetNet(self.net(net) if isinstance(net, str) else net)
        z.SetAssignedPriority(priority)
        z.SetLocalClearance(MM(clearance))
        z.SetMinThickness(MM(0.1))
        if connect == "thermal":
            z.SetPadConnection(pcbnew.ZONE_CONNECTION_THERMAL)
            z.SetThermalReliefGap(MM(gap))
            z.SetThermalReliefSpokeWidth(MM(spoke))
        else:
            z.SetPadConnection(pcbnew.ZONE_CONNECTION_FULL)
        o = z.Outline()
        o.NewOutline()
        for x, y in poly:
            o.Append(MM(x), MM(y))
        self.b.Add(z)
        return z

    def rule_area(self, layers, poly, name="keepout", fills=False, tracks=True, vias=True):
        """A rule area (keep-out) on `layers`: no zone fills unless `fills`; tracks and vias allowed by default."""
        z = pcbnew.ZONE(self.b)
        z.SetIsRuleArea(True)
        ls = pcbnew.LSET()
        for l in layers:
            ls.AddLayer(LAYER[l])
        z.SetLayerSet(ls)
        z.SetZoneName(name)
        z.SetDoNotAllowZoneFills(not fills)
        z.SetDoNotAllowTracks(not tracks)
        z.SetDoNotAllowVias(not vias)
        z.SetDoNotAllowPads(False)
        z.SetDoNotAllowFootprints(False)
        o = z.Outline()
        o.NewOutline()
        for x, y in poly:
            o.Append(MM(x), MM(y))
        self.b.Add(z)
        return z

    def plane(self, layer, net, margin=0.5, priority=0, connect="full"):
        w, h = self.size
        return self.zone(layer, [(margin, margin), (w - margin, margin), (w - margin, h - margin), (margin, h - margin)],
                         net, priority, connect=connect)

    def slot(self, layer, x0, y0, x1, y1):
        """A rule area that keeps zone fill out: a gap in the plane of `layer`."""
        z = pcbnew.ZONE(self.b)
        z.SetLayer(LAYER[layer])
        z.SetIsRuleArea(True)
        z.SetDoNotAllowZoneFills(True)
        z.SetDoNotAllowTracks(False)
        z.SetDoNotAllowVias(False)
        z.SetDoNotAllowPads(False)
        z.SetDoNotAllowFootprints(False)
        o = z.Outline()
        o.NewOutline()
        for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
            o.Append(MM(x), MM(y))
        self.b.Add(z)
        return z

    def pair(self, layer, name, x0, x1, y, w=0.12, gap=0.15, pts=None, ends=True):
        """Differential pair <name>_P / <name>_N running along x at centre y (or along `pts`)."""
        off = (w + gap) / 2
        if pts is None:
            pts = [(x0, y), (x1, y)]
        for sfx, s in (("_P", -1), ("_N", 1)):
            self.track(layer, [(x, yy + s * off) for x, yy in pts], w, name + sfx)
        if ends:                    # a driver and a receiver pad at each end (pads no wider than 1.5 x the track)
            pw = min(1.5 * w, 0.18)
            for ref, (x, yy) in ((f"U{name}_A", pts[0]), (f"U{name}_B", pts[-1])):
                self.footprint(ref.replace("_", ""), "IC", x, yy, [
                    {"num": 1, "net": name + "_P", "dx": 0, "dy": -off, "sx": pw},
                    {"num": 2, "net": name + "_N", "dx": 0, "dy": off, "sx": pw}],
                    side="F" if layer == "F.Cu" else "B")
        return name + "_P", name + "_N"

    def footprint(self, ref, value, x, y, pads, fields=None, courtyard=None, side="F", fpid=None, fab=None, model=None, ref_at=None,
                  descr=None):
        """pads: list of dicts {num, net, dx, dy, sx, sy, kind: smd|pth|npth, drill, drill_y (an oblong hole), shape: rect|circle|custom, pintype,
        func, mask, prims, only, paste_margin}. `mask` (mm) opens the solder mask and the paste over an SMD pad,
        grown by that margin. A custom pad has an anchor of sx x sy and `prims`, rectangles (x0, y0, x1, y1)
        relative to the pad centre, that make its real copper. `only` = "paste" or "mask" makes a pad that
        exists on that technical layer alone (no copper), as land patterns with separate paste apertures
        have. `paste_margin` (mm) sets the pad's paste margin.
        `fpid` is 'Library:Name' (the manufacturing checks read the package from the name). `ref_at` (dx, dy)
        moves the reference text on the silkscreen; "hide" hides it (by default it sits at the footprint's origin)."""
        fp = pcbnew.FOOTPRINT(self.b)
        fp.SetReference(ref)
        fp.SetValue(value)
        if descr:
            fp.SetLibDescription(descr)
        if fpid:
            lib, _, name = fpid.partition(":")
            fp.SetFPID(pcbnew.LIB_ID(lib, name))
            fp.SetAttributes(pcbnew.FP_SMD)
        fp.SetPosition(V(x, y))
        cu = pcbnew.F_Cu if side == "F" else pcbnew.B_Cu
        for d in pads:
            p = pcbnew.PAD(fp)
            p.SetNumber(str(d["num"]))
            kind = d.get("kind", "smd")
            p.SetAttribute({"smd": pcbnew.PAD_ATTRIB_SMD, "npth": pcbnew.PAD_ATTRIB_NPTH}.get(kind, pcbnew.PAD_ATTRIB_PTH))
            shape = d.get("shape")
            SH = {"circle": pcbnew.PAD_SHAPE_CIRCLE, "oval": pcbnew.PAD_SHAPE_OVAL, "roundrect": pcbnew.PAD_SHAPE_ROUNDRECT,
                  "trapezoid": pcbnew.PAD_SHAPE_TRAPEZOID, "chamfered_rect": pcbnew.PAD_SHAPE_CHAMFERED_RECT}

            def set_shape(lay, sh, sx, sy, q):
                p.SetShape(lay, SH.get(sh, pcbnew.PAD_SHAPE_RECTANGLE))
                p.SetSize(lay, pcbnew.VECTOR2I(MM(sx), MM(sy)))
                if q.get("rratio") is not None:
                    p.SetRoundRectRadiusRatio(lay, q["rratio"])
                if q.get("delta"):
                    p.SetDelta(lay, pcbnew.VECTOR2I(MM(q["delta"][0]), MM(q["delta"][1])))
                if q.get("chamfer"):
                    p.SetChamferRectRatio(lay, q["chamfer"][0])
                    p.SetChamferPositions(lay, q["chamfer"][1])
            if shape != "custom":
                set_shape(pcbnew.F_Cu, shape, d["sx"], d.get("sy", d["sx"]), d)
            else:
                p.SetShape(pcbnew.PAD_SHAPE_RECTANGLE)
                p.SetSize(pcbnew.VECTOR2I(MM(d["sx"]), MM(d.get("sy", d["sx"]))))
            only = d.get("only")
            if kind == "smd":
                ls = pcbnew.LSET()
                if only == "paste":
                    ls.AddLayer(pcbnew.F_Paste if side == "F" else pcbnew.B_Paste)
                elif only == "mask":
                    ls.AddLayer(pcbnew.F_Mask if side == "F" else pcbnew.B_Mask)
                else:
                    ls.AddLayer(cu)
                    if d.get("mask") is not None:
                        ls.AddLayer(pcbnew.F_Mask if side == "F" else pcbnew.B_Mask)
                        ls.AddLayer(pcbnew.F_Paste if side == "F" else pcbnew.B_Paste)
                        p.SetLocalSolderMaskMargin(MM(d["mask"]))
                p.SetLayerSet(ls)
                if d.get("paste_margin") is not None:
                    p.SetLocalSolderPasteMargin(MM(d["paste_margin"]))
            else:
                dr = d.get("drill", 0.3)
                p.SetDrillSize(pcbnew.VECTOR2I(MM(dr), MM(d.get("drill_y", dr))))
                if d.get("drill_y") and abs(d["drill_y"] - dr) > 1e-9:
                    p.SetDrillShape(pcbnew.PAD_DRILL_SHAPE_OBLONG)
                p.SetLayerSet(pcbnew.PAD.UnplatedHoleMask() if kind == "npth" else pcbnew.PAD.PTHMask())
            if shape == "custom":
                lay = pcbnew.F_Cu if only is None else (pcbnew.F_Paste if only == "paste" else pcbnew.F_Mask)
                if side != "F":
                    lay = {pcbnew.F_Cu: pcbnew.B_Cu, pcbnew.F_Paste: pcbnew.B_Paste, pcbnew.F_Mask: pcbnew.B_Mask}[lay]
                p.SetShape(lay, pcbnew.PAD_SHAPE_CUSTOM)
                p.SetAnchorPadShape(lay, pcbnew.PAD_SHAPE_RECTANGLE)
                for x0, y0, x1, y1 in d.get("prims", []):
                    pts = pcbnew.VECTOR_VECTOR2I()
                    for px_, py_ in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
                        pts.append(pcbnew.VECTOR2I(MM(px_), MM(py_)))
                    p.AddPrimitivePoly(lay, pts, 0, True)
            if d.get("stack"):                         # a padstack: {"mode": "front_inner_back" | "custom", "layers": {name: {...}}}
                st = d["stack"]
                p.Padstack().SetMode(pcbnew.PADSTACK.MODE_FRONT_INNER_BACK if st["mode"] == "front_inner_back" else pcbnew.PADSTACK.MODE_CUSTOM)
                for lname, q in st["layers"].items():
                    lay = pcbnew.PADSTACK.INNER_LAYERS if lname == "Inner" else LAYER[lname]
                    set_shape(lay, q.get("shape", "rect"), q["sx"], q.get("sy", q["sx"]), q)
            p.SetPosition(V(x + d["dx"], y + d["dy"]))
            if d.get("rot"):
                p.SetOrientation(pcbnew.EDA_ANGLE(float(d["rot"]), pcbnew.DEGREES_T))
            if d.get("net"):
                p.SetNet(self.net(d["net"]))
            if d.get("func"):
                p.SetPinFunction(d["func"])
            if d.get("pintype"):
                p.SetPinType(d["pintype"])
            fp.Add(p)
        if model:                                     # a 3D model file, as KiCad paths are written (${KICAD10_3DMODEL_DIR}/...)
            m = pcbnew.FP_3DMODEL()
            m.m_Filename = model
            fp.Add3DModel(m)
        for k, v in (fields or {}).items():
            fp.SetField(k, str(v))
        if fab:                                       # the body outline on the fabrication layer
            x0, y0, x1, y1 = fab
            for (a, b_), (c, d_) in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
                s = pcbnew.PCB_SHAPE(fp)
                s.SetShape(pcbnew.SHAPE_T_SEGMENT)
                s.SetLayer(pcbnew.F_Fab if side == "F" else pcbnew.B_Fab)
                s.SetStart(V(x + a, y + b_))
                s.SetEnd(V(x + c, y + d_))
                s.SetWidth(MM(0.1))
                fp.Add(s)
        if courtyard:
            x0, y0, x1, y1 = courtyard
            for (a, b_), (c, d_) in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
                s = pcbnew.PCB_SHAPE(fp)
                s.SetShape(pcbnew.SHAPE_T_SEGMENT)
                s.SetLayer(pcbnew.F_CrtYd if side == "F" else pcbnew.B_CrtYd)
                s.SetStart(V(x + a, y + b_))
                s.SetEnd(V(x + c, y + d_))
                s.SetWidth(MM(0.05))
                fp.Add(s)
        if ref_at == "hide":
            fp.Reference().SetVisible(False)
        elif ref_at is not None:
            fp.Reference().SetPosition(V(x + ref_at[0], y + ref_at[1]))
        self.b.Add(fp)
        return fp

    def two_pin(self, ref, value, x, y, net1, net2, pitch=1.0, pad=(0.6, 0.6), fields=None, fpid=None, mask=None, ref_at=None, vertical=False):
        """An 0402/0603-like part along x (along y when `vertical`) with pads at -/+ pitch/2."""
        a, b_ = ((0, -pitch / 2), (0, pitch / 2)) if vertical else ((-pitch / 2, 0), (pitch / 2, 0))
        sx, sy = (pad[1], pad[0]) if vertical else pad
        cy = (-0.5, -pitch / 2 - 0.5, 0.5, pitch / 2 + 0.5) if vertical else (-pitch / 2 - 0.5, -0.5, pitch / 2 + 0.5, 0.5)
        return self.footprint(ref, value, x, y, [
            {"num": 1, "net": net1, "dx": a[0], "dy": a[1], "sx": sx, "sy": sy, "mask": mask},
            {"num": 2, "net": net2, "dx": b_[0], "dy": b_[1], "sx": sx, "sy": sy, "mask": mask}],
            fields=fields, courtyard=cy, fpid=fpid, ref_at=ref_at)

    # ---- project files ------------------------------------------------------------------------
    def netclass(self, name, patterns, **settings):
        """A KiCad netclass (written to the .kicad_pro) with net-name patterns."""
        self.netclasses[name] = settings
        for p in patterns:
            self.netclass_patterns.append((name, p))

    def rule(self, text):
        """A custom rule for the .kicad_dru, e.g. '(rule x (condition "...") (constraint diff_pair_uncoupled (max 2mm)))'."""
        self.dru.append(text)

    # ---- output -------------------------------------------------------------------------------
    def save(self, fill=True, version=None):
        if fill:
            pcbnew.ZONE_FILLER(self.b).Fill(self.b.Zones())
        pcbnew.SaveBoard(self.path, self.b)
        txt = open(self.path).read()
        txt = self._with_stackup(txt)
        if version is not None:
            txt = re.sub(r"\(version \d+\)", f"(version {version})", txt, count=1)
        open(self.path, "w").write(txt)
        self._write_project()
        return self.path

    def _with_stackup(self, txt):
        cu = ["F.Cu"] + [f"In{i}.Cu" for i in range(1, self.n_layers - 1)] + ["B.Cu"]
        L = ['\t\t(stackup',
             '\t\t\t(layer "F.SilkS" (type "Top Silk Screen"))',
             '\t\t\t(layer "F.Paste" (type "Top Solder Paste"))',
             f'\t\t\t(layer "F.Mask" (type "Top Solder Mask") (thickness {MASK[0]}) (epsilon_r {MASK[1]}))']
        for i, name in enumerate(cu):
            t = self.copper.get(name, OUTER_CU if name in ("F.Cu", "B.Cu") else INNER_CU)
            L.append(f'\t\t\t(layer "{name}" (type "copper") (thickness {t}))')
            if i < len(self.stackup):
                dn, typ, th, er, tand = self.stackup[i]
                L.append(f'\t\t\t(layer "{dn}" (type "{typ}") (thickness {th}) (material "FR4") '
                         f'(epsilon_r {er}) (loss_tangent {tand}))')
        L += [f'\t\t\t(layer "B.Mask" (type "Bottom Solder Mask") (thickness {MASK[0]}) (epsilon_r {MASK[1]}))',
              '\t\t\t(layer "B.Paste" (type "Bottom Solder Paste"))',
              '\t\t\t(layer "B.SilkS" (type "Bottom Silk Screen"))',
              '\t\t\t(copper_finish "None")', '\t\t\t(dielectric_constraints no)', '\t\t)']
        if "(stackup" in txt:
            return txt
        return txt.replace("\t(setup\n", "\t(setup\n" + "\n".join(L) + "\n", 1)

    def _write_project(self):
        stem = os.path.splitext(self.path)[0]
        classes = [{"name": "Default", "clearance": 0.2, "track_width": 0.2, "via_diameter": 0.6, "via_drill": 0.3,
                    "diff_pair_width": 0.2, "diff_pair_gap": 0.25, "schematic_color": "rgba(0, 0, 0, 0.000)",
                    "pcb_color": "rgba(0, 0, 0, 0.000)", "priority": 2147483647, "wire_width": 6, "bus_width": 12,
                    "line_style": 0, "microvia_diameter": 0.3, "microvia_drill": 0.1}]
        for i, (name, s) in enumerate(self.netclasses.items()):
            c = dict(classes[0], name=name, priority=i)
            c.update(s)
            classes.append(c)
        pro = {"meta": {"filename": os.path.basename(stem) + ".kicad_pro", "version": 3},
               "net_settings": {"classes": classes, "meta": {"version": 4},
                                "netclass_patterns": [{"netclass": n, "pattern": p} for n, p in self.netclass_patterns]},
               "board": {"design_settings": {}}}
        json.dump(pro, open(stem + ".kicad_pro", "w"), indent=2)
        if self.dru:
            open(stem + ".kicad_dru", "w").write("(version 1)\n" + "\n".join(self.dru) + "\n")
