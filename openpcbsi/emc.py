"""G14: EMC estimate, a ranked list of likely radiators built from the other checks:

  - plane-cavity resonances (G12) whose largest response sits near a board edge, weighted by the
    longest unstitched stretch of that edge (PC9),
  - pairs with skew or uncoupled length (PC6): common-mode conversion ~ skew delay / rise time,
  - signal tracks that cross a split or gap in their reference plane (PC2) or run unreferenced:
    an interrupted return path radiates at the knee frequency 0.35 / tr.

Rule-of-thumb ranking for review, not a field computation (G8 / G12 are the routes to numbers).

Cross-checks beside the scores, from closed forms (emc_formulas, after kicad-happy: Pozar, Ott): a plane
resonance's nearest rectangular-cavity mode of its plane pair (f_mn = c / 2 sqrt(er) x sqrt((m/L)^2 + (n/W)^2);
none within 10 %: more likely a capacitor anti-resonance than a cavity mode), and a skewed pair's common
mode as Ott gives it, Vcm / Vdiff = dt / (2 tr), with the delay from the board's er."""
import math

import numpy as np

CAVITY_MATCH = 0.10      # a resonance within 10 % of a cavity mode is that mode


def _cavity(ctx, net, layer, f_hz):
    """The plane pair's nearest rectangular-cavity mode for a resonance of `net` on `layer`: its outline's
    extent, er to the next layer. None without a zone of the net there."""
    from . import emc_formulas as ef
    b = ctx.b
    rings = [ring for z in b.zones if z["net"] == net and z["layer"] == layer for poly in z["polys"] for ring in poly]
    if not rings:
        # the largest response can sit on a layer the plane is not on (a pad, a via): the net's plane on its own layer
        own = sorted({z["layer"] for z in b.zones if z["net"] == net and z["polys"]})
        if not own:
            return None
        layer = own[0]
        rings = [ring for z in b.zones if z["net"] == net and z["layer"] == layer for poly in z["polys"] for ring in poly]
    P = np.vstack([np.asarray(r, float) for r in rings])
    L, W = (P[:, 0].max() - P[:, 0].min()) / 1e3, (P[:, 1].max() - P[:, 1].min()) / 1e3
    nb = b.stack.neighbours(layer)
    er = b.stack.er_between(layer, nb[0]) if nb else b.stack.mean_er()
    modes = ef.board_cavity_resonances(L, W, er, max_freq_hz=max(3e9, 1.5 * f_hz))
    if not modes:
        return None
    m = min(modes, key=lambda x: abs(x["freq_hz"] - f_hz))
    return {"cavity_mode": f"TM{m['mode'][0]}{m['mode'][1]}", "cavity_f_mhz": round(m["freq_mhz"], 1),
            "cavity_ratio": round(f_hz / m["freq_hz"], 3), "cavity_match": abs(f_hz / m["freq_hz"] - 1) <= CAVITY_MATCH,
            "cavity_size_mm": [round(L * 1e3, 2), round(W * 1e3, 2)], "cavity_er": round(er, 3)}


def run(ctx, report, log=print):
    b, cfg = ctx.b, ctx.cfg
    rows = []
    chk = {r["rule"]: r for r in report["checks"].get("drc", [])}
    edge_gap = (chk.get("stitching", {}).get("metrics", {}).get("_board_edge", {}) or {}).get("max_edge_gap_mm")
    x0, y0, x1, y1 = b.bbox
    for r in report["checks"].get("pdn", {}).get("rails", []):
        for res in r.get("resonances_openpcbsi", []) or r.get("resonances", []):
            if res.get("x") is None:
                continue
            if res["f_hz"] < 50e6:      # regulator / bulk-capacitor anti-resonances do not radiate
                continue
            d_edge = min(res["x"] - x0, x1 - res["x"], res["y"] - y0, y1 - res["y"])
            score = res["Z_ohm"] / max(r["target_ohm"], 1e-6) * (2.0 if d_edge < 5 else 1.0) * (1.5 if (edge_gap or 0) > 10 else 1.0)
            row = {"source": f"{r['rail']} plane resonance", "f_mhz": round(res["f_hz"] / 1e6, 1),
                   "where": f"{res['layer']} ({res['x']}, {res['y']}), {d_edge:.1f} mm from the edge",
                   "score": round(score, 2)}
            net = (cfg["rails"].get(r["rail"]) or {}).get("net")
            cav = _cavity(ctx, net, res["layer"], res["f_hz"]) if net else None
            if cav:
                row.update(cav)
            rows.append(row)
    for key, m in chk.get("pair_coupling", {}).get("metrics", {}).items():
        pos = key.split("/")[0]
        tr = cfg.class_param(cfg.class_of(pos), "rise_ps", 300.0)
        td = 6.5  # ps/mm
        cm = (m["skew_mm"] * td + 0.5 * m["uncoupled_mm"] * td * 0.2) / tr
        if cm > 0.005:
            from . import emc_formulas as ef
            dt = m["skew_mm"] * ef.propagation_delay_ps_per_mm(b.stack.mean_er())
            rows.append({"source": f"{key} common mode (skew {m['skew_mm']} mm, uncoupled {m['uncoupled_mm']} mm)",
                         "f_mhz": round(0.35 / (tr * 1e-12) / 1e6, 0), "where": "pair", "score": round(100 * cm, 2),
                         "cm_fraction_ott": round(ef.diff_pair_cm_voltage(1.0, dt, tr), 5)})
    for rule in ("split_crossing", "unreferenced"):
        for f in chk.get(rule, {}).get("findings", []):
            if f["severity"] == "info":
                continue
            tr = cfg.class_param(cfg.class_of(f["net"]), "rise_ps", 1000.0) if cfg.class_of(f["net"]) else 1000.0
            rows.append({"source": f"{f['net']}: {f['msg']}", "f_mhz": round(0.35 / (tr * 1e-12) / 1e6, 0),
                         "where": f"{f['layer']} ({f['x']}, {f['y']})", "score": round((f.get("value") or 0.5) * 300.0 / tr, 2)})
    rows.sort(key=lambda r: -r["score"])
    for r in rows[:8]:
        log(f"  {r['score']:7.2f}  {r['f_mhz']:8.1f} MHz  {r['source'][:80]}  @ {r['where']}")
    if edge_gap:
        log(f"  board edge: longest stretch without a stitching via {edge_gap} mm")
    return {"rule": "emc", "spec": "G14", "title": "EMC estimate (ranked radiators, rule of thumb)", "validation": "rule-based",
            "rows": rows[:60], "metrics": {f"{i:02d} {r['source'][:40]}": {"score": r["score"]} for i, r in enumerate(rows[:30])},
            "edge_gap_mm": edge_gap,
            "findings": _judge(rows, edge_gap, cfg), "summary": {"radiators": len(rows)}, "note": __doc__.split("\n\n")[-1].strip()}


def _judge(rows, edge_gap, cfg):
    from . import judge
    return judge.emc({"rows": rows, "edge_gap_mm": edge_gap}, cfg)
