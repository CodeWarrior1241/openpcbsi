"""Layout-quality measures LQ1-LQ7, and the score of a layout against a reference layout of the same design (LQ8).

The measures are those of RealPCB's grader (Esuna Labs, github.com/esunalabs/realpcb, tests/verify.py, Apache-2.0),
which judges an agent's layout of a production board against the layout the board's engineer released. They are
rebuilt here on openpcbsi's board model (no shapely), with one change noted below (pin types).

They are rankings. Each item is measured and listed; nothing passes or fails unless `[rules.layout.judge]` gives a
limit with a source that can be checked (as `[dfm.judge]`). The reference figures RealPCB quotes (a crystal within
15 mm of its IC, a supply pin's own capacitor within a 10 mm loop, a converter's input loop within 15 mm) were
measured on production layouts that are not published: an item beyond one is listed at severity info, naming the
figure, and the check's status is "not judged".

What the nets are for is read from the netlist alone (which parts sit on a net and how they are wired, never the
copper), so it is the same for every layout of a design:
  ground      the configured reference nets, and nets named as ground (GND, AGND, VSS, 0V, ...)
  rails       a net (not ground, not a switch node) with two or more capacitors to ground that reaches an IC, fuse,
              ferrite or inductor, or with one capacitor to ground and two or more ICs; and the nets one or two
              series fuses, ferrites or inductors further out
  switch node a net joining a two-pad inductor and a regulator part (U, IC, Q, D, T, PS, REG, VREG with 3 pads or
              more), with no fuse and no capacitor to ground on it
  sensitive   the inverting input of an op-amp stage with a feedback part (5, 8 or 14 pads in the standard op-amp
              pin-out, supply pins on rails), and the nets of a crystal
  supply pin  an IC pin on a rail or on a net named as a supply. Unlike RealPCB, a pin whose KiCad pin type says it
              is a signal (input, output, bidirectional, tri-state, open collector or emitter, no connect) is not one:
              an enable or address pin tied to a rail has no capacitor of its own
Parts marked do-not-populate are left out (RealPCB counts them: an unfitted capacitor decouples nothing). Each of the
three differences from RealPCB has a switch (PINTYPE_FILTER, RELIEF_ENTRIES, FITTED_ONLY) that gives RealPCB's reading,
with which acceptance test #98 compares these measures with the figures its grader recorded for its public boards.

Measures (one drc rule result each; the metrics are what `compare` scores):
  LQ1 decap_loop      per IC supply pin: pin to the nearest capacitor to ground on its net (+1.6 mm if on the other
                      side), plus that capacitor's ground pad back to ground (the nearer of a ground pin of the IC and
                      a ground via or through-hole ground pad in a ground pour, at most 10 mm). Worst pin per IC and net.
                      Unlike RealPCB, a via or pad joined to the pour by thermal spokes is in it (RELIEF_ENTRIES)
  LQ2 decap_wiring    the same loop along the copper: a pin is wired directly when the copper way is at most 2 x its
                      straight-line loop or 5 mm longer than it
  LQ3 regulator_loop  a switching converter's input loop (supply pin, its capacitor, back to the regulator's or its
                      low-side switch's ground) and a linear regulator's capacitor loops, from part positions
  LQ4 switch_node     copper area of each switch node (tracks, pours and copper shapes; pads not counted)
  LQ5 crystal         crystal pad to the IC pin it drives
  LQ6 sensitive_node  track length of each sensitive net (+2 mm per via), and its copper within 0.5 mm of another
                      signal's tracks and vias on the same layer
  LQ7 ground_share    share of outer-layer signal track copper with a ground or poured-net plane under it (the next
                      layer in; on a 2-layer board, a pour on the other side)
  layout_board        board-level figures: track length, signal vias, parts near the edge, parts per side, completion
"""
import heapq
import math
import os
import re
import statistics
from collections import defaultdict

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from . import geom
from .drc import _pad_via_dist, finding, result

# ground and supply names: RealPCB's expressions
GND_NAME = re.compile(r"(^|[^A-Z])(GND|GNDA|GNDD|GNDPWR|GROUND|VSS|EARTH|AGND|DGND|FGND|PGND|SGND)([^A-Z]|$)"
                      r"|(^|[^A-Z0-9.])0V([^A-Z]|$)", re.I)
SUPPLY_NAME = re.compile(r"^[+-]?\d+(\.\d+)?V\d*[A-Z]*$|^[+-]\d|VCC|VDD|VEE|VIN|VOUT|VBUS|VBAT|VREG|\dV\d", re.I)
LOGIC_SUPPLY = re.compile(r"^(DV(CC|DD)(IO)?|V(CC|DD)_?IO|IOV(CC|DD)|VIO|VL|VLOGIC)$", re.I)
CAP = re.compile(r"C[UPABEDX]?$")                  # capacitor reference prefixes (CN, CR: connectors, diodes)
REGULATOR = {"U", "IC", "Q", "D", "T", "PS", "REG", "VREG"}
OPAMP_PINS = {5: ([(1, 4, 3)], (2, 5)), 8: ([(1, 2, 3), (7, 6, 5)], (4, 8)),
              14: ([(1, 2, 3), (7, 6, 5), (8, 9, 10), (14, 13, 12)], (11, 4))}   # (out, inv, non-inv), (V-, V+)
SIGNAL_PINTYPES = ("input", "output", "bidirectional", "tri_state", "open_collector", "open_emitter", "no_connect")
SIDE_MM = 1.6                    # a capacitor on the other side: the board's thickness, as RealPCB adds it
BACK_MAX_MM = 10.0               # a capacitor's way back to ground is taken as at most this
VIA_HOP_MM = 0.25                # the copper way: what passing into or out of a via adds
BASIS = "RealPCB reference figure (production layouts, not published): a ranking, not a limit"
# A ground via or through-hole ground pad joined to a pour by thermal spokes reaches the plane there: it counts as a
# ground entry. RealPCB tests only the pad's centre against the pour, which a thermal relief leaves out (False gives
# its reading, for comparing with its recorded figures).
RELIEF_ENTRIES = True
# A pin whose KiCad pin type says it is a signal is not a supply pin (False: every pin on a supply net, as RealPCB)
PINTYPE_FILTER = True
# A part marked do-not-populate is not on the board (False: counted, as RealPCB counts it)
FITTED_ONLY = True
MAX_CELLS = 6e6                  # pour rasters: the cell grows on a large board so a layer stays below this


def prefix(ref):
    m = re.match(r"[A-Za-z]+", ref or "")
    return m.group(0).upper() if m else ""


