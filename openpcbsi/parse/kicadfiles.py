"""The board file read with KiCadFiles: the independent cross-check of the primary reader (plan phase 2).

KiCadFiles 1.0.5 reads in lenient mode only and leaves several fields empty or at defaults without
saying so (pad and via layer lists, board graphics, custom-pad primitives, multi-layer zone layers,
DNP); it was released before KiCad 10. The cross-check therefore compares only what it does read:

    CROSS_CHECKED = nets, track and arc geometry, via position / size / drill / net, footprint reference,
    value, library id, position, rotation and side, pad number / type / net / size (the size written in
    the file: a custom pad's anchor) / drill / position, and zone fill area per net and layer.

Everything else is listed as not cross-checked in the review. Pads (every copper layer, custom
primitives, padstacks), mask and paste openings and the outline are instead checked at run time
against KiCad's own plot of the board (dfm.rule_output), and both readers against pcbnew on generated
and real boards (acceptance tests 50 and 53).
"""
import math

from . import use

CROSS_CHECKED = ("nets", "tracks", "vias", "zones", "footprints", "pads")
NOT_CROSS_CHECKED = ("pad and via copper layers", "custom-pad primitives", "mask and paste openings", "board outline",
                     "stackup (KiCadFiles drops dielectric plies)", "footprint attributes (DNP, BOM, position files)",
                     "rule areas")


NET_RE = None


_SPECIAL = None


def _skip_string(text, k):
    """Offset of the quote that closes the string opened at text[k] (a quote after an even run of
    backslashes)."""
    j = k + 1
    while True:
        j = text.index('"', j)
        n, m = 0, j - 1
        while text[m] == "\\":
            n += 1
            m -= 1
        if n % 2 == 0:
            return j
        j += 1


def _kids(text, a, b):
    """The direct children `(head ...)` of the range text[a:b] (the inside of a block, or the whole file), as
    (head, from, to). Quoted strings are skipped, so a description or text that contains "(pad ...)" or
    "(net ...)" is not taken for a block."""
    import re
    global _SPECIAL
    if _SPECIAL is None:
        _SPECIAL = (re.compile(r'["()]'), re.compile(r'\(([^\s()"]+)'))
    special, head_rx = _SPECIAL
    out, depth, open_at, pos = [], 0, None, a
    while True:
        m = special.search(text, pos, b)
        if not m:
            return out
        k = m.start()
        c = text[k]
        if c == '"':
            pos = _skip_string(text, k) + 1
            continue
        if c == "(":
            if depth == 0:
                open_at = k
            depth += 1
        else:
            depth -= 1
            if depth == 0:
                hm = head_rx.match(text, open_at)
                out.append((hm.group(1) if hm else "", open_at, k + 1))
            elif depth < 0:
                return out
        pos = k + 1


def _blocks(text, start, end, head):
    """The direct children `(head ...)` of the range text[start:end], in file order: (from, to) offsets."""
    return [(fa, fb) for h, fa, fb in _kids(text, start, end) if h == head]


def raw_nets(text):
    """Net names of tracks, arcs, vias and pads in file order, read from the file text by openpcbsi:
    KiCadFiles turns KiCad 10's name-only nets into net 0. Independent of the primary reader."""
    import re
    rx = re.compile(r'\(net (?:\d+ )?"((?:[^"\\]|\\.)*)"\)')

    def net_of(a, b):
        # the item's own (net ...), not one of a nested item
        depth, k = 0, a + 1
        while k < b:
            c = text[k]
            if c == '"':
                k = _skip_string(text, k)
            elif c == "(":
                depth += 1
                if depth == 1:
                    m = rx.match(text, k)
                    if m:
                        return m.group(1)
            elif c == ")":
                depth -= 1
            k += 1
        return ""
    root = _blocks(text, 0, len(text), "kicad_pcb")[0]
    kids = _kids(text, root[0] + 1, root[1] - 1)
    tops = {h: [(fa, fb) for hh, fa, fb in kids if hh == h] for h in ("segment", "arc", "via", "footprint", "zone")}
    # zones defined inside footprints are not the board's (KiCadFiles reads only the board's)
    import bisect
    starts = [a for a, _ in tops["footprint"]]
    def in_fp(pos):
        k = bisect.bisect_right(starts, pos) - 1
        return k >= 0 and tops["footprint"][k][0] < pos < tops["footprint"][k][1]
    tops["zone"] = [z for z in tops["zone"] if not in_fp(z[0])]
    res = {h: [net_of(a, b) for a, b in tops[h]] for h in ("segment", "arc", "via", "zone")}
    res["pads"] = [[net_of(a, b) for a, b in _blocks(text, fa + 1, fb - 1, "pad")] for fa, fb in tops["footprint"]]
    return res


