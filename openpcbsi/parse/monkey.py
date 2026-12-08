"""The board file read with kicad-monkey (the primary file reader), as openpcbsi's snapshot.

kicad-monkey parses the s-expressions into typed objects; what it does not model (dielectric plies,
custom-pad primitives other than polygons, the board outline as polygons) is taken from the raw
s-expressions it keeps, and every polygon is computed by openpcbsi (shapes.py). The result has the
same fields as the pcbnew snapshot (snapshot.extract), so every check reads either one unchanged.

Zones: the fills saved in the file are used. `snapshot.load_or_extract` first refills them with
`kicad-cli pcb drc --refill-zones --save-board` on a copy (the user's file is never written).
"""
import math
import os

from . import shapes, use

READER = "kicad-monkey"


def _layers(tokens, copper):
    """Layer tokens of a pad ("*.Cu", "F&B.Cu", "*.Mask", ...) as layer names."""
    out = []
    for t in tokens or ():
        t = str(t)
        if t == "*.Cu":
            out += list(copper)
        elif t == "F&B.Cu":
            out += [copper[0], copper[-1]]
        elif t.startswith("*."):
            out += ["F." + t[2:], "B." + t[2:]]
        elif t.startswith("F&B."):
            out += ["F." + t[4:], "B." + t[4:]]
        else:
            out.append(t)
    return list(dict.fromkeys(out))


def _xform(fp):
    a = math.radians(-(fp.at_angle or 0.0))
    c, s = math.cos(a), math.sin(a)
    return lambda x, y: (fp.at_x + x * c - y * s, fp.at_y + x * s + y * c)


def _enum(v):
    s = str(getattr(v, "value", v) or "")
    return s.split(".")[-1].lower()


def _fp_field(fp, name):
    """A footprint's Reference or Value: a `(property ...)` from KiCad 8 on, an `(fp_text reference|value ...)`
    in KiCad 6 and 7 files (read without one, every part of a KiCad 6 board had an empty reference)."""
    v = fp.get_property_value(name)
    if v:
        return str(v)
    for t in getattr(fp, "fp_texts", None) or []:
        if str(getattr(t, "text_type", "") or "").lower() == name.lower():
            return str(t.text or "")
    return ""


def _raw_items(sx, head):
    return [it for it in (sx or [])[1:] if isinstance(it, list) and it and str(it[0]) == head]


def _graphic_chains(items, tf=None):
    """Point chains of graphic items (lines, arcs, rects, circles, polys) in board coordinates."""
    out = []
    t = tf or (lambda x, y: (x, y))
    for g in items:
        kind = type(g).__name__.lower()
        try:
            if "line" in kind:
                out.append([t(g.start_x, g.start_y), t(g.end_x, g.end_y)])
            elif "arc" in kind:
                out.append([t(x, y) for x, y in shapes._arc_pts((g.start_x, g.start_y), (g.mid_x, g.mid_y), (g.end_x, g.end_y))])
            elif "rect" in kind:
                x0, y0, x1, y1 = g.start_x, g.start_y, g.end_x, g.end_y
                out.append([t(x0, y0), t(x1, y0), t(x1, y1), t(x0, y1), t(x0, y0)])
            elif "circle" in kind:
                r = math.hypot(g.end_x - g.center_x, g.end_y - g.center_y)
                n = max(16, int(2 * math.pi / (2 * math.acos(max(-1, 1 - shapes.ARC_ERR / max(r, 1e-6))))))
                pts = [t(g.center_x + r * math.cos(2 * math.pi * k / n), g.center_y + r * math.sin(2 * math.pi * k / n)) for k in range(n)]
                out.append(pts + [pts[0]])
            elif "poly" in kind:
                pts = [t(x, y) for x, y in (g.points or [])]
                if pts:
                    out.append(pts + [pts[0]])
        except (AttributeError, TypeError):
            continue
    return out


def _filled(g):
    f = getattr(g, "fill", None)
    return str(getattr(f, "value", f) or "").lower() in ("yes", "solid", "true")


def _gfx_width(g):
    w = getattr(getattr(g, "stroke", None), "width", None)
    if w is None:
        w = getattr(g, "width", 0.0)
    return float(w or 0.0)


def board_text_vars(text, board_path):
    """The text variables KiCad resolves on a board: its title block, the project's text variables, the
    project and file names (as EDA_TEXT::GetShownText does)."""
    import json
    import re
    tv = {}
    m = re.search(r"\(title_block(.*?)\n\t\)", text, re.S)
    if m:
        tb = m.group(1)
        for key, var in (("title", "TITLE"), ("date", "ISSUE_DATE"), ("rev", "REVISION"), ("company", "COMPANY")):
            mm = re.search(r"\(" + key + r'\s+"((?:[^"\\]|\\.)*)"\)', tb)
            if mm:
                tv[var] = mm.group(1)
        for n, c in re.findall(r'\(comment\s+(\d+)\s+"((?:[^"\\]|\\.)*)"\)', tb):
            tv[f"COMMENT{n}"] = c
    stem = os.path.splitext(board_path)[0]
    try:
        tv.update({k: str(v) for k, v in (json.load(open(stem + ".kicad_pro")).get("text_variables") or {}).items()})
    except (OSError, ValueError):
        pass
    tv.setdefault("PROJECTNAME", os.path.basename(stem))
    tv.setdefault("FILENAME", os.path.basename(board_path))
    return tv