# ------------------------------------------------------------------------------------------------
class Roles:
    """What the nets are for, from the netlist alone (see the module docstring)."""

    def __init__(self, b, cfg):
        self.b = b
        self.fps = {r: f for r, f in b.fps.items() if not (FITTED_ONLY and f.get("dnp"))}
        self.pads = {r: [p for p in b.pads_by_ref.get(r, [])] for r in self.fps}
        self.on = defaultdict(list)                  # net -> [(ref, pad)]
        for r, ps in self.pads.items():
            for p in ps:
                if p["net"]:
                    self.on[p["net"]].append((r, p))
        refs = set(cfg.reference_nets)
        self.ground = {n for n in self.on if n in refs or GND_NAME.search(n)} | (refs & set(b.net_id))
        self.switch = self._switch_nodes()
        switching = {s["net"] for s in self.switch}
        self.rails = self._rails(switching)
        self.sensitive, self.opamps, self.crystals = self._sensitive()
        names = set(b.net_names[1:])
        self.pairs = set()
        for n in names:
            m = cfg.partner(n, names)
            if m:
                self.pairs |= {n, m}

    def gnd(self, net):
        return net in self.ground

    def n(self, ref):
        return len(self.pads.get(ref, ()))

    def is_ic(self, ref, min_pads=5):
        return prefix(ref) in ("U", "IC") and self.n(ref) >= min_pads

    def is_cap(self, ref):
        return bool(CAP.match(prefix(ref))) and self.n(ref) == 2

    def gcap(self, ref):
        return self.is_cap(ref) and any(self.gnd(q["net"]) for q in self.pads[ref])

    def supply(self, net):
        return bool(net) and not self.gnd(net) and (net in self.rails or bool(SUPPLY_NAME.search(net)))

    def _switch_nodes(self):
        out = []
        for r in sorted(self.fps):
            if prefix(r) != "L" or self.n(r) != 2:
                continue
            for p in self.pads[r]:
                net = p["net"]
                if not net or self.gnd(net):
                    continue
                others = [(r2, p2) for r2, p2 in self.on[net] if r2 != r]
                if any(prefix(r2) == "F" for r2, _ in others) or any(self.gcap(r2) for r2, _ in others):
                    continue
                reg = [(r2, p2) for r2, p2 in others if self.n(r2) >= 3 and prefix(r2) in REGULATOR]
                if reg:
                    out.append({"inductor": r, "net": net, "reg": reg})
        return out

    def _rails(self, switching):
        rails = set()
        for net, pl in self.on.items():
            if self.gnd(net) or net in switching:
                continue
            caps = {r for r, _ in pl if self.gcap(r)}
            ics = {r for r, _ in pl if self.is_ic(r)}
            series = any(prefix(r) in ("F", "FB", "L") and self.n(r) == 2 for r, _ in pl)
            if (len(caps) >= 2 and (ics or series)) or (caps and len(ics) >= 2):
                rails.add(net)
        for _ in range(2):                          # the power entry: one or two series parts further out
            more = set()
            for r in self.fps:
                if prefix(r) in ("F", "FB", "L") and self.n(r) == 2:
                    a, c = self.pads[r][0]["net"], self.pads[r][1]["net"]
                    for x, y in ((a, c), (c, a)):
                        if x in rails and y and y not in rails and not self.gnd(y) and y not in switching:
                            more.add(y)
            rails |= more
        return rails

    def _sensitive(self):
        linked = defaultdict(set)                   # net -> nets one resistor or capacitor away
        for r in self.fps:
            if self.n(r) == 2 and (prefix(r).startswith("R") or self.is_cap(r)):
                a, c = self.pads[r][0]["net"], self.pads[r][1]["net"]
                if a and c and a != c:
                    linked[a].add(c)
                    linked[c].add(a)
        sensitive, opamps, crystals = set(), [], []
        for r in sorted(self.fps):
            if not self.is_ic(r) or self.n(r) not in OPAMP_PINS:
                continue
            net = {p["num"]: p["net"] for p in self.pads[r]}
            stages, (vneg, vpos) = OPAMP_PINS[self.n(r)]
            vn, vp = net.get(str(vneg)), net.get(str(vpos))
            if not ((vn and (self.gnd(vn) or vn in self.rails)) and vp in self.rails):
                continue
            found = False
            for out, inv, _ in stages:
                o, i = net.get(str(out)), net.get(str(inv))
                if o and i and o != i and i in linked[o] and not self.gnd(i) and i not in self.rails:
                    sensitive.add(i)
                    found = True
                found |= bool(o) and o == i
            if found:
                opamps.append(r)
        for r in sorted(self.fps):
            if prefix(r) in ("Y", "X", "XTAL") and self.n(r) in (2, 4):
                for p in self.pads[r]:
                    n = p["net"]
                    if n and not self.gnd(n) and n not in self.rails and len(self.on[n]) <= 4 \
                            and any(self.is_ic(r2) for r2, _ in self.on[n]):
                        sensitive.add(n)
                        crystals.append((r, n))
        return sensitive, opamps, crystals

    def describe(self):
        return {"ground": sorted(self.ground), "rails": sorted(self.rails),
                "switch_nodes": [f"{s['inductor']}:{s['net']}" for s in self.switch],
                "sensitive": sorted(self.sensitive), "opamps": self.opamps,
                "crystals": [f"{r}:{n}" for r, n in self.crystals]}


def _d(p, q):
    return math.hypot(p["x"] - q["x"], p["y"] - q["y"])


def _side(ctx, ref):
    return ctx.b.fps[ref].get("side", "F")


# ------------------------------------------------------------------------------------------------
# pours: net ids of zone fills and copper shapes per layer, on a raster of cell_mm (cached on the context)
def zone_raster(ctx, li):
    cache = ctx.__dict__.setdefault("_lq_zone", {})
    if li not in cache:
        b = ctx.b
        if "_lq_grid" not in ctx.__dict__:
            x0, y0, x1, y1 = b.bbox
            res = max(ctx.cfg["rules"]["layout"]["cell_mm"], math.sqrt((x1 - x0 + 1) * (y1 - y0 + 1) / MAX_CELLS))
            ctx._lq_grid = geom.Grid(x0 - 0.5, y0 - 0.5, x1 + 0.5, y1 + 0.5, res)
        g = ctx._lq_grid
        r = np.zeros(g.shape, np.int16)
        lname = b.layers[li]
        for z in sorted((z for z in b.zones if z["layer"] == lname), key=lambda z: z.get("priority", 0)):
            rings = [ring for poly in z["polys"] for ring in poly]
            if rings:
                r[geom.raster_rings(g, rings)] = z["net_id"]
        for gp in b.gfx_polys:
            if gp["layer"] == li:
                r[geom.raster_rings(g, [ring for poly in gp["polys"] for ring in poly])] = gp["net_id"]
        cache[li] = r
    return cache[li]


def pour_labels(ctx, net_id, li):
    """Connected pieces of the net's pours on a layer: a label array (0 = no pour of the net)."""
    cache = ctx.__dict__.setdefault("_lq_labels", {})
    if (net_id, li) not in cache:
        m = zone_raster(ctx, li) == net_id
        cache[(net_id, li)] = ndimage.label(m)[0] if m.any() else None
    return cache[(net_id, li)]


def _ring(x, y, r, n=16):
    a = np.linspace(0, 2 * np.pi, n, endpoint=False)
    return np.r_[x, x + r * np.cos(a), x + (r + 0.3) * np.cos(a)], np.r_[y, y + r * np.sin(a), y + (r + 0.3) * np.sin(a)]


def pour_pieces_at(ctx, net_id, li, x, y, r=0.0):
    """Labels of the net's pour pieces on layer li at (x, y), or touching a circle of radius r round it (a pad or via
    with a thermal relief has no pour under its centre: the pour reaches it at its spokes)."""
    lab = pour_labels(ctx, net_id, li)
    if lab is None:
        return set()
    xs, ys = _ring(x, y, r + 0.3) if r > 0 else (np.array([x]), np.array([y]))
    v = ctx._lq_grid.sample(lab, xs, ys)
    return {int(k) for k in v if k}


