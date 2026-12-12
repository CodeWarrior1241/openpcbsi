"""Manufacturing review (REQUIREMENTS 5.17): `openpcbsi dfm BOARD`.

    python3 -m openpcbsi dfm BOARD [-c CONFIG] [--fab jlcpcb | FILE] [--gerbers DIR] [--checks ...]
                                   [--waivers FILE] [--observed FILE] [--json OUT] [-o OUT_DIR] [--no-markers]

This is a review, not a sign-off: it cannot see what the fabricator's CAM does to the files, and it
lists what it does not check. It has two kinds of output and keeps them apart.

RULES judge geometry against a limit that the fabricator publishes (the profile), that an industry
standard gives, or that the board config sets. Only rules give a verdict and an exit code. They
apply everywhere on the board: there are no exempt areas, and where the fabricator publishes a
different figure for a BGA field that figure is used there.

  MF19 rule_audit     KiCad's own design rules against the fabricator's limits (is a clean DRC evidence?)
  MF20 output_match   the Gerber and drill files against the geometry the checks worked on
  MF3  fab_track      track width
  MF12 fab_space      copper spacing between nets, measured (track to track, pad to track)
  MF2  same_net_gap   gaps beside a track narrower than the same-net track spacing
  MF13 fab_drill      hole sizes, annular rings, hole to hole, hole to copper, copper to board edge
  MF4  mask_web       solder-mask webs and pad spacing, as drawn and at the fabricator's own expansion
  MF5  mask_exposed   copper of another net inside or beside a mask opening
  MF14 via_pad        vias in pads, untented vias beside pads
  MF15 paste          stencil apertures: area ratio and aspect ratio (IPC-7525), minimum aperture
  MF16 footprint      two-pad land patterns against the body of the chip they are named for
  MF17 part_spacing   spacing between parts against the assembler's table
  MF18 assembly       smallest package, pin pitch, sides populated, fiducials

RANKINGS order places on the board by a measurement or a model that no published limit covers and
that has not been compared with fabricated boards. They never pass, never fail and do not change
the exit code, unless `[dfm.judge]` gives a limit and says where it comes from.

  MF1  acid_trap      acute corners in copper of one net, thinnest track first
  MF21 copper         copper share of each layer and of each pair of layers about the centre
  MF26 copper_density local copper share, empty areas, isolated plated features, local pair balance,
                      copper without a net beside controlled nets, where thieving could go (thieving.py)
  MF7  reflow         how far each part's modelled peak lies from the board median, with its range
  MF8  chips          modelled time between the two joints of a chip melting, with the land geometry

Writes <run>/dfm/dfm.json (schema `openpcbsi-dfm/2`), dfm.html, one image per copper layer, the
files that were compared (fab_files/) and a marker board.
"""
import datetime
import html
import json
import hashlib
import math
import re
import os
import subprocess
import time
import tomllib

import numpy as np
from scipy import ndimage
from scipy.spatial import cKDTree

from . import padgeom, fab as fab_mod, model
from . import geom, packages
from .drc import finding, result

SCHEMA = "openpcbsi-dfm/2"
GROUPS = {"audit": ["rule_audit"], "service": ["service"], "output": ["output_match"],
          "copper": ["fab_track", "fab_space", "same_net_gap", "acid_trap", "copper", "copper_density"],
          "drill": ["fab_drill"], "mask": ["mask_web", "mask_exposed", "via_pad"], "paste": ["paste"], "silk": ["silk"],
          "parts": ["footprint", "part_spacing", "part_edge", "assembly", "thermal_relief"], "reflow": ["reflow"], "chips": ["chips"]}
REQ = {"rule_audit": "MF19", "output_match": "MF20", "fab_track": "MF3", "fab_space": "MF12", "same_net_gap": "MF2",
       "fab_drill": "MF13", "mask_web": "MF4", "mask_exposed": "MF5", "via_pad": "MF14", "paste": "MF15", "footprint": "MF16",
       "part_spacing": "MF17", "assembly": "MF18", "acid_trap": "MF1", "copper": "MF21", "reflow": "MF7", "chips": "MF8",
       "service": "MF22", "silk": "MF23", "part_edge": "MF24", "thermal_relief": "MF25", "copper_density": "MF26"}
RANKINGS = ("acid_trap", "copper", "copper_density", "reflow", "chips", "thermal_relief")
ORDER = ["rule_audit", "service", "output_match", "fab_track", "fab_space", "same_net_gap", "fab_drill", "mask_web", "mask_exposed", "via_pad",
         "paste", "silk", "footprint", "part_spacing", "part_edge", "assembly", "acid_trap", "copper", "copper_density", "thermal_relief",
         "reflow", "chips"]
NOT_CHECKED = [
    "what the fabricator's CAM does to the files: etch compensation, changes to mask openings, panelisation",
    "the etched cross-section (etch factor) and finished track width (the published tolerance is recorded, not judged)",
    "copper balance, warpage and plating uniformity against a limit (no published figure; the copper shares, local density and "
    "thieving areas are listed)",
    "part height, shadowing in reflow and the second pass of a double-sided board (KiCad carries no part heights)",
    "a land pattern against its part's data sheet (only two-pad chips, against the nominal body of their EIA size)",
    "stencil aperture shapes and paste volume beyond the IPC-7525 ratios",
    "test access, panel rails and tooling holes; silkscreen legibility beyond line width, text height and distance to openings",
    "clearance, annular rings and holes as KiCad's DRC sees them: MF19 says whether its rules match the fabricator",
]
TOL = 0.003          # mm: polygons approximate arcs to 2 um


class Agg:
    """One finding per kind (and layer or part): the worst value, with the count of places."""

    def __init__(self, rule):
        self.rule, self.d = rule, {}

    def add(self, key, sev, val, msg, x=None, y=None, n=1, **kw):
        e = self.d.setdefault(key, {"n": 0, "val": None})
        e["n"] += n
        if e["val"] is None or val < e["val"]:
            e.update(val=val, sev=sev, msg=msg, x=x, y=y, kw=kw)

    def findings(self, what="places"):
        out = []
        for key, e in self.d.items():
            kw = dict(e["kw"])
            more = f" ({e['n']} {what}; worst shown)" if e["n"] > 1 else ""
            out.append(finding(self.rule, e["sev"], e["msg"] + more, kw.pop("net", ""), kw.pop("layer", ""), e["x"], e["y"],
                               value=None if e["val"] is None else round(float(e["val"]), 4), count=e["n"],
                               kind=kw.pop("kind", str(key)), **kw))
        out.sort(key=lambda f: (f["severity"] != "error", f["severity"] != "warning"))
        return out


def _rings(polys):
    return [ring for poly in polys for ring in poly]


def _bbox(rings):
    a = np.vstack([np.asarray(r, dtype=float) for r in rings])
    return a[:, 0].min(), a[:, 1].min(), a[:, 0].max(), a[:, 1].max()


def _pt_rings(x, y, rings):
    """Distance from a point to a polygon (0 inside)."""
    if geom.points_in_rings([x], [y], rings)[0]:
        return 0.0
    s = geom.ring_segments(rings)
    return float(geom.point_seg_dist(x, y, s[:, 0], s[:, 1], s[:, 2], s[:, 3]).min())


def _mask_pads(b, mname):
    out = []
    for p in b.pads:
        m = p.get("mask", {}).get(mname)
        if not m or not p["poly"]:
            continue
        rings = _rings(m["polys"])
        if not rings:
            continue
        out.append({"pad": p, "mask": rings, "cu": _rings(p["poly"]), "bb": _bbox(rings), "exp": m["exp"]})
    return out


def _side(b, ref):
    """The side a part's SMD pads are on (the footprint's own flag can disagree with its pads)."""
    last = len(b.layers) - 1
    ls = {l for p in b.pads_by_ref.get(ref, []) if p["kind"] == "smd" for l in p["layer_ids"]}
    return "B" if ls == {last} and last > 0 else "F"


def bga_field(ctx):
    """Raster of the BGA fields (the pads of each BGA, grown by 0.3 mm) and their references."""
    b = ctx.b
    g = b.grid()
    refs = [ref for ref, fp in b.fps.items() if packages.part_class(fp) == "BGA" and len(b.pads_by_ref.get(ref, [])) >= 16]
    refs += [r for r in ctx.cfg["dfm"]["bga_refs"] if r in b.fps and r not in refs]
    m = np.zeros(g.shape, bool)
    for ref in refs:
        pts = [(p["x"], p["y"]) for p in b.pads_by_ref.get(ref, [])]
        if not pts:
            continue
        a = np.array(pts)
        x0, y0, x1, y1 = a[:, 0].min() - 0.6, a[:, 1].min() - 0.6, a[:, 0].max() + 0.6, a[:, 1].max() + 0.6
        geom.raster_rings(g, [[(x0, y0), (x1, y0), (x1, y1), (x0, y1)]], m)
    return m, refs


# ------------------------------------------------------------------------------------------------
# MF19: KiCad's own rules against the fabricator's

AUDIT = [   # board-setup rule, DRC test, every profile limit of the same measurand, what, the dfm check that measures it
    # one KiCad number cannot hold every figure: SMD pad to pad (0.15 mm at JLCPCB) would forbid finer tracks,
    # and the non-plated hole minimum would forbid vias; those are measured by mask_web and fab_drill only
    ("min_clearance", "clearance", ["track_space_mm", "pad_to_track_mm"], "copper clearance", "fab_space"),
    ("min_track_width", "track_width", ["track_width_mm"], "track width", "fab_track"),
    ("min_via_annular_width", "annular_width", ["via_ring_min_mm"], "via annular ring", "fab_drill"),
    ("min_via_diameter", None, ["via_diameter_min_mm"], "via diameter", "fab_drill"),
    ("min_through_hole_diameter", "drill_out_of_range", ["via_hole_min_mm"], "hole diameter", "fab_drill"),
    ("min_hole_to_hole", "hole_to_hole", ["via_hole_spacing_mm", "pad_hole_spacing_mm"], "hole to hole", "fab_drill"),
    ("min_hole_clearance", "hole_clearance", ["via_hole_to_copper_mm", "pth_hole_to_copper_mm", "inner_pth_hole_to_copper_mm",
                                              "npth_hole_to_copper_mm"], "hole to copper", "fab_drill"),
    ("min_copper_edge_clearance", "copper_edge_clearance", ["copper_to_edge_mm"], "copper to board edge", "fab_drill"),
    ("solder_mask_min_width", "solder_mask_bridge", ["mask_web_mm"], "solder-mask web", "mask_web"),
]
# .kicad_dru constraint type -> the profile limits of the same measurand
# (clearance as in AUDIT: SMD pad to pad is measured by fab_space and mask_web, not held by one KiCad number)
DRU = {"clearance": ["track_space_mm", "pad_to_track_mm"], "track_width": ["track_width_mm"],
       "hole_clearance": ["via_hole_to_copper_mm", "pth_hole_to_copper_mm", "inner_pth_hole_to_copper_mm", "npth_hole_to_copper_mm"],
       "hole_to_hole": ["via_hole_spacing_mm", "pad_hole_spacing_mm"], "edge_clearance": ["copper_to_edge_mm"],
       "annular_width": ["via_ring_min_mm", "pth_ring_min_mm"], "hole_size": ["via_hole_min_mm"], "via_diameter": ["via_diameter_min_mm"]}
# inside a BGA field the fabricator's BGA figures apply (a custom rule limited to BGA courtyards)
BGA_KEYS = {"track_space_mm": "bga_track_mm", "track_width_mm": "bga_track_mm", "pad_to_track_mm": "bga_pad_to_track_mm"}
COURTYARD_RE = re.compile(r"(?:[AB]\.)?(?:inside|intersects)(?:Front|Back)?Courtyard\('([^']*)'\)")
KEY_WHAT = {"bga_track_mm": "tracks in a BGA fan-out", "bga_pad_to_track_mm": "BGA pad to track", "track_space_mm": "track to track", "pad_to_track_mm": "pad to track", "smd_pad_to_pad_mm": "SMD pad to pad",
            "via_hole_to_copper_mm": "via holes", "pth_hole_to_copper_mm": "plated holes (outer layers)",
            "inner_pth_hole_to_copper_mm": "plated holes (inner layers)", "npth_hole_to_copper_mm": "non-plated holes",
            "via_hole_min_mm": "via holes", "npth_min_mm": "non-plated holes", "via_hole_spacing_mm": "via holes",
            "pad_hole_spacing_mm": "pad holes", "via_ring_min_mm": "vias", "pth_ring_min_mm": "plated pad holes"}


def _compare(fabr, val, keys):
    """KiCad's value against every profile limit of the same measurand: (as strict for [...], looser for
    [(what, limit)], measurand notes)."""
    strict, looser, notes = [], [], []
    for k in keys:
        if not fabr.judged(k):
            continue
        lim = fabr.get(k)
        what = KEY_WHAT.get(k, k)
        meas = fabr.limits[k].get("measurand", "")
        if meas == "hole_centre_to_centre" and val < lim - 1e-6:
            # KiCad measures wall to wall: a smaller wall-to-wall figure may still meet a centre-to-centre one,
            # depending on the hole sizes; it is not called looser
            notes.append(f"KiCad's {val:g} mm (wall to wall) against {fabr.name}'s {lim:g} mm for {what}, read centre to centre: "
                         f"it holds for holes of {lim - val:g} mm and larger; `dfm` measures it")
            continue
        (strict if val >= lim - 1e-6 else looser).append((what, lim, k))
    return strict, looser, notes


def _dru_items(path):
    from . import project as pj
    try:
        items = pj._parse(pj._tokens(open(path).read()))
    except (OSError, ValueError):
        return []
    out = []
    for it in items:
        if not (isinstance(it, list) and it and it[0] == "rule"):
            continue
        name = it[1] if len(it) > 1 and isinstance(it[1], str) else "?"
        cond = next((x[1] for x in it[2:] if isinstance(x, list) and x and x[0] == "condition" and len(x) > 1), None)
        for x in it[2:]:
            if isinstance(x, list) and x and x[0] == "constraint" and len(x) > 1:
                mn = next((pj._num(y[1]) for y in x[2:] if isinstance(y, list) and len(y) == 2 and y[0] == "min"), None)
                out.append({"rule": name, "condition": cond, "type": x[1], "min": mn})
    return out


def order_checklist(ctx, fabr, rules):
    """What the order must state for the verdict to hold: options the fabricator otherwise chooses."""
    cfg, out = ctx.cfg, []
    vp = rules.get("via_pad")
    if vp:
        n_in, cover = vp["metrics"]["vias"]["in_pads"], vp["params"]["via_cover"]
        note = fabr.limits.get("filled_order_note", {})
        if n_in:
            out.append({"item": "via covering", "state": f"{n_in} vias are in SMD pads: order them epoxy filled and capped"
                        + (f" and say which ({fabr.name}: \"{note.get('quote')}\")" if note.get("quote") else ""),
                        "set_in_config": bool(cfg["dfm"]["via_cover"]), "basis": vp["params"]["via_cover_source"]})
        else:
            out.append({"item": "via covering", "state": f"{cover}", "set_in_config": bool(cfg["dfm"]["via_cover"]),
                        "basis": vp["params"]["via_cover_source"]})
    pa = rules.get("paste")
    if pa and pa["params"].get("stencil_mm"):
        out.append({"item": "stencil thickness", "state": f"{pa['params']['stencil_mm']:g} mm"
                    + ("" if cfg["dfm"]["stencil_mm"] else f" (predicted; {fabr.name} chooses unless the order states it)"),
                    "set_in_config": bool(cfg["dfm"]["stencil_mm"]), "basis": pa["params"]["stencil_source"]})
    om = rules.get("output_match")
    if om:
        sent = "sent" in om["metrics"]
        out.append({"item": "fabrication files", "state": (f"the files checked in {om['params']['files']}" if sent else
                                                            f"send the files plotted in {om['params'].get('plotted')} (no --gerbers: files plotted "
                                                            f"earlier were not checked)"), "set_in_config": sent, "basis": "MF20"})
    fd = rules.get("fab_drill")
    if fd and fd["params"].get("hole_spacing") == "centre to centre":
        out.append({"item": "hole-to-hole spacing", "state": "read centre to centre: confirm with the fabricator", "set_in_config": True,
                    "basis": "board config [dfm] hole_spacing"})
    asm = rules.get("assembly")
    nf = (asm or {}).get("metrics", {}).get("board", {}).get("no_fiducials_on") or []
    if nf:
        out.append({"item": "fiducials", "state": f"none on the {' and '.join(nf)} of the board: put them on the panel's edge rails",
                    "set_in_config": False, "basis": fabr.src("fiducials_required")})
    if fabr.get("rails_required"):
        out.append({"item": "edge rails", "state": f"required for the {cfg['dfm'].get('assembly_service', 'standard')} assembly service: "
                    f"add them to the panel or order them", "set_in_config": False, "basis": fabr.src("rails_required")})
    out.append({"item": "solder-mask colour", "state": str(cfg["dfm"].get("mask_color", "green")), "set_in_config": True,
                "basis": "board config (the pad-spacing figure depends on it)"})
    if fabr.service:
        sv = rules.get("service")
        bad = [f["msg"] for f in (sv or {}).get("findings", []) if f["severity"] == "error"]
        out.append({"item": "service", "state": f"order under {fabr.service_name}, IPC class {fabr.ipc_class}"
                    + (f": the board does not fit it ({'; '.join(m[:90] for m in bad[:3])})" if bad else ""),
                    "set_in_config": bool(cfg["dfm"].get("service")), "basis": "board config [dfm] service, ipc_class"})
    vp = rules.get("via_pad")
    nt = (vp or {}).get("metrics", {}).get("vias", {}).get("untented_by_service")
    if nt:
        out.append({"item": "via tenting", "state": f"{fabr.service_name} does not tent vias: {nt} vias KiCad tents beside pads are judged "
                    f"open; tented vias need another service", "set_in_config": False, "basis": fabr.src("tenting")})
    if fabr.get("dnp_no_paste"):
        dnp = sorted({p["ref"] for p in ctx.b.pads if p.get("paste") and ctx.b.fps.get(p["ref"], {}).get("dnp")})
        if dnp:
            out.append({"item": "paste on DNP parts", "state": f"{len(dnp)} DNP parts have paste apertures in the stencil layers KiCad plots "
                        f"({_few(dnp, 6)}): {fabr.name} asks for no paste on them; say so on the assembly drawing or remove the apertures",
                        "set_in_config": False, "basis": fabr.src("dnp_no_paste")})
    tol = fabr.get("impedance_tolerance_pct")
    if tol is not None:
        out.append({"item": "controlled impedance", "state": f"{fabr.service_name} holds +/-{tol:g} %: judge impedance targets at that "
                    f"tolerance, or order a tighter one", "set_in_config": False, "basis": fabr.src("impedance_tolerance_pct")})
    for k, e in fabr.limits.items():
        if k.startswith("order:"):
            out.append({"item": k[6:].replace("_", " "), "state": str(e["value"]), "set_in_config": False, "basis": fabr.src(k)})
    return out


def _dru_scope(ctx, cond, bga_refs):
    """The parts a custom rule's condition limits it to, when it is limited to courtyards: (refs, all
    of them BGA fields). Anything else in the condition than courtyard tests and item types is not read."""
    if not cond:
        return [], False
    refs = list(dict.fromkeys(COURTYARD_RE.findall(cond)))
    rest = COURTYARD_RE.sub("", cond)
    rest = re.sub(r"[AB]\.Type\s*[!=]=\s*'[^']*'|\|\||&&|[()\s]", "", rest)
    if not refs or rest or any(ch in r for r in refs for ch in "*?"):
        return refs, False
    return refs, all(r in bga_refs for r in refs)


def rule_audit(ctx, fabr, measured=()):
    """KiCad's rules (board setup and .kicad_dru) against the profile's limits: whether a clean KiCad DRC
    means the fabricator's limits are met. Where KiCad's rule is looser, the limit is still measured by
    `dfm` itself (the check named in AUDIT): that is listed (info) when the check runs in this review,
    and a warning only when it does not."""
    b = ctx.b
    fs0 = []
    seen = max([d for d in (fabr.retrieved, getattr(fabr, "verified", None)) if d] or [""])
    age = fab_mod.age_days(seen) if seen else None
    if age is None or age > fab_mod.STALE_DAYS:
        fs0.append(finding("rule_audit", "warning", f"the {fabr.name} profile was last read from the fabricator's pages "
                           + (f"{age} days ago ({seen})" if age is not None else "on no recorded date")
                           + f": its figures may have changed. Run `openpcbsi fab-check {os.path.splitext(os.path.basename(fabr.path))[0] if getattr(fabr, 'path', None) else ''}`"
                           f" and update the profile", kind="profile_age", basis="profile"))
    sev_of = lambda by: "info" if by in measured else "warning"
    how = lambda by: (f"`dfm` measures it in {by} (this review)" if by in measured else
                      f"`dfm` measures it in {by}, which did not run in this review")
    stem = os.path.splitext(b.path)[0]
    pro = stem + ".kicad_pro"
    fs, rows = list(fs0), []
    if not os.path.exists(pro):
        fs.append(finding("rule_audit", "warning", f"no KiCad project file beside the board: KiCad's DRC judges clearance, annular rings "
                          f"and holes against KiCad's default rules, not against {fabr.name}'s limits", kind="no_project"))
        return dict(result("rule_audit", "MF19", "KiCad's design rules against the fabricator's limits", {}, {}, fs), rows=rows, checked=1)
    try:
        ds = json.load(open(pro)).get("board", {}).get("design_settings", {})
    except (ValueError, OSError) as e:
        fs.append(finding("rule_audit", "warning", f"the KiCad project file could not be read ({e})", kind="unreadable"))
        return dict(result("rule_audit", "MF19", "KiCad's design rules against the fabricator's limits", {}, {}, fs), rows=rows, checked=1)
    rules, sev = ds.get("rules", {}), ds.get("rule_severities", {})
    unset = []
    for key, test, keys, what, by in AUDIT:
        keys = [k for k in keys if fabr.judged(k)]
        if not keys:
            continue
        val = rules.get(key)
        s = sev.get(test) if test else None
        row = {"rule": key, "kicad_mm": val, "fab": {k: fabr.get(k) for k in keys}, "drc_test": test, "severity": s, "measured_by": by}
        if val is None:
            row["verdict"] = "not set in the project"
            unset.append((what, by))
        else:
            strict, looser, notes = _compare(fabr, val, keys)
            parts = []
            if strict:
                parts.append("as strict as " + fabr.name + " for " + ", ".join(f"{w} ({l:g})" for w, l, _ in strict))
            if looser:
                parts.append("looser for " + ", ".join(f"{w} ({val:g} < {l:g})" for w, l, _ in looser))
                fs.append(finding("rule_audit", sev_of(by), f"KiCad's DRC accepts {what} down to {val:g} mm; {fabr.name} needs "
                                  + "; ".join(f"{l:g} mm for {w} ({fabr.src(k)})" for w, l, k in looser)
                                  + f". A clean DRC alone does not show these limits are met; {how(by)}",
                                  value=val, limit=max(l for _, l, _ in looser), unit="mm", kind=key, basis=fabr.src(looser[0][2])))
            row["verdict"] = "; ".join(parts + notes)
        if s == "ignore":
            row["verdict"] += "; test switched off"
            fs.append(finding("rule_audit", sev_of(by), f"KiCad's DRC test '{test}' ({what}) is set to ignore in the project: "
                              f"DRC does not check it at all; {how(by)}", kind=key + ":ignore", basis="KiCad project"))
        rows.append(row)
    if unset:
        fs.append(finding("rule_audit", "info" if all(by in measured for _, by in unset) else "warning",
                          f"the KiCad project sets no rule for {', '.join(w for w, _ in unset)}: KiCad's DRC uses its defaults there, not "
                          f"{fabr.name}'s limits; " + ("`dfm` measures them in this review" if all(by in measured for _, by in unset) else
                                                      "some of them are measured by checks that did not run in this review"), kind="unset"))
    dru = stem + ".kicad_dru"
    if os.path.exists(dru):
        n = 0
        _, bga_refs = bga_field(ctx)
        by_type = {a[1]: a[4] for a in AUDIT if a[1]}
        by_type.update({"edge_clearance": "fab_drill", "hole_size": "fab_drill", "via_diameter": "fab_drill"})
        for c in _dru_items(dru):
            keys = [k for k in DRU.get(c["type"], []) if fabr.judged(k)]
            if c["min"] is None or not keys:
                continue
            n += 1
            scope, in_bga = _dru_scope(ctx, c["condition"], set(bga_refs))
            if in_bga:
                keys = list(dict.fromkeys(BGA_KEYS.get(k, k) for k in keys if fabr.judged(BGA_KEYS.get(k, k))))
            _, looser, _ = _compare(fabr, c["min"], keys)
            by = by_type.get(c["type"], "fab_space")
            row = {"rule": f"{c['rule']} ({c['type']})", "kicad_mm": c["min"], "fab": {k: fabr.get(k) for k in keys}, "drc_test": c["type"],
                   "severity": None, "measured_by": by, "condition": c["condition"],
                   "scope": (f"courtyards of {', '.join(scope)} (BGA fields: the fabricator's BGA figures apply)" if in_bga else
                             f"courtyards of {', '.join(scope)}" if scope else "not read (the rule is compared as if it applied everywhere)"),
                   "verdict": ("looser for " + ", ".join(f"{w} ({c['min']:g} < {l:g})" for w, l, _ in looser)) if looser else "as strict"}
            rows.append(row)
            if looser:
                fs.append(finding("rule_audit", sev_of(by), f"custom rule '{c['rule']}' (.kicad_dru{', where ' + c['condition'] if c['condition'] else ''}) "
                                  f"lets KiCad's DRC accept {c['type'].replace('_', ' ')} down to {c['min']:g} mm; {fabr.name} needs "
                                  + "; ".join(f"{l:g} mm for {w}" for w, l, _ in looser)
                                  + ("" if in_bga else " (the rule is compared as if it applied everywhere: its condition "
                                     + ("limits it to parts that are not BGA fields" if scope else "is not read") + ")")
                                  + f"; {how(by)}", value=c["min"],
                                  limit=max(l for _, l, _ in looser), unit="mm", kind="dru:" + c["rule"], basis=fabr.src(looser[0][2])))
        if not n:
            fs.append(finding("rule_audit", "info", "the project has custom rules (.kicad_dru) with no minimum of a measurand the profile "
                              "covers", kind="custom_rules"))
    return dict(result("rule_audit", "MF19", "KiCad's design rules against the fabricator's limits", {"project": pro},
                       {r["rule"]: {"kicad_mm": r["kicad_mm"], "fab": r["fab"]} for r in rows}, fs), rows=rows, checked=len(rows))


# ------------------------------------------------------------------------------------------------
# MF3