def _resolve(s, tv, depth=0):
    """${NAME} replaced from `tv`, as KiCad shows the text; names it does not know stay as written."""
    import re
    if "${" not in s or depth > 5:
        return s
    out = re.sub(r"\$\{([^}]+)\}", lambda m: tv.get(m.group(1), tv.get(m.group(1).upper(), m.group(0))), s)
    return out if out == s else _resolve(out, tv, depth + 1)


def _copper_gfx(pcb, copper, silk=False, tvars=None):
    """Copper that is not a track, pad, via or zone: graphic shapes and text on copper layers, board and
    footprint level, as snapshot._copper_gfx describes (same fields). Text is KiCad's stroke font,
    stroke by stroke (kicad-monkey's renderer, checked against KiCad's polygons); text in an outline font
    is its render cache (KiCad's own polygons). Knockout text, and outline-font text with no render
    cache, are refused (InputError): the review would otherwise not see that copper. With `silk`, the
    layers are silkscreen: text items also carry the text, its height and stroke width, and knockout text
    and text boxes are left out (counted in the last item's `unread`), as they are legend, not copper."""
    from kicad_monkey.kicad_stroke_font import get_renderer
    from ..snapshot import _arc_circle, _arc_points, InputError
    out = []

    nets_by_id = {getattr(n, "number", None): getattr(n, "name", "") for n in (getattr(pcb, "nets", None) or [])}

    def net_of(g):
        n = getattr(g, "net", None)
        if n is not None:
            return getattr(n, "name", n) or ""
        # kicad-monkey 2026.12.4 does not read a graphic shape's (net "name") (KiCad 10 copper shapes carry one):
        # it is kept in the shape's unknown tokens; an older (net id) or (net id "name") is read the same way
        for e in getattr(g, "_unknown_sexp", None) or []:
            if isinstance(e, (list, tuple)) and len(e) > 1 and str(e[0]) == "net":
                v = e[-1]
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    return nets_by_id.get(int(v), "") or ""
                return str(v)
        return ""

    def shape(g, layer, src, t):
        kind = type(g).__name__.lower()
        w = _gfx_width(g)
        it = {"layer": layer, "net": net_of(g), "src": src, "segs": [], "arcs": [], "polys": [], "exact": True}
        if "line" in kind:
            (x1, y1), (x2, y2) = t(g.start_x, g.start_y), t(g.end_x, g.end_y)
            it["segs"].append([x1, y1, x2, y2, w])
        elif "arc" in kind:
            a, m, e = t(g.start_x, g.start_y), t(g.mid_x, g.mid_y), t(g.end_x, g.end_y)
            circ = _arc_circle(a, m, e)
            pts = _arc_points(a, m, e)
            for (x1, y1), (x2, y2) in zip(pts[:-1], pts[1:]):
                it["arcs" if circ else "segs"].append([x1, y1, x2, y2, w] + (list(circ) if circ else []))
        elif "circle" in kind:
            cx, cy = t(g.center_x, g.center_y)
            r = math.hypot(g.end_x - g.center_x, g.end_y - g.center_y)
            if _filled(g):
                it["segs"].append([cx, cy, cx, cy, 2 * r + w])
            else:
                pts = [(cx + r * math.cos(2 * math.pi * k / 72), cy + r * math.sin(2 * math.pi * k / 72)) for k in range(73)]
                for (x1, y1), (x2, y2) in zip(pts[:-1], pts[1:]):
                    it["arcs"].append([x1, y1, x2, y2, w, cx, cy, r])
        elif "rect" in kind or "poly" in kind or "curve" in kind:
            if "rect" in kind:
                x0, y0, x1, y1 = g.start_x, g.start_y, g.end_x, g.end_y
                ring = [t(x0, y0), t(x1, y0), t(x1, y1), t(x0, y1)]
            else:
                ring = [t(x, y) for x, y in (g.points or [])]
                it["exact"] = "curve" not in kind
            closed = "curve" not in kind
            if len(ring) < 2:
                return None
            edges = list(zip(ring, ring[1:] + (ring[:1] if closed else [])))
            if w > 0:
                it["segs"] += [[a[0], a[1], c[0], c[1], w] for a, c in edges]
            if _filled(g) and closed and len(ring) >= 3:
                it["polys"].append([[(round(x, 6), round(y, 6)) for x, y in ring]])
        else:
            return None
        return it

    tvars = tvars or {}

    def text(g, layer, src, t, fp_angle=0.0, fvars=None):
        eff = getattr(g, "effects", None)
        if getattr(g, "hide", False) or (eff is not None and getattr(eff, "hide", False)) or not str(getattr(g, "text", getattr(g, "value", "")) or ""):
            return None
        if getattr(g, "knockout", False):
            if silk:
                unread[0] += 1
                return None
            raise InputError(f"{src} on {layer}: knockout text on a copper layer is not read by the file reader; "
                             f"run with OPENPCBSI_READER=pcbnew")
        font = getattr(eff, "font", None)
        it = {"layer": layer, "net": "", "src": src, "segs": [], "arcs": [], "polys": [], "exact": True}
        if silk:
            x_, y_ = t(g.at_x, g.at_y)
            it.update(text=str(getattr(g, "text", None) or getattr(g, "value", "")), text_h=float(getattr(font, "size_y", 1.27) or 1.27),
                      thickness=None, x=x_, y=y_)
        if font is not None and getattr(font, "face", None):
            rc = getattr(g, "render_cache", None)
            if not rc or not rc.polygons:
                raise InputError(f"{src} on {layer}: text in an outline font with no render cache on a copper layer; "
                                 f"open and save the board in KiCad, or run with OPENPCBSI_READER=pcbnew")
            for poly in rc.polygons:
                rings = [[(round(x, 6), round(y, 6)) for x, y in (getattr(c, "points", c))] for c in poly.contours]
                rings = [r for r in rings if len(r) >= 3]
                if rings:
                    it["polys"].append(rings)
            it["exact"] = False
            return it
        sx = float(getattr(font, "size_x", 1.27) or 1.27)
        sy = float(getattr(font, "size_y", 1.27) or 1.27)
        th = getattr(font, "effective_thickness", None) or getattr(font, "thickness", None) or sx / 8.0
        th = min(float(th), 0.25 * min(sx, sy))     # KiCad clamps a text's pen to a quarter of its size (Clamp_Text_PenSize)
        if silk:
            it["thickness"] = float(th)
        just = [str(j).lower() for j in (getattr(eff, "justify", None) or [])]
        h = "left" if "left" in just else "right" if "right" in just else "center"
        v = "top" if "top" in just else "bottom" if "bottom" in just else "center"
        x, y = t(g.at_x, g.at_y)
        ang = float(g.at_angle or 0.0)
        if h != "center":
            # KiCad moves left- and right-justified stroke text inwards by its pen width / 1.52 (checked against
            # pcbnew's glyph polygons for both justifications, two sizes, two pens and bold); a mirrored text
            # runs the other way
            off = float(th) / 1.52 * (1.0 if h == "left" else -1.0) * (-1.0 if "mirror" in just else 1.0)
            x, y = x + off * math.cos(math.radians(ang)), y - off * math.sin(math.radians(ang))
        shown = _resolve(str(getattr(g, "text", None) or getattr(g, "value", "")), dict(tvars, LAYER=layer, **(fvars or {})))
        if silk:
            it["text"] = shown
        # several lines: KiCad's pitch is 1.61 x the text height; the block sits on the anchor by its first line
        # (top), its middle (center) or its last line (bottom), each line drawn with the text's own alignment
        lines = shown.rstrip("\n").split("\n")      # a trailing line break adds no line (KiCad)
        n_ = len(lines)
        pitch = 1.61 * sy
        s0 = {"top": 0.0, "center": (n_ - 1) / 2.0, "bottom": float(n_ - 1)}[v]
        dvx, dvy = math.sin(math.radians(ang)), math.cos(math.radians(ang))      # down the text, in KiCad's y-down frame
        # top- and bottom-aligned text: KiCad places it lower by 0.0457 x height - 0.0515 x pen (top), higher
        # by 0.1243 x height + 0.0515 x pen (bottom) than kicad-monkey's renderer (fitted on 12 sizes and
        # pens against pcbnew's glyphs, to within 1 um)
        dv = {"top": 0.0457 * sy - 0.0515 * float(th), "center": 0.0, "bottom": -(0.1243 * sy + 0.0515 * float(th))}[v]
        x, y = x + dv * dvx, y + dv * dvy
        pl = []
        for k_, line in enumerate(lines):
            if not line:
                continue
            o = (k_ - s0) * pitch
            pl += get_renderer().render_text_polylines(line, x + o * dvx, y + o * dvy, sx, sy,
                                                       angle=ang, h_align=h, v_align=v, mirror="mirror" in just,
                                                       italic=bool(getattr(font, "italic", False)))
        for line in pl:
            if len(line) == 1:
                it["segs"].append([line[0][0], line[0][1], line[0][0], line[0][1], float(th)])
            for (x1, y1), (x2, y2) in zip(line[:-1], line[1:]):
                it["segs"].append([x1, y1, x2, y2, float(th)])
        return it

    ident = lambda x, y: (x, y)
    unread = [0]
    for coll in ("gr_lines", "gr_arcs", "gr_circles", "gr_rects", "gr_polys", "gr_curves"):
        for g in getattr(pcb, coll, []) or []:
            if getattr(g, "layer", None) in copper:
                it = shape(g, g.layer, coll[:-1], ident)
                if it:
                    out.append(it)
    for g in getattr(pcb, "gr_texts", []) or []:
        if getattr(g, "layer", None) in copper:
            it = text(g, g.layer, "gr_text", ident)
            if it:
                out.append(it)
    for g in getattr(pcb, "gr_text_boxes", []) or []:
        if getattr(g, "layer", None) in copper:
            if silk:
                unread[0] += 1
                continue
            raise InputError(f"a text box on {g.layer}: not read by the file reader; run with OPENPCBSI_READER=pcbnew")
    for fp in pcb.footprints:
        tf = _xform(fp)
        ref = _fp_field(fp, "Reference")
        lib = str(getattr(fp, "library_link", "") or "")
        fvars = {str(q.name).upper(): str(q.value) for q in (fp.properties or []) if getattr(q, "name", None)}
        fvars.update(REFERENCE=ref, VALUE=_fp_field(fp, "Value"), FOOTPRINT_LIBRARY=lib.partition(":")[0],
                     FOOTPRINT_NAME=lib.partition(":")[2])
        for g in fp.fp_lines + fp.fp_arcs + fp.fp_rects + fp.fp_circles + fp.fp_polys + list(getattr(fp, "fp_curves", []) or []):
            if getattr(g, "layer", None) in copper:
                it = shape(g, g.layer, f"{ref} {type(g).__name__}", tf)
                if it:
                    if silk:
                        it["ref"] = ref
                    out.append(it)
        for g in list(getattr(fp, "fp_texts", []) or []) + [q for q in (fp.properties or []) if getattr(q, "graphical", True)]:
            if getattr(g, "layer", None) in copper:
                it = text(g, g.layer, f"{ref} {type(g).__name__}", tf, fvars=fvars)
                if it:
                    if silk:
                        it["ref"] = ref
                    out.append(it)
        for g in getattr(fp, "fp_text_boxes", []) or []:
            if getattr(g, "layer", None) in copper:
                if silk:
                    unread[0] += 1
                    continue
                raise InputError(f"{ref}: a text box on {g.layer}: not read by the file reader; run with OPENPCBSI_READER=pcbnew")
    if silk and out:
        out[-1]["unread"] = unread[0]
    return out