# ------------------------------------------------------------------------------------------------
class CopperGraph:
    """One net's copper as a graph, for the way along it in mm (RealPCB's CopperGraph on openpcbsi's model). Its
    nodes are the net's pads, vias and track ends; a track joins its two ends at its length (and an end lying on
    another track's length joins that track's ends); a via joins every layer it spans, VIA_HOP_MM in and as much
    out; a pad joins the tracks that end on it and the vias in it. A pour (or copper shape) joins everything that
    touches it at the straight distance between them, as current spreads in a plane."""

    def __init__(self, ctx, net):
        b = ctx.b
        self.xy, self.adj, self.pad_node = [], defaultdict(list), {}
        nid = b.net_id.get(net, 0)
        nl = len(b.layers)
        pour = defaultdict(list)                       # (layer, piece) -> nodes

        def node(x, y):
            self.xy.append((float(x), float(y)))
            return len(self.xy) - 1

        def edge(u, v, w):
            self.adj[u].append((v, float(w)))
            self.adj[v].append((u, float(w)))
        pads = b.pads_of(net)
        for p in pads:
            u = node(p["x"], p["y"])
            self.pad_node[id(p)] = u
            lays = range(nl) if p["kind"] == "pth" else p["layer_ids"]
            for li in lays:
                for k in pour_pieces_at(ctx, nid, li, p["x"], p["y"], max(p["sx"], p["sy"]) / 2):
                    pour[(li, k)].append(u)
        V = b.vias
        vk = list(b.vias_of(net))
        via_node = self.via_node = {}
        for k in vk:
            u = node(V["x"][k], V["y"][k])
            via_node[k] = u
            for li in range(int(V["top"][k]), int(V["bot"][k]) + 1):
                for q in pour_pieces_at(ctx, nid, li, V["x"][k], V["y"][k], V["d"][k] / 2):
                    pour[(li, q)].append(u)
        for p in pads:                                   # vias in pads
            rings = [ring for poly in p["poly"] or [] for ring in poly]
            if not rings or not vk:
                continue
            vx, vy = V["x"][vk], V["y"][vk]
            inside = geom.points_in_rings(vx, vy, rings)
            for j in np.flatnonzero(inside):
                edge(self.pad_node[id(p)], via_node[vk[j]], math.hypot(vx[j] - p["x"], vy[j] - p["y"]) + VIA_HOP_MM)
        T = b.tracks
        ks = np.asarray(b.tracks_of(net), dtype=np.int64)
        if len(ks):
            lay = T["layer"][ks]
            ex = np.r_[T["x1"][ks], T["x2"][ks]]
            ey = np.r_[T["y1"][ks], T["y2"][ks]]
            el = np.r_[lay, lay]
            lab = geom.cluster(ex + 1000.0 * el, ey, 0.005)
            ends, rep = {}, {}
            for i, c in enumerate(lab):
                if c not in rep:
                    rep[c] = node(ex[i], ey[i])
                    ends[rep[c]] = int(el[i])
            n_ = len(ks)
            end_of = [(rep[lab[i]], rep[lab[i + n_]]) for i in range(n_)]
            for i, k in enumerate(ks):
                edge(end_of[i][0], end_of[i][1], T["len"][k])
            # an end on another track's length (a T without a vertex); track samples every 0.5 mm find candidates
            sx, sy, sk = [], [], []
            for i, k in enumerate(ks):
                m = max(2, int(T["len"][k] / 0.5) + 1)
                t = np.linspace(0, 1, m)
                sx += list(T["x1"][k] + t * (T["x2"][k] - T["x1"][k]))
                sy += list(T["y1"][k] + t * (T["y2"][k] - T["y1"][k]))
                sk += [i] * m
            stree = cKDTree(np.c_[sx, sy])
            vtree = cKDTree(np.c_[V["x"][vk], V["y"][vk]]) if vk else None
            ptree = cKDTree(np.c_[[p["x"] for p in pads], [p["y"] for p in pads]]) if pads else None
            preach = max((math.hypot(p["sx"], p["sy"]) / 2 for p in pads), default=0.0)
            for u, li in ends.items():
                x, y = self.xy[u]
                hw = float(np.max(T["w"][ks])) / 2
                for j in set(sk[q] for q in stree.query_ball_point((x, y), 0.3 + hw)):
                    k = ks[j]
                    if lay[j] != li or u in end_of[j]:
                        continue
                    if geom.point_seg_dist(x, y, T["x1"][k], T["y1"][k], T["x2"][k], T["y2"][k]) < T["w"][k] / 2:
                        a = math.hypot(x - T["x1"][k], y - T["y1"][k])
                        edge(u, end_of[j][0], a)
                        edge(u, end_of[j][1], max(0.0, float(T["len"][k]) - a))
                if vtree is not None:
                    for j in vtree.query_ball_point((x, y), float(V["d"][vk].max()) / 2 + hw):
                        k = vk[j]
                        if V["top"][k] <= li <= V["bot"][k] and math.hypot(V["x"][k] - x, V["y"][k] - y) <= V["d"][k] / 2 + hw:
                            edge(u, via_node[k], VIA_HOP_MM)
                if ptree is not None:
                    for j in ptree.query_ball_point((x, y), preach + hw):
                        p = pads[j]
                        if (p["kind"] != "pth" and li not in p["layer_ids"]) or not p["poly"]:
                            continue
                        if _pad_via_dist(p, np.array([x]), np.array([y]), np.array([0.0]))[0] <= hw:
                            edge(u, self.pad_node[id(p)], math.hypot(p["x"] - x, p["y"] - y))
                for q in pour_pieces_at(ctx, nid, li, x, y):
                    pour[(li, q)].append(u)
        self.pours = {}
        self.node_pours = defaultdict(list)
        for key, us in pour.items():
            us = sorted(set(us))
            if len(us) < 2:
                continue
            self.pours[key] = (cKDTree(np.array([self.xy[u] for u in us])), us)
            for u in us:
                self.node_pours[u].append(key)

    def reach(self, sources, cutoff, targets=None):
        """Shortest copper way from the nearest source ({node: starting distance}) to every node, up to cutoff."""
        dist = np.full(len(self.xy), np.inf)
        heap = []
        for u, d in sources.items():
            if d <= cutoff and d < dist[u]:
                dist[u] = d
                heap.append((d, u))
        heapq.heapify(heap)
        left = set(targets) if targets is not None else None
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist[u]:
                continue
            if left is not None:
                left.discard(u)
                if not left:
                    break
            for v, w in self.adj[u]:
                nd = d + w
                if nd < dist[v] and nd <= cutoff:
                    dist[v] = nd
                    heapq.heappush(heap, (nd, v))
            x, y = self.xy[u]
            for key in self.node_pours.get(u, ()):
                tree, us = self.pours[key]
                for j in tree.query_ball_point((x, y), cutoff - d):
                    v = us[j]
                    nd = d + math.hypot(self.xy[v][0] - x, self.xy[v][1] - y)
                    if nd < dist[v]:
                        dist[v] = nd
                        heapq.heappush(heap, (nd, v))
        return dist


