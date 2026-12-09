"""G13: steady-state board temperature (2.5-D finite volumes).

One node per copper layer per square cell. In-plane: copper (fraction of the cell covered, from
the raster) in parallel with the adjacent half-dielectrics (FR4 in-plane conductivity). Through
the stack: dielectric conduction in parallel with the via barrels in the cell. Top and bottom
surfaces lose heat to ambient through film coefficients. Heat sources: the parts' dissipation
spread over their courtyards on their side, plus the I^2 R of each rail from the G10 DC solution.
Junction estimate: Tj = T(board under the part) + P theta_jb.

Film coefficients: by default the board is in still air, and each face's coefficient is natural
convection plus radiation at that face's solved mean temperature, iterated (still_air()). A config
that gives `h_top` and `h_bot` (W/m2K, above 0) uses those as fixed coefficients instead. The still-air
model is calibrated against the measured thetaJA of 15 ADI uModules on ADI's 95 x 76 mm test board
(docs/thermal.md, acceptance test #102); the result carries that uncertainty, +/- 15 % (1 sigma)."""
import math

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla

from . import geom
from .validate import register

K_CU, K_FR4_IN, K_FR4_THRU = 390.0, 0.8, 0.3


RHOC_CU, RHOC_FR4 = 3.45e6, 2.1e6     # volumetric heat capacity, J/m3K (copper; FR-4 laminate)
SIGMA = 5.670e-8                       # Stefan-Boltzmann, W/m2K4
UNCERTAINTY_PCT = 15.0                 # 1 sigma of the board-to-ambient resistance against ADI's measured thetaJA


def still_air(t_surface, t_ambient, length_m, face, emissivity=0.9):
    """Film coefficient (W/m2K) of a board face in still air: natural convection plus radiation to
    surroundings at ambient. face: "up" (a hot face looking up: Nu = 0.54 Ra^1/4), "down" (looking down:
    Nu = 0.27 Ra^1/4), both with L = area / perimeter; or "vertical" (Nu = 0.59 Ra^1/4, L = the height).
    Air properties at the film temperature (Incropera's correlations)."""
    dt = max(t_surface - t_ambient, 0.1)
    tf = (t_surface + t_ambient) / 2 + 273.15
    nu = 1.5e-5 * (tf / 300.0) ** 1.75          # kinematic viscosity, m2/s
    k = 0.0263 * (tf / 300.0) ** 0.8            # conductivity, W/mK
    ra = 9.81 / tf * dt * length_m ** 3 / (nu * nu / 0.71)
    c = {"up": 0.54, "down": 0.27, "vertical": 0.59}[face]
    a, b = t_surface + 273.15, t_ambient + 273.15
    return c * ra ** 0.25 * k / length_m + emissivity * SIGMA * (a + b) * (a * a + b * b)


def _inside(ctx):
    """Raster of the board area (inside the outline), cached on the context."""
    m = getattr(ctx, "_board_inside", None)
    if m is None:
        m = np.zeros(ctx.b.grid().shape, bool)
        geom.raster_rings(ctx.b.grid(), ctx.b.outline_rings(), m)
        ctx._board_inside = m
    return m


def build(ctx, cell_mm, window=None):
    """Mesh of the whole board, or of a window (x0, y0, x1, y1) of it: `g` is then the grid of the
    window, so pads and parts are rasterised straight onto it."""
    b = ctx.b
    g = b.grid()
    k = max(1, int(round(cell_mm / g.res)))
    cs = k * g.res
    i0 = j0 = 0
    ny, nx = g.shape[0] // k, g.shape[1] // k
    sub = g
    if window is not None:
        x0, y0, x1, y1 = window
        j0 = min(max(int(math.floor((x0 - g.x0) / g.res)), 0), g.nx - k)
        i0 = min(max(int(math.floor((y0 - g.y0) / g.res)), 0), g.ny - k)
        nx = max(1, min(int(math.ceil((x1 - g.x0) / g.res)), g.nx) - j0) // k
        ny = max(1, min(int(math.ceil((y1 - g.y0) / g.res)), g.ny) - i0) // k
        sub = geom.Grid.__new__(geom.Grid)
        sub.res, sub.x0, sub.y0, sub.nx, sub.ny = g.res, g.x0 + j0 * g.res, g.y0 + i0 * g.res, nx * k, ny * k
    sl = (slice(i0, i0 + ny * k), slice(j0, j0 + nx * k))
    board = _inside(ctx)[sl].reshape(ny, k, nx, k).mean(axis=(1, 3)) > 0.5
    frac = []
    for li in range(len(b.layers)):
        r = b.raster(li)[sl] != 0
        frac.append(r.reshape(ny, k, nx, k).mean(axis=(1, 3)))
    return {"k": k, "cs": cs, "ny": ny, "nx": nx, "board": board, "frac": np.array(frac), "g": sub,
            "x0": sub.x0, "y0": sub.y0}