def _children(text, a, b):
    """The direct children `(...)` of the block text[a:b], as (from, to) offsets."""
    out, depth, k, start = [], 0, a + 1, None
    while k < b - 1:
        c = text[k]
        if c == '"':
            k = _skip_string(text, k)
        elif c == "(":
            depth += 1
            if depth == 1:
                start = k
        elif c == ")":
            if depth == 1:
                out.append((start, k + 1))
            depth -= 1
        k += 1
    return out


def raw_placements(text):
    """Each board footprint's placement (x, y, angle), in file order, read from the file text by openpcbsi.
    Files before KiCad 10.99 write `(at x y angle)`; KiCad 10.99 (file version 20261031) writes
    `(transform (translate x y) (rotate angle) (scale 1 1))` instead, which KiCadFiles 1.0.5 does not read.
    The angle and the side (layer) keep their meaning. A scale other than 1 1, or a transform child not listed
    here, is refused rather than guessed."""
    import re
    num = r"(-?\d+(?:\.\d*)?(?:[eE][-+]?\d+)?)"
    rx = {"at": re.compile(r"\(at\s+" + num + r"\s+" + num + r"(?:\s+" + num + r")?\s*\)"),
          "translate": re.compile(r"\(translate\s+" + num + r"\s+" + num + r"\s*\)"),
          "rotate": re.compile(r"\(rotate\s+" + num + r"\s*\)"),
          "scale": re.compile(r"\(scale\s+" + num + r"\s+" + num + r"\s*\)")}
    root = _blocks(text, 0, len(text), "kicad_pcb")[0]
    out = []
    for fa, fb in _blocks(text, root[0] + 1, root[1] - 1, "footprint"):
        place = None
        for ca, cb in _children(text, fa, fb):
            head = text[ca + 1:cb].split(None, 1)[0].rstrip(")")
            if head == "at":
                m = rx["at"].fullmatch(text, ca, cb)
                if m:
                    place = (float(m.group(1)), float(m.group(2)), float(m.group(3) or 0.0))
            elif head == "transform":
                x = y = None
                ang, sc = 0.0, (1.0, 1.0)
                for ta, tb in _children(text, ca, cb):
                    th = text[ta + 1:tb].split(None, 1)[0].rstrip(")")
                    m = rx[th].fullmatch(text, ta, tb) if th in ("translate", "rotate", "scale") else None
                    if m is None:
                        raise ValueError(f"footprint at offset {fa}: transform child {text[ta:tb][:40]!r} is not read")
                    if th == "translate":
                        x, y = float(m.group(1)), float(m.group(2))
                    elif th == "rotate":
                        ang = float(m.group(1))
                    else:
                        sc = (float(m.group(1)), float(m.group(2)))
                if x is None:
                    raise ValueError(f"footprint at offset {fa}: transform without translate")
                if sc != (1.0, 1.0):
                    raise ValueError(f"footprint at offset {fa}: transform scale {sc} is not read")
                place = (x, y, ang)
        out.append(place)
    return out


def _v(x, default=None):
    return getattr(x, "value", x) if x is not None else default


