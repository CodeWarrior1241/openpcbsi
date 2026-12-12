"""MF26 (ranking): local copper density and copper thieving.

Copper thieving is copper with no signal (dots or squares, usually floating) added to empty areas so
that a layer plates and etches evenly: in electroplating, current crowds onto isolated features of an
outer layer, which then plate thicker than copper in dense areas; on inner layers large empty areas
etch and fill with resin unevenly; a layer much heavier than its mirror about the centre of the stack
bends the board. No fabricator in the profiles publishes a limit for any of this, so every figure here
is a measurement that orders places on the board; [dfm.judge] can give one a limit with its source.

  1. local copper density of every layer: the copper share in a window around each point
  2. the largest copper-free circle of every layer
  3. plated features of the outer layers that sit in sparse copper, impedance-controlled and fast nets first
  4. the local difference between each pair of layers about the centre of the stack
  5. copper without a net beside impedance-controlled and fast nets, with a bound on the impedance change
     from the 2D solver (a floating strip along the line at the measured distance: exact quasi-statics
     for a strip, an upper bound for a row of dots)
  6. where thieving could go (clear of copper, the board edge, holes, rule areas and the nets of item 5),
     how far it would raise the lowest local density, and a draft fabrication note

The copper is read on a coarse grid (`cell_mm`, a whole number of raster cells), which bounds every
distance here to one cell.
"""
import math

import numpy as np
from scipy import ndimage

NONET = "<no net>"


class _Grid:
    """The board raster coarsened by k: cell (i, j) covers raster cells [i k, (i+1) k) x [j k, (j+1) k)."""

    def __init__(self, g, k, shape):
        self.k, self.cs = k, g.res * k
        self.x0, self.y0 = g.x0, g.y0
        self.shape = shape

    def xy(self, i, j):
        return self.x0 + (j + 0.5) * self.cs, self.y0 + (i + 0.5) * self.cs

    def ij(self, x, y):
        i = np.clip(np.floor((np.asarray(y) - self.y0) / self.cs).astype(int), 0, self.shape[0] - 1)
        j = np.clip(np.floor((np.asarray(x) - self.x0) / self.cs).astype(int), 0, self.shape[1] - 1)
        return i, j