def _half_dielectric(st):
    """Half of each dielectric's thickness belongs to the copper layer on either side (mm)."""
    half = np.zeros(len(st.copper))
    for d in st.dielectrics:
        if d["above"] in st.index:
            half[st.index[d["above"]]] += d["t"] / 2
        if d.get("below") in st.index:
            half[st.index[d["below"]]] += d["t"] / 2
    return half


def capacity(stack, mesh):
    """Heat capacity of each node (J/K): its copper, the resin between the copper and the half
    dielectrics that belong to its layer."""
    cs = mesh["cs"] * 1e-3
    half = _half_dielectric(stack)
    C = np.zeros(mesh["frac"].shape)
    for l in range(len(stack.copper)):
        t = stack.copper[l]["t"] * 1e-3
        C[l] = cs * cs * (RHOC_CU * t * mesh["frac"][l] + RHOC_FR4 * (half[l] * 1e-3 + t * (1 - mesh["frac"][l])))
    return C


def assemble(stack, vias, mesh, h_top, h_bot):
    """Conduction matrix with the surface film conductances on its diagonal (CSC), the node index
    (L, ny, nx; -1 outside the board) and the film conductance of each node (W/K)."""
    st = stack
    L, ny, nx = mesh["frac"].shape
    cs = mesh["cs"] * 1e-3
    board = mesh["board"]
    idx = -np.ones((L, ny, nx), np.int64)
    nb = int(board.sum())
    for l in range(L):
        idx[l][board] = l * nb + np.arange(nb)
    N = L * nb
    rows, cols, vals = [], [], []

    def add(a, c, G):
        rows.extend([a, c]); cols.extend([c, a]); vals.extend([-G, -G])

    half = _half_dielectric(st)
    for l in range(L):
        t = st.copper[l]["t"] * 1e-3
        Gs = K_CU * t * mesh["frac"][l] + K_FR4_IN * (half[l] * 1e-3 + t * (1 - mesh["frac"][l]))
        for di, dj in ((0, 1), (1, 0)):
            a = idx[l, : ny - di, : nx - dj]
            c = idx[l, di:, dj:]
            ok = (a >= 0) & (c >= 0)
            Gab = 2 / (1 / Gs[: ny - di, : nx - dj][ok] + 1 / Gs[di:, dj:][ok])
            add(a[ok], c[ok], Gab)
    # vias per cell
    V = vias
    if V is not None and len(V["x"]):
        j = np.floor((V["x"] - mesh["g"].x0) / mesh["cs"]).astype(int)
        i = np.floor((V["y"] - mesh["g"].y0) / mesh["cs"]).astype(int)
    for l in range(L - 1):
        dz = (st.copper[l + 1]["z_top"] - st.copper[l]["z_bot"]) * 1e-3
        G = np.full((ny, nx), K_FR4_THRU * cs * cs / dz)
        if V is not None and len(V["x"]):
            span = (V["top"] <= l) & (V["bot"] >= l + 1)
            ok = span & (i >= 0) & (i < ny) & (j >= 0) & (j < nx)
            ann = math.pi * ((V["drill"] / 2 + 0.02) ** 2 - (V["drill"] / 2) ** 2) * 1e-6
            np.add.at(G, (i[ok], j[ok]), K_CU * ann[ok] / dz)
        a, c = idx[l][board], idx[l + 1][board]
        add(a, c, G[board])
    rows = np.concatenate([np.atleast_1d(r) for r in rows])
    cols = np.concatenate([np.atleast_1d(c) for c in cols])
    vals = np.concatenate([np.atleast_1d(v) for v in vals])
    A = sp.coo_matrix((vals, (rows, cols)), shape=(N, N)).tocsr()
    diag = -np.asarray(A.sum(axis=1)).ravel()
    gconv = np.zeros(N)
    gconv[idx[0][board]] += h_top * cs * cs
    gconv[idx[L - 1][board]] += h_bot * cs * cs
    A = (A + sp.diags(diag + gconv)).tocsc()
    return A, idx, gconv


def solve(ctx, mesh, heat, h_top, h_bot, ambient):
    """heat: (L, ny, nx) watts per node. Returns T (L, ny, nx) in C."""
    L, ny, nx = mesh["frac"].shape
    board = mesh["board"]
    A, idx, gconv = assemble(ctx.b.stack, ctx.b.vias, mesh, h_top, h_bot)
    q = np.zeros(A.shape[0])
    for l in range(L):
        q[idx[l][board]] += heat[l][board]
    T = spla.spsolve(A, q + gconv * ambient)
    out = np.full((L, ny, nx), np.nan)
    for l in range(L):
        out[l][board] = T[idx[l][board]]
    return out