def rule_fab_track(ctx, fabr, bga):
    b = ctx.b
    lim = fabr.judge("track_width_mm", "fab_track")
    local = fabr.judge("bga_track_mm", "fab_track")
    T = b.tracks
    agg, metrics = Agg("fab_track"), {}
    if lim is None or not len(T["w"]):
        return dict(result("fab_track", "MF3", "Track width against the fabricator's minimum", {"limit_mm": lim}, {}, []), checked=0)
    g = b.grid()
    mx, my = (T["x1"] + T["x2"]) / 2, (T["y1"] + T["y2"]) / 2
    field = g.sample(bga, mx, my)
    tol = fabr.get("track_tolerance_pct")
    for lname in b.layers:                        # each layer's own limit is judged, also where it has no tracks
        fabr.judge(fabr.layer_key("track_width_mm", lname), "fab_track")
    for li, lname in enumerate(b.layers):
        on = T["layer"] == li
        if not on.any():
            continue
        wmin = float(T["w"][on].min())
        metrics[lname] = {"min_width_mm": round(wmin, 4)}
        if tol:
            metrics[lname]["finished_mm"] = [round(wmin * (1 - tol / 100), 4), round(wmin * (1 + tol / 100), 4)]
        kl = fabr.layer_key("track_width_mm", lname)
        lim_l = fabr.judge(kl, "fab_track")
        for w in np.unique(np.round(T["w"][on], 4)):
            if w >= lim_l - 1e-6 and (local is None or w >= local - 1e-6):
                continue
            sel = on & (np.abs(T["w"] - w) < 5e-5)
            for inb, limit, key in ((False, lim_l, kl), (True, local if local is not None else lim_l,
                                                         "bga_track_mm" if local is not None else kl)):
                s = sel & (field == inb)
                if not s.any() or w >= limit - 1e-6:
                    continue
                k = int(np.flatnonzero(s)[np.argmax(T["len"][s])])
                agg.add((lname, float(w), inb), "error", float(w),
                        f"{int(s.sum())} track segments of {w:g} mm ({float(T['len'][s].sum()):.1f} mm in all)"
                        f"{' in a BGA field' if inb else ''}, below the {limit:g} mm minimum ({fabr.src(key)}: {fabr.limits[key]['note']})",
                        mx[k], my[k], net=b.net_names[T["net"][k]], layer=lname, limit=limit, unit="mm", basis=fabr.src(key),
                        kind=f"{w:g}{'b' if inb else ''}")
    return dict(result("fab_track", "MF3", "Track width against the fabricator's minimum",
                       {"limit_mm": lim, "bga_limit_mm": local, "tolerance_pct": tol, "source": fabr.src("track_width_mm")},
                       metrics, agg.findings()), checked=int(len(T["w"])))


# ------------------------------------------------------------------------------------------------
# MF13

def rule_fab_drill(ctx, fabr):
    from . import thermal
    b = ctx.b
    g = b.grid()
    V = b.vias
    L = len(b.layers)
    lim = lambda k: fabr.judge(k, "fab_drill")
    agg = Agg("fab_drill")
    metrics = {}
    # ---- vias
    vh, vd, vr = lim("via_hole_min_mm"), lim("via_diameter_min_mm"), lim("via_ring_min_mm")
    if len(V["x"]):
        ring = (V["d"] - V["drill"]) / 2
        for name, arr, limit, key, what in (("via_hole", V["drill"], vh, "via_hole_min_mm", "via holes of {v:g} mm, below the {l:g} mm minimum"),
                                            ("via_diameter", V["d"], vd, "via_diameter_min_mm", "via pads of {v:g} mm, below the {l:g} mm minimum"),
                                            ("via_ring", ring, vr, "via_ring_min_mm", "via annular rings of {v:g} mm, below {l:g} mm")):
            if limit is None:
                continue
            for u in np.unique(np.round(arr, 4)):
                if u >= limit - 1e-6:
                    continue
                sel = np.flatnonzero(np.abs(arr - u) < 5e-5)
                agg.add((name, float(u)), "error", float(u), what.format(v=u, l=limit) + f" ({fabr.src(key)})", V["x"][sel[0]], V["y"][sel[0]],
                        n=len(sel), net=b.net_names[V["net"][sel[0]]], limit=limit, unit="mm", basis=fabr.src(key), kind=name)
        metrics["vias"] = {"count": int(len(V["x"])), "min_hole_mm": round(float(V["drill"].min()), 3),
                           "min_ring_mm": round(float(ring.min()), 3)}
    # ---- pad holes
    holes = [p for p in b.pads if p["kind"] in ("pth", "npth") and p.get("drill", 0) > 0]
    rmin, rrec = lim("pth_ring_min_mm"), lim("pth_ring_rec_mm")
    nmin, dmax, slot = lim("npth_min_mm"), lim("drill_max_mm"), lim("plated_slot_min_mm")
    for p in holes:
        dx, dy = p["drill"], p.get("drill_y") or p["drill"]
        small = min(dx, dy)
        if p["kind"] == "npth":
            if nmin is not None and small < nmin - 1e-6:
                agg.add(("npth", round(small, 3)), "error", small, f"non-plated hole of {small:g} mm, below the {nmin:g} mm minimum "
                        f"({fabr.src('npth_min_mm')})", p["x"], p["y"], part=p["ref"], limit=nmin, unit="mm", basis=fabr.src("npth_min_mm"), kind="npth")
        else:
            # the narrowest ring of any copper layer (a padstack may have a smaller pad on inner layers)
            rg = min(min(sx_ - dx, sy_ - dy) / 2 for sx_, sy_ in ((p.get("layer_size") or {}).values() or [(p["sx"], p["sy"])]))
            if rmin is not None and rg < rmin - TOL:
                agg.add(("pth_ring", p["ref"]), "error", rg, f"{p['ref']}.{p['num']}: annular ring of {rg:.3f} mm, below the absolute minimum "
                        f"of {rmin:g} mm ({fabr.src('pth_ring_min_mm')}: {fabr.limits['pth_ring_min_mm']['note']})", p["x"], p["y"],
                        part=p["ref"], net=p["net"], limit=rmin, unit="mm", basis=fabr.src("pth_ring_min_mm"), kind="pth_ring:" + p["ref"])
            elif rrec is not None and rg < rrec - TOL:
                agg.add(("pth_ring_rec", p["ref"]), "info", rg, f"{p['ref']}.{p['num']}: annular ring of {rg:.3f} mm, below the recommended "
                        f"{rrec:g} mm ({fabr.src('pth_ring_rec_mm')})", p["x"], p["y"], part=p["ref"], net=p["net"], limit=rrec, unit="mm",
                        basis=fabr.src("pth_ring_rec_mm"), kind="pth_ring_rec:" + p["ref"])
            if slot is not None and abs(dx - dy) > 1e-6 and small < slot - 1e-6:
                agg.add(("slot", p["ref"]), "error", small, f"{p['ref']}.{p['num']}: plated slot {small:g} mm wide, below the {slot:g} mm "
                        f"minimum ({fabr.src('plated_slot_min_mm')})", p["x"], p["y"], part=p["ref"], limit=slot, unit="mm",
                        basis=fabr.src("plated_slot_min_mm"), kind="slot:" + p["ref"])
        if dmax is not None and max(dx, dy) > dmax + 1e-6 and abs(dx - dy) < 1e-6:
            agg.add(("drill_max", p["ref"]), "error", -max(dx, dy), f"{p['ref']}.{p['num']}: hole of {max(dx, dy):g} mm, above the largest drill of "
                    f"{dmax:g} mm ({fabr.src('drill_max_mm')})", p["x"], p["y"], part=p["ref"], limit=dmax, unit="mm",
                    basis=fabr.src("drill_max_mm"), kind="drill_max:" + p["ref"])
    # ---- holes as stadiums: a round hole is a point, a slot the segment between its two end centres
    def stadium(x, y, dx, dy, rot):
        if abs(dx - dy) < 1e-6:
            return x, y, x, y, dx / 2
        r = min(dx, dy) / 2
        half = (max(dx, dy) - min(dx, dy)) / 2
        a = math.radians(rot or 0.0) + (0.0 if dx >= dy else math.pi / 2)
        ux, uy = math.cos(a), -math.sin(a)            # KiCad: y grows downwards, angles turn counter-clockwise
        return x - half * ux, y - half * uy, x + half * ux, y + half * uy, r
    H = [stadium(V["x"][k], V["y"][k], V["drill"][k], V["drill"][k], 0) + ("via", int(V["net"][k]), int(V["top"][k]), int(V["bot"][k]), None)
         for k in range(len(V["x"]))]
    H += [stadium(p["x"], p["y"], p["drill"], p.get("drill_y") or p["drill"], p.get("rot", 0)) + (p["kind"], p["net_id"], 0, L - 1, p)
          for p in holes]
    hseg = np.array([h[:4] for h in H]) if H else np.zeros((0, 4))
    hr = np.array([h[4] for h in H]) if H else np.zeros(0)

    def seg_seg(a, b_):
        return geom.seg_seg_dist(tuple(a), tuple(b_))

    # ---- castellated holes: plated holes the board edge cuts through
    outline = b.outline_rings()
    cmin, cspace = lim("castellated_hole_min_mm"), lim("castellated_spacing_mm")
    cast = []
    for k, h in enumerate(H):
        if h[5] != "pth" or not outline:
            continue
        cx, cy = (h[0] + h[2]) / 2, (h[1] + h[3]) / 2
        s_ = geom.ring_segments(outline)
        dmin = float(geom.point_seg_dist(cx, cy, s_[:, 0], s_[:, 1], s_[:, 2], s_[:, 3]).min())
        if dmin < h[4] - 1e-3:
            cast.append(k)
            p = h[9]
            if cmin is not None and 2 * h[4] < cmin - 1e-6:
                agg.add(("castellated", p["ref"]), "error", 2 * h[4], f"{p['ref']}.{p['num']}: castellated hole of {2 * h[4]:g} mm, below the "
                        f"{cmin:g} mm minimum ({fabr.src('castellated_hole_min_mm')})", p["x"], p["y"], part=p["ref"], limit=cmin, unit="mm",
                        basis=fabr.src("castellated_hole_min_mm"), kind="castellated:" + p["ref"])
    if cspace is not None:
        for a_ in range(len(cast)):
            for c_ in range(a_ + 1, len(cast)):
                i_, j_ = cast[a_], cast[c_]
                wall = seg_seg(hseg[i_], hseg[j_]) - hr[i_] - hr[j_]
                if wall < cspace - 1e-3:
                    p = H[i_][9]
                    agg.add(("castellated_spacing", p["ref"]), "error", wall, f"castellated holes {max(wall, 0):.3f} mm apart hole edge to hole "
                            f"edge, below {cspace:g} mm ({fabr.src('castellated_spacing_mm')})", p["x"], p["y"], part=p["ref"], limit=cspace,
                            unit="mm", basis=fabr.src("castellated_spacing_mm"), kind="castellated_spacing")
    metrics["castellated"] = {"holes": len(cast)}

    # ---- hole to hole: holes that cut into each other fail as such (geometry); the fabricator's figure
    # is judged in the measurand the profile records (wall to wall), or centre to centre when the board
    # config says so ([dfm] hole_spacing = "centre": an assumption of the review), and a pair that meets
    # it only in that reading is noted
    hv, hp = lim("via_hole_spacing_mm"), lim("pad_hole_spacing_mm")
    hs_cfg = str(ctx.cfg["dfm"].get("hole_spacing") or "").lower()
    if hs_cfg and hs_cfg not in ("centre", "center", "wall"):
        raise ValueError(f"[dfm] hole_spacing = {hs_cfg!r}: give \"centre\" or \"wall\"")
    assumption = None
    if hs_cfg in ("centre", "center"):
        assumption = (f"hole-to-hole spacing read centre to centre (board config [dfm] hole_spacing): {fabr.name}'s pages do not say "
                      f"which; wall to wall, the stricter reading, is the profile's")
    is_via = np.array([h[5] == "via" for h in H], bool)
    if len(H) > 1:
        cxy = np.c_[(hseg[:, 0] + hseg[:, 2]) / 2, (hseg[:, 1] + hseg[:, 3]) / 2]
        span = np.hypot(hseg[:, 2] - hseg[:, 0], hseg[:, 3] - hseg[:, 1]) / 2
        reach = 2 * float((hr + span).max()) + max([v for v in (hv, hp) if v is not None] + [0.0])
        for i_, j_ in cKDTree(cxy).query_pairs(reach):
            cc = seg_seg(hseg[i_], hseg[j_])
            wall = cc - hr[i_] - hr[j_]
            mx, my = (cxy[i_][0] + cxy[j_][0]) / 2, (cxy[i_][1] + cxy[j_][1]) / 2
            if wall < 1e-3:
                agg.add(("hole_overlap",), "error", wall, f"two holes {'touch' if wall > -1e-3 else f'overlap by {-wall:.3f} mm'}: "
                        f"drills that cut into each other make one ragged hole", mx, my, limit=0.0, unit="mm", basis="geometry",
                        kind="hole_overlap")
                continue
            limit, key = (hv, "via_hole_spacing_mm") if (is_via[i_] or is_via[j_]) else (hp, "pad_hole_spacing_mm")
            if limit is None:
                continue
            centre = (hs_cfg in ("centre", "center")) if hs_cfg else fabr.limits[key].get("measurand", "hole_wall_to_wall") == "hole_centre_to_centre"
            val = cc if centre else wall
            how = "centre to centre" if centre else "wall to wall"
            if val < limit - 1e-3:
                agg.add(("hole_hole", key), "error", val, f"two holes {val:.3f} mm apart {how}" + (f" ({wall:.3f} mm wall to wall)" if centre else "") + ", below "
                        f"{limit:g} mm ({fabr.src(key)})", mx, my, limit=limit, unit="mm", basis=fabr.src(key), kind="hole_hole:" + key)
            elif centre and wall < limit - 1e-3:
                agg.add(("hole_hole_wall", key), "info", wall, f"two holes {cc:.3f} mm apart centre to centre and {wall:.3f} mm wall to wall: "
                        f"they meet {fabr.name}'s {limit:g} mm only if it is measured centre to centre ({fabr.src(key)})", mx, my,
                        limit=limit, unit="mm", basis=fabr.src(key), kind="hole_hole_wall:" + key)
    # ---- hole to copper of another net, on every layer the hole passes through. Candidates come from
    # the board raster (a screen wider than its pixel); each is measured exactly on the vector data
    # (exact.Copper): the hole as its stadium, the copper as KiCad describes it. A comparison is exact
    # to KiCad's unit (1 nm) unless the nearest copper is a custom pad's polygon, whose error is bounded.
    from . import exact
    lim_c = {"via": (lim("via_hole_to_copper_mm"), lim("inner_via_hole_to_copper_mm"), "via_hole_to_copper_mm", "inner_via_hole_to_copper_mm"),
             "pth": (lim("pth_hole_to_copper_mm"), lim("inner_pth_hole_to_copper_mm"), "pth_hole_to_copper_mm", "inner_pth_hole_to_copper_mm"),
             "npth": (lim("npth_hole_to_copper_mm"), lim("inner_npth_hole_to_copper_mm") if lim("inner_npth_hole_to_copper_mm") is not None
                      else lim("npth_hole_to_copper_mm"), "npth_hole_to_copper_mm",
                      "inner_npth_hole_to_copper_mm" if "inner_npth_hole_to_copper_mm" in fabr.limits else "npth_hole_to_copper_mm")}
    rast = [b.raster(l) for l in range(L)]
    cu = {}
    cand = marginal_n = 0
    for (x1_, y1_, x2_, y2_, r, kind, nid, top, bot, _p) in H:
        outer, inner, ko, ki = lim_c[kind]
        big = max(v for v in (outer, inner, 0.0) if v is not None)
        if big <= 0:
            continue
        R = r + big + 2 * g.res
        i0, j0 = g.ij(min(x1_, x2_) - R, min(y1_, y2_) - R)
        i1, j1 = g.ij(max(x1_, x2_) + R, max(y1_, y2_) + R)
        i0, j0, i1, j1 = max(int(i0), 0), max(int(j0), 0), min(int(i1) + 1, g.ny), min(int(j1) + 1, g.nx)
        if i0 >= i1 or j0 >= j1:
            continue
        xs = g.x0 + (np.arange(j0, j1) + 0.5) * g.res
        ys = g.y0 + (np.arange(i0, i1) + 0.5) * g.res
        X, Y = np.meshgrid(xs, ys)
        dist = geom.point_seg_dist(X, Y, x1_, y1_, x2_, y2_) - r - g.res / 2
        for l in range(top, bot + 1):
            limit, key = (outer, ko) if l in (0, L - 1) else (inner, ki)
            if limit is None:
                continue
            sub = rast[l][i0:i1, j0:j1]
            other = (sub != 0) & (sub != nid) if nid else (sub != 0)
            if not (other & (dist < limit + 2 * g.res)).any():
                continue
            cand += 1
            if l not in cu:
                cu[l] = exact.Copper(b, l)
            m = cu[l].clearance(x1_, y1_, x2_, y2_, r, nid, limit + 0.01)
            if m is None:
                continue
            lo, hi, n_, mx_, my_ = m
            if lo >= limit - exact.TOL:
                continue
            net = b.net_names[n_]
            what = "via" if kind == "via" else kind.upper() + " hole"
            x, y = (x1_ + x2_) / 2, (y1_ + y2_) / 2
            who = _p["ref"] if _p else None
            if hi < limit - exact.TOL:
                agg.add(("hole_copper", kind, b.layers[l], who), "error", hi, f"{what} wall {max(hi, 0):.4f} mm from copper of {net}, below "
                        f"{limit:g} mm ({fabr.src(key)})" + ("; the copper cuts into the hole" if hi < 0 else ""), x, y, net=net, layer=b.layers[l],
                        limit=limit, unit="mm", basis=fabr.src(key), kind=f"hole_copper:{kind}")
            else:
                marginal_n += 1
                agg.add(("hole_copper_marginal", kind, l in (0, L - 1)), "warning", hi, f"{what} wall between {max(lo, 0):.4f} and {hi:.4f} mm "
                        f"from copper of {net}: the nearest copper is a custom pad, whose polygon lies up to {exact.POLY_ERR * 1000:g} um inside its "
                        f"true shape, and the {limit:g} mm limit ({fabr.src(key)}) falls in between", x, y, net=net, layer=b.layers[l],
                        limit=limit, unit="mm", basis=fabr.src(key), kind=f"hole_copper_marginal:{kind}")
    metrics["hole_copper"] = {"candidates_measured_exactly": cand, "tolerance_mm": exact.TOL, "bounded_not_exact": marginal_n}
    # ---- copper to the board edge, exactly on the vector data (the outline's arcs are chords: a bound)
    edge = lim("copper_to_edge_mm")
    if edge is not None and outline:
        O, tree, O_err = exact.outline_index(b)
        # castellated pads reach the edge by design: their copper is not judged against the edge
        skip = [(H[k][9]["x"], H[k][9]["y"], max(H[k][9]["sx"], H[k][9]["sy"]) / 2 + 2 * H[k][4]) for k in cast]
        for l in range(L):
            if l not in cu:
                cu[l] = exact.Copper(b, l)
            m = cu[l].edge(O, tree, edge, O_err, skip) if tree is not None else None
            if m is None or m[0] >= edge - exact.TOL:
                continue
            lo, hi, nid_, x, y = m
            sev, how = ("error", f"{max(hi, 0):.4f} mm from the board edge, below") if hi < edge - exact.TOL else \
                ("warning", f"between {max(lo, 0):.4f} and {hi:.4f} mm from the board edge (an arc of the outline or of a track is "
                            f"read as chords, which lie up to {(hi - lo) * 1000:.2g} um inside the curve), and so maybe below")
            agg.add(("edge" if sev == "error" else "edge_marginal", b.layers[l]), sev, hi, f"copper of {b.net_names[nid_]} {how} {edge:g} mm "
                    f"({fabr.src('copper_to_edge_mm')})", float(x), float(y), net=b.net_names[nid_], layer=b.layers[l], limit=edge, unit="mm",
                    basis=fabr.src("copper_to_edge_mm"), kind="edge" if sev == "error" else "edge_marginal")
    # ---- board thickness
    t = b.stack.thickness
    tmin, tmax = lim("thickness_min_mm"), lim("thickness_max_mm")
    for lo_hi, limit, key in (("below", tmin, "thickness_min_mm"), ("above", tmax, "thickness_max_mm")):
        if limit is not None and ((t < limit - 1e-3) if lo_hi == "below" else (t > limit + 1e-3)):
            agg.add(("thickness",), "error", t, f"board thickness {t:.2f} mm, {lo_hi} the {limit:g} mm {'minimum' if lo_hi == 'below' else 'maximum'} "
                    f"({fabr.src(key)})", limit=limit, unit="mm", basis=fabr.src(key), kind="thickness")
    opts = lim("thickness_options_mm")
    if opts and not any(abs(t - o) <= 0.1 * o + 1e-6 for o in opts):
        agg.add(("thickness_options",), "error", t, f"board thickness {t:.2f} mm is none of the {', '.join(f'{o:g}' for o in opts)} mm the "
                f"{fabr.service_name} builds (within 10 %) ({fabr.src('thickness_options_mm')})", limit=min(opts, key=lambda o: abs(o - t)),
                unit="mm", basis=fabr.src("thickness_options_mm"), kind="thickness_options")
    # ---- aspect ratio: a through hole's board thickness over its drill; a blind via's depth over its drill
    plated = np.r_[V["drill"], [min(p["drill"], p.get("drill_y") or p["drill"]) for p in holes if p["kind"] == "pth"]]
    ar_max, mar_max = lim("aspect_ratio_max"), lim("microvia_aspect_ratio_max")
    through = (V["top"] == 0) & (V["bot"] == L - 1) if len(V["x"]) else np.zeros(0, bool)
    th_drills = np.r_[V["drill"][through], [min(p["drill"], p.get("drill_y") or p["drill"]) for p in holes if p["kind"] == "pth"]]
    if ar_max is not None and len(th_drills):
        for u in np.unique(np.round(th_drills, 4)):
            ar = t / float(u)
            if ar > ar_max + 1e-6:
                sel_v = np.flatnonzero(through & (np.abs(V["drill"] - u) < 5e-5)) if len(V["x"]) else []
                x, y = (V["x"][sel_v[0]], V["y"][sel_v[0]]) if len(sel_v) else next(((p["x"], p["y"]) for p in holes if abs(p["drill"] - u) < 5e-5), (None, None))
                n_ = int(np.sum(np.abs(th_drills - u) < 5e-5))
                agg.add(("aspect", float(u)), fabr.severity("aspect_ratio_max", "error"), -ar,
                        f"{n_} plated through holes of {u:g} mm in a {t:.2f} mm board: aspect ratio {ar:.1f}:1, above {ar_max:g}:1 "
                        f"({fabr.src('aspect_ratio_max')})", x, y, n=n_, limit=ar_max, unit="", basis=fabr.src("aspect_ratio_max"), kind="aspect_ratio")
    micro = []
    if mar_max is not None and len(V["x"]):
        cuz = {c["name"]: c for c in b.stack.copper}
        for k in np.flatnonzero(~through):
            a, z = b.layers[int(V["top"][k])], b.layers[int(V["bot"][k])]
            if a not in cuz or z not in cuz:
                continue
            depth = cuz[z]["z_top"] - cuz[a]["z_bot"]               # dielectric between the via's two copper layers
            r_ = depth / float(V["drill"][k])
            micro.append(r_)
            if r_ > mar_max + 1e-6:
                agg.add(("micro_aspect", a, z, round(float(V["drill"][k]), 4)), "error", -r_,
                        f"blind or buried via {a} to {z}, {float(V['drill'][k]):g} mm drill through {depth:.3f} mm of dielectric: depth over "
                        f"drill {r_:.2f}:1, above {mar_max:g}:1 ({fabr.src('microvia_aspect_ratio_max')})", V["x"][k], V["y"][k],
                        net=b.net_names[V["net"][k]], limit=mar_max, unit="", basis=fabr.src("microvia_aspect_ratio_max"), kind="microvia_aspect")
    # ---- hole wall to the board edge (castellated holes cut it on purpose)
    hedge = lim("hole_to_edge_mm")
    if hedge is not None and outline:
        so = geom.ring_segments(outline)
        for k, h in enumerate(H):
            if k in cast:
                continue
            cx, cy = (h[0] + h[2]) / 2, (h[1] + h[3]) / 2
            dd = min(float(geom.point_seg_dist(px_, py_, so[:, 0], so[:, 1], so[:, 2], so[:, 3]).min()) for px_, py_ in ((h[0], h[1]), (h[2], h[3]), (cx, cy))) - h[4]
            if dd < hedge - 1e-3:
                who = f"{h[9]['ref']}.{h[9]['num']}" if h[9] else "via"
                agg.add(("hole_edge", h[5]), "error", dd, f"{who}: hole wall {max(dd, 0):.3f} mm from the board edge, below {hedge:g} mm "
                        f"({fabr.src('hole_to_edge_mm')})", cx, cy, limit=hedge, unit="mm", basis=fabr.src("hole_to_edge_mm"), kind="hole_edge")
    # ---- hole density: holes over the board's area
    dens = lim("hole_density_per_in2")
    area_in2 = None
    if outline:
        outer = max(outline, key=lambda r: abs(geom.ring_area(r)))
        area_in2 = (2 * abs(geom.ring_area(outer)) - sum(abs(geom.ring_area(r)) for r in outline)) / 645.16
        if dens is not None and area_in2 > 0 and len(H) / area_in2 > dens + 1e-6:
            agg.add(("density",), fabr.severity("hole_density_per_in2", "error"), -len(H) / area_in2,
                    f"{len(H)} holes in {area_in2:.2f} sq in: {len(H) / area_in2:.0f} holes per sq in, above the {dens:g} of the "
                    f"{fabr.service_name} ({fabr.src('hole_density_per_in2')})", limit=dens, unit="holes/in2",
                    basis=fabr.src("hole_density_per_in2"), kind="hole_density")
    # ---- back-drilled vias: the back drill (drill + oversize) to copper of other nets, on the layers it cuts
    bd_lim, bd_over = lim("backdrill_to_copper_mm"), fabr.get("backdrill_oversize_mm")
    n_bd = 0
    if bd_lim is not None and len(V["x"]):
        for k, v in enumerate(b.snap["vias"]):
            bd = v.get("backdrill") or {}
            cut = []
            if bd.get("bottom_to") in b.layers:
                cut += list(range(b.layers.index(bd["bottom_to"]) + 1, L))
            if bd.get("top_to") in b.layers:
                cut += list(range(0, b.layers.index(bd["top_to"])))
            if not cut:
                continue
            n_bd += 1
            r_bd = (float(V["drill"][k]) + (bd_over if bd_over is not None else 0.0)) / 2
            for l in cut:
                if l not in cu:
                    cu[l] = exact.Copper(b, l)
                m = cu[l].clearance(V["x"][k], V["y"][k], V["x"][k], V["y"][k], r_bd, int(V["net"][k]), bd_lim + 0.01)
                if m is None or m[1] >= bd_lim - exact.TOL:
                    continue
                agg.add(("backdrill", b.layers[l]), "error", m[1], f"back-drilled via: the {2 * r_bd:g} mm back drill (drill + {bd_over or 0:g} mm, "
                        f"{fabr.src('backdrill_oversize_mm') if bd_over is not None else 'no oversize published'}) passes {max(m[1], 0):.3f} mm from "
                        f"copper of {b.net_names[m[2]]} on {b.layers[l]}, below {bd_lim:g} mm ({fabr.src('backdrill_to_copper_mm')})",
                        V["x"][k], V["y"][k], net=b.net_names[V["net"][k]], layer=b.layers[l], limit=bd_lim, unit="mm",
                        basis=fabr.src("backdrill_to_copper_mm"), kind="backdrill")
    metrics["board"] = {"thickness_mm": round(t, 3), "holes": int(len(H)),
                        "aspect_ratio": round(t / float(th_drills.min()), 1) if len(th_drills) else None,
                        "max_blind_aspect_ratio": round(max(micro), 2) if micro else None,
                        "holes_per_in2": round(len(H) / area_in2, 1) if area_in2 else None, "backdrilled_vias": n_bd}
    return dict(result("fab_drill", "MF13", "Holes, annular rings and the clearances around them", {
        "tolerance_mm": exact.TOL, "hole_spacing": "centre to centre" if hs_cfg in ("centre", "center") else "wall to wall"},
        metrics, agg.findings()), checked=int(len(H)), **({"assumption": assumption} if assumption else {}))


# ------------------------------------------------------------------------------------------------
# MF4 / MF5 / MF14

