"""Layout stage (#29): placement, routing or final.

The stage is `placement` when no signal track exists yet, `routing` while any net with two or more pads
is incomplete, `final` otherwise. During placement and routing, findings that only say "this is not
connected yet" become `pending` instead of `fail`.

T5: which nets are incomplete comes from KiCad's own connectivity when its DRC ran in the same evaluation
(its `unconnected_items`: KiCad is the authority on what is connected). Without that DRC, from the board's
copper by shape: pads by their outlines, tracks by their width, vias on every copper layer they span, zone
fills by their polygons, joined where they overlap on a layer. (The first version joined a pad by a circle at
its centre and a via only on its end layers: on a routed 8-layer board it found 155 nets "incomplete" that
KiCad's DRC found connected.)
"""
import re
from collections import defaultdict


class _UF:
    def __init__(self):
        self.p = {}

    def find(self, a):
        p = self.p
        p.setdefault(a, a)
        while p[a] != a:
            p[a] = p[p[a]]
            a = p[a]
        return a

    def union(self, a, b):
        ra, rb = self.find(a), self.find(b)
        if ra != rb:
            self.p[ra] = rb


def from_drc(drc):
    """Incomplete nets and unconnected count from a KiCad DRC report (dict or path), or None."""
    if isinstance(drc, str):
        import json
        import os
        if not os.path.exists(drc):
            return None
        drc = json.load(open(drc))
    if not isinstance(drc, dict):
        return None
    items = drc.get("unconnected_items", [])
    nets = set()
    for v in items:
        for it in v.get("items", []):
            nets.update(re.findall(r"\[([^\]]+)\]", it.get("description", "")))
    return {"incomplete_nets": sorted(nets), "unrouted_pads": len(items), "stage_source": "kicad drc"}


def _layer_span(snap, top, bot):
    order = snap.get("copper_layers") or []
    if top in order and bot in order:
        a, b = sorted((order.index(top), order.index(bot)))
        return order[a:b + 1]
    return [top, bot]


def _geometry(snap):
    """From the copper by shape (shapely, from kicad-monkey's dependencies): incomplete nets, open pads."""
    from .parse import use
    use()
    from shapely import geometry, strtree
    by_net = defaultdict(lambda: {"pads": [], "tracks": [], "vias": [], "zones": []})
    for i, p in enumerate(snap["pads"]):
        if p["net"]:
            by_net[p["net"]]["pads"].append(i)
    for i, t in enumerate(snap["tracks"]):
        if t["net"]:
            by_net[t["net"]]["tracks"].append(i)
    for i, v in enumerate(snap["vias"]):
        if v["net"]:
            by_net[v["net"]]["vias"].append(i)
    for i, z in enumerate(snap["zones"]):
        if z.get("net") and z.get("polys") and not z.get("rule_area"):
            by_net[z["net"]]["zones"].append(i)
    allcu = snap.get("copper_layers") or []
    incomplete, open_pads = [], 0
    for net, it in by_net.items():
        if len(it["pads"]) < 2:
            continue
        items = []                    # (layer, geometry, node)
        for i in it["pads"]:
            p = snap["pads"][i]
            polys = [geometry.Polygon(poly[0], poly[1:]) for poly in (p.get("poly") or []) if poly and len(poly[0]) >= 3]
            g = polys[0] if len(polys) == 1 else (geometry.MultiPolygon(polys) if polys else None)
            if g is None or not g.is_valid:
                g = geometry.Point(p["x"], p["y"]).buffer(max(p.get("sx") or 0, p.get("sy") or 0, 0.01) / 2)
            for l in (p["layers"] or allcu):
                items.append((l, g, ("p", i)))
        for i in it["tracks"]:
            t = snap["tracks"][i]
            g = geometry.LineString([(t["x1"], t["y1"]), (t["x2"], t["y2"])]).buffer(max(t["w"], 1e-3) / 2, quad_segs=4)
            items.append((t["layer"], g, ("t", i)))
        for i in it["vias"]:
            v = snap["vias"][i]
            g = geometry.Point(v["x"], v["y"]).buffer(v["d"] / 2, quad_segs=4)
            for l in _layer_span(snap, *v["span"]):
                items.append((l, g, ("v", i)))
        for i in it["zones"]:
            z = snap["zones"][i]
            for j, poly in enumerate(z["polys"]):
                if poly and len(poly[0]) >= 3:
                    g = geometry.Polygon(poly[0], poly[1:])
                    if not g.is_valid:
                        g = g.buffer(0)
                    items.append((z["layer"], g, ("z", i, j)))
        uf = _UF()
        by_layer = defaultdict(list)
        for k, (l, g, node) in enumerate(items):
            by_layer[l].append(k)
            uf.find(node)
        for l, ks in by_layer.items():
            geoms = [items[k][1] for k in ks]
            tree = strtree.STRtree(geoms)
            for a, k in enumerate(ks):
                for b in tree.query(geoms[a], predicate="intersects"):
                    if b > a:
                        uf.union(items[k][2], items[ks[b]][2])
        roots = defaultdict(list)
        for i in it["pads"]:
            roots[uf.find(("p", i))].append(i)
        if len(roots) > 1:
            incomplete.append(net)
            open_pads += sum(len(v) for v in sorted(roots.values(), key=len)[:-1])
    return {"incomplete_nets": sorted(incomplete), "unrouted_pads": open_pads, "stage_source": "openpcbsi geometry"}


def analyse(snap, drc=None):
    """{stage, incomplete_nets, unrouted_pads, stage_source}. `drc`: the KiCad DRC report of this board
    (a dict or the path of kicad_drc.json), used when it exists."""
    res = from_drc(drc) if drc is not None else None
    if res is None:
        res = _geometry(snap)
    signal_tracks = [t for t in snap["tracks"] if t["net"]]
    res["stage"] = "placement" if not signal_tracks else ("routing" if res["incomplete_nets"] else "final")
    return res