def run(ctx, cache_dir, out_dir, log=print, dc=None):
    b, cfg = ctx.b, ctx.cfg
    p = cfg["thermal"]
    mesh = build(ctx, p["cell_mm"])
    L, ny, nx = mesh["frac"].shape
    heat = np.zeros((L, ny, nx))
    g = mesh["g"]
    parts = []
    for ref, spec in p["parts"].items():
        f = b.fps.get(ref)
        if not f:
            continue
        m = np.zeros(g.shape, bool)
        rings = [r for poly in f["courtyard"] for r in poly]
        if rings:
            geom.raster_rings(g, rings, m)
        else:
            x0, y0, x1, y1 = f["bbox"]
            geom.raster_rings(g, [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]], m)
        k = mesh["k"]
        cov = m[:ny * k, :nx * k].reshape(ny, k, nx, k).mean(axis=(1, 3))
        cov = cov * mesh["board"]
        if cov.sum() == 0:
            continue
        l = 0 if f["side"] == "F" else L - 1
        heat[l] += spec["power_w"] * cov / cov.sum()
        parts.append((ref, spec, l, cov > 0))
    # Joule heating of the rails (G10)
    joule = 0.0
    if p.get("joule", True) and cfg["rails"]:
        from . import pdn
        for name, rail in cfg["rails"].items():
            r, sol = pdn.dc_drop(ctx, name, rail)
            if sol is None:
                continue
            net, Vf = sol
            for e in net.br:
                va, vb = Vf[e["a"]], Vf[e["b"]]
                if np.isnan(va) or np.isnan(vb):
                    continue
                P = (va - vb) ** 2 / e["R"]
                if P <= 0:
                    continue
                na, nbn = net.nodes[e["a"]], net.nodes[e["b"]]
                x, y = (na[2] + nbn[2]) / 2, (na[3] + nbn[3]) / 2
                jj, ii = int((x - g.x0) / mesh["cs"]), int((y - g.y0) / mesh["cs"])
                if 0 <= ii < ny and 0 <= jj < nx:
                    heat[na[1], ii, jj] += P
                    joule += P
    T, films = solve_films(ctx, mesh, heat, p)
    rows = []
    for ref, spec, l, m in parts:
        tb = float(np.nanmax(T[l][m]))
        tm = float(np.nanmean(T[l][m]))
        tj = tb + spec["power_w"] * spec.get("theta_jb", 0.0)
        fp = b.fps.get(ref, {})
        band = UNCERTAINTY_PCT / 100.0 * max(tj - p["ambient_c"], 0.0)      # on the rise above ambient
        rows.append({"ref": ref, "power_w": spec["power_w"], "T_board_c": round(tb, 1), "T_board_mean_c": round(tm, 2),
                     "theta_jb": spec.get("theta_jb"), "Tj_est_c": round(tj, 1), "Tj_band_c": round(band, 1),
                     "x": fp.get("x"), "y": fp.get("y")})
        log(f"  {ref:5s} {spec['power_w']:5.2f} W  board under part {tb:6.1f} C  Tj ~ {tj:6.1f} C")
    tot = float(heat.sum())
    log(f"  total {tot:.2f} W (of which I^2R of the rails {joule:.3f} W); board max {np.nanmax(T):.1f} C, "
        f"mean top {np.nanmean(T[0]):.1f} C at h = {films['h_top']:.1f}/{films['h_bot']:.1f} W/m2K ({films['model']}), "
        f"{p['ambient_c']} C ambient; +/- {UNCERTAINTY_PCT:.0f} % on the rise (docs/thermal.md)")
    img = None
    try:
        from . import report
        img = report.heatmap(T[0], mesh, b, f"{out_dir}/thermal_top.png", "Temperature, top layer (C)")
    except Exception as e:
        log(f"  (no image: {e})")
    return {"rule": "thermal", "spec": "G13", "title": "Board temperature", "validation": _status(cache_dir),
            "params": p, "films": films, "uncertainty_pct": UNCERTAINTY_PCT,
            "calibration": "still-air films against the measured thetaJA of 15 ADI uModules (docs/thermal.md)",
            "parts": rows, "total_w": round(tot, 3), "joule_w": round(joule, 4),
            "T_max_c": round(float(np.nanmax(T)), 2), "T_mean_top_c": round(float(np.nanmean(T[0])), 2),
            "image": img, "metrics": {r["ref"]: {"Tj_est_c": r["Tj_est_c"], "T_board_c": r["T_board_c"]} for r in rows},
            "findings": _judge(rows, ctx), "summary": {"T_max_c": round(float(np.nanmax(T)), 1)}}