# ------------------------------------------------------------------------------------------------
def ground_entries(ctx, R):
    """Ground vias and through-hole ground pads that land in a ground pour (where a capacitor's ground current
    reaches the plane): [(x, y, net, via index or pad)]."""
    b = ctx.b
    V = b.vias
    out = []
    for net in sorted(R.ground):
        nid = b.net_id.get(net, 0)
        if not nid:
            continue
        for k in b.vias_of(net):
            if any(pour_pieces_at(ctx, nid, li, V["x"][k], V["y"][k], V["d"][k] / 2 if RELIEF_ENTRIES else 0.0)
                   for li in range(int(V["top"][k]), int(V["bot"][k]) + 1)):
                out.append((float(V["x"][k]), float(V["y"][k]), net, ("via", int(k))))
        for p in b.pads_of(net):
            r = max(p["sx"], p["sy"]) / 2 if RELIEF_ENTRIES else 0.0
            if p["kind"] == "pth" and any(pour_pieces_at(ctx, nid, li, p["x"], p["y"], r) for li in range(len(b.layers))):
                out.append((p["x"], p["y"], net, ("pad", id(p))))
    return out


def _supply_pin(p):
    if not PINTYPE_FILTER:
        return True
    t = (p.get("pintype") or "").split("+")[0]
    return t not in SIGNAL_PINTYPES


def pin_loops(ctx, R, entries):
    """LQ1 rows: one per IC supply pin with a capacitor to ground on its net: (ic, pad, loop mm, capacitor)."""
    etree = cKDTree(np.c_[[e[0] for e in entries], [e[1] for e in entries]]) if entries else None
    caps = defaultdict(list)                         # supply net -> [(cap, its pad there, its ground pad)]
    for cr in R.fps:
        if R.gcap(cr):
            g = next(q for q in R.pads[cr] if R.gnd(q["net"]))
            q = next((q for q in R.pads[cr] if q is not g), None)
            if q and q["net"] and not R.gnd(q["net"]):
                caps[q["net"]].append((cr, q, g))
    to_plane = {}

    def plane(g):
        if id(g) not in to_plane:
            to_plane[id(g)] = min(float(etree.query((g["x"], g["y"]))[0]), BACK_MAX_MM) if etree is not None else BACK_MAX_MM
        return to_plane[id(g)]
    rows = []
    for r in sorted(R.fps):
        if not R.is_ic(r, 6):
            continue
        gpins = [p for p in R.pads[r] if R.gnd(p["net"])]
        for p in R.pads[r]:
            if not R.supply(p["net"]) or not caps.get(p["net"]) or not _supply_pin(p):
                continue
            best = None
            for cr, q, g in caps[p["net"]]:
                back = min([plane(g), BACK_MAX_MM] + [_d(g, s) for s in gpins])
                d = _d(p, q) + (SIDE_MM if _side(ctx, cr) != _side(ctx, r) else 0.0) + back
                if best is None or d < best[0]:
                    best = (d, cr, q, g, back)
            rows.append({"ic": r, "pad": p, "loop_mm": best[0], "capacitor": best[1], "cap_pad": best[2],
                         "cap_gnd": best[3], "back_mm": best[4]})
    return rows, caps


def lq1_decap_loop(ctx, R, rows, p):
    by = defaultdict(list)
    for w in rows:
        by[(w["ic"], w["pad"]["net"])].append(w)
    metrics, finds = {}, []
    for (ic, net), ws in sorted(by.items()):
        worst = max(ws, key=lambda w: w["loop_mm"])
        metrics[f"{ic} {net}"] = {"ic": ic, "net": net, "pins": len(ws), "loop_mm": round(worst["loop_mm"], 2),
                                  "worst_pin": worst["pad"]["num"], "capacitor": worst["capacitor"],
                                  "median_loop_mm": round(statistics.median(w["loop_mm"] for w in ws), 2)}
        lim, sev, basis = _limit(p, "decap_loop_mm", "decap_near_mm")
        if worst["loop_mm"] > lim:
            q = worst["pad"]
            finds.append(finding("decap_loop", sev, f"{ic} pin {q['num']} ({net}): nearest capacitor {worst['capacitor']}, "
                                 f"loop {worst['loop_mm']:.1f} mm ({basis}: {lim:g} mm)", net, q["layers"][0] if q["layers"] else "",
                                 q["x"], q["y"], value=worst["loop_mm"], limit=lim, unit="mm", part=ic))
    summary = {"median_loop_mm": round(statistics.median(w["loop_mm"] for w in rows), 2) if rows else None,
               "supply_pins": len(rows)}
    return result("decap_loop", "LQ1", "Decoupling loop of each IC supply pin (pin, capacitor, back to ground)",
                  _params(p), metrics, finds, summary)


def lq2_decap_wiring(ctx, R, rows, caps, entries, p):
    """LQ2: each supply pin's loop taken along the copper (RealPCB's decoupling_wiring)."""
    graphs = {}

    def G(net):
        if net not in graphs:
            graphs[net] = CopperGraph(ctx, net)
        return graphs[net]
    # the way back to ground from each capacitor's ground pad: to a ground entry (once per ground net) or to a ground
    # pin of the IC (per IC), whichever is shorter, at most BACK_MAX_MM
    to_entry = {}
    by_gnet = defaultdict(list)
    for x, y, net, key in entries:
        by_gnet[net].append(key)
    cap_g = defaultdict(list)
    for net, cl in caps.items():
        for cr, q, g in cl:
            cap_g[g["net"]].append(g)
    for gnet, gl in cap_g.items():
        GG = G(gnet)
        src = {}
        for kind, k in by_gnet.get(gnet, []):
            if kind == "pad" and k in GG.pad_node:
                src[GG.pad_node[k]] = 0.0
            elif kind == "via" and k in GG.via_node:
                src[GG.via_node[k]] = 0.0
        dist = GG.reach(src, BACK_MAX_MM, [GG.pad_node[id(g)] for g in gl]) if src else None
        for g in gl:
            to_entry[id(g)] = BACK_MAX_MM if dist is None else min(BACK_MAX_MM, float(dist[GG.pad_node[id(g)]]))
    pins = defaultdict(list)
    for w in rows:
        pins[(w["ic"], w["pad"]["net"])].append(w)
    metrics, finds = {}, []
    for (ic, net), ws in sorted(pins.items()):
        back = {}
        gp = [q for q in R.pads[ic] if R.gnd(q["net"])]
        ic_g = {}
        for cr, q, g in caps[net]:
            b_ = to_entry.get(id(g), BACK_MAX_MM)
            if gp:
                gnet = g["net"]
                if gnet not in ic_g:
                    GG = G(gnet)
                    ic_g[gnet] = GG.reach({GG.pad_node[id(s)]: 0.0 for s in gp if s["net"] == gnet}, BACK_MAX_MM)
                b_ = min(b_, float(ic_g[gnet][G(gnet).pad_node[id(g)]]))
            back[cr] = (q, b_)
        GS = G(net)
        start = {}
        for cr, (q, b_) in back.items():
            u = GS.pad_node[id(q)]
            start[u] = min(start.get(u, math.inf), b_)
        limit = {id(w["pad"]): max(p["wired_factor"] * w["loop_mm"], w["loop_mm"] + p["wired_extra_mm"]) for w in ws}
        dist = GS.reach(start, max(limit.values()), [GS.pad_node[id(w["pad"])] for w in ws])
        off = []
        for w in ws:
            q = w["pad"]
            way = float(dist[GS.pad_node[id(q)]])
            if way > limit[id(q)] + 1e-9:
                off.append({"pin": q["num"], "loop_mm": round(w["loop_mm"], 2), "wired_mm": None if math.isinf(way) else round(way, 2)})
                sev = "warning" if p["judge"].get("wired") else "info"
                basis = p["judge"].get("source") if p["judge"].get("wired") else BASIS
                finds.append(finding("decap_wiring", sev, f"{ic} pin {q['num']} ({net}): capacitor not wired directly: copper way "
                                     + (f"{way:.1f} mm" if math.isfinite(way) else "not found within the limit")
                                     + f" for a {w['loop_mm']:.1f} mm loop ({basis}: at most {p['wired_factor']:g} x or "
                                     f"+{p['wired_extra_mm']:g} mm)", net, q["layers"][0] if q["layers"] else "", q["x"], q["y"],
                                     value=way if math.isfinite(way) else None, limit=round(limit[id(q)], 2), unit="mm", part=ic))
        metrics[f"{ic} {net}"] = {"ic": ic, "net": net, "pins": len(ws), "indirect": len(off), "not_direct": off[:10]}
    return result("decap_wiring", "LQ2", "Decoupling capacitors wired directly to their supply pins (the loop along the copper)",
                  _params(p), metrics, finds, {"pins": sum(len(v) for v in pins.values()),
                                               "indirect": sum(m["indirect"] for m in metrics.values())})