def rule_mask_web(ctx, fabr):
    b = ctx.b
    lim = lambda k: fabr.judge(k, "mask_web")
    web, spacing, pp, fexp = lim("mask_web_mm"), lim("mask_pad_spacing_mm"), lim("smd_pad_to_pad_mm"), lim("mask_expansion_mm")
    pmin = lim("smd_pad_min_mm")
    reach = max(v for v in (web, spacing, pp, 0.05) if v is not None) + 0.02
    worst, metrics, npads = {}, {}, 0
    for mname, li in (("F.Mask", 0), ("B.Mask", len(b.layers) - 1)):
        P = sorted(_mask_pads(b, mname), key=lambda q: q["bb"][0])
        npads += len(P)
        pairs, min_web = 0, None
        for a_, A in enumerate(P):
            for B in P[a_ + 1:]:
                if B["bb"][0] > A["bb"][2] + reach:
                    break
                if B["bb"][1] > A["bb"][3] + reach or B["bb"][3] < A["bb"][1] - reach:
                    continue
                pa, pb = A["pad"], B["pad"]
                if pa["ref"] == pb["ref"] and pa["num"] == pb["num"]:
                    continue
                w = geom.rings_distance(A["mask"], B["mask"])
                if w > reach:
                    continue
                gap = geom.rings_distance(A["cu"], B["cu"])
                same = pa["net_id"] == pb["net_id"] and pa["net_id"] != 0
                if same and gap <= TOL:
                    continue                                   # one piece of copper
                pairs += 1
                min_web = w if min_web is None else min(min_web, w)
                x, y = (pa["x"] + pb["x"]) / 2, (pa["y"] + pb["y"]) / 2
                name = f"{pa['ref']}.{pa['num']} - {pb['ref']}.{pb['num']}"
                at_fab = "" if fexp is None else (f"; at the {fexp * 1000:.0f} um expansion {fabr.name} says it plots, "
                                                  f"{max(gap - 2 * fexp, 0):.3f} mm would remain")
                found = []
                if same:
                    if web is not None and w < web - TOL:
                        sev = "warning" if pa["ref"] != pb["ref"] else "info"
                        found.append(("same_net", sev, w, web, "mask_web_mm", f"pads of one net ({pa['net']}) {gap:.3f} mm apart with "
                                      f"{'no' if w <= TOL else f'a {w:.3f} mm'} solder-mask web between them: the joints share solder, "
                                      f"which can starve one or pull a part{at_fab}"))
                else:
                    if pp is not None and pa["kind"] == pb["kind"] == "smd" and gap < pp - TOL:
                        found.append(("pad_gap", "error", gap, pp, "smd_pad_to_pad_mm", f"pads {gap:.3f} mm apart, below the {pp:g} mm "
                                      f"minimum between SMD pads of different nets ({fabr.src('smd_pad_to_pad_mm')})"))
                    if w <= TOL:
                        if spacing is not None and gap < spacing - TOL:
                            found.append(("no_dam", "warning", gap, spacing, "mask_pad_spacing_mm", f"no solder-mask web: pads {gap:.3f} mm "
                                          f"apart, less than the {spacing:g} mm that keeps a web ({fabr.src('mask_pad_spacing_mm')}); "
                                          f"solder can bridge"))
                        else:
                            found.append(("no_dam", "warning", w, web, "mask_web_mm", f"the mask openings merge as drawn although the pads "
                                          f"are {gap:.3f} mm apart (expansion {max(A['exp'], B['exp']) * 1000:.0f} um){at_fab}"))
                    elif web is not None and w < web - TOL:
                        found.append(("web", "error", w, web, "mask_web_mm", f"solder-mask web of {w:.3f} mm as drawn, below the {web:g} mm "
                                      f"minimum ({fabr.src('mask_web_mm')}): it will be removed or lift{at_fab}"))
                for kind, sev, val, limit, key, msg in found:
                    k = (mname, tuple(sorted((pa["ref"], pb["ref"]))), kind)
                    e = worst.setdefault(k, {"n": 0, "val": 1e9})
                    e["n"] += 1
                    if val < e["val"]:
                        e.update(val=val, sev=sev, limit=limit, msg=msg, name=name, x=x, y=y, layer=b.layers[li],
                                 nets=(pa["net"], pb["net"]), part=pa["ref"], key=key)
        metrics[mname] = {"openings": len(P), "close_pairs": pairs, "min_web_mm": None if min_web is None else round(max(min_web, 0.0), 4)}
        if pmin is not None:
            for q in P:
                p = q["pad"]
                # a copper pad smaller than the smallest pad both ways; its size is measured from its
                # copper (a custom pad's anchor is not its size; mask- or paste-only openings are not pads)
                if p["kind"] == "smd" and p["layers"] and max(p["sx"], p["sy"]) < pmin - 1e-6:
                    e = worst.setdefault((mname, (p["ref"], p["ref"]), "pad_min"), {"n": 0, "val": 1e9})
                    e["n"] += 1
                    if max(p["sx"], p["sy"]) < e["val"]:
                        e.update(val=max(p["sx"], p["sy"]), sev="error", limit=pmin, name=f"{p['ref']}.{p['num']}", x=p["x"], y=p["y"],
                                 layer=b.layers[li], nets=(p["net"], p["net"]), part=p["ref"], key="smd_pad_min_mm",
                                 msg=f"SMD pad {p['sx']:g} x {p['sy']:g} mm, below the smallest pad of {pmin:g} mm ({fabr.src('smd_pad_min_mm')})")
    fs = []
    for (mname, refs, kind), e in sorted(worst.items(), key=lambda kv: (kv[1]["sev"] != "error", kv[0][2], kv[1]["val"])):
        more = (f" ({e['n']} {'pads' if kind == 'pad_min' else 'pad pairs'} of {' / '.join(dict.fromkeys(refs))}; worst shown)"
                if e["n"] > 1 else "")
        fs.append(finding("mask_web", e["sev"], f"{e['name']}: {e['msg']}{more}", e["nets"][0], e["layer"], e["x"], e["y"],
                          value=round(e["val"], 4), limit=e["limit"], unit="mm", aggressor=e["nets"][1] if e["nets"][1] != e["nets"][0] else "",
                          part=e["part"], kind=f"{kind}:{'/'.join(refs)}", pairs=e["n"], basis=fabr.src(e["key"])))
    return dict(result("mask_web", "MF4", "Solder-mask web and pad spacing", {"web_mm": web, "pad_spacing_mm": spacing,
                       "smd_pad_to_pad_mm": pp, "fab_expansion_mm": fexp}, metrics, fs), checked=npads)


def rule_mask_exposed(ctx, fabr, res):
    """Per pad with a mask opening: copper of another net inside the opening (fail) or closer to it than
    the fabricator's opening-to-track clearance (warn). Also the copper of the pad's own net that the
    opening uncovers beyond the pad (`exposure`, listed with the chips)."""
    b = ctx.b
    g = b.grid()
    lim = fabr.judge("mask_to_track_mm", "mask_exposed")
    reach = (lim or 0.1) + 0.1
    worst, exposure, checked, total = {}, {}, 0, 0
    for mname, li in (("F.Mask", 0), ("B.Mask", len(b.layers) - 1)):
        r = b.raster(li)
        P = _mask_pads(b, mname)
        total += len(P)
        bbs = np.array([q["bb"] for q in P]) if P else np.zeros((0, 4))
        for kq, q in enumerate(P):
            p = q["pad"]
            nid = p["net_id"]
            x0, y0, x1, y1 = q["bb"]
            i0, j0 = g.ij(x0 - reach, y0 - reach)
            i1, j1 = g.ij(x1 + reach, y1 + reach)
            sub = r[max(int(i0), 0):int(i1) + 1, max(int(j0), 0):int(j1) + 1]
            if not ((sub != 0) & (sub != nid)).any() and q["exp"] <= 0:
                continue
            checked += 1
            gw, lab = b.raster_window(li, x0 - reach, y0 - reach, x1 + reach, y1 + reach, res)
            O = geom.raster_rings(gw, q["mask"])
            Pm = geom.raster_rings(gw, q["cu"])
            own = (lab == nid) if nid else Pm
            if Pm.any():
                exposure[(p["ref"], p["num"])] = 1.0 + int((O & own & ~Pm).sum()) / float(Pm.sum())
            foreign = (lab != 0) & ~own
            # the copper of the part's own pads is its land pattern (pads of one footprint that overlap, a
            # no-connect pin tied into a tab), not copper of another net that strays into the opening
            for q2 in b.pads_by_ref.get(p["ref"], []):
                if q2 is not p and q2["poly"]:
                    foreign &= ~geom.raster_rings(gw, _rings(q2["poly"]))
            # copper under another pad's own opening is that pad (MF4 judges the web between the two)
            for ko in np.flatnonzero((bbs[:, 0] <= x1 + reach) & (bbs[:, 2] >= x0 - reach) & (bbs[:, 1] <= y1 + reach) & (bbs[:, 3] >= y0 - reach)):
                if ko != kq:
                    foreign &= ~geom.raster_rings(gw, P[ko]["mask"])
            if not foreign.any():
                continue
            inside = O & foreign
            found = None
            if inside.sum() >= 6:
                net = b.net_names[int(np.bincount(lab[inside]).argmax())]
                area = float(inside.sum()) * res * res
                found = ("exposed", "error", -area, 0.0, net, "as drawn",
                         f"{area * 1e6:.0f} um2 of {net} lies inside the mask opening of the pad as drawn: solder can bridge to it")
            elif lim is not None:
                d = ndimage.distance_transform_edt(~O)
                dmin = (float(d[foreign].min()) - 1.0) * res
                if dmin < lim - 1.5 * res:
                    k = np.flatnonzero(foreign.ravel())[int(np.argmin(d[foreign]))]
                    net = b.net_names[int(lab.ravel()[k])]
                    found = ("near", "warning", dmin, lim, net, fabr.src("mask_to_track_mm"),
                             f"{net} is {max(dmin, 0) * 1000:.0f} um from the mask opening, closer than {lim * 1000:.0f} um "
                             f"({fabr.src('mask_to_track_mm')}): mask misregistration can uncover it")
            if found:
                kind, sev, val, limit, net, basis, msg = found
                e = worst.setdefault((p["ref"], kind), {"n": 0, "val": 1e9})
                e["n"] += 1
                if val < e["val"]:
                    e.update(val=val, sev=sev, limit=limit, msg=msg, pad=p, layer=b.layers[li], other=net, basis=basis)
    fs = []
    for (ref, kind), e in sorted(worst.items(), key=lambda kv: (kv[0][1], kv[1]["val"])):
        p = e["pad"]
        more = f" ({e['n']} pads of {ref}; worst shown)" if e["n"] > 1 else ""
        val = -e["val"] if kind == "exposed" else e["val"]
        fs.append(finding("mask_exposed", e["sev"], f"{ref}.{p['num']}: {e['msg']}{more}", p["net"], e["layer"], p["x"], p["y"],
                          value=round(val, 5), limit=e["limit"], unit="mm2" if kind == "exposed" else "mm", aggressor=e["other"],
                          part=ref, kind=kind, pads=e["n"], basis=e["basis"]))
    metrics = {"pads": {"openings": total, "measured": checked, "with_exposure": sum(1 for v in exposure.values() if v > 1.02)}}
    return dict(result("mask_exposed", "MF5", "Copper of another net inside or beside a mask opening",
                       {"opening_to_track_mm": lim, "res_mm": res}, metrics, fs), checked=total), exposure


def rule_via_pad(ctx, fabr):
    b, cfg = ctx.b, ctx.cfg
    V = b.vias
    L = len(b.layers)
    # each via's covering: as the design states it (KiCad 10 stores filling, capping and plugging per via
    # and as board defaults), else as the board config states it for every via, else the profile's
    # default -- which the fabricator applies to the vias the order names: the vias in SMD pads (the ones
    # the order checklist says to name); every other via is judged as KiCad tents it
    cfg_cover = cfg["dfm"]["via_cover"]
    dflt = fabr.get("via_cover") or "tented"
    dsrc = (fabr.src("via_cover") + ": " + fabr.limits["via_cover"]["note"]) if "via_cover" in fabr.limits else "assumed"
    assumed_in_pad = set()

    def cover_of(k, in_pad):
        pr = b.snap["vias"][k].get("protect") or {}
        if pr.get("filled"):
            return "filled", "the design (KiCad's via filling)"
        if any(pr.get("plugged") or []):
            return "plugged", "the design (KiCad's via plugging)"
        if pr.get("filled") is False and not cfg_cover:
            return "as drawn", "the design (via not filled)"
        if cfg_cover:
            return cfg_cover, "board config"
        if in_pad:
            assumed_in_pad.add(k)
            return dflt, dsrc
        return "as drawn", "KiCad's tenting of the via (not named for filling)"
    cover = cfg_cover or dflt
    csrc = "board config" if cfg_cover else dsrc
    web = fabr.judge("mask_web_mm", "via_pad")
    fmin, fmax = fabr.judge("filled_via_min_mm", "via_pad"), fabr.judge("filled_via_max_mm", "via_pad")
    plug = fabr.judge("plugged_to_opening_mm", "via_pad")
    pmax = fabr.judge("plugged_via_max_mm", "via_pad")
    # a service that does not tent vias leaves open every via KiCad would tent (unless it is filled)
    no_tent = fabr.judge("tenting", "via_pad") is False
    untented_by_service = set()
    agg = Agg("via_pad")
    n_pads = 0
    in_pad_vias = set()             # a via in two pads (or on both sides) counts once
    for mname, li, side in (("F.Mask", 0, 0), ("B.Mask", L - 1, 1)):
        sel = np.flatnonzero((V["top"] <= li) & (V["bot"] >= li)) if len(V["x"]) else np.zeros(0, int)
        P = [q for q in _mask_pads(b, mname) if q["pad"]["kind"] == "smd"]
        n_pads += len(P)
        if not len(sel) or not P:
            continue
        tree = cKDTree(np.c_[V["x"][sel], V["y"][sel]])
        vmax = float(V["d"][sel].max()) / 2
        for q in P:
            p = q["pad"]
            x0, y0, x1, y1 = q["bb"]
            reach = math.hypot(x1 - x0, y1 - y0) / 2 + vmax + max(web or 0.1, plug or 0.0) + 0.1
            for kk in tree.query_ball_point(((x0 + x1) / 2, (y0 + y1) / 2), reach):
                k = int(sel[kk])
                vx, vy, vdia, vdr = V["x"][k], V["y"][k], V["d"][k], V["drill"][k]
                same = int(V["net"][k]) == p["net_id"] and p["net_id"] != 0
                dcu = _pt_rings(vx, vy, q["cu"])
                if same and dcu < vdr / 2:
                    in_pad_vias.add(k)
                    cv, cs = cover_of(k, True)
                    if cv == "filled":
                        # the range is of drill sizes (the profile's measurand; the via-covering article
                        # gives its upper bound as a hole size)
                        if fmin is not None and not (fmin - 1e-6 <= vdr <= fmax + 1e-6):
                            agg.add(("fill_range", p["ref"]), "error", vdr, f"{p['ref']}.{p['num']}: via hole of {vdr:g} mm in the pad; the "
                                    f"filled and capped process takes holes of {fmin:g} to {fmax:g} mm ({fabr.src('filled_via_max_mm')})", vx, vy,
                                    part=p["ref"], net=p["net"], layer=b.layers[li], limit=fmax if vdr > fmax else fmin, unit="mm",
                                    basis=fabr.src("filled_via_max_mm"), kind="fill_range:" + p["ref"])
                    else:
                        agg.add(("in_pad", p["ref"]), "error", vdr, f"{p['ref']}.{p['num']}: via in an SMD pad, and the via is "
                                f"{'tented or open as KiCad draws it' if cv == 'as drawn' else cv} ({cs}): solder drains into the hole. Order "
                                f"it filled and capped or move the via off the pad",
                                vx, vy, part=p["ref"], net=p["net"], layer=b.layers[li], unit="mm", basis=cs, kind="in_pad:" + p["ref"])
                    continue
                if dcu < vdr / 2:
                    continue
                cv, cs = cover_of(k, False)
                if cv == "filled":
                    continue
                if cv == "plugged" and pmax is not None and vdia > pmax + 1e-6:
                    agg.add(("plug_max", round(float(vdia), 3)), "error", -vdia, f"plugged via of {vdia:g} mm; a via filled with solder mask "
                            f"may be at most {pmax:g} mm ({fabr.src('plugged_via_max_mm')})", vx, vy, net=b.net_names[int(V['net'][k])],
                            layer=b.layers[li], limit=pmax, unit="mm", basis=fabr.src("plugged_via_max_mm"), kind="plug_max")
                tented = (b.snap["vias"][k].get("tented") or [None, None])[side]
                if no_tent and tented is not False:
                    tented = False
                    untented_by_service.add(k)
                dm = _pt_rings(vx, vy, q["mask"])
                if cv == "plugged" and plug is not None and dm - vdia / 2 < plug - TOL:
                    agg.add(("plug", p["ref"]), "warning", dm - vdia / 2, f"{p['ref']}.{p['num']}: plugged via {max(dm - vdia / 2, 0):.2f} mm "
                            f"from the pad's mask opening, below {plug:g} mm ({fabr.src('plugged_to_opening_mm')})", vx, vy, part=p["ref"],
                            net=p["net"], layer=b.layers[li], limit=plug, unit="mm", basis=fabr.src("plugged_to_opening_mm"),
                            kind="plug:" + p["ref"])
                elif tented is False and web is not None:
                    exp = b.snap["vias"][k].get("mask_exp") or 0.0
                    w = dm - vdia / 2 - exp
                    if w < web - TOL:
                        agg.add(("open_via", p["ref"]), "warning", w, f"{p['ref']}.{p['num']}: "
                                + (f"via the {fabr.service_name} does not tent ({fabr.src('tenting')}), " if k in untented_by_service else "untented via ")
                                + f"with "
                                f"{'no' if w <= TOL else f'a {w:.3f} mm'} solder-mask web to the pad opening (minimum {web:g} mm, "
                                f"{fabr.src('mask_web_mm')}): solder can run from the pad into the via", vx, vy, part=p["ref"], net=p["net"],
                                layer=b.layers[li], limit=web, unit="mm", basis=fabr.src("mask_web_mm"), kind="open_via:" + p["ref"])
    n_in = len(in_pad_vias)
    assumption = None
    if assumed_in_pad:
        assumption = (f"the {len(assumed_in_pad)} vias in SMD pads {dflt} ({dsrc}), as the design does not mark them; name them "
                      f"in the order (or mark them filled in KiCad, or set [dfm] via_cover); the other vias are judged as KiCad tents them")
    stated = sum(1 for v in b.snap["vias"] if (v.get("protect") or {}).get("filled") or any((v.get("protect") or {}).get("plugged") or []))
    return dict(result("via_pad", "MF14", "Vias in and beside SMD pads", {"via_cover": cover, "via_cover_source": csrc,
                       "per_via": "the design's filling and plugging per via, else " + ("the board config" if cfg_cover else
                                  f"{dflt} for vias in pads (assumed) and KiCad's tenting for the others")},
                       {"vias": {"in_pads": n_in, "cover": cover, "stated_in_design": stated, "assumed_in_pads": len(assumed_in_pad),
                                 "untented_by_service": len(untented_by_service) if no_tent else None}},
                       agg.findings("vias")), checked=n_pads if len(V["x"]) else 0, assumption=assumption)


# ------------------------------------------------------------------------------------------------
# MF15 / MF16 / MF17 / MF18

def _area_perimeter(rings):
    a = max(abs(geom.ring_area(r)) for r in rings)
    r = max(rings, key=lambda r: abs(geom.ring_area(r)))
    q = np.asarray(r + r[:1], dtype=float)
    return a, float(np.hypot(np.diff(q[:, 0]), np.diff(q[:, 1])).sum())


def _few(refs, n=3):
    """At most n references, then how many more (a message names a few parts, dfm.json lists them all)."""
    refs = list(refs)
    return ", ".join(refs[:n]) + (f" and {len(refs) - n} more" if len(refs) > n else "")


def rule_paste(ctx, fabr):
    b, cfg = ctx.b, ctx.cfg
    ar_min, as_min = fabr.judge("stencil_area_ratio_min", "paste"), fabr.judge("stencil_aspect_ratio_min", "paste")
    ap_min = fabr.judge("stencil_aperture_min_mm", "paste")
    ts = sorted(fabr.get("stencil_thickness_mm") or [])
    agg = Agg("paste")
    assumption, pred, opts = None, None, []
    if cfg["dfm"]["stencil_mm"]:
        t, tsrc = cfg["dfm"]["stencil_mm"], "board config"
    else:
        guide = fabr.get("stencil_guide")
        pred = packages.stencil_prediction(ctx.b, guide) if guide else {"thickness_mm": None, "uncovered": [], "part": None}
        has_paste = any(p["kind"] in ("smd", "conn", "other") and p.get("paste") for p in ctx.b.pads)
        if pred["thickness_mm"] is None and not has_paste:
            return dict(result("paste", "MF15", "Stencil apertures", {"stencil_mm": None}, {}, []), checked=0)
        if pred["thickness_mm"] is None:
            why = (f"{fabr.name}'s stencil guide does not cover {', '.join(pred['uncovered'][:6])}" if pred["uncovered"] else
                   f"the profile has no stencil guidance for {fabr.name}")
            agg.add(("stencil_unknown",), "warning", 0.0, f"the stencil thickness is not known: {why}. Set [dfm] stencil_mm in the board "
                    f"config to the thickness that will be ordered", basis="board config needed", kind="stencil_unknown")
            return dict(result("paste", "MF15", "Stencil apertures", {"stencil_mm": None, "stencil_source": why}, {"prediction": pred},
                               agg.findings("pads")), checked=0, unchecked=f"the stencil thickness is not known ({why}): set [dfm] stencil_mm")
        t = pred["thickness_mm"]
        tsrc = (f"predicted: {fabr.name}'s guide gives {t:g} mm for {pred['row']}, the board's finest ({pred['part']}); "
                f"the fabricator chooses unless the order states it")
        assumption = f"stencil {t:g} mm, as {fabr.name}'s guide gives for {pred['part']} ({pred['row']}); state it in the order or set [dfm] stencil_mm"
        # the fabricator may choose any thickness of the guide's recommended range for that part: the
        # apertures are judged at every standard thickness within it
        lo_, hi_ = pred.get("range_mm") or (t, t)
        opts = sorted({round(x, 3) for x in list(ts) + [0.13] if lo_ - 1e-9 <= x <= hi_ + 1e-9} | {t})
        if len(opts) > 1:
            tsrc += (f"; judged also at {', '.join(f'{x:g}' for x in opts if x != t)} mm, within the guide's {lo_:g} to {hi_:g} mm"
                     + (f" (the ranges of {_few(pred['range_from'])}, which share the commonly used thickness)" if len(pred.get("range_from") or []) > 1 else ""))
            assumption = (f"stencil {t:g} mm, as {fabr.name}'s guide gives for {pred['part']} ({pred['row']}); its recommended range is "
                          f"{lo_:g} to {hi_:g} mm, and the apertures were judged at {', '.join(f'{x:g}' for x in opts)} mm; state the "
                          f"thickness in the order or set [dfm] stencil_mm")
    thick = max(opts) if (assumption and opts) else t
    n, worst_ar, need = 0, None, None
    with_paste = set()
    for p in b.pads:
        if p["kind"] not in ("smd", "conn", "other") or not p.get("paste"):
            continue
        fp = b.fps.get(p["ref"], {})
        if fp.get("dnp"):
            continue
        # the aperture is the paste polygon KiCad plots (margins applied, custom shapes as drawn);
        # its width for the aspect ratio is the largest disc that fits in it
        pl = next(iter(p["paste"]))
        ap = (p.get("paste_poly") or {}).get(pl)
        dm = padgeom.measure(ap, p["x"], p["y"], p.get("rot", 0.0), symmetric=p.get("shape") in ("rect", "roundrect", "oval", "circle")
                             and p.get("core") is not None and p["core"].get("pts") is not None) if ap else None
        if dm is None or dm["area"] <= 0:
            continue
        w, h = dm["w"], dm["h"]
        with_paste.add(p["ref"])
        n += 1
        A, P = dm["area"], dm["perim"]
        small = dm["inscribed_d"]
        lay = b.layers[0] if pl == "F.Paste" else b.layers[-1]
        pname = f"{p['ref']}.{p['num']}" if str(p["num"]).strip() else f"{p['ref']} (aperture without a pin number)"
        ar, asp = A / (P * t), small / t
        worst_ar = ar if worst_ar is None else min(worst_ar, ar)
        if ar_min and as_min:                                  # thickest stencil at which this aperture still prints
            tmax = min(A / (P * ar_min), small / as_min)
            need = tmax if need is None else min(need, tmax)
        if ap_min is not None and small <= ap_min + 1e-6:
            agg.add(("aperture", p["ref"]), "error", small, f"{pname}: paste aperture {small:.3f} mm wide; the stencil's "
                    f"minimum aperture is above {ap_min:g} mm ({fabr.src('stencil_aperture_min_mm')})", p["x"], p["y"], part=p["ref"],
                    net=p["net"], layer=lay, limit=ap_min, unit="mm", basis=fabr.src("stencil_aperture_min_mm"), kind="aperture:" + p["ref"])
        elif (ar_min and ar < ar_min - 1e-3) or (as_min and asp < as_min - 1e-3):
            agg.add(("ratio", p["ref"]), "warning", ar, f"{pname}: paste aperture {w:.2f} x {h:.2f} mm has an area ratio of "
                    f"{ar:.2f} and an aspect ratio of {asp:.1f} with a {t:g} mm stencil ({tsrc}); IPC-7525 asks for at least {ar_min:g} and "
                    f"{as_min:g}: the paste may not release", p["x"], p["y"], part=p["ref"], net=p["net"], layer=lay,
                    limit=ar_min, unit="", basis="industry standard (IPC-7525)", kind="ratio:" + p["ref"])
        elif thick > t + 1e-9 and ((ar_min and A / (P * thick) < ar_min - 1e-3) or (as_min and small / thick < as_min - 1e-3)):
            ok_to = min(A / (P * ar_min) if ar_min else 9, small / as_min if as_min else 9)
            agg.add(("ratio_range", p["ref"]), "warning", A / (P * thick), f"{pname}: paste aperture {w:.2f} x {h:.2f} mm prints with the "
                    f"predicted {t:g} mm stencil (area ratio {ar:.2f}) but not with a {thick:g} mm one (area ratio {A / (P * thick):.2f}, "
                    f"aspect {small / thick:.1f}; IPC-7525: {ar_min:g} and {as_min:g}), which {fabr.name}'s guide also recommends for "
                    f"{_few(pred.get('range_from') or [pred['part']])}: order a stencil of {ok_to:.3f} mm or thinner", p["x"], p["y"], part=p["ref"], net=p["net"], layer=lay,
                    limit=ar_min, unit="", basis="industry standard (IPC-7525)", kind="ratio_range:" + p["ref"])
    for ref, fp in b.fps.items():                              # a placed SMD part with pads but no paste at all
        pads = [p for p in b.pads_by_ref.get(ref, []) if p["kind"] == "smd"]
        if len(pads) >= 2 and ref not in with_paste and not fp.get("dnp") and fp.get("placed", True):
            agg.add(("no_paste", ref), "warning", 0.0, f"{ref}: {len(pads)} SMD pads and no paste aperture: the part cannot be reflowed",
                    fp["x"], fp["y"], part=ref, layer=pads[0]["layers"][0] if pads[0]["layers"] else "", basis="geometry", kind="no_paste:" + ref)
    fit = [x for x in ts if need is None or x <= need + 1e-9]
    metrics = {"stencil": {"apertures": n, "judged_at_mm": opts or [t], "min_area_ratio": None if worst_ar is None else round(worst_ar, 2),
                           "thickest_stencil_that_prints_all_mm": None if need is None else round(need, 3),
                           "standard_thicknesses_that_fit_mm": fit}}
    if pred:
        metrics["prediction"] = pred
    return dict(result("paste", "MF15", "Stencil apertures", {"stencil_mm": t, "stencil_source": tsrc, "area_ratio_min": ar_min,
                       "aspect_ratio_min": as_min, "aperture_min_mm": ap_min}, metrics, agg.findings("pads")), checked=n,
                assumption=assumption)