def refilled_copy(board_path, workdir):
    """A copy of the board (with its project files) whose zone fills KiCad has just recomputed:
    `kicad-cli pcb drc --refill-zones --save-board` on the copy. The user's file is never written.
    Returns (path of the copy, whether the refill ran)."""
    import shutil
    import subprocess
    os.makedirs(workdir, exist_ok=True)
    stem = os.path.splitext(os.path.basename(board_path))[0]
    for ext in (".kicad_pcb", ".kicad_pro", ".kicad_dru"):
        src = os.path.splitext(board_path)[0] + ext
        if os.path.exists(src):
            shutil.copy(src, os.path.join(workdir, stem + ext))
    cp = os.path.join(workdir, stem + ".kicad_pcb")
    try:
        from ..snapshot import kicad_cli
        r = subprocess.run([kicad_cli(cp), "pcb", "drc", "--refill-zones", "--save-board", "--format", "json",
                            "-o", os.path.join(workdir, "refill_drc.json"), cp], capture_output=True, text=True, timeout=1800)
        return cp, r.returncode in (0, 5)              # 5: DRC found violations; the board is saved either way
    except (OSError, subprocess.TimeoutExpired):
        return cp, False


def extract(board_path, refill_dir=None):
    """The snapshot of a board file, read with kicad-monkey (same fields as snapshot.extract). With
    `refill_dir`, the zones are refilled first by KiCad on a copy there."""
    lk = use()
    refilled = False
    if refill_dir:
        src_path = board_path
        board_path, refilled = refilled_copy(board_path, refill_dir)
    from kicad_monkey import KiCadPcb
    from kicad_monkey.kicad_pcb_layer_policy import PcbLayerFlashResolver, copper_layer_stack
    from shapely import geometry, ops
    from .. import padgeom
    from ..snapshot import file_sha256, parse_stackup, _arc_points, _arc_circle, _dnp_field
    text = open(board_path, encoding="utf-8").read()
    pcb = KiCadPcb(board_path)
    copper = list(copper_layer_stack(pcb))
    flash = PcbLayerFlashResolver.from_board(pcb)
    snap = {"version": None, "board": os.path.abspath(src_path if refill_dir else board_path),
            "sha256": file_sha256(src_path if refill_dir else board_path),
            "kicad": f"file read by {READER} {lk['kicad_monkey']['version']} (KiCad file {pcb.version})", "reader": READER,
            "copper_layers": copper, "stackup": parse_stackup(text), "board_thickness": float(pcb.thickness or 0.0),
            "zones_refilled": refilled}
    from kicad_monkey.kicad_base import get_value
    smw = get_value(pcb.setup_sexp, "solder_mask_min_width") if pcb.setup_sexp else None
    snap["design"] = {"mask_expansion": float(pcb.pad_to_mask_clearance or 0.0), "mask_min_width": float(smw or 0.0)}
    # outline: Edge.Cuts of the board and of footprints
    chains = _graphic_chains(pcb.top_level_outline_items("Edge.Cuts"))
    for fp in pcb.footprints:
        tf = _xform(fp)
        chains += _graphic_chains([g for g in (fp.fp_lines + fp.fp_arcs + fp.fp_rects + fp.fp_circles + fp.fp_polys)
                                   if getattr(g, "layer", None) == "Edge.Cuts"], tf)
    snap["outline"] = shapes.outline(chains)
    arcs = []
    for items, tf in [(pcb.top_level_outline_items("Edge.Cuts"), None)] + [
            ([g for g in (fp.fp_arcs + fp.fp_circles) if getattr(g, "layer", None) == "Edge.Cuts"], _xform(fp)) for fp in pcb.footprints]:
        t = tf or (lambda x, y: (x, y))
        for g in items:
            kind = type(g).__name__.lower()
            if "arc" in kind:
                c = _arc_circle(t(g.start_x, g.start_y), t(g.mid_x, g.mid_y), t(g.end_x, g.end_y))
                if c:
                    arcs.append(c)
            elif "circle" in kind:
                cx_, cy_ = t(g.center_x, g.center_y)
                arcs.append([cx_, cy_, math.hypot(g.end_x - g.center_x, g.end_y - g.center_y)])
    snap["outline_arcs"] = arcs
    # nets: KiCad 10 files carry names only; classes come from the project
    names = set()
    for coll in (pcb.segments, pcb.arcs, pcb.vias, pcb.zones):
        names |= {it.net.name for it in coll if getattr(it, "net", None) and it.net.name}
    for fp in pcb.footprints:
        names |= {p.net.name for p in fp.pads if getattr(p, "net", None) and p.net.name}
    for n in pcb.nets or []:
        if n.name:
            names.add(n.name)
    try:
        from ..project import Project
        pj = Project(board_path)
        cls = lambda n: pj.netclass(n)
    except Exception:
        cls = lambda n: "Default"
    snap["nets"] = {n: {"code": k + 1, "netclass": cls(n)} for k, n in enumerate(sorted(names))}
    tracks = []
    for t in pcb.segments:
        tracks.append({"x1": t.start_x, "y1": t.start_y, "x2": t.end_x, "y2": t.end_y, "w": t.width, "layer": t.layer, "net": t.net.name or ""})
    for a in pcb.arcs:
        pts = _arc_points((a.start_x, a.start_y), (a.mid_x, a.mid_y), (a.end_x, a.end_y))
        arc = _arc_circle((a.start_x, a.start_y), (a.mid_x, a.mid_y), (a.end_x, a.end_y)) or True
        for (x1, y1), (x2, y2) in zip(pts[:-1], pts[1:]):
            tracks.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": a.width, "layer": a.layer, "net": a.net.name or "", "arc": arc})
    snap["tracks"] = tracks
    vias = []
    vtype = {None: 3, "through": 3, "blind": 2, "buried": 2, "micro": 1}    # pcbnew's VIATYPE values
    # via protection (KiCad 10, IPC-4761): the board setup's defaults, overridden per via. Only a "yes"
    # in the setup is a statement (its "no" is KiCad's default); a via's own yes or no is one.
    def _setup(key, side=None):
        it = next((x for x in (pcb.setup_sexp or [])[1:] if isinstance(x, list) and x and str(x[0]) == key), None)
        if it is None:
            return None
        if side:
            it = next((x for x in it[1:] if isinstance(x, list) and x and str(x[0]) == side), None)
            if it is None:
                return None
        return True if len(it) > 1 and str(it[1]) == "yes" else None
    board_prot = {"filled": _setup("filling"), "capped": _setup("capping"), "plugged": [_setup("plugging", "front"), _setup("plugging", "back")]}

    def _yn(v):
        return None if v is None else bool(v)
    for v in pcb.vias:
        fl = [l for l in flash.via_flash_layers(v) if l in copper]
        span = list(v.layers or [copper[0], copper[-1]])
        ten = getattr(v, "tenting", None)
        # back-drilling (KiCad 10: a secondary or tertiary drill with the two layers it spans): from the
        # outer layer it starts at, up to the other one
        backdrill = None
        for attr in ("backdrill", "tertiary_drill"):
            bd = getattr(v, attr, None)
            ly = getattr(bd, "layers", None) if bd is not None else None
            if ly is None:
                continue
            pair = [getattr(ly, "start", None), getattr(ly, "end", None)]
            backdrill = backdrill or {"mode": None, "bottom_to": None, "top_to": None}
            if copper[-1] in pair:
                backdrill["bottom_to"] = next((l for l in pair if l != copper[-1]), None)
            elif copper[0] in pair:
                backdrill["top_to"] = next((l for l in pair if l != copper[0]), None)
        vias.append({"x": v.at_x, "y": v.at_y, "d": v.size, "drill": v.drill, "net": v.net.name or "", "span": span[:2],
                     "flashed": fl, "type": vtype.get(str(v.via_type).lower() if v.via_type else None, 3), "backdrill": backdrill,
                     "tented": [getattr(ten, "front", None), getattr(ten, "back", None)] if ten is not None else [None, None],
                     "mask_exp": None,
                     "protect": {"filled": _yn(v.filling) if v.filling is not None else board_prot["filled"],
                                 "capped": _yn(v.capping) if v.capping is not None else board_prot["capped"],
                                 "plugged": [_yn(getattr(v.plugging, "front", None)) if v.plugging is not None and getattr(v.plugging, "front", None) is not None
                                             else board_prot["plugged"][0],
                                             _yn(getattr(v.plugging, "back", None)) if v.plugging is not None and getattr(v.plugging, "back", None) is not None
                                             else board_prot["plugged"][1]]}})
    snap["vias"] = vias
    zones = []
    TECH = {"F.Mask": "mask", "B.Mask": "mask", "F.Paste": "paste", "B.Paste": "paste"}
    tech = {"mask": [], "paste": []}               # a zone on mask or paste layers (often a copper zone on several layers)
    for z in pcb.zones:
        if z.keepout is not None:
            outline = [[[(x, y) for x, y in poly.points]] for poly in (z.polygons or [])]
            zones.append({"rule_area": True, "name": z.name, "layers": [l for l in (z.layers or []) if l in copper], "outline": outline})
            continue
        filled_tech = set()
        for fpoly in z.filled_polygons or []:
            if fpoly.layer in TECH and len(fpoly.points) >= 3:
                filled_tech.add(fpoly.layer)
                tech[TECH[fpoly.layer]].append({"layer": fpoly.layer, "src": "zone",
                                                "polys": [[[(round(x, 6), round(y, 6)) for x, y in fpoly.points]]]})
        for l in [l for l in (z.layers or []) if l in TECH and l not in filled_tech]:
            outline = [[[(round(x, 6), round(y, 6)) for x, y in poly.points]] for poly in (z.polygons or []) if len(poly.points) >= 3]
            if outline:
                tech[TECH[l]].append({"layer": l, "src": "zone", "polys": outline})
        for fpoly in z.filled_polygons or []:
            if fpoly.layer not in copper or len(fpoly.points) < 3:
                continue
            zones.append({"net": z.net.name if z.net else "", "layer": fpoly.layer, "priority": int(z.priority or 0), "name": z.name,
                          "teardrop": "teardrop" in str(getattr(z, "_raw_sexp", "")),
                          "polys": [[[(round(x, 6), round(y, 6)) for x, y in fpoly.points]]]})
    snap["zones"] = zones
    fps, pads, mask_shapes, paste_shapes = [], [], list(tech["mask"]), list(tech["paste"])
    board_mask = float(pcb.pad_to_mask_clearance or 0.0)
    board_paste = float(getattr(pcb, "pad_to_paste_clearance", 0.0) or 0.0)
    board_ratio = float(getattr(pcb, "pad_to_paste_clearance_ratio", 0.0) or 0.0)
    for fp in pcb.footprints:
        tf = _xform(fp)
        ref = _fp_field(fp, "Reference")
        fields = {p.name: p.value for p in fp.properties if p.name not in ("Reference", "Value", "Footprint") and p.value}
        attrs = set(fp.attr or [])
        side = "B" if fp.layer == "B.Cu" else "F"
        crt = []
        for lay in ("F.CrtYd", "B.CrtYd"):
            ch = _graphic_chains([g for g in (fp.fp_lines + fp.fp_arcs + fp.fp_rects + fp.fp_circles + fp.fp_polys)
                                  if getattr(g, "layer", None) == lay], tf)
            crt += shapes.outline(ch)
        fab = _graphic_chains([g for g in (fp.fp_lines + fp.fp_arcs + fp.fp_rects + fp.fp_circles + fp.fp_polys)
                               if getattr(g, "layer", None) in ("F.Fab", "B.Fab")], tf)
        body = None
        pts = [p for c in fab for p in c]
        if len(pts) >= 3:
            hull = geometry.MultiPoint(pts).convex_hull
            if hull.geom_type == "Polygon":
                body = [[round(x, 5), round(y, 5)] for x, y in list(hull.exterior.coords)[:-1]]
        fpads = []
        for p in fp.pads:
            kind = {"thru_hole": "pth", "smd": "smd", "connect": "conn", "np_thru_hole": "npth"}.get(_enum(p.pad_type), "other")
            lays = _layers(p.layers, copper)
            cu_on = [l for l in copper if l in lays]
            if kind == "pth":
                cu_on = [l for l in flash.pad_item_layers(p, fp) if l in copper] or cu_on
            elif kind == "npth" and max(p.size_x, p.size_y) <= float(p.drill or 0.0) + 1e-6:
                cu_on = []                                 # a bare hole; a larger pad keeps its copper ring
            px, py = tf(p.at_x, p.at_y)
            rot = float(p.at_angle or 0.0)
            shp = _enum(p.shape)
            prims = [prim._raw_sexp for prim in (p.custom_primitives or []) if getattr(prim, "_raw_sexp", None)]
            anchor = _enum(getattr(getattr(p, "custom_options", None), "anchor", None) or "rect") or "rect"
            corners = [str(c).lower() for c in (p.chamfer_corners or [])]
            loc = shapes.pad_local(shp, p.size_x, p.size_y, p.roundrect_rratio or 0.0, p.chamfer_ratio or 0.0, corners,
                                   (p.rect_delta_x or 0.0, p.rect_delta_y or 0.0), anchor, prims)
            g = shapes.to_board(loc, px, py, rot)
            # padstacks (KiCad 9+): the pad's own fields are its F.Cu shape; (padstack (mode ...) (layer
            # "Inner" | "B.Cu" | "In1.Cu" ...)) gives the others
            base = {"shape": shp, "sx": p.size_x, "sy": p.size_y, "rratio": p.roundrect_rratio or 0.0, "chamfer": p.chamfer_ratio or 0.0,
                    "corners": corners, "delta": (p.rect_delta_x or 0.0, p.rect_delta_y or 0.0), "anchor": anchor, "prims": prims}
            mode, entries = shapes.padstack(getattr(p, "_raw_sexp", None))
            if mode not in (None, "normal", "front_inner_back", "custom") or any(
                    any(isinstance(it, list) and it and str(it[0]) == "offset" for it in e[1:]) for e in entries.values()):
                from ..snapshot import InputError
                raise InputError(f"{ref}.{p.number}: a padstack openpcbsi does not read (mode {mode}, or a per-layer offset); "
                                 f"the review cannot rely on its pad geometry")
            stack, g_of = {}, {}
            if mode and mode != "normal" and len(cu_on) > 1:
                for ln in cu_on:
                    e = entries.get(ln) if mode == "custom" else (entries.get("B.Cu") if ln == copper[-1] else
                                                                   None if ln == copper[0] else entries.get("Inner"))
                    q = shapes.entry_params(e, base) if e is not None else base
                    gl = shapes.to_board(shapes.pad_local(q["shape"], q["sx"], q["sy"], q["rratio"], q["chamfer"], q["corners"], q["delta"],
                                                          q["anchor"], q["prims"]), px, py, rot)
                    g_of[ln] = gl
                    chm = bool(q["corners"])
                    stack.setdefault("layer_poly", {})[ln] = shapes.rings(gl)
                    stack.setdefault("layer_core", {})[ln] = None if q["shape"] == "custom" else padgeom.core(
                        "roundrect" if (q["shape"] == "roundrect" or chm) else q["shape"], q["sx"], q["sy"], px, py, rot,
                        max(0.0, min(q["rratio"], 0.5)) * min(q["sx"], q["sy"]) if q["shape"] == "roundrect" else 0.0, q["delta"], chm)
                    stack.setdefault("layer_size", {})[ln] = [q["sx"], q["sy"]]
                stack["padstack"] = mode
            polys = shapes.rings(g) if cu_on else []
            mask, paste, paste_poly = {}, {}, {}
            # KiCad applies mask and paste margins only to pads on a copper layer: an aperture pad (paste-
            # or mask-only) is its drawn shape
            on_cu = any(l.endswith(".Cu") for l in lays)
            for mname, pname in (("F.Mask", "F.Paste"), ("B.Mask", "B.Paste")):
                g_main = g
                g = g_of.get(copper[-1] if mname == "B.Mask" else copper[0], g_main)
                if mname in lays:
                    exp = next((v for v in (p.solder_mask_margin, fp.solder_mask_margin) if v is not None), board_mask) if on_cu else 0.0
                    mask[mname] = {"exp": float(exp), "polys": shapes.rings(shapes.grow(g, float(exp)))}
                if pname in lays:
                    m = next((v for v in (p.solder_paste_margin, fp.solder_paste_margin) if v is not None), board_paste)
                    r = next((v for v in (p.solder_paste_margin_ratio, getattr(fp, "solder_paste_margin_ratio", None)) if v is not None), board_ratio)
                    mx, my = (float(m) + float(r) * p.size_x, float(m) + float(r) * p.size_y) if on_cu else (0.0, 0.0)
                    paste[pname] = [mx, my]
                    if shp == "custom":
                        pg = shapes.grow(g, mx)
                    elif abs(mx) > 1e-12 or abs(my) > 1e-12:
                        pg = shapes.to_board(shapes.pad_local(shp, max(p.size_x + 2 * mx, 1e-6), max(p.size_y + 2 * my, 1e-6),
                                                              p.roundrect_rratio or 0.0, p.chamfer_ratio or 0.0, corners,
                                                              (p.rect_delta_x or 0.0, p.rect_delta_y or 0.0), anchor, prims), px, py, rot)
                    else:
                        pg = g
                    paste_poly[pname] = shapes.rings(pg)
                g = g_main
            own = polys or next((v for v in paste_poly.values() if v), None) or next((v["polys"] for v in mask.values() if v["polys"]), None) or []
            # a rectangle, rounded rectangle, oval or circle: its inscribed disc is min(w, h) exactly (the raster
            # measurement took 20 minutes on a board of 3,800 through-hole pads)
            dims = padgeom.measure(own, px, py, rot, symmetric=padgeom.simple(shp, bool(corners)),
                                   size=(p.size_x, p.size_y) if polys else None)
            custom = shp == "custom"
            dx_ = float(p.drill or 0.0) if kind in ("pth", "npth") else 0.0
            dy_ = dx_
            if kind in ("pth", "npth") and getattr(p, "drill_oval", False):
                dx_, dy_ = float(p.drill_width or dx_), float(p.drill_height or dx_)
            chamfered = bool(corners)                     # listed corners are chamfered, not rounded (even at ratio 0)
            core = None if custom else padgeom.core("roundrect" if (shp == "roundrect" or chamfered) else shp, p.size_x, p.size_y, px, py, rot,
                                                    max(0.0, min(p.roundrect_rratio or 0.0, 0.5)) * min(p.size_x, p.size_y) if shp == "roundrect" else 0.0,
                                                    (p.rect_delta_x or 0.0, p.rect_delta_y or 0.0), chamfered)
            rec = {"ref": ref, "num": p.number or "", "net": (p.net.name if getattr(p, "net", None) else "") or "", "kind": kind, "core": core,
                   "x": px, "y": py, "rot": rot, "shape": shp,
                   "sx": dims["w"] if (dims and custom) else p.size_x, "sy": dims["h"] if (dims and custom) else p.size_y,
                   "anchor": [p.size_x, p.size_y], "dims": dims, "drill": dx_, "drill_y": dy_,
                   "layers": cu_on, "poly": polys, "pinfunc": p.pinfunction or "", "pintype": p.pintype or "",
                   "mask": mask, "paste": paste, "paste_poly": paste_poly, **stack}
            pads.append(rec)
            fpads.append(rec)
        allpts = [q for r_ in fpads for poly in r_["poly"] for q in poly[0]] + [q for c in fab for q in c]
        bb = ([min(q[0] for q in allpts), min(q[1] for q in allpts), max(q[0] for q in allpts), max(q[1] for q in allpts)]
              if allpts else [fp.at_x, fp.at_y, fp.at_x, fp.at_y])
        fps.append({"ref": ref, "value": _fp_field(fp, "Value"), "fpid": fp.library_link or "",
                    "x": fp.at_x, "y": fp.at_y, "rot": float(fp.at_angle or 0.0), "side": side,
                    "dnp": "dnp" in attrs or _dnp_field(fields), "fields": fields, "courtyard": crt, "smd": "smd" in attrs,
                    "placed": not ({"exclude_from_pos_files", "board_only"} & attrs), "in_pos": "exclude_from_pos_files" not in attrs,
                    "in_bom": "exclude_from_bom" not in attrs, "board_only": "board_only" in attrs, "bbox": bb, "body": body})
    # graphics and text on the mask and paste layers (board and footprint level), read as copper graphics are
    tvars = board_text_vars(text, board_path)
    for it in _copper_gfx(pcb, list(TECH), silk=True, tvars=tvars):
        parts = [(geometry.LineString([(x1, y1), (x2, y2)]) if (x1, y1) != (x2, y2) else geometry.Point(x1, y1)).buffer(max(w, 1e-6) / 2, quad_segs=16)
                 for x1, y1, x2, y2, w, *_ in it["segs"] + it["arcs"]]
        parts += [geometry.Polygon(pl[0], pl[1:]).buffer(0) for pl in it["polys"] if len(pl[0]) >= 3]
        if parts:
            gg = ops.unary_union(parts)
            (mask_shapes if TECH[it["layer"]] == "mask" else paste_shapes).append({"layer": it["layer"], "polys": shapes.rings(gg)})
    # a via whose unused layers KiCad removes keeps its pad on a layer where a pad of its own net overlaps the
    # via's pad there (KiCad's connectivity counts the overlap; kicad-monkey's resolver looks at the hole only)
    from scipy.spatial import cKDTree
    pc = [p for p in pads if p["kind"] in ("pth", "smd", "conn") and p.get("net")]
    if pc and vias:
        tree = cKDTree([(p["x"], p["y"]) for p in pc])
        reach = max(max(p["sx"], p["sy"]) for p in pc) / 2
        for v in vias:
            span = copper[copper.index(v["span"][0]):copper.index(v["span"][1]) + 1] if v["span"][0] in copper and v["span"][1] in copper else copper
            off = [l for l in span if l not in v["flashed"]]
            if not off or not v["net"]:
                continue
            pt = geometry.Point(v["x"], v["y"])
            for k in tree.query_ball_point((v["x"], v["y"]), v["d"] / 2 + reach):
                p = pc[k]
                if p["net"] != v["net"]:
                    continue
                for l in [l for l in off if l in p["layers"]]:
                    rings_ = (p.get("layer_poly") or {}).get(l) or p["poly"]
                    for poly in rings_:
                        if len(poly[0]) >= 3 and geometry.Polygon(poly[0], poly[1:]).distance(pt) < v["d"] / 2 - 1e-6:
                            v["flashed"].append(l)
                            off.remove(l)
                            break
            v["flashed"] = [l for l in copper if l in v["flashed"]]
    snap["footprints"] = fps
    snap["pads"] = pads
    snap["mask_shapes"] = mask_shapes
    snap["paste_shapes"] = paste_shapes
    snap["copper_gfx"] = _copper_gfx(pcb, copper, tvars=tvars)
    snap["silk"] = [dict(it, layer="F.SilkS" if it["layer"].startswith("F.") else "B.SilkS")
                    for it in _copper_gfx(pcb, ["F.SilkS", "B.SilkS", "F.Silkscreen", "B.Silkscreen"], silk=True, tvars=tvars)]
    return snap