def lq3_regulator_loop(ctx, R, p):
    """LQ3: converters' input loops (RealPCB hot_loops) and linear regulators' capacitor loops (regulator_caps)."""
    gcap = R.gcap
    switching = {s["net"] for s in R.switch}
    filtered = lambda net: any(gcap(r) for r, _ in R.on[net])
    metrics, finds = {}, []
    for s in R.switch:
        ind = s["inductor"]
        far = {q["net"] for q in R.pads[ind] if q["net"]} - {s["net"]}
        beyond = {q["net"] for x in far for r, _ in R.on[x] if r != ind and R.n(r) <= 3 and not R.is_cap(r)
                  for q in R.pads[r] if q["net"] and not R.gnd(q["net"])}
        reg = {r for r, _ in R.on[s["net"]] if r != ind and R.n(r) >= 3 and prefix(r) in REGULATOR}
        gpads = [q for r in reg for q in R.pads[r] if R.gnd(q["net"])]
        power = {r for r in reg if prefix(r) in ("Q", "T")} or reg
        if not reg or not gpads or (power == reg and not any(filtered(x) for x in far | beyond)):
            continue
        if power != reg:                             # separate switches: the loop closes at the low-side one
            tn = {q["net"] for r in power for q in R.pads[r] if q["net"] and not R.gnd(q["net"])}
            low = [q for r in power for q in R.pads[r] if R.gnd(q["net"])] + \
                  [q for x in tn for r, _ in R.on[x] if R.n(r) == 2 and not R.is_cap(r) for q in R.pads[r] if R.gnd(q["net"])]
            gpads = low or gpads
        # nets on the regulator that are not what it switches: its output side, signals, logic supplies
        fns = defaultdict(list)
        for r in power:
            for q in R.pads[r]:
                if q["net"] and not R.gnd(q["net"]):
                    fns[q["net"]].append(re.sub(r"_\d+$", "", q.get("pinfunc") or ""))
        logic = {x for x, f in fns.items() if f and all(LOGIC_SUPPLY.match(y) for y in f)}
        skip = beyond | R.sensitive | R.pairs | logic
        best = {}                                    # supply net -> (shortest loop, capacitor, regulator pad)
        for net in sorted(fns):
            if net in switching or net in far or net in skip:
                continue
            cl = [r for r, _ in R.on[net] if gcap(r)]
            fed = any(r not in reg and not (R.n(r) == 2 and prefix(r).startswith("R")) and not R.is_cap(r) for r, _ in R.on[net])
            if not cl or (power == reg and not fed):
                continue
            for r in power:
                for q in R.pads[r]:
                    if q["net"] != net:
                        continue
                    for cr in cl:
                        cq = next(x for x in R.pads[cr] if x["net"] == net)
                        cg = next(x for x in R.pads[cr] if R.gnd(x["net"]))
                        d = _d(q, cq) + (SIDE_MM if _side(ctx, cr) != _side(ctx, r) else 0.0) + min(_d(cg, g) for g in gpads)
                        if net not in best or d < best[net][0]:
                            best[net] = (d, cr, q)
        if not best:
            continue
        net = max(best, key=lambda n: best[n][0])
        d, cr, q = best[net]
        key = f"{ind} {s['net']}"
        metrics[key] = {"kind": "switching", "regulator": ",".join(sorted(reg)), "inductor": ind, "switch_net": s["net"],
                        "loop_mm": round(d, 2), "supply_net": net, "capacitor": cr,
                        "loops": {n: round(v[0], 2) for n, v in best.items()}}
        lim, sev, basis = _limit(p, "hot_loop_mm", "hot_loop_mm")
        if d > lim:
            finds.append(finding("regulator_loop", sev, f"converter {metrics[key]['regulator']} ({ind}): input loop through "
                                 f"{cr} on {net} {d:.1f} mm ({basis}: {lim:g} mm)", net, q["layers"][0] if q["layers"] else "",
                                 q["x"], q["y"], value=d, limit=lim, unit="mm", part=metrics[key]["regulator"].split(",")[0]))
    for r in sorted(R.fps):                          # linear regulators and sealed modules (no inductor of their own)
        if prefix(r) not in ("U", "IC", "REG", "VREG", "PS") or not 3 <= R.n(r) <= 8:
            continue
        gp = [q for q in R.pads[r] if R.gnd(q["net"])]
        nets = {q["net"] for q in R.pads[r] if q["net"] and not R.gnd(q["net"])}
        if not gp or nets & switching:
            continue
        sup = {n for n in nets if R.supply(n) and any(gcap(c) for c, _ in R.on[n])}
        if len(sup) < 2 or len(nets - sup) > 2:
            continue
        for net in sorted(sup):
            best = None
            for q in R.pads[r]:
                if q["net"] != net:
                    continue
                for cr in [c for c, _ in R.on[net] if gcap(c)]:
                    cq = next(x for x in R.pads[cr] if x["net"] == net)
                    cg = next(x for x in R.pads[cr] if R.gnd(x["net"]))
                    d = _d(q, cq) + (SIDE_MM if _side(ctx, cr) != _side(ctx, r) else 0.0) + min(_d(cg, g) for g in gp)
                    if best is None or d < best[0]:
                        best = (d, cr, q)
            if best is None:
                continue
            d, cr, q = best
            metrics[f"{r} {net}"] = {"kind": "linear", "regulator": r, "loop_mm": round(d, 2), "supply_net": net, "capacitor": cr}
            lim, sev, basis = _limit(p, "regulator_loop_mm", "regulator_near_mm")
            if d > lim:
                finds.append(finding("regulator_loop", sev, f"regulator {r}: capacitor {cr} on {net}, loop {d:.1f} mm ({basis}: {lim:g} mm)",
                                     net, q["layers"][0] if q["layers"] else "", q["x"], q["y"], value=d, limit=lim, unit="mm", part=r))
    return result("regulator_loop", "LQ3", "Regulator capacitor loops: a converter's input loop, a linear regulator's capacitors",
                  _params(p), metrics, finds)