def rule_footprint(ctx, fabr=None):
    """A two-pad chip land pattern whose pads are further apart than the chip's body: the part cannot
    reach both pads. The body length is the EIA nominal (the chip table holds no sourced tolerance, so
    the nominal length is the limit and the finding says so). Nothing else about the land pattern is
    judged; the toe and the ratio of the pad areas are listed in the chip ranking."""
    b = ctx.b
    agg = Agg("footprint")
    n, metrics = 0, {}
    lpt = fabr.judge("land_pattern", "footprint") if fabr is not None else None
    for ref, fp in b.fps.items():
        pads = b.pads_by_ref.get(ref, [])
        chip = packages.chip_of(fp)
        if chip is None or len(pads) != 2 or fp.get("dnp") or any(p["kind"] != "smd" or not p["poly"] for p in pads):
            continue
        n += 1
        lp = packages.land_pattern(chip, pads)
        metrics[ref] = lp
        layer = pads[0]["layers"][0] if pads[0]["layers"] else ""
        row = (lpt or {}).get("rows", {}).get(chip["code"])
        if row:
            L_, W_, D_, A_ = row
            lp["assembler"] = {"L_mm": L_, "W_mm": W_, "D_mm": D_, "A_mm": A_, "span_mm": lp["span_mm"], "gap_mm": lp["gap_mm"],
                               "pad_len_mm": round((lp["span_mm"] - lp["gap_mm"]) / 2, 3)}
            if lp["gap_mm"] < D_ - 0.02:
                agg.add(("land_gap", ref), "info", lp["gap_mm"], f"{ref}: {chip['code']} pads {lp['gap_mm']:.2f} mm apart; the land pattern "
                        f"{fabr.name} follows has {D_:g} mm ({fabr.src('land_pattern')}): closer pads bridge more easily (listed, not judged)",
                        fp["x"], fp["y"], part=ref, layer=layer, limit=D_, unit="mm", basis=fabr.src("land_pattern"), kind="land_gap:" + ref)
        lmax = chip.get("L_max") or chip["L"]
        if lp["gap_mm"] >= lmax - 1e-6:
            agg.add(("gap", ref), "error", chip["L"] - lp["gap_mm"], f"{ref}: the pads are {lp['gap_mm']:.2f} mm apart and the footprint is "
                    f"named for a {chip['code']} body {lmax:g} mm long ({lp['body']}): its terminations cannot reach both pads", fp["x"], fp["y"],
                    part=ref, layer=layer, limit=round(lmax, 3), unit="mm",
                    basis="EIA body length" + (" with tolerance" if chip.get("L_max") else " (nominal; no sourced tolerance)"), kind="gap:" + ref)
    return dict(result("footprint", "MF16", "Two-pad land patterns against the chip they are named for", {}, metrics, agg.findings()), checked=n)


def rule_part_spacing(ctx, fabr):
    b = ctx.b
    tab = fabr.judge("part_spacing", "part_spacing")
    agg = Agg("part_spacing")
    extra = spacing_extras(ctx, fabr, agg)
    if not tab:
        fs = agg.findings("parts closer than recommended")
        return dict(result("part_spacing", "MF17", "Spacing between parts", {"measured": "courtyards, chips by orientation, connectors, pads to holes"},
                           extra, fs), checked=sum(v for v in extra.values() if isinstance(v, int)))
    cls_i = {c: k for k, c in enumerate(tab["classes"])}
    reach = max(max(r) for r in tab["matrix"]) + 0.05
    parts, unknown = [], []
    no_body = 0
    for ref, fp in b.fps.items():
        pads = [p for p in b.pads_by_ref.get(ref, []) if p["poly"] and p["kind"] == "smd"]
        if not pads or fp.get("dnp") or not fp.get("placed", True):
            continue
        c, how = packages.part_class_how(fp, b.pads_by_ref.get(ref, []))
        if c not in cls_i:
            unknown.append({"ref": ref, "footprint": fp.get("fpid"), "why": how if c is None else f"class {c} is not in the table"})
            continue
        # the part's outline as the assembler measures it: its pads and its body (fabrication-layer outline)
        rings = [_rings(p["poly"]) for p in pads]
        if fp.get("body"):
            rings.append([fp["body"]])
        else:
            no_body += 1
        bbs = np.array([_bbox(r) for r in rings])
        parts.append({"ref": ref, "cls": c, "side": _side(b, ref), "rings": rings, "bbs": bbs,
                      "bb": (bbs[:, 0].min(), bbs[:, 1].min(), bbs[:, 2].max(), bbs[:, 3].max()), "x": fp["x"], "y": fp["y"]})
    parts.sort(key=lambda q: q["bb"][0])
    judged = 0
    for a_, A in enumerate(parts):
        for B in parts[a_ + 1:]:
            if B["bb"][0] > A["bb"][2] + reach:
                break
            if A["side"] != B["side"] or B["bb"][1] > A["bb"][3] + reach or B["bb"][3] < A["bb"][1] - reach:
                continue
            limit = tab["matrix"][cls_i[A["cls"]]][cls_i[B["cls"]]]
            d = 1e9
            for i, ra in enumerate(A["rings"]):
                near = np.flatnonzero((B["bbs"][:, 0] <= A["bbs"][i, 2] + limit) & (B["bbs"][:, 2] >= A["bbs"][i, 0] - limit) &
                                      (B["bbs"][:, 1] <= A["bbs"][i, 3] + limit) & (B["bbs"][:, 3] >= A["bbs"][i, 1] - limit))
                for j in near:
                    d = min(d, geom.rings_distance(ra, B["rings"][j]))
            judged += 1
            if d < limit - TOL:
                big, small = (A, B) if cls_i[A["cls"]] >= cls_i[B["cls"]] else (B, A)
                chips = cls_i[big["cls"]] < 5                      # two chips: one finding per pair; else one per larger part
                # the assembler's table is a recommendation, not a limit: listed (info), not judged
                agg.add((big["ref"], small["ref"]) if chips else (big["ref"],), "info", d - limit,
                        f"{A['ref']} ({A['cls']}) and {B['ref']} ({B['cls']}): {d:.2f} mm apart outline to outline (pads and body), "
                        f"below the {limit:g} mm the assembler recommends between these packages ({fabr.src('part_spacing')}; a "
                        f"recommendation, not a limit: listed, not judged)", (A["x"] + B["x"]) / 2,
                        (A["y"] + B["y"]) / 2, part=A["ref"], layer=b.layers[0 if A["side"] == "F" else -1], limit=limit, unit="mm",
                        basis=fabr.src("part_spacing") + ", recommended", kind=f"{big['ref']}/{small['ref']}" if chips else big["ref"])
    fs = agg.findings("parts closer than recommended")
    if unknown:
        fs.append(finding("part_spacing", "info", f"{len(unknown)} parts have no package class of the table and were not judged: "
                          + "; ".join(f"{u['ref']} ({u['why']})" for u in unknown[:12]) + (" ..." if len(unknown) > 12 else "")
                          + ". Name the class in the footprint or its library to have them judged", kind="not_classified"))
    return dict(result("part_spacing", "MF17", "Spacing between parts against the assembler's table",
                       {"measured": "outline to outline (pads and fabrication-layer body), as the assembler's diagram shows"},
                       dict({"parts": {"classified": len(parts), "not_classified": len(unknown), "without_body_outline": no_body,
                                       "pairs_judged": judged}, "not_classified": unknown}, **extra), fs),
                checked=judged, note=f"{len(unknown)} parts not classified (listed)" if unknown else "")


def rule_assembly(ctx, fabr):
    b = ctx.b
    agg = Agg("assembly")
    placed = {ref: fp for ref, fp in b.fps.items() if not fp.get("dnp") and fp.get("placed", True) and
              any(p["kind"] == "smd" for p in b.pads_by_ref.get(ref, []))}
    sides = {s: [r for r in placed if _side(b, r) == s] for s in ("F", "B")}
    svc = getattr(fabr, "service_name", None) or fabr.limits.get("min_package", {}).get("note", "")
    if fabr.judge("double_sided", "assembly") is False and sides["F"] and sides["B"]:
        agg.add(("sides",), "error", 0.0, f"SMD parts on both sides ({len(sides['F'])} front, {len(sides['B'])} back); the {svc} places "
                f"one side only ({fabr.src('double_sided')})", basis=fabr.src("double_sided"), kind="sides")
    minpkg = fabr.judge("min_package", "assembly")
    pitch, bpitch = (fabr.judge(k, "assembly") for k in ("pin_pitch_mm", "bga_pitch_mm"))
    tight = None
    for ref, fp in placed.items():
        chip = packages.chip_of(fp)
        if chip and minpkg and packages.size_rank(chip["code"]) < packages.size_rank(minpkg):
            agg.add(("package", chip["code"]), "error", packages.size_rank(chip["code"]), f"{ref}: {chip['code']} is smaller than the smallest "
                    f"package of the {svc}, {minpkg} ({fabr.src('min_package')})", fp["x"], fp["y"], part=ref, basis=fabr.src("min_package"),
                    kind="package:" + chip["code"])
        pins = {}
        for p in b.pads_by_ref.get(ref, []):                   # one position per pin: a pin drawn as several pads is one pin
            if p["kind"] == "smd" and p["poly"] and str(p["num"]).strip():
                pins.setdefault(str(p["num"]), (p["x"], p["y"]))
        if len(pins) < 6:
            continue
        xy = np.array(list(pins.values()))
        d = cKDTree(xy).query(xy, k=2)[0][:, 1]
        d = float(d[d > 1e-6].min()) if (d > 1e-6).any() else None
        if d is None:
            continue
        tight = d if tight is None else min(tight, d)
        bga = packages.part_class(fp) == "BGA"
        limit, key = (bpitch, "bga_pitch_mm") if bga else (pitch, "pin_pitch_mm")
        if limit is not None and d < limit - 1e-3:
            agg.add(("pitch", ref), "error", d, f"{ref}: {'ball' if bga else 'pin'} pitch {d:.2f} mm, below the {limit:g} mm of the {svc} "
                    f"({fabr.src(key)})", fp["x"], fp["y"], part=ref, limit=limit, unit="mm", basis=fabr.src(key), kind="pitch:" + ref)
    fid = {s: [r for r, fp in b.fps.items() if _side(b, r) == s and ("FIDUCIAL" in (fp.get("fpid") or "").upper()
                                                                   or r.upper().startswith(("FID", "FD")))] for s in ("F", "B")}
    no_fid = []
    if fabr.judge("fiducials_required", "assembly"):
        rails = bool(fabr.get("rails_required"))
        for s in ("F", "B"):
            if sides[s] and not fid[s]:
                no_fid.append("front" if s == "F" else "back")
                # with edge rails (which the service requires anyway) the fiducials can be on the rails: an
                # item of the order checklist, not a warning on the board
                agg.add(("fiducials", s), "info" if rails else "warning", 0.0,
                        f"{len(sides[s])} SMD parts on the {'front' if s == 'F' else 'back'} and no fiducial there; the {svc} lists "
                        f"fiducials as necessary ({fabr.src('fiducials_required')})"
                        + ("; the edge rails it requires can carry them (order checklist)" if rails else ""),
                        layer=b.layers[0 if s == "F" else -1], basis=fabr.src("fiducials_required"), kind="fiducials:" + s)
    # ---- fiducials: size, mask opening, distance to the board edge (the opening's edge: the keep-out), count
    jd = lambda k: fabr.judge(k, "assembly")
    sev_of = lambda k, hard="error": "info" if fabr.limits.get(k, {}).get("recommended") else hard
    fd_d, fd_m, fd_e, fd_n, lp = (jd(k) for k in ("fiducial_diameter_mm", "fiducial_mask_ratio", "fiducial_to_edge_mm", "fiducial_count_min",
                                                  "local_fiducials_pitch_mm"))
    rails = bool(ctx.cfg["dfm"].get("edge_rails")) or bool(fabr.get("rails_required"))
    outline = b.outline_rings()
    fids = []
    for s_ in ("F", "B"):
        for r in fid[s_]:
            pads = [p for p in b.pads_by_ref.get(r, []) if p["poly"]]
            if not pads:
                continue
            p = pads[0]
            dcu = max(p["sx"], p["sy"])
            mk = (p.get("mask") or {}).get("F.Mask" if s_ == "F" else "B.Mask")
            mring = _rings(mk["polys"]) if mk and mk["polys"] else None
            dm = None
            if mring:
                bb_ = _bbox(mring)
                dm = max(bb_[2] - bb_[0], bb_[3] - bb_[1])
            de = _boundary_distance(mring or _rings(p["poly"]), outline) if outline else None
            fids.append({"ref": r, "side": s_, "copper_mm": round(dcu, 3), "opening_mm": None if dm is None else round(dm, 3),
                         "to_edge_mm": None if de is None else round(de, 3), "x": p["x"], "y": p["y"]})
            if fd_d is not None:
                lo_, hi_ = (fd_d if isinstance(fd_d, list) else [fd_d, fd_d])
                if not (lo_ - 0.05 <= dcu <= hi_ + 0.05):
                    agg.add(("fid_size", r), sev_of("fiducial_diameter_mm", "warning"), dcu, f"{r}: fiducial {dcu:g} mm across; "
                            f"{fabr.name} gives {lo_:g}" + (f" to {hi_:g}" if hi_ != lo_ else "") + f" mm ({fabr.src('fiducial_diameter_mm')})",
                            p["x"], p["y"], part=r, limit=lo_, unit="mm", basis=fabr.src("fiducial_diameter_mm"), kind="fid_size:" + r)
            if fd_m is not None:
                if dm is None or dm < fd_m * dcu - 0.02:
                    agg.add(("fid_mask", r), sev_of("fiducial_mask_ratio", "warning"), dm or 0.0, f"{r}: fiducial mask opening "
                            + ("missing" if dm is None else f"{dm:g} mm") + f" for {dcu:g} mm of copper; {fabr.name} gives {fd_m:g} x the copper "
                            f"({fabr.src('fiducial_mask_ratio')})", p["x"], p["y"], part=r, limit=round(fd_m * dcu, 3), unit="mm",
                            basis=fabr.src("fiducial_mask_ratio"), kind="fid_mask:" + r)
            if fd_e is not None and de is not None and de < fd_e - 1e-3:
                sev = sev_of("fiducial_to_edge_mm")
                agg.add(("fid_edge", r), "info" if (rails and sev == "error") else sev, de, f"{r}: fiducial (with its mask opening) {de:.2f} mm "
                        f"from the board edge, below {fd_e:g} mm ({fabr.src('fiducial_to_edge_mm')})"
                        + ("; the edge rails of the order carry fiducials (order checklist)" if rails and sev == "error" else ""),
                        p["x"], p["y"], part=r, limit=fd_e, unit="mm", basis=fabr.src("fiducial_to_edge_mm"), kind="fid_edge:" + r)
    if fd_n is not None:
        for s_ in ("F", "B"):
            if sides[s_] and 0 < len(fid[s_]) < fd_n:
                agg.add(("fid_count", s_), sev_of("fiducial_count_min", "warning"), len(fid[s_]), f"{len(fid[s_])} fiducials on the "
                        f"{'front' if s_ == 'F' else 'back'}; {fabr.name} gives {fd_n:g} ({fabr.src('fiducial_count_min')})"
                        + ("; the edge rails can carry them" if rails else ""), layer=b.layers[0 if s_ == "F" else -1], limit=fd_n,
                        basis=fabr.src("fiducial_count_min"), kind="fid_count:" + s_)
    if lp is not None:
        for ref, fp in placed.items():
            if packages.part_class(fp) not in ("QFP", "QFN", "BGA"):
                continue
            pp = packages.pin_pitch(b.pads_by_ref.get(ref, []))
            if pp is None or pp > lp + 1e-3:
                continue
            bb_ = fp.get("bbox") or [fp["x"], fp["y"], fp["x"], fp["y"]]
            near = [f_ for f_ in fids if f_["side"] == _side(b, ref) and bb_[0] - 5 <= f_["x"] <= bb_[2] + 5 and bb_[1] - 5 <= f_["y"] <= bb_[3] + 5]
            if len(near) < 2:
                agg.add(("local_fid", ref), sev_of("local_fiducials_pitch_mm", "warning"), len(near), f"{ref}: {pp:.2f} mm pitch "
                        f"{packages.part_class(fp)} with {len(near)} local fiducials within 5 mm of it; {fabr.name} gives two, diagonally "
                        f"({fabr.src('local_fiducials_pitch_mm')})", fp["x"], fp["y"], part=ref, limit=2, basis=fabr.src("local_fiducials_pitch_mm"),
                        kind="local_fid:" + ref)
    if jd("one_side_leadless"):
        lead = {s_: [(r, b.fps[r]) for r in sides[s_] if packages.part_class(b.fps[r]) in ("BGA", "QFN")] for s_ in ("F", "B")}
        for ra, fa in lead["F"]:
            ba = fa.get("bbox")
            for rb, fb in lead["B"]:
                bb2 = fb.get("bbox")
                if ba and bb2 and ba[0] < bb2[2] and bb2[0] < ba[2] and ba[1] < bb2[3] and bb2[1] < ba[3]:
                    agg.add(("leadless", ra, rb), sev_of("one_side_leadless", "warning"), 0.0, f"{ra} (front) and {rb} (back): leadless "
                            f"packages one above the other; {fabr.name} advises against it: X-ray inspection and rework ({fabr.src('one_side_leadless')})",
                            fa["x"], fa["y"], part=ra, basis=fabr.src("one_side_leadless"), kind=f"leadless:{ra}/{rb}")
    metrics = {"board": {"smd_parts_front": len(sides["F"]), "smd_parts_back": len(sides["B"]), "fiducials_front": len(fid["F"]),
                         "fiducials_back": len(fid["B"]), "tightest_pitch_mm": None if tight is None else round(tight, 3),
                         "rails_required": fabr.get("rails_required"), "no_fiducials_on": no_fid}, "fiducials": fids}
    return dict(result("assembly", "MF18", "What the assembly service accepts", {"service": svc}, metrics, agg.findings("parts")),
                checked=len(placed))


# ------------------------------------------------------------------------------------------------
# MF22 / MF23 / MF24 / MF25: the service, the silkscreen, parts at the board edge, thermal reliefs

def _boundary_distance(a_rings, b_rings):
    """Distance between the boundaries of two sets of rings (a part inside the board outline is not 0)."""
    A = [np.asarray(r, dtype=float) for r in a_rings if len(r) >= 2]
    B = [np.asarray(r, dtype=float) for r in b_rings if len(r) >= 2]
    if not A or not B:
        return float("inf")
    sa, sb = geom.ring_segments(A), geom.ring_segments(B)
    pa, pb = np.vstack(A), np.vstack(B)
    d1 = min(float(geom.point_seg_dist(x, y, sb[:, 0], sb[:, 1], sb[:, 2], sb[:, 3]).min()) for x, y in pa)
    d2 = min(float(geom.point_seg_dist(x, y, sa[:, 0], sa[:, 1], sa[:, 2], sa[:, 3]).min()) for x, y in pb)
    return min(d1, d2)


def _board_area_mm2(rings):
    if not rings:
        return 0.0
    outer = max(rings, key=lambda r: abs(geom.ring_area(r)))
    return 2 * abs(geom.ring_area(outer)) - sum(abs(geom.ring_area(r)) for r in rings)


NOT_ASSEMBLED = ("FIDUCIAL", "MOUNTINGHOLE", "MOUNTING_HOLE", "TESTPOINT", "TEST_POINT", "LOGO", "NETTIE", "NET_TIE")


def _assembled(b):
    """Footprints that are parts the assembler places: placed, fitted, not a fiducial, hole, test point or logo."""
    out = {}
    for ref, fp in b.fps.items():
        name = (fp.get("fpid") or "").upper()
        if fp.get("dnp") or not fp.get("placed", True) or fp.get("board_only") or any(k in name for k in NOT_ASSEMBLED):
            continue
        if re.match(r"(FID|FD|MH|TP|H)\d", ref or "") or not b.pads_by_ref.get(ref):
            continue
        out[ref] = fp
    return out


def _is_connector(fp):
    lib = (fp.get("fpid") or "").upper()
    return lib.startswith("CONNECTOR") or bool(re.match(r"(J|P|CN|X)\d", fp.get("ref") or "")) and not packages.chip_of(fp)


def _part_rings(b, ref, fp, body=True):
    rings = [r for p in b.pads_by_ref.get(ref, []) if p["poly"] for r in _rings(p["poly"])]
    if body and fp.get("body"):
        rings.append(fp["body"])
    return rings


def rule_service(ctx, fabr):
    """MF22: the board against what the chosen service builds: layer count, size and area, blind and buried
    vias, IPC class, through-hole parts, BGA geometry. A board outside it needs another service."""
    b = ctx.b
    lim = lambda k: fabr.judge(k, "service")
    agg = Agg("service")
    svc = fabr.service_name or "the fabricator"
    n = len(b.layers)
    metrics = {"service": fabr.service, "service_name": svc, "ipc_class": fabr.ipc_class, "layers": n}
    checked = 0
    mx = lim("max_layers")
    if mx is not None:
        checked += 1
        if n > mx:
            agg.add(("layers",), "error", -n, f"{n} copper layers; the {svc} builds up to {mx} ({fabr.src('max_layers')})", limit=mx, unit="layers",
                    basis=fabr.src("max_layers"), kind="layers")
    lc = lim("layer_counts")
    if lc:
        checked += 1
        if n not in lc:
            agg.add(("layer_counts",), "error", -n, f"{n} copper layers; the {svc} builds {', '.join(map(str, lc))} layers ({fabr.src('layer_counts')})",
                    unit="layers", basis=fabr.src("layer_counts"), kind="layer_counts")
    outline = b.outline_rings()
    if outline:
        pts = np.vstack([np.asarray(r, float) for r in outline])
        w, h = float(np.ptp(pts[:, 0])), float(np.ptp(pts[:, 1]))
        area = _board_area_mm2(outline)
        metrics.update(size_mm=[round(w, 2), round(h, 2)], area_mm2=round(area, 1))
        ms = lim("max_size_mm")
        if ms:
            checked += 1
            if max(w, h) > max(ms) + 1e-3 or min(w, h) > min(ms) + 1e-3:
                agg.add(("size",), "error", -max(w, h), f"board {w:.1f} x {h:.1f} mm does not fit the {svc}'s {ms[0]:g} x {ms[1]:g} mm "
                        f"({fabr.src('max_size_mm')})", limit=max(ms), unit="mm", basis=fabr.src("max_size_mm"), kind="size")
        mn = lim("min_size_mm")
        if mn is not None:
            checked += 1
            if min(w, h) < mn - 1e-3:
                agg.add(("min_size",), "error", min(w, h), f"board {w:.1f} x {h:.1f} mm, below the {svc}'s {mn:g} mm minimum "
                        f"({fabr.src('min_size_mm')}): order it in a panel", limit=mn, unit="mm", basis=fabr.src("min_size_mm"), kind="min_size")
        ma = lim("max_area_mm2")
        if ma is not None:
            checked += 1
            if area > ma + 1e-3:
                agg.add(("area",), "error", -area, f"board area {area / 645.16:.1f} sq in, above the {svc}'s {ma / 645.16:.0f} sq in "
                        f"({fabr.src('max_area_mm2')})", limit=ma, unit="mm2", basis=fabr.src("max_area_mm2"), kind="area")
    V = b.vias
    bb = lim("blind_buried")
    if bb is False:
        checked += 1
        nb = int(np.sum((V["top"] != 0) | (V["bot"] != n - 1))) if len(V["x"]) else 0
        metrics["blind_buried_vias"] = nb
        if nb:
            k = int(np.flatnonzero((V["top"] != 0) | (V["bot"] != n - 1))[0])
            agg.add(("blind",), "error", -nb, f"{nb} blind, buried or micro vias; the {svc} makes through vias only ({fabr.src('blind_buried')})",
                    V["x"][k], V["y"][k], n=nb, basis=fabr.src("blind_buried"), kind="blind_buried")
    cls = lim("ipc_classes")
    if cls:
        checked += 1
        if fabr.ipc_class not in cls:
            agg.add(("class",), "error", -fabr.ipc_class, f"the board is to be built to IPC class {fabr.ipc_class} ([dfm] ipc_class); the {svc} "
                    f"builds class {', '.join(map(str, cls))} ({fabr.src('ipc_classes')})", basis=fabr.src("ipc_classes"), kind="ipc_class")
    parts = _assembled(b)
    mt = lim("max_tht_parts")
    tht = [r for r in parts if any(p["kind"] == "pth" for p in b.pads_by_ref.get(r, []))]
    metrics["tht_parts"] = len(tht)
    if mt is not None:
        checked += 1
        if len(tht) > mt:
            agg.add(("tht",), "error", -len(tht), f"{len(tht)} through-hole parts ({_few(tht, 6)}); the {svc} assembles at most {mt} "
                    f"({fabr.src('max_tht_parts')})", limit=mt, unit="parts", basis=fabr.src("max_tht_parts"), kind="tht_parts")
    if lim("bga_one_pitch"):
        for ref, fp in parts.items():
            if packages.part_class(fp) != "BGA":
                continue
            pads = [p for p in b.pads_by_ref.get(ref, []) if p["kind"] == "smd" and p["poly"]]
            if len(pads) < 9:
                continue
            checked += 1
            sizes = sorted({round(min(p["sx"], p["sy"]), 3) for p in pads})
            xy = np.array([(p["x"], p["y"]) for p in pads])
            nn = cKDTree(xy).query(xy, k=2)[0][:, 1]
            pitches = sorted({round(float(v), 2) for v in nn})
            if len(sizes) > 1 or len(pitches) > 1:
                agg.add(("bga", ref), "error", 0.0, f"{ref}: BGA with {len(sizes)} pad sizes ({', '.join(f'{s_:g}' for s_ in sizes[:4])} mm) and "
                        f"{len(pitches)} pitches ({', '.join(f'{p_:g}' for p_ in pitches[:4])} mm); the {svc} takes one of each "
                        f"({fabr.src('bga_one_pitch')})", fp["x"], fp["y"], part=ref, basis=fabr.src("bga_one_pitch"), kind="bga_geometry:" + ref)
    return dict(result("service", "MF22", "What the fabricator's service builds", {"service": svc, "ipc_class": fabr.ipc_class},
                       metrics, agg.findings()), checked=checked)


