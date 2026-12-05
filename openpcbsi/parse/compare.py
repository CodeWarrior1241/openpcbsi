"""Two readings of one board compared item by item (plan phase 2): the file reader against KiCad's own
(the pcbnew golden snapshot of the reference corpus), or the cross-check parser against the primary.

    differences(a, b, fields=None) -> {"counts": {...}, "problems": [str], "compared": {...}}

`fields` limits the comparison to what the second reader can read (KiCadFiles reads a subset).
Tolerances: positions 1 um, sizes 2 um (custom pads 10 um, see CUSTOM_SIZE_TOL), polygon areas 1 % (KiCad's own polygons approximate arcs to
2 um), zone fill area 0.5 % per net and layer.
"""
import math
from collections import Counter, defaultdict

POS, SIZE, AREA_REL, ZONE_REL = 0.001, 0.002, 0.01, 0.005
TEARDROP_REL = 0.25
# KiCad's mask openings (pcbnew's TransformShapeToPolygon with ERROR_OUTSIDE) are grown by its 2 um arc
# tolerance on custom shapes: an opening may differ by that much per side between the two readings
MASK_GROW = 0.002
# KiCad's copper polygons (ERROR_INSIDE, 2 um) of a custom pad with a stroked primitive (a ring drawn as a stroked
# circle, a stroked arc) are approximated twice, the centre line and then the stroke: up to 2 x 2 um inside per
# side, 8 um across, where the file reader is within 1 um (a board's mounting-hole rings: 7.3919 mm
# from pcbnew against 7.3999 mm, the drawn 7.4 mm)
KICAD_ARC = 0.002
CUSTOM_SIZE_TOL = SIZE + 4 * KICAD_ARC


def _perim(polys):
    return sum(sum(math.hypot(r[i][0] - r[i - 1][0], r[i][1] - r[i - 1][1]) for i in range(len(r))) for poly in polys or [] for r in poly)


def _edge_tol(polys):
    return _perim(polys) * MASK_GROW * 1.1


def _area(polys):
    tot = 0.0
    for poly in polys or []:
        for k, r in enumerate(poly):
            if len(r) < 3:
                continue
            a = 0.5 * abs(sum(r[i][0] * r[i - 1][1] - r[i - 1][0] * r[i][1] for i in range(len(r))))
            tot += a if k == 0 else -a
    return tot


ALL = ("nets", "tracks", "vias", "zones", "footprints", "pads", "pad_polys", "mask", "paste", "outline", "stackup", "flash", "core", "protect", "gfx",
       "silk", "shapes")
# exact shapes (pad cores) come from the same numbers in both readers: they must agree to 10 nm
CORE_TOL = 1e-5