def _window(x0, y0, x1, y1, res, pad=0.6):
    return geom.window_grid(x0 - pad, y0 - pad, x1 + pad, y1 + pad, res)


def _net_copper_area(ctx, net, res):
    """Area (mm2) of a net's tracks, pours and copper shapes, merged per layer (overlaps counted once)."""
    b = ctx.b
    nid = b.net_id.get(net, 0)
    T = b.tracks
    total = 0.0
    for li in range(len(b.layers)):
        ks = [k for k in b.tracks_of(net) if T["layer"][k] == li]
        zr = zone_raster(ctx, li)
        zi, zj = np.nonzero(zr == nid)
        g0 = ctx._lq_grid
        pts = []
        if len(zi):
            zx, zy = g0.xy(zi, zj)
            pts += [(zx.min(), zy.min()), (zx.max(), zy.max())]
        for k in ks:
            w = T["w"][k] / 2
            pts += [(min(T["x1"][k], T["x2"][k]) - w, min(T["y1"][k], T["y2"][k]) - w),
                    (max(T["x1"][k], T["x2"][k]) + w, max(T["y1"][k], T["y2"][k]) + w)]
        if not pts:
            continue
        a = np.array(pts)
        g = _window(a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max(), res, 0.2)
        m = np.zeros(g.shape, bool)
        for k in ks:
            geom.raster_capsule(g, m, T["x1"][k], T["y1"][k], T["x2"][k], T["y2"][k], T["w"][k] / 2)
        if len(zi):
            ii, jj = np.indices(g.shape)
            x, y = g.xy(ii.ravel(), jj.ravel())
            m |= (g0.sample(zr, x, y) == nid).reshape(g.shape)
        total += float(m.sum()) * res * res
    return total


def lq4_switch_node(ctx, R, p):
    metrics, finds = {}, []
    for s in R.switch:
        area = _net_copper_area(ctx, s["net"], p["cell_mm"])
        span = min(_d(q, x) for q in R.pads[s["inductor"]] if q["net"] == s["net"] for _, x in s["reg"])
        metrics[f"{s['inductor']} {s['net']}"] = {"inductor": s["inductor"], "net": s["net"], "area_mm2": round(area, 1),
                                                  "reg_to_inductor_mm": round(span, 1)}
        lim = p["judge"].get("switch_node_mm2")
        if lim is not None and area > lim:
            finds.append(finding("switch_node", "warning", f"switch node {s['net']} ({s['inductor']}): {area:.0f} mm2 of copper "
                                 f"({p['judge'].get('source')}: {lim:g} mm2)", s["net"], value=area, limit=lim, unit="mm2",
                                 part=s["inductor"]))
    return result("switch_node", "LQ4", "Switch-node copper area of each switching converter", _params(p), metrics, finds)


def lq5_crystal(ctx, R, p):
    metrics, finds = {}, []
    for ref, net in R.crystals:
        here = [q for q in R.pads[ref] if q["net"] == net]
        ics = [q for r, q in R.on[net] if R.is_ic(r)]
        if not here or not ics:
            continue
        d, a, c = min(((_d(x, y), x, y) for x in here for y in ics), key=lambda t: t[0])
        metrics[f"{ref} {net}"] = {"crystal": ref, "net": net, "ic": c["ref"], "to_ic_mm": round(d, 2)}
        lim, sev, basis = _limit(p, "crystal_mm", "crystal_mm")
        if d > lim:
            finds.append(finding("crystal", sev, f"crystal {ref} is {d:.1f} mm from {c['ref']} pin {c['num']} on {net} ({basis}: {lim:g} mm)",
                                 net, a["layers"][0] if a["layers"] else "", a["x"], a["y"], x2=c["x"], y2=c["y"], value=d,
                                 limit=lim, unit="mm", part=ref))
    return result("crystal", "LQ5", "Crystal to the IC pin it drives", _params(p), metrics, finds)


def lq6_sensitive(ctx, R, p):
    """LQ6: each sensitive net's track length (+2 mm a via) and its copper within couple_mm of other signals'
    tracks and vias on the same layer (ground and the rails are what such a node should be next to)."""
    b = ctx.b
    T, V = b.tracks, b.vias
    res = p["cell_mm"]
    quiet = R.ground | R.rails
    other = np.array([n not in R.sensitive and n not in quiet and n != "" for n in b.net_names])
    metrics, finds = {}, []
    for net in sorted(R.sensitive):
        nid = b.net_id.get(net, 0)
        ks = list(b.tracks_of(net))
        vk = list(b.vias_of(net))
        length = float(T["len"][ks].sum()) if ks else 0.0
        length += 2.0 * len(vk)
        coupled = 0.0
        for li in sorted({int(T["layer"][k]) for k in ks}):
            kl = [k for k in ks if T["layer"][k] == li]
            xs = np.r_[T["x1"][kl], T["x2"][kl]]
            ys = np.r_[T["y1"][kl], T["y2"][kl]]
            r_ = p["couple_mm"] + float(T["w"][kl].max())
            g = _window(xs.min(), ys.min(), xs.max(), ys.max(), res, r_ + 0.1)
            mine = np.zeros(g.shape, bool)
            for k in kl:
                geom.raster_capsule(g, mine, T["x1"][k], T["y1"][k], T["x2"][k], T["y2"][k], T["w"][k] / 2)
            x0, y0 = g.x0, g.y0
            x1, y1 = x0 + g.nx * res, y0 + g.ny * res
            foreign = np.zeros(g.shape, bool)
            sel = np.flatnonzero((T["layer"] == li) & other[T["net"]] &
                                 (np.maximum(T["x1"], T["x2"]) >= x0) & (np.minimum(T["x1"], T["x2"]) <= x1) &
                                 (np.maximum(T["y1"], T["y2"]) >= y0) & (np.minimum(T["y1"], T["y2"]) <= y1))
            for k in sel:
                geom.raster_capsule(g, foreign, T["x1"][k], T["y1"][k], T["x2"][k], T["y2"][k], T["w"][k] / 2)
            vs = np.flatnonzero((V["top"] <= li) & (V["bot"] >= li) & other[V["net"]] & (V["net"] != nid) &
                                (V["x"] >= x0) & (V["x"] <= x1) & (V["y"] >= y0) & (V["y"] <= y1)) if len(V["x"]) else []
            for k in vs:
                geom.raster_capsule(g, foreign, V["x"][k], V["y"][k], V["x"][k], V["y"][k], V["d"][k] / 2)
            if foreign.any():
                near = ndimage.distance_transform_edt(~foreign) * res <= p["couple_mm"]
                coupled += float((mine & near).sum()) * res * res
        metrics[net] = {"net": net, "length_mm": round(length, 1), "coupled_mm2": round(coupled, 2), "vias": len(vk)}
        for key, unit in (("sensitive_length_mm", "length_mm"), ("sensitive_coupled_mm2", "coupled_mm2")):
            lim = p["judge"].get(key)
            if lim is not None and metrics[net][unit] > lim:
                finds.append(finding("sensitive_node", "warning", f"sensitive node {net}: {unit.split('_')[0]} {metrics[net][unit]:g} "
                                     f"({p['judge'].get('source')}: {lim:g})", net, value=metrics[net][unit], limit=lim))
    tot = {"length_mm": round(sum(m["length_mm"] for m in metrics.values()), 1) if metrics else None,
           "coupled_mm2": round(sum(m["coupled_mm2"] for m in metrics.values()), 2) if metrics else None}
    return result("sensitive_node", "LQ6", "Sensitive nodes (op-amp inputs, crystal nets): length and coupling to other signals",
                  _params(p), metrics, finds, tot)