def rule_silk(ctx, fabr):
    """MF23: the silkscreen: line width, text height, distance to pad openings, silk over holes. Silk does not
    change what the board does, so its findings warn; the fabricator clips silk at the openings anyway."""
    b = ctx.b
    lim = lambda k: fabr.judge(k, "silk")
    lw, th, tp = lim("silk_line_min_mm"), lim("silk_text_height_min_mm"), lim("silk_to_pad_mm")
    silk = b.snap.get("silk")
    if silk is None:
        return dict(result("silk", "MF23", "Silkscreen", {}, {}, []), checked=0,
                    unchecked="the board reading has no silkscreen (an older cached reading): run again after clearing the cache")
    if lw is None and th is None and tp is None:
        return dict(result("silk", "MF23", "Silkscreen", {}, {}, []), checked=0)
    agg = Agg("silk")
    who_of = {}                                   # (kind, layer) -> the parts (or "board") it concerns
    g = b.grid()
    res = g.res
    dist, inhole = {}, {}
    for side, mname in (("F", "F.Mask"), ("B", "B.Mask")):
        op = np.zeros(g.shape, bool)
        for p in b.pads:
            m = p.get("mask", {}).get(mname)
            if m and m["polys"]:
                geom.raster_rings(g, _rings(m["polys"]), op)
        dist[side] = ndimage.distance_transform_edt(~op) * res if op.any() else None
    hole = np.zeros(g.shape, bool)
    for v in b.snap["vias"]:
        geom.raster_capsule(g, hole, v["x"], v["y"], v["x"], v["y"], v["drill"] / 2)
    for p in b.pads:
        if p["kind"] in ("pth", "npth") and p.get("drill", 0) > 0:
            geom.raster_capsule(g, hole, p["x"], p["y"], p["x"], p["y"], min(p["drill"], p.get("drill_y") or p["drill"]) / 2)
    n_items = 0
    for it in silk:
        side = "B" if it["layer"].startswith("B.") else "F"
        who = it.get("ref") or "board"
        n_items += 1
        strokes = [s_ for s_ in it["segs"]] + [a[:5] for a in it["arcs"]]
        # filled shapes and text drawn as polygons (pcbnew's glyphs): their edges, for distances and holes
        edges = [[r_[k][0], r_[k][1], r_[(k + 1) % len(r_)][0], r_[(k + 1) % len(r_)][1], 0.0]
                 for pl in it["polys"] for r_ in pl if len(r_) >= 2 for k in range(len(r_))]
        if lw is not None:
            ws = [s_[4] for s_ in strokes if s_[4] > 0]
            if it.get("text") is not None and it.get("thickness"):
                ws = [it["thickness"]]
            if ws and min(ws) < lw - 1e-6:
                x0, y0 = (it.get("x"), it.get("y")) if it.get("x") is not None else ((strokes or edges)[0][0], (strokes or edges)[0][1])
                who_of.setdefault(("width", it["layer"]), set()).add(who) or agg.add(("width", it["layer"]), "warning", min(ws), f"{who}: silkscreen {'text' if it.get('text') is not None else 'line'} "
                        f"{min(ws):.3f} mm wide on {it['layer']}, below the {lw:g} mm the fabricator prints ({fabr.src('silk_line_min_mm')})",
                        x0, y0, part="" if who == "board" else who, layer=b.layers[0 if side == "F" else -1], silk_layer=it["layer"], limit=lw, unit="mm", basis=fabr.src("silk_line_min_mm"), kind="silk_width")
        if th is not None and it.get("text") is not None and it.get("text_h") and it["text_h"] < th - 1e-6:
            who_of.setdefault(("height", it["layer"]), set()).add(who) or agg.add(("height", it["layer"]), "warning", it["text_h"], f"{who}: silkscreen text \"{str(it['text'])[:20]}\" {it['text_h']:.2f} mm "
                    f"high on {it['layer']}, below {th:g} mm ({fabr.src('silk_text_height_min_mm')})", it.get("x"), it.get("y"),
                    part="" if who == "board" else who, layer=b.layers[0 if side == "F" else -1], silk_layer=it["layer"], limit=th, unit="mm", basis=fabr.src("silk_text_height_min_mm"), kind="silk_height")
        D = dist.get(side)
        worst, at, over_hole = None, None, None
        for s_ in strokes + edges:
            xs, ys, _ = geom.sample_segment(s_[0], s_[1], s_[2], s_[3], res / 2)
            hh = g.sample(hole, xs, ys)
            if hh.any() and over_hole is None:
                k = int(np.flatnonzero(hh)[0])
                over_hole = (float(xs[k]), float(ys[k]))
            if D is not None and tp is not None:
                d = g.sample(D, xs, ys, fill=1e9) - s_[4] / 2 - res / 2
                k = int(np.argmin(d))
                if worst is None or d[k] < worst:
                    worst, at = float(d[k]), (float(xs[k]), float(ys[k]))
        if worst is not None and worst < tp - res:
            who_of.setdefault(("to_pad", it["layer"]), set()).add(who) or agg.add(("to_pad", it["layer"]), "warning", worst, f"{who}: silkscreen {'on' if worst <= 0 else f'{worst:.3f} mm from'} a pad's mask "
                    f"opening on {it['layer']}, closer than {tp:g} mm ({fabr.src('silk_to_pad_mm')}; measured on a {res * 1000:g} um raster): the "
                    f"fabricator clips it", at[0], at[1], part="" if who == "board" else who, layer=b.layers[0 if side == "F" else -1], silk_layer=it["layer"], limit=tp, unit="mm", basis=fabr.src("silk_to_pad_mm"),
                    kind="silk_to_pad")
        if over_hole:
            who_of.setdefault(("hole", it["layer"]), set()).add(who) or agg.add(("hole", it["layer"]), "warning", 0.0, f"{who}: silkscreen over a drilled hole on {it['layer']}: it will not print there",
                    over_hole[0], over_hole[1], part="" if who == "board" else who, layer=b.layers[0 if side == "F" else -1], silk_layer=it["layer"], basis="geometry", kind="silk_hole")
    fs = agg.findings("silkscreen items")
    for f in fs:
        k = next((kk for kk in who_of if f"silk_{kk[0]}" == f.get("kind") or (kk[0] == "hole" and f.get("kind") == "silk_hole")), None)
        parts = sorted(x for x in who_of.get((k[0], f.get("silk_layer")), set()) if x != "board") if k else []
        if parts:
            f["msg"] += f"; parts: {_few(parts, 8)}"
            f["parts"] = parts
    return dict(result("silk", "MF23", "Silkscreen", {"line_min_mm": lw, "text_height_min_mm": th, "to_pad_mm": tp, "raster_mm": res},
                       {"items": n_items, "by_kind": {f"{k[0]} {k[1]}": len(v) for k, v in who_of.items()}}, fs), checked=n_items)


def rule_part_edge(ctx, fabr):
    """MF24: parts near the board edge, and fiducials. A published minimum (JLCPCB: body to edge) is a rule,
    met by edge rails when the order has them; a recommended table (Sierra, by part size) is listed."""
    b, cfg = ctx.b, ctx.cfg
    outline = b.outline_rings()
    pe = fabr.judge("part_to_edge_mm", "part_edge")
    tab = fabr.judge("part_to_edge", "part_edge")
    rails = bool(cfg["dfm"].get("edge_rails")) or bool(fabr.get("rails_required"))
    agg = Agg("part_edge")
    if not outline or (pe is None and not tab):
        return dict(result("part_edge", "MF24", "Parts near the board edge", {}, {}, []), checked=0)
    parts = _assembled(b)
    rows = (tab or {}).get("rows", {})
    n = 0
    for ref, fp in parts.items():
        body = [fp["body"]] if fp.get("body") else _part_rings(b, ref, fp, body=False)
        outer = _part_rings(b, ref, fp)
        if not outer:
            continue
        n += 1
        if pe is not None:
            d = _boundary_distance(body, outline)
            if d < pe - 1e-3:
                agg.add(("edge", ref), "info" if rails else "error", d,
                        f"{ref}: body {d:.2f} mm from the board edge, below {pe:g} mm ({fabr.src('part_to_edge_mm')})"
                        + ("; the edge rails of the order carry it (order checklist)" if rails else "; add edge rails or move it"),
                        fp["x"], fp["y"], part=ref, limit=pe, unit="mm", basis=fabr.src("part_to_edge_mm"), kind="part_edge:" + ref)
        if rows:
            d = _boundary_distance(outer, outline)
            bb = _bbox(outer)
            big = _is_connector(fp) or packages.part_class(fp) == "BGA" or max(bb[2] - bb[0], bb[3] - bb[1]) >= 10.0
            size = "large" if big else "small"
            limit = rows.get(size)
            if limit is not None and d < limit - 1e-3:
                agg.add(("edge_rec", ref), "info", d, f"{ref}: {d:.2f} mm from the board edge (pads and body); {fabr.name} recommends {limit:g} mm "
                        f"for {size} parts ({fabr.src('part_to_edge')}; 'large' read as connectors, BGAs and parts 10 mm or more across)",
                        fp["x"], fp["y"], part=ref, limit=limit, unit="mm", basis=fabr.src("part_to_edge"), kind="part_edge_rec:" + ref)
    return dict(result("part_edge", "MF24", "Parts near the board edge", {"part_to_edge_mm": pe, "edge_rails": rails},
                       {"parts": n}, agg.findings("parts")), checked=n)


def rank_thermal(ctx, fabr):
    """MF25: how each pad joins a pour of its own net: solid, or the number and width of its thermal spokes.
    Measured on the zone fill in a band just outside the pad. A ranking: the fabricator's advice (spoke
    count, spoke width against the pad) is shown, not judged."""
    try:                                  # shapely comes with the file parsers (deps/parsers-site)
        from .parse import use
        use()
        from shapely import geometry as sg, ops as so
    except Exception:
        sg = so = None
    b = ctx.b
    res = 0.02
    band = 0.08
    polys, raw = {}, {}
    for z in b.snap.get("zones", []):
        if z.get("rule_area") or not z.get("net"):
            continue
        raw.setdefault((z["net"], z["layer"]), []).extend(_rings(z["polys"]))
        for poly in z["polys"]:
            if sg is not None and poly and len(poly[0]) >= 3:
                polys.setdefault((z["net"], z["layer"]), []).append(sg.Polygon(poly[0], [r for r in poly[1:] if len(r) >= 3]).buffer(0))
    by = {k: so.unary_union(v) for k, v in polys.items()} if sg is not None else {k: True for k in raw}
    rows = []
    for p in b.pads:
        if not p["poly"] or not p.get("net"):
            continue
        for ln in p["layers"]:
            zg = by.get((p["net"], ln))
            if zg is None:
                continue
            pr = _rings((p.get("layer_poly") or {}).get(ln) or p["poly"])
            x0, y0, x1, y1 = _bbox(pr)
            m_ = band + 0.05
            if sg is None:
                zr = raw[(p["net"], ln)]
            else:
                clip = zg.intersection(sg.box(x0 - m_, y0 - m_, x1 + m_, y1 + m_))
                if clip.is_empty:
                    continue
                zr = [list(g_.exterior.coords) for g_ in getattr(clip, "geoms", [clip]) if g_.geom_type == "Polygon"] + \
                     [list(h_.coords) for g_ in getattr(clip, "geoms", [clip]) if g_.geom_type == "Polygon" for h_ in g_.interiors]
            if not zr:
                continue
            gw = geom.window_grid(x0 - m_, y0 - m_, x1 + m_, y1 + m_, res)
            pad = geom.raster_rings(gw, pr)
            if not pad.any():
                continue
            d = ndimage.distance_transform_edt(~pad) * res
            ring = (d > res) & (d <= band)
            if not ring.any():
                continue
            zone = geom.raster_rings(gw, zr)
            cov = ring & zone
            share = float(cov.sum()) / float(ring.sum())
            if share < 0.02:
                continue
            lbl, nsp = ndimage.label(cov, structure=np.ones((3, 3), bool))
            dia = min(p["sx"], p["sy"])
            if share > 0.85:
                kind, spokes, sw = "solid", None, None
            else:
                kind = "spokes"
                spokes = nsp
                widths = ndimage.sum(cov, lbl, np.arange(1, nsp + 1)) * res * res / max(band - res, res)
                sw = round(float(np.median(widths)), 3) if nsp else None
            rows.append({"ref": p["ref"], "pad": p["num"], "layer": ln, "net": p["net"], "kind": p["kind"], "connection": kind,
                         "spokes": spokes, "spoke_mm": sw, "pad_mm": round(dia, 3), "spoke_over_pad": round(sw / dia, 2) if sw and dia else None,
                         "x": p["x"], "y": p["y"]})
    # harder to solder first: through-hole pads joined solid, then fewer and narrower spokes
    rows.sort(key=lambda r: (r["kind"] != "pth", r["connection"] != "solid", r["spokes"] or 0, r["spoke_mm"] or 0))
    gs, gr = fabr.get("guide:thermal_spokes_min"), fabr.get("guide:thermal_spoke_ratio")
    summ = {"pads_on_pours": len(rows), "solid_tht": sum(1 for r in rows if r["kind"] == "pth" and r["connection"] == "solid"),
            "solid_smd": sum(1 for r in rows if r["kind"] == "smd" and r["connection"] == "solid")}
    if gs:
        summ["fewer_spokes_than_guide"] = sum(1 for r in rows if r["connection"] == "spokes" and r["spokes"] < gs)
    if gr:
        summ["spoke_ratio_outside_guide"] = sum(1 for r in rows if r["spoke_over_pad"] is not None and not (gr[0] - 0.01 <= r["spoke_over_pad"] <= gr[1] + 0.01))
    return {"rule": "thermal_relief", "spec": "MF25", "title": "How pads join the pours of their net (thermal reliefs)",
            "params": {"band_mm": band, "raster_mm": res, "guide_spokes_min": gs, "guide_spoke_over_pad": gr,
                       "guide_source": fabr.src("guide:thermal_spokes_min") if gs else None},
            "findings": [], "rows": rows[:400], "summary": summ}


def _part_kind(fp):
    """The class of a part in the courtyard table: BGA, connector, crystal, can (an electrolytic can), small (below 0603), else default."""
    name = (fp.get("fpid") or "").upper()
    ref = fp.get("ref") or ""
    if packages.part_class(fp) == "BGA":
        return "BGA"
    if _is_connector(fp):
        return "connector"
    if name.startswith("CRYSTAL") or re.match(r"(Y|X)\d", ref):
        return "crystal"
    if "CP_ELEC" in name or "ELEC" in name and name.startswith("CAPACITOR"):
        return "can"
    chip = packages.chip_of(fp)
    if chip and packages.size_rank(chip["code"]) < packages.size_rank("0603"):
        return "small"
    return "default"


def spacing_extras(ctx, fabr, agg):
    """The assembler's further recommendations (listed, never judged): courtyard gaps by part class, chip to
    chip by orientation, through-hole connectors, pads near holes. Returns metrics."""
    b = ctx.b
    parts = _assembled(b)
    metrics = {}
    cg = fabr.judge("courtyard_gap", "part_spacing")
    if cg:
        rows = cg["rows"]
        P = [(ref, fp, fp["courtyard"], _bbox(fp["courtyard"]), _side(b, ref)) for ref, fp in parts.items() if fp.get("courtyard")]
        P.sort(key=lambda q: q[3][0])
        reach = max(rows.values()) + 0.01
        pairs = 0
        for i, (ra, fa, ca, ba, sa) in enumerate(P):
            ka = _part_kind(fa)
            for rb, fb, cb, bb_, sb in P[i + 1:]:
                if bb_[0] > ba[2] + reach:
                    break
                if sa != sb or bb_[1] > ba[3] + reach or bb_[3] < ba[1] - reach:
                    continue
                kb = _part_kind(fb)
                limit = max(rows.get(ka, rows["default"]), rows.get(kb, rows["default"]))
                d = geom.rings_distance(ca, cb)
                pairs += 1
                if d < limit - TOL:
                    big = ra if limit == rows.get(ka, rows["default"]) else rb
                    agg.add(("courtyard", big), "info", d, f"{ra} ({ka}) and {rb} ({kb}): courtyards {'overlap' if d <= 0 else f'{d:.2f} mm apart'}; "
                            f"{fabr.name} recommends {limit:g} mm ({fabr.src('courtyard_gap')}; listed, not judged)",
                            (fa["x"] + fb["x"]) / 2, (fa["y"] + fb["y"]) / 2, part=ra, limit=limit, unit="mm",
                            basis=fabr.src("courtyard_gap"), kind="courtyard:" + big)
        metrics["courtyard_pairs"] = pairs
    cs = fabr.judge("chip_spacing", "part_spacing")
    if cs:
        ci = {c: k for k, c in enumerate(cs["classes"])}
        chips = []
        for ref, fp in parts.items():
            ch = packages.chip_of(fp)
            pads = [p for p in b.pads_by_ref.get(ref, []) if p["kind"] == "smd" and p["poly"]]
            if not ch or ch["code"] not in ci or len(pads) != 2:
                continue
            u = np.array([pads[1]["x"] - pads[0]["x"], pads[1]["y"] - pads[0]["y"]])
            u = u / (np.hypot(*u) or 1.0)
            body = [fp["body"]] if fp.get("body") else [r for p in pads for r in _rings(p["poly"])]
            chips.append({"ref": ref, "code": ch["code"], "u": u, "c": np.array([fp["x"], fp["y"]]), "pads": [_rings(p["poly"]) for p in pads],
                          "body": body, "side": _side(b, ref)})
        if chips:
            tree = cKDTree(np.array([c["c"] for c in chips]))
            reach = 6.0
            n_ = 0
            for i, j in tree.query_pairs(reach):
                A, B = chips[i], chips[j]
                if A["side"] != B["side"]:
                    continue
                dot = abs(float(A["u"] @ B["u"]))
                delta = B["c"] - A["c"]
                if dot > 0.9:
                    along = abs(float(delta @ A["u"]))
                    across = abs(float(delta[0] * A["u"][1] - delta[1] * A["u"][0]))
                    how = 0 if along > across else 2
                elif dot < 0.3:
                    how = 1
                else:
                    continue
                if how == 0:
                    d = min(geom.rings_distance(pa, pb) for pa in A["pads"] for pb in B["pads"])
                elif how == 2:
                    d = geom.rings_distance(A["body"], B["body"])
                else:
                    d = min(min(geom.rings_distance(pa, B["body"]) for pa in A["pads"]), min(geom.rings_distance(pb, A["body"]) for pb in B["pads"]))
                limit = cs["matrix"][ci[A["code"]]][ci[B["code"]]][how]
                n_ += 1
                if d < limit - TOL:
                    what = ("in line, pad end to pad end", "at right angles, pad end to the other's body or pad", "side by side, body to body")[how]
                    agg.add(("chip", A["ref"], B["ref"]), "info", d, f"{A['ref']} ({A['code']}) and {B['ref']} ({B['code']}): {d:.2f} mm apart {what}; "
                            f"{fabr.name} recommends {limit:g} mm ({fabr.src('chip_spacing')}; listed, not judged)",
                            float((A["c"][0] + B["c"][0]) / 2), float((A["c"][1] + B["c"][1]) / 2), part=A["ref"], limit=limit, unit="mm",
                            basis=fabr.src("chip_spacing"), kind=f"chip:{A['ref']}/{B['ref']}")
            metrics["chip_pairs"] = n_
    cn = fabr.judge("connector_spacing", "part_spacing")
    if cn:
        rows = cn["rows"]
        tht = {r: fp for r, fp in parts.items() if any(p["kind"] == "pth" for p in b.pads_by_ref.get(r, []))}
        conns = {r: fp for r, fp in parts.items() if _is_connector(fp)}
        n_ = 0
        for ra, fa in conns.items():
            va = "vertical" if "VERTICAL" in (fa.get("fpid") or "").upper() else "horizontal" if "HORIZONTAL" in (fa.get("fpid") or "").upper() else None
            smt = ra not in tht
            for rb, fb in parts.items():
                if rb == ra or math.hypot(fa["x"] - fb["x"], fa["y"] - fb["y"]) > 40:
                    continue
                if smt:
                    if rb not in tht:
                        continue
                    key = "smt_connector_pth"
                elif rb in conns and rb in tht:
                    if rb < ra:
                        continue
                    vb = "vertical" if "VERTICAL" in (fb.get("fpid") or "").upper() else "horizontal" if "HORIZONTAL" in (fb.get("fpid") or "").upper() else None
                    if va is None or vb is None:
                        continue
                    key = "vertical_vertical" if va == vb == "vertical" else "horizontal_vertical" if {va, vb} == {"vertical", "horizontal"} else None
                    if key is None:
                        continue
                elif rb in tht:
                    key = "connector_tht"
                else:
                    continue
                limit = rows.get(key)
                if limit is None:
                    continue
                n_ += 1
                d = geom.rings_distance(_part_rings(b, ra, fa), _part_rings(b, rb, fb))
                if d < limit - TOL:
                    agg.add(("conn", ra, rb), "info", d, f"{ra} and {rb}: {d:.2f} mm apart (pads and body); {fabr.name} recommends {limit:g} mm "
                            f"({key.replace('_', ' ')}, {fabr.src('connector_spacing')}; listed, not judged)", fa["x"], fa["y"], part=ra,
                            limit=limit, unit="mm", basis=fabr.src("connector_spacing"), kind=f"connector:{ra}/{rb}")
        metrics["connector_pairs"] = n_
    hw, hr = fabr.judge("part_to_hole_wall_mm", "part_spacing"), fabr.judge("part_to_ring_mm", "part_spacing")
    if hw is not None or hr is not None:
        holes = [(v["x"], v["y"], v["drill"] / 2, v["d"] / 2, None) for v in b.snap["vias"]]
        holes += [(p["x"], p["y"], min(p["drill"], p.get("drill_y") or p["drill"]) / 2, max(p["sx"], p["sy"]) / 2, p["ref"])
                  for p in b.pads if p["kind"] in ("pth", "npth") and p.get("drill", 0) > 0]
        if holes:
            tree = cKDTree(np.array([(h[0], h[1]) for h in holes]))
            n_ = 0
            for ref, fp in parts.items():
                for p in b.pads_by_ref.get(ref, []):
                    if p["kind"] != "smd" or not p["poly"]:
                        continue
                    rings = _rings(p["poly"])
                    x0, y0, x1, y1 = _bbox(rings)
                    rad = math.hypot(x1 - x0, y1 - y0) / 2 + 1.0
                    for k in tree.query_ball_point(((x0 + x1) / 2, (y0 + y1) / 2), rad):
                        hx, hy, r, ring_r, owner = holes[k]
                        if owner == ref:
                            continue
                        dc = _pt_rings(hx, hy, rings)
                        if dc <= r:                                     # a via in the pad: via_pad judges it
                            continue
                        n_ += 1
                        for limit, key, val, what in ((hw, "part_to_hole_wall_mm", dc - r, "hole wall"), (hr, "part_to_ring_mm", dc - ring_r, "annular ring")):
                            if limit is not None and val < limit - TOL:
                                agg.add(("hole", ref, key), "info", val, f"{ref}.{p['num']}: pad {max(val, 0):.3f} mm from a {what}, below the {limit:g} mm "
                                        f"{fabr.name} recommends ({fabr.src(key)}; listed, not judged)", hx, hy, part=ref, limit=limit, unit="mm",
                                        basis=fabr.src(key), kind=f"part_hole:{ref}:{key}")
            metrics["pad_hole_pairs"] = n_
    return metrics


def _ipc356_match(b, path, dx, dy, fs, metrics, supplied):
    """An IPC-D-356 netlist against the board: every record's pad (part and pin) on the net the board gives
    it. Net names longer than the 14 columns are read through the file's NNAME aliases, or compared on
    their first 14 characters; "N/C" is a pad without a net. Returns 1 when the file was compared."""
    try:
        lines = open(path, encoding="latin-1").read().splitlines()
    except OSError as e:
        fs.append(finding("output_match", "warning", f"{os.path.basename(path)} could not be read ({e})", kind="unread:ipc356"))
        return 0
    alias = {}
    recs = []
    for ln in lines:
        m = re.match(r"P\s+NNAME(\S+)\s+(.*\S)", ln)            # KiCad: "P  NNAMEM0000 FMC_GBTCLK0_M2C_N"
        if m:
            alias[m.group(1)] = m.group(2).strip()
        if ln[:3] in ("317", "327") and len(ln) > 31:
            ref, pin = ln[20:26].strip(), ln[27:31].strip()
            if not ref or ref.upper() == "VIA" or not pin:          # vias; parts without pin numbers (fiducials)
                continue
            recs.append((ln[3:17].strip(), ref, pin))
    pads = {}
    for p in b.pads:
        if p["ref"] and str(p["num"]).strip():
            pads.setdefault((p["ref"][:6], str(p["num"])[:4]), set()).add(p.get("net") or "")
    bad, unknown = [], 0
    for net, ref, pin in recs:
        have = pads.get((ref, pin))
        if have is None:
            unknown += 1
            continue
        full = alias.get(net, net).upper()          # the writer upper-cases net names
        ok = False
        for n in have:
            n = n.upper()
            # the writer puts "?" for characters the format cannot hold (spaces, colons), and keeps only the
            # end of a very long name
            tail = n[-len(full):] if 0 < len(full) <= len(n) else None
            same = tail is not None and (len(full) == len(n) or len(full) >= 40) and all(a == c or a == "?" for a, c in zip(full, tail))
            if same or (full == "N/C" and (n == "" or n.startswith("UNCONNECTED-"))) or (len(n) > 14 and n[:14] == full):
                ok = True
        if not ok:
            bad.append((ref, pin, full, sorted(have)))
    metrics["ipc356"] = {"file": os.path.basename(path), "records": len(recs), "net_differences": len(bad), "pads_not_on_board": unknown}
    if bad:
        r0 = bad[0]
        fs.append(finding("output_match", "error", f"{os.path.basename(path)}: {len(bad)} pads on another net than the board's, e.g. {r0[0]}.{r0[1]} "
                          f"on {r0[2]} in the netlist and {', '.join(r0[3]) or '<no net>'} on the board: the fabricator's netlist test would "
                          f"check the wrong connections", value=len(bad), kind="diff:ipc356", basis="the fabrication files"))
    if unknown:
        fs.append(finding("output_match", "error" if supplied else "info", f"{os.path.basename(path)}: {unknown} records name a part and pin the "
                          f"board does not have", value=unknown, kind="unknown:ipc356", basis="the fabrication files"))
    return 1


# ------------------------------------------------------------------------------------------------
# MF20: the files that are sent

EXIT_ASSUMED = 4    # exit code of "pass with assumptions" (0 pass, 1 warn, 2 fail, 3 could not check)
PLOT_MARK = ".openpcbsi-plot"            # marks a folder of plots openpcbsi made (and may empty)


def _plot(board_path, layers, od, log):
    """Plot the board into `od`. The folder is emptied first only if openpcbsi made it (it holds the
    PLOT_MARK file); a folder of that name that openpcbsi did not make, and that is not empty, is
    refused rather than cleared. With OPENPCBSI_NO_REFILL the zones are plotted as stored (as the reader
    reads them); otherwise kicad-cli refills them first, as the reader's copy was."""
    if os.path.isdir(od) and os.listdir(od):
        # only the mark says openpcbsi made it: a folder of the user's own Gerbers carries the board's name
        # too (that was once taken as ours, and emptied)
        ours = os.path.exists(os.path.join(od, PLOT_MARK))
        if not ours:
            raise RuntimeError(f"{od} exists and was not made by openpcbsi: not emptied. Choose another -o folder, or remove it")
        for f in os.listdir(od):
            fp = os.path.join(od, f)
            if os.path.isfile(fp) and f != PLOT_MARK:
                os.remove(fp)
    os.makedirs(od, exist_ok=True)
    open(os.path.join(od, PLOT_MARK), "w").write("plots made by openpcbsi dfm; this folder is emptied on the next run\n")
    refill = [] if os.environ.get("OPENPCBSI_NO_REFILL") else ["--check-zones"]
    from .snapshot import kicad_cli
    cli = kicad_cli(board_path)
    cmds = [[cli, "pcb", "export", "gerbers", "-o", od + os.sep, "-l", ",".join(layers), "--no-protel-ext"] + refill + [board_path],
            [cli, "pcb", "export", "drill", "-o", od + os.sep, "--format", "excellon", "--excellon-units", "mm",
             "--excellon-zeros-format", "decimal", "--drill-origin", "absolute", "--excellon-separate-th", board_path],
            [cli, "pcb", "export", "pos", "--format", "csv", "--units", "mm", "--side", "both", "-o",
             os.path.join(od, os.path.splitext(os.path.basename(board_path))[0] + "-pos.csv"), board_path],
            [cli, "pcb", "export", "ipcd356", "-o", os.path.join(od, os.path.splitext(os.path.basename(board_path))[0] + ".d356"), board_path]]
    for c in cmds:
        p = subprocess.run(c, capture_output=True, text=True, timeout=900)
        if p.returncode != 0:
            raise RuntimeError(f"{' '.join(c[:4])} failed: {(p.stderr or p.stdout).strip()[-300:]}")
    return " ; ".join(" ".join(c[:-1]) for c in cmds)