def _block(mask, k):
    """Share of each k x k block of a raster that is True."""
    ny, nx = mask.shape
    py, px = (-ny) % k, (-nx) % k
    m = np.pad(mask.astype(np.float32), ((0, py), (0, px)))
    return m.reshape((ny + py) // k, k, (nx + px) // k, k).mean(axis=(1, 3))


def _local(frac, ins, win):
    """Copper share in a win x win window around each cell, over the part of the window on the board."""
    num = ndimage.uniform_filter(frac * ins, win, mode="constant", cval=0.0)
    den = ndimage.uniform_filter(ins, win, mode="constant", cval=0.0)
    out = np.full(frac.shape, np.nan, np.float32)
    ok = (ins >= 0.5) & (den > 1e-6)
    out[ok] = num[ok] / den[ok]
    return out


def sensitive_nets(ctx, fast_ghz):
    """Nets whose impedance or edge matters: a class with an impedance target, or a Nyquist frequency at or
    above fast_ghz. {net: reason}."""
    cfg, out = ctx.cfg, {}
    for n in ctx.b.net_names[1:]:
        c = cfg.class_of(n)
        if not c:
            continue
        z = cfg.class_param(c, "z_se") or cfg.class_param(c, "z_diff")
        if z:
            out[n] = f"class {c}: {z:g} ohm"
        elif (cfg.class_param(c, "nyquist_ghz", 0) or 0) >= fast_ghz:
            out[n] = f"class {c}: {cfg.class_param(c, 'nyquist_ghz'):g} GHz"
    return out


def _h_to_ref(ctx, li):
    """Dielectric height (mm) from a copper layer to its nearest reference layer, or None."""
    b = ctx.b
    refs = ctx.ref_layers(li)
    if not refs:
        return None
    cu = b.stack.cu(b.layers[li])
    hs = []
    for r in refs:
        rc = b.stack.cu(b.layers[r])
        hs.append(rc["z_top"] - cu["z_bot"] if rc["z_top"] >= cu["z_bot"] else cu["z_top"] - rc["z_bot"])
    return max(min(hs), 1e-3)


def _rule_area_mask(ctx, layer, G):
    from . import geom
    m = np.zeros(G.shape, bool)
    gc = geom.Grid(G.x0, G.y0, G.x0 + 1, G.y0 + 1, G.cs)
    gc.x0, gc.y0, gc.ny, gc.nx = G.x0, G.y0, G.shape[0], G.shape[1]     # the coarse grid's own origin
    for z in ctx.b.snap.get("zones", []):
        if z.get("rule_area") and layer in (z.get("layers") or []):
            rings = [ring for poly in (z.get("outline") or []) for ring in poly]
            if rings:                                                   # one area at a time: the fill is even-odd
                m |= geom.raster_rings(gc, rings)
    return m


def _hole_distance(holes, G, reach):
    """Distance (mm) from each cell centre to the nearest hole wall, exact, within `reach` of a wall
    (further away: infinity)."""
    d = np.full(G.shape, np.inf)
    for x, y, r in holes:
        i0, j0 = G.ij(x - r - reach, y - r - reach)
        i1, j1 = G.ij(x + r + reach, y + r + reach)
        ii, jj = np.mgrid[int(i0):int(i1) + 1, int(j0):int(j1) + 1]
        cx, cy = G.xy(ii, jj)
        d[ii, jj] = np.minimum(d[ii, jj], np.hypot(cx - x, cy - y) - r)
    return d


def _impedance_bound(ctx, li, w, gap, width, cache):
    """Z0 of a track of width w alone, beside a floating strip (gap, width) and beside a grounded one: the
    2D solver at 1 GHz. None where the layer has no reference plane."""
    from . import xsec
    b = ctx.b
    key = (li, round(w, 3), round(gap, 3), round(width, 2))
    if key in cache:
        return cache[key]
    refs = [b.layers[r] for r in ctx.ref_layers(li)]
    out = None
    if refs:
        xc = ctx.cfg["xsec"]
        sec = xsec.build_section(b.stack, b.layers[li], refs, [w], [], xc, xc["mask_er"])
        res = max(xc["res_um"], 5.0)
        z0 = xsec.line_with_neighbours(sec, [], res)["Z0"]
        zf = xsec.line_with_neighbours(sec, [(1, gap, width, "floating")], res)["Z0"]
        zg = xsec.line_with_neighbours(sec, [(1, gap, width, "ground")], res)["Z0"]
        out = {"z_alone": round(z0, 2), "z_floating": round(zf, 2), "z_grounded": round(zg, 2),
               "dz_floating_pct": round(100 * (zf - z0) / z0, 2), "dz_grounded_pct": round(100 * (zg - z0) / z0, 2)}
    cache[key] = out
    return out


def rank(ctx, fabr, od=None, log=print, keep_maps=False):
    """MF26: the ranking's result dict (rule `copper_density`). `keep_maps` adds the coarse grid and the
    open-for-thieving masks under "_maps" (not for JSON; the tests read them)."""
    from . import thermal
    from .drc import finding
    b, cfg = ctx.b, ctx.cfg
    p = cfg["dfm"]["thieving"]
    g = b.grid()
    k = max(1, int(round(p["cell_mm"] / g.res)))
    inside_hi = thermal._inside(ctx)
    ins = _block(inside_hi, k)
    G = _Grid(g, k, ins.shape)
    cs = G.cs
    win = max(1, int(round(p["window_mm"] / cs))) | 1
    L = len(b.layers)
    names = b.net_names
    nonet = np.array([i for i, n in enumerate(names) if n.startswith(NONET)], dtype=np.int64)
    sens = sensitive_nets(ctx, cfg.data.get("em", {}).get("fast_ghz", 3.0))
    sens_ids = np.array([b.net_id[n] for n in sens if n in b.net_id], dtype=np.int64)
    full = ins >= 0.999
    on = ins >= 0.5
    area_cell = cs * cs
    below = p["list_below_pct"] / 100.0
    fill = (p["dot_mm"] / (p["dot_mm"] + p["gap_mm"])) ** 2
    edge_mm = max(p["edge_mm"], fabr.get("copper_to_edge_mm") or 0.0)
    holes = [(q["x"], q["y"], max(q.get("drill") or 0.0, q.get("drill_y") or 0.0) / 2) for q in b.pads
             if q.get("kind") in ("pth", "npth") and q.get("drill")]
    d_hole = _hole_distance(holes, G, p["clear_mm"] + 2 * G.cs)
    d_edge = ndimage.distance_transform_edt(on) * cs
    layers, dens, cand_maps, frac_maps = [], {}, {}, {}
    floating_rows, isolated, fcache = [], [], {}
    solves = 0
    for li in range(L):
        r = b.raster(li)
        cu_hi = (r != 0) & inside_hi
        frac = _block(cu_hi, k)
        frac_maps[li] = frac
        d = _local(frac, ins, win)
        dens[li] = d
        v = d[on & np.isfinite(d)]
        if not v.size:
            continue
        imin = np.nanargmin(np.where(on, d, np.nan))
        ii, jj = np.unravel_index(imin, d.shape)
        xmin, ymin = G.xy(ii, jj)
        # 2: the largest copper-free circle on the board
        empty = full & (frac == 0)
        de = ndimage.distance_transform_edt(empty)
        ie = np.unravel_index(int(np.argmax(de)), de.shape)
        r_empty = max(0.0, (float(de[ie]) - 0.5) * cs)
        xe, ye = G.xy(*ie)
        # 6: where thieving could go
        h = _h_to_ref(ctx, li)
        keep = max(p["keepout_min_mm"], p["keepout_h"] * h) if h else p["keepout_min_mm"]
        sens_hi = np.isin(r, sens_ids) if sens_ids.size else np.zeros(r.shape, bool)
        sens_c = _block(sens_hi, k) > 0
        d_sens = ndimage.distance_transform_edt(~sens_c) * cs if sens_c.any() else np.full(G.shape, np.inf)
        d_cu = ndimage.distance_transform_edt(frac == 0) * cs
        cand = (full & (frac == 0) & (d_cu >= p["clear_mm"] + cs / 2) & (d_edge >= edge_mm + cs / 2)
                & (d_hole >= p["clear_mm"]) & (d_sens >= keep + cs / 2) & ~_rule_area_mask(ctx, b.layers[li], G))
        cand_maps[li] = cand
        d_after = _local(frac + cand * fill, ins, win)
        va = d_after[on & np.isfinite(d_after)]
        # 5: copper without a net beside the nets of `sens` on this layer
        fl_hi = np.isin(r, nonet) & inside_hi if nonet.size else np.zeros(r.shape, bool)
        n_islands, fl_area = 0, float(fl_hi.sum()) * g.res * g.res
        if fl_hi.any():
            lbl, n_islands = ndimage.label(fl_hi, structure=np.ones((3, 3), bool))
            if sens_hi.any():
                reach = p["report_within_mm"]
                dist, (ni, nj) = ndimage.distance_transform_edt(~sens_hi, return_indices=True)
                idx = np.arange(1, n_islands + 1)
                dmin = ndimage.minimum(dist, lbl, idx) * g.res
                pos = ndimage.minimum_position(dist, lbl, idx)
                sizes = ndimage.sum(np.ones_like(lbl, np.float32), lbl, idx) * g.res * g.res
                objs = ndimage.find_objects(lbl)
                for q in np.argsort(dmin):
                    gap = float(dmin[q]) - g.res
                    if gap > reach:
                        break
                    pi_, pj_ = pos[q]
                    nid = int(r[ni[pi_, pj_], nj[pi_, pj_]])
                    net = names[nid]
                    fx, fy = g.xy(pi_, pj_)
                    sl = objs[q]
                    dot = min((sl[0].stop - sl[0].start), (sl[1].stop - sl[1].start)) * g.res
                    # the track of the net nearest the island, for its width
                    T = b.tracks
                    sel = np.flatnonzero((T["layer"] == li) & (T["net"] == nid))
                    w = None
                    if sel.size:
                        nx_, ny_ = g.xy(ni[pi_, pj_], nj[pi_, pj_])
                        ax, ay, bx, by = T["x1"][sel], T["y1"][sel], T["x2"][sel], T["y2"][sel]
                        vx, vy = bx - ax, by - ay
                        tt = np.clip(((nx_ - ax) * vx + (ny_ - ay) * vy) / np.maximum(vx * vx + vy * vy, 1e-12), 0, 1)
                        dd = np.hypot(ax + tt * vx - nx_, ay + tt * vy - ny_) - T["w"][sel] / 2
                        kk = int(np.argmin(dd))
                        if dd[kk] <= 2 * g.res:
                            w = float(T["w"][sel][kk])
                    row = {"layer": b.layers[li], "x": round(fx, 3), "y": round(fy, 3), "net": net, "reason": sens.get(net, ""),
                           "gap_mm": round(max(gap, 0.0), 3), "island_mm2": round(float(sizes[q]), 3), "island_mm": round(dot, 3),
                           "track_mm": w}
                    if w and solves < p["max_solves"] and gap > 0:
                        solves += 1
                        zb = _impedance_bound(ctx, li, w, max(gap, g.res), min(max(dot, g.res), p["strip_max_mm"]), fcache)
                        if zb:
                            row.update(zb)
                    floating_rows.append(row)
        # 3: plated features of the outer layers in sparse copper (tracks sampled every cell, vias, pads)
        if li in (0, L - 1):
            T = b.tracks
            sel = np.flatnonzero(T["layer"] == li)
            xs_, ys_, ns_, ks_ = [], [], [], []
            if sel.size:
                x1, y1, x2, y2 = (np.asarray(T[c][sel], float) for c in ("x1", "y1", "x2", "y2"))
                n_ = np.maximum(2, (np.hypot(x2 - x1, y2 - y1) / cs).astype(int) + 1)
                rep_ = np.repeat(np.arange(sel.size), n_)
                frac_ = np.concatenate([np.linspace(0, 1, k_) for k_ in n_])
                xs_.append(x1[rep_] + frac_ * (x2 - x1)[rep_])
                ys_.append(y1[rep_] + frac_ * (y2 - y1)[rep_])
                ns_.append(np.asarray(T["net"][sel], np.int64)[rep_])
                ks_.append(np.zeros(rep_.size, np.int8))
            V = b.vias
            vs = [vi for vi in range(len(V["x"])) if li in b.via_flashed[vi]]
            if vs:
                xs_.append(np.asarray(V["x"], float)[vs]); ys_.append(np.asarray(V["y"], float)[vs])
                ns_.append(np.asarray(V["net"], np.int64)[vs]); ks_.append(np.ones(len(vs), np.int8))
            ps = [q for q in b.pads if li in q["layer_ids"] and q["poly"]]
            if ps:
                xs_.append(np.array([q["x"] for q in ps], float)); ys_.append(np.array([q["y"] for q in ps], float))
                ns_.append(np.array([q["net_id"] for q in ps], np.int64)); ks_.append(np.full(len(ps), 2, np.int8))
            if xs_:
                X, Y, N, K = (np.concatenate(a_) for a_ in (xs_, ys_, ns_, ks_))
                skip = np.zeros(len(names) + 1, bool)
                skip[0] = True
                if nonet.size:
                    skip[nonet] = True
                i_, j_ = G.ij(X, Y)
                D = d[i_, j_]
                keep_ = ~skip[N] & np.isfinite(D)
                X, Y, N, K, D = X[keep_], Y[keep_], N[keep_], K[keep_], D[keep_]
                if N.size:
                    o_ = np.lexsort((D, N))
                    first = o_[np.r_[True, N[o_][1:] != N[o_][:-1]]]
                    places = np.bincount(N[D < below], minlength=len(names))
                    for q in first[D[first] < below]:
                        isolated.append({"layer": b.layers[li], "net": names[N[q]], "reason": sens.get(names[N[q]], ""),
                                         "local_pct": round(100 * float(D[q]), 1), "x": round(float(X[q]), 3), "y": round(float(Y[q]), 3),
                                         "kind": ("track", "via", "pad")[int(K[q])], "places": int(places[N[q]])})
        layers.append({"layer": b.layers[li], "outer": li in (0, L - 1),
                       "share_pct": round(100 * float((frac * ins).sum() / max(ins.sum(), 1e-9)), 1),
                       "local_min_pct": round(100 * float(np.min(v)), 1), "local_p5_pct": round(100 * float(np.percentile(v, 5)), 1),
                       "local_median_pct": round(100 * float(np.median(v)), 1), "local_max_pct": round(100 * float(np.max(v)), 1),
                       "sparse_area_pct": round(100 * float(np.mean(v < below)), 1), "min_x": round(xmin, 2), "min_y": round(ymin, 2),
                       "empty_radius_mm": round(r_empty, 2), "empty_x": round(xe, 2), "empty_y": round(ye, 2),
                       "keepout_mm": round(keep, 3), "h_mm": round(h, 4) if h else None,
                       "candidate_mm2": round(float(cand.sum()) * area_cell, 1),
                       "candidate_pct": round(100 * float(cand.sum() / max(full.sum(), 1)), 1),
                       "local_min_after_pct": round(100 * float(np.min(va)), 1) if va.size else None,
                       "floating_islands": int(n_islands), "floating_mm2": round(fl_area, 2)})
    # 4: local balance of each pair about the centre
    pairs = []
    for li in range(L // 2):
        m = L - 1 - li
        if li not in dens or m not in dens:
            continue
        dd = np.abs(dens[li] - dens[m])
        ok = on & np.isfinite(dd)
        if not ok.any():
            continue
        ix = np.unravel_index(int(np.nanargmax(np.where(ok, dd, np.nan))), dd.shape)
        x, y = G.xy(*ix)
        pairs.append({"layer": b.layers[li], "mirror": b.layers[m], "max_difference_pct": round(100 * float(dd[ix]), 1),
                      "x": round(x, 2), "y": round(y, 2),
                      "area_above_pct": round(100 * float(np.mean(dd[ok] > p["pair_list_above_pct"] / 100.0)), 1)})
    isolated.sort(key=lambda e: (not e["reason"], e["local_pct"]))
    floating_rows.sort(key=lambda e: (-abs(e.get("dz_floating_pct") or 0.0), e["gap_mm"]))
    # findings: information, unless [dfm.judge] gives a limit with its source
    fs = []
    j = cfg["dfm"]["judge"]
    jsrc = j.get("source")
    for e in layers:
        lim = j.get("local_copper_min_pct")
        if jsrc and lim is not None and e["local_min_pct"] < lim:
            fs.append(finding("copper_density", "warning", f"local copper share {e['local_min_pct']:g} % (window {p['window_mm']:g} mm), below "
                              f"{lim:g} % (board config: {jsrc})", "", e["layer"], e["min_x"], e["min_y"], value=e["local_min_pct"],
                              limit=lim, unit="%", basis=f"board config: {jsrc}", kind="local_density"))
    for e in pairs:
        lim = j.get("pair_difference_max_pct")
        if jsrc and lim is not None and e["max_difference_pct"] > lim:
            fs.append(finding("copper_density", "warning", f"local copper of {e['layer']} and {e['mirror']} differs by {e['max_difference_pct']:g} %, "
                              f"more than {lim:g} % (board config: {jsrc})", "", e["layer"], e["x"], e["y"], value=e["max_difference_pct"],
                              limit=lim, unit="%", basis=f"board config: {jsrc}", kind="pair_balance"))
    for e in floating_rows:
        lim = j.get("thieving_dz_pct")
        dz = e.get("dz_floating_pct")
        if jsrc and lim is not None and dz is not None and abs(dz) > lim:
            fs.append(finding("copper_density", "warning", f"copper without a net {e['gap_mm']:g} mm from {e['net']} can change its impedance by up to "
                              f"{dz:+.1f} % (2D bound), more than {lim:g} % (board config: {jsrc})", e["net"], e["layer"], e["x"], e["y"],
                              value=abs(dz), limit=lim, unit="%", basis=f"board config: {jsrc}", kind="floating_near_line"))
    note = fab_note(layers, p, sens, edge_mm)
    out = {"rule": "copper_density", "spec": "MF26", "title": "Local copper density and copper thieving",
           "params": {"window_mm": p["window_mm"], "cell_mm": round(cs, 4), "list_below_pct": p["list_below_pct"],
                      "pair_list_above_pct": p["pair_list_above_pct"], "clear_mm": p["clear_mm"], "edge_mm": edge_mm,
                      "keepout_h": p["keepout_h"], "keepout_min_mm": p["keepout_min_mm"], "dot_mm": p["dot_mm"], "gap_mm": p["gap_mm"],
                      "fill_pct": round(100 * fill, 1), "sensitive_nets": len(sens)},
           "findings": fs, "rows": layers, "pairs": pairs, "isolated": isolated[:p["list"]], "isolated_total": len(isolated),
           "floating": floating_rows[:p["list"]], "floating_total": len(floating_rows), "fab_note": note,
           "summary": {"lowest_local_pct": min((e["local_min_pct"] for e in layers), default=None),
                       "largest_pair_difference_pct": max((e["max_difference_pct"] for e in pairs), default=0.0),
                       "largest_empty_radius_mm": max((e["empty_radius_mm"] for e in layers), default=0.0),
                       "isolated_sensitive": sum(1 for e in isolated if e["reason"]),
                       "floating_near_sensitive": len(floating_rows)}}
    if keep_maps:
        out["_maps"] = {"grid": G, "candidates": cand_maps, "density": dens}
    if od:
        try:
            out["images"] = _images(ctx, G, dens, cand_maps, frac_maps, floating_rows, od)
        except Exception as ex:                             # an image is a convenience; the numbers stand without it
            log(f"  (no density images: {ex})")
    return out


def fab_note(layers, p, sens, edge_mm):
    """A draft fabrication note for the layers where thieving fits (to be reviewed, not sent as is)."""
    use = [e["layer"] for e in layers if e["candidate_mm2"] >= p["note_min_mm2"]]
    if not use:
        return ""
    return (f"Copper thieving permitted on {', '.join(use)} in the open areas marked on the attached thieving map: "
            f"{p['dot_mm']:g} mm squares at {p['dot_mm'] + p['gap_mm']:g} mm pitch, not connected to any net, at least "
            f"{p['clear_mm']:g} mm from other copper and holes and {edge_mm:g} mm from the board edge"
            + (f"; none within {p['keepout_h']:g} x the dielectric height (at least {p['keepout_min_mm']:g} mm) of the "
               f"impedance-controlled and fast nets ({len(sens)} net{'s' if len(sens) != 1 else ''})" if sens else "")
            + ". No thieving inside rule areas (keep-outs) or on the panel outside the board unless agreed.")


def _images(ctx, G, dens, cand, frac, floating, od):
    """One image per layer: local copper density, and copper with the open areas where thieving could go."""
    import os
    from . import report
    plt = report._mpl()
    b = ctx.b
    ext = (G.x0, G.x0 + G.shape[1] * G.cs, G.y0 + G.shape[0] * G.cs, G.y0)
    out = {}
    for li, d in dens.items():
        fig, axs = plt.subplots(1, 2, figsize=(11.0, 4.6))
        im = axs[0].imshow(100 * d, extent=ext, cmap="Blues", vmin=0, vmax=100, interpolation="nearest")
        fig.colorbar(im, ax=axs[0], shrink=0.8, label="local copper (%)")
        axs[0].set_title(f"{b.layers[li]}: local copper share", loc="left")
        rgb = np.ones(G.shape + (3,), np.float32)
        rgb[frac[li] > 0] = (0.62, 0.62, 0.62)
        rgb[cand.get(li, np.zeros(G.shape, bool))] = (0.95, 0.62, 0.25)
        axs[1].imshow(rgb, extent=ext, interpolation="nearest")
        pts = [e for e in floating if e["layer"] == b.layers[li]]
        if pts:
            axs[1].plot([e["x"] for e in pts], [e["y"] for e in pts], "o", ms=6, mfc="none", mec="#b0306a", mew=1.5,
                        label="copper without a net near a controlled net")
            axs[1].legend(loc="lower left", fontsize=7)
        axs[1].set_title(f"{b.layers[li]}: copper (grey), open for thieving (orange)", loc="left")
        for ax in axs:
            for ring in b.outline_rings():
                a = np.asarray(ring + ring[:1])
                ax.plot(a[:, 0], a[:, 1], color=report.INK, lw=0.8)
            ax.set_xlim(b.bbox[0] - 1, b.bbox[2] + 1)
            ax.set_ylim(b.bbox[3] + 1, b.bbox[1] - 1)
            ax.set_aspect("equal")
            ax.grid(False)
        fig.tight_layout()
        path = os.path.join(od, f"density_{b.layers[li].replace('.', '_')}.png")
        fig.savefig(path, dpi=100)
        plt.close(fig)
        out[b.layers[li]] = os.path.basename(path)
    return out