def lq7_ground_share(ctx, R, p):
    b = ctx.b
    T = b.tracks
    nl = len(b.layers)
    if nl >= 4:
        pairs = [(0, 1), (nl - 1, nl - 2)]
    elif nl == 2:
        pairs = [(0, 1), (1, 0)]
    else:
        return result("ground_share", "LQ7", "Outer-layer signal tracks over a plane", _params(p), {}, [])
    poured = {z["net"] for z in b.zones if z["net"] and z["polys"] and not z.get("teardrop")}   # teardrops are not pours
    planes = np.array([n in R.ground or n in poured for n in b.net_names]) if len(b.net_names) else np.zeros(0, bool)
    planes[0] = False
    multi = {n for n, pl in R.on.items() if len(pl) >= 2}
    signal = np.array([bool(n) and n not in R.ground and n not in poured and n in multi for n in b.net_names])
    metrics, finds = {}, []
    tot = over = 0.0
    for top, under in pairs:
        zr = zone_raster(ctx, under)
        g = ctx._lq_grid
        ks = np.flatnonzero((T["layer"] == top) & signal[T["net"]] & (T["len"] > 1e-6))
        t_l = o_l = 0.0
        for k in ks:
            m = max(2, int(T["len"][k] / g.res) + 1)
            t = (np.arange(m) + 0.5) / m
            x = T["x1"][k] + t * (T["x2"][k] - T["x1"][k])
            y = T["y1"][k] + t * (T["y2"][k] - T["y1"][k])
            cov = planes[g.sample(zr, x, y)].mean()
            a = float(T["len"][k] * T["w"][k])
            t_l += a
            o_l += a * float(cov)
        if t_l:
            metrics[b.layers[top]] = {"layer": b.layers[top], "under": b.layers[under], "share": round(o_l / t_l, 3),
                                      "track_mm2": round(t_l, 1)}
        tot += t_l
        over += o_l
    share = round(over / tot, 3) if tot else None
    lim = p["judge"].get("ground_share_min")
    if lim is not None and share is not None and share < lim:
        finds.append(finding("ground_share", "warning", f"{share:.0%} of the outer-layer signal track copper has a plane under it "
                             f"({p['judge'].get('source')}: at least {lim:.0%})", value=share, limit=lim))
    return result("ground_share", "LQ7", "Outer-layer signal tracks over a ground or poured-net plane", _params(p), metrics,
                  finds, {"share": share, "track_mm2": round(tot, 1)})


def layout_board(ctx, R, rows, p):
    """Board-level figures for the reference score: track length, signal vias, parts near the edge and per side,
    decoupling capacitors under the IC they serve (not counted against the less-used side), completion."""
    from . import stage
    b = ctx.b
    T, V = b.tracks, b.vias
    poured = {z["net"] for z in b.zones if z["net"] and z["polys"] and not z.get("teardrop")}   # teardrops are not pours
    sig_v = sum(1 for k in range(len(V["x"])) if b.net_names[V["net"][k]] and b.net_names[V["net"][k]] not in R.ground
                and b.net_names[V["net"][k]] not in poured)
    rings = b.outline_rings()
    near, off = [], []
    if rings:
        pts = []
        for r in rings:
            a = np.asarray(r, float)
            for (x1, y1), (x2, y2) in zip(a, np.roll(a, -1, axis=0)):
                n = max(2, int(math.hypot(x2 - x1, y2 - y1) / 0.05) + 1)
                t = np.linspace(0, 1, n)
                pts.append(np.c_[x1 + t * (x2 - x1), y1 + t * (y2 - y1)])
        tree = cKDTree(np.vstack(pts))
        for r in sorted(R.fps):
            if b.fps[r].get("board_only"):
                continue
            vx = [v[0] for q in R.pads[r] for poly in (q["poly"] or []) for ring in poly for v in ring] or [q["x"] for q in R.pads[r]]
            vy = [v[1] for q in R.pads[r] for poly in (q["poly"] or []) for ring in poly for v in ring] or [q["y"] for q in R.pads[r]]
            if not vx:
                continue
            if not geom.points_in_rings(vx, vy, rings).all():
                off.append(r)
            elif float(tree.query(np.c_[vx, vy])[0].min()) < p["edge_mm"]:
                near.append(r)
    sides = defaultdict(int)                          # every footprint (references may repeat or be empty)
    fitted = [f for f in b.snap["footprints"] if not (FITTED_ONLY and f.get("dnp"))]
    for f in fitted:
        sides[f.get("side", "F")] += 1
    under = defaultdict(int)                          # decoupling capacitors under their IC (on the other side)
    for w in rows:
        if _side(ctx, w["capacitor"]) != _side(ctx, w["ic"]) and _d(w["pad"], w["cap_pad"]) <= 3.0:
            under[w["capacitor"]] = _side(ctx, w["capacitor"])
    for c, s in under.items():
        sides["under_" + s] += 1
    st = stage.analyse(b.snap)
    conns = sum(max(0, len(pl) - 1) for n, pl in R.on.items() if len(pl) >= 2)
    no_net = int((V["net"] == 0).sum()) if len(V["x"]) else 0
    m = {"track_length_mm": round(float(T["len"].sum()), 1), "vias": int(len(V["x"])), "signal_vias": int(sig_v),
         "vias_no_net": no_net, "parts": len(fitted), "parts_near_edge": len(near), "parts_off_board": len(off),
         "top_parts": sides["F"], "bottom_parts": sides["B"],
         "minority_side_parts": min(sides["F"] - sides["under_F"], sides["B"] - sides["under_B"]),
         "connections": conns, "unrouted_pads": int(st.get("unrouted_pads") or 0),
         "incomplete_nets": len(st.get("incomplete_nets") or []), "stage": st.get("stage")}
    return result("layout_board", "LQ8", "Board-level layout figures (the reference score's inputs)", _params(p),
                  {"board": m}, [], {"near_edge": near[:40], "off_board": off[:40], "roles": R.describe()})


# ------------------------------------------------------------------------------------------------
def _params(p):
    return {k: v for k, v in p.items() if k != "judge"} | ({"judge": dict(p["judge"])} if p["judge"] else {})


def _limit(p, judge_key, ref_key):
    """(limit, severity, basis) of an item: the judged limit with its source, else RealPCB's reference figure (info)."""
    j = p["judge"]
    if j.get(judge_key) is not None:
        return float(j[judge_key]), "warning", j.get("source", "")
    return float(p[ref_key]), "info", BASIS


JUDGED = {"decap_loop": ["decap_loop_mm"], "decap_wiring": ["wired"], "regulator_loop": ["hot_loop_mm", "regulator_loop_mm"],
          "switch_node": ["switch_node_mm2"], "crystal": ["crystal_mm"],
          "sensitive_node": ["sensitive_length_mm", "sensitive_coupled_mm2"], "ground_share": ["ground_share_min"]}