def _blobs(diff, g, cap=4):
    """Places where two images differ by more than a pixel-wide rim: [(area mm2, x, y)], largest first."""
    thick = ndimage.binary_opening(diff, structure=np.ones((2, 2), bool))
    if not thick.any():
        return [], 0
    lbl, n = ndimage.label(thick)
    sizes = ndimage.sum(thick, lbl, np.arange(1, n + 1))
    out = []
    for k in np.argsort(-sizes)[:cap]:
        sl = ndimage.find_objects(lbl == k + 1)[0]
        ii, jj = np.nonzero(lbl[sl] == k + 1)
        x, y = g.xy(sl[0].start + int(ii[0]), sl[1].start + int(jj[0]))
        out.append((float(sizes[k]) * g.res * g.res, float(x), float(y)))
    return out, n


def rule_output(ctx, fabr, od, gerber_dir, log):
    """The Gerber and drill files against the geometry that was checked, in two parts:

    - the board plotted now by kicad-cli (kept in <run>/dfm/fab_files) against the reader's geometry:
      KiCad's own rendering of every pad (custom primitives, padstacks), mask and paste opening and
      the outline, so this is the run-time check of the reader on what the KiCadFiles cross-check does
      not read. A difference means the review cannot rely on its input: "could not check".
    - with `gerber_dir`, the files that will be sent against the same geometry: a difference fails.
      Without it the verdict assumes the plotted files are the ones sent."""
    src = os.path.join(od, "fab_files")
    try:
        cmd = _plot(ctx.b.path, list(ctx.b.layers) + ["F.Mask", "B.Mask", "F.Paste", "B.Paste", "Edge.Cuts"], src, log)
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as e:
        fs = [finding("output_match", "warning", f"the fabrication files could not be plotted ({e}): the reader was not checked against "
                      f"KiCad's plot", kind="plot")]
        return dict(result("output_match", "MF20", "The files that are sent against the geometry that was checked", {}, {}, fs),
                    checked=0, unchecked="the files could not be plotted")
    own = _match_files(ctx, src, False, cmd, log)
    reader_bad = [f for f in own["fs"] if f["severity"] == "error"]
    fs = [dict(f, severity="warning", kind="reader:" + (f.get("kind") or ""),
               msg="KiCad's plot of the board differs from the geometry the checks worked on: " + f["msg"]
               + " (copper or an opening the reading lacks, misplaces or draws otherwise: the checks did not judge it as plotted)")
          if f["severity"] == "error" else f for f in own["fs"]]
    metrics = {"plotted": own["metrics"]}
    params = dict(own["params"], plotted=src)
    checked = own["compared"]
    unchecked = ""
    assumption = None
    if reader_bad:
        unchecked = (f"KiCad's plot of the board differs from the geometry the checks worked on in {len(reader_bad)} places: what "
                     f"is plotted there was not judged")
    elif not own["compared"]:
        unchecked = "no plotted file could be compared"
    if gerber_dir:
        if not os.path.isdir(gerber_dir):
            raise FileNotFoundError(f"--gerbers {gerber_dir}: no such folder")
        sent = _match_files(ctx, os.path.abspath(gerber_dir), True, None, log)
        fs += sent["fs"]
        metrics["sent"] = sent["metrics"]
        params.update(files=sent["params"]["files"], source="supplied with --gerbers", offset_mm=sent["params"]["offset_mm"])
        checked += sent["compared"]
        if not sent["compared"] and not unchecked:
            unchecked = "no file given with --gerbers could be compared"
        elif reader_bad and sent["compared"] and not any(f["severity"] == "error" for f in sent["fs"]):
            # the files that will be made agree with the reading everywhere, also where KiCad's plot today
            # does not: what is made is what was checked. The plot's difference is the plotter's (another
            # KiCad version, a downgraded copy), not the board's; it is listed, not a reason to stop.
            unchecked = ""
            fs = [dict(f, severity="info", msg=f["msg"] + "; the files sent agree with the reading here, so what is made is what was "
                                                 "checked: the difference is KiCad's plotter's (version or downgraded copy), not the board's")
                  if (f.get("kind") or "").startswith("reader:") else f for f in fs]
    else:
        params["source"] = "plotted now by kicad-cli (no --gerbers)"
        assumption = (f"the files sent are the ones plotted in {src}: no --gerbers DIR was given, so files plotted earlier "
                      f"were not checked")
        fs.append(finding("output_match", "info", f"the files in {src} were plotted from the board just now"
                          + (" and agree with what was checked" if not reader_bad else
                             f"; they differ from what was checked in {len(reader_bad)} places (listed)")
                          + "; files plotted earlier were not seen: send these, or check the ones you will send with --gerbers DIR",
                          kind="plotted"))
    out = dict(result("output_match", "MF20", "The files that are sent against the geometry that was checked", params, metrics, fs),
               checked=checked, unchecked=unchecked)
    if assumption:
        out["assumption"] = assumption
    return out


def _match_files(ctx, src, supplied, cmd=None, log=print):
    """One folder of fabrication files against the board's geometry: {fs, metrics, params, compared}."""
    from . import gerber
    b = ctx.b
    g = b.grid()
    L = len(b.layers)
    fs = []
    if not os.path.isdir(src):
        raise FileNotFoundError(f"{src}: no such folder")
    files, drills, unread = {}, [], []
    for name in sorted(os.listdir(src)):
        path = os.path.join(src, name)
        ext = os.path.splitext(name)[1].lower()
        if ext in (".drl", ".xln", ".exc", ".nc") or (ext == ".txt" and "drl" in name.lower()):
            drills.append(gerber.read_drill(path))
            continue
        if not (ext == ".gbr" or ext in gerber.PROTEL or (len(ext) >= 3 and ext[1] == "g" and ext[2:].isdigit())):
            continue
        try:
            G = gerber.read(path)
        except Exception as e:
            unread.append(f"{name}: {e}")
            continue
        layer = gerber.layer_of(path, G, b.layers)
        if layer:
            files[layer] = G
    for msg in unread:
        fs.append(finding("output_match", "warning", f"could not be read: {msg}", kind="unread"))
    # position of the files against the board (an auxiliary origin moves them)
    dx = dy = 0.0
    ref_layer = next((l for l in b.layers if l in files and gerber.bbox(files[l])), None)
    if ref_layer:
        r = b.raster(ref_layer) != 0
        ii, jj = np.nonzero(r)
        if len(ii):
            gx0, gy0, gx1, gy1 = gerber.bbox(files[ref_layer])
            ox, oy = g.x0 + jj.min() * g.res - gx0, g.y0 + ii.min() * g.res + gy1
            if abs(ox) > 0.2 or abs(oy) > 0.2:
                dx, dy = round(ox, 3), round(oy, 3)
                dx, dy = _refine_offset(b, files[ref_layer], ref_layer, dx, dy, 3 * g.res)
    metrics = {}
    compared = 0

    def compare(layer, seen, what, sev):
        nonlocal compared
        G = files.get(layer)
        if G is None:
            if supplied:
                fs.append(finding("output_match", "error", f"no Gerber file for {layer} in {src}", layer=layer, kind="missing:" + layer))
            return
        if G["unsupported"]:
            fs.append(finding("output_match", "warning", f"{os.path.basename(G['path'])} uses {', '.join(G['unsupported'])}, which the reader "
                              f"does not draw: {layer} was not compared", layer=layer, kind="unsupported:" + layer))
            return
        img = gerber.raster(G, g, dx, dy)
        compared += 1
        blobs, n = _blobs(img ^ seen, g)
        metrics[layer] = {"file": os.path.basename(G["path"]), "file_mm2": round(float(img.sum()) * g.res ** 2, 2),
                          "checked_mm2": round(float(seen.sum()) * g.res ** 2, 2), "differences": n}
        for area, x, y in blobs:
            i, j = g.ij(x, y)
            side = "is in the file and was not checked" if img[int(i), int(j)] else "was checked and is not in the file"
            fs.append(finding("output_match", sev, f"{layer}: {what} of {area:.3f} mm2 {side}"
                              + (f" ({n} such places on this layer; the largest are listed)" if n > len(blobs) else ""),
                              layer=layer if layer in b.layers else b.layers[0 if layer.startswith("F.") else -1], x=x, y=y,
                              value=round(area, 4), unit="mm2", kind=f"diff:{layer}", basis="the fabrication files"))

    for li, lname in enumerate(b.layers):
        compare(lname, b.raster(li) != 0, "copper", "error")
    for mname, li, side in (("F.Mask", 0, 0), ("B.Mask", L - 1, 1)):
        seen = np.zeros(g.shape, bool)
        for p in b.pads:                                      # every opening, also apertures without copper of their own
            m = p.get("mask", {}).get(mname)
            if m and m["polys"]:
                geom.raster_rings(g, _rings(m["polys"]), seen)
        for s in b.snap.get("mask_shapes", []):
            if s["layer"] == mname:
                geom.raster_rings(g, _rings(s["polys"]), seen)
        dflt = b.snap.get("design", {}).get("mask_expansion", 0.0)
        for k, v in enumerate(b.snap["vias"]):
            if (v.get("tented") or [True, True])[side] is False and li in b.via_flashed[k]:
                rr = v["d"] / 2 + (v.get("mask_exp") if v.get("mask_exp") is not None else dflt)
                geom.raster_capsule(g, seen, v["x"], v["y"], v["x"], v["y"], rr)
        compare(mname, seen, "mask opening", "error")
    # holes
    have = [(v["x"], v["y"], v["drill"]) for v in b.snap["vias"]]
    have += [(p["x"], p["y"], min(p["drill"], p.get("drill_y") or p["drill"])) for p in b.pads if p["kind"] in ("pth", "npth") and p.get("drill", 0) > 0]
    if drills:
        bad = sorted({u for d in drills for u in d["unsupported"]})
        got = [((h["x"] + h.get("x2", h["x"])) / 2 + dx, -(h["y"] + h.get("y2", h["y"])) / 2 + dy, h["d"]) for d in drills for h in d["holes"]]
        if bad:
            fs.append(finding("output_match", "warning", f"the drill files use {', '.join(bad)}, which the reader does not follow: holes "
                              f"were not compared", kind="unsupported:drill"))
        elif have or got:
            compared += 1
            A, B = np.array(have).reshape(-1, 3), np.array(got).reshape(-1, 3)
            miss_f = miss_b = wrong = 0
            where = None
            if len(A) and len(B):
                d, k = cKDTree(B[:, :2]).query(A[:, :2])
                lost = d > 0.02
                miss_f = int(lost.sum())
                size = ~lost & (np.abs(B[k, 2] - A[:, 2]) > 0.006)
                wrong = int(size.sum())
                d2, _ = cKDTree(A[:, :2]).query(B[:, :2])
                miss_b = int((d2 > 0.02).sum())
                for arr, m in ((A, lost), (A, size), (B, d2 > 0.02)):
                    if where is None and m.any():
                        where = arr[np.flatnonzero(m)[0]]
            else:
                miss_f, miss_b = len(A), len(B)
            metrics["holes"] = {"in_files": len(B), "on_board": len(A), "not_in_files": miss_f, "not_on_board": miss_b, "other_size": wrong}
            if miss_f or miss_b or wrong:
                fs.append(finding("output_match", "error", f"the drill files differ from the board: {miss_f} holes of the board are not in "
                                  f"the files, {miss_b} holes in the files are not on the board, {wrong} have another diameter",
                                  x=None if where is None else float(where[0]), y=None if where is None else float(where[1]),
                                  value=miss_f + miss_b + wrong, kind="diff:drill", basis="the fabrication files"))
    elif supplied:
        fs.append(finding("output_match", "error", f"no drill file in {src}", kind="missing:drill"))
    # ---- feature by feature: every track, pad and via of the board as a draw or flash in the file, to
    # 1 um in position and size (the images above see only differences wider than two pixels)
    vec = _vector_match(b, files, dx, dy, fs)
    metrics["features"] = vec
    compared += bool(vec)
    # paste layers: images and apertures
    for pname, side in (("F.Paste", "F"), ("B.Paste", "B")):
        seen = np.zeros(g.shape, bool)
        for p in b.pads:
            ap = (p.get("paste_poly") or {}).get(pname)
            if ap:
                geom.raster_rings(g, _rings(ap), seen)
        for sh in b.snap.get("paste_shapes", []):           # zones and graphics on the paste layer
            if sh["layer"] == pname:
                geom.raster_rings(g, _rings(sh["polys"]), seen)
        if seen.any() or pname in files:
            compare(pname, seen, "paste aperture", "error")
    # outline
    _outline_match(b, files.get("Edge.Cuts"), dx, dy, fs, metrics, supplied)
    # placement and BOM files, when they are among the files
    _placement_match(b, src, dx, dy, fs, metrics, supplied)
    # the IPC-D-356 netlist, when it is among the files
    for name in sorted(os.listdir(src)):
        if os.path.splitext(name)[1].lower() in (".d356", ".ipc", ".356"):
            compared += _ipc356_match(b, os.path.join(src, name), dx, dy, fs, metrics, supplied)
    params = {"files": src, "command": cmd, "offset_mm": [dx, dy], "resolution_mm": g.res,
              "detects": "tracks, pads and vias to 1 um in position and size; other copper, mask and paste differences wider than two pixels"}
    return {"fs": fs, "metrics": metrics, "params": params, "compared": compared}


def _refine_offset(b, G, layer, dx, dy, reach):
    """The origin shift of the files, exact: the raster estimate (dx, dy) is good to a cell, the 1 um
    feature comparison needs better. KiCad moves every coordinate by the same amount (the auxiliary
    origin), so the median offset of this layer's flashes from the board's pad and via centres is the
    shift; the other layers are then judged against it. Kept as estimated unless at least 3 flashes agree
    to within 1 um."""
    li = b.layers.index(layer)
    pts = [(p["x"], p["y"]) for p in b.pads if layer in p["layers"] and p.get("shape") != "custom"]
    V = b.vias
    pts += [(V["x"][k], V["y"][k]) for k in range(len(V["x"])) if li in b.via_flashed[k]]
    F = np.array([(x + dx, -y + dy) for x, y, w, h, a, dark in G["flashes"] if dark]).reshape(-1, 2)
    if len(pts) < 3 or len(F) < 3:
        return dx, dy
    d, k = cKDTree(np.array(pts)).query(F, distance_upper_bound=reach)
    ok = np.isfinite(d)
    if ok.sum() < 3:
        return dx, dy
    P = np.array(pts)[k[ok]]
    res = P - F[ok]
    mx, my = np.median(res[:, 0]), np.median(res[:, 1])
    agree = (np.abs(res[:, 0] - mx) <= VEC_TOL) & (np.abs(res[:, 1] - my) <= VEC_TOL)
    if agree.sum() < 3:
        return dx, dy
    return round(dx + float(np.median(res[agree, 0])), 6), round(dy + float(np.median(res[agree, 1])), 6)


VEC_TOL = 0.001      # mm: position and size of a feature in the files against the board
POLY_ERR = 0.002     # mm: KiCad's polygons approximate arcs to 2 um (inside the shape)


def _expected_wh(p, poly_w, poly_h, margin=(0.0, 0.0)):
    """The extent a standard pad shape plots with, in board axes: exact from its size when the pad is at
    a multiple of 90 degrees, else its polygon's extent (then with the polygon's arc error allowed).
    Returns (w, h, tolerance)."""
    if p.get("layer_poly"):                       # a padstack: the layer's own shape, from its polygon
        return poly_w, poly_h, 3 * VEC_TOL + 2 * POLY_ERR
    rot = (p.get("rot") or 0.0) % 180
    if p.get("shape") in ("circle", "rect", "oval", "roundrect", "trapezoid", "chamfered_rect") and min(rot, 180 - rot) < 1e-6 or abs(rot - 90) < 1e-6:
        w, h = p["sx"] + 2 * margin[0], p["sy"] + 2 * margin[1]
        if abs(rot - 90) < 1e-6:
            w, h = h, w
        return w, h, 3 * VEC_TOL
    return poly_w, poly_h, 3 * VEC_TOL + 2 * POLY_ERR


def _vector_match(b, files, dx, dy, fs):
    """Tracks, pads and vias of each copper layer against the draws and flashes of its Gerber file."""
    out = {}
    T, V = b.tracks, b.vias
    for li, lname in enumerate(b.layers):
        G = files.get(lname)
        if G is None or G["unsupported"]:
            continue
        D = np.array([(x0 + dx, -y0 + dy, x1 + dx, -y1 + dy, r) for x0, y0, x1, y1, r, dark in G["draws"] if dark]).reshape(-1, 5)
        F = np.array([(x + dx, -y + dy, w, h, a) for x, y, w, h, a, dark in G["flashes"] if dark]).reshape(-1, 5)
        st = {"tracks": 0, "tracks_missing": 0, "tracks_other_width": 0, "pads": 0, "pads_missing": 0, "pads_other_size": 0,
              "vias": 0, "vias_missing": 0}
        ex = {}
        # tracks (straight segments; arcs are cut into other chords by the plotter and the reader)
        on = np.flatnonzero((T["layer"] == li) & ~T["arc"]) if len(T["w"]) else []
        if len(on):
            if len(D):
                ends = cKDTree(np.r_[D[:, :2], D[:, 2:4]])
                n_d = len(D)
            for k in on:
                st["tracks"] += 1
                a = (T["x1"][k], T["y1"][k])
                c = (T["x2"][k], T["y2"][k])
                hit = None
                if len(D):
                    for j in ends.query_ball_point(a, VEC_TOL * 2):
                        jj = j % n_d
                        other = D[jj, 2:4] if j < n_d else D[jj, :2]
                        if math.hypot(other[0] - c[0], other[1] - c[1]) <= VEC_TOL * 2:
                            if hit is None or abs(D[jj, 4] - T["w"][k] / 2) < abs(D[hit, 4] - T["w"][k] / 2):
                                hit = jj
                if hit is None:
                    st["tracks_missing"] += 1
                    ex.setdefault("track_missing", (T["x1"][k], T["y1"][k], f"a {T['w'][k]:g} mm track"))
                elif abs(2 * D[hit, 4] - T["w"][k]) > VEC_TOL:
                    st["tracks_other_width"] += 1
                    ex.setdefault("track_width", (T["x1"][k], T["y1"][k], f"a {T['w'][k]:g} mm track plotted {2 * D[hit, 4]:g} mm wide"))
        # pads (standard shapes; custom pads may be plotted as regions and are left to the image comparison)
        if len(F):
            ft = cKDTree(F[:, :2])
        for p in b.pads:
            if lname not in p["layers"] or p.get("shape") == "custom" or not p["poly"]:
                continue
            st["pads"] += 1
            rings = _rings(model.pad_poly(p, lname))
            P = np.vstack([np.asarray(r) for r in rings])
            w, h = P[:, 0].max() - P[:, 0].min(), P[:, 1].max() - P[:, 1].min()
            cands = ft.query_ball_point((p["x"], p["y"]), VEC_TOL * 2) if len(F) else []
            if not cands:
                st["pads_missing"] += 1
                ex.setdefault("pad_missing", (p["x"], p["y"], f"pad {p['ref']}.{p['num']}"))
                continue
            w, h, tol = _expected_wh(p, w, h)
            best = min(cands, key=lambda j: abs(F[j, 2] - w) + abs(F[j, 3] - h))
            if abs(F[best, 2] - w) > tol or abs(F[best, 3] - h) > tol:
                st["pads_other_size"] += 1
                ex.setdefault("pad_size", (p["x"], p["y"], f"pad {p['ref']}.{p['num']} ({w:.3f} x {h:.3f} mm) plotted "
                                                           f"{F[best, 2]:.3f} x {F[best, 3]:.3f} mm"))
        # vias on the layers they are flashed on
        for k in range(len(V["x"])):
            if li not in b.via_flashed[k]:
                continue
            st["vias"] += 1
            cands = ft.query_ball_point((V["x"][k], V["y"][k]), VEC_TOL * 2) if len(F) else []
            if not any(abs(F[j, 2] - V["d"][k]) <= 3 * VEC_TOL for j in cands):
                st["vias_missing"] += 1
                ex.setdefault("via", (V["x"][k], V["y"][k], f"a {V['d'][k]:g} mm via"))
        out[lname] = st
        bad = st["tracks_missing"] + st["tracks_other_width"] + st["pads_missing"] + st["pads_other_size"] + st["vias_missing"]
        if bad:
            x, y, what = next(iter(ex.values()))
            fs.append(finding("output_match", "error", f"{lname}: {bad} features of the board differ in the file by more than "
                              f"{VEC_TOL * 1000:g} um ({st['tracks_missing']} tracks missing, {st['tracks_other_width']} tracks of another width, "
                              f"{st['pads_missing']} pads missing, {st['pads_other_size']} pads of another size, {st['vias_missing']} vias "
                              f"missing); for example {what}", layer=lname, x=float(x), y=float(y), value=bad, kind="features:" + lname,
                              basis="the fabrication files"))
    # paste apertures (standard shapes; custom apertures are left to the image comparison)
    for pname in ("F.Paste", "B.Paste"):
        G = files.get(pname)
        if G is None or G["unsupported"]:
            continue
        F = np.array([(x + dx, -y + dy, w, h, a) for x, y, w, h, a, dark in G["flashes"] if dark]).reshape(-1, 5)
        ft = cKDTree(F[:, :2]) if len(F) else None
        n = miss = size = 0
        ex = None
        for p in b.pads:
            ap = (p.get("paste_poly") or {}).get(pname)
            if not ap or p.get("shape") == "custom":
                continue
            n += 1
            P = np.vstack([np.asarray(r) for r in _rings(ap)])
            w, h = P[:, 0].max() - P[:, 0].min(), P[:, 1].max() - P[:, 1].min()
            w, h, tol = _expected_wh(p, w, h, tuple((p.get("paste") or {}).get(pname) or (0.0, 0.0)))
            cands = ft.query_ball_point((p["x"], p["y"]), VEC_TOL * 2) if ft is not None else []
            if not cands:
                miss += 1
                ex = ex or (p["x"], p["y"], f"the aperture of {p['ref']}.{p['num']}")
            elif min(max(abs(F[j, 2] - w), abs(F[j, 3] - h)) for j in cands) > tol:
                size += 1
                ex = ex or (p["x"], p["y"], f"the aperture of {p['ref']}.{p['num']} ({w:.3f} x {h:.3f} mm)")
        out[pname] = {"apertures": n, "missing": miss, "other_size": size}
        if miss or size:
            fs.append(finding("output_match", "error", f"{pname}: {miss} paste apertures missing and {size} of another size in the file; "
                              f"for example {ex[2]}", layer=b.layers[0 if pname == "F.Paste" else -1], x=float(ex[0]), y=float(ex[1]),
                              value=miss + size, kind="features:" + pname, basis="the fabrication files"))
    return out


def _outline_match(b, G, dx, dy, fs, metrics, supplied):
    """The board outline in the Edge.Cuts file: every draw on the outline, and its length that of the outline."""
    rings = b.outline_rings()
    if not rings:
        return
    if G is None:
        if supplied:
            fs.append(finding("output_match", "error", "no Edge.Cuts (outline) file among the files", kind="missing:Edge.Cuts"))
        return
    segs = geom.ring_segments(rings)
    per = float(np.hypot(segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]).sum())
    D = [(x0 + dx, -y0 + dy, x1 + dx, -y1 + dy) for x0, y0, x1, y1, r, dark in G["draws"] if dark]
    length, off = 0.0, 0
    for x0, y0, x1, y1 in D:
        length += math.hypot(x1 - x0, y1 - y0)
        for x, y in ((x0, y0), (x1, y1), ((x0 + x1) / 2, (y0 + y1) / 2)):
            if float(geom.point_seg_dist(x, y, segs[:, 0], segs[:, 1], segs[:, 2], segs[:, 3]).min()) > 0.005:
                off += 1
                break
    metrics["outline"] = {"board_mm": round(per, 3), "file_mm": round(length, 3), "draws_off_outline": off}
    if off or abs(length - per) > max(0.05, 0.002 * per):
        fs.append(finding("output_match", "error", f"the outline in the file differs from the board's: {length:.2f} mm drawn against "
                          f"{per:.2f} mm, {off} draws off the board outline", kind="outline", value=round(length - per, 3),
                          basis="the fabrication files"))


def _norm_value(v):
    """A part value in one spelling: case, spaces, ohm signs, micro signs and a farad or henry unit after a
    prefix do not matter ("10k", "10 kΩ" and "10K ohm" are one value, as are "100n" and "100 nF"); a
    decimal comma is a point."""
    v = str(v or "").strip().lower().replace("µ", "u").replace("μ", "u").replace(",", ".")
    v = re.sub(r"\s+", "", v)
    v = re.sub(r"(ω|ohms?)$", "", v)
    v = re.sub(r"(ω|ohms?)(?=[^a-z])", "", v)
    v = re.sub(r"(?<=\d[pnumk])[fh]$", "", v)          # the unit after a prefix: 100nF = 100n, 10uH = 10u
    return v


def _same_fp(bom_fp, fpid):
    """A BOM's footprint against the board's library id: the same when equal, or when one lacks the
    library part (\"Lib:Name\" against \"Name\")."""
    a, b_ = str(bom_fp).strip(), str(fpid).strip()
    return a == b_ or a.split(":")[-1] == b_.split(":")[-1]