def _cg(A, b, x0, M):
    """Conjugate gradients, relative tolerance 1e-10: SciPy 1.12 and later name it rtol, earlier ones tol."""
    try:
        return spla.cg(A, b, x0=x0, rtol=1e-10, maxiter=20000, M=M)
    except TypeError:
        return spla.cg(A, b, x0=x0, tol=1e-10, maxiter=20000, M=M)


def solve_films(ctx, mesh, heat, p):
    """Solve with the configured films: fixed `h_top`/`h_bot` when both are above 0, else still air at the
    solved face temperatures (still_air(), damped fixed-point iteration). Returns (T, films)."""
    amb = p["ambient_c"]
    if p.get("h_top", 0) and p.get("h_bot", 0):
        return solve(ctx, mesh, heat, p["h_top"], p["h_bot"], amb), \
            {"model": "fixed", "h_top": float(p["h_top"]), "h_bot": float(p["h_bot"])}
    board = mesh["board"]
    cs = mesh["cs"] * 1e-3
    area = float(board.sum()) * cs * cs
    edges = (np.count_nonzero(board[:, 1:] != board[:, :-1]) + np.count_nonzero(board[1:, :] != board[:-1, :])
             + 2 * (board[:, 0].sum() + board[0, :].sum()))
    orient = p.get("orientation", "horizontal")
    if orient == "vertical":
        faces = ("vertical", "vertical")
        length = float(np.any(board, axis=1).sum()) * cs            # the board's height as it stands
    else:
        faces = ("up", "down") if orient != "horizontal_flipped" else ("down", "up")
        length = area / max(float(edges) * cs, 1e-9)
    eps = p.get("emissivity", 0.9)
    # the conduction matrix once; each iteration only changes the film terms on its diagonal, solved by
    # conjugate gradients from the previous temperatures
    L = mesh["frac"].shape[0]
    A0, idx, _ = assemble(ctx.b.stack, ctx.b.vias, mesh, 0.0, 0.0)
    top, bot = idx[0][board], idx[L - 1][board]
    q = np.zeros(A0.shape[0])
    for l in range(L):
        q[idx[l][board]] += heat[l][board]
    a = cs * cs
    tt = tb = amb + 20.0
    x = None
    for it in range(40):
        ht = still_air(tt, amb, length, faces[0], eps)
        hb = still_air(tb, amb, length, faces[1], eps)
        d = np.zeros(A0.shape[0])
        d[top] += ht * a
        d[bot] += hb * a
        A = (A0 + sp.diags(d)).tocsr()
        rhs = q + d * amb
        x, info = _cg(A, rhs, x, sp.diags(1.0 / A.diagonal()))
        if info != 0:
            x = spla.spsolve(A.tocsc(), rhs)
        nt, nb = float(x[top].mean()), float(x[bot].mean())
        if max(abs(nt - tt), abs(nb - tb)) < 0.01:
            break
        tt, tb = nt, nb
    T = np.full(mesh["frac"].shape, np.nan)
    for l in range(L):
        T[l][board] = x[idx[l][board]]
    return T, {"model": f"still air ({orient}, emissivity {eps:g})", "h_top": round(ht, 2), "h_bot": round(hb, 2),
               "length_mm": round(length * 1e3, 1), "iterations": it + 1}


def _judge(rows, ctx):
    from . import judge
    return judge.thermal(rows, ctx.cfg, lambda ref: ctx.b.fps.get(ref, {}).get("fields", {}))


def _status(cache_dir):
    from .validate import status
    return status(cache_dir, "thermal")


def validation_cases(ctx):
    """Uniform heat on the whole top layer of the real board mesh: T - Ta = q / (h_top + h_bot)
    (thin board, Biot << 1, adiabatic edges; error from through-thickness conduction < 0.5 %)."""
    from .validate import _case
    mesh = build(ctx, 2.0)
    L, ny, nx = mesh["frac"].shape
    heat = np.zeros((L, ny, nx))
    q = 100.0  # W/m^2
    A = (mesh["cs"] * 1e-3) ** 2
    heat[0][mesh["board"]] = q * A
    T = solve(ctx, mesh, heat, 10.0, 10.0, 25.0)
    ref = 25.0 + q / 20.0
    return [_case("uniform 100 W/m2 on the board, h = 10 + 10 W/m2K: mean temperature", "thermal",
                  float(np.nanmean(T)), ref, 0.5, "C", "energy balance q = (h_top + h_bot) dT (exact for Bi << 1)")]