def extract(board_path):
    use()
    from kicadfiles import KicadPcb, ParseStrictness
    from ..snapshot import _arc_points
    pcb = KicadPcb.from_file(board_path, ParseStrictness.SILENT)
    names = {n.number: n.name for n in (pcb.nets or [])}
    text = open(board_path, encoding="utf-8").read()
    rn = raw_nets(text) if not names else None
    placed = None

    def net(x):
        v = _v(x)
        if isinstance(v, str):
            return v
        return names.get(v, "") if v is not None else ""
    tracks = []
    pick = lambda kind, k, x: rn[kind][k] if rn and k < len(rn[kind]) else net(x)
    for k, s in enumerate(pcb.segments or []):
        tracks.append({"x1": s.start.x, "y1": s.start.y, "x2": s.end.x, "y2": s.end.y, "w": _v(s.width), "layer": s.layer.name,
                       "net": pick("segment", k, s.net)})
    for ka, a in enumerate(pcb.arcs or []):
        pts = _arc_points((a.start.x, a.start.y), (a.mid.x, a.mid.y), (a.end.x, a.end.y))
        for (x1, y1), (x2, y2) in zip(pts[:-1], pts[1:]):
            tracks.append({"x1": x1, "y1": y1, "x2": x2, "y2": y2, "w": _v(a.width), "layer": _v(a.layer), "net": pick("arc", ka, a.net), "arc": True})
    vias = [{"x": v.at.x, "y": v.at.y, "d": _v(v.size), "drill": _v(v.drill), "net": pick("via", k, v.net)} for k, v in enumerate(pcb.vias or [])]
    zones = []
    for kz, z in enumerate(pcb.zones or []):
        if "keepout" in getattr(z, "_parsed_fields", ()):
            continue
        zn = rn["zone"][kz] if rn and kz < len(rn["zone"]) else (z.net_name.value if z.net_name else "")
        for f in z.filled_polygons or []:
            pts = [(p.x, p.y) for p in f.pts.points]
            if len(pts) >= 3 and str(_v(f.layer)).endswith(".Cu"):          # copper fills only, as the other readers
                zones.append({"net": zn, "layer": _v(f.layer), "polys": [[pts]]})
    fps, pads = [], []
    for kf, fp in enumerate(pcb.footprints or []):
        props = {p.key: p.value for p in fp.properties or []}
        pnets = rn["pads"][kf] if rn and kf < len(rn["pads"]) else None
        ref = props.get("Reference", "")
        if getattr(fp, "at", None) is not None:
            fx, fy, fr = fp.at.x, fp.at.y, float(fp.at.angle or 0.0)
        else:
            # KiCad 10.99 writes the placement as a transform block, which KiCadFiles does not read
            if placed is None:
                placed = raw_placements(text)
                if len(placed) != len(pcb.footprints):
                    raise ValueError(f"{len(placed)} footprints in the file text, {len(pcb.footprints)} read by KiCadFiles")
            if placed[kf] is None:
                raise ValueError(f"footprint {ref or kf}: no placement in the file")
            fx, fy, fr = placed[kf]
        a = math.radians(-fr)
        c, s_ = math.cos(a), math.sin(a)
        fps.append({"ref": ref, "value": props.get("Value", ""), "fpid": fp.library_link or "", "x": fx, "y": fy,
                    "rot": fr, "side": "B" if fp.layer.name == "B.Cu" else "F"})
        for kp, p in enumerate(fp.pads or []):
            kind = {"thru_hole": "pth", "smd": "smd", "connect": "conn", "np_thru_hole": "npth"}.get(str(_v(p.type)), "other")
            x, y = fx + p.at.x * c - p.at.y * s_, fy + p.at.x * s_ + p.at.y * c
            drill = dy = 0.0
            if kind in ("pth", "npth") and "drill" in getattr(p, "_parsed_fields", ()):
                drill = float(p.drill.diameter or 0.0)
                dy = drill
                if p.drill.oval is not None and p.drill.width:
                    dy = float(p.drill.width)
            sz = (float(p.size.width), float(p.size.height))
            pnet = pnets[kp] if pnets is not None and kp < len(pnets) else (p.net.name if p.net else "")
            pads.append({"ref": ref, "num": str(p.number or ""), "net": pnet, "kind": kind, "x": x, "y": y,
                         "rot": float(p.at.angle or 0.0), "shape": str(_v(p.shape)), "anchor": list(sz), "sx": sz[0], "sy": sz[1],
                         "drill": drill, "drill_y": dy})
    allnets = {n.name for n in pcb.nets or [] if n.name} | {t["net"] for t in tracks if t["net"]} | {v["net"] for v in vias if v["net"]} \
        | {p["net"] for p in pads if p["net"]} | {z["net"] for z in zones if z["net"]}
    return {"reader": "kicadfiles", "net_names_from": "file text (openpcbsi)" if rn else "kicadfiles",
            "nets": {n: {} for n in allnets}, "tracks": tracks, "vias": vias,
            "zones": zones, "footprints": fps, "pads": pads}


def cross_check(primary, board_path):
    """The primary reading against KiCadFiles' on the fields KiCadFiles reads: compare.differences."""
    from . import compare
    other = extract(board_path)
    # a custom pad's size in the file is its anchor: compare that
    prim = dict(primary, pads=[dict(p, sx=p.get("anchor", [p["sx"], p["sy"]])[0], sy=p.get("anchor", [p["sx"], p["sy"]])[1])
                                for p in primary["pads"]])
    d = compare.differences(prim, other, fields=CROSS_CHECKED)
    d["not_cross_checked"] = list(NOT_CROSS_CHECKED)
    return d