def _placement_match(b, src, dx, dy, fs, metrics, supplied):
    """A placement (pos) file and a BOM among the files: references, sides and positions of the fitted parts."""
    import csv
    pos = bom = None
    for name in sorted(os.listdir(src)):
        low = name.lower()
        path = os.path.join(src, name)
        if not low.endswith((".csv", ".pos")):
            continue
        try:
            head = open(path, encoding="utf-8", errors="replace").readline().lower()
        except OSError:
            continue
        if "posx" in head or "mid x" in head:
            pos = pos or path
        elif "ref" in head or "designator" in head:
            bom = bom or path
    fitted = {r for r, fp in b.fps.items() if not fp.get("dnp") and fp.get("in_pos", fp.get("placed", True))
              and any(p["kind"] in ("smd", "pth") for p in b.pads_by_ref.get(r, []))}
    if pos:
        rows = list(csv.DictReader(open(pos, encoding="utf-8", errors="replace")))
        key = {k.lower(): k for k in (rows[0].keys() if rows else [])}
        got = {}
        for r in rows:
            try:
                got[r[key.get("ref", "Ref")]] = (float(r[key.get("posx", "PosX")]), float(r[key.get("posy", "PosY")]),
                                                 float(r[key.get("rot", "Rot")]), r[key.get("side", "Side")].strip().lower())
            except (KeyError, ValueError):
                continue
        # a reference several footprints share (REF** of logos and graphics) names no one part: not compared
        from collections import Counter
        dup = sorted(r for r, c in Counter(f["ref"] for f in b.snap["footprints"]).items() if c > 1)
        common = [r for r in got if r in b.fps and r not in dup]
        # the file's origin and y axis: from the median offset of the common parts
        if common:
            ox = np.median([got[r][0] - b.fps[r]["x"] for r in common])
            oy = np.median([got[r][1] + b.fps[r]["y"] for r in common])
            moved = [r for r in common if math.hypot(got[r][0] - ox - b.fps[r]["x"], -(got[r][1] - oy) - b.fps[r]["y"]) > 0.002]
            side = [r for r in common if (got[r][3].startswith("b")) != (b.fps[r]["side"] == "B")]
            # KiCad's placement file gives each part its footprint's own angle, front and back alike
            # (checked on the reference corpus); 0.01 degree is the file's precision
            turned = [r for r in common if abs((got[r][2] - b.fps[r]["rot"] + 180) % 360 - 180) > 0.01]
        else:
            moved, side, turned = [], [], []
        missing = sorted(fitted - set(got))
        extra = sorted(set(got) - set(b.fps))
        metrics["placement"] = {"file": os.path.basename(pos), "parts": len(got), "missing": missing[:20], "not_on_board": extra[:20],
                                "moved": moved[:20], "other_side": side[:20], "other_rotation": turned[:20],
                                "not_compared_shared_refs": dup[:20]}
        if missing or extra or moved or side or turned:
            eg = (missing + extra + moved + side + turned)[0]
            fs.append(finding("output_match", "error", f"the placement file {os.path.basename(pos)} differs from the board: "
                              f"{len(missing)} fitted parts missing, {len(extra)} not on the board, {len(moved)} at another position, "
                              f"{len(side)} on the other side, {len(turned)} at another rotation (e.g. {eg}"
                              + (f": {got[eg][2]:g} degrees in the file, {b.fps[eg]['rot']:g} on the board" if eg in turned else "") + ")",
                              kind="placement", value=len(missing) + len(extra) + len(moved) + len(side) + len(turned), basis="the fabrication files"))
    elif supplied:
        fs.append(finding("output_match", "info", "no placement (pos) file among the files: placement was not compared", kind="no_pos"))
    if bom:
        rows = list(csv.reader(open(bom, encoding="utf-8", errors="replace")))
        head = [h.lower() for h in rows[0]] if rows else []
        col = next((i for i, h in enumerate(head) if h in ("reference", "references", "designator", "designators", "ref", "refs")), None)
        vcol = next((i for i, h in enumerate(head) if h in ("value", "val", "comment")), None)
        fcol = next((i for i, h in enumerate(head) if h in ("footprint", "package", "fp")), None)
        refs, val_of, fp_of = set(), {}, {}
        for r in rows[1:]:
            if col is not None and col < len(r):
                these = {x.strip() for x in re.split(r"[,\s]+", r[col]) if x.strip()}
                refs |= these
                for x in these:
                    if vcol is not None and vcol < len(r):
                        val_of[x] = r[vcol]
                    if fcol is not None and fcol < len(r):
                        fp_of[x] = r[fcol]
        want = {r for r, fp in b.fps.items() if not fp.get("dnp") and fp.get("in_bom", True) and b.pads_by_ref.get(r)}
        # the part each line orders: its value and footprint against the board's (a different value or
        # footprint places another part)
        wrong_v = sorted(r for r in want & refs if r in val_of and _norm_value(val_of[r]) != _norm_value(b.fps[r].get("value", "")))
        wrong_f = sorted(r for r in want & refs if r in fp_of and fp_of[r].strip() and not _same_fp(fp_of[r], b.fps[r].get("fpid", "")))
        metrics["bom"] = {"file": os.path.basename(bom), "refs": len(refs), "missing": sorted(want - refs)[:20],
                          "not_fitted_or_absent": sorted(refs - want)[:20], "other_value": wrong_v[:20], "other_footprint": wrong_f[:20],
                          "compared": [k for k, c in (("value", vcol), ("footprint", fcol)) if c is not None]}
        if want - refs or refs - want or wrong_v or wrong_f:
            eg = next(iter(wrong_v), None)
            fs.append(finding("output_match", "error", f"the BOM {os.path.basename(bom)} differs from the board's fitted parts: "
                              f"{len(want - refs)} missing, {len(refs - want)} not fitted or not on the board, {len(wrong_v)} with another "
                              f"value, {len(wrong_f)} with another footprint"
                              + (f" (e.g. {eg}: '{val_of[eg]}' in the BOM, '{b.fps[eg].get('value', '')}' on the board)" if eg else ""),
                              kind="bom", value=len(want - refs) + len(refs - want) + len(wrong_v) + len(wrong_f), basis="the fabrication files"))
        if vcol is None:
            fs.append(finding("output_match", "warning", f"the BOM {os.path.basename(bom)} has no value column: only references were compared",
                              kind="bom_no_value"))
    elif supplied:
        fs.append(finding("output_match", "info", "no BOM among the files: the BOM was not compared", kind="no_bom"))


# ------------------------------------------------------------------------------------------------
# MF21 (ranking): copper share per layer

def rank_copper(ctx):
    from . import thermal
    b = ctx.b
    inside = thermal._inside(ctx)
    area = float(inside.sum()) or 1.0
    share = [float(((b.raster(l) != 0) & inside).sum()) / area for l in range(len(b.layers))]
    L = len(share)
    rows = [{"layer": b.layers[l], "copper_pct": round(100 * share[l], 1), "thickness_um": round(b.stack.copper[l]["t"] * 1000, 1),
             "mirror": b.layers[L - 1 - l], "difference_pct": round(100 * abs(share[l] - share[L - 1 - l]), 1)} for l in range(L)]
    return {"rule": "copper", "spec": "MF21", "title": "Copper share of each layer and of each pair of layers about the centre",
            "params": {}, "findings": [], "rows": rows,
            "summary": {"largest_pair_difference_pct": max((r["difference_pct"] for r in rows), default=0.0)}}


def _density_html(r, e):
    """The MF26 section of dfm.html."""
    p = r["params"]
    H = ["<h2>Ranking: local copper density and copper thieving (MF26)</h2>"
         f"<p class=mut>Copper share in a {p['window_mm']:g} mm window around each point (grid {p['cell_mm'] * 1000:g} um). No fabricator "
         "in the profile publishes a limit for plating or etch uniformity; isolated features plate thicker than features in dense copper, "
         "and a pair of layers with uneven copper bends the board. Open for thieving: at least "
         f"{p['clear_mm']:g} mm from copper and holes, {p['edge_mm']:g} mm from the edge, {p['keepout_h']:g} dielectric heights (at least "
         f"{p['keepout_min_mm']:g} mm) from the {p['sensitive_nets']} impedance-controlled and fast nets, outside rule areas. 'After' assumes "
         f"{p['dot_mm']:g} mm squares at {p['dot_mm'] + p['gap_mm']:g} mm pitch ({p['fill_pct']:g} % copper) in every open place.</p>",
         "<div class=wrap><table><tr><th>Layer</th><th class=n>share (%)</th><th class=n>local min / p5 / median / max (%)</th>"
         f"<th class=n>below {p['list_below_pct']:g} % (% of board)</th><th class=n>largest empty circle r (mm)</th><th>at x, y</th>"
         "<th class=n>open for thieving (mm2, %)</th><th class=n>local min after (%)</th><th class=n>copper without a net (islands, mm2)</th></tr>"]
    for x in r["rows"]:
        H.append(f"<tr><td>{e(x['layer'])}</td><td class=n>{x['share_pct']}</td><td class=n>{x['local_min_pct']} / {x['local_p5_pct']} / "
                 f"{x['local_median_pct']} / {x['local_max_pct']}</td><td class=n>{x['sparse_area_pct']}</td><td class=n>{x['empty_radius_mm']}</td>"
                 f"<td>{x['empty_x']:.1f}, {x['empty_y']:.1f}</td><td class=n>{x['candidate_mm2']}, {x['candidate_pct']}</td>"
                 f"<td class=n>{x['local_min_after_pct']}</td><td class=n>{x['floating_islands']}, {x['floating_mm2']}</td></tr>")
    H.append("</table></div>")
    if r["pairs"]:
        H.append(f"<p class=mut>Local difference of each pair of layers about the centre of the stack; area where it exceeds "
                 f"{p['pair_list_above_pct']:g} %.</p><div class=wrap><table><tr><th>Layer</th><th>Mirror</th><th class=n>largest difference (%)</th>"
                 "<th>at x, y</th><th class=n>area above (%)</th></tr>")
        for x in r["pairs"]:
            H.append(f"<tr><td>{e(x['layer'])}</td><td>{e(x['mirror'])}</td><td class=n>{x['max_difference_pct']}</td><td>{x['x']:.1f}, {x['y']:.1f}</td>"
                     f"<td class=n>{x['area_above_pct']}</td></tr>")
        H.append("</table></div>")
    if r["isolated"]:
        H.append(f"<p class=mut>Plated features of the outer layers in sparse copper (lowest local share along each net), impedance-controlled "
                 f"and fast nets first ({r['isolated_total']} nets, {len(r['isolated'])} shown).</p><div class=wrap><table><tr><th>Layer</th><th>Net</th>"
                 "<th>Why it matters</th><th class=n>local share (%)</th><th>at x, y</th><th>Feature</th><th class=n>places</th></tr>")
        for x in r["isolated"]:
            H.append(f"<tr><td>{e(x['layer'])}</td><td>{e(x['net'])}</td><td>{e(x['reason'])}</td><td class=n>{x['local_pct']}</td>"
                     f"<td>{x['x']:.2f}, {x['y']:.2f}</td><td>{e(x['kind'])}</td><td class=n>{x['places']}</td></tr>")
        H.append("</table></div>")
    if r["floating"]:
        H.append("<p class=mut>Copper without a net beside impedance-controlled and fast nets. The impedance change is a bound from the 2D "
                 "solver at 1 GHz: a floating strip as wide as the island along the whole line (a row of dots changes it less), and for "
                 "comparison the same strip grounded.</p><div class=wrap><table><tr><th>Layer</th><th>Net</th><th class=n>gap (mm)</th>"
                 "<th class=n>island (mm2)</th><th class=n>track (mm)</th><th class=n>Z0 alone</th><th class=n>floating strip (%)</th>"
                 "<th class=n>grounded strip (%)</th><th>at x, y</th></tr>")
        for x in r["floating"]:
            f_ = lambda k: "" if x.get(k) is None else f"{x[k]:+g}"
            H.append(f"<tr><td>{e(x['layer'])}</td><td>{e(x['net'])}</td><td class=n>{x['gap_mm']}</td><td class=n>{x['island_mm2']}</td>"
                     f"<td class=n>{x['track_mm'] if x['track_mm'] is not None else ''}</td><td class=n>{x.get('z_alone', '')}</td>"
                     f"<td class=n>{f_('dz_floating_pct')}</td><td class=n>{f_('dz_grounded_pct')}</td><td>{x['x']:.2f}, {x['y']:.2f}</td></tr>")
        H.append("</table></div>")
    if r.get("fab_note"):
        H.append(f"<p><b>Draft fabrication note</b> (review before sending): {e(r['fab_note'])}</p>")
    for lay, img in (r.get("images") or {}).items():
        H.append(f"<p><img src='{e(img)}' alt='local copper density and thieving areas, {e(lay)}'></p>")
    return "".join(H)


# ------------------------------------------------------------------------------------------------
JUDGE_KINDS = {
    "observed": ("file", "sha256"),        # defects counted on built boards: the --observed file and its SHA-256
    "assembler": ("document", "date"),     # the assembler's written defect data or limit
    "standard": ("document",),             # a published standard
}


def judge_provenance(cfg, base):
    """`[dfm.judge]` gives a ranking a limit only with a source that can be checked: a table naming its
    kind (observed, assembler or standard) and what the kind requires. A free-text source is refused.
    The source is replaced by a description that findings carry as their basis."""
    check_judge_source(cfg["dfm"]["judge"], "[dfm.judge]", base)


def check_judge_source(j, where, base):
    """The source check of judge_provenance for any `judge` table (`where` names it in the errors). Once checked,
    `source` is the description and `source_table` the table as given; a table checked before is left as it is."""
    from .snapshot import InputError
    limits = [k for k in j if k not in ("source", "source_table")]
    if not limits or "source_table" in j:
        return
    src = j.get("source")
    if not isinstance(src, dict):
        raise InputError(f"{where} needs `source` as a table that can be checked, e.g. "
                         "source = { kind = \"observed\", file = \"defects.toml\", sha256 = \"...\" } "
                         "(kinds: observed: file, sha256; assembler: document, date; standard: document); "
                         f"a free-text source ({src!r}) is not enough to give a ranking a limit")
    kind = src.get("kind")
    if kind not in JUDGE_KINDS:
        raise InputError(f"{where} source kind {kind!r}: one of {', '.join(JUDGE_KINDS)}")
    miss = [k for k in JUDGE_KINDS[kind] if not src.get(k)]
    if miss:
        raise InputError(f"{where} source of kind {kind} needs {', '.join(miss)}")
    if kind == "observed":
        path = src["file"] if os.path.isabs(src["file"]) else os.path.join(base, src["file"])
        if not os.path.exists(path):
            raise InputError(f"{where} source file {path} not found")
        h = hashlib.sha256(open(path, "rb").read()).hexdigest()
        if not h.startswith(str(src["sha256"]).lower()):
            raise InputError(f"{where} source file {path} does not match the SHA-256 given (it is {h[:16]}...)")
        desc = f"observed defects, {os.path.basename(path)} (sha256 {h[:12]})"
    elif kind == "assembler":
        desc = f"assembler: {src['document']}, {src['date']}"
    else:
        desc = f"standard: {src['document']}"
    j["source_table"] = dict(src)
    j["source"] = desc


MIN_DEFECTIVE = 5          # fewer defective parts than this: no order score is given


def score_observed(path, rankings, boot=1000):
    """How well each ranking orders the parts by their observed defect rate (defects / boards built):
    the share of (defective, sound) pairs it puts in the right order, each defective part weighted by
    its rate (0.5 = chance, 1 = every defective part above every sound one; a part that failed on 9
    of 10 boards counts nine times one that failed once), with a bootstrap 95 % interval over the
    parts and the counts it rests on. Each part's rate is listed. The file must say how many boards
    were built; below MIN_DEFECTIVE defective parts a ranking gets no score ("insufficient data")."""
    data = tomllib.loads(open(path, "rb").read().decode())
    obs = data.get("defect", [])
    built = data.get("boards_built")
    out = {"file": os.path.abspath(path), "defects": len(obs), "boards_built": built, "scores": []}
    if not isinstance(built, int) or built < 1:
        out["error"] = "the file must give boards_built (the number of boards assembled) as a positive integer"
        return out
    kinds = {}
    for d in obs:
        kinds.setdefault(str(d.get("kind", "any")).lower(), {})[d.get("ref")] = int(d.get("count", 1))
    out["defect_count"] = sum(sum(v.values()) for v in kinds.values())
    cols = []
    if "chips" in rankings:
        base = {}
        for x in rankings["chips"]["rows"]:
            for ref in x["refs"]:
                base[ref] = x
        cols.append(("chips: time between the joints", {r: x["dt_s"] for r, x in base.items()}))
        cols.append(("chips: copper leaving the pads, ratio", {r: max(q["entry_mm"] for q in x["pads"]) / max(min(q["entry_mm"] for q in x["pads"]), 0.1)
                                                              for r, x in base.items()}))
        cols.append(("chips: via into a plane at one pad only", {r: float(bool(x["pads"][0]["plane_vias"]) != bool(x["pads"][1]["plane_vias"]))
                                                                for r, x in base.items()}))
        cols.append(("chips: toe of the pads", {r: x["land"]["toe_mm"] for r, x in base.items()}))
    if "reflow" in rankings:
        cols.append(("reflow: below the median peak", {x["ref"]: -x["d_peak_c"] for x in rankings["reflow"]["rows"]}))
    rng = np.random.default_rng(0)

    def auc(pos, w, neg):
        """Rate-weighted share of (defective, sound) pairs in the right order."""
        right = (pos[:, None] > neg[None, :]).sum(axis=1) + 0.5 * (pos[:, None] == neg[None, :]).sum(axis=1)
        return float((w * right).sum() / (w.sum() * len(neg)))
    over = [r for refs in kinds.values() for r, c in refs.items() if c > built]
    if over:
        out["error"] = f"more defects than boards built for {', '.join(sorted(set(over))[:5])}: count is defects of that part over all boards"
        return out
    out["rates"] = {kind: {r: round(c / built, 4) for r, c in sorted(refs.items(), key=lambda kv: -kv[1])} for kind, refs in kinds.items()}
    for kind, refs in kinds.items():
        for name, score in cols:
            have = [r for r in refs if r in score]
            pos = np.array([score[r] for r in have])
            w = np.array([refs[r] / built for r in have])
            neg = np.array([v for r, v in score.items() if r not in refs])
            if not len(pos) or not len(neg):
                continue
            row = {"kind": kind, "ranking": name, "defective_ranked": len(pos), "sound": len(neg), "boards_built": built,
                   "defects": sum(refs[r] for r in have), "weighting": "each defective part by its defect rate (count / boards built)"}
            if len(pos) < MIN_DEFECTIVE:
                row.update(order=None, note=f"insufficient data: {len(pos)} defective parts, at least {MIN_DEFECTIVE} needed")
            else:
                bs = []
                for _ in range(boot):
                    i = rng.integers(0, len(pos), len(pos))
                    bs.append(auc(pos[i], w[i], rng.choice(neg, len(neg))))
                row.update(order=round(auc(pos, w, neg), 2), ci95=[round(float(np.percentile(bs, 2.5)), 2), round(float(np.percentile(bs, 97.5)), 2)])
            out["scores"].append(row)
    return out


def _ensure_validation(cache, log):
    from . import etch, reflow, validate
    for solver, mod in (("etch", etch), ("reflow", reflow)):
        if validate.status(cache, solver) != "validated":
            validate.register(cache, solver, mod.validation_cases())
            log(f"  measurement and solver cases, {solver}: {'pass' if validate.status(cache, solver) == 'validated' else 'FAIL'}")


def run(board, cfg_path=None, fab=None, checks=None, out_dir=None, waivers=None, json_out=None, markers=True, log=print, cross=True,
        gerbers=None, observed=None):
    from . import etch, evaluate, reflow, report as report_mod, run as runmod, validate
    t0 = time.time()
    b, cfg, ctx = runmod.load(board, cfg_path)
    b.label_nonet_pads()                 # copper without a net (fiducials, mounting pads) is copper too
    ctx.__init__(b, cfg)
    if fab:
        cfg.data["dfm"]["fab"] = fab
    gerbers = gerbers or cfg["dfm"]["gerbers"] or None
    fabr = fab_mod.resolve(fab_mod.load(cfg["dfm"]["fab"]), b, cfg)
    judge_provenance(cfg, os.path.dirname(cfg.path) if cfg.path else os.getcwd())
    # the board read a second time by an independent parser: a disagreement means the input is not known
    xchk = None
    if cross and b.snap.get("reader") == "kicad-monkey":
        from . import snapshot as snap_mod
        xchk = snap_mod.cross_check(b.snap, runmod.CACHE)
        if xchk.get("error"):
            log(f"cross-check ({xchk['reader']}) could not run: {xchk['error']}; the board is read once")
        else:
            log(f"cross-check ({xchk['reader']}): {sum(xchk['compared'].values())} items compared, {xchk['n_problems']} differences")
    want = list(GROUPS) if not checks else [c.strip().lower() for c in checks]
    unknown = [c for c in want if c not in GROUPS]
    if unknown:
        raise ValueError(f"unknown dfm checks {unknown}; choose from {', '.join(GROUPS)}")
    od = out_dir or os.path.join(runmod.RUNS, f"{b.name}_{b.sha[:8]}", "dfm")
    os.makedirs(od, exist_ok=True)
    log(f"openpcbsi dfm: {b.path}")
    log(f"  sha256 {b.sha[:16]}  {len(b.layers)} layers  fabricator profile {fabr.name} ({os.path.basename(fabr.path)}, read {fabr.retrieved})")
    _ensure_validation(runmod.CACHE, log)
    verified = {s: validate.status(runmod.CACHE, s) == "validated" for s in ("etch", "reflow")}
    res_hi = b.grid().res / max(1, int(cfg["dfm"]["acid"]["hires_div"]))
    bga, bga_refs = bga_field(ctx)
    g = b.grid()
    in_bga = lambda x, y: bool(g.sample(bga, [x], [y])[0])
    rules, ranks, took = {}, {}, {}
    exposure = {}

    def timed(name, fn):
        t = time.time()
        out = fn()
        took[name] = round(time.time() - t, 1)
        return out

    if "audit" in want:
        log("MF19 KiCad's rules against the fabricator's:")
        rules["rule_audit"] = timed("audit", lambda: rule_audit(ctx, fabr, measured={n for g_ in want for n in GROUPS[g_]}))
        for r in rules["rule_audit"]["rows"]:
            log(f"  {r['rule']:28s} KiCad {r['kicad_mm']}  {fabr.name} {' / '.join(f'{v:g}' for v in r['fab'].values())}  {r['verdict']}")
    if "service" in want:
        log(f"MF22 the service ({fabr.service_name or fabr.name}, IPC class {fabr.ipc_class}):")
        rules["service"] = timed("service", lambda: rule_service(ctx, fabr))
        log(f"  {rules['service']['metrics']}; {len(rules['service']['findings'])} findings")
    if "copper" in want:
        log(f"MF3/MF12/MF2/MF1 copper: widths, spacing, same-net gaps, acute corners (measured at {res_hi * 1000:g} um):")
        rules["fab_track"] = timed("track", lambda: rule_fab_track(ctx, fabr, bga))
        o = timed("copper", lambda: etch.run(ctx, fabr, in_bga, log=log))
        for k in ("fab_space", "same_net_gap"):
            rules[k] = dict(o[k], checked=len(b.tracks["w"]) + len(b.pads))
        ranks["acid_trap"] = o["acid_trap"]
        j = cfg["dfm"]["judge"]
        if j.get("source") and j.get("acute_deg") is not None:
            for x in o["acid_trap"]["rows"]:
                if x["track_mm"] is not None and x["track_mm"] <= j.get("acute_track_mm", 1e9) and x["angle_deg"] < j["acute_deg"]:
                    o["acid_trap"]["findings"].append(finding(
                        "acid_trap", "warning", f"corner of {x['angle_deg']:.0f} deg on a {x['track_mm']:g} mm track, sharper than "
                        f"{j['acute_deg']:g} deg (board config: {j['source']})", x["net"], x["layer"], x["x"], x["y"], value=x["angle_deg"],
                        limit=j["acute_deg"], unit="deg", basis=f"board config: {j['source']}"))
        ranks["copper"] = rank_copper(ctx)
        from . import thieving
        log("MF26 local copper density and thieving:")
        ranks["copper_density"] = timed("density", lambda: thieving.rank(ctx, fabr, od, log=log))
        s_ = ranks["copper_density"]["summary"]
        log(f"  lowest local share {s_['lowest_local_pct']} %, largest pair difference {s_['largest_pair_difference_pct']} %, "
            f"largest empty circle r {s_['largest_empty_radius_mm']} mm; {s_['isolated_sensitive']} controlled nets in sparse copper, "
            f"{s_['floating_near_sensitive']} places of copper without a net beside them")
    if "drill" in want:
        log("MF13 holes:")
        rules["fab_drill"] = timed("drill", lambda: rule_fab_drill(ctx, fabr))
        log(f"  {rules['fab_drill']['checked']} holes, {len(rules['fab_drill']['findings'])} findings; {rules['fab_drill']['metrics'].get('board')}")
    if "mask" in want:
        log("MF4/MF5/MF14 solder mask and vias at pads:")
        rules["mask_web"] = timed("mask_web", lambda: rule_mask_web(ctx, fabr))
        rules["mask_exposed"], exposure = timed("mask_exposed", lambda: rule_mask_exposed(ctx, fabr, res_hi))
        rules["via_pad"] = timed("via_pad", lambda: rule_via_pad(ctx, fabr))
        log(f"  {rules['mask_web']['checked']} openings: {len(rules['mask_web']['findings'])} web, {len(rules['mask_exposed']['findings'])} exposure, "
            f"{len(rules['via_pad']['findings'])} via findings (vias {rules['via_pad']['params']['via_cover']})")
    if "paste" in want:
        log("MF15 stencil apertures:")
        rules["paste"] = timed("paste", lambda: rule_paste(ctx, fabr))
        log(f"  {rules['paste']['metrics'].get('stencil') or rules['paste']['params'].get('stencil_source') or 'no paste apertures'}")
    if "silk" in want:
        log("MF23 silkscreen:")
        rules["silk"] = timed("silk", lambda: rule_silk(ctx, fabr))
        log(f"  {rules['silk']['checked']} items, {len(rules['silk']['findings'])} findings")
    if "parts" in want:
        log("MF16/MF17/MF24/MF18/MF25 parts:")
        rules["footprint"] = timed("footprint", lambda: rule_footprint(ctx, fabr))
        rules["part_spacing"] = timed("part_spacing", lambda: rule_part_spacing(ctx, fabr))
        rules["part_edge"] = timed("part_edge", lambda: rule_part_edge(ctx, fabr))
        rules["assembly"] = timed("assembly", lambda: rule_assembly(ctx, fabr))
        ranks["thermal_relief"] = timed("thermal", lambda: rank_thermal(ctx, fabr))
        log(f"  {rules['footprint']['checked']} chip land patterns, {rules['part_spacing']['checked']} part pairs, "
            f"{rules['assembly']['metrics']['board']}")
    if "output" in want:
        log(f"MF20 the files that are sent ({'supplied: ' + gerbers if gerbers else 'plotted now'}):")
        rules["output_match"] = timed("output", lambda: rule_output(ctx, fabr, od, gerbers, log))
        for part, m in rules["output_match"]["metrics"].items():
            log(f"  {'KiCad plot against the reader' if part == 'plotted' else 'files to send'}: differences: "
                + (", ".join(f"{k} {v['differences']}" for k, v in m.items() if isinstance(v, dict) and v.get("differences")) or "none")
                + (f"; holes {m['holes']}" if "holes" in m else ""))
    internal = None
    if "reflow" in want or "chips" in want:
        log("MF7 reflow ranking (model):")
        rb = timed("reflow", lambda: reflow.board(ctx, fabr, od, log=log))
        internal = rb.pop("_internal")
        if "reflow" in want:
            ranks["reflow"] = rb
    if "chips" in want:
        log("MF8 chip ranking (model):")
        ranks["chips"] = timed("chips", lambda: reflow.chips(ctx, fabr, internal, exposure, log=log))
    internal = None
    # ---- findings in the G19 model
    findings = []
    for name in ORDER:
        r = rules.get(name) or ranks.get(name)
        if not r:
            continue
        tier = "ranking" if name in RANKINGS else "rule"
        for f in r.get("findings", []):
            e = evaluate._f(name, "MF", REQ[name], evaluate.SEV.get(f.get("severity"), "info"), f.get("msg", ""),
                            [f.get("net"), f.get("aggressor")], [f.get("part")], f.get("layer") or None, f.get("x"), f.get("y"),
                            f.get("value"), f.get("limit"), f.get("unit"), extra=f.get("kind"))
            e.update(tier=tier, basis=f.get("basis") or ("geometry" if tier == "rule" else ""), field=f.get("field") or "",
                     kind=f.get("kind") or "")
            # a limit whose reading the profile had to interpret (the fabricator does not say what the
            # figure measures) can warn, never fail
            if e["severity"] == "fail" and "reading interpreted" in e["basis"]:
                e["severity"] = "warn"
                e["capped"] = "a fail on a limit whose reading is interpreted, not stated, is a warning"
            if e["severity"] in ("fail", "warn"):
                e["hint"] = evaluate.hint(name, f)
            findings.append(e)
    seen = {}
    for f in findings:
        n = seen.get(f["id"], 0)
        seen[f["id"]] = n + 1
        if n:
            f["id"] = f"{f['id']}.{n}"
    ws, whash = evaluate.load_waivers(waivers)
    wstat = evaluate.apply_waivers(findings, ws)
    # ---- scorecard
    judge = cfg["dfm"]["judge"]
    per = []
    for name in ORDER:
        grp = next(k for k, v in GROUPS.items() if name in v)
        r = rules.get(name) or ranks.get(name)
        fs = [f for f in findings if f["check"] == name]
        c = {"check": name, "requirement": REQ[name], "tier": "ranking" if name in RANKINGS else "rule",
             "fail": sum(1 for f in fs if f["severity"] == "fail" and not f["waived"]),
             "warn": sum(1 for f in fs if f["severity"] == "warn" and not f["waived"]),
             "info": sum(1 for f in fs if f["severity"] == "info" and not f["waived"]),
             "waived": sum(1 for f in fs if f["waived"]), "seconds": took.get(grp)}
        if r is None:
            c.update(status="not run", note="not selected (--checks)" if grp not in want else "")
        elif name in RANKINGS:
            n = len(r.get("rows", []))
            judged = bool(judge.get("source")) and name in ("reflow", "chips", "acid_trap", "copper_density")
            c["status"] = "warn" if c["warn"] else ("ranked" if n else "nothing to rank")
            c["note"] = (f"{n} rows; " if n else "") + (f"judged with limits from the board config ({judge['source']})" if judged and c["warn"]
                                                       else "not judged: no published limit, not compared with fabricated boards")
            if name in ("reflow", "chips") and not verified["reflow"]:
                c["note"] += "; SOLVER CASES FAIL"
        else:
            c["status"] = ("fail" if c["fail"] else "could not check" if r.get("unchecked") else "warn" if c["warn"] else
                           ("pass with assumptions" if r.get("assumption") else "pass") if r.get("checked") else "nothing to check")
            c["note"] = r.get("unchecked") or r.get("note") or (f"{r.get('checked')} items" if r.get("checked") else "")
            if name in ("fab_space", "same_net_gap") and not verified["etch"]:
                c["status"], c["note"] = "could not check", "the measurement cases fail"
        per.append(c)
    live = [f for f in findings if not f["waived"]]
    counts = {s: sum(1 for f in live if f["severity"] == s) for s in ("fail", "warn", "info")}
    counts["waived"] = sum(1 for f in findings if f["waived"])
    code = 2 if counts["fail"] else (1 if counts["warn"] and cfg.data.get("evaluate", {}).get("warnings_exit", True) else 0)
    status = "fail" if counts["fail"] else "warn" if counts["warn"] else "pass"
    # order options the verdict relies on without the board config stating them
    ran = {c["check"] for c in per if c["status"] not in ("not run",)}
    assumptions = [{"check": n, "assumption": r["assumption"]} for n, r in rules.items() if r.get("assumption") and n in ran]
    if status == "pass" and assumptions:
        status = "pass with assumptions"
        code = EXIT_ASSUMED
    checklist = order_checklist(ctx, fabr, rules)
    # a rule that ran and could not check leaves the verdict open: no pass or warn stands on it
    blocked = [c for c in per if c["tier"] == "rule" and c["status"] == "could not check"]
    if blocked and status != "fail":
        status, code = "could not check", 3
        log(f"could not check: {', '.join(c['check'] + ' (' + str(c['note']) + ')' for c in blocked)}")
    if xchk and xchk["n_problems"]:
        status, code = "could not check", 3
        log(f"the two readings of the board differ ({xchk['n_problems']}): the review cannot rely on its input; e.g. {xchk['problems'][0]}")
    obs = None
    if observed:
        obs = score_observed(observed, ranks)
        if obs.get("error"):
            log(f"observed defects: {os.path.basename(observed)}: {obs['error']}")
        else:
            log(f"observed defects ({obs['defects']} parts, {obs['boards_built']} boards built, in {os.path.basename(observed)}): how each "
                f"ranking orders them (0.5 = chance, 1 = perfect)")
        for sc in obs["scores"]:
            val = f"{sc['order']:.2f} (95 % {sc['ci95'][0]:.2f} to {sc['ci95'][1]:.2f})" if sc["order"] is not None else sc["note"]
            log(f"  {sc['kind']:12s} {sc['ranking']:42s} {val}  ({sc['defective_ranked']} defective, {sc['sound']} sound)")
    rep = {"checks": {"drc": [r for r in list(rules.values()) + list(ranks.values())]}}
    images = {}
    try:
        images = report_mod.layer_images(rep, b, ctx, od)
    except Exception as e:
        log(f"layer images not written: {e}")
    marker = None
    if markers:
        try:
            marker, n = report_mod.marker_board(rep, b.path, od)
            log(f"marker board: {os.path.join(od, marker)} ({n} markers on User.9)")
        except Exception as e:
            log(f"marker board not written: {e}")
    unjudged = fabr.not_judged()
    ev = {"schema": SCHEMA, "tool": "openpcbsi", "version": __import__("openpcbsi").__version__,
          "date": datetime.datetime.now().isoformat(timespec="seconds"), "board": b.path, "board_sha256": b.sha,
          "kicad": b.snap.get("kicad"), "config": cfg.path or "detected from the board", "config_hash": cfg.hash(),
          "fab": fabr.describe(), "limits_not_judged": unjudged if not checks else None,
          "waivers_file": os.path.abspath(waivers) if waivers else None, "waivers_hash": whash,
          "solver_versions": {k: validate.SOLVER_VERSIONS[k] for k in ("etch", "reflow", "thermal")}, "cases_pass": verified,
          "reader": {"primary": b.snap.get("reader") or "pcbnew", "kicad": b.snap.get("kicad"), "cross_check": xchk},
          "exit_code": code, "status": status, "assumptions": assumptions, "order_checklist": checklist, "checks": per, "waivers": wstat, "counts": counts, "findings": findings,
          "rules": list(rules.values()), "rankings": list(ranks.values()), "bga_fields": bga_refs, "not_checked": NOT_CHECKED,
          "observed": obs, "judge": judge or None, "images": images, "marker_board": marker, "seconds": round(time.time() - t0, 1)}
    path = os.path.join(od, "dfm.json")
    from .paths import portable
    for pth in [path] + ([json_out] if json_out else []):
        with open(pth, "w") as fh:
            json.dump(portable(json.loads(json.dumps(ev, default=runmod._jd)), os.path.dirname(os.path.abspath(pth))), fh, indent=1)
    write_html(portable(json.loads(json.dumps(ev, default=runmod._jd)), od), os.path.join(od, "dfm.html"))
    log("")
    log(f"rules ({fabr.name} profile; these give the verdict):")
    for c in per:
        if c["tier"] == "rule":
            log(f"  {c['status']:16s} {c['requirement']:5s} {c['check']:13s} fail {c['fail']:3d}  warn {c['warn']:3d}  info {c['info']:3d}"
                + (f"  waived {c['waived']}" if c["waived"] else "") + (f"   {c['note']}" if c["note"] else ""))
    log("rankings (models and measurements without a published limit; not part of the verdict):")
    for c in per:
        if c["tier"] == "ranking":
            log(f"  {c['status']:16s} {c['requirement']:5s} {c['check']:13s} {c['note']}")
    for a in assumptions:
        log(f"assumed ({a['check']}): {a['assumption']}")
    if checklist:
        log("order checklist:")
        for c in checklist:
            log(f"  {c['item']}: {c['state']}")
    log(f"verdict of the rules: {status}  ({counts['fail']} fail, {counts['warn']} warn, {counts['info']} info, {counts['waived']} waived)")
    log(f"dfm:  {path}")
    log(f"html: {os.path.join(od, 'dfm.html')}")
    log(f"exit code {code}  ({ev['seconds']} s)")
    return code, ev