def run(ctx, log=print):
    """All layout-quality results (a list, as drc.run takes it)."""
    from .dfm import check_judge_source
    p = ctx.cfg["rules"]["layout"]
    base = os.path.dirname(os.path.abspath(ctx.cfg.path)) if ctx.cfg.path else os.getcwd()
    check_judge_source(p["judge"], "[rules.layout.judge]", base)      # a config error: the run stops
    steps = [("decap_loop", "LQ1", lambda: lq1_decap_loop(ctx, R, rows, p)),
             ("decap_wiring", "LQ2", lambda: lq2_decap_wiring(ctx, R, rows, caps, entries, p)),
             ("regulator_loop", "LQ3", lambda: lq3_regulator_loop(ctx, R, p)),
             ("switch_node", "LQ4", lambda: lq4_switch_node(ctx, R, p)), ("crystal", "LQ5", lambda: lq5_crystal(ctx, R, p)),
             ("sensitive_node", "LQ6", lambda: lq6_sensitive(ctx, R, p)), ("ground_share", "LQ7", lambda: lq7_ground_share(ctx, R, p)),
             ("layout_board", "LQ8", lambda: layout_board(ctx, R, rows, p))]
    out = []
    try:
        R = Roles(ctx.b, ctx.cfg)
        entries = ground_entries(ctx, R)
        rows, caps = pin_loops(ctx, R, entries)
        failed = None
    except Exception as e:                       # a ranking that cannot be measured must not stop the evaluation
        failed = e
    for rule, spec, fn in steps:
        try:
            if failed is not None:
                raise failed
            out.append(fn())
        except Exception as e:
            msg = f"{type(e).__name__}: {e}"
            log(f"  {rule}: could not be measured ({msg})")
            out.append(result(rule, spec, "Layout quality", _params(p), {},
                              [finding(rule, "warning", f"{rule} could not be measured ({msg})")], {"error": msg}))
    for x in out:
        judged = any(p["judge"].get(k) is not None and p["judge"].get(k) is not False for k in JUDGED.get(x["rule"], ()))
        x["validation"] = "rule-based" if judged else "not judged"
        x["basis"] = p["judge"].get("source") if judged else BASIS
    return out


# ------------------------------------------------------------------------------------------------
# LQ8: a layout scored against a reference layout of the same design (RealPCB's reward, B relative to A)
CLIP = (1 / 3, 3.0)
HYGIENE = ("edge_margin", "minority_side")
W_ELECTRICAL = 0.9


def _gmean(xs):
    return math.exp(sum(math.log(x) for x in xs) / len(xs))


def score(ref, lay):
    """Score of layout `lay` against reference layout `ref`: each is {rule: result} of the layout-quality results of
    one board (as compare.checks_of gives them). RealPCB's reward: 0.5 x progress for an unfinished layout (progress
    = 0.3 x parts on the board + 0.7 x connections made); 0.5 + 0.5 x quality for a finished one, where quality is
    built from ratios reference / layout, each clipped to 1/3 .. 3, combined by a geometric mean per group, as
    electrical^0.9 x hygiene^0.1. The reference itself scores 1.0. A ranking: it says which layout is better on these
    measures and by how much, not whether either is good enough. Not in this score (RealPCB has them): new KiCad DRC
    errors (compare does not run KiCad's DRC) and supply-copper squares (openpcbsi measures the DC drop instead)."""
    if "layout_board" not in ref or "layout_board" not in lay:
        return {"problem": "no layout-quality results in one of the runs (rule `layout` not run)"}
    H, A = ref["layout_board"]["metrics"]["board"], lay["layout_board"]["metrics"]["board"]
    placed = max(0.0, 1 - A["parts_off_board"] / max(1, A["parts"]))
    made = 1 - min(A["unrouted_pads"], A["connections"]) / max(1, A["connections"])
    progress = 0.3 * placed + 0.7 * made
    out = {"basis": "RealPCB's reward (Esuna Labs, Apache-2.0), reference = A", "placed_share": round(placed, 3),
           "connections_made_share": round(made, 3), "progress": round(progress, 3)}
    if A["incomplete_nets"] or A["parts_off_board"]:
        out.update(finished=False, score=round(0.5 * min(progress, 0.999), 4))
        return out
    clip = lambda r: max(CLIP[0], min(CLIP[1], r))
    ratios = {"signal_vias": (H["signal_vias"] + 10) / (A["signal_vias"] + 10),
              "track_length": (H["track_length_mm"] + 10) / (A["track_length_mm"] + 10),
              "edge_margin": (H["parts_near_edge"] + H["parts_off_board"] + 1) / (A["parts_near_edge"] + A["parts_off_board"] + 1),
              "minority_side": (H["minority_side_parts"] + 5) / (A["minority_side_parts"] + 5)}
    mh, ma = ref.get("decap_loop", {}).get("metrics", {}), lay.get("decap_loop", {}).get("metrics", {})
    dec = [(mh[k]["loop_mm"] + 0.5) / (ma[k]["loop_mm"] + 0.5) for k in mh if k in ma]
    if dec:
        ratios["decoupling_loop"] = _gmean([clip(r) for r in dec])
    gh = ref.get("ground_share", {}).get("summary", {}).get("share")
    ga = lay.get("ground_share", {}).get("summary", {}).get("share")
    if gh is not None:
        ratios["ground_reference"] = (1 - gh + 0.05) / (1 - (ga or 0.0) + 0.05)
    sh, sa = ref.get("sensitive_node", {}).get("summary", {}), lay.get("sensitive_node", {}).get("summary", {})
    if sh.get("length_mm") is not None and sa.get("length_mm") is not None:
        ratios["sensitive_length"] = (sh["length_mm"] + 10) / (sa["length_mm"] + 10)
        ratios["sensitive_coupling"] = (sh["coupled_mm2"] + 5) / (sa["coupled_mm2"] + 5)
    wh, wa = ref.get("switch_node", {}).get("metrics", {}), lay.get("switch_node", {}).get("metrics", {})
    sw = [(wh[k]["area_mm2"] + 10) / (wa[k]["area_mm2"] + 10) for k in wh if k in wa]
    if sw:                                            # a penalty only: a node thinned to a hairline is not better
        ratios["switch_node"] = min(1.0, _gmean([clip(r) for r in sw]))
    hh, ha = ref.get("regulator_loop", {}).get("metrics", {}), lay.get("regulator_loop", {}).get("metrics", {})
    hot = [(hh[k]["loop_mm"] + 2) / (ha[k]["loop_mm"] + 2) for k in hh if k in ha and hh[k].get("kind") == "switching"]
    if hot:
        ratios["hot_loop"] = _gmean([clip(r) for r in hot])
    ratios = {k: round(clip(r), 3) for k, r in ratios.items()}
    elec = [ratios[k] for k in ratios if k not in HYGIENE]
    hyg = [ratios[k] for k in ratios if k in HYGIENE]
    e, h = _gmean(elec), _gmean(hyg)
    quality = e ** W_ELECTRICAL * h ** (1 - W_ELECTRICAL)
    out.update(finished=True, ratios=ratios, electrical=round(e, 4), hygiene=round(h, 4), quality=round(quality, 4),
               score=round(0.5 + 0.5 * quality, 4))
    return out