def differences(a, b, fields=None, limit=12):
    want = set(fields or ALL)
    probs, counts, compared = [], {}, defaultdict(int)

    def add(msg):
        if len(probs) < 400:
            probs.append(msg)
    if "nets" in want:
        na, nb = set(a["nets"]), set(b["nets"])
        counts["nets"] = (len(na), len(nb))
        for n in sorted(na ^ nb)[:limit]:
            add(f"net {n!r} only in {'the first' if n in na else 'the second'} reading")
    if "tracks" in want:
        # matched by distance (1 um), not by rounded keys: a coordinate like 176.37495 rounds to different
        # last digits through KiCad's integer nanometres and through the file's decimal text
        from scipy.spatial import cKDTree
        ta = [t for t in a["tracks"] if not t.get("arc")]
        tb = [t for t in b["tracks"] if not t.get("arc")]
        counts["track segments"] = (len(ta), len(tb))
        compared["tracks"] = len(ta)
        import numpy as np

        def ends(ts):
            return np.array([(t["x1"], t["y1"], t["x2"], t["y2"]) for t in ts]).reshape(-1, 4)
        A, B = ends(ta), ends(tb)
        used = np.zeros(len(tb), bool)
        miss_a = []
        if len(B):
            tree = cKDTree(np.r_[B, B[:, [2, 3, 0, 1]]])
            for i, t in enumerate(ta):
                hit = None
                for j in tree.query_ball_point(A[i], POS * 2):
                    jj = j % len(tb)
                    u = tb[jj]
                    if not used[jj] and u["layer"] == t["layer"] and u["net"] == t["net"] and abs(u["w"] - t["w"]) <= SIZE:
                        hit = jj
                        break
                if hit is None:
                    miss_a.append(t)
                else:
                    used[hit] = True
        else:
            miss_a = ta
        for t in miss_a[:limit]:
            add(f"track {(t['layer'], t['net'], round(t['x1'], 4), round(t['y1'], 4), round(t['x2'], 4), round(t['y2'], 4), t['w'])} only in the first reading")
        for j in np.flatnonzero(~used)[:limit]:
            t = tb[j]
            add(f"track {(t['layer'], t['net'], round(t['x1'], 4), round(t['y1'], 4), round(t['x2'], 4), round(t['y2'], 4), t['w'])} only in the second reading")
        la = sum(math.hypot(t["x2"] - t["x1"], t["y2"] - t["y1"]) for t in a["tracks"] if t.get("arc"))
        lb = sum(math.hypot(t["x2"] - t["x1"], t["y2"] - t["y1"]) for t in b["tracks"] if t.get("arc"))
        if abs(la - lb) > max(0.01, 0.001 * max(la, lb)):
            add(f"arc track length {la:.3f} mm against {lb:.3f} mm")
    if "vias" in want:
        key = lambda v: (round(v["x"] + 1e-7, 3), round(v["y"] + 1e-7, 3))     # vias sit on a coarser grid than tracks
        va, vb = {key(v): v for v in a["vias"]}, {key(v): v for v in b["vias"]}
        counts["vias"] = (len(va), len(vb))
        for k in set(va) | set(vb):
            if k not in va or k not in vb:
                add(f"via at {k} only in {'the first' if k in va else 'the second'} reading")
                continue
            x, y = va[k], vb[k]
            compared["vias"] += 1
            if abs(x["d"] - y["d"]) > SIZE or abs(x["drill"] - y["drill"]) > SIZE or x["net"] != y["net"]:
                add(f"via at {k}: {x['d']}/{x['drill']} {x['net']} against {y['d']}/{y['drill']} {y['net']}")
            if "flash" in want and set(x.get("flashed", [])) != set(y.get("flashed", [])):
                add(f"via at {k}: flashed on {sorted(x.get('flashed', []))} against {sorted(y.get('flashed', []))}")
            if "protect" in want and "protect" in x and "protect" in y and x["protect"] != y["protect"]:
                add(f"via at {k}: filling/capping/plugging {x['protect']} against {y['protect']}")
    if "zones" in want:
        # teardrops are zones that KiCad regenerates when it refills (kicad-cli does, as the editor does);
        # where a net and layer have teardrops, their area may differ by up to TEARDROP_REL of it
        za, zb, td = defaultdict(float), defaultdict(float), defaultdict(float)
        for z in a["zones"]:
            if not z.get("rule_area"):
                za[(z["net"], z["layer"])] += _area(z["polys"])
                if z.get("teardrop"):
                    td[(z["net"], z["layer"])] = max(td[(z["net"], z["layer"])], 0.0) + _area(z["polys"])
        tdb = defaultdict(float)
        for z in b["zones"]:
            if not z.get("rule_area"):
                zb[(z["net"], z["layer"])] += _area(z["polys"])
                if z.get("teardrop"):
                    tdb[(z["net"], z["layer"])] += _area(z["polys"])
        counts["zone fill (net, layer)"] = (len(za), len(zb))
        for k in set(za) | set(zb):
            x, y = za.get(k, 0.0), zb.get(k, 0.0)
            compared["zone fills"] += 1
            if abs(x - y) > max(0.01, ZONE_REL * max(x, y), TEARDROP_REL * max(td.get(k, 0.0), tdb.get(k, 0.0))):
                add(f"zone fill {k}: {x:.3f} mm2 against {y:.3f} mm2")
    if "footprints" in want:
        fa, fb = {f["ref"]: f for f in a["footprints"]}, {f["ref"]: f for f in b["footprints"]}
        counts["footprints"] = (len(fa), len(fb))
        for r in set(fa) | set(fb):
            if r not in fa or r not in fb:
                add(f"footprint {r} only in {'the first' if r in fa else 'the second'} reading")
                continue
            x, y = fa[r], fb[r]
            compared["footprints"] += 1
            if math.hypot(x["x"] - y["x"], x["y"] - y["y"]) > POS or abs(((x["rot"] - y["rot"]) + 180) % 360 - 180) > 1e-3 or x["side"] != y["side"]:
                add(f"footprint {r}: at ({x['x']:.4f}, {x['y']:.4f}) {x['rot']} {x['side']} against ({y['x']:.4f}, {y['y']:.4f}) {y['rot']} {y['side']}")
            for k in ("dnp", "smd", "placed", "in_bom", "board_only"):
                if k in x and k in y and bool(x[k]) != bool(y[k]):
                    add(f"footprint {r}: {k} {x[k]} against {y[k]}")
            if x.get("value") != y.get("value") or x.get("fpid") != y.get("fpid"):
                add(f"footprint {r}: value/footprint {x.get('value')}/{x.get('fpid')} against {y.get('value')}/{y.get('fpid')}")
    if "pads" in want:
        key = lambda p: (p["ref"], str(p["num"]), round(p["x"], 4), round(p["y"], 4))
        pa, pb = defaultdict(list), defaultdict(list)
        for p in a["pads"]:
            pa[key(p)].append(p)
        for p in b["pads"]:
            pb[key(p)].append(p)
        # a pad whose position lies on a rounding boundary can fall into the next 0.1 um cell in the other
        # reading (a turned footprint's floating point): match it to the neighbouring cell
        for k in [k for k in pb if k not in pa]:
            for dx in (-1e-4, 0.0, 1e-4):
                for dy in (-1e-4, 0.0, 1e-4):
                    n = (k[0], k[1], round(k[2] + dx, 4), round(k[3] + dy, 4))
                    if n != k and n in pa and len(pa[n]) > len(pb.get(n, [])):
                        pb[n].extend(pb.pop(k))
                        break
                else:
                    continue
                break
        counts["pads"] = (len(a["pads"]), len(b["pads"]))
        for k in set(pa) | set(pb):
            if len(pa.get(k, [])) != len(pb.get(k, [])):
                add(f"pad {k}: {len(pa.get(k, []))} against {len(pb.get(k, []))}")
                continue
            order = lambda p: (p.get("kind", ""), p.get("anchor", [0, 0])[0], p.get("anchor", [0, 0])[1],
                               tuple(sorted(p.get("layers") or [])) if "flash" in want else (),
                               tuple(sorted(p.get("mask") or {})) if "mask" in want else (), _area(p.get("poly")))
            for x, y in zip(sorted(pa[k], key=order), sorted(pb[k], key=order)):
                compared["pads"] += 1
                if x["kind"] != y["kind"] or x["net"] != y["net"]:
                    add(f"pad {k}: {x['kind']} {x['net']} against {y['kind']} {y['net']}")
                stol = CUSTOM_SIZE_TOL if x.get("shape") == "custom" else SIZE
                if abs(x["sx"] - y["sx"]) > stol or abs(x["sy"] - y["sy"]) > stol:
                    add(f"pad {k} ({x.get('shape')}): size {x['sx']:.4f} x {x['sy']:.4f} against {y['sx']:.4f} x {y['sy']:.4f}")
                if abs(x.get("drill", 0) - y.get("drill", 0)) > SIZE or abs((x.get("drill_y") or 0) - (y.get("drill_y") or 0)) > SIZE:
                    add(f"pad {k}: drill {x.get('drill')} x {x.get('drill_y')} against {y.get('drill')} x {y.get('drill_y')}")
                if "flash" in want and set(x.get("layers", [])) != set(y.get("layers", [])):
                    add(f"pad {k}: copper on {x['layers']} against {y['layers']}")
                if "core" in want and ("core" in x or "core" in y):
                    for ln in sorted(set((x.get("layer_core") or {}) | (y.get("layer_core") or {}))) or [None]:
                        cx_ = (x.get("layer_core") or {}).get(ln) if ln else x.get("core")
                        cy_ = (y.get("layer_core") or {}).get(ln) if ln else y.get("core")
                        if (cx_ is None) != (cy_ is None) or (cx_ and ((cx_["pts"] is None) != (cy_["pts"] is None))):
                            add(f"pad {k}{' ' + ln if ln else ''}: exact shape {cx_} against {cy_}")
                        elif cx_ and cx_["pts"] is not None and (abs(cx_["r"] - cy_["r"]) > CORE_TOL or len(cx_["pts"]) != len(cy_["pts"]) or
                                                                 max(math.hypot(u[0] - v[0], u[1] - v[1]) for u, v in zip(cx_["pts"], cy_["pts"])) > CORE_TOL):
                            add(f"pad {k}{' ' + ln if ln else ''}: exact shape r {cx_['r']:.4f} {cx_['pts']} against r {cy_['r']:.4f} {cy_['pts']}")
                if "pad_polys" in want:
                    ax, ay = _area(x["poly"]), _area(y["poly"])
                    # KiCad's own polygons lie up to 2 um inside an arc: about 1 % of a 0.45 mm round pad
                    if abs(ax - ay) > max(1e-4, AREA_REL * max(ax, ay), _perim(y["poly"]) * MASK_GROW):
                        add(f"pad {k} ({x.get('shape')}): copper area {ax:.4f} against {ay:.4f} mm2")
                    # padstacks: every copper layer's own shape
                    lx, ly = x.get("layer_poly") or {}, y.get("layer_poly") or {}
                    if bool(lx) != bool(ly):
                        add(f"pad {k}: a padstack in {'the first' if lx else 'the second'} reading only")
                    for ln in set(lx) | set(ly):
                        ax, ay = _area(lx.get(ln)), _area(ly.get(ln))
                        if abs(ax - ay) > max(1e-4, AREA_REL * max(ax, ay), _perim(ly.get(ln)) * MASK_GROW):
                            add(f"pad {k}: copper on {ln} {ax:.4f} against {ay:.4f} mm2 (padstack)")
                if "mask" in want:
                    for m in set(x.get("mask", {})) | set(y.get("mask", {})):
                        ax, ay = _area(x.get("mask", {}).get(m, {}).get("polys")), _area(y.get("mask", {}).get(m, {}).get("polys"))
                        # pcbnew's mask polygons of custom pads with stroked primitives are grown further than KiCad
                        # plots them (checked against KiCad's own Gerber): up to 8 um per side is allowed there
                        grow_ = 0.008 if x.get("shape") == "custom" else MASK_GROW
                        tol_ = _perim(y.get("mask", {}).get(m, {}).get("polys")) * grow_ * 1.1
                        if abs(ax - ay) > max(1e-4, AREA_REL * max(ax, ay), tol_):
                            add(f"pad {k} ({x.get('shape')}): {m} opening {ax:.4f} against {ay:.4f} mm2")
                if "paste" in want:
                    for m in set(x.get("paste_poly", {})) | set(y.get("paste_poly", {})):
                        ax, ay = _area(x.get("paste_poly", {}).get(m)), _area(y.get("paste_poly", {}).get(m))
                        if abs(ax - ay) > max(1e-4, AREA_REL * max(ax, ay)):
                            add(f"pad {k} ({x.get('shape')}): {m} aperture {ax:.4f} against {ay:.4f} mm2")
    if "gfx" in want and ("copper_gfx" in a or "copper_gfx" in b):
        # graphics and text on copper: the copper they make, per layer (strokes as capsules, filled shapes
        # and text polygons as polygons); KiCad's text polygons lie up to 2 um inside the strokes
        try:
            from . import use
            use()
            from shapely import geometry, ops

            def layer_geo(snap):
                out = {}
                for g in snap.get("copper_gfx", []):
                    parts = []
                    for x1, y1, x2, y2, w, *_ in g["segs"] + g["arcs"]:
                        parts.append((geometry.LineString([(x1, y1), (x2, y2)]) if (x1, y1) != (x2, y2) else geometry.Point(x1, y1)).buffer(w / 2, quad_segs=16))
                    parts += [geometry.Polygon(pl[0], pl[1:]).buffer(0) for pl in g["polys"] if len(pl[0]) >= 3]
                    if parts:
                        out.setdefault(g["layer"], []).extend(parts)
                return {k: ops.unary_union(v) for k, v in out.items()}
            ga, gb = layer_geo(a), layer_geo(b)
            counts["copper graphics layers"] = (len(ga), len(gb))
            for ln in set(ga) | set(gb):
                A, B = ga.get(ln), gb.get(ln)
                compared["copper graphics"] += 1
                if A is None or B is None:
                    add(f"copper graphics on {ln} only in {'the first' if B is None else 'the second'} reading")
                    continue
                tol = max(1e-3, AREA_REL * max(A.area, B.area), max(A.length, B.length) * MASK_GROW)
                if A.symmetric_difference(B).area > tol:
                    add(f"copper graphics on {ln}: {A.area:.4f} against {B.area:.4f} mm2 ({A.symmetric_difference(B).area:.4f} mm2 differ)")
        except ImportError:
            pass
    if "shapes" in want and ("mask_shapes" in a or "paste_shapes" in a):
        # openings and paste beyond the pads: graphics and zones on the mask and paste layers, per layer
        try:
            from . import use
            use()
            from shapely import geometry, ops

            def layer_union(items, ln):
                parts = [geometry.Polygon(pl[0], pl[1:]).buffer(0) for s_ in items if s_["layer"] == ln for pl in s_["polys"] if len(pl[0]) >= 3]
                return ops.unary_union(parts) if parts else None
            for key in ("mask_shapes", "paste_shapes"):
                if key not in a or key not in b:
                    continue
                for ln in sorted({s_["layer"] for s_ in a[key] + b[key]}):
                    A, B = layer_union(a[key], ln), layer_union(b[key], ln)
                    compared[key.replace("_", " ")] += 1
                    if A is None or B is None:
                        add(f"{key.replace('_', ' ')} on {ln} only in {'the first' if B is None else 'the second'} reading")
                        continue
                    # KiCad's polygons of arcs lie up to 2 um off the true curve
                    tol = max(1e-3, AREA_REL * max(A.area, B.area), max(A.length, B.length) * MASK_GROW)
                    if A.symmetric_difference(B).area > tol:
                        add(f"{key.replace('_', ' ')} on {ln}: {A.area:.4f} against {B.area:.4f} mm2 ({A.symmetric_difference(B).area:.4f} mm2 differ)")
        except ImportError:
            pass
    if "silk" in want and "silk" in a and "silk" in b:
        # the silkscreen: graphics per layer as areas (strokes as capsules), text as (layer, part, height,
        # stroke width), since the readers draw text differently (KiCad's polygons, a stroke font). Knockout
        # text and text boxes, which the file reader leaves out, are counted, not compared.
        skip = lambda g: g.get("knockout") or g.get("textbox")
        ta = sorted((g["layer"], g.get("ref") or "", round(g.get("text_h") or 0, 3), round(g.get("thickness") or 0, 3))
                    for g in a["silk"] if g.get("text") is not None and not skip(g))
        tb = sorted((g["layer"], g.get("ref") or "", round(g.get("text_h") or 0, 3), round(g.get("thickness") or 0, 3))
                    for g in b["silk"] if g.get("text") is not None and not skip(g))
        counts["silk texts"] = (len(ta), len(tb))
        counts["silk texts not read by the file reader"] = (sum(1 for g in a["silk"] if skip(g)), sum(1 for g in b["silk"] if skip(g)))
        compared["silk texts"] += len(ta)
        if ta != tb:
            from collections import Counter
            ca, cb = Counter(ta), Counter(tb)
            only = list((ca - cb).elements())[:3] + list((cb - ca).elements())[:3]
            add(f"silkscreen text: {len(ta)} against {len(tb)} items; differing (layer, part, height, width): {only}")
        try:
            from . import use
            use()
            from shapely import geometry, ops

            def silk_geo(snap):
                out = {}
                for g in snap["silk"]:
                    if g.get("text") is not None:
                        continue
                    parts = [(geometry.LineString([(x1, y1), (x2, y2)]) if (x1, y1) != (x2, y2) else geometry.Point(x1, y1)).buffer(max(w, 1e-4) / 2, quad_segs=16)
                             for x1, y1, x2, y2, w, *_ in g["segs"] + g["arcs"]]
                    parts += [geometry.Polygon(pl[0], pl[1:]).buffer(0) for pl in g["polys"] if len(pl[0]) >= 3]
                    if parts:
                        out.setdefault(g["layer"], []).extend(parts)
                return {k: ops.unary_union(v) for k, v in out.items()}
            sa, sb = silk_geo(a), silk_geo(b)
            for ln in set(sa) | set(sb):
                A, B = sa.get(ln), sb.get(ln)
                compared["silk graphics"] += 1
                if A is None or B is None:
                    add(f"silkscreen graphics on {ln} only in {'the first' if B is None else 'the second'} reading")
                    continue
                tol = max(1e-3, AREA_REL * max(A.area, B.area), max(A.length, B.length) * MASK_GROW)
                if A.symmetric_difference(B).area > tol:
                    add(f"silkscreen graphics on {ln}: {A.area:.4f} against {B.area:.4f} mm2 ({A.symmetric_difference(B).area:.4f} mm2 differ)")
        except ImportError:
            pass
    if "outline" in want:
        oa, ob = _area(a["outline"]), _area(b["outline"])
        counts["outline mm2"] = (round(oa, 3), round(ob, 3))
        if abs(oa - ob) > max(0.01, 0.0005 * max(oa, ob)):
            add(f"board outline {oa:.3f} mm2 against {ob:.3f} mm2")
    if "stackup" in want:
        ta = [(l["name"], l.get("thickness")) for l in a["stackup"]]
        tb = [(l["name"], l.get("thickness")) for l in b["stackup"]]
        if ta != tb:
            add(f"stackup differs: {ta} against {tb}")
        if abs((a.get("board_thickness") or 0) - (b.get("board_thickness") or 0)) > SIZE:
            add(f"board thickness {a.get('board_thickness')} against {b.get('board_thickness')}")
    return {"counts": counts, "problems": probs, "compared": dict(compared)}