# ------------------------------------------------------------------------------------------------
def write_html(ev, path):
    from .evaluate import CSS
    e = html.escape
    st = lambda s: f'<span class="{ {"could not check": "unvalidated", "ranked": "mut", "nothing to rank": "mut"}.get(s, s.replace(" ", ""))}">{e(s)}</span>'
    num = lambda v, d=2: "" if v is None else f"{v:.{d}f}"
    fabd = ev["fab"]
    rules = {r["rule"]: r for r in ev["rules"]}
    ranks = {r["rule"]: r for r in ev["rankings"]}
    H = [f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
         f"<title>openpcbsi dfm</title><style>{CSS} img{{max-width:100%;height:auto}} .wrap{{overflow-x:auto}}</style></head><body>"]
    H.append(f"<h1>Manufacturing review: {e(os.path.basename(ev['board']))} &mdash; rules {st(ev['status'])}</h1>")
    H.append(f"<p class=mut>{e(ev['board'])}<br>sha256 {e(ev['board_sha256'][:16])} · config {e(str(ev['config']))} · "
             f"fabricator profile {e(fabd['name'])} (read {e(str(fabd['retrieved']))}, hash {e(str(fabd['profile_hash']))}) · "
             f"{e(ev['date'])} · exit code {ev['exit_code']} · {ev['seconds']} s</p>")
    rd = ev.get("reader") or {}
    xc = rd.get("cross_check")
    H.append(f"<p class=mut>Board read by {e(str(rd.get('kicad') or rd.get('primary')))}"
             + (f"; the second reading ({e(xc['reader'])}) could not run: {e(xc['error'])}" if xc and xc.get("error") else
                f"; read again by {e(xc['reader'])}: {sum(xc['compared'].values())} items compared, "
                f"{'no difference' if not xc['n_problems'] else str(xc['n_problems']) + ' differences (the review cannot rely on its input)'}; "
                f"not cross-checked: {e(', '.join(xc['not_cross_checked']))}" if xc else "; not read a second time") + "</p>")
    H.append("<p>This is a review of the layout against published limits, not a sign-off. The <b>rules</b> judge drawn geometry against a "
             "limit that the fabricator publishes, that an industry standard gives or that the board config sets; they alone give the verdict "
             "and the exit code. The <b>rankings</b> order places on this board by a measurement or a model that no published limit covers and "
             "that has not been compared with fabricated boards; they never pass or fail.</p>")
    H.append("<h2>Rules</h2><div class=wrap><table><tr><th>Req.</th><th>Check</th><th>Status</th><th class=n>fail</th><th class=n>warn</th>"
             "<th class=n>info</th><th class=n>waived</th><th>Note</th></tr>")
    for c in ev["checks"]:
        if c["tier"] == "rule":
            H.append(f"<tr><td>{e(c['requirement'])}</td><td>{e(c['check'])}</td><td>{st(c['status'])}</td><td class=n>{c['fail']}</td>"
                     f"<td class=n>{c['warn']}</td><td class=n>{c['info']}</td><td class=n>{c['waived']}</td><td class=mut>{e(str(c.get('note') or ''))}</td></tr>")
    H.append("</table></div><h2>Rankings</h2><div class=wrap><table><tr><th>Req.</th><th>Ranking</th><th>Status</th><th>Note</th></tr>")
    for c in ev["checks"]:
        if c["tier"] == "ranking":
            H.append(f"<tr><td>{e(c['requirement'])}</td><td>{e(c['check'])}</td><td>{st(c['status'])}</td><td class=mut>{e(str(c.get('note') or ''))}</td></tr>")
    H.append("</table></div>")
    if ev.get("assumptions"):
        H.append("<h2>Assumed, not stated</h2><p>The verdict relies on these order options, which the board config does not state:</p><ul>"
                 + "".join(f"<li>{e(a['assumption'])} <span class=mut>({e(a['check'])})</span></li>" for a in ev["assumptions"]) + "</ul>")
    if ev.get("order_checklist"):
        H.append("<h2>Order checklist</h2><p>State these in the order; otherwise the fabricator chooses.</p><div class=wrap><table>"
                 "<tr><th>Item</th><th>What the order needs</th><th>Source</th></tr>"
                 + "".join(f"<tr><td>{e(c['item'])}</td><td>{e(c['state'])}</td><td class=mut>{e(c['basis'])}</td></tr>" for c in ev["order_checklist"])
                 + "</table></div>")
    H.append("<h2>Not checked</h2><ul>" + "".join(f"<li>{e(x)}</li>" for x in ev["not_checked"]) + "</ul>")
    rank = {"fail": 0, "warn": 1}
    live = sorted((f for f in ev["findings"] if f["severity"] in rank),
                  key=lambda f: (bool(f["waived"]), rank[f["severity"]], f["requirement"], f["check"]))
    H.append(f"<h2>Findings: fail and warn ({len(live)})</h2><div class=wrap><table><tr><th>ID</th><th>Sev.</th><th>Check</th><th>Reason</th>"
             "<th>Limit from</th><th>Nets / refs</th><th>Layer</th><th>x, y (mm)</th><th>Note</th></tr>")
    for f in live[:2000]:
        note = "waived: " + f["waived"]["reason"] if f["waived"] else (f.get("field") and "in a " + f["field"] + " field" or "")
        xy = f"{f['x']:.2f}, {f['y']:.2f}" if f["x"] is not None and f["y"] is not None else ""
        H.append(f"<tr><td><code>{e(f['id'])}</code></td><td>{st(f['severity'])}</td><td>{e(f['check'])} <span class=mut>{e(f['requirement'])}</span></td>"
                 f"<td>{e(f['reason'])}</td><td class=mut>{e(f.get('basis') or '')}</td><td>{e(', '.join(f['nets'] + f['refs']))}</td>"
                 f"<td>{e(f['layer'] or '')}</td><td>{xy}</td><td class=mut>{e(note)}</td></tr>")
    H.append("</table></div>")
    r = rules.get("rule_audit")
    if r and r.get("rows"):
        H.append("<h2>KiCad's design rules against the fabricator's (MF19)</h2><p class=mut>A clean KiCad DRC shows that the board meets "
                 "the rules below, in the left column. Where they are looser than the fabricator's, it shows nothing about the fabricator's "
                 "limit; the last column names the check here that measures it.</p><div class=wrap><table><tr><th>KiCad rule</th>"
                 "<th class=n>KiCad (mm)</th><th class=n>fabricator (mm)</th><th>DRC test</th><th>Verdict</th><th>Measured by</th></tr>")
        for x in r["rows"]:
            H.append(f"<tr><td><code>{e(x['rule'])}</code></td><td class=n>{e(str(x['kicad_mm']))}</td><td class=n>{e(' / '.join(f'{v:g}' for v in x['fab'].values()))}</td>"
                     f"<td>{e(str(x['drc_test'] or ''))} {e(str(x['severity'] or ''))}</td><td>{e(x['verdict'])}</td><td>{e(x['measured_by'])}</td></tr>")
        H.append("</table></div>")
    r = rules.get("output_match")
    if r:
        p = r["params"]
        H.append(f"<h2>The files that are sent (MF20)</h2><p class=mut>Files: {e(str(p.get('files')))} ({e(str(p.get('source')))}). "
                 f"The board is also plotted by KiCad now and compared with what the reader read (the run-time check of the reader on "
                 f"pads, mask, paste and outline). Compared at {p.get('resolution_mm')} mm; detects {e(str(p.get('detects')))}. What the "
                 f"fabricator's CAM does with the files is not visible here.</p>")
        for part, title in (("plotted", "KiCad's plot against the reader"), ("sent", "The files to send against the board")):
            M = r["metrics"].get(part)
            if not M:
                continue
            H.append(f"<h3>{e(title)}</h3><div class=wrap><table><tr><th>Layer</th><th>File</th><th class=n>in the file (mm2)</th>"
                     f"<th class=n>checked (mm2)</th><th class=n>differences</th></tr>")
            for k, m in M.items():
                if isinstance(m, dict) and "file_mm2" in m:
                    H.append(f"<tr><td>{e(k)}</td><td>{e(m['file'])}</td><td class=n>{m['file_mm2']}</td><td class=n>{m['checked_mm2']}</td>"
                             f"<td class=n>{m['differences']}</td></tr>")
            H.append("</table></div>")
            if "holes" in M:
                H.append(f"<p class=mut>Holes: {e(json.dumps(M['holes']))}</p>")
            feat = M.get("features") or {}
            if feat:
                H.append("<p>Feature by feature (1 um):</p><div class=wrap><table><tr><th>Layer</th><th>Compared</th></tr>"
                         + "".join(f"<tr><td>{e(k)}</td><td class=mut>{e(json.dumps(v))}</td></tr>" for k, v in feat.items()) + "</table></div>")
            for k in ("outline", "placement", "bom"):
                if k in M:
                    H.append(f"<p class=mut>{k.title()}: {e(json.dumps(M[k]))}</p>")
    H.append("<h2>Limits used</h2><div class=wrap><table><tr><th>Limit</th><th>Value</th><th>Origin</th><th>Measures</th><th>Certainty</th>"
             "<th>Judged by</th><th>The page's words</th><th>Note</th></tr>")
    for l in fabd["limits"]:
        v = l["value"] if not isinstance(l["value"], dict) else "table"
        src_ = e(l["source"]) if not l.get("url") else f"<a href='{e(l['url'])}'>{e(l['source'])}</a>"
        judged = ", ".join(l.get("judged_by") or []) or ({"order": "order checklist", "input": "input", "record": "recorded"}.get(l.get("use"), "no"))
        H.append(f"<tr><td><code>{e(l['key'])}</code></td><td>{e(str(v))}</td><td>{src_}</td><td>{e((l.get('measurand') or '').replace('_', ' '))}</td>"
                 f"<td>{e(l.get('certainty') or '')}</td><td>{e(judged)}</td><td class=mut>{e(l.get('quote') or '')}</td>"
                 f"<td class=mut>{e((l.get('note') or '') + ('; pages disagree: ' + l['conflict'] if l.get('conflict') else ''))}</td></tr>")
    H.append("</table></div><p class=mut>published: on the fabricator's pages ("
             + ", ".join(f"<a href='{e(u)}'>{e(u)}</a>" for u in fabd["sources"])
             + "); standard: an industry standard; assumed: neither, used by the rankings only; config: set in the board config.</p>")
    for n in fabd["notes"]:
        H.append(f"<p class=mut>{e(n)}</p>")
    r = ranks.get("acid_trap")
    if r:
        p, s = r["params"], r["summary"]
        H.append("<h2>Ranking: acute corners in copper of one net (MF1)</h2>"
                 f"<p class=mut>Corners with an opening angle below {p['listed_below_deg']:g} deg ({p['acute_deg']:g} deg less the measurement "
                 f"margin). This is the drafting rule of thumb about acute angles; no fabricator in the profile publishes a limit for it and "
                 f"nothing here models etching. {s['on_track']} corners are formed by a track and are listed thinnest track first, since a "
                 f"thin track has the least copper to lose; {s['wide_copper']} lie between pads and pour copper only and are not listed.</p>"
                 "<div class=wrap><table><tr><th>Layer</th><th>x, y (mm)</th><th>Net</th><th class=n>angle (deg)</th><th class=n>track (mm)</th><th>BGA field</th></tr>")
        for x in [x for x in r["rows"] if x["track_mm"] is not None][:40]:
            H.append(f"<tr><td>{e(x['layer'])}</td><td>{x['x']:.2f}, {x['y']:.2f}</td><td>{e(x['net'])}</td><td class=n>{x['angle_deg']:.0f}</td>"
                     f"<td class=n>{x['track_mm']:g}</td><td>{'yes' if x['bga'] else ''}</td></tr>")
        H.append("</table></div>")
    r = ranks.get("copper")
    if r:
        H.append("<h2>Ranking: copper share by layer (MF21)</h2><p class=mut>No limit is published for copper balance; an uneven pair of "
                 "layers about the centre of the stack is a known cause of bow and twist.</p><div class=wrap><table><tr><th>Layer</th>"
                 "<th class=n>copper (%)</th><th class=n>thickness (um)</th><th>mirror layer</th><th class=n>difference (%)</th></tr>")
        for x in r["rows"]:
            H.append(f"<tr><td>{e(x['layer'])}</td><td class=n>{x['copper_pct']}</td><td class=n>{x['thickness_um']}</td><td>{e(x['mirror'])}</td>"
                     f"<td class=n>{x['difference_pct']}</td></tr>")
        H.append("</table></div>")
    r = ranks.get("copper_density")
    if r:
        H.append(_density_html(r, e))
    r = ranks.get("reflow")
    if r and r["rows"]:
        p, s = r["params"], r["summary"]
        H.append("<h2>Ranking: reflow, how far each part's peak lies from the board median (MF7, model)</h2>"
                 f"<p class=mut>Generic oven profile (air by zone: {e(', '.join(f'{z:g}' for z in p['zones_c']))} C for {p['zone_s']:g} s each), "
                 f"spike zones shifted {p['shift_c']:+g} C so that the median peak is {s['median_peak_c']:g} C ({e(p['target_source'])}). The "
                 f"absolute peak is therefore an input; only the differences are a result. Film coefficient {p['h_top']:g} W/m2K "
                 f"({e(p['h_source'])}), belt {p['belt_mm_s']:g} mm/s along {e(p['travel'])}. The range is over {len(p['variants'])} model "
                 f"variants ({e(', '.join(p['variants'][1:]))}). {s['assumed_bodies']} of {s['parts']} part bodies are an assumed block. "
                 f"Spread over the parts: {s['spread_c']:g} C (range {s['spread_range_c'][0]:g} to {s['spread_range_c'][1]:g} C). "
                 f"A part is as warm as the board under it: a temperature difference inside a part is not modelled.</p>")
        if r.get("image"):
            H.append(f"<p><img src='{e(r['image'])}' alt='modelled peak temperature'></p>")
        rows = r["rows"]
        show = rows[:12] + ([None] if len(rows) > 18 else []) + (rows[-6:] if len(rows) > 18 else rows[12:])
        H.append("<div class=wrap><table><tr><th>Part</th><th>Side</th><th class=n>from the median (C)</th><th>sensitivity to parameters (C)</th>"
                 "<th class=n>lag (s)</th><th class=n>under the part (C)</th><th>Body</th></tr>")
        for x in show:
            if x is None:
                H.append(f"<tr><td colspan=7 class=mut>... {len(rows) - 18} parts between ...</td></tr>")
                continue
            H.append(f"<tr><td>{e(x['ref'])}</td><td>{x['side']}</td><td class=n>{x['d_peak_c']:+.1f}</td>"
                     f"<td>{x['d_range_c'][0]:+.1f} to {x['d_range_c'][1]:+.1f}</td>"
                     f"<td class=n>{x['lag_s']:.0f}</td><td class=n>{num(x.get('within_c'), 1)}</td><td class=mut>{e(x['body'])}</td></tr>")
        H.append("</table></div><p class=mut>The 12 coldest and 6 hottest parts; all parts are in dfm.json.</p>")
    r = ranks.get("chips")
    if r and r["rows"]:
        p = r["params"]
        H.append("<h2>Ranking: chips, time between the two joints melting (MF8, model)</h2>"
                 "<p class=mut>Timing is one input to tombstoning; the wetting forces (pad geometry, paste volume and offset, placement, "
                 "alloy) are not modelled, so the land geometry is listed beside it. <i>dt</i> is the difference of the two joints' lag "
                 "times plus the belt term (the belt carries one pad into each zone first) for the direction the board travels; when "
                 f"that is not stated ([reflow] travel: {e(str(p.get('travel', '')))}), dt excludes the belt term and the range covers the "
                 "four directions. <i>range</i> is over the assumed paste conductance (x 0.5, x 2), the film coefficient (x 0.6, x 1.6) and "
                 "a window twice as large, and the belt term: its sensitivity to these, not an error bar. <i>check</i>: the same window "
                 f"marched through the oven of the board run, against the lag difference plus that direction's belt term (the first "
                 f"{p['detail']} layouts). Parts with the same layout and result share a row. The window's edge follows the "
                 f"{e(p['edge'])}.</p><div class=wrap><table><tr><th>Parts</th><th>Package</th><th class=n>dt (s)</th>"
                 "<th>range (s)</th><th>rank range</th><th class=n>belt, largest (s)</th><th>check: oven / lag + belt (s)</th><th>melts first</th><th>melts last</th><th>copper leaving the pads (mm)</th>"
                 "<th class=n>toe (mm)</th><th class=n>pad areas</th></tr>")
        for x in r["rows"][:30]:
            refs = ", ".join(x["refs"][:5]) + (f" +{x['n'] - 5}" if x["n"] > 5 else "")
            ent = "; ".join(f"{q['pad']}: {q['entry_mm']:.2f}" + (" in a pour" if q["share"] >= 0.6 else "")
                            + (" +via in pad" if q["vias_in_pad"] else "") + (f" +{q['plane_vias']} plane via" if q["plane_vias"] else "")
                            for q in x["pads"])
            rng = f"{x['dt_range_s'][0]:g} to {x['dt_range_s'][1]:g}" if x.get("dt_range_s") else ""
            rr = x.get("rank_range") or [x.get("rank"), x.get("rank")]
            H.append(f"<tr><td>{e(refs)}</td><td>{e(x['package'])}</td><td class=n>{x['dt_s']:g}</td><td>{rng}</td>"
                     f"<td>{rr[0] if rr[0] == rr[1] else f'{rr[0]} to {rr[1]}'}</td>"
                     f"<td class=n>{x.get('belt_max_s', 0):.2f}</td>"
                     f"<td>{'' if not x.get('oven_check') else format(x['oven_check']['oven_s'], 'g') + ' / ' + format(x['oven_check']['lag_plus_belt_s'], 'g') + ('' if x['oven_check'].get('agrees', True) else ' (disagree: not resolved)')}</td>"
                     f"<td>{e(str(x['first_pad']))} {e(x['first_net'])}</td><td>{e(str(x['last_pad']))} {e(x['last_net'])}</td>"
                     f"<td class=mut>{e(ent)}</td><td class=n>{x['land']['toe_mm']:.2f}</td><td class=n>{x['land']['area_ratio']:g}</td></tr>")
        sm = r["summary"]
        H.append(f"</table></div><p class=mut>The {min(30, len(r['rows']))} layouts with the largest difference of {sm['layouts']} "
                 f"({sm['chips']} chips); all are in dfm.json. {e(sm.get('top_resolved', ''))}. What explains the order "
                 f"({e(sm.get('explained_note', ''))}): "
                 + e(", ".join(f"{k} {v}" for k, v in (sm.get("explained_by") or {}).items() if v is not None)) + ".</p>")
    if ev.get("observed"):
        o = ev["observed"]
        H.append(f"<h2>Observed defects</h2><p class=mut>{o['defects']} defective parts on {o.get('boards_built')} boards built, from "
                 f"{e(o['file'])}{' &mdash; ' + e(o['error']) if o.get('error') else ''}. For each ranking, the share of (defective, sound) "
                 f"pairs it puts in the right order: 0.5 is chance, 1 is perfect; with its bootstrap 95 % interval. Below {MIN_DEFECTIVE} "
                 "defective parts no score is given.</p><div class=wrap><table><tr><th>Defect</th><th>Ranking</th><th class=n>order</th>"
                 "<th>95 % interval</th><th class=n>defective</th><th class=n>sound</th></tr>")
        for sc in o["scores"]:
            H.append(f"<tr><td>{e(sc['kind'])}</td><td>{e(sc['ranking'])}</td><td class=n>{'' if sc['order'] is None else format(sc['order'], '.2f')}</td>"
                     f"<td>{e(sc['note']) if sc['order'] is None else format(sc['ci95'][0], '.2f') + ' to ' + format(sc['ci95'][1], '.2f')}</td>"
                     f"<td class=n>{sc['defective_ranked']}</td><td class=n>{sc['sound']}</td></tr>")
        H.append("</table></div>")
    if ev["images"]:
        H.append("<h2>Findings on the copper</h2>")
        for lname, img in ev["images"].items():
            H.append(f"<h3>{e(lname)}</h3><p><img src='{e(img)}' alt='{e(lname)}'></p>")
    if ev["waivers"]:
        H.append("<h2>Waivers</h2><table><tr><th>Waiver</th><th>Status</th><th>Reason</th><th>Reviewer</th></tr>")
        for w in ev["waivers"]:
            H.append(f"<tr><td><code>{e(str(w.get('id') or w.get('check')))}</code></td><td>{e(w['status'])}</td>"
                     f"<td>{e(str(w.get('reason', '')))}</td><td>{e(str(w.get('reviewer', '')))}</td></tr>")
        H.append("</table>")
    H.append("<p class=mut>Information findings and every row of every ranking are in dfm.json.</p></body></html>")
    with open(path, "w") as fh:
        fh.write("\n".join(H))
