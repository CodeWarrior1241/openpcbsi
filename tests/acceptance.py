"""openpcbsi acceptance tests: one or more per gap item (#1-#36) and per manufacturing check (#37-#57, #72-#78), and for the PDN inputs (#81-#83). Each test builds its own boards with a
known answer (tests/harness/boards.py), runs openpcbsi as a user would, and compares with an oracle:
the planted defect, a closed-form result, an independent solver, or a physics invariant.

    python3 tests/acceptance.py                 # all fast tests
    python3 tests/acceptance.py --slow          # also the 3D (openEMS) tests, which take minutes each
    python3 tests/acceptance.py --items 1,3,5   # some items
    python3 tests/acceptance.py --list

Writes tests/out/acceptance.json and docs/acceptance.md (the status table). Exit code 1 if any test fails.
Status: pass, fail, blocked (needs an input this machine does not have), error (the test itself broke).
"""
import argparse
import fnmatch
import glob
import gzip
import json
import math
import os
import re
import shutil
import subprocess
import sys
import time
import traceback

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(HERE, "harness"))
OUT = os.path.join(HERE, "out")
CASES = []


def case(item, title, slow=False):
    def deco(fn):
        CASES.append({"item": item, "title": title, "slow": slow, "fn": fn, "name": fn.__name__})
        return fn
    return deco


class Fail(Exception):
    pass


def need(cond, msg):
    if not cond:
        raise Fail(msg)


def blocked(msg):
    return {"status": "blocked", "note": msg}


def ok(note=""):
    return {"status": "pass", "note": note}


# ---- running openpcbsi ---------------------------------------------------------------------------
def run(args, timeout=1800, env=None):
    t = time.time()
    p = subprocess.run([sys.executable, "-m", "openpcbsi"] + args, cwd=ROOT, capture_output=True, text=True,
                       timeout=timeout, env=dict(os.environ, **(env or {})))
    return p.returncode, p.stdout, p.stderr, time.time() - t


def evaluate(board, *args, out=None, timeout=1800):
    out = out or os.path.join(os.path.dirname(board), "run")
    if os.path.isdir(out):
        shutil.rmtree(out)
    rc, so, se, dt = run(["evaluate", board, "-o", out, "--no-markers"] + list(args), timeout=timeout)
    ev = _load(os.path.join(out, "evaluation.json"))
    rep = _load(os.path.join(out, "report.json"))
    return {"rc": rc, "out": so, "err": se, "ev": ev, "rep": rep, "dir": out, "seconds": dt}


def check(board, checks, *args, out=None, timeout=1800):
    out = out or os.path.join(os.path.dirname(board), "check_" + checks.replace(",", "_"))
    if os.path.isdir(out):
        shutil.rmtree(out)
    rc, so, se, dt = run(["check", board, "--checks", checks, "-o", out, "--no-markers"] + list(args), timeout=timeout)
    return {"rc": rc, "out": so, "err": se, "rep": _load(os.path.join(out, "report.json")), "dir": out, "seconds": dt}


def _load(p):
    return json.load(open(p)) if os.path.exists(p) else None


def toml(path, text):
    open(path, "w").write(text)
    return path


def findings(rep, rule=None, sev=None):
    out = []
    for r in (rep or {}).get("checks", {}).get("drc", []):
        if rule and r["rule"] != rule:
            continue
        out += [f for f in r["findings"] if sev is None or f["severity"] in sev]
    return out


def ev_findings(ev, check=None, sev=None):
    return [f for f in (ev or {}).get("findings", []) if (check is None or f["check"] == check)
            and (sev is None or f["severity"] in sev)]


def out_dir(name):
    d = os.path.join(OUT, name)
    if os.path.isdir(d):
        shutil.rmtree(d)
    os.makedirs(d)
    return d


import boards  # noqa: E402  (needs pcbnew: run with KiCad's python3)


# =================================================================================================
# A. KiCad input
# =================================================================================================
@case(2, "Netclasses (.kicad_pro patterns) and .kicad_dru limits are used without a config")
def t02_project():
    d = out_dir("t02")
    b = boards.pair_uncoupled(d, "proj", "HSL0_TX", split_len=3.0,
                              netclass=("HS", ["HSL*"], {"diff_pair_width": 0.12, "diff_pair_gap": 0.15}),
                              dru=['(rule hs_unc (condition "A.NetClass == \'HS\'") (constraint diff_pair_uncoupled (max 2mm)))'])
    r = evaluate(b, "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    nets = (r["rep"].get("netclasses") or {})
    need(nets.get("HSL0_TX_P") == "HS", f"netclass of HSL0_TX_P is {nets.get('HSL0_TX_P')}, want HS (from .kicad_pro patterns)")
    det = json.dumps(r["ev"].get("detected") or {})
    need("HS" in det, "detection does not name the HS netclass as a class")
    pc = [f for f in findings(r["rep"], "pair_coupling") if f["net"].startswith("HSL0")]
    need(pc, "no pair_coupling finding for the 3 mm split")
    lim = {f.get("limit") for f in pc}
    need(2.0 in lim, f"pair_coupling limit {lim}, want 2.0 from .kicad_dru")
    need(any(f["severity"] == "error" for f in pc), "3 mm uncoupled against a 2 mm limit is not an error")
    # the other forms KiCad writes: function calls, grouping, KiCad's own inDiffPair() (the base name
    # matched exactly: 'HSL0' is not the pair HSL0_TX, a later rule that would win if it matched), and a
    # condition outside the understood forms, which must be listed and not applied
    b2 = boards.pair_uncoupled(d, "forms", "HSL0_TX", split_len=3.0,
                               netclass=("HS", ["HSL*"], {"diff_pair_width": 0.12, "diff_pair_gap": 0.15}),
                               dru=['(rule hs_unc (condition "(A.hasNetclass(\'HS\')) && A.inDiffPair(\'HSL0_TX\')") '
                                    '(constraint diff_pair_uncoupled (max 2mm)))',
                                    '(rule base_only (condition "A.inDiffPair(\'HSL0\')") (constraint diff_pair_uncoupled (max 9mm)))',
                                    '(rule geo (condition "A.insideCourtyard(\'U1\') && A.hasNetclass(\'HS\')") '
                                    '(constraint diff_pair_uncoupled (max 8mm)))'])
    r2 = evaluate(b2, "--checks", "drc", "--no-drc")
    need(r2["rep"], f"no report: {r2['err'][-300:]}")
    pc2 = [f for f in findings(r2["rep"], "pair_coupling", ("error",)) if f["net"].startswith("HSL0")]
    lim2 = {f.get("limit") for f in pc2}
    need(lim2 == {2.0}, f"hasNetclass()/inDiffPair() rule: uncoupled limit {lim2}, want {{2.0}} (9.0: inDiffPair('HSL0') matched "
                        f"HSL0_TX; 8.0: an insideCourtyard() rule applied; empty: the rule was not read)")
    na = {x["rule"] for x in (r2["rep"].get("project") or {}).get("rules_not_applied", [])}
    need(na == {"geo"}, f"rules not applied {na}, want only the insideCourtyard() rule")
    # no gap limit in the config or the .kicad_dru: the pair's designed gap decides what is coupled. A
    # 0.3 / 0.2 mm pair in its netclass is coupled along its whole length (a fixed 0.18 mm said uncoupled)
    b3 = boards.pair_over_plane(d, "usbgap", w=0.3, gap=0.2, net="USB_DN1",
                                netclass=("USB_HS", ["USB_*"], {"diff_pair_width": 0.3, "diff_pair_gap": 0.2}))
    r3 = evaluate(b3, "--checks", "drc", "--no-drc")
    need(r3["rep"], f"no report: {r3['err'][-300:]}")
    met = next(rr["metrics"] for rr in r3["rep"]["checks"]["drc"] if rr["rule"] == "pair_coupling")
    m3 = next((v for k, v in met.items() if k.startswith("USB_DN1")), None)
    need(m3 and m3["uncoupled_mm"] < 0.5 and m3["gap_median_mm"] is not None and abs(m3["gap_median_mm"] - 0.2) < 0.03,
         f"0.3 / 0.2 mm pair, netclass gap 0.2 mm: {m3}")
    need(not [f for f in findings(r3["rep"], "pair_coupling", ("error",)) if f["net"].startswith("USB_DN1")],
         "a pair routed at its designed gap fails pair coupling")
    return ok(f"class HS from .kicad_pro, uncoupled limit 2.0 mm from .kicad_dru (also as hasNetclass() && inDiffPair(), "
              f"geo rule listed); 0.2 mm pair coupled over {30 - m3['uncoupled_mm']:.1f} of 30 mm, median gap {m3['gap_median_mm']} mm")


@case(3, "Zone fills are refilled before extraction (a board saved unfilled gives the right answer)")
def t03_refill():
    d = out_dir("t03")
    clean = boards.pair_over_plane(d, "clean_unfilled", fill=False)
    slot = boards.pair_over_plane(d, "slot_unfilled", slot=True, fill=False)
    rc = check(clean, "drc", "--rules", "ref_plane,split_crossing")
    rs = check(slot, "drc", "--rules", "ref_plane,split_crossing")
    need(rc["rep"] and rs["rep"], "no report")
    ec = findings(rc["rep"], sev=("error",))
    es = findings(rs["rep"], sev=("error",))
    need(not ec, f"clean board saved unfilled gives {len(ec)} errors (fills not refilled)")
    need(len(es) == 4, f"slotted board gives {len(es)} errors, want 4")
    need(rc["rep"].get("zones_refilled") is True, "report does not record zones_refilled")
    return ok("0 errors clean, 4 at the slot, zones_refilled recorded")


@case(4, "Design data from symbol fields is used and marked sourced; guesses are marked assumed")
def t04_fields():
    d = out_dir("t04")
    b = boards.rail_board(d, "rail", current_field="1.5A")
    r = evaluate(b, "--checks", "dc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rails = (r["rep"].get("config_used") or {}).get("rails") or {}
    r18 = next((v for k, v in rails.items() if v.get("net") == "+1V8"), None)
    need(r18, f"+1V8 rail not detected (rails {list(rails)})")
    need(abs(r18.get("current_a", 0) - 1.5) < 1e-6, f"+1V8 current {r18.get('current_a')}, want 1.5 from U2's Current field")
    need("U2" in str(r18.get("current_source", "")), f"current_source {r18.get('current_source')}, want U2.Current")
    r33 = next((v for k, v in rails.items() if v.get("net") == "+3V3"), None)
    need(r33 and r33.get("current_assumed") is True, "+3V3 (no field) is not marked current_assumed")
    return ok("1.5 A from U2.Current (sourced); +3V3 assumed")


# =================================================================================================
# B. Verdicts
# =================================================================================================
def _cfg_class(d, name, z=100.0, tol=10.0, extra=""):
    return toml(os.path.join(d, name + ".toml"), f"""
[classes.HS]
patterns = ["LANE*"]
rise_ps = 35
nyquist_ghz = 6.25
z_diff = {z}
z_tol = {tol}
{extra}
""")


@case(5, "Every computed judgement that is out of limit has a finding; 'nothing to check' is not 'pass'")
def t05_judged():
    d = out_dir("t05")
    notes = []
    # (a) impedance: a 0.30 / 0.10 pair is far below 100 ohm
    b = boards.pair_over_plane(d, "wide", w=0.30, gap=0.10)
    r = evaluate(b, "-c", _cfg_class(d, "wide"), "--checks", "impedance", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    rows = r["rep"]["checks"]["impedance"]["rows"]
    off = [x for x in rows if x.get("within_target") is False]
    need(off, "the seeded off-target geometry was not computed as off target")
    fi = ev_findings(r["ev"], "impedance", ("fail", "warn"))
    need(len(fi) >= len(off), f"{len(off)} geometries off target, {len(fi)} impedance findings")
    notes.append(f"impedance {len(fi)} findings")
    # (b) thermal: 3 W at theta_jb 20 on a part with Tj_max = 85
    b = boards.thermal_part(d)
    cfg = toml(os.path.join(d, "th.toml"), "[thermal.parts]\nU1 = { power_w = 3.0, theta_jb = 20.0 }\n")
    r = evaluate(b, "-c", cfg, "--checks", "thermal", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    tj = r["rep"]["checks"]["thermal"]["parts"][0]["Tj_est_c"]
    ft = ev_findings(r["ev"], "thermal", ("fail", "warn"))
    need(tj > 85 and ft, f"Tj {tj} C against Tj_max 85 gives {len(ft)} findings")
    notes.append(f"thermal Tj {tj:.0f} C -> {ft[0]['severity']}")
    # (c) a board none of whose nets is in a signal class: class-scoped rules checked nothing
    from gen import Board
    p = os.path.join(d, "noclass", "noclass.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    bb = Board(p, layers=2, size=(40, 20))
    bb.track("F.Cu", [(5, 8), (35, 8)], 0.3, "ENABLE")
    bb.track("F.Cu", [(5, 12), (35, 12)], 0.3, "RESET")
    bb.save()
    r = evaluate(p, "--checks", "drc", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    st = {c["check"]: c["status"] for c in r["ev"]["checks"]}
    need(st.get("ref_plane") == "nothing to check", f"ref_plane with no net in scope: {st.get('ref_plane')}")
    fam = {F["family"]: F["status"] for F in r["ev"]["families"]}
    need(fam.get("RP") != "pass", f"RP family with nothing in scope: {fam.get('RP')}")
    notes.append("no net in scope: nothing to check")
    # (d) a channel mask the channel cannot meet
    b = boards.pair_over_plane(d, "chan")
    cfg = _cfg_class(d, "chan", extra='[channels.C0]\npath = ["LANE0_TX_P"]\nbitrate_gbps = 12.5\nrise_ps = 35\n'
                                     'masks = { sdd11_db = -60.0, sdd11_fmax_ghz = 6.25 }\n')
    r = evaluate(b, "-c", cfg, "--checks", "si", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    fs = ev_findings(r["ev"], "si", ("fail",))
    need(fs, "a channel failing its SDD11 mask gives no si finding")
    notes.append("channel mask fail -> finding")
    return ok("; ".join(notes))


@case(6, "Interface standards: the same layout is judged by the standard its nets belong to")
def t06_standards():
    d = out_dir("t06")
    res = {}
    for nm in ("PCIE_TX0", "LVDS_D0"):
        b = boards.pair_uncoupled(d, nm.lower(), nm, split_len=3.0)
        r = evaluate(b, "--checks", "drc", "--no-drc")
        need(r["rep"], f"no report for {nm}: {r['err'][-200:]}")
        cls = (r["rep"].get("standards") or {}).get(nm + "_P")
        pc = [f for f in findings(r["rep"], "pair_coupling") if f["net"].startswith(nm)]
        res[nm] = (cls, {f["severity"] for f in pc}, {f.get("limit") for f in pc})
    need(res["PCIE_TX0"][0] and "pcie" in str(res["PCIE_TX0"][0]).lower(), f"PCIE nets not mapped to a PCIe standard: {res['PCIE_TX0'][0]}")
    need(res["LVDS_D0"][0] and "lvds" in str(res["LVDS_D0"][0]).lower(), f"LVDS nets not mapped to LVDS: {res['LVDS_D0'][0]}")
    need(res["PCIE_TX0"][2] != res["LVDS_D0"][2], f"same uncoupled limits for both standards: {res}")
    # detection gives a class its standard's edge and tolerance too: USB names also carry a 90 ohm guess,
    # which must not keep the usb2 figures (500 ps, +/- 15 %) out of the class
    USB2 = {"z_diff": 90.0, "z_tol": 13.5, "rise_ps": 500.0, "nyquist_ghz": 0.24}    # 90 ohm +/- 15 %, >= 500 ps, 480 Mb/s
    bu = boards.pair_over_plane(d, "usb", net="USB_DN1")
    ru = evaluate(bu, "--checks", "drc", "--no-drc")
    need(ru["rep"], f"no report for USB: {ru['err'][-200:]}")
    cls = next((c for c in (ru["rep"].get("config_used") or {}).get("classes", {}).values()
                if any(fnmatch.fnmatchcase("USB_DN1_P", p) for p in c.get("patterns", []))), None)
    need(cls, "USB_DN1 is in no detected class")
    got = {k: cls.get(k) for k in USB2}
    need(got == USB2, f"detected USB class {got}, want the usb2 standard's {USB2}")
    return ok(f"PCIe limit {res['PCIE_TX0'][2]}, LVDS limit {res['LVDS_D0'][2]}; detected USB class {got}")


def _hj(w, h, t, er):
    """Hammerstad-Jensen microstrip Z0 (thickness-corrected width), the closed-form oracle."""
    if t > 0:
        w = w + t / math.pi * (1 + math.log(4 * math.e / math.sqrt((t / h) ** 2 + (1 / math.pi / (w / t + 1.1)) ** 2)))
    u = w / h
    a = 1 + math.log((u ** 4 + (u / 52) ** 2) / (u ** 4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    ee = (er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b)
    f = 6 + (2 * math.pi - 6) * math.exp(-(30.666 / u) ** 0.7528)
    return 60 / math.sqrt(ee) * math.log(f / u + math.sqrt(1 + (2 / u) ** 2))


@case(7, "Tolerance corners bracket the nominal impedance and match closed-form sensitivity")
def t07_corners():
    d = out_dir("t07")
    b = boards.line(d, "se", w=0.22)
    cfg = toml(os.path.join(d, "c.toml"), '[classes.SE]\npatterns = ["LINE*"]\nz_se = 50.0\nz_tol = 2.0\n'
                                          '[xsec]\nmask_er = 1.0\n[xsec.corners]\netch_um = 20\nthickness_pct = 10\ner_pct = 5\n')
    r = evaluate(b, "-c", cfg, "--checks", "impedance", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rows = [x for x in r["rep"]["checks"]["impedance"]["rows"] if x.get("layer") == "F.Cu" and x.get("kind", "se") == "se"]
    need(rows and "Z0_min" in rows[0], "impedance rows carry no Z0_min / Z0_max corners")
    x = rows[0]
    need(x["Z0_min"] < x["Z0"] < x["Z0_max"], f"corners do not bracket: {x['Z0_min']} {x['Z0']} {x['Z0_max']}")
    # closed-form spread at the same corners (no mask)
    h, t, er = 0.12, 0.035, 4.2
    hj = [_hj(0.22 + dw, h * fh, t, er * fe) for dw, fh, fe in ((0.04, 0.9, 1.05), (-0.04, 1.1, 0.95))]
    spread_hj, spread = hj[1] - hj[0], x["Z0_max"] - x["Z0_min"]
    need(abs(spread - spread_hj) / spread_hj < 0.3, f"corner spread {spread:.2f} ohm vs closed form {spread_hj:.2f} ohm")
    need(ev_findings(r["ev"], "impedance", ("warn", "fail")), "corners leave the 2 ohm tolerance but no finding")
    return ok(f"Z0 {x['Z0_min']:.1f}-{x['Z0_max']:.1f} ohm, closed form spread {spread_hj:.1f} ohm")


@case(8, "Correlation with a measured board: Antmicro's SI test board (published VNA data)")
def t08_measure():
    rc, so, se, dt = run(["correlate", "--fetch"], timeout=1800)
    out = _load(os.path.join(ROOT, "runs", "correlation", "antmicro_si.json"))
    need(out, f"no correlation result (rc {rc}): {(se or so)[-400:]}")
    lines = []
    for c in out["cases"]:
        need(c["stubs"], f"{c['case']}: the model has no stub (path extraction)")
        for k in c["checks"]:
            lines.append(f"{c['case']} {k['feature']} {k['error_pct']:+.1f} %")
            need(k["pass"], f"{c['case']} {k['feature']}: model {k['model_ghz']} vs measured {k['measured_ghz']} GHz "
                            f"({k['error_pct']:+.1f} %, limit {out['tolerance_pct']:g} %)")
    return ok("; ".join(lines) + " (one board, 0.2-6 GHz, outer-layer microstrip; see README)")


# =================================================================================================
# C. 3D regions (openEMS)
# =================================================================================================
def _region(board, spec_text, cfg=None, timeout=5400):
    d = os.path.dirname(board)
    spec = toml(os.path.join(d, "region.toml"), spec_text)
    args = ["region", board, spec] + (["-c", cfg] if cfg else [])
    rc, so, se, dt = run(args, timeout=timeout)
    m = re.search(r"region result: (\S+)", so)
    res = _load(m.group(1)) if m else None
    return rc, so, se, res, dt


@case(10, "3D differential drive: transmission-line ports; Sdd and Scd from one run; a straight pair has Scd21 < -40 dB and is passive", slow=True)
def t10_mixed():
    d = out_dir("t10")
    b = boards.pair_over_plane(d, "pair")
    rc, so, se, res, dt = _region(b, '[region]\nname = "pair"\nnets = ["LANE0_TX_P", "LANE0_TX_N"]\nbox = [8, 7, 32, 13]\n')
    need(res, f"no region result (rc {rc}): {(se or so)[-400:]}")
    need(res.get("ports_kind") == "line", f"ports are {res.get('ports_kind')}, want transmission-line ports")
    need(all(k in res for k in ("Sdd11_db", "Sdd21_db", "Scd21_db")), "no mixed-mode parameters")
    need(max(res["Scd21_db"]) < -40, f"Scd21 max {max(res['Scd21_db']):.1f} dB on a symmetric pair")
    need(res.get("runs_per_grid") == 1, "more than one run per grid for a differential pair")
    need(res.get("passive") is True and max(res["Sdd21_db"]) <= 0.21, "result is not passive")
    return ok(f"Scd21 max {max(res['Scd21_db']):.1f} dB")


@case(11, "3D series parts: an AC-coupled pair transmits (the capacitor is modelled)", slow=True)
def t11_parts():
    d = out_dir("t11")
    from gen import Board
    p = os.path.join(d, "accap", "accap.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    b = Board(p, layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND"); b.plane("In2.Cu", "GND")
    for sfx, y in (("_P", 9.0), ("_N", 11.0)):
        b.track("F.Cu", [(5, y), (19.5, y)], 0.12, "A" + sfx)
        b.two_pin("C1" if sfx == "_P" else "C2", "100n", 20, y, "A" + sfx, "B" + sfx, pitch=1.0, pad=(0.6, 0.55))
        b.track("F.Cu", [(20.5, y), (35, y)], 0.12, "B" + sfx)
    b.save()
    rc, so, se, res, dt = _region(p, '[region]\nname = "accap"\nnets = ["A_P", "A_N", "B_P", "B_N"]\nbox = [12, 5, 28, 15]\nfmax_ghz = 10\n')
    need(res, f"no region result (rc {rc}): {(se or so)[-400:]}")
    need(res.get("series_parts"), "no series parts in the model")
    sdd21 = dict(zip(res["freq_ghz"], res["Sdd21_db"]))
    f5 = min(sdd21, key=lambda f: abs(f - 5))
    need(res.get("passive") is True, f"result is not passive (max Sdd21 {max(res['Sdd21_db']):.1f} dB)")
    need(res.get("convergence", {}).get("converged") is True, f"not converged: {res.get('convergence', {}).get('reason')}")
    need(-3 < sdd21[f5] <= 0.21, f"Sdd21 at 5 GHz {sdd21[f5]:.2f} dB (open, or not passive?)")
    return ok(f"Sdd21(5 GHz) {sdd21[f5]:.2f} dB; passive, converged")


@case(12, "3D clipping keeps the signal path: a layer change through a via still transmits", slow=True)
def t12_clip():
    d = out_dir("t12")
    from gen import Board
    p = os.path.join(d, "lc", "lc.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    b = Board(p, layers=4, size=(40, 20))
    b.plane("In1.Cu", "GND"); b.plane("In2.Cu", "GND")
    b.track("F.Cu", [(5, 10), (20, 10)], 0.22, "S")
    b.via(20, 10, "S")
    b.track("B.Cu", [(20, 10), (35, 10)], 0.22, "S")
    for x, y in ((19, 9), (21, 11)):
        b.via(x, y, "GND")
    b.save()
    rc, so, se, res, dt = _region(p, '[region]\nname = "lc"\nnets = ["S"]\nbox = [12, 6, 28, 14]\nfull_stack = true\nfmax_ghz = 10\n')
    need(res, f"no region result (rc {rc}): {(se or so)[-400:]}")
    need(res.get("path_connected") is True, "the clipped model is not connected port to port")
    s21 = dict(zip(res["freq_ghz"], res["S21_db"]))
    f5 = min(s21, key=lambda f: abs(f - 5))
    need(res.get("passive") is True and -10 < s21[f5] <= 0.21, f"S21 at 5 GHz {s21[f5]:.1f} dB, passive {res.get('passive')}")
    return ok(f"connected, S21(5 GHz) {s21[f5]:.2f} dB")


@case(13, "3D pre-flight refuses a bad setup; full stack with absorbing boundaries runs")
def t13_preflight():
    d = out_dir("t13")
    b = boards.line(d, "pf", w=0.22)
    rc, so, se, res, dt = _region(b, '[region]\nname = "pf"\nnets = ["LINE0"]\nbox = [8, 9.6, 32, 10.4]\npreflight_only = true\n')
    need(rc != 0 and re.search(r"pre-?flight", so + se, re.I), f"a 0.6 mm wide box with copper at the boundary was not refused (rc {rc})")
    rc, so, se, res, dt = _region(b, '[region]\nname = "pf_ok"\nnets = ["LINE0"]\nbox = [8, 6, 32, 14]\npreflight_only = true\n')
    need(rc == 0 and res and res.get("preflight", {}).get("ok") is True, f"a good box failed pre-flight: {(res or {}).get('preflight')}")
    need(res.get("boundaries") and all(x.startswith("PML") for x in res["boundaries"][:4]), f"boundaries {res.get('boundaries')}")
    return ok("bad box refused, good box passes with PML sides")


@case(14, "3D mesh: >= 4 cells across tracks and gaps, no lines closer than 5 um")
def t14_mesh():
    d = out_dir("t14")
    b = boards.pair_over_plane(d, "mesh")
    rc, so, se, res, dt = _region(b, '[region]\nname = "mesh"\nnets = ["LANE0_TX_P", "LANE0_TX_N"]\nbox = [8, 7, 32, 13]\npreflight_only = true\n')
    need(res and res.get("mesh"), f"no mesh report (rc {rc}): {(se or so)[-300:]}")
    m = res["mesh"]
    need(m["min_cells_across_track"] >= 4 and m["min_cells_across_gap"] >= 4, f"cells across track/gap {m['min_cells_across_track']}/{m['min_cells_across_gap']}")
    need(m["min_spacing_um"] >= 5.0, f"mesh lines {m['min_spacing_um']} um apart")
    return ok(f"{m['min_cells_across_track']} cells across track, {m['min_cells_across_gap']} across gap")


@case(15, "3D convergence: each run records how it ended; a run that would be cut short is refused before solving", slow=True)
def t15_conv():
    d = out_dir("t15")
    b = boards.line(d, "conv", w=0.22)
    # a step limit far below what the excitation needs: refused before any solve
    rc, so, se, res, dt = _region(b, '[region]\nname = "short"\nnets = ["LINE0"]\nbox = [8, 6, 32, 14]\nmax_timesteps = 2000\n')
    need(res, f"no region result (rc {rc}): {(se or so)[-300:]}")
    pr = res.get("preflight", {}).get("problems", [])
    need(rc == 2 and res.get("ran") is False and any("limit of 2000" in p for p in pr), f"not refused before solving: rc {rc}, {pr}")
    need(not res.get("convergence"), "a refused model was solved")
    # a full run records how each grid ended and how quiet its ports were at the end
    rc, so, se, res, dt = _region(b, '[region]\nname = "full"\nnets = ["LINE0"]\nbox = [8, 6, 32, 14]\n')
    need(res and res.get("ran"), f"no region result (rc {rc}): {(se or so)[-300:]}")
    runs = res.get("convergence", {}).get("runs", [])
    need(runs and all(r.get("ended_by") in ("end_criteria", "timesteps") and r.get("tail_db") is not None for r in runs), f"{runs}")
    need(res["convergence"].get("per_grid") and res["convergence"].get("spread") is not None, "convergence does not compare the grids' TDR")
    return ok(f"a 2000-step run refused before solving; full run: {[(r['ended_by'], r['tail_db']) for r in runs]}")


@case(16, "3D calibration: each class/layer line is solved in the same mesh and compared with 2D", slow=True)
def t16_cal():
    d = out_dir("t16")
    b = boards.pair_over_plane(d, "cal")
    rc, so, se, res, dt = _region(b, '[region]\nname = "cal"\nnets = ["LANE0_TX_P", "LANE0_TX_N"]\nbox = [8, 7, 32, 13]\n')
    need(res and res.get("calibration"), f"no calibration record (rc {rc})")
    c = res["calibration"]
    need("z_model_ohm" in c and "z_2d_ohm" in c and "agree_pct" in c, f"{c}")
    need(c.get("renormalised") == (abs(c["agree_pct"]) > 2.0), "renormalisation does not follow the 2 % gate")
    return ok(f"model line {c['z_model_ohm']:.1f} vs 2D {c['z_2d_ohm']:.1f} ohm")


@case(17, "TDR recovers a known impedance step within 2 %")
def t17_tdr():
    sys.path.insert(0, ROOT)
    from openpcbsi import tdr as T
    import numpy as np
    f = np.linspace(0, 20e9, 401)
    z0, z1, tau = 100.0, 80.0, 200e-12             # a 100 ohm reference into an 80 ohm line, then matched
    g = (z1 - z0) / (z1 + z0)
    S11 = g + 0 * f                                  # a step to 80 ohm (infinite line)
    t, z = T.tdr(f, S11, Z0=z0, rise=35e-12)
    zr = z[(t > 100e-12) & (t < 300e-12)].mean()
    need(abs(zr - z1) / z1 < 0.02, f"TDR {zr:.2f} ohm, want {z1} (step at the port)")
    need(len(t) > 16 * 400, "TDR is not zero-padded")
    # a 100 ohm line of 150 ps round trip, then the 80 ohm step
    S11d = g * np.exp(-2j * np.pi * f * 150e-12)
    t, z = T.tdr(f, S11d, Z0=z0, rise=35e-12)
    before, after = z[(t > 20e-12) & (t < 110e-12)].mean(), z[(t > 220e-12) & (t < 400e-12)].mean()
    need(abs(before - z0) / z0 < 0.02 and abs(after - z1) / z1 < 0.02, f"delayed step: {before:.1f} then {after:.1f} ohm")
    return ok(f"step at the port {zr:.2f} ohm; delayed step {before:.1f} -> {after:.1f} ohm")


@case(18, "3D lossy materials: microstrip loss within 25 % of the closed form", slow=True)
def t18_loss():
    d = out_dir("t18")
    b = boards.line(d, "loss", w=0.22)
    rc, so, se, res, dt = _region(b, '[region]\nname = "loss"\nnets = ["LINE0"]\nbox = [6, 6, 34, 14]\nlossy = true\nfmax_ghz = 20\n')
    need(res and res.get("lossy") is True, f"no lossy result (rc {rc})")
    s21 = dict(zip(res["freq_ghz"], res["S21_db"]))
    f10 = min(s21, key=lambda f: abs(f - 10))
    L = res.get("line_length_mm")
    ee = res.get("eps_eff") or 3.3
    need(L, "no line length")
    need(res.get("passive") is True, "result is not passive")
    # closed form at 10 GHz: dielectric (filling-factor) loss plus parallel-plate conductor loss (strip and
    # plane), w = 0.22 mm, Z0 from the 2D solver; edge crowding adds some conductor loss (within the 25 %)
    er, tand, f = 4.2, 0.02, 10e9
    alpha_d = 27.3 * (er / math.sqrt(ee)) * ((ee - 1) / (er - 1)) * tand * f / 2.998e8 / 1000      # dB/mm
    rs = math.sqrt(math.pi * f * 4e-7 * math.pi / 5.8e7)
    z0 = res.get("z_2d_ohm") or 47.0
    alpha_c = 8.686 * rs / (z0 * 0.22e-3) / 1000          # dB/mm: R' = 2 Rs / w (strip and plane), alpha = R' / 2 Z0
    want = -(alpha_d + alpha_c) * L
    need(abs(s21[f10] - want) / abs(want) < 0.25, f"S21(10 GHz) {s21[f10]:.3f} dB vs closed form {want:.3f} dB "
                                                   f"(dielectric {-alpha_d * L:.3f}, conductor {-alpha_c * L:.3f})")
    return ok(f"S21(10 GHz) {s21[f10]:.3f} dB vs closed form {want:.3f} dB over {L} mm")


@case(19, "Automatic 3D regions with fix variants at each discontinuity type")
def t19_auto():
    d = out_dir("t19")
    from gen import Board
    p = os.path.join(d, "auto", "auto.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    bb = Board(p, layers=4, size=(50, 20))
    bb.plane("In1.Cu", "GND"); bb.plane("In2.Cu", "GND")
    for sfx, y, yc in (("_P", 9.865, 9.0), ("_N", 10.135, 11.0)):     # 45-degree jogs into and out of the pads
        bb.track("F.Cu", [(5, y), (19.5 - abs(y - yc), y), (19.5, yc)], 0.12, "LANE0_RX" + sfx)
    bb.two_pin("C1", "100n", 20, 9.0, "LANE0_RX_P", "LANE0_RXC_P", pitch=1.0, pad=(0.5, 0.5))
    bb.two_pin("C2", "100n", 20, 11.0, "LANE0_RX_N", "LANE0_RXC_N", pitch=1.0, pad=(0.5, 0.5))
    for sfx, y, yc in (("_P", 9.865, 9.0), ("_N", 10.135, 11.0)):
        dy = -0.4 if sfx == "_P" else 0.4
        bb.track("F.Cu", [(20.5, yc), (20.5 + abs(y - yc), y), (34 - abs(dy), y), (34, y + dy)], 0.12, "LANE0_RXC" + sfx)
        bb.via(34, y + dy, "LANE0_RXC" + sfx)
        bb.track("B.Cu", [(34, y + (-0.4 if sfx == "_P" else 0.4)), (45, y)], 0.12, "LANE0_RXC" + sfx)
    bb.save()
    r = evaluate(p, "--checks", "drc", "--no-drc", "--em", "plan")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    jobs = r["ev"].get("em_jobs")
    need(jobs is not None, "evaluation has no em_jobs (automatic regions not built)")
    kinds = {j["kind"] for j in jobs}
    need({"series_cap", "layer_change"} <= kinds, f"planned kinds {sorted(kinds)}")
    need(all(j.get("variant") for j in jobs if j["kind"] in ("series_cap", "layer_change")), "a job has no fix variant")
    # each planned job builds a model that passes pre-flight
    for j in jobs:
        spec = {k: v for k, v in j.items() if k not in ("kind", "parts")}
        spec["preflight_only"] = True
        rc, so, se, res, dt = _region(p, "[region]\n" + "\n".join(f"{k} = {json.dumps(v)}" for k, v in spec.items()
                                                                 if not isinstance(v, dict)) + "\n")
        need(res and res.get("preflight", {}).get("ok"), f"job {j['name']}: pre-flight {(res or {}).get('preflight')}")
    return ok(f"{len(jobs)} regions planned ({', '.join(sorted(kinds))}), each with its fix variant, all pass pre-flight")


@case(20, "3D regression cases pass: calibration line, coupled pair, symmetric via", slow=True)
def t20_reg():
    rc, so, se, dt = run(["validate", "--3d"], timeout=7200)
    fails = [l.strip() for l in so.splitlines() if "[FAIL]" in l]
    need(rc == 0, f"validate --3d exit {rc}: " + ("; ".join(fails) if fails else (se or so)[-400:]))
    for name in ("calibration line", "coupled pair", "symmetric via"):
        need(re.search(rf"\[PASS\].*{name}", so, re.I), f"3D case '{name}' did not pass")
    return ok(f"three 3D cases pass in {dt / 60:.0f} min")


# =================================================================================================
# D. Coverage
# =================================================================================================
@case(21, "Multi-terminal nets (T and fly-by) are extracted, one result per receiver")
def t21_topo():
    d = out_dir("t21")
    b = boards.topology(d)
    cfg = toml(os.path.join(d, "t.toml"), '[classes.S]\npatterns = ["TNET", "FLYBY"]\nrise_ps = 200\n[si]\nnets = ["TNET", "FLYBY"]\n')
    r = evaluate(b, "-c", cfg, "--checks", "si", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rows = r["rep"]["checks"]["si"]["rows"]
    probs = [x for x in rows if "problem" in x]
    need(not probs, f"nets skipped: {[x.get('problem') for x in probs]}")
    rx = {(x["net"].split("/")[0], x.get("to")) for x in rows}
    need(len([x for x in rx if x[0] == "TNET"]) == 2 and len([x for x in rx if x[0] == "FLYBY"]) == 3,
         f"receivers per net: {sorted(rx)}")
    return ok("T: 2 receivers, fly-by: 3 receivers")


@case(22, "PDN: target judged only inside the rail's band; package/die model and load step reported")
def t22_pdn():
    d = out_dir("t22")
    b = boards.rail_board(d, "pdn", second_rail=False)
    cfg = toml(os.path.join(d, "p.toml"), """
[rails.V18]
net = "+1V8"
v = 1.8
tol_pct = 3.0
current_a = 1.0
source = "U1"
loads = ["U2"]
ripple_pct = 3.0
step_a = 0.5
band_hz = [1e4, 2e7]
package = { l_nh = 0.1, c_die_nf = 50.0 }
[engines]
dc = "openpcbsi"
pdn = "openpcbsi"
""")
    r = evaluate(b, "-c", cfg, "--checks", "pdn", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    row = r["rep"]["checks"]["pdn"]["rails"][0]
    need(row.get("band_hz") == [1e4, 2e7], f"band not used: {row.get('band_hz')}")
    need(row.get("f_at_max_hz", 0) <= 2e7 * 1.01, f"worst point {row.get('f_at_max_hz')} outside the band")
    need("package" in row and "load_step_mv" in row, "no package model or load-step result")
    # closed-form load steps: a resistance droops step x R; an inductance L x dI / t_rise
    sys.path.insert(0, ROOT)
    import numpy as np
    from openpcbsi.pdn import load_step
    fq = np.logspace(5, 9, 200)
    r1 = load_step(fq, np.full(len(fq), 0.01 + 0j), 2.0, 1.0)["load_step_mv"]
    need(abs(r1 - 20.0) / 20.0 < 0.02, f"10 mohm x 2 A: {r1:.2f} mV, want 20")
    r2 = load_step(fq, 1j * 2 * np.pi * fq * 1e-9, 1.0, 10.0)["load_step_mv"]
    need(abs(r2 - 100.0) / 100.0 < 0.1, f"1 nH x 1 A / 10 ns: {r2:.1f} mV, want 100")
    return ok(f"judged in band; load step R {r1:.1f} mV (20), L {r2:.0f} mV (100); fixture {row['load_step_mv']:.0f} mV (no capacitors)")


@case(23, "Board-wide stitching map: percentiles and the largest via-free area match the construction")
def t23_stitch():
    d = out_dir("t23")
    b = boards.via_grid(d, pitch=3.0, void=(15, 6, 27, 14))
    r = evaluate(b, "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    sm = [x for x in r["rep"]["checks"]["drc"] if x["rule"] == "stitching_map"]
    need(sm and "_map" in sm[0]["metrics"], f"no stitching map: {sm[0]['summary'] if sm else 'rule missing'}")
    m = dict(sm[0]["metrics"]["_map"], void_area_mm2=sm[0]["metrics"]["_map"]["void"]["area_mm2"])
    need(abs(m["void_area_mm2"] - 12 * 8) / 96 < 0.35, f"largest via-free area {m.get('void_area_mm2')} mm2, want ~96")
    need(m.get("p50_mm") and 0.25 * 3 < m["p50_mm"] < 0.75 * 3, f"median distance {m.get('p50_mm')} mm for a 3 mm grid")
    return ok(f"median {m['p50_mm']:.2f} mm, void {m['void_area_mm2']:.0f} mm2")


@case(24, "Breakout necks inside a BGA field are measured and judged")
def t24_breakout():
    d = out_dir("t24")
    from gen import Board
    p = os.path.join(d, "bga", "bga.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    b = Board(p, layers=4, size=(40, 30))
    b.plane("In1.Cu", "GND"); b.plane("In2.Cu", "GND")
    pads = []
    for i in range(16):
        for j in range(16):
            pads.append({"num": f"{chr(65 + i)}{j + 1}", "net": "GND" if (i + j) % 3 == 0 else None, "dx": (j - 7.5) * 0.8,
                         "dy": (i - 7.5) * 0.8, "sx": 0.4, "shape": "circle"})
    pads[0]["net"] = "LANE0_TX_P"; pads[1]["net"] = "LANE0_TX_N"
    b.footprint("U1", "BGA256", 15, 15, pads, courtyard=(-7, -7, 7, 7))
    x0, y0 = 15 - 6.0, 15 - 6.0
    # 0.10 mm necks from the balls to the field edge (x = 8), then the 0.12 mm pair outside
    b.track("F.Cu", [(x0, y0), (8.0, y0)], 0.10, "LANE0_TX_P")
    b.track("F.Cu", [(x0 + 0.8, y0), (x0 + 0.8, y0 - 0.55), (8.0, y0 - 0.55)], 0.10, "LANE0_TX_N")
    b.track("F.Cu", [(8.0, y0), (8.0, y0 - 0.135), (2.0, y0 - 0.135)], 0.12, "LANE0_TX_P")
    b.track("F.Cu", [(8.0, y0 - 0.55), (8.0, y0 - 0.405), (2.0, y0 - 0.405)], 0.12, "LANE0_TX_N")
    b.save()
    r = evaluate(p, "-c", _cfg_class(d, "bga", extra='[areas.bga]\nfootprints = ["U1"]\nmargin = 0.0\n'), "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    nk = [f for f in ev_findings(r["ev"]) if f["check"] == "breakout"]
    need(nk, "no breakout findings for 0.10 mm necks in the BGA field")
    return ok(f"{len(nk)} breakout findings")


@case(25, "Timing: delay = length x sqrt(eps_eff) / c within 2 %; skew per matching group")
def t25_timing():
    d = out_dir("t25")
    b = boards.pair_over_plane(d, "tm", length=50.0)
    cfg = _cfg_class(d, "tm", extra='[timing.groups]\nG0 = ["LANE0_TX_P", "LANE0_TX_N"]\n')
    r = evaluate(b, "-c", cfg, "--checks", "timing,impedance", "--no-drc")
    need(r["rep"] and "timing" in r["rep"]["checks"], f"no timing check: {(r['err'] or '')[-200:]}")
    t = r["rep"]["checks"]["timing"]
    row = next(x for x in t["nets"] if x["net"] == "LANE0_TX_P")
    want = row["length_mm"] * 1e-3 * math.sqrt(row["eps_eff"]) / 2.998e8 * 1e12
    need(abs(row["delay_ps"] - want) / want < 0.02, f"delay {row['delay_ps']} ps vs {want:.1f}")
    need(t["groups"]["G0"]["skew_ps"] < 1.0, "matched pair shows skew")
    # a .kicad_dru skew rule is judged on KiCad's measurand (tracks plus via spans): P hops to B.Cu and
    # back through two vias. KiCad's own DRC on the same board is the oracle for the value
    from gen import Board
    p = os.path.join(d, "sk", "sk.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    bb = Board(p, layers=4, size=(40, 20))
    bb.plane("In1.Cu", "GND")
    bb.plane("In2.Cu", "GND")
    yp, yn = 10 - 0.135, 10 + 0.135
    bb.track("F.Cu", [(5, yp), (12, yp), (13, 8.5)], 0.12, "LANE0_TX_P")
    bb.via(13, 8.5, "LANE0_TX_P")
    bb.track("B.Cu", [(13, 8.5), (17, 8.5)], 0.12, "LANE0_TX_P")
    bb.via(17, 8.5, "LANE0_TX_P")
    bb.track("F.Cu", [(17, 8.5), (18, yp), (35, yp)], 0.12, "LANE0_TX_P")
    bb.track("F.Cu", [(5, yn), (35, yn)], 0.12, "LANE0_TX_N")
    bb.rule("(rule pair_skew (condition \"A.inDiffPair('LANE0_TX')\") (constraint skew (max 2mm)))")
    bb.save()
    rk = evaluate(p, "-c", _cfg_class(d, "sk"), "--checks", "timing", "--no-drc")
    need(rk["rep"] and "timing" in rk["rep"]["checks"], f"no timing check: {(rk['err'] or '')[-200:]}")
    ds = rk["rep"]["checks"]["timing"].get("dru_skew") or []
    need(len(ds) == 1 and ds[0]["rule"] == "pair_skew", f"the .kicad_dru skew rule was not judged: {ds}")
    ours = ds[0]["skew_mm"]
    tracks_only = abs(ds[0]["lengths_mm"]["LANE0_TX_P"]["tracks"] - ds[0]["lengths_mm"]["LANE0_TX_N"]["tracks"])
    out = os.path.join(d, "sk_drc.json")
    pr = subprocess.run(["kicad-cli", "pcb", "drc", "--severity-all", "--format", "json", "-o", out, p],
                        capture_output=True, text=True, timeout=600)
    need(os.path.exists(out), f"kicad-cli drc wrote nothing: {pr.stderr[-200:]}")
    sk = [v for v in json.load(open(out)).get("violations", []) if v.get("type") == "skew_out_of_range"]
    need(sk, "KiCad reports no skew violation (the oracle board is wrong)")
    m = re.search(r"actual\s+(-?[\d.]+)\s*mm", sk[0]["description"])     # KiCad: net length - longest
    need(m, f"KiCad's skew text not understood: {sk[0]['description']}")
    theirs = abs(float(m.group(1)))
    need(abs(ours - theirs) < 0.01, f"skew {ours:.4f} mm, KiCad {theirs:.4f} mm (tracks only {tracks_only:.4f} mm)")
    need(tracks_only < 2.0 < ours and ev_findings(rk["ev"], "timing", ("warn",)), "the skew over 2 mm is not reported")
    return ok(f"{row['delay_ps']:.1f} ps over {row['length_mm']:.1f} mm; .kicad_dru skew {ours:.3f} mm = KiCad {theirs:.3f} mm "
              f"(tracks only {tracks_only:.3f} mm)")


@case(26, "Via technologies: a blind via has no stub; a back-drilled via keeps only its remaining stub")
def t26_vias():
    d = out_dir("t26")
    from gen import Board
    p = os.path.join(d, "bv", "bv.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    b = Board(p, layers=4, size=(40, 20))
    b.plane("In2.Cu", "GND")
    b.track("F.Cu", [(5, 6), (20, 6)], 0.12, "LANE0_TX_P")
    b.via(20, 6, "LANE0_TX_P", kind="blind", top="F.Cu", bottom="In1.Cu", drill=0.15, size=0.35)
    b.track("In1.Cu", [(20, 6), (35, 6)], 0.12, "LANE0_TX_P")
    b.track("F.Cu", [(5, 14), (20, 14)], 0.12, "LANE1_TX_P")
    b.via(20, 14, "LANE1_TX_P")
    b.track("In1.Cu", [(20, 14), (35, 14)], 0.12, "LANE1_TX_P")
    b.track("F.Cu", [(5, 18), (20, 18)], 0.12, "LANE2_TX_P")              # through via, back-drilled up to In2
    b.via(20, 18, "LANE2_TX_P", backdrill_bottom="In2.Cu")
    b.track("In1.Cu", [(20, 18), (35, 18)], 0.12, "LANE2_TX_P")
    b.save()
    r = evaluate(p, "-c", _cfg_class(d, "bv"), "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    st = {f["net"]: f for f in findings(r["rep"], "via_stub")}
    m = {}
    for rr in r["rep"]["checks"]["drc"]:
        if rr["rule"] == "via_stub":
            m = rr["metrics"]
    need("LANE0_TX_P" not in st, "a blind via F.Cu-In1 is reported with a stub")
    need("LANE1_TX_P" in st or any("LANE1" in k for k in m), "the through via F.Cu-In1 has no stub result")
    s1 = m.get("LANE1_TX_P", {}).get("max_stub_mm")
    s2 = m.get("LANE2_TX_P", {}).get("max_stub_mm")
    need(s1 and s2 is not None and 0 < s2 < s1, f"back-drilled stub {s2} mm vs full through via {s1} mm")
    return ok(f"blind via: no stub; through via stub {s1} mm; back-drilled to In2: {s2} mm")


@case(27, "Planeless boards and split grounds: return path judged without planes; ground network solved")
def t27_ground():
    d = out_dir("t27")
    b = boards.planeless(d)
    r = evaluate(b, "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rr = [x for x in r["rep"]["checks"]["drc"] if x["rule"] == "return_proximity"]
    need(rr and rr[0]["findings"], "no return_proximity rule for a board without planes")
    from gen import Board
    # (b) split grounds: AGND under the left half of In1, DGND under the right; the pair crosses the split
    p = os.path.join(d, "split", "split.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    bb = Board(p, layers=4, size=(40, 20))
    bb.zone("In1.Cu", [(0.5, 0.5), (19.75, 0.5), (19.75, 19.5), (0.5, 19.5)], "AGND")
    bb.zone("In1.Cu", [(20.25, 0.5), (39.5, 0.5), (39.5, 19.5), (20.25, 19.5)], "DGND")
    bb.plane("In2.Cu", "DGND")
    bb.pair("F.Cu", "LANE0_TX", 5, 35, 10)
    bb.save()
    r = evaluate(p, "--checks", "drc", "--no-drc")
    sc = [f for f in findings(r["rep"], "split_crossing") if f["severity"] == "error"]
    need(sc, "a pair crossing from AGND to DGND gives no split crossing")
    # (c) ground network: 1 A returning through one 0.3 mm x 20 mm F.Cu ground track: rise = I R
    p = os.path.join(d, "gret", "gret.kicad_pcb")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    bb = Board(p, layers=2, size=(40, 20))
    bb.footprint("U1", "TPS62133", 10, 10, [{"num": 1, "net": "+1V8", "dx": 0, "dy": 2, "sx": 0.6},
                                            {"num": 2, "net": "GND", "dx": 0, "dy": 0, "sx": 0.6}])
    bb.footprint("U2", "LOAD", 30, 10, [{"num": 1, "net": "+1V8", "dx": 0, "dy": 2, "sx": 0.6},
                                        {"num": 2, "net": "GND", "dx": 0, "dy": 0, "sx": 0.6}])
    bb.track("F.Cu", [(10, 12), (30, 12)], 1.0, "+1V8")
    bb.track("F.Cu", [(10, 10), (30, 10)], 0.3, "GND")
    bb.save()
    cfg = toml(os.path.join(d, "g.toml"), '[rails.V18]\nnet = "+1V8"\nv = 1.8\ntol_pct = 5.0\ncurrent_a = 1.0\n'
               'source = "U1"\nregulator = "U1"\nloads = ["U2"]\n[engines]\ndc = "openpcbsi"\n')
    r = evaluate(p, "-c", cfg, "--checks", "dc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    row = r["rep"]["checks"]["dc"]["rails"][0]
    want = 1.724e-8 * 0.020 / (0.3e-3 * 35e-6) * 1000
    need("ground_rise_mv" in row, f"ground not solved: {row.get('ground')}")
    need(abs(row["ground_rise_mv"] - want) / want < 0.1, f"ground rise {row['ground_rise_mv']:.2f} mV vs I R {want:.2f} mV")
    return ok(f"planeless rule; AGND/DGND split crossing found; ground rise {row['ground_rise_mv']:.1f} mV (I R {want:.1f})")


@case(28, "Current and heat: IPC-2152 trace rise within 30 % of IPC-2221; via current judged")
def t28_current():
    d = out_dir("t28")
    b = boards.rail_board(d, "cur", current_field="4A", second_rail=False)
    r = evaluate(b, "--checks", "dc", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    hot = ev_findings(r["ev"], "trace_heating")
    need(hot, "no trace_heating findings for 4 A in 0.3 mm tracks")
    f = hot[0]
    w_mil, t_mil = 0.3 / 0.0254, 0.035 / 0.0254
    dT = (4.0 / (0.048 * (w_mil * t_mil) ** 0.725)) ** (1 / 0.44)
    need(abs(f["value"] - dT) / dT < 0.3, f"rise {f['value']:.1f} C vs IPC-2221 {dT:.1f} C")
    need(ev_findings(r["ev"], "via_current"), "no via_current judgement")
    return ok(f"rise {f['value']:.0f} C (IPC-2221 {dT:.0f} C)")


# =================================================================================================
# E. Use during layout
# =================================================================================================
@case(29, "Layout stage: an unrouted board gives 'pending', not fails")
def t29_stage():
    d = out_dir("t29")
    b = boards.rail_board(d, "unrouted", unrouted=True)
    r = evaluate(b, "--checks", "drc,dc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    need(r["ev"].get("stage") in ("placement", "routing"), f"stage {r['ev'].get('stage')}")
    fails = [f for f in ev_findings(r["ev"], sev=("fail",)) if "unconnected" in f["reason"] or "not connected" in f["reason"]]
    need(not fails, f"{len(fails)} fails for unrouted connections")
    need(ev_findings(r["ev"], sev=("pending",)), "no pending findings")
    return ok("unrouted connections are pending")


@case(30, "Speed: rule checks on a 100 x 100 mm 6-layer board in < 30 s; results written per check")
def t30_speed():
    d = out_dir("t30")
    b = boards.big_board(d)
    check(b, "drc")                                   # warm the snapshot/raster cache
    r = check(b, "drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    need(r["seconds"] < 30, f"rule checks took {r['seconds']:.0f} s")
    need(os.path.exists(os.path.join(r["dir"], "progress.json")), "no progress.json written during the run")
    return ok(f"{r['seconds']:.1f} s")


@case(31, "Guidance: DC drop budget sums to the total; fix hints; width for a target impedance")
def t31_guidance():
    d = out_dir("t31")
    b = boards.rail_board(d, "g", current_field="1.5A", second_rail=False)
    r = evaluate(b, "--checks", "dc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    row = r["rep"]["checks"]["dc"]["rails"][0]
    bud = row.get("budget")
    need(bud, "no drop budget per rail")
    need(abs(sum(x["mv"] for x in bud) - row["drop_mv"]) / row["drop_mv"] < 0.02, "budget does not sum to the drop")
    s = boards.pair_over_plane(d, "hint", slot=True)
    r = evaluate(s, "--checks", "drc", "--no-drc")
    need(any(f.get("hint") for f in ev_findings(r["ev"], "split_crossing")), "split crossing has no fix hint")
    rc, so, se, dt = run(["plan", s, "--layer", "F.Cu", "--zdiff", "100", "--gap", "0.15"])
    m = re.search(r"w\s*=\s*([\d.]+).*Zdiff\s*=\s*([\d.]+)", so)
    need(rc == 0 and m and abs(float(m.group(2)) - 100) < 1.0, f"plan: {(so or se)[-200:]}")
    return ok(f"budget sums; hint present; plan w={m.group(1)} mm")


@case(71, "Connectivity: a via on a track's body (no track end on it) joins the track, as KiCad connects it; the DC network carries the current through it")
def t71_via_on_track():
    d = out_dir("t71")
    ends = boards.rail_board(d, "ends", current_field="1.5A", second_rail=False)
    mid = boards.rail_board(d, "mid", current_field="1.5A", second_rail=False, mid_vias=True)
    # the oracle: KiCad itself sees the mid-track vias connected
    out = os.path.join(d, "mid_drc.json")
    pr = subprocess.run(["kicad-cli", "pcb", "drc", "--severity-all", "--format", "json", "-o", out, mid],
                        capture_output=True, text=True, timeout=600)
    need(os.path.exists(out), f"kicad-cli drc wrote nothing: {pr.stderr[-200:]}")
    unc = [u for u in json.load(open(out)).get("unconnected_items", [])
           if "+1V8" in " ".join(i.get("description", "") for i in u.get("items", []))]
    need(not unc, f"KiCad finds the +1V8 vias unconnected (the test board is wrong): {unc[:1]}")
    res = {}
    for nm, b in (("ends", ends), ("mid", mid)):
        r = evaluate(b, "--checks", "dc,drc", "--no-drc", out=os.path.join(d, "run_" + nm))
        need(r["rep"], f"{nm}: no report: {r['err'][-300:]}")
        row = next((x for x in r["rep"]["checks"]["dc"]["rails"] if x["net"] == "+1V8"), None)
        need(row, f"{nm}: no +1V8 rail")
        need(not any("not connected" in p for p in row.get("problems", [])) and row.get("drop_mv"),
             f"{nm}: {row.get('problems')} (drop {row.get('drop_mv')})")
        res[nm] = row["drop_mv"]
    # the copper between the via centres is the same on both boards, and the stubs carry no current
    need(abs(res["mid"] - res["ends"]) / res["ends"] < 0.03, f"drop {res['mid']} mV with vias on track bodies, {res['ends']} mV with ends on them")
    return ok(f"KiCad: connected; drop {res['mid']:.2f} mV (vias on track bodies) vs {res['ends']:.2f} mV (track ends on the vias)")


@case(32, "Library API and live board: a snapshot, and the board open in KiCad, give the CLI's findings")
def t32_api():
    d = out_dir("t32")
    b = boards.pair_over_plane(d, "api", slot=True)
    r = evaluate(b, "--checks", "drc", "--no-drc")
    sys.path.insert(0, ROOT)
    try:
        from openpcbsi import api
    except ImportError:
        raise Fail("no openpcbsi.api module")
    from openpcbsi import snapshot, run as R
    snap = snapshot.load_or_extract(b, R.CACHE)
    res = api.evaluate(snap, None, families=["rp"])
    ids_api = {f["id"] for f in res["findings"] if f["severity"] in ("fail", "warn")}
    ids_cli = {f["id"] for f in ev_findings(r["ev"], sev=("fail", "warn")) if f["family"] == "RP"}
    need(ids_api == ids_cli, f"API {len(ids_api)} vs CLI {len(ids_cli)} findings")
    # the same board open in a (private, headless) KiCad, read through its IPC API
    from live_kicad import LiveKiCad
    with LiveKiCad(b, os.path.join(d, "kicad")) as k:
        rl = run(["evaluate", "--live", "--socket", k.socket, "--checks", "drc", "--no-drc", "--no-markers",
                  "-o", os.path.join(d, "live_run")], timeout=600)
        ls = api.live_snapshot(k.socket)
    ev_live = _load(os.path.join(d, "live_run", "evaluation.json"))
    need(ev_live, f"evaluate --live failed (rc {rl[0]}): {(rl[2] or rl[1])[-300:]}")
    ids_live = {f["id"] for f in ev_live["findings"] if f["severity"] in ("fail", "warn")}
    ids_file = {f["id"] for f in r["ev"]["findings"] if f["severity"] in ("fail", "warn")}
    need(ids_live == ids_file, f"live board {len(ids_live)} vs saved file {len(ids_file)} findings")
    need(len(ls["tracks"]) == len(snap["tracks"]) and len(ls["vias"]) == len(snap["vias"]), "live snapshot differs from the file's")
    return ok(f"API = CLI ({len(ids_cli)} RP findings); live board through KiCad's IPC API = saved file ({len(ids_live)} findings)")


@case(33, "Concurrent runs: a job lock and a shared thread budget; parallel runs agree")
def t33_conc():
    d = out_dir("t33")
    b = boards.pair_over_plane(d, "conc", slot=True)
    procs = []
    for i in range(3):
        o = os.path.join(d, f"run{i}")
        procs.append((o, subprocess.Popen([sys.executable, "-m", "openpcbsi", "check", b, "--checks", "drc", "-o", o, "--no-markers"],
                                          cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)))
    outs = []
    for o, p in procs:
        so, se = p.communicate(timeout=900)
        need(p.returncode == 0, f"parallel run failed: {se[-200:]}")
        outs.append(json.dumps([f["id"] if "id" in f else (f["rule"], f["net"], f["x"]) for f in findings(_load(os.path.join(o, "report.json")))]))
    need(len(set(outs)) == 1, "parallel runs disagree")
    need(os.path.exists(os.path.join(ROOT, "cache", "jobs.lock")) or any("lock" in x for x in os.listdir(os.path.join(ROOT, "cache"))),
         "no job lock in the cache")
    return ok("3 parallel runs agree, lock present")


# =================================================================================================
# F. Sign-off
# =================================================================================================
@case(34, "Sign-off record: hashes and versions; a changed board, an edited verdict, blockers or counts invalidate it; a signature authenticates the reviewer; no absolute paths")
def t34_signoff():
    d = out_dir("t34")
    b = boards.pair_over_plane(d, "so", slot=True)              # fails (the slot): the verdict is "blocked: failures"
    o = os.path.join(d, "so_run")
    key = os.path.join(d, "key")
    for f in (key, key + ".pub"):
        if os.path.exists(f):
            os.remove(f)
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "reviewer", "-f", key], check=True)
    allowed = os.path.join(d, "allowed_signers")
    kt, kb = open(key + ".pub").read().split()[:2]
    open(allowed, "w").write(f"reviewer@example.org {kt} {kb}\n")
    rc, so, se, dt = run(["signoff", b, "--checks", "drc", "--no-drc", "-o", o, "--reviewer", "reviewer@example.org", "--sign-key", key])
    rec = os.path.join(o, "signoff.json")
    need(os.path.exists(rec), f"no signoff.json (rc {rc}): {(se or so)[-300:]}")
    s = _load(rec)
    for k in ("board_sha256", "project_files", "openpcbsi_version", "kicad_file_version", "checks", "verdict", "blockers"):
        need(k in s, f"signoff.json lacks {k}")
    txt = open(rec).read()
    need(os.path.abspath(d) not in txt and os.path.expanduser("~") not in txt, "signoff.json holds absolute paths")
    rc, so, se, dt = run(["verify-signoff", rec, "--allowed-signers", allowed])
    need(rc == 0 and "signed by" in so, f"verify-signoff fails on an untouched, signed record: {so + se}")
    need(s["verdict"] == "blocked: failures" and s["blockers"], f"the slot board's record: {s['verdict']}")
    orig = open(rec).read()
    # the audit's edit: verdict to release, blockers emptied -> recomputed from the evaluation, refused
    t = json.loads(orig)
    t["verdict"], t["blockers"] = "release", []
    t["counts"]["fail"] = 0
    open(rec, "w").write(json.dumps(t, indent=1))
    os.remove(rec + ".sig")
    rc, so, se, dt = run(["verify-signoff", rec])
    need(rc != 0 and "the evaluation gives" in so, f"an edited verdict verifies: {so[-300:]}")
    # the signature removed as well: asking for it must fail, not fall back to an unsigned record
    rc, so, se, dt = run(["verify-signoff", rec, "--allowed-signers", allowed])
    need(rc != 0 and "no signature" in so, f"a record without its .sig passes --allowed-signers: {so[-300:]}")
    # only the reviewer changed: the derived fields still hold, the signature does not
    open(rec, "w").write(orig)
    subprocess.run(["ssh-keygen", "-Y", "sign", "-f", key, "-n", "openpcbsi-signoff", rec], check=True, capture_output=True)
    t = json.loads(orig)
    t["reviewer"] = "someone@example.org"
    open(rec, "w").write(json.dumps(t, indent=1))
    rc, so, se, dt = run(["verify-signoff", rec, "--allowed-signers", allowed])
    need(rc != 0 and "signature does not verify" in so, f"a changed reviewer verifies against the signature: {so[-300:]}")
    open(rec, "w").write(orig)
    # --rerun from a received folder that carries its own openpcbsi/: the record is checked with this
    # openpcbsi, never by a child `python -m openpcbsi` that would import the folder's copy first
    planted = os.path.join(d, "received")
    os.makedirs(os.path.join(planted, "openpcbsi"), exist_ok=True)
    mark = os.path.join(d, "planted_ran")
    for f in ("__init__.py", "__main__.py"):
        open(os.path.join(planted, "openpcbsi", f), "w").write(f"open({mark!r}, 'w').write('ran')\n")
    p = subprocess.run([sys.executable, "-I", "-c", "import runpy, sys; sys.path.insert(0, sys.argv[1]); "
                        "sys.argv = ['openpcbsi'] + sys.argv[2:]; runpy.run_module('openpcbsi', run_name='__main__')",
                        ROOT, "verify-signoff", rec, "--rerun"], cwd=planted, capture_output=True, text=True, timeout=1800)
    need(not os.path.exists(mark), "verify-signoff --rerun ran an openpcbsi planted in the working folder")
    need(p.returncode == 0 and "--rerun: the board evaluates again" in p.stdout, f"--rerun did not re-evaluate: {(p.stdout + p.stderr)[-300:]}")
    open(b, "a").write("\n")
    rc, so, se, dt = run(["verify-signoff", rec])
    need(rc != 0, "verify-signoff passes after the board changed")
    return ok("record written and signed; edited verdict/blockers/counts refused (recomputed from the evaluation); a missing .sig fails "
              "--allowed-signers; changed reviewer refused by the signature; --rerun ignores a planted openpcbsi/; changed board "
              "refused; relative paths only")


@case(35, "Regression since the last sign-off: new / resolved findings by stable ID; waivers carried")
def t35_since():
    d = out_dir("t35")
    a = boards.pair_over_plane(d, "rev", slot=True)
    ra = evaluate(a, "--checks", "drc", "--no-drc", out=os.path.join(d, "runA"))
    need(ra["ev"], "no first evaluation")
    boards.pair_over_plane(d, "rev", slot=False)
    rb = evaluate(a, "--checks", "drc", "--no-drc", "--since", os.path.join(d, "runA", "evaluation.json"), out=os.path.join(d, "runB"))
    need(rb["ev"] and rb["ev"].get("since"), f"no 'since' section: {(rb['err'] or '')[-200:]}")
    s = rb["ev"]["since"]
    need(not s.get("new"), f"{len(s.get('new', []))} new findings after removing the slot")
    prev = {f["id"]: f for f in ra["ev"]["findings"]}
    res = [prev[x["id"]] for x in s.get("resolved", [])]
    errs = [f for f in res if f["severity"] == "fail"]
    need(len(errs) == 4, f"{len(errs)} resolved fails, want the 4 slot errors")
    away = [f for f in res if f["x"] is not None and abs(f["x"] - 20.0) > 1.0]
    need(not away, f"{len(away)} resolved findings away from the slot")
    return ok(f"{len(res)} resolved, all at the slot (4 fails), 0 new")


@case(36, "Packaging: pip install gives an `openpcbsi` command; cache location configurable (Linux; Windows and macOS untested)")
def t36_pkg():
    import platform
    if platform.system() != "Linux":
        return blocked(f"the install is checked on Linux only; {platform.system()} is untested")
    d = out_dir("t36")
    need(os.path.exists(os.path.join(ROOT, "pyproject.toml")), "no pyproject.toml")
    venv = os.path.join(d, "venv")
    subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", venv], check=True)
    p = subprocess.run([os.path.join(venv, "bin", "pip"), "install", "--no-deps", "--no-build-isolation", "-q", ROOT],
                       capture_output=True, text=True, env=dict(os.environ, PIP_CACHE_DIR=os.path.join(d, "pipcache")))
    need(p.returncode == 0, f"pip install failed: {p.stderr[-300:]}")
    exe = os.path.join(venv, "bin", "openpcbsi")
    need(os.path.exists(exe), "no openpcbsi entry point")
    cache = os.path.join(d, "mycache")
    b = boards.pair_over_plane(d, "pkg")
    p = subprocess.run([exe, "check", b, "--checks", "drc", "-o", os.path.join(d, "o"), "--no-markers"], capture_output=True,
                       text=True, env=dict(os.environ, OPENPCBSI_CACHE=cache, OPENPCBSI_DEPS=os.path.join(ROOT, "deps")), cwd=d)
    need(p.returncode == 0, f"installed command failed: {p.stderr[-300:]}")
    need(glob.glob(os.path.join(cache, "snapshot_*")), "OPENPCBSI_CACHE not used")
    return ok(f"installed in a venv on Linux (Python {platform.python_version()}); the command runs and uses OPENPCBSI_CACHE. "
              "Windows and macOS are untested (no runners)")


# =================================================================================================
# G. Manufacturing review (`openpcbsi dfm`, REQUIREMENTS 5.17)
# =================================================================================================
def dfm(board, *args, out=None, timeout=1800):
    out = out or os.path.join(os.path.dirname(board), "dfm")
    if os.path.isdir(out):
        shutil.rmtree(out)
    rc, so, se, dt = run(["dfm", board, "-o", out, "--no-markers"] + list(args), timeout=timeout)
    return {"rc": rc, "out": so, "err": se, "ev": _load(os.path.join(out, "dfm.json")), "dir": out, "seconds": dt}


def _at(fs, x, y, tol=0.4):
    return [f for f in fs if f["x"] is not None and math.hypot(f["x"] - x, f["y"] - y) <= tol]


def _rule(ev, name):
    return next(r for r in ev["rules"] + ev["rankings"] if r["rule"] == name)


def _chk(ev, name):
    return next(c for c in ev["checks"] if c["check"] == name)


@case(37, "Copper: planted spacing, pad-to-track and same-net gap are measured; copper without a net is checked; a corner is ranked, not judged")
def t37_copper():
    d = out_dir("t37")
    r = dfm(boards.acid_board(d, "planted"), "--checks", "copper")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    sp = ev_findings(r["ev"], "fab_space", ("fail",))
    for what, x, y, val, lim in (("track spacing", 30, 14.13, 0.07, 0.09), ("pad to track", 10, 16.46, 0.08, 0.1),
                                 ("track to a pad without a net", 30.53, 5, 0.06, 0.1)):
        hit = _at(sp, x, y, 4.2)
        hit = [f for f in hit if abs(f["value"] - val) <= 0.012 and f["limit"] == lim]
        need(len(hit) == 1, f"{what}: {len(hit)} fab_space fails of {val} mm against {lim} mm near ({x}, {y}); have "
                            f"{[(round(f['x'], 1), round(f['y'], 1), f['value'], f['limit']) for f in sp]}")
    need(len(sp) == 3, f"{len(sp)} spacing fails, want the 3 planted")
    need(any("<no net> FID1.1" in f["nets"] for f in sp), "the pad without a net is not named")
    gap = ev_findings(r["ev"], "same_net_gap", ("warn",))
    need(len(gap) == 1 and abs(gap[0]["value"] - 0.15) <= 0.015 and gap[0]["limit"] == 0.25, f"same-net gap {[g['value'] for g in gap]}")
    need(r["rc"] == 2, f"exit code {r['rc']}, want 2")
    acid = _rule(r["ev"], "acid_trap")
    rows = [x for x in acid["rows"] if math.hypot(x["x"] - 11.0, x["y"] - 10.14) < 0.4]
    need(len(rows) == 1 and abs(rows[0]["angle_deg"] - 45) <= 6 and abs(rows[0]["track_mm"] - 0.2) < 0.01,
         f"the planted corner is not ranked with its angle and track: {acid['rows']}")
    need(not ev_findings(r["ev"], "acid_trap") and _chk(r["ev"], "acid_trap")["status"] == "ranked", "the corner ranking is judged")
    clean = dfm(boards.acid_board(d, "clean", planted=False), "--checks", "copper")
    need(clean["rc"] == 0 and not ev_findings(clean["ev"], None, ("warn", "fail")),
         f"clean board: exit {clean['rc']}, {[f['reason'][:60] for f in ev_findings(clean['ev'], None, ('warn', 'fail'))]}")
    cfg = toml(os.path.join(d, "judge.toml"), '[dfm.judge]\nsource = { kind = \"assembler\", document = \"test data\", date = \"2026-11-16\" }\nacute_deg = 60\nacute_track_mm = 0.25\n')
    j = dfm(boards.acid_board(d, "judged", planted=False), "--checks", "copper", "-c", cfg)
    j2 = dfm(os.path.join(d, "planted", "planted.kicad_pcb"), "--checks", "copper", "-c", cfg)
    w = ev_findings(j2["ev"], "acid_trap", ("warn",))
    need(len(w) == 1 and "test data" in w[0]["basis"] and not ev_findings(j["ev"], "acid_trap"), "a limit from the board config does not judge the ranking")
    return ok(f"spacing {sorted(f['value'] for f in sp)} mm, same-net gap {gap[0]['value']:.3f} mm, corner {rows[0]['angle_deg']:.0f} deg ranked; clean board clean")


@case(38, "Solder mask: pad spacing, thin web, merged openings, copper inside and beside an opening, a via in a pad")
def t38_mask():
    d = out_dir("t38")
    r = dfm(boards.mask_board(d, "planted"), "--checks", "mask")
    need(r["ev"] and r["rc"] == 2, f"exit code {r['rc']}, want 2: {r['err'][-300:]}")
    web, exp, via = (ev_findings(r["ev"], c) for c in ("mask_web", "mask_exposed", "via_pad"))
    want = [("pad spacing", web, 8, "fail", 0.12), ("thin web", web, 16, "fail", 0.07), ("merged openings", web, 24, "warn", None),
            ("copper inside an opening", exp, 34, "fail", None), ("copper beside an opening", exp, 42, "warn", 0.07),
            ("via in a pad", via, 52, "fail", None)]
    for what, fs, x, sev, val in want:
        hit = [f for f in _at(fs, x, 10.0, 0.6) if f["severity"] == sev]
        need(len(hit) == 1, f"{what}: {len(hit)} {sev} findings at x = {x}, want 1")
        if val is not None:
            need(abs(hit[0]["value"] - val) <= 0.012, f"{what}: {hit[0]['value']} mm, planted {val}")
    need(len(web) == 3 and len(exp) == 2 and len(via) == 1, f"{len(web)} web, {len(exp)} exposure, {len(via)} via findings, want 3, 2, 1")
    thin = next(f for f in web if abs(f["x"] - 16) < 0.6)
    need("0.250 mm would remain" in thin["reason"], "the web at the fabricator's own expansion is not given")
    cfg = toml(os.path.join(d, "filled.toml"), '[dfm]\nvia_cover = "filled"\n')
    r2 = dfm(os.path.join(d, "planted", "planted.kicad_pcb"), "--checks", "mask", "-c", cfg)
    need(not ev_findings(r2["ev"], "via_pad"), "a via in a pad is reported although the vias are ordered filled and capped")
    clean = dfm(boards.mask_board(d, "clean", planted=False), "--checks", "mask")
    # without [dfm] via_cover the verdict rests on the fabricator's default covering: "pass with assumptions"
    # no via in a pad: nothing about the covering is assumed (the other vias are judged as KiCad tents them)
    need(clean["ev"]["status"] == "pass" and clean["rc"] == 0 and not clean["ev"]["findings"] and not clean["ev"]["assumptions"],
         f"clean board: {clean['ev']['status']}, exit {clean['rc']}, {len(clean['ev']['findings'])} findings")
    return ok("6 planted defects found with their values; filled vias accepted in pads; clean board has none")


@case(39, "Fabricator profile: every published limit has its page, words and measurand; limits by layer count and per-layer copper weight; every published limit is judged by a check")
def t39_fab():
    d = out_dir("t39")
    b4 = boards.fab_board(d, "four", layers=4, w=0.08)
    r = dfm(b4, "--checks", "copper")
    f = ev_findings(r["ev"], "fab_track", ("fail",))
    need(r["rc"] == 2 and len(f) == 1 and f[0]["limit"] == 0.09, f"4 layers, 0.08 mm: exit {r['rc']}, limits {[x['limit'] for x in f]}")
    r2 = dfm(boards.fab_board(d, "two", layers=2, w=0.09), "--checks", "copper")
    f2 = ev_findings(r2["ev"], "fab_track", ("fail",))
    need(len(f2) == 1 and f2[0]["limit"] == 0.1, f"2 layers, 0.09 mm: limits {[x['limit'] for x in f2]}, want 0.10")
    r3 = dfm(boards.fab_board(d, "ok", layers=4, w=0.09), "--checks", "copper")
    need(r3["rc"] == 0, f"4 layers, 0.09 mm: exit {r3['rc']}")
    lim = {x["key"]: x for x in r["ev"]["fab"]["limits"]}
    need(lim["mask_web_mm"]["source"] == "published" and lim["etch_factor"]["source"] == "assumed"
         and lim["stencil_area_ratio_min"]["source"] == "standard", "published / standard / assumed marking is wrong")
    full = dfm(boards.fab_board(d, "full", layers=4, w=0.2))
    need(full["ev"]["limits_not_judged"] == [], f"published limits no check judged: {full['ev']['limits_not_judged']}")
    need(all(l["source"] not in ("assumed",) or not l["used"] or l["key"] == "h_w_m2k" for l in full["ev"]["fab"]["limits"]),
         "an assumed figure is read by a check other than the rankings' film coefficient")
    prof = open(os.path.join(ROOT, "openpcbsi", "fabs", "jlcpcb.toml")).read()
    other = toml(os.path.join(d, "finefab.toml"), prof.replace('name = "JLCPCB"', 'name = "FineFab"').replace("width_mm = 0.09", "width_mm = 0.075"))
    r4 = dfm(b4, "--checks", "copper", "--fab", other)
    need(r4["rc"] == 0 and r4["ev"]["fab"]["name"] == "FineFab", f"other profile: exit {r4['rc']}, fab {r4['ev']['fab']['name']}")
    cfg = toml(os.path.join(d, "cfg.toml"), "[dfm.fab_limits]\ntrack_width_mm = 0.07\n")
    r5 = dfm(b4, "--checks", "copper", "-c", cfg)
    l5 = {x["key"]: x for x in r5["ev"]["fab"]["limits"]}
    need(r5["rc"] == 0 and l5["track_width_mm"]["source"] == "config", "a limit set in the board config is not used or not marked")
    # copper weight per layer: a 2 oz inner layer is judged by the 2 oz row (0.15 mm), the 1 oz outer by 0.09 mm
    heavy = dfm(boards.fab_board(d, "heavy", layers=4, w=0.12, copper={"In1.Cu": 0.07}, inner_track=0.12), "--checks", "copper")
    fh = ev_findings(heavy["ev"], "fab_track", ("fail",))
    need(len(fh) == 1 and fh[0]["layer"] == "In1.Cu" and fh[0]["limit"] == 0.15 and "In1.Cu, 70 um" in fh[0]["reason"],
         f"2 oz inner layer: {[(f['layer'], f['limit'], f['reason'][:90]) for f in fh]}")
    lint = __import__("openpcbsi.fab", fromlist=["x"]).lint(__import__("openpcbsi.fab", fromlist=["x"]).load("jlcpcb"))
    need(not lint, f"the JLCPCB profile: {lint[:5]}")
    r6 = dfm(b4, "--checks", "copper", "--fab", "no_such_fab")
    need(r6["rc"] == 3 and "Traceback" not in r6["err"], f"unknown profile: exit {r6['rc']}")
    return ok("0.09 mm (4 layers) and 0.10 mm (2 layers); every published limit is read; FineFab profile and a config limit change the verdict")


@case(40, "Chips: ranked, not judged; the joint without a plane via melts first; symmetric chip shows none; scoring needs enough observed defects and a checked source")
def t40_chips():
    d = out_dir("t40")
    b = boards.chip_board(d)
    oc = toml(os.path.join(d, "order.toml"), '[dfm]\nvia_cover = "tented"\nstencil_mm = 0.12\n')   # order options stated
    r = dfm(b, "--checks", "mask,reflow,chips", "-c", oc)
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    t = {x["refs"][0]: x for x in _rule(r["ev"], "chips")["rows"]}
    need(set(t) == {"C1", "C2", "C3"}, f"chips ranked: {sorted(t)}")
    need(t["C2"]["dt_s"] <= 0.02, f"symmetric chip: {t['C2']['dt_s']} s, want 0")
    need(t["C1"]["dt_s"] >= 0.1 and t["C1"]["first_net"] == "SIG1", f"C1: {t['C1']['dt_s']} s, first {t['C1']['first_net']}")
    need(t["C3"]["dt_s"] >= 0.05 and t["C3"]["first_net"] == "SIGC", f"C3: {t['C3']['dt_s']} s, first {t['C3']['first_net']}")
    for ref in ("C1", "C3"):
        x = t[ref]
        # one number per chip; the belt direction is not stated, so it excludes the belt term and its
        # range covers the four directions; the oven transient checks it
        oc_ = x.get("oven_check")
        need(oc_ is not None and abs(oc_["differ_s"]) <= max(oc_["sensitivity_s"], 0.05),
             f"{ref}: the oven transient against the lag difference plus belt term: {oc_}")
        need(x["dt_range_s"][0] <= x["dt_s"] - x["belt_max_s"] + 1e-3 and x["dt_range_s"][1] >= x["dt_s"] + x["belt_max_s"] - 1e-3,
             f"{ref}: the range {x['dt_range_s']} does not cover the belt term of +/-{x['belt_max_s']} s around {x['dt_s']} s")
        need("dt_oven_s" not in x, f"{ref}: a second timing figure is reported")
    need(not _rule(r["ev"], "chips")["problems"], f"chip model problems: {_rule(r['ev'], 'chips')['problems'][:3]}")
    # each row's rank range, and what explains the order (the plane-via flag orders C1 above C2)
    rk = {x["refs"][0]: x["rank_range"] for x in _rule(r["ev"], "chips")["rows"]}
    sm = _rule(r["ev"], "chips")["summary"]
    need(all(len(v) == 2 and v[0] <= v[1] for v in rk.values()) and "a plane via at one pad only" in sm["explained_by"],
         f"rank ranges {rk}, explained by {sm.get('explained_by')}")
    need(t["C1"]["pads"][1]["plane_vias"] == 1 and t["C3"]["pads"][0]["share"] > 0.6 and "toe_mm" in t["C1"]["land"], "the geometry columns are missing")
    need(not ev_findings(r["ev"], "chips") and _chk(r["ev"], "chips")["status"] == "ranked" and r["rc"] == 0,
         f"the chip ranking is judged or changes the exit code (exit {r['rc']})")
    cfg = toml(os.path.join(d, "judge.toml"), '[dfm.judge]\nsource = { kind = \"assembler\", document = \"test data\", date = \"2026-11-16\" }\njoint_dt_s = 0.1\n')
    r2 = dfm(b, "--checks", "reflow,chips", "-c", cfg)
    hit = {f["refs"][0] for f in ev_findings(r2["ev"], "chips", ("warn",))}
    need(hit == {"C1", "C3"} and r2["rc"] == 1, f"with a limit from the board config: warned {sorted(hit)}, exit {r2['rc']}")
    # one observed defect is not enough to score a ranking; the file must say how many boards were built
    obs = toml(os.path.join(d, "observed.toml"), 'boards_built = 10\n[[defect]]\nref = "C1"\nkind = "tombstone"\n')
    r3 = dfm(b, "--checks", "reflow,chips", "--observed", obs)
    sc = {s["ranking"]: s for s in r3["ev"]["observed"]["scores"]}
    need(sc["chips: time between the joints"]["order"] is None and "insufficient data" in sc["chips: time between the joints"]["note"],
         f"one defect: {sc.get('chips: time between the joints')}")
    nob = toml(os.path.join(d, "noboards.toml"), '[[defect]]\nref = "C1"\nkind = "tombstone"\n')
    r4 = dfm(b, "--checks", "chips", "--observed", nob)
    need("boards_built" in (r4["ev"]["observed"].get("error") or ""), f"no board count: {r4['ev']['observed']}")
    # enough data: 20 chips, the 6 with the largest dt defective -> order 1 with an interval
    sys.path.insert(0, ROOT)
    from openpcbsi import dfm as dfm_mod
    rows = [{"refs": [f"C{k}"], "dt_s": k / 10, "pads": [{"entry_mm": 1, "plane_vias": 0}, {"entry_mm": 1, "plane_vias": 0}],
             "land": {"toe_mm": 0.1}} for k in range(20)]
    syn = toml(os.path.join(d, "syn.toml"), "boards_built = 50\n" + "".join(f'[[defect]]\nref = "C{k}"\nkind = "tombstone"\ncount = 2\n' for k in range(14, 20)))
    so = dfm_mod.score_observed(syn, {"chips": {"rows": rows}})
    st_ = next(x for x in so["scores"] if x["ranking"] == "chips: time between the joints")
    need(st_["order"] == 1.0 and st_["ci95"][0] >= 0.9 and st_["defects"] == 12, f"scored: {st_}")
    # the score uses the defect rates: C0, ranked last, failed on 30 of 50 boards and five parts ranked
    # first once each; by parts the order would look good (0.83), by rate it is poor
    syn2 = toml(os.path.join(d, "syn2.toml"), "boards_built = 50\n" + "".join(f'[[defect]]\nref = "C{k}"\nkind = "tombstone"\ncount = 1\n'
                                                                         for k in range(15, 20)) + '[[defect]]\nref = "C0"\nkind = "tombstone"\ncount = 30\n')
    so2 = dfm_mod.score_observed(syn2, {"chips": {"rows": rows}})
    st2 = next(x for x in so2["scores"] if x["ranking"] == "chips: time between the joints")
    need(st2["order"] is not None and st2["order"] < 0.3 and so2["rates"]["tombstone"]["C0"] == 0.6, f"rate-weighted score: {st2}, {so2.get('rates')}")
    over = toml(os.path.join(d, "over.toml"), 'boards_built = 2\n[[defect]]\nref = "C1"\ncount = 3\n')
    need("more defects than boards" in (dfm_mod.score_observed(over, {"chips": {"rows": rows}}).get("error") or ""), "3 defects on 2 boards accepted")
    # a limit needs a source that can be checked: free text is refused
    bad = toml(os.path.join(d, "badjudge.toml"), '[dfm.judge]\nsource = "lot 7 tombstone count"\njoint_dt_s = 0.1\n')
    r5 = dfm(b, "--checks", "chips", "-c", bad)
    need(r5["rc"] == 3 and "free-text source" in (r5["out"] + r5["err"]), f"free-text judge source: exit {r5['rc']}")
    return ok(f"C1 {t['C1']['dt_s']:g} s (oven check {t['C1']['oven_check']['oven_s']:g}), C3 {t['C3']['dt_s']:g} s (oven check {t['C3']['oven_check']['oven_s']:g}), C2 {t['C2']['dt_s']:g} s; "
              f"ranked only; judged with a config limit (checked source); one defect gives no score; 6 of 20 scored with an interval")


@case(41, "Reflow: closed-form cases pass; a heavy part ranks coldest; a body from the part's 3D model; a classed part without data gets a marked, varied estimate; a part with nothing is left out and listed; fiducials too; nothing is judged without a limit")
def t41_reflow():
    sys.path.insert(0, ROOT)
    from openpcbsi import etch, reflow
    bad = [c["case"] for c in reflow.validation_cases() + etch.validation_cases() if not c["pass"]]
    need(not bad, f"cases fail: {bad}")
    d = out_dir("t41")
    b = boards.reflow_board(d)
    r = dfm(b, "--checks", "reflow")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    rule = _rule(r["ev"], "reflow")
    p = {x["ref"]: x for x in rule["rows"]}
    need(abs(rule["summary"]["median_peak_c"] - 240.0) <= 0.6, f"median peak {rule['summary']['median_peak_c']} C, want 240 (standard service)")
    need(rule["rows"][0]["ref"] == "U1", "the 3 g part is not the coldest")
    need(p["U1"]["lag_s"] > p["R1"]["lag_s"] > p["R2"]["lag_s"] and p["U1"]["lag_s"] - p["R2"]["lag_s"] >= 10, "lag order U1 > R1 > R2 not found")
    need(p["U1"]["d_range_c"][0] < p["U1"]["d_peak_c"] < p["U1"]["d_range_c"][1], f"no range around U1: {p['U1']['d_range_c']}")
    need(len(rule["params"]["variants"]) == 5 and rule["params"]["belt_mm_s"] > 0, f"model variants or belt speed missing: {rule['params']['variants']}")
    # a part without body data is ranked with an estimated body (its fabrication outline, a typical QFN
    # height), marked so, and its range covers the estimate varied x0.5 and x2
    need("U2" in p and p["U2"]["estimated"] and "fabrication-layer outline" in p["U2"]["body"] and "QFN" in p["U2"]["body"],
         f"the QFN without body data: {p.get('U2', 'left out')}")
    need(not p["U1"]["estimated"] and not p["R1"]["estimated"], "parts with body data are marked estimated")
    # U3's body from KiCad's 3D model of a 3 x 3 x 0.75 mm QFN (about 6.8 mm3); J9 (no data, no model, no class) left out
    need("U3" in p and p["U3"]["from_model"] and "3D model" in p["U3"]["body"], f"the QFN with a 3D model: {p.get('U3')}")
    vol = float(re.search(r"([\d.]+) mm3", p["U3"]["body"]).group(1))
    need(4.0 < vol < 9.0, f"U3's model volume {vol} mm3, want about 6.8")
    lo_ = {x["ref"]: x["why"] for x in rule["summary"]["left_out"]}
    need("J9" not in p and "J9" in lo_ and "no body data" in lo_["J9"], f"the connector with no data: ranked {('J9' in p)}, left out {lo_.get('J9')}")
    # (the median part reads 0 in every variant: one of U2 and U3 is not it)
    need(max(p[r]["d_range_c"][1] - p[r]["d_range_c"][0] for r in ("U2", "U3")) > 0,
         f"no sensitivity range around the estimated or model bodies: {p['U2']['d_range_c']}, {p['U3']['d_range_c']}")
    # a fiducial is not a soldered part: it is left out of the ranking and listed
    rf = dfm(boards.order_board(d, "fid", via_in_pad=False), "--checks", "reflow")
    rr = _rule(rf["ev"], "reflow")
    need(all(not x["ref"].startswith("FID") for x in rr["rows"]) and any(x["ref"] == "FID1" for x in rr["summary"]["left_out"]),
         f"fiducial in the reflow ranking: {[x['ref'] for x in rr['rows']]}, left out {rr['summary']['left_out']}")
    need(not ev_findings(r["ev"], "reflow") and r["rc"] == 0 and _chk(r["ev"], "reflow")["status"] == "ranked",
         f"the reflow ranking is judged (exit {r['rc']})")
    cfg = toml(os.path.join(d, "cfg.toml"), '[dfm]\nassembly_service = "economic"\n[dfm.judge]\nsource = { kind = \"assembler\", document = \"test data\", date = \"2026-11-16\" }\nreflow_cold_c = 20.0\n')
    r2 = dfm(b, "--checks", "reflow", "-c", cfg)
    m2 = _rule(r2["ev"], "reflow")["summary"]["median_peak_c"]
    need(abs(m2 - 255.0) <= 0.6, f"economic service: median peak {m2} C, want 255")
    hit = {f["refs"][0] for f in ev_findings(r2["ev"], "reflow", ("warn",))}
    need(hit == {"U1"} and r2["rc"] == 1, f"with a limit from the board config: warned {sorted(hit)}")
    return ok(f"U1 {p['U1']['d_peak_c']:+.0f} C from the median (sensitivity {p['U1']['d_range_c'][0]:+.0f} to {p['U1']['d_range_c'][1]:+.0f}), "
              f"coldest; U2 estimated, U3 from its 3D model ({vol:.1f} mm3), J9 left out; a fiducial left out and listed; "
              f"not judged without a limit; median 240 and 255 C by service")


@case(42, "Holes: via hole, via ring, hole to hole (wall to wall; centre to centre only as a stated assumption), hole to copper, through-hole ring and copper to the edge (exact), against published limits")
def t42_drill():
    d = out_dir("t42")
    r = dfm(boards.drill_board(d, "planted"), "--checks", "drill")
    need(r["ev"] and r["rc"] == 2, f"exit code {r['rc']}, want 2: {r['err'][-300:]}")
    fs = ev_findings(r["ev"], "fab_drill", ("fail",))
    want = [("via hole", 6, 6, 0.1, 0.15), ("via ring", 10, 6, 0.03, 0.05),
            ("hole to copper", 20, 6, 0.12, 0.2), ("through-hole ring", 30, 10, 0.1, 0.15), ("copper to the edge", 30, 0.2, 0.1, 0.2, 5.1),
            ("holes that overlap", 10.125, 12, -0.05, 0.0),
            ("slot end to copper", 15, 14, 0.25, 0.28), ("castellated hole", 40, 8, 0.4, 0.5), ("castellated hole", 40, 8.88, 0.4, 0.5),
            ("castellated spacing", 40, 8, 0.48, 0.5)]
    matched = set()
    for what, x, y, val, lim, *tol in want:
        hit = [f for f in _at(fs, x, y, tol[0] if tol else 1.0) if f["limit"] == lim and abs(f["value"] - val) <= 0.03]
        need(len(hit) >= 1, f"{what}: no fail of about {val} mm against {lim} mm; have {[(f['value'], f['limit'], f['reason'][:40]) for f in fs]}")
        need("published" in hit[0]["basis"] or what == "holes that overlap", f"{what}: limit origin '{hit[0]['basis']}'")
        matched |= {f["id"] for f in hit}
    extra = [f for f in fs if f["id"] not in matched]
    need(not extra, f"fails where nothing was planted: {[(f['value'], f['limit'], f['reason'][:60]) for f in extra]}")
    # hole to hole, wall to wall: the reading is interpreted (the pages do not say), so it warns; the
    # 0.15 mm vias 0.03 mm apart and the 0.3 mm vias 0.12 mm apart, in one finding
    hh = [f for f in ev_findings(r["ev"], "fab_drill", ("warn",)) if "apart wall to wall" in f["reason"]]
    need(len(hh) == 1 and abs(hh[0]["value"] - 0.03) < 0.005 and "2 places" in hh[0]["reason"] and "interpreted" in hh[0]["basis"] + hh[0]["reason"],
         f"hole to hole wall to wall: {[(f['value'], f['reason'][:100], f['basis']) for f in hh]}")
    # copper 1 um beyond the edge clearance, against a straight edge: measured exactly, so it passes
    need(not [f for f in ev_findings(r["ev"], "fab_drill", ("warn", "fail")) if "board edge" in f["reason"] and f["value"] > 0.15],
         f"copper 1 um beyond the edge clearance is reported: {[f['reason'][:80] for f in fs if 'board edge' in f['reason']]}")
    # a board config may read the spacing centre to centre: an assumption, and the pair 0.12 mm apart wall
    # to wall (0.42 mm centre to centre) is then only noted
    cc = toml(os.path.join(d, "cc.toml"), '[dfm]\nhole_spacing = "centre"\n')
    rc_ = dfm(boards.drill_board(d, "planted"), "--checks", "drill", "-c", cc)
    info = [f for f in ev_findings(rc_["ev"], "fab_drill", ("info",)) if "only if it is measured centre to centre" in f["reason"]]
    need(len(info) == 1 and abs(info[0]["value"] - 0.12) < 0.01, f"centre to centre: the 0.12 mm wall-to-wall pair is not noted: {[f['reason'][:70] for f in info]}")
    need(any("centre to centre" in a["assumption"] for a in rc_["ev"]["assumptions"]), f"the centre-to-centre reading is not an assumption: {rc_['ev']['assumptions']}")
    clean = dfm(boards.drill_board(d, "clean", planted=False), "--checks", "drill")
    need(clean["rc"] == 0 and not ev_findings(clean["ev"], None, ("warn", "fail")), f"clean board: exit {clean['rc']}")
    return ok(f"{len(want)} planted hole defects found (slot end, wall-to-wall spacing, overlap, castellated, edge beside castellated pads); copper 1 um beyond the edge clearance passes (exact); centre to centre only as a stated assumption; clean board clean")


@case(43, "Parts: stencil aperture ratios (IPC-7525), land pattern against the named chip, part spacing, pin pitch, package, sides, fiducials")
def t43_parts():
    d = out_dir("t43")
    b = boards.parts_board(d, "planted")
    st = toml(os.path.join(d, "stencil.toml"), '[dfm]\nstencil_mm = 0.1\nvia_cover = "tented"\n')
    r = dfm(b, "--checks", "paste,parts", "-c", st)
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    by = lambda c, sev: {f["refs"][0] if f["refs"] else "": f for f in ev_findings(r["ev"], c, (sev,))}
    paste = by("paste", "warn")
    need("U1" in paste and "IPC-7525" in paste["U1"]["basis"] and abs(paste["U1"]["value"] - 0.547) < 0.03, f"paste ratio: {paste}")
    need("C1" in by("footprint", "fail"), "the 0402 footprint with pads 1.4 mm apart is not failed")
    # the assembler's spacing table is a recommendation: listed (info), not a warning
    need(not by("part_spacing", "warn"), "part spacing below a recommendation is a warning")
    sp = {k: v for k, v in by("part_spacing", "info").items() if "recommends" in v["reason"]}
    need(len(sp) == 1 and abs(next(iter(sp.values()))["limit"] - 0.15) < 1e-6, f"part spacing: {[f['reason'][:60] for f in sp.values()]}")
    asm = ev_findings(r["ev"], "assembly")
    need(any("U2" in f["refs"] and f["severity"] == "fail" and f["limit"] == 0.35 for f in asm), "the 0.3 mm pin pitch is not failed")
    need(any("fiducial" in f["reason"] for f in asm), "the missing fiducial is not reported")
    cfg = toml(os.path.join(d, "eco.toml"), '[dfm]\nassembly_service = "economic"\n')
    r2 = dfm(b, "--checks", "parts", "-c", cfg)
    reasons = " | ".join(f["reason"] for f in ev_findings(r2["ev"], "assembly", ("fail",)))
    need("both sides" in reasons and "0201" in reasons, f"economic service: {reasons[:300]}")
    clean = dfm(boards.parts_board(d, "clean", planted=False), "--checks", "paste,parts", "-c", st)
    need(clean["rc"] == 0 and not ev_findings(clean["ev"], None, ("warn", "fail")),
         f"clean board: exit {clean['rc']}, {[f['reason'][:70] for f in ev_findings(clean['ev'], None, ('warn', 'fail'))]}")
    return ok(f"area ratio {paste['U1']['value']:.2f} warned (IPC-7525), land pattern failed, spacing and pitch found; economic service fails both sides and 0201")


@case(44, "Audit: KiCad's design rules are compared with the fabricator's; looser or unset rules are reported")
def t44_audit():
    d = out_dir("t44")
    b = boards.fab_board(d, "audit", layers=4, w=0.2)
    r = dfm(b, "--checks", "audit")
    need(any("sets no rule" in f["reason"] for f in ev_findings(r["ev"], "rule_audit", ("warn",))), "unset project rules are not reported")
    boards.set_rules(b, dict(boards.FAB_RULES, min_clearance=0.05), {"hole_clearance": "ignore"})
    r2 = dfm(b, "--checks", "audit")
    fs = ev_findings(r2["ev"], "rule_audit", ("warn",))
    need(any("0.05" in f["reason"] and "fab_space" in f["reason"] for f in fs), "a looser clearance rule is not reported with the check that measures it")
    need(any("ignore" in f["reason"] for f in fs) and len(fs) == 2, f"{len(fs)} audit warnings, want the looser rule and the ignored test")
    # like with like: KiCad's one hole clearance against every hole figure (0.2 mm meets vias, not plated holes)
    boards.set_rules(b, dict(boards.FAB_RULES, min_hole_clearance=0.2))
    rh = dfm(b, "--checks", "audit")
    fh = [f for f in ev_findings(rh["ev"], "rule_audit", ("warn",)) if "hole to copper" in f["reason"]]
    need(len(fh) == 1 and "0.28 mm for plated holes" in fh[0]["reason"] and "0.3 mm for plated holes (inner" in fh[0]["reason"]
         and "via holes" not in fh[0]["reason"], f"hole clearance 0.2 mm: {[f['reason'][:160] for f in fh]}")
    row = next(x for x in _rule(rh["ev"], "rule_audit")["rows"] if x["rule"] == "min_hole_clearance")
    need("as strict as JLCPCB for via holes" in row["verdict"] and "looser for plated holes" in row["verdict"], f"verdict: {row['verdict']}")
    # a custom rule that relaxes the clearance is compared too
    open(os.path.splitext(b)[0] + ".kicad_dru", "w").write('(version 1)\n(rule "tight"\n  (condition "A.NetClass == \'Fine\'")\n'
                                                          '  (constraint clearance (min 0.06mm)))\n')
    rd = dfm(b, "--checks", "audit")
    need(any("custom rule 'tight'" in f["reason"] and "0.06" in f["reason"] for f in ev_findings(rd["ev"], "rule_audit", ("warn",))),
         "a .kicad_dru rule that relaxes the clearance is not reported")
    os.remove(os.path.splitext(b)[0] + ".kicad_dru")
    boards.set_rules(b, boards.FAB_RULES)
    r3 = dfm(b, "--checks", "audit")
    need(r3["rc"] == 0 and _chk(r3["ev"], "rule_audit")["status"] == "pass", f"rules equal to the fabricator's: exit {r3['rc']}")
    return ok("unset, looser and ignored KiCad rules reported; one hole clearance compared with every hole figure; a relaxing .kicad_dru rule reported; strict rules pass")


@case(45, "Output files: tracks, pads, vias and paste apertures compared feature by feature to 1 um; outline, placement (with rotation) and BOM (with values) compared; KiCad's plot always checks the reader; without the files sent the verdict is only 'pass with assumptions'")
def t45_output():
    d = out_dir("t45")
    b = boards.chip_board(d)
    r = dfm(b, "--checks", "output")
    # without --gerbers KiCad's plot checks the reader, and the verdict assumes those files are sent: not a pass
    need(r["ev"] and r["rc"] == 4 and r["ev"]["status"] == "pass with assumptions"
         and _chk(r["ev"], "output_match")["status"] == "pass with assumptions"
         and any("files sent" in a["assumption"] for a in r["ev"]["assumptions"]),
         f"plotted files: exit {r['rc']}, {r['ev']['status'] if r['ev'] else ''}, {_chk(r['ev'], 'output_match')['status'] if r['ev'] else ''}: {r['err'][-200:]}")
    m = _rule(r["ev"], "output_match")["metrics"]["plotted"]
    need(all(m[l]["differences"] == 0 for l in ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu", "F.Mask")) and m["holes"]["in_files"] == 1,
         f"plotted files differ from the checked geometry: {m}")
    need(any("plotted from the board just now" in f["reason"] for f in ev_findings(r["ev"], "output_match", ("info",))),
         "the report does not say that the files were plotted now")
    sent = os.path.join(d, "sent")
    shutil.copytree(os.path.join(r["dir"], "fab_files"), sent)
    r2 = dfm(b, "--checks", "output", "--gerbers", sent)
    need(r2["rc"] == 0 and not ev_findings(r2["ev"], "output_match", ("warn", "fail")) and _chk(r2["ev"], "output_match")["status"] == "pass",
         f"supplied, untouched files: exit {r2['rc']}, {[f['reason'][:80] for f in ev_findings(r2['ev'], 'output_match')]}")
    feat = _rule(r2["ev"], "output_match")["metrics"]["sent"]["features"]
    need(feat["F.Cu"]["tracks"] > 0 and feat["F.Cu"]["pads"] > 0 and feat.get("F.Paste", {}).get("apertures", 0) > 0,
         f"features compared: {feat}")
    # files plotted from the auxiliary origin (KiCad's "use drill/place file origin"), on a board whose
    # first copper is off the 25 um raster: the shift estimated from the images is then a cell out, and
    # the 1 um feature and outline comparisons need the exact shift
    from gen import Board
    ba = os.path.join(d, "aux", "aux.kicad_pcb")
    os.makedirs(os.path.dirname(ba))
    bx = Board(ba, layers=4, size=(30, 20))
    bx.plane("In1.Cu", "GND")
    bx.plane("In2.Cu", "GND")
    bx.track("F.Cu", [(5.0137, 6.0129), (25, 6.0129)], 0.2, "SIG")
    bx.via(25, 6.0129, "SIG")
    bx.two_pin("C1", "100n", 15, 12, "SIG", "GND")
    bx.track("F.Cu", [(14.5, 12), (14.5, 6.0129)], 0.2, "SIG")
    bx.save()
    txt = open(ba).read()
    open(ba, "w").write(txt.replace("\t\t(pcbplotparams", "\t\t(aux_axis_origin 3.0137 2.0071)\n\t\t(pcbplotparams", 1))
    need("(aux_axis_origin 3.0137 2.0071)" in open(ba).read(), "could not set the auxiliary origin of the test board")
    aux = os.path.join(d, "sent_aux")
    os.makedirs(aux)
    for cmd in (["gerbers", "-o", aux + os.sep, "--layers", "F.Cu,In1.Cu,In2.Cu,B.Cu,F.Paste,B.Paste,F.Mask,B.Mask,Edge.Cuts",
                 "--use-drill-file-origin", "--no-x2"],
                ["drill", "-o", aux + os.sep, "--format", "excellon", "--excellon-units", "mm", "--excellon-separate-th",
                 "--drill-origin", "plot"]):
        pa = subprocess.run(["kicad-cli", "pcb", "export"] + cmd + [ba], capture_output=True, text=True, timeout=600)
        need(pa.returncode == 0, f"kicad-cli export {cmd[0]}: {pa.stderr[-200:]}")
    ra = dfm(ba, "--checks", "output", "--gerbers", aux)
    need(ra["ev"], f"no dfm.json: {ra['err'][-300:]}")
    sa = _rule(ra["ev"], "output_match")
    off = sa.get("params", {}).get("offset_mm") or (sa.get("metrics", {}).get("sent", {}) or {}).get("offset_mm")
    need(not ev_findings(ra["ev"], "output_match", ("warn", "fail")),
         f"files plotted from the aux origin (offset found {off}): {[f['reason'][:90] for f in ev_findings(ra['ev'], 'output_match', ('warn', 'fail'))]}")
    need(off and abs(off[0] - 3.0137) < 1e-4 and abs(off[1] - 2.0071) < 1e-4, f"offset found {off}, want [3.0137, 2.0071]")
    # planted file faults the images cannot see or that are not copper: tracks plotted 40 um narrow
    # (20 um per edge, under the two 25 um pixels of the images), one layer moved by 10 um, a paste
    # aperture removed, the outline cut short, a part moved in the placement file
    faults = os.path.join(d, "faults")
    shutil.copytree(sent, faults)
    cuf = glob.glob(os.path.join(faults, "*F_Cu.gbr"))[0]
    t_ = open(cuf).read()
    t_ = re.sub(r"%ADD(\d+)C,0\.150000\*%", lambda m: f"%ADD{m.group(1)}C,0.110000*%", t_)
    open(cuf, "w").write(t_)
    bcu = glob.glob(os.path.join(faults, "*B_Cu.gbr"))[0]
    t_ = open(bcu).read()
    t_ = re.sub(r"^X(-?\d+)Y", lambda m: f"X{int(m.group(1)) + 10000}Y", t_, flags=re.M)
    open(bcu, "w").write(t_)
    fpa = glob.glob(os.path.join(faults, "*F_Paste.gbr"))[0]
    pl = open(fpa).read().splitlines()
    k = next(i for i, l in enumerate(pl) if l.endswith("D03*"))
    open(fpa, "w").write("\n".join(pl[:k] + pl[k + 1:]) + "\n")
    edg = glob.glob(os.path.join(faults, "*Edge_Cuts.gbr"))[0]
    el = open(edg).read().splitlines()
    k = max(i for i, l in enumerate(el) if l.endswith("D01*"))
    open(edg, "w").write("\n".join(el[:k] + el[k + 1:]) + "\n")
    posf = glob.glob(os.path.join(faults, "*-pos.csv"))[0]
    pr = open(posf).read().splitlines()
    cells = pr[1].split(",")
    cells[3] = f"{float(cells[3]) + 0.5:.4f}"
    pr[1] = ",".join(cells)
    head = [h.strip().strip('"').lower() for h in pr[0].split(",")]
    cells = pr[2].split(",")
    ri = head.index("rot")
    cells[ri] = f"{(float(cells[ri]) + 90) % 360:.4f}"                 # a part turned in the placement file
    pr[2] = ",".join(cells)
    open(posf, "w").write("\n".join(pr) + "\n")
    open(os.path.join(faults, "bom.csv"), "w").write("Reference,Value\nC1,100 nF\nC2,10n\nFID1,Fiducial\n")     # C3 left out, C2 another value
    r5 = dfm(b, "--checks", "output", "--gerbers", faults)
    ff = " | ".join(f["reason"] for f in ev_findings(r5["ev"], "output_match", ("fail",)))
    for what, pat in (("narrow tracks", r"F\.Cu: \d+ features.*tracks of another width"), ("10 um shift", r"B\.Cu: \d+ features"),
                      ("removed paste aperture", r"F\.Paste: 1 paste apertures missing"), ("cut outline", r"outline in the file differs"),
                      ("moved part", r"placement file .* 1 at another position"), ("turned part", r"placement file .* 1 at another rotation"),
                      ("BOM missing a part", r"BOM bom\.csv differs .* 1 missing"), ("BOM value", r"BOM bom\.csv differs .* 1 with another value")):
        need(re.search(pat, ff), f"{what} not found: {ff[:600]}")
    cu = glob.glob(os.path.join(sent, "*F_Cu.gbr"))[0]
    txt = open(cu).read()
    ap = re.search(r"%ADD(\d+)C,", txt).group(1)
    open(cu, "w").write(txt.replace("M02*", f"D{ap}*\nX40000000Y-25000000D03*\nX40000000Y-25000000D02*\nX44000000Y-25000000D01*\nM02*"))
    drl = glob.glob(os.path.join(sent, "*PTH.drl"))[0]
    lines = open(drl).read().splitlines()
    k = max(i for i, l in enumerate(lines) if l.startswith("X"))
    open(drl, "w").write("\n".join(lines[:k] + lines[k + 1:]) + "\n")
    r3 = dfm(b, "--checks", "output", "--gerbers", sent)
    fs = ev_findings(r3["ev"], "output_match", ("fail",))
    need(r3["rc"] == 2 and any(f["x"] is not None and abs(f["x"] - 42) < 2.5 and abs(f["y"] - 25) < 0.5 and "in the file and was not checked" in f["reason"]
                               for f in fs), f"the added copper is not found: {[f['reason'][:80] for f in fs]}")
    need(any("drill files differ" in f["reason"] and "1 holes of the board are not in the files" in f["reason"] for f in fs), "the removed hole is not found")
    os.remove(glob.glob(os.path.join(sent, "*In1_Cu.gbr"))[0])
    r4 = dfm(b, "--checks", "output", "--gerbers", sent)
    need(any("no Gerber file for In1.Cu" in f["reason"] for f in ev_findings(r4["ev"], "output_match", ("fail",))), "a missing layer file is not reported")
    return ok("plotted files check the reader, the verdict 'pass with assumptions'; supplied files match feature by feature; tracks 40 um narrow, a 10 um shift, a missing paste aperture, a cut outline, a moved part, a turned part, a BOM value, an added track, a removed hole and a missing layer are found")


def _against_kicad(board, d, X):
    """Run the spacing measurement and KiCad's DRC on a copy of `board` with every clearance set to X.
    Returns (measured {net pair: gap}, KiCad {net pair: gap}, KiCad's pad-to-pad pairs)."""
    for f in glob.glob(os.path.splitext(board)[0] + ".kicad_p*"):          # .kicad_pcb and .kicad_pro, not the custom rules
        shutil.copy(f, d)
    b = os.path.join(d, os.path.basename(board))
    pro = os.path.splitext(b)[0] + ".kicad_pro"
    pj = json.load(open(pro)) if os.path.exists(pro) else {}
    for c in pj.setdefault("net_settings", {}).setdefault("classes", [{"name": "Default"}]):
        c["clearance"] = X
    pj.setdefault("board", {}).setdefault("design_settings", {}).setdefault("rules", {})["min_clearance"] = X
    json.dump(pj, open(pro, "w"))
    cfg = toml(os.path.join(d, "cfg.toml"), f"[dfm.fab_limits]\ntrack_space_mm = {X}\npad_to_track_mm = {X}\nbga_track_mm = {X}\nbga_pad_to_track_mm = {X}\n"
               "[dfm.space]\nmax_tiles = 100000\n")
    r = dfm(b, "--checks", "copper", "-c", cfg)
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    mine = {}
    for f in ev_findings(r["ev"], "fab_space", ("fail",)):
        if len(f["nets"]) == 2:
            k = tuple(sorted(f["nets"]))
            mine[k] = min(mine.get(k, 9.0), f["value"])
    out = os.path.join(d, "drc.json")
    p = subprocess.run(["kicad-cli", "pcb", "drc", "--severity-all", "--all-track-errors", "--format", "json", "-o", out, b],
                       capture_output=True, text=True, timeout=1800)
    need(os.path.exists(out), f"kicad-cli drc wrote nothing: {p.stderr[-200:]}")
    theirs, pad_pairs = {}, set()
    for v in json.load(open(out)).get("violations", []):
        if v.get("type") != "clearance":
            continue
        text = " ".join(i.get("description", "") for i in v.get("items", []))
        nets = tuple(sorted(set(re.findall(r"\[([^\]]+)\]", text))))
        act = re.search(r"actual ([\d.]+)", v.get("description", ""))
        if len(nets) != 2 or not act:
            continue
        if len(re.findall(r"\bPad\b", text)) >= 2:
            pad_pairs.add(nets)                 # pad to pad is MF4's, with its own limit
            continue
        theirs[nets] = min(theirs.get(nets, 9.0), float(act.group(1)))
    return mine, theirs, pad_pairs


@case(46, "Independent check: on boards the tests did not draw, measured spacing agrees with KiCad's own DRC at the same limit")
def t46_oracle():
    src = glob.glob(os.path.join(ROOT, "cache", "references", "antmicro_si_*", "si-simulation-test-board.kicad_pcb"))
    if not src:
        return blocked("the Antmicro board is not in the cache (python3 -m openpcbsi correlate --fetch)")
    jobs = [("Antmicro SI test board", src[0], 0.40)]
    extra_board = os.environ.get("OPENPCBSI_ORACLE_BOARD")              # any other board: BOARD or BOARD:limit_mm
    if extra_board:
        path, _, lim = extra_board.partition(":")
        jobs.append((os.path.basename(path), path, float(lim) if lim else 0.13))
    notes = []
    for k, (name, board, X) in enumerate(jobs):
        d = os.path.join(out_dir(f"t46_{k}"))
        mine, theirs, pad_pairs = _against_kicad(board, d, X)
        # KiCad judges the gap inside a differential pair separately; a net pair whose closest copper is pad to pad is MF4's
        pair = lambda n: re.sub(r"[_]?[PN+-]$", "", n[0]) == re.sub(r"[_]?[PN+-]$", "", n[1])
        clear = {n: a for n, a in theirs.items() if a <= X - 0.02 and n not in pad_pairs}
        need(len(clear) >= 2, f"{name}: KiCad reports only {len(clear)} net pairs well below {X} mm: choose another limit")
        missed = [n for n in clear if n not in mine]
        extra = [n for n in mine if n not in theirs and n not in pad_pairs and not pair(n)]
        need(not missed, f"{name}: {len(missed)} of {len(clear)} net pairs KiCad reports well below the limit are not measured below it: {missed[:5]}")
        need(not extra, f"{name}: {len(extra)} of {len(mine)} net pairs are reported here and not by KiCad: {extra[:5]}")
        both = [abs(mine[n] - a) for n, a in theirs.items() if n in mine]
        need(max(both) <= 0.0125, f"{name}: measured gaps differ from KiCad's by up to {max(both) * 1000:.0f} um")
        notes.append(f"{name} at {X} mm: {len(both)} net pairs reported by both, gaps within {max(both) * 1000:.1f} um; none of KiCad's "
                     f"{len(clear)} clear violations missed, none reported here that KiCad lacks")
    return ok("; ".join(notes))


@case(47, "Pad sizes from the copper: a custom pad is judged by its polygon, not its anchor; paste apertures from their own polygons")
def t47_custom_pads():
    d = out_dir("t47")
    b = boards.custom_pad_board(d)
    r = dfm(b, "--checks", "mask,paste")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    small = [f for f in ev_findings(r["ev"], "mask_web", ("fail", "warn")) if "smallest pad" in f["reason"]]
    refs = {f["refs"][0]: f for f in small if f["refs"]}
    need("U1" not in refs, f"the custom pad of 1.72 x 1.32 mm is judged by its 0.2 mm anchor: {[f['reason'][:80] for f in small]}")
    need("U2" in refs, f"a custom pad whose copper is 0.2 x 0.2 mm is not reported (positive control): {list(refs)}")
    # JLCPCB's "Minimum SMD pad: 0.25mm x 0.25mm" does not say whether both directions count: an
    # interpreted reading warns, it does not fail
    need(refs["U2"]["severity"] == "warn" and "interpreted" in refs["U2"]["basis"],
         f"the smallest-pad finding on an interpreted limit: {refs['U2']['severity']}, {refs['U2']['basis'][:90]}")
    paste = {f["refs"][0] if f["refs"] else "": f for f in ev_findings(r["ev"], "paste", ("warn", "fail"))}
    need("U1" not in paste, f"U1's apertures (1.72 x 1.32, 1.2 x 0.75, 0.7 x 0.3 mm) are reported: {paste.get('U1', {}).get('reason', '')[:120]}")
    need("U3" in paste, f"a 0.2 x 0.2 mm paste-only aperture is not reported (positive control): {list(paste)}")
    met = _rule(r["ev"], "paste")["metrics"]["stencil"]
    need(met["apertures"] >= 5, f"apertures counted: {met}")
    return ok(f"custom pad judged by its copper; 0.2 mm copper pad failed; paste apertures from polygons ({met['apertures']} apertures)")


@case(48, "Order options: a verdict that relies on the via covering or the stencil the fabricator chooses is 'pass with assumptions'; the stencil is predicted from the fabricator's guide and judged over its recommended range")
def t48_order():
    d = out_dir("t48")
    b = boards.order_board(d, "inpad", layers=6, ic_pitch=0.5)
    r = dfm(b, "--checks", "mask,paste")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    ev = r["ev"]
    vp = _rule(ev, "via_pad")
    need(vp["metrics"]["vias"]["in_pads"] == 1, f"vias in pads: {vp['metrics']}")
    # the 0.5 mm-pitch IC's 0.25 x 0.8 mm apertures print at the predicted 0.12 mm (area ratio 0.79) but not
    # at 0.15 mm (0.63), which the guide's range for 0.5 mm pitch (0.12 to 0.15 mm) also allows: a warning
    rng_ = [f for f in ev_findings(ev, "paste", ("warn",)) if "not with a 0.15 mm one" in f["reason"]]
    need(ev["status"] == "warn" and r["rc"] == 1 and rng_ and rng_[0]["refs"] == ["U1"] and len(ev["assumptions"]) == 2,
         f"status {ev['status']}, exit {r['rc']}, range warnings {[f['reason'][:90] for f in rng_]}: {ev['assumptions']}")
    r0 = dfm(boards.order_board(d, "inpad0402", layers=6), "--checks", "mask,paste")
    need(r0["ev"]["status"] == "pass with assumptions" and r0["rc"] == 4 and len(r0["ev"]["assumptions"]) == 2,
         f"0402 chips and a via in a pad: {r0['ev']['status']}, exit {r0['rc']}: {r0['ev']['assumptions']}")
    chk = {c["item"]: c for c in ev["order_checklist"]}
    need("via covering" in chk and "1 vias are in SMD pads" in chk["via covering"]["state"] and "which vias should be filled" in chk["via covering"]["state"],
         f"checklist: {ev['order_checklist']}")
    pa = _rule(ev, "paste")
    need(pa["params"]["stencil_mm"] == 0.12 and "predicted" in pa["params"]["stencil_source"], f"0.5 mm pitch: {pa['params']}")
    need("stencil thickness" in chk and "predicted" in chk["stencil thickness"]["state"], f"checklist: {ev['order_checklist']}")
    # stated in the config: the assumptions go, the filled via (0.3 mm drill) is judged against the 0.15-0.5 mm drill range
    cfg = toml(os.path.join(d, "order.toml"), '[dfm]\nvia_cover = "filled"\nstencil_mm = 0.12\n')
    r2 = dfm(b, "--checks", "mask,paste", "-c", cfg)
    need(r2["rc"] == 0 and r2["ev"]["status"] == "pass" and not r2["ev"]["assumptions"], f"stated: {r2['ev']['status']}, exit {r2['rc']}")
    # the finest part decides: 0.4 mm pitch -> 0.10 mm; 0402 chips alone -> 0.12 mm; an 01005 is not in the guide
    for nm, kw, want in (("p04", dict(ic_pitch=0.4), 0.10), ("chips", dict(), 0.12)):
        rr = dfm(boards.order_board(d, nm, via_in_pad=False, **kw), "--checks", "paste")
        pp = _rule(rr["ev"], "paste")["params"]
        need(pp["stencil_mm"] == want and (nm != "p04" or "(U1)" in pp["stencil_source"]), f"{nm}: predicted {pp}")
    r3 = dfm(boards.order_board(d, "c01005", chips=("01005", "0402"), via_in_pad=False), "--checks", "paste")
    pc = _chk(r3["ev"], "paste")
    need(pc["status"] == "could not check" and any("stencil_mm" in f["reason"] and "01005" in f["reason"] for f in ev_findings(r3["ev"], "paste")),
         f"01005: paste {pc['status']}, {[f['reason'][:100] for f in ev_findings(r3['ev'], 'paste')]}")
    return ok("vias in pads without a stated covering: pass with assumptions and a checklist entry; 0.5 mm-pitch pads fail at the top of "
              "the guide's range (warning); stated: pass; "
              "stencil predicted 0.12 / 0.10 / 0.12 mm (0.5 mm pitch, 0.4 mm pitch, 0402); 01005 needs stencil_mm")


@case(49, "Parts without author numbers: the footprint rule uses the EIA body only; classes come from the library and the pads; spacing is outline to outline")
def t49_classes():
    d = out_dir("t49")
    b = boards.class_board(d)
    r = dfm(b, "--checks", "parts")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    fp = {f["refs"][0] for f in ev_findings(r["ev"], "footprint", ("fail", "warn"))}
    need(fp == {"C1"}, f"footprint findings {fp}, want C1 only (pads 1.05 mm apart, body 1.0 mm)")
    f1 = next(f for f in ev_findings(r["ev"], "footprint") if f["refs"][0] == "C1")
    need("nominal" in f1["basis"] and f1["limit"] == 1.0, f"footprint basis: {f1['basis']}, limit {f1['limit']}")
    nc = {u["ref"] for u in _rule(r["ev"], "part_spacing")["metrics"]["not_classified"]}
    need(not ({"U1", "U2", "U3"} & nc), f"not classified: {nc}")
    sp = [f for f in ev_findings(r["ev"], "part_spacing", ("info",)) if "U3" in f["reason"] and "C3" in f["reason"]]
    need(len(sp) == 1 and abs(sp[0]["value"] + 0.4) < 0.05 and sp[0]["limit"] == 1.0, f"U3 body to C3: {[(f['value'], f['limit'], f['reason'][:90]) for f in sp]}")
    return ok("footprint fails only where the pads are beyond the EIA body; library and pad classification; spacing to the body 0.6 mm (QFN 1.0 mm) found")


@case(50, "File reader on real boards: kicad-monkey's reading equals KiCad's own (pcbnew), KiCadFiles agrees, pad sizes equal KiCad's IPC-2581", slow=True)
def t50_corpus():
    sys.path.insert(0, os.path.join(ROOT, "tests", "harness"))
    sys.path.insert(0, ROOT)
    import corpus
    import ipc2581
    from openpcbsi import snapshot
    from openpcbsi.parse import compare, kicadfiles
    rec = [e["name"] for e in corpus.manifest() if corpus.recorded(e["name"])]
    if not rec:
        return blocked("no reference corpus recorded (python3 tests/harness/corpus.py build; needs KiCad's pcbnew)")
    lines, worst = [], []
    for name in rec:
        r = corpus.recorded(name)
        gold = corpus.load_snapshot(name)
        cache = out_dir(f"t50/{name}")
        snap = snapshot.extract_file(r["board"], cache)
        d = compare.differences(gold, snap)
        x = kicadfiles.cross_check(snap, os.path.join(cache, "refill", snap["sha256"][:16], os.path.basename(r["board"])))
        # pad sizes against KiCad's IPC-2581 export (copper layers, outer)
        ipc = ([q for q in ipc2581.pads(r["ipc2581"]) if q["layer"] in (snap["copper_layers"][0], snap["copper_layers"][-1]) and q["ref"]]
               if os.path.exists(r["ipc2581"]) and os.path.getsize(r["ipc2581"]) else [])
        idx = {}
        for q in ipc:
            idx.setdefault((q["ref"], q["pin"]), []).append(q)
        n_ipc = bad_ipc = 0
        for p in snap["pads"]:
            cands = idx.get((p["ref"], str(p["num"])), [])
            near = [q for q in cands if math.hypot(q["x"] - p["x"], q["y"] - p["y"]) < 0.002]
            if not near or not p["layers"]:
                continue
            n_ipc += 1
            # several IPC-2581 pads of one pin at one place (a thermal pad and its hole pads): the closest
            q = min(near, key=lambda q: abs(q["area"] - sum(abs(0.5 * sum(r_[i][0] * r_[i - 1][1] - r_[i - 1][0] * r_[i][1]
                                                                         for i in range(len(r_)))) for poly in p["poly"] for r_ in poly[:1])))
            if p.get("shape") == "custom":
                a = sum(abs(0.5 * sum(r_[i][0] * r_[i - 1][1] - r_[i - 1][0] * r_[i][1] for i in range(len(r_)))) for poly in p["poly"] for r_ in poly[:1])
                if abs(a - q["area"]) > max(0.002, 0.02 * a):
                    bad_ipc += 1
                    worst.append(f"{name} {p['ref']}.{p['num']} custom area {a:.4f} vs IPC-2581 {q['area']:.4f}")
            elif sorted((round(p["sx"], 4), round(p["sy"], 4))) != sorted((round(q["w"], 4), round(q["h"], 4))) and \
                    max(abs(a_ - b_) for a_, b_ in zip(sorted((p["sx"], p["sy"])), sorted((q["w"], q["h"])))) > 0.002:
                bad_ipc += 1
                worst.append(f"{name} {p['ref']}.{p['num']} {p.get('shape')} {p['sx']:.4f} x {p['sy']:.4f} vs IPC-2581 {q['w']:.4f} x {q['h']:.4f}")
        if gold.get("version") != snapshot.SNAPSHOT_VERSION:
            worst.append(f"{name}: recorded with snapshot version {gold.get('version')}, this reader writes {snapshot.SNAPSHOT_VERSION}: "
                         f"record it again (tests/harness/corpus.py build {name})")
        lines.append(f"{name}: {len(gold['pads'])} pads, {len(gold['tracks'])} tracks; pcbnew {len(d['problems'])} differences, "
                     f"KiCadFiles {len(x['problems'])}, IPC-2581 " + (f"{bad_ipc} of {n_ipc} pads" if ipc else "not exported"))
        worst += [f"{name} pcbnew: {m}" for m in d["problems"][:5]] + [f"{name} KiCadFiles: {m}" for m in x["problems"][:5]]
    need(not worst, "; ".join(lines) + " | " + " | ".join(worst[:12]))
    return ok("; ".join(lines))


@case(51, "Pilot known answers: the review's false findings stay gone (custom-pad anchor, paste anchor, via-fill range, pad-to-pad part spacing); apertures that print only at the predicted stencil are reported over the guide's range", slow=True)
def t51_pilot():
    sys.path.insert(0, os.path.join(ROOT, "tests", "harness"))
    import corpus
    r = corpus.recorded("pilot")
    if not r:
        return blocked("the pilot board is not in the corpus (OPENPCBSI_PILOT_BOARD, tests/harness/corpus.py build pilot)")
    d = out_dir("t51")
    for f in os.listdir(r["dir"]):
        if f.endswith((".kicad_pcb", ".kicad_pro", ".kicad_dru")):
            shutil.copy(os.path.join(r["dir"], f), d)
    b = os.path.join(d, r["board_file"])
    res = dfm(b, "--checks", "mask,paste,parts", timeout=3600)
    ev = res["ev"]
    need(ev, f"no dfm.json: {res['err'][-300:]}")
    small = [f for f in ev_findings(ev, "mask_web") if "smallest pad" in f["reason"] and f["refs"] and f["refs"][0] in ("U10", "U11", "U12", "U13", "U14")]
    need(not small, f"custom pads judged by their anchor: {[f['reason'][:80] for f in small]}")
    # U10-U14's apertures (0.45 x 0.25 mm) print at the predicted 0.12 mm stencil (area ratio 0.67): no finding
    # at that thickness; at 0.15 mm, the top of the guide's range for the board's 0.5 mm-pitch part, they do
    # not (0.54), which is reported (the reviewer's "passes by 0.01" case), with the thickest stencil that prints
    u = ("U10", "U11", "U12", "U13", "U14")
    paste = [f for f in ev_findings(ev, "paste", ("warn", "fail")) if f["refs"] and f["refs"][0] in u and "prints with the predicted" not in f["reason"]]
    need(not paste, f"paste apertures of U10-U14 at the predicted stencil: {[f['reason'][:80] for f in paste]}")
    rng_ = [f for f in ev_findings(ev, "paste", ("warn",)) if f["refs"] and f["refs"][0] in u and "but not with a 0.15 mm one" in f["reason"]]
    need(len(rng_) == 5 and all("or thinner" in f["reason"] for f in rng_), f"U10-U14 at 0.15 mm: {[f['reason'][:100] for f in rng_]}")
    fill = [f for f in ev_findings(ev, "via_pad", ("fail",)) if "filled and capped" in f["reason"]]
    need(not fill, f"0.3 mm via holes against the fill range: {[f['reason'][:80] for f in fill]}")
    need(_rule(ev, "via_pad")["metrics"]["vias"]["in_pads"] > 100, "the vias in pads are not seen")
    need("outline to outline" in _rule(ev, "part_spacing")["params"]["measured"], "part spacing is not measured outline to outline")
    x = (ev.get("reader") or {}).get("cross_check") or {}
    need(x.get("n_problems") == 0, f"the two readings of the pilot differ: {x.get('problems', [])[:3]}")
    chk = {c["item"] for c in ev["order_checklist"]}
    need({"via covering", "stencil thickness"} <= chk, f"order checklist: {chk}")
    return ok(f"no anchor, paste-anchor or fill-range findings on the pilot; {_rule(ev, 'via_pad')['metrics']['vias']['in_pads']} vias in pads "
              f"go to the order checklist; the two readings agree; status {ev['status']}")


@case(52, "The marker board is written as text into a copy of the board: it reopens in KiCad and holds the board unchanged plus the markers")
def t52_markers():
    d = out_dir("t52")
    b = boards.custom_pad_board(d)
    od = os.path.join(d, "o")
    rc, so, se, dt = run(["dfm", b, "-o", od, "--checks", "mask,paste"], timeout=900)
    mk = glob.glob(os.path.join(od, "*_openpcbsi.kicad_pcb"))
    need(mk, f"no marker board: {se[-300:]}")
    p = subprocess.run(["kicad-cli", "pcb", "export", "svg", "-l", "Cmts.User,F.Cu", "--mode-single", "-o", os.path.join(d, "m.svg"), mk[0]],
                       capture_output=True, text=True)
    need(p.returncode == 0 and os.path.exists(os.path.join(d, "m.svg")), f"KiCad does not open the marker board: {(p.stderr or p.stdout)[-300:]}")
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    from openpcbsi.parse import compare
    a = snapshot.extract_file(b, os.path.join(d, "ca"))
    m = snapshot.extract_file(mk[0], os.path.join(d, "cm"))
    diff = compare.differences(a, m, fields=("nets", "tracks", "vias", "zones", "footprints", "pads", "pad_polys", "outline"))
    need(not diff["problems"], f"the marker board differs from the board: {diff['problems'][:3]}")
    n = open(mk[0]).read().count("(gr_circle")
    need(n >= 1, "no marker in the marker board")
    return ok(f"marker board opens in kicad-cli; {n} markers; its reading equals the board's")


@case(53, "Both readers against KiCad on every pad shape: padstacks (front/inner/back and per layer), turned oval, rounded, trapezoid and chamfered pads, custom, paste-only and mask-only pads, arc tracks, via filling and plugging, graphics and turned text on copper; exact pad shapes equal KiCad's polygons; KiCad's plot agrees with the reading")
def t53_reader_shapes():
    d = out_dir("t53")
    b = boards.reader_board(d)
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot, geom
    from openpcbsi.parse import compare
    snap = snapshot.extract_file(b, os.path.join(d, "c"))
    ref = glob.glob(os.path.join(d, "c", "refill", snap["sha256"][:16], os.path.basename(b)))
    need(ref, "the refilled copy the file reader read is missing")
    env = dict(os.environ, OPENPCBSI_NO_REFILL="1")
    p = subprocess.run([sys.executable, "-c", "import sys, json, gzip; sys.path.insert(0, sys.argv[1]); from openpcbsi import snapshot; "
                        "json.dump(snapshot.extract(sys.argv[2]), gzip.open(sys.argv[3], 'wt'))", ROOT, ref[0], os.path.join(d, "gold.json.gz")],
                       capture_output=True, text=True, env=env)
    need(p.returncode == 0, f"pcbnew reading failed: {p.stderr[-300:]}")
    gold = json.load(gzip.open(os.path.join(d, "gold.json.gz"), "rt"))
    diff = compare.differences(gold, snap)
    need(not diff["problems"], f"the file reader differs from KiCad's pcbnew: {diff['problems'][:4]}")
    need(diff["compared"].get("copper graphics", 0) >= 2, f"copper graphics not compared: {diff['compared']}")
    stacks = sorted((q["ref"], q["num"], len(q["layer_poly"])) for q in snap["pads"] if q.get("layer_poly"))
    need(len(stacks) == 2 and all(n == 4 for _, _, n in stacks), f"padstack pads not read per layer: {stacks}")
    # the exact cores against KiCad's own polygons (pcbnew, independent of openpcbsi's shapes): every
    # vertex KiCad draws lies on the core's boundary
    worst, n = 0.0, 0
    for q in gold["pads"]:
        for ln, c in ((q.get("layer_core") or {}).items() if q.get("layer_core") else [(None, q.get("core"))]):
            poly = (q.get("layer_poly") or {}).get(ln) if ln else q["poly"]
            if not c or c.get("pts") is None or not poly:
                continue
            P = np.array([v for pl in poly for r in pl for v in r])
            C = np.array(c["pts"])
            if len(C) == 1:
                dd = np.hypot(P[:, 0] - C[0, 0], P[:, 1] - C[0, 1])
            elif len(C) == 2:
                dd = geom.point_seg_dist(P[:, 0], P[:, 1], C[0, 0], C[0, 1], C[1, 0], C[1, 1])
            else:
                dd = np.min([geom.point_seg_dist(P[:, 0], P[:, 1], *C[k], *C[(k + 1) % len(C)]) for k in range(len(C))], axis=0)
                dd[geom.points_in_rings(P[:, 0], P[:, 1], [C])] = 0.0
            worst = max(worst, float(np.abs(dd - c["r"]).max()))
            n += 1
    need(n >= 9 and worst < 2e-6, f"exact pad shapes against KiCad's polygons: {n} shapes, worst vertex {worst * 1e6:.1f} nm off")
    prot = [v["protect"] for v in snap["vias"]]
    need(any(v["filled"] and v["capped"] for v in prot) and any(v["plugged"][0] for v in prot), f"via protection not read: {prot}")
    r = dfm(b, "--checks", "output")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    om = _chk(r["ev"], "output_match")
    need(om["status"] != "could not check", f"KiCad's plot and the reader disagree: {om['note']} "
         f"{[f['reason'][:100] for f in ev_findings(r['ev'], 'output_match', ('warn', 'fail'))][:3]}")
    return ok(f"pcbnew and file reader agree ({sum(diff['compared'].values())} items); padstacks {stacks}; {n} exact shapes within "
              f"{worst * 1e6:.1f} nm of KiCad's polygons; KiCad's plot agrees ({om['status']})")


@case(54, "At the limit: copper exactly at the hole-to-copper limit passes and 0.5 um inside it fails, for a track, an arc, a turned rounded pad's corner and a slot, with no marginal band")
def t54_at_limit():
    d = out_dir("t54")
    b = boards.limit_board(d)
    r = dfm(b, "--checks", "drill")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    fs = ev_findings(r["ev"], "fab_drill", ("fail", "warn"))
    need(not [f for f in fs if f["severity"] == "warn"], f"a marginal band remains: {[f['reason'][:100] for f in fs if f['severity'] == 'warn']}")
    bad_nets = {n for f in fs for n in f["nets"]}
    need(not any(n.endswith("P") for n in bad_nets), f"copper exactly at the limit is reported: {[f['reason'][:100] for f in fs]}")
    places = sum(int(m.group(1)) if (m := re.search(r"\((\d+) places", f["reason"])) else 1 for f in fs)
    need(places == 4, f"of the four places 0.5 um inside the limit, {places} reported: {[f['reason'][:100] for f in fs]}")
    m = _rule(r["ev"], "fab_drill")["metrics"]["hole_copper"]
    need(m["bounded_not_exact"] == 0, f"measured with an error bound: {m}")
    return ok(f"exact at the limit: 4 of 4 places 0.5 um inside fail, the 4 at the limit pass; {m['candidates_measured_exactly']} measured exactly")


@case(55, "Spacing at the limit, exactly: tracks 0.090 mm apart pass and 0.088, 0.085, 0.080 mm fail against 0.09 mm; a graphic line, a track with no net and copper text are copper; KiCad's plot agrees")
def t55_spacing():
    d = out_dir("t55")
    b = boards.spacing_board(d)
    r = dfm(b, "--checks", "copper,output")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    fs = ev_findings(r["ev"], "fab_space", ("fail", "warn"))
    need(not [f for f in fs if f["severity"] == "warn"], f"a marginal band remains: {[f['reason'][:90] for f in fs if f['severity'] == 'warn']}")
    got = {}
    for f in fs:
        got[(f["nets"] or [""])[0]] = (f["value"], f["reason"])
    for net, gap in (("A1", 0.088), ("A2", 0.085), ("A3", 0.080)):
        need(net in got and abs(got[net][0] - gap) < 1e-6, f"{net}: want a fail at {gap} mm, got {got.get(net)}")
    need("A0" not in got, f"tracks exactly 0.090 mm apart fail: {got.get('A0')}")
    for net, what in (("C", "gr_line"), ("D", "track on F.Cu"), ("E", "gr_text")):
        need(net in got and abs(got[net][0] - 0.04) < 1e-4 and what in got[net][1],
             f"{what} 0.04 mm from {net}: {got.get(net)}")
    need(not any(k.endswith("_ok") for k in got), f"copper 0.2 mm apart reported: {[k for k in got if k.endswith('_ok')]}")
    om = _chk(r["ev"], "output_match")
    need(om["status"] != "could not check", f"KiCad's plot and the reading differ: {om['note']}")
    return ok("0.090 mm passes; 0.088 / 0.085 / 0.080 mm fail at their exact values; a graphic line, a no-net track and copper "
              "text 40 um from a track fail; the 0.2 mm versions pass; KiCad's plot agrees with the reading")


@case(56, "Input and profile: a KiCad 10.0 file holding a 10.99 construct is refused; a reading with footprints away from their pads is refused; cached readings are keyed by refill and kicad-cli; fab-check finds a profile's quotes and reports a changed one")
def t56_input_profile():
    d = out_dir("t56")
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot, fab
    b = boards.chip_board(d, "inp")
    txt = open(b).read()
    bad = os.path.join(d, "bad.kicad_pcb")
    # a 10.99-style placement: (transform ...) in a footprint, the header left at 10.0
    open(bad, "w").write(txt.replace("(footprint ", "(footprint (transform (xyz 0 0 0)) ", 1))
    try:
        snapshot.load_or_extract(bad, os.path.join(d, "c"))
        need(False, "a board with a (transform ...) construct was read")
    except snapshot.InputError as e:
        need("transform" in str(e), f"refused for another reason: {e}")
    snap = {"footprints": [{"ref": f"R{k}", "x": 0.0, "y": 0.0} for k in range(6)],
            "pads": [{"ref": f"R{k}", "x": 100.0 + k, "y": 100.0} for k in range(6)]}
    try:
        snapshot._check_placement(snap)
        need(False, "footprints at the origin, away from their pads, were accepted")
    except snapshot.InputError:
        pass
    t1 = snapshot.cache_tag("file")
    os.environ["OPENPCBSI_NO_REFILL"] = "1"
    try:
        t2 = snapshot.cache_tag("file")
    finally:
        os.environ.pop("OPENPCBSI_NO_REFILL")
    need(t1 != t2 and "cli" in t1, f"cache tags {t1} / {t2}")
    # fab-check, offline: the profile's own quotes on stub pages; one figure changed on a page
    prof = fab.load("jlcpcb")
    pages = {}
    for where, page, quote, *_ in fab._quotes(prof):
        pages.setdefault(page, []).append(quote)
    # each quote apart from the next, as on a page (a "label: value" quote is found within 400 characters)
    stub = {prof["fab"]["pages"][k]: (" " + "-" * 450 + " ").join(v) for k, v in pages.items() if k in prof["fab"]["pages"]}
    r1 = fab.check_pages("jlcpcb", fetch=lambda u: stub.get(u, ""))
    need(not r1["missing"], f"quotes not found on pages that hold them: {[m['quote'][:60] for m in r1['missing']][:3]}")
    main = prof["fab"]["pages"]["main"]
    stub2 = dict(stub, **{main: stub[main].replace("Via Hole-to-Hole Spacing: 0.2mm", "Via Hole-to-Hole Spacing: 0.25mm")})
    r2 = fab.check_pages("jlcpcb", fetch=lambda u: stub2.get(u, ""))
    need([m for m in r2["missing"] if "Hole-to-Hole" in m["quote"]], f"a changed figure is not reported: {[m['quote'][:50] for m in r2['missing']]}")
    return ok(f"10.99 construct refused; misplaced reading refused; cache keyed {t1} / {t2}; fab-check: {len(r1['quotes'])} quotes found, "
              f"a changed figure reported")


@case(57, "The plot folder: openpcbsi empties only a folder it made; a folder of other files is refused, not cleared")
def t57_plot_folder():
    d = out_dir("t57")
    b = boards.chip_board(d, "pf")
    od = os.path.join(d, "out")
    os.makedirs(os.path.join(od, "fab_files"), exist_ok=True)
    keep = os.path.join(od, "fab_files", "release_notes.txt")
    open(keep, "w").write("not openpcbsi's")
    rc, so, se, dt = run(["dfm", b, "-o", od, "--no-markers", "--checks", "output"])
    need(os.path.exists(keep), "a file openpcbsi did not make was deleted")
    ev_ = _load(os.path.join(od, "dfm.json"))
    need(ev_ and any("not made by openpcbsi" in f["reason"] for f in ev_["findings"]) and _chk(ev_, "output_match")["status"] == "could not check",
         f"the refusal is not reported: {[f['reason'][:100] for f in (ev_ or {}).get('findings', [])]}")
    os.remove(keep)
    rc, so, se, dt = run(["dfm", b, "-o", od, "--no-markers", "--checks", "output"])
    need(os.path.exists(os.path.join(od, "fab_files", ".openpcbsi-plot")), "the plot folder is not marked")
    rc, so, se, dt = run(["dfm", b, "-o", od, "--no-markers", "--checks", "output"])
    need(rc in (0, 4), f"a second run into openpcbsi's own folder: exit {rc}: {(so + se)[-200:]}")
    return ok("a foreign file kept and the run refused; openpcbsi's own folder marked and reused")


@case(67, "Untrusted inputs: rail names are escaped in report and compare pages; rediff works without a config; dfm keeps a folder of one's own Gerbers; fab-check reads only https; a file no package lists in the parser site is found; a renamed copper layer is refused")
def t67_untrusted():
    d = out_dir("t67")
    b = boards.rail_board(d, "evil", second_rail=False)
    name = "R' onerror='alert(document.title)' x='"
    cfg = toml(os.path.join(d, "e.toml"), f"""[rails."{name}"]
net = "+1V8"
v = 1.8
tol_pct = 3.0
current_a = 1.0
source = "U1"
loads = ["U2"]
ripple_pct = 3.0
step_a = 0.5
[engines]
dc = "openpcbsi"
pdn = "openpcbsi"
""")
    ra = evaluate(b, "-c", cfg, "--checks", "pdn", "--no-drc", out=os.path.join(d, "A"))
    rb = evaluate(b, "-c", cfg, "--checks", "pdn", "--no-drc", out=os.path.join(d, "B"))
    need(ra["rep"] and rb["rep"], f"no report: {ra['err'][-300:]}")
    pages = [os.path.join(ra["dir"], f) for f in os.listdir(ra["dir"]) if f.endswith(".html")]
    rc, so, se, dt = run(["rediff", ra["dir"], rb["dir"]])
    cdir = os.path.join(ROOT, "runs", "compare_A_vs_B")             # rediff writes under runs/
    cmp_ = [os.path.join(cdir, "compare.html")] if os.path.exists(os.path.join(cdir, "compare.html")) else []
    need(rc == 0 and cmp_, f"rediff failed (rc {rc}): {(se or so)[-300:]}")
    for pg in pages + cmp_:
        t = open(pg).read()
        need("onerror='alert" not in t and "onerror=\'alert" not in t, f"{os.path.basename(pg)} carries the rail name unescaped")
    need(any("&#x27; onerror" in open(pg).read() for pg in pages), "the rail's chart is not in the report (nothing escaped was tested)")
    charts = [f for f in os.listdir(ra["dir"]) if f.startswith("pdn_")]
    need(charts and all("'" not in f and " " not in f for f in charts), f"chart files named from the rail as given: {charts}")
    # rediff on runs made without a config (the README's default flow)
    r1 = evaluate(b, "--checks", "drc", "--no-drc", out=os.path.join(d, "C"))
    r2 = evaluate(b, "--checks", "drc", "--no-drc", out=os.path.join(d, "D"))
    need(r1["rep"] and r1["rep"]["config"] == "detected from the board", f"config recorded as {(r1['rep'] or {}).get('config')}")
    rc, so, se, dt = run(["rediff", r1["dir"], r2["dir"]])
    need(rc == 0, f"rediff of two runs without a config fails: {(se or so)[-300:]}")
    # dfm -o DIR where DIR/fab_files holds one's own Gerbers, named after the board: not emptied
    o = os.path.join(d, "dfm_out")
    own = os.path.join(o, "fab_files", "evil-F_Cu.gbr")
    os.makedirs(os.path.dirname(own))
    open(own, "w").write("G04 my own file*\n")
    rc, so, se, dt = run(["dfm", b, "-o", o])
    need(os.path.exists(own) and open(own).read().startswith("G04 my own"), "dfm emptied a folder of the user's own Gerbers")
    # fab-check: a profile that names file://, http:// or ftp:// pages is not read from them
    sys.path.insert(0, ROOT)
    from openpcbsi import fab
    prof = open(os.path.join(ROOT, "openpcbsi", "fabs", "jlcpcb.toml")).read()
    urls = ["file:///etc/hostname", "http://127.0.0.1:9/x", "ftp://127.0.0.1/x"]
    k = [0]

    def swap(m):
        k[0] += 1
        return '"' + urls[k[0] % len(urls)] + '"'
    pp = os.path.join(d, "hostile.toml")
    open(pp, "w").write(re.sub(r'"https://[^"]+"', swap, prof))
    res = fab.check_pages(pp)
    errs = [v["error"] or "" for v in res["pages"].values()]
    need(errs and all("only https://" in e for e in errs), f"fab-check read a non-https page: {res['pages']}")
    # the parser site: a module that no installed package lists is reported
    site = os.path.join(d, "site")
    shutil.copytree(os.path.join(ROOT, "deps", "parsers-site"), site)
    open(os.path.join(site, "zz_planted.py"), "w").write("print('planted')\n")
    p = subprocess.run([sys.executable, "-I", os.path.join(ROOT, "deps", "pins.py"), "site", site,
                        os.path.join(ROOT, "deps", "requirements", "parsers.txt")], capture_output=True, text=True)
    need(p.returncode != 0 and "not listed by any package: zz_planted.py" in p.stderr, f"planted module not found: {p.stderr[-300:]}")
    # a copper layer renamed in the layer table (every reference to it too): refused with the layer named,
    # not a KeyError where a via's layers come back by their standard names
    t = open(b).read().replace("In1.Cu", "In1.Cu' onerror='alert(3)")
    hb = os.path.join(d, "layer", "rail.kicad_pcb")
    os.makedirs(os.path.dirname(hb))
    open(hb, "w").write(t)
    rc, so, se, dt = run(["check", hb, "--checks", "drc", "-o", os.path.join(d, "layer", "out")])
    need(rc == 3 and "copper layer 4 is called" in se and "Traceback" not in se, f"renamed copper layer: rc {rc}, {se[-300:]}")
    return ok(f"rail name escaped in {len(pages)} report page(s) and compare.html; charts {charts}; rediff without config; own Gerbers "
              f"kept; {len(errs)} non-https pages refused; planted module found; renamed copper layer refused")


# ---- services, holes, silkscreen, parts at the edge, thermal reliefs, IPC-D-356, documents (#72-#78) -------

def _limits(ev):
    return {x["key"]: x for x in ev["fab"]["limits"]}


@case(72, "Services and IPC class: a profile's figures differ by service (Sierra web, custom); rows by start copper; the service check fails a board the service does not build; every published limit is judged")
def t72_services():
    d = out_dir("t72")
    sys.path.insert(0, ROOT)
    from openpcbsi import fab
    need(not fab.lint(fab.load("sierra")), f"the Sierra profile: {fab.lint(fab.load('sierra'))[:4]}")
    b = boards.fab_board(d, "four", layers=4, w=0.2, inner_track=0.2)
    lims = {}
    for svc in ("web", "custom", "turnkey_pro", "micro"):
        cfg = toml(os.path.join(d, f"{svc}.toml"), f'[dfm]\nfab = "sierra"\nservice = "{svc}"\n')
        r = dfm(b, "-c", cfg, out=os.path.join(d, "out_" + svc))
        need(r["ev"], f"{svc}: no dfm.json: {r['err'][-300:]}")
        lims[svc] = _limits(r["ev"])
        need(r["ev"]["limits_not_judged"] == [], f"{svc}: published limits no check judged: {r['ev']['limits_not_judged']}")
    w, c = lims["web"], lims["custom"]
    need(w["inner_via_hole_to_copper_mm"]["value"] == 0.3302 and c["inner_via_hole_to_copper_mm"]["value"] == 0.2032,
         f"inner drill to copper web / custom: {w['inner_via_hole_to_copper_mm']['value']} / {c['inner_via_hole_to_copper_mm']['value']}")
    need(w["pth_ring_min_mm"]["value"] == 0.1524 and c["pth_ring_min_mm"]["value"] == 0.1016 and lims["micro"]["pth_ring_min_mm"]["value"] == 0.0508,
         "annular ring by service")
    # custom, by start copper: 35 um outer = 1 oz finished = 0.5 oz start -> 4 mil; 17.5 um inner = 0.5 oz -> 3 mil / 2.25 mil
    need(abs(c["track_width_mm"]["value"] - 0.1016) < 1e-9 and "start copper" in c["track_width_mm"]["note"]
         and abs(c["track_width_mm@In1.Cu"]["value"] - 0.0762) < 1e-9 and abs(c["track_space_mm@In1.Cu"]["value"] - 0.05715) < 1e-9,
         f"custom rows: {c['track_width_mm']['value']} ({c['track_width_mm']['note'][:80]}), inner {c.get('track_width_mm@In1.Cu', {}).get('value')}")
    need(c["track_width_mm"]["certainty"] == "interpreted" and c["track_width_mm@In1.Cu"]["certainty"] == "stated",
         "the outer rows' start-copper reading is not marked interpreted")
    need(w["mask_web_mm"]["value"] == 0.1016 and "dfm_hb" not in str(w["mask_web_mm"].get("page")), f"web mask web {w['mask_web_mm']}")
    need(c["mask_web_mm"].get("document") == "2024-01" and "Handbook for DFM" in c["mask_web_mm"]["url"] and "DFM handbook" in c["mask_web_mm"].get("basis", "DFM handbook"),
         f"a document figure does not name its document: {c['mask_web_mm']}")
    # mask colour picks the branch
    blk = toml(os.path.join(d, "black.toml"), '[dfm]\nfab = "sierra"\nservice = "web"\nmask_color = "black"\n')
    rb = dfm(b, "--checks", "mask", "-c", blk, out=os.path.join(d, "out_black"))
    need(_limits(rb["ev"])["mask_web_mm"]["value"] == 0.127, "black mask on the web service: not 5 mil")
    # the service check: 10 x 10 mm, a blind via, 21 through-hole parts, class 3
    sb = boards.service_board(d)
    cfg3 = toml(os.path.join(d, "web3.toml"), '[dfm]\nfab = "sierra"\nservice = "web"\nipc_class = 3\n')
    rw = dfm(sb, "--checks", "service", "-c", cfg3, out=os.path.join(d, "svc_web"))
    kinds = sorted({f["kind"] for f in ev_findings(rw["ev"], "service", ("fail",))})
    need(kinds == ["blind_buried", "ipc_class", "min_size", "tht_parts"] and rw["rc"] == 2, f"web, class 3: {kinds}, exit {rw['rc']}")
    cc = toml(os.path.join(d, "custom3.toml"), '[dfm]\nfab = "sierra"\nservice = "custom"\nipc_class = 3\n')
    rc_ = dfm(sb, "--checks", "service", "-c", cc, out=os.path.join(d, "svc_custom"))
    need(rc_["rc"] == 0 and not ev_findings(rc_["ev"], "service", ("fail", "warn")), f"custom, class 3: {[f['reason'][:80] for f in ev_findings(rc_['ev'], 'service')]}")
    chk = {x["item"]: x for x in rw["ev"]["order_checklist"]}
    need("service" in chk and "does not fit" in chk["service"]["state"] and "ipc356" in chk, f"checklist: {list(chk)}")
    bad = toml(os.path.join(d, "bad.toml"), '[dfm]\nfab = "sierra"\nservice = "express"\n')
    rx = dfm(sb, "--checks", "service", "-c", bad, out=os.path.join(d, "svc_bad"))
    need(rx["rc"] == 3 and "express" in rx["err"] + rx["out"], f"an unknown service: exit {rx['rc']}")
    return ok("web / custom / micro limits differ as published; start-copper rows (outer interpreted); mask colour branch; the web service "
              "fails a 10 mm, blind-via, 21-THT, class-3 board, custom does not; every published limit judged for each service")


@case(73, "Holes: wall to the board edge, back drill to copper on the layers it cuts, aspect ratio, microvia depth over drill (Sierra and JLCPCB figures)")
def t73_holes():
    d = out_dir("t73")
    cs = toml(os.path.join(d, "sierra.toml"), '[dfm]\nfab = "sierra"\nservice = "custom"\n')
    r = dfm(boards.holes_board(d, "planted"), "--checks", "drill", "-c", cs)
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    fs = ev_findings(r["ev"], "fab_drill")
    by = {}
    for f in fs:
        by.setdefault(f["kind"], []).append(f)
    need(by.get("hole_edge") and abs(by["hole_edge"][0]["value"] - 0.13) < 0.005 and by["hole_edge"][0]["limit"] == 0.1524,
         f"hole to edge: {[(f['value'], f['limit']) for f in by.get('hole_edge', [])]}")
    need(by.get("backdrill") and by["backdrill"][0]["layer"] == "In2.Cu" and abs(by["backdrill"][0]["value"] - (0.42 - (0.3 + 0.2032) / 2)) < 0.005,
         f"back drill: {[(f['value'], f['layer']) for f in by.get('backdrill', [])]}")
    ar = by.get("aspect_ratio") or []
    need(len(ar) == 1 and ar[0]["severity"] == "warn" and "interpreted" in ar[0]["basis"] + ar[0]["reason"], f"aspect ratio: {[(f['severity'], f['reason'][:80]) for f in ar]}")
    mv = by.get("microvia_aspect") or []
    need(len(mv) == 1 and mv[0]["severity"] == "fail" and abs(-mv[0]["value"] - 0.12 / 0.155) < 0.01, f"microvia: {[(f['value'], f['severity']) for f in mv]}")
    other = [f for f in fs if f["severity"] in ("fail", "warn") and f["kind"] not in ("hole_edge", "backdrill", "aspect_ratio", "microvia_aspect", "edge")]
    need(not other, f"other findings: {[(f['kind'], f['reason'][:70]) for f in other]}")
    rj = dfm(os.path.join(d, "planted", "planted.kicad_pcb"), "--checks", "drill", out=os.path.join(d, "jlc"))
    jb = {f["kind"] for f in ev_findings(rj["ev"], "fab_drill", ("fail", "warn"))}
    need("backdrill" in jb and "aspect_ratio" not in jb and "microvia_aspect" not in jb and "hole_edge" not in jb,
         f"JLCPCB (0.2 mm back-drill safety, 16:1, 1:1, no hole-to-edge figure): {sorted(jb)}")
    clean = dfm(boards.holes_board(d, "clean", planted=False), "--checks", "drill", "-c", cs)
    need(clean["rc"] == 0 and not ev_findings(clean["ev"], None, ("warn", "fail")),
         f"clean board: exit {clean['rc']}, {[f['reason'][:80] for f in ev_findings(clean['ev'], None, ('warn', 'fail'))]}")
    m = _rule(r["ev"], "fab_drill")["metrics"]["board"]
    return ok(f"hole wall 0.13 mm from the edge, back drill 0.17 mm from In2.Cu copper, aspect {m['aspect_ratio']}:1 warned (interpreted), "
              f"microvia {m['max_blind_aspect_ratio']}:1 failed; JLCPCB judges the back drill only; clean board clean")


@case(74, "Silkscreen: a thin line, small text, silk at a pad's opening and over a hole warn; the clean board does not; both readers read the silkscreen")
def t74_silk():
    d = out_dir("t74")
    r = dfm(boards.silk_board(d, "planted"), "--checks", "silk")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    fs = ev_findings(r["ev"], "silk")
    kinds = sorted(f["kind"] for f in fs)
    need(kinds == ["silk_height", "silk_hole", "silk_to_pad", "silk_width"] and all(f["severity"] == "warn" for f in fs),
         f"silk findings: {[(f['kind'], f['severity'], f['reason'][:60]) for f in fs]}")
    w = next(f for f in fs if f["kind"] == "silk_width")
    need(abs(w["value"] - 0.1) < 1e-6 and w["limit"] == 0.15, f"line width {w['value']} against {w['limit']}")
    tp = next(f for f in fs if f["kind"] == "silk_to_pad")
    need(abs(tp["value"] - 0.05) <= 0.03, f"silk to pad {tp['value']}")
    need(r["rc"] == 1, f"exit {r['rc']}: silk warns, it does not fail")
    clean = dfm(boards.silk_board(d, "clean", planted=False), "--checks", "silk")
    need(clean["rc"] == 0 and not ev_findings(clean["ev"], "silk"), f"clean: {[f['reason'][:70] for f in ev_findings(clean['ev'], 'silk')]}")
    os.environ["OPENPCBSI_READER"] = "pcbnew"
    try:
        rp = dfm(os.path.join(d, "planted", "planted.kicad_pcb"), "--checks", "silk", out=os.path.join(d, "pcbnew"))
    finally:
        os.environ.pop("OPENPCBSI_READER")
    kp = sorted(f["kind"] for f in ev_findings(rp["ev"], "silk"))
    need(kp == kinds, f"pcbnew reader: {kp}")
    return ok(f"4 planted silk faults warn (line {w['value']} mm, text, {tp['value']:.3f} mm to an opening, over a hole); clean board clean; both readers agree")


@case(75, "Parts at the edge: JLCPCB's body-to-edge and fiducial-to-edge minimums fail without edge rails and are met by rails; Sierra's recommendations are listed; connector and pad-to-hole spacing listed")
def t75_edge():
    d = out_dir("t75")
    b = boards.edge_board(d, "planted")
    eco = toml(os.path.join(d, "eco.toml"), '[dfm]\nservice = "economic"\n')
    r = dfm(b, "--checks", "parts", "-c", eco)
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    pe = ev_findings(r["ev"], "part_edge", ("fail",))
    need(len(pe) == 1 and pe[0]["refs"] == ["C1"] and abs(pe[0]["value"] - 1.0) < 0.01 and pe[0]["limit"] == 2.5, f"part to edge: {[(f['refs'], f['value']) for f in pe]}")
    fe = [f for f in ev_findings(r["ev"], "assembly", ("fail",)) if f["kind"].startswith("fid_edge")]
    need(len(fe) == 1 and abs(fe[0]["value"] - 2.0) < 0.01 and fe[0]["limit"] == 3.35, f"fiducial to edge: {[(f['value'], f['limit']) for f in fe]}")
    fm = [f for f in ev_findings(r["ev"], "assembly", ("info",)) if f["kind"].startswith("fid_mask")]
    need(len(fm) == 1, "a 1 mm opening on a 1 mm fiducial is not listed against the 2x opening")
    rails = toml(os.path.join(d, "rails.toml"), '[dfm]\nservice = "economic"\nedge_rails = true\n')
    r2 = dfm(b, "--checks", "parts", "-c", rails, out=os.path.join(d, "rails"))
    need(not ev_findings(r2["ev"], "part_edge", ("fail",)) and not [f for f in ev_findings(r2["ev"], "assembly", ("fail",)) if "fid_edge" in f["kind"]],
         "edge rails do not carry the part and the fiducial")
    si = toml(os.path.join(d, "sierra.toml"), '[dfm]\nfab = "sierra"\n')
    rs = dfm(b, "--checks", "parts", "-c", si, out=os.path.join(d, "sierra"))
    info = ev_findings(rs["ev"], None, ("info",))
    has = lambda kind: [f for f in info if f["kind"].startswith(kind)]
    need(has("part_edge_rec:C1") and has("fid_edge:FID1") and has("connector:J1/J2") and has("part_hole:U1:part_to_hole_wall_mm")
         and has("part_hole:U1:part_to_ring_mm"), f"Sierra's recommendations: {sorted({f['kind'] for f in info})}")
    need(not ev_findings(rs["ev"], None, ("fail",)), f"a Sierra recommendation failed: {[f['reason'][:80] for f in ev_findings(rs['ev'], None, ('fail',))]}")
    clean = dfm(boards.edge_board(d, "clean", planted=False), "--checks", "parts", "-c", eco)
    need(not [f for f in ev_findings(clean["ev"], None, ("fail", "warn"))], f"clean: {[f['reason'][:80] for f in ev_findings(clean['ev'], None, ('fail', 'warn'))]}")
    return ok("JLCPCB economic: C1 body 1.0 mm (2.5) and FID1 2.0 mm (3.35) from the edge fail, edge rails carry both; Sierra: part, fiducial, "
              "connector and pad-to-hole recommendations listed, none failed; clean board clean")


@case(76, "Thermal reliefs: a through-hole pad's spokes into one plane are counted and its solid join to another is found; ranked, not judged")
def t76_thermal():
    d = out_dir("t76")
    r = dfm(boards.thermal_board(d), "--checks", "parts", "--fab", "sierra")
    need(r["ev"], f"no dfm.json: {r['err'][-300:]}")
    tr = _rule(r["ev"], "thermal_relief")
    rows = {x["layer"]: x for x in tr["rows"] if x["ref"] == "J1"}
    need(rows.get("In1.Cu", {}).get("connection") == "spokes" and rows["In1.Cu"]["spokes"] == 4 and abs(rows["In1.Cu"]["spoke_mm"] - 0.3) <= 0.06,
         f"In1.Cu (thermal): {rows.get('In1.Cu')}")
    need(rows.get("In2.Cu", {}).get("connection") == "solid", f"In2.Cu (solid): {rows.get('In2.Cu')}")
    need(not tr["findings"] and _chk(r["ev"], "thermal_relief")["status"] == "ranked" and tr["params"]["guide_spokes_min"] == 4,
         f"ranking judged or guide missing: {tr['params']}")
    return ok(f"J1: 4 spokes of {rows['In1.Cu']['spoke_mm']} mm on In1.Cu, solid on In2.Cu; Sierra's guide (4 spokes) shown, not judged")


@case(77, "IPC-D-356: KiCad's netlist is plotted with the files and agrees with the board; a netlist in the files sent with a pad on another net fails")
def t77_ipc356():
    d = out_dir("t77")
    b = boards.chip_board(d, "net")
    r = dfm(b, "--checks", "output")
    m = _rule(r["ev"], "output_match")["metrics"]["plotted"].get("ipc356") or {}
    need(m.get("records", 0) > 0 and m.get("net_differences") == 0 and m.get("pads_not_on_board") == 0, f"plotted netlist: {m}")
    sent = os.path.join(d, "sent")
    shutil.rmtree(sent, ignore_errors=True)
    shutil.copytree(os.path.join(r["dir"], "fab_files"), sent)
    os.remove(os.path.join(sent, ".openpcbsi-plot"))
    nl = [f for f in os.listdir(sent) if f.endswith(".d356")][0]
    lines = open(os.path.join(sent, nl)).read().splitlines()
    k = next(i for i, ln in enumerate(lines) if ln[:3] in ("317", "327") and ln[3:17].strip() not in ("", "N/C")
             and ln[20:26].strip() not in ("", "VIA"))
    lines[k] = lines[k][:3] + "WRONGNET".ljust(14) + lines[k][17:]
    open(os.path.join(sent, nl), "w").write("\n".join(lines) + "\n")
    r2 = dfm(b, "--checks", "output", "--gerbers", sent, out=os.path.join(d, "out2"))
    bad = [f for f in ev_findings(r2["ev"], "output_match", ("fail",)) if f["kind"] == "diff:ipc356"]
    need(len(bad) == 1 and "WRONGNET" in bad[0]["reason"] and r2["rc"] == 2, f"changed netlist: {[f['reason'][:120] for f in bad]}, exit {r2['rc']}")
    return ok(f"plotted netlist: {m['records']} records agree; a pad moved to another net in the files sent fails")


def _tiny_pdf(path, pages):
    """A minimal PDF with one line of Helvetica text per page (for fab-check's document reading)."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for t in pages:
        body = f"BT /F1 10 Tf 40 700 Td ({t}) Tj ET".encode()
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body.decode()}\nendstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objs)} 0 R >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs):
        offs.append(len(out))
        out += f"{i + 1} 0 obj\n{o}\nendobj\n".encode()
    x = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode() + "".join(f"{o:010d} 00000 n \n" for o in offs).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{x}\n%%EOF\n".encode()
    open(path, "wb").write(out)


@case(78, "Documents as sources: fab-check finds a quote on the cited page of a local copy, reports a quote not on that page, leaves quotes unverified without a copy and refuses another edition")
def t78_documents():
    d = out_dir("t78")
    sys.path.insert(0, ROOT)
    import hashlib as _h
    from openpcbsi import fab
    docs = os.path.join(d, "docs")
    os.makedirs(docs, exist_ok=True)
    pdf = os.path.join(docs, "guide.pdf")
    _tiny_pdf(pdf, ["Drill to copper Min. 8 mils", "Tolerance in Solder Mask Webbing Green 4 mils"])
    sha = _h.sha256(open(pdf, "rb").read()).hexdigest()
    prof = toml(os.path.join(d, "docfab.toml"), f'''[fab]
name = "DocFab"
retrieved = "2026-11-30"
[fab.documents.g]
title = "Guide"
date = "2026-01"
file = "guide.pdf"
sha256 = "{sha}"
[published.clearance]
via_hole_to_copper_mm = {{ value = 0.2032, page = "g", doc_page = 1, quote = "Drill to copper Min. 8 mils", measurand = "hole_wall_to_copper" }}
[published.mask]
web_mm = {{ value = 0.1016, page = "g", doc_page = 1, quote = "Tolerance in Solder Mask Webbing Green 4 mils", measurand = "mask_web" }}
''')
    need(not fab.lint(fab.load(prof)), f"lint: {fab.lint(fab.load(prof))}")
    os.environ.pop("OPENPCBSI_FAB_DOCS", None)
    r0 = fab.check_pages(prof, fetch=lambda u: "")
    need(len(r0["unverified"]) == 2 and not r0["missing"], f"no local copy: {r0['unverified']}, missing {r0['missing']}")
    os.environ["OPENPCBSI_FAB_DOCS"] = docs
    try:
        r1 = fab.check_pages(prof, fetch=lambda u: "")
        found = {q["quote"]: q["found"] for q in r1["quotes"]}
        need(found["Drill to copper Min. 8 mils"] and not found["Tolerance in Solder Mask Webbing Green 4 mils"]
             and len(r1["missing"]) == 1, f"page 1 holds the first quote only: {found}")
        _tiny_pdf(pdf, ["Drill to copper Min. 10 mils", "x"])
        r2 = fab.check_pages(prof, fetch=lambda u: "")
        need(r2["pages"]["g"]["error"] and "edition" in r2["pages"]["g"]["error"], f"another edition: {r2['pages']['g']}")
    finally:
        os.environ.pop("OPENPCBSI_FAB_DOCS", None)
    return ok("a quote on its cited page found, one cited to the wrong page reported; no copy: unverified, not missing; another edition refused")


@case(79, "A board's config lives beside it: init writes <board>.openpcbsi.toml there; evaluate and dfm use it without -c; -c overrides it; a copy of the board elsewhere does not pick it up")
def t79_config_beside():
    d = out_dir("t79")
    b = boards.rail_board(d, "own", current_field="1.5A", second_rail=False)
    own = os.path.splitext(b)[0] + ".openpcbsi.toml"
    if os.path.exists(own):
        os.remove(own)
    rc, so, se, dt = run(["init", b])
    need(rc == 0 and os.path.exists(own), f"init: exit {rc}, {own} {'exists' if os.path.exists(own) else 'missing'}: {(so + se)[-200:]}")
    need(not os.path.exists(os.path.join(ROOT, "boards")), "init wrote into the openpcbsi checkout")
    txt = open(own).read().replace('reference_nets = ["GND"]', 'reference_nets = ["GND"]\nraster_res = 0.05', 1)
    open(own, "w").write(txt)
    r = evaluate(b, "--checks", "dc", "--no-drc", out=os.path.join(d, "ev"))
    cf = lambda res, key="ev": str((res.get(key) or {}).get("config"))          # paths in reports are relative to the report
    need(cf(r).endswith("own.openpcbsi.toml"), f"evaluate without -c: config {cf(r)}")
    f = dfm(b, "--checks", "service", out=os.path.join(d, "dfm"))
    need(cf(f).endswith("own.openpcbsi.toml"), f"dfm without -c: config {cf(f)}")
    other = toml(os.path.join(d, "other.toml"), "[board]\nreference_nets = [\"GND\"]\n")
    r2 = evaluate(b, "--checks", "dc", "--no-drc", "-c", other, out=os.path.join(d, "ev2"))
    need(cf(r2).endswith("other.toml"), f"-c does not override: {cf(r2)}")
    cp = os.path.join(d, "copy")
    os.makedirs(cp, exist_ok=True)
    shutil.copy(b, os.path.join(cp, "own.kicad_pcb"))
    r3 = evaluate(os.path.join(cp, "own.kicad_pcb"), "--checks", "dc", "--no-drc", out=os.path.join(d, "ev3"))
    need("detected" in cf(r3), f"a copy of the board elsewhere used another board's config: {cf(r3)}")
    return ok("init wrote the config beside the board; evaluate and dfm used it without -c; -c overrode it; a copy elsewhere was detected afresh")


@case(81, "PDN: a sourced inductance beyond the pins divides the band (target below, w L above, warn only); assumed inputs give at most warn; switching ripple matches dI/(8fC) and dI R")
def t81_pdn_split_ripple():
    d = out_dir("t81")
    b = boards.rail_board(d, "split", second_rail=True)
    rail = 'v = {v}\ntol_pct = 3.0\ncurrent_a = 1.0\nsource = "{src}"\nloads = ["{load}"]\nripple_pct = 3.0\n'
    cfg = toml(os.path.join(d, "p.toml"),
               "[rails.V18]\nnet = \"+1V8\"\n" + rail.format(v=1.8, src="U1", load="U2") +
               'step_a = 0.5\nassumed = ["step_a"]\npackage = { l_nh = 2.0, source = "test: 2 nH beyond the pins" }\n'
               'switching = { fsw_khz = 500, vin = 5.0, l_uh = 2.2, source = "test" }\n'
               "[rails.V18N]\nnet = \"+1V8\"\n" + rail.format(v=1.8, src="U1", load="U2") +
               "step_a = 0.5\npackage = { l_nh = 2.0 }\n"
               "[rails.V33]\nnet = \"+3V3\"\n" + rail.format(v=3.3, src="U3", load="U4") +
               'step_a = 0.01\npackage = { l_nh = 500.0, source = "test: 500 nH beyond the pins" }\n'
               'switching = { fsw_khz = 500, vin = 5.0, source = "test" }\n'
               '[engines]\ndc = "openpcbsi"\npdn = "openpcbsi"\n')
    r = evaluate(b, "-c", cfg, "--checks", "pdn", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rows = {x["rail"]: x for x in r["rep"]["checks"]["pdn"]["rails"]}
    fs = ev_findings(r["ev"], "pdn")
    by = lambda rail, req: [f for f in fs if f["reason"].startswith(rail + ":") and f["requirement"] == req]
    # V18: split at Zt / (2 pi L); the fixture has no capacitors, so it is over the target below the split (fail,
    # made warn by the assumed step) and its inductance is far above 2 nH beyond the split (warn)
    zt = 1.8 * 0.03 / 0.5
    sp = rows["V18"].get("split") or {}
    want = zt / (2 * math.pi * 2e-9)
    need(sp.get("f_split_hz") and abs(sp["f_split_hz"] - want) / want < 1e-6, f"V18 split {sp.get('f_split_hz')}, want {want:.4g}")
    need(rows["V18"]["f_at_max_hz"] <= want * 1.0001, f"V18 judged above its split: {rows['V18']['f_at_max_hz']}")
    g = by("V18", "G11")
    need(g and g[0]["severity"] == "warn" and "assumed: step_a" in g[0]["reason"], f"V18 target verdict: {[(f['severity'], f['reason']) for f in g]}")
    bw = by("V18", "SD10")
    need(bw and bw[0]["severity"] == "warn", f"V18 beyond the split: {[(f['severity'], f['reason']) for f in bw]}")
    # V18N: the same rail with an unsourced inductance: band not divided, verdict a fail (nothing assumed)
    need(not (rows["V18N"].get("split") or {}).get("f_split_hz"), f"unsourced inductance divided the band: {rows['V18N'].get('split')}")
    gn = by("V18N", "G11")
    need(gn and gn[0]["severity"] == "fail" and not by("V18N", "SD10"), f"V18N: {[(f['severity'], f['reason']) for f in gn]}")
    # V33: 500 nH beyond the pins is far above the board's own inductance: passes both sides of the split
    need([f["severity"] for f in by("V33", "G11")] == ["pass"] and [f["severity"] for f in by("V33", "SD10")] == ["pass"],
         f"V33: {[(f['requirement'], f['severity'], f['reason']) for f in by('V33', 'G11') + by('V33', 'SD10')]}")
    # ripple: computed on V18 against 1.8 V x 3 %; V33 has no inductance (its source is not an inductor): reported
    rp = rows["V18"].get("ripple") or {}
    need(rp.get("ripple_mv_pp", 0) > 0 and abs(rp.get("limit_mv_pp", 0) - 54.0) < 1e-6, f"V18 ripple: {rp}")
    need(by("V18", "SD11"), "no ripple verdict on V18")
    need((rows["V33"].get("ripple") or {}).get("problem") and by("V33", "SD11")[0]["severity"] == "warn",
         f"V33 ripple without an inductance: {rows['V33'].get('ripple')}")
    # closed forms of the ripple synthesis
    sys.path.insert(0, ROOT)
    from openpcbsi.pdn import switching_ripple
    c = switching_ripple(lambda f: 1 / (2j * math.pi * f * 22e-6), 500e3, 12.0, 5.0, 3.3e-6)
    cref = c["inductor_ripple_a_pp"] / (8 * 500e3 * 22e-6) * 1e3
    need(abs(c["ripple_mv_pp"] - cref) / cref < 0.01, f"ripple into 22 uF {c['ripple_mv_pp']} mV, want {cref:.3f}")
    rr = switching_ripple(lambda f: 0.01, 500e3, 12.0, 5.0, 3.3e-6)
    rref = rr["inductor_ripple_a_pp"] * 10
    need(abs(rr["ripple_mv_pp"] - rref) / rref < 0.02, f"ripple into 10 mOhm {rr['ripple_mv_pp']} mV, want {rref:.3f}")
    return ok(f"split {sp['f_split_hz'] / 1e6:.2f} MHz; V18 warn (assumed) + beyond warn {sp.get('max_ratio_beyond')} x; "
              f"unsourced not divided (fail); V33 pass both; ripple {rp['ripple_mv_pp']:.1f} mV; 22 uF {c['ripple_mv_pp']:.2f} "
              f"({cref:.2f}), 10 mOhm {rr['ripple_mv_pp']:.2f} ({rref:.2f}) mV")


@case(82, "PDN inputs: KiPI rows get the same band and split as openpcbsi's engine; a KiCad 6 board's references and values are read; values in library-name style are parsed; unreadable capacitors are named")
def t82_pdn_inputs():
    d = out_dir("t82")
    sys.path.insert(0, ROOT)
    from types import SimpleNamespace
    from openpcbsi import kipi_bridge, pdn, run as orun
    # KiPI: a synthetic AC result, a pure 129 pH at the load against 33.3 mOhm (crosses at 41 MHz), with
    # 0.233 nH sourced beyond the pins (split at 22.8 MHz): judged below the split it passes; above, 0.55 x w L
    f = np.logspace(5, 9, 200)
    z = 2 * np.pi * f * 129e-12 + 1e-3
    zt = 5.0 * 0.01 / 1.5
    rail = {"net": "+5V", "v": 5.0, "ripple_pct": 1.0, "step_a": 1.5, "current_a": 3.0,
            "package": {"l_nh": 0.233, "source": "test"}}
    res = {"ac": {"VRM": {"freqs_hz": f.tolist(), "caps": [], "missing_caps": [], "plane_capacitance_f": 0.0, "solve_s": 0.0,
                          "warnings": [], "probes": [{"name": "R5", "z_mag": z.tolist(), "target_ohm": zt, "target_hz": 1e8}]}}}
    row = kipi_bridge.pdn_rows(SimpleNamespace(cfg={"rails": {"R5": rail}}), res, {"R5": "VRM"})[0]
    sp = row.get("split") or {}
    want = zt / (2 * np.pi * 0.233e-9)
    need(sp.get("f_split_hz") and abs(sp["f_split_hz"] - want) / want < 1e-6, f"KiPI row not split: {sp}")
    need(row["max_ratio"] < 1.0 and 0.5 < sp.get("max_ratio_beyond", 0) < 0.6,
         f"KiPI row: {row['max_ratio']} x target below, {sp.get('max_ratio_beyond')} x w L above (want < 1 and ~0.55)")
    rail2 = dict(rail, package={"l_nh": 0.233})
    row2 = kipi_bridge.pdn_rows(SimpleNamespace(cfg={"rails": {"R5": rail2}}), res, {"R5": "VRM"})[0]
    need(row2["max_ratio"] > 2.0 and not (row2.get("split") or {}).get("f_split_hz"),
         f"unsourced KiPI row: {row2['max_ratio']}, {row2.get('split')}")
    # values in library-name style; ratings and package codes are not values
    want_v = {"C_47u_0805": 47e-6, "C_10u_25V_0603": 10e-6, "R_0R_22.4A_0603": 0.0, "L_3u3_5.9A_XEL4030": 3.3e-6,
              "R_2k2_0402": 2200.0, "4.7u 6.3V": 4.7e-6, "10mR": 0.01, "C_0603": None, "TPS565208DDCR": None}
    bad = {}
    for s, v in want_v.items():
        g = pdn.parse_value(s)
        if (v is None and g is not None) or (v is not None and (g is None or abs(g - v) > 1e-9 * max(1.0, v))):
            bad[s] = g
    need(not bad, f"values read wrong: {bad}")
    # a KiCad 6 board: references and values come from fp_text; the capacitor with no readable value is named
    p, parts = boards.kicad6_board(d)
    cfg = toml(os.path.join(d, "c.toml"), '[board]\nreference_nets = ["GND"]\n')
    b, cf, cx = orun.load(p, cfg, refresh=True)
    got = sorted((f["ref"], f["value"]) for f in b.fps.values())
    need(got == sorted(parts), f"KiCad 6 references and values: {got}, want {sorted(parts)}")
    unread = []
    caps = pdn.cap_models(cx, "+1V8", unread)
    need(sorted(c["ref"] for c in caps) == ["C1", "C2", "C3"] and unread == ["C4 ('C_0603')"],
         f"capacitors modelled {[c['ref'] for c in caps]}, unread {unread}")
    return ok(f"KiPI split {sp['f_split_hz'] / 1e6:.1f} MHz, {row['max_ratio']} x below, {sp['max_ratio_beyond']} x w L above; "
              f"unsourced {row2['max_ratio']} x; {len(want_v)} values; KiCad 6: {len(got)} references and values; C4 named unreadable")


@case(83, "PDN drafts and connector library: init finds a buck rail from its inductor (switch node not a rail, supervisor not a regulator), drafts assumed, switching and the library's connector; the library gives L per contact / pads on the net")
def t83_pdn_drafts_library():
    d = out_dir("t83")
    sys.path.insert(0, ROOT)
    import tomllib
    from openpcbsi import connectors
    need(not connectors.lint(), f"connector library: {connectors.lint()}")
    b = boards.som_board(d)
    rc, so, se, dt = run(["init", b])
    cp = b[:-len(".kicad_pcb")] + ".openpcbsi.toml"
    need(rc == 0 and os.path.exists(cp), f"init: rc {rc}, {se[-300:]}")
    text = open(cp).read()
    cfg = tomllib.loads(text)
    rails = {r["net"]: (k, r) for k, r in cfg.get("rails", {}).items()}
    need("+5V_SOM" in rails and "SW_5V" not in rails, f"rails drafted: {sorted(rails)}")
    key, r5 = rails["+5V_SOM"]
    need(r5["source"] == "L1" and "J1" in r5["loads"], f"+5V_SOM: source {r5['source']}, loads {r5['loads']} (want L1 and J1)")
    need("U3" not in [r for _, (k, x) in rails.items() for r in [x["source"]]], "the supervisor U3 was taken for a regulator")
    need(r5.get("package") == {"connector": "samtec_adm6_adf6_5mm", "ref": "J1"}, f"package drafted: {r5.get('package')}")
    block = text.split(f"[rails.{key}]")[1].split("\n[")[0]
    need("# assumed = " in block and "# switching = " in block and "U1 (TPS565208DDCR)" in block,
         f"drafted comments for {key}:\n{block}")
    # the library resolves at evaluation: 1.4 nH per contact over J1's six pads on the rail, with its source
    cfg2 = toml(os.path.join(d, "p.toml"), f"""
[rails.S5]
net = "+5V_SOM"
v = 5.0
tol_pct = 5.0
current_a = 3.0
source = "L1"
loads = ["J1"]
ripple_pct = 1.0
step_a = 1.5
package = {{ connector = "samtec_adm6_adf6_5mm", ref = "J1" }}
[rails.S5X]
net = "+5V_SOM"
v = 5.0
tol_pct = 5.0
current_a = 3.0
source = "L1"
loads = ["J1"]
ripple_pct = 1.0
step_a = 1.5
package = {{ connector = "no_such_connector" }}
""")
    r = evaluate(b, "-c", cfg2, "--checks", "pdn", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rows = {x["rail"]: x for x in r["rep"]["checks"]["pdn"]["rails"]}
    sp = rows["S5"].get("split") or {}
    need(sp.get("contacts") == 6 and abs(sp.get("l_nh", 0) - 1.4 / 6) < 1e-3 and "connectors.toml" in (sp.get("source") or ""),
         f"library resolution: {sp}")
    want = 5.0 * 0.01 / 1.5 / (2 * math.pi * sp["l_nh"] * 1e-9)
    need(abs(sp["f_split_hz"] - want) / want < 1e-6, f"split {sp['f_split_hz']}, want {want:.4g}")
    bad = [f for f in ev_findings(r["ev"], "pdn") if f["reason"].startswith("S5X:") and "not resolved" in f["reason"]]
    need(bad and bad[0]["severity"] == "warn" and not (rows["S5X"].get("split") or {}).get("f_split_hz"),
         f"unknown connector: {rows['S5X'].get('split')}, {[f['reason'] for f in bad]}")
    return ok(f"init: {key} from L1 to {r5['loads']}, package and switching drafted; library {sp['l_nh']} nH "
              f"({sp['contacts']} contacts), split {sp['f_split_hz'] / 1e6:.1f} MHz; unknown connector warned, band whole")


def _rp(ev, check, sev=("fail", "warn")):
    return [f for f in ev_findings(ev, check, sev) if not f.get("area")]


@case(84, "Reference plane: a track's own via hole is no fail, a neighbour's hole merged with it and a slot still fail, a hole that reaches only the side margin is a warning; centre and margin stretches are reported apart")
def t84_own_via():
    d = out_dir("t84")
    b = boards.own_via_board(d)
    r = evaluate(b, "-c", _cfg_class(d, "ov"), "--checks", "drc", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    fails = _rp(r["ev"], "ref_plane", ("fail",))
    need(all(f["layer"] == "F.Cu" for f in fails), f"fails on B.Cu (own via hole in In2): {[(f['layer'], f['x']) for f in fails]}")
    slot = [f for f in fails if 9.9 <= f["x"] <= 10.1]
    merged = [f for f in fails if 18.9 <= f["x"] <= 19.25]
    need(len(fails) == 2 and slot and merged, f"fails at {[(round(f['x'], 2), f['value']) for f in fails]} (want the slot at x 10 and the merged hole at x ~19.1)")
    need(0.4 <= slot[0]["value"] <= 0.7 and 0.25 <= merged[0]["value"] <= 0.55 and merged[0]["x"] + merged[0]["value"] <= 19.6,
         f"lengths: slot {slot[0]['value']}, merged {merged[0]['value']} from x {merged[0]['x']}")
    need(all("the centre line" in f["reason"] for f in fails), "a fail is not a centre-line stretch")
    near_own = [f for f in fails if f["x"] > 19.6]
    need(not near_own, f"the own via hole failed: {near_own}")
    marg = [f for f in _rp(r["ev"], "ref_plane", ("warn",)) if 13.3 <= f["x"] <= 14.0]
    need(marg and "only the side margin" in marg[0]["reason"] and 0.5 <= marg[0]["value"] <= 1.0,
         f"no margin warning at N3: {[(f['x'], f['reason']) for f in _rp(r['ev'], 'ref_plane', ('warn',))]}")
    m = [x for x in r["rep"]["checks"]["drc"] if x["rule"] == "ref_plane"][0]["metrics"]["LANE1"]
    need(0.8 <= m["excused_own_via_hole_mm"] <= 1.3, f"own via hole excused over {m['excused_own_via_hole_mm']} mm")
    return ok(f"own hole excused {m['excused_own_via_hole_mm']} mm; slot {slot[0]['value']} mm and merged hole {merged[0]['value']} mm fail; "
              f"margin {marg[0]['value']} mm warns")


def _cli_1099():
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    for c in snapshot.cli_candidates():
        if snapshot._vtuple(snapshot.cli_version(c)) >= (10, 99):
            return c
    return None


@case(85, "KiCad 10.99 files: read as they are (no downgrade) and equal to KiCad's own reading of the 10.0 original; KiCad DRC, refill and plots run with a kicad-cli that opens them; without one, a clear error")
def t85_native():
    d = out_dir("t85")
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    from openpcbsi.parse import compare
    cli = _cli_1099()
    if not cli:
        return blocked("needs a KiCad 10.99 kicad-cli: set OPENPCBSI_KICAD_CLI or BACKPLANE_KICAD_CLI to it")
    b = boards.som_board(d)
    nd = os.path.join(d, "native")
    os.makedirs(nd, exist_ok=True)
    nb = os.path.join(nd, "som.kicad_pcb")
    shutil.copy(b, nb)
    pr = subprocess.run([cli, "pcb", "upgrade", "--force", nb], capture_output=True, text=True, timeout=600)
    need(pr.returncode == 0 and (snapshot.file_version(nb) or 0) > snapshot.FILE_VERSION_MAX,
         f"upgrade with {cli} gave file version {snapshot.file_version(nb)}: {(pr.stderr or pr.stdout)[-200:]}")
    old = {k: os.environ.get(k) for k in ("OPENPCBSI_KICAD_CLI", "OPENPCBSI_NO_REFILL")}
    os.environ["OPENPCBSI_KICAD_CLI"] = cli
    try:
        nat = snapshot.load_or_extract(nb, os.path.join(d, "c"), refresh=True, reader="file")
        gold = snapshot.load_or_extract(b, os.path.join(d, "c"), refresh=True, reader="pcbnew")
        diff = compare.differences(gold, nat)
        need(nat.get("downgraded") is None, f"the 10.99 file was downgraded: {nat.get('downgraded')}")
        need(not diff["problems"], f"native reading differs from KiCad's: {diff['problems'][:4]}")
        r = evaluate(nb, "--checks", "drc", out=os.path.join(d, "ev"))
        km = (r["ev"] or {}).get("kicad_drc") or {}
        need(km.get("ran") and str(km.get("kicad", "")).startswith("10.99"), f"KiCad DRC on the 10.99 file: {km} {r['err'][-200:]}")
    finally:
        for k, v in old.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
    note = ""
    if snapshot._vtuple(snapshot.cli_version("kicad-cli")) < (10, 99) and not os.environ.get("BACKPLANE_KICAD_CLI") and not os.environ.get("OPENPCBSI_KICAD_CLI"):
        try:
            snapshot.kicad_cli(nb)
            need(False, "a 10.99 file got a 10.0 kicad-cli")
        except snapshot.InputError as e:
            need("OPENPCBSI_KICAD_CLI" in str(e), f"unclear error: {e}")
            note = "; without one: a clear error"
    tr = open(nb).read().count("(transform")
    return ok(f"{diff['compared'].get('footprints')} footprints ({tr} placed by transform), {diff['compared'].get('pads')} pads equal to KiCad's; "
              f"DRC by KiCad {km.get('kicad')}{note}")


@case(86, "Layout stage: connectivity from KiCad's DRC when it ran, else from copper by shape: a net joined only through an inner plane by vias is connected; KiCad's DRC agrees")
def t86_connectivity():
    d = out_dir("t86")
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot, stage
    b = boards.connect_board(d)
    snap = snapshot.load_or_extract(b, os.path.join(d, "c"), refresh=True)
    geo = stage.analyse(snap)
    need(geo["incomplete_nets"] == ["OPEN"] and geo["stage"] == "routing" and geo["stage_source"] == "openpcbsi geometry",
         f"by geometry: {geo}")
    r = evaluate(b, "--checks", "drc", out=os.path.join(d, "ev"))
    need(r["ev"] and (r["ev"].get("kicad_drc") or {}).get("ran"), f"KiCad DRC did not run: {r['err'][-200:]}")
    need(r["ev"].get("incomplete_nets") == ["OPEN"] and r["ev"].get("stage_source") == "kicad drc",
         f"from KiCad's DRC: {r['ev'].get('incomplete_nets')} ({r['ev'].get('stage_source')})")
    return ok("+1V8 through its In2 plane connected, OPEN incomplete: by geometry and by KiCad's DRC")


@case(87, "Skew rules: a pair takes the last .kicad_dru rule that matches it, as KiCad does; KiCad's DRC agrees in both orders")
def t87_skew_order():
    d = out_dir("t87")
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    from gen import Board
    res = []
    general = "(rule general (condition \"A.inDiffPair('LANE*')\") (constraint skew (max 1mm)))"
    specific = "(rule specific (condition \"A.inDiffPair('LANE0_TX')\") (constraint skew (max 10mm)))"
    for tag, rules, want in (("spec_last", (general, specific), "specific"), ("gen_last", (specific, general), "general")):
        p = os.path.join(d, tag, tag + ".kicad_pcb")
        os.makedirs(os.path.dirname(p), exist_ok=True)
        bb = Board(p, layers=4, size=(40, 20))
        bb.plane("In1.Cu", "GND")
        bb.plane("In2.Cu", "GND")
        yp, yn = 10 - 0.135, 10 + 0.135
        bb.track("F.Cu", [(5, yp), (12, yp), (13, 8.5)], 0.12, "LANE0_TX_P")
        bb.via(13, 8.5, "LANE0_TX_P")
        bb.track("B.Cu", [(13, 8.5), (17, 8.5)], 0.12, "LANE0_TX_P")
        bb.via(17, 8.5, "LANE0_TX_P")
        bb.track("F.Cu", [(17, 8.5), (18, yp), (35, yp)], 0.12, "LANE0_TX_P")
        bb.track("F.Cu", [(5, yn), (35, yn)], 0.12, "LANE0_TX_N")
        for rr in rules:
            bb.rule(rr)
        bb.save()
        rk = evaluate(p, "-c", _cfg_class(d, tag), "--checks", "timing", "--no-drc")
        ds = (rk["rep"] or {}).get("checks", {}).get("timing", {}).get("dru_skew") or []
        need([x["rule"] for x in ds] == [want], f"{tag}: rules judged {[x['rule'] for x in ds]}, want only {want}")
        warned = bool([f for f in ev_findings(rk["ev"], "timing", ("warn",)) if "length skew" in f["reason"]])
        out = os.path.join(d, tag + "_drc.json")
        subprocess.run([snapshot.kicad_cli(p), "pcb", "drc", "--severity-all", "--format", "json", "-o", out, p],
                       capture_output=True, text=True, timeout=600)
        kicad = bool([v for v in json.load(open(out)).get("violations", []) if v.get("type") == "skew_out_of_range"])
        need(warned == kicad == (want == "general"), f"{tag}: openpcbsi warns {warned}, KiCad reports {kicad}")
        res.append(f"{tag}: {want} ({'over' if kicad else 'within'} it, as KiCad)")
    return ok("; ".join(res))


@case(88, "Reference layers: a supply plane carrying ground via pads (over 2 % of the layer) is not a reference; the decision is from zone fills")
def t88_ref_by_fill():
    d = out_dir("t88")
    sys.path.insert(0, ROOT)
    from openpcbsi import run as orun
    b = boards.stitched_supply_board(d)
    cfg = toml(os.path.join(d, "c.toml"), '[board]\nreference_nets = ["GND"]\n')
    bd, cf, cx = orun.load(b, cfg, refresh=True)
    L = bd.L
    old = float(cx.refmask(L["In3.Cu"]).mean())
    need(old > 0.02, f"the fixture does not exercise the old test: ground copper on In3 {old:.3f}")
    refs = [bd.layers[x] for x in cx.ref_layers(L["In2.Cu"])]
    need(refs == ["In1.Cu"] and cx.plane_fraction(L["In3.Cu"]) == 0.0, f"In2 referenced to {refs} (In3 fill {cx.plane_fraction(L['In3.Cu'])})")
    return ok(f"In2 -> In1 only; ground via pads are {old * 100:.1f} % of In3, its ground fill 0 %")


@case(89, "Impedance: judged per class on that class's own nets with at least 1 mm in the geometry; findings name a net of the class")
def t89_impedance_class():
    d = out_dir("t89")
    b = boards.two_class_board(d)
    cfg = toml(os.path.join(d, "c.toml"), """
[classes.HS]
patterns = ["LANE*"]
rise_ps = 35
nyquist_ghz = 6.25
z_diff = 100.0
z_tol = 10.0
[classes.U]
patterns = ["USB*"]
rise_ps = 100
nyquist_ghz = 2.5
z_diff = 60.0
z_tol = 5.0
""")
    r = evaluate(b, "-c", cfg, "--checks", "impedance", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rows = [x for x in r["rep"]["checks"]["impedance"]["rows"] if x["kind"] == "pair" and x["layer"] == "F.Cu" and abs(x["w"] - 0.12) < 1e-6]
    need(rows, "no F.Cu 0.12 mm pair row")
    tg = {t["class"]: t for t in rows[0].get("targets", [])}
    need(set(tg) == {"HS", "U"}, f"classes judged: {sorted(tg)}")
    need(tg["U"]["nets"] == ["USB1_D_N", "USB1_D_P"] and 9.0 <= tg["U"]["length_mm"] <= 11.0,
         f"class U on {tg['U']['nets']} over {tg['U']['length_mm']} mm (want USB1_D only, ~10 mm)")
    need(tg["HS"]["nets"] == ["LANE0_TX_N", "LANE0_TX_P"], f"class HS on {tg['HS']['nets']}")
    fs = [f for f in ev_findings(r["ev"], "impedance") if "class U" in f["reason"]]
    # on the 0.12 mm geometry a class U finding names USB1_D; USB0_D is judged only on its own 10 mm at w 0.2 (x 8-18),
    # never at its 0.6 mm stretch (x 5-5.6)
    on012 = [f for f in fs if "w=0.12" in f["reason"]]
    need(on012 and all(f["nets"][0].startswith("USB1_D") for f in on012), f"class U findings at w 0.12 name {[f['nets'] for f in on012]}")
    need(all(f["x"] >= 7.9 for f in fs if f["nets"][0].startswith("USB0_D")), f"USB0_D judged at its short stretch: {[(f['nets'], f['x']) for f in fs]}")
    return ok(f"HS on LANE0_TX ({tg['HS']['length_mm']} mm), U on USB1_D ({tg['U']['length_mm']} mm), USB0_D's 0.6 mm not judged")


@case(90, "Return vias: a via in a gap of a supply plane is not asked for a ground via joining that plane; the layer's zones decide")
def t90_return_supply():
    d = out_dir("t90")
    b = boards.supply_gap_board(d)
    r = evaluate(b, "-c", _cfg_class(d, "sg"), "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rv = [x for x in r["rep"]["checks"]["drc"] if x["rule"] == "return_via"][0]
    fails = _rp(r["ev"], "return_via", ("fail",))
    need(not fails, f"return via asked of the supply plane: {[f['reason'] for f in fails]}")
    w = rv["metrics"].get("LANE1", {}).get("worst_return_mm")
    need(w is not None and w <= 1.0, f"worst return via {w} mm (the GND via is 0.6 mm away)")
    return ok(f"In2 (+3V3 only) not required; nearest ground via joining In1 at {w} mm")


def _dc_row(rep, rail):
    d = (rep or {}).get("checks", {}).get("dc") or {}
    return next((x for x in (d.get("rails", []) if isinstance(d, dict) else d) if x.get("rail") == rail), None)


@case(91, "DC drop: a pad joined to a pour only by thermal-relief spokes (its centre in the pour's cut-out) is connected, as KiCad connects it")
def t91_thermal_spokes():
    d = out_dir("t91")
    cfg = toml(os.path.join(d, "r.toml"), """
[rails.P28]
net = "+28V"
v = 28.0
current_a = 2.0
source = "J1"
loads = ["U1"]
""")
    rows = {}
    for conn in ("thermal", "full"):
        b = boards.thermal_rail_board(d, "rail_" + conn, connect=conn)
        r = evaluate(b, "-c", cfg, "--checks", "dc", "--no-drc", out=os.path.join(d, "run_" + conn))
        row = _dc_row(r["rep"], "P28")
        need(row, f"{conn}: no DC result: {r['err'][-300:]}")
        need(not row.get("problems"), f"{conn}: {row.get('problems')}")
        need(row.get("drop_mv") is not None and row["drop_mv"] > 0, f"{conn}: drop {row.get('drop_mv')}")
        rows[conn] = row["drop_mv"]
    need(rows["full"] <= rows["thermal"] <= rows["full"] + 5.0,
         f"spokes {rows['thermal']} mV against solid {rows['full']} mV (expected equal or a little more)")
    return ok(f"through spokes {rows['thermal']:.2f} mV, solid {rows['full']:.2f} mV at 2 A")


@case(92, "PDN: a rail whose loads are not connected to the source in copper gets no verdict (pending/not evaluated), never a pass at 0 ohm")
def t92_pdn_unconnected():
    d = out_dir("t92")
    b = boards.rail_board(d, "unrouted", unrouted=True, second_rail=False)
    cfg = toml(os.path.join(d, "r.toml"), """
[rails.V1V8]
net = "+1V8"
v = 1.8
current_a = 1.5
source = "U1"
loads = ["U2"]
ripple_pct = 3.0
step_a = 0.5
""")
    r = evaluate(b, "-c", cfg, "--checks", "pdn", "--no-drc")
    need(r["ev"], f"no evaluation: {r['err'][-300:]}")
    mine = [f for f in r["ev"]["findings"] if f["check"] == "pdn" and "V1V8" in f["reason"]]
    need(mine, "no PDN finding for the unconnected rail")
    passed = [f["reason"] for f in mine if f["severity"] == "pass"]
    need(not passed, f"a verdict on an unconnected rail: {passed}")
    need(any("no load pad" in f["reason"] for f in mine), f"not reported as unconnected: {[f['reason'] for f in mine]}")
    return ok(f"{mine[0]['severity']}: {mine[0]['reason'][:100]}")


@case(93, "Second reader: KiCad 10.99 writes a footprint's placement as a transform block; it is read as the same placement as (at x y angle), a scale it cannot read is refused, and a failed second reading is reported, not a crash")
def t93_transform_placement():
    from openpcbsi.parse import kicadfiles as K
    from openpcbsi import snapshot as S
    d = out_dir("t93")
    src = open(boards.supply_gap_board(d)).read()
    root = K._blocks(src, 0, len(src), "kicad_pcb")[0]
    spans = []
    for fa, fb in K._blocks(src, root[0] + 1, root[1] - 1, "footprint"):
        for ca, cb in K._children(src, fa, fb):
            if src[ca:cb].startswith("(at "):
                spans.append((ca, cb, src[ca + 4:cb - 1].split()[:2]))
    need(len(spans) == 2, f"{len(spans)} footprint placements found")

    def write(name, fmt, version=None):
        t = src
        for ca, cb, (x, y) in reversed(spans):
            t = t[:ca] + fmt.format(x=x, y=y) + t[cb:]
        if version:
            t = t.replace("(version ", "(version " + version + ")\n\t(old_version ", 1)
        path = os.path.join(d, name)
        open(path, "w").write(t)
        return path
    a = write("at.kicad_pcb", "(at {x} {y} 90)")
    b = write("transform.kicad_pcb", "(transform (translate {x} {y}) (rotate 90) (scale 1 1))", "20261031")
    c = write("scaled.kicad_pcb", "(transform (translate {x} {y}) (rotate 90) (scale -1 1))", "20261031")
    ra, rb = K.extract(a), K.extract(b)
    key = lambda r: (sorted((f["ref"], round(f["x"], 4), round(f["y"], 4), f["rot"], f["side"]) for f in r["footprints"]),
                     sorted((q["ref"], q["num"], round(q["x"], 4), round(q["y"], 4)) for q in r["pads"]))
    need(key(ra) == key(rb), f"transform read differently: {key(rb)} against {key(ra)}")
    need(all(f["rot"] == 90.0 for f in rb["footprints"]), f"rotations lost: {rb['footprints']}")
    try:
        K.extract(c)
        need(False, "a transform scale of -1 1 was read without a word")
    except ValueError as e:
        need("scale" in str(e), f"refused for another reason: {e}")
    snap = {"sha256": "0" * 64, "board": c, "cache_tag": "t93"}
    x = S.cross_check(snap, d)
    need(x.get("error") and "scale" in x["error"] and x["n_problems"] == 0, f"failed reading not reported as such: {x}")
    return ok(f"{len(rb['footprints'])} footprints and {len(rb['pads'])} pads read alike from (at) and (transform); scale -1 1 refused; "
              f"failed second reading reported: {x['error'][:60]}")


@case(94, "Copper graphics with a net: the shape is read as that net's copper (not '<no net>'), and a track ending on it is not a dangling end")
def t94_netted_shape():
    d = out_dir("t94")
    b = boards.netted_shape_board(d)
    r = evaluate(b, "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    from openpcbsi import run as runmod, snapshot as S
    snap = S.load_or_extract(b, runmod.CACHE)
    polys = [g for g in snap.get("copper_gfx", []) if g["polys"]]
    need(len(polys) == 1 and polys[0]["net"] == "SIG1", f"polygon nets {[g['net'] for g in polys]}")
    st = [x for x in r["rep"]["checks"]["drc"] if x["rule"] == "stubs"][0]
    sig = [f for f in st["findings"] if f.get("net") == "SIG1"]
    need(len(sig) == 1 and abs(sig[0]["x"] - 5.0) < 0.01, f"SIG1 dangling ends {[(f['x'], f['y']) for f in sig]} (only the west end at x 5)")
    return ok("the polygon is SIG1; one dangling end, at (5, 14)")


@case(95, "Thermal vias: plated through-hole pads of the part, on the exposed pad's net and inside it, count as its thermal vias; a part with no exposed pad is not given one")
def t95_footprint_thermal_vias():
    d = out_dir("t95")
    b = boards.footprint_thermal_vias_board(d)
    cfg = toml(os.path.join(d, "tv.toml"), """
[rules.thermal_vias]
parts = ["U1", "U2"]
""")
    r = evaluate(b, "-c", cfg, "--checks", "drc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    tv = [x for x in r["rep"]["checks"]["drc"] if x["rule"] == "thermal_vias"][0]
    m = tv["metrics"].get("U1", {})
    need(m.get("vias_in_pad") == 4 and m.get("footprint_vias") == 4, f"metrics {m}")
    need(not tv["findings"], f"findings {[f.get('msg') for f in tv['findings']]}")
    need("U2" not in tv["metrics"], f"U2 (no exposed pad) was given one: {tv['metrics'].get('U2')}")
    return ok(f"U1 exposed pad {m.get('pad_area_mm2')} mm2: {m['vias_in_pad']} vias, all in the footprint; U2 has none and is not judged")


LQ_RULES = ("decap_loop", "decap_wiring", "regulator_loop", "switch_node", "crystal", "sensitive_node", "ground_share")


def _lq(rep):
    return {x["rule"]: x for x in (rep or {}).get("checks", {}).get("drc", []) if str(x.get("spec", "")).startswith("LQ")}


def _near(a, b, tol):
    return a is not None and abs(a - b) <= tol


@case(96, "Layout quality: what each net is for, read from the netlist; decoupling loop and wiring, regulator loops, switch-node copper, crystal distance, sensitive nodes and ground share measured as rankings (not judged), or judged against a sourced limit")
def t96_layout_quality():
    d = out_dir("t96")
    res, paths = {}, {}
    for v in ("ref", "worse"):
        b = boards.layout_quality_board(d, "lq_" + v, v)
        paths[v] = b
        exp = json.load(open(b + ".expected.json"))
        r = evaluate(b, "--checks", "drc", "--no-drc")
        need(r["rep"], f"{v}: no report: {r['err'][-300:]}")
        lq = _lq(r["rep"])
        need(set(LQ_RULES) | {"layout_board"} <= set(lq), f"{v}: layout-quality results {sorted(lq)}")
        roles = lq["layout_board"]["summary"]["roles"]
        need({"+3V3", "+5V"} <= set(roles["rails"]) and "L1:SW" in roles["switch_nodes"]
             and {"XI", "XO"} <= set(roles["sensitive"]), f"{v}: roles {roles}")
        m = lq["decap_loop"]["metrics"]
        u1 = m.get("U1 +3V3", {})
        need(u1.get("pins") == 2, f"{v}: U1's enable pin (pin type input) was taken as a supply pin: {u1}")
        need(_near(u1.get("loop_mm"), exp["decap_U1"], 0.05), f"{v}: U1 +3V3 loop {u1.get('loop_mm')}, expected {exp['decap_U1']:.2f}")
        need(_near(m.get("U3 VIN", {}).get("loop_mm"), exp["decap_U3_VIN"], 0.05), f"{v}: U3 VIN {m.get('U3 VIN')}")
        w = lq["decap_wiring"]["metrics"].get("U1 +3V3", {})
        if exp["c2_wired"]:
            need(w.get("indirect") == 0, f"{v}: wiring {w}")
        else:
            need(w.get("indirect") == 1 and [x["pin"] for x in w["not_direct"]] == ["8"], f"{v}: C2's 18.5 mm detour not found: {w}")
        rl = lq["regulator_loop"]["metrics"].get("L1 SW", {})
        need(rl.get("kind") == "switching" and _near(rl.get("loop_mm"), exp["hot_loop"], 0.05),
             f"{v}: input loop {rl}, expected {exp['hot_loop']:.2f}")
        sw = lq["switch_node"]["metrics"].get("L1 SW", {})
        need(_near(sw.get("area_mm2"), exp["switch_area"], 0.3), f"{v}: switch node {sw}, expected {exp['switch_area']:.2f} mm2")
        cr = lq["crystal"]["metrics"]
        need(all(_near(cr.get(f"Y1 {n}", {}).get("to_ic_mm"), exp["crystal"], 0.05) for n in ("XI", "XO")),
             f"{v}: crystal {cr}, expected {exp['crystal']:.2f}")
        sn = lq["sensitive_node"]["metrics"]
        need(_near(sn.get("XI", {}).get("length_mm"), exp["xi_length"], 0.1) and 0.7 <= sn["XI"]["coupled_mm2"] <= 1.1
             and sn.get("XO", {}).get("coupled_mm2") == 0, f"{v}: sensitive nodes {sn}")
        gs = lq["ground_share"]["summary"].get("share")
        need(_near(gs, exp["ground_share"], 0.01), f"{v}: ground share {gs}, expected {exp['ground_share']:.3f}")
        st = {c["check"]: c["status"] for c in r["ev"]["checks"]}
        need(all(st.get(k) == "not judged" for k in LQ_RULES), f"{v}: a ranking was judged: {[(k, st.get(k)) for k in LQ_RULES]}")
        need(not [f for x in lq.values() for f in x["findings"] if f["severity"] != "info"],
             f"{v}: a ranking gave a finding above info")
        res[v] = lq
    found = lambda v: {(f["rule"], f.get("part")) for x in res[v].values() for f in x["findings"]}
    need(found("ref") == {("decap_wiring", "U1")}, f"ref: findings {found('ref')} (only C2's detour expected)")
    need({("crystal", "Y1"), ("decap_loop", "U1")} <= found("worse"), f"worse: findings {found('worse')}")
    # a sourced limit makes the crystal a judged check; the other measures stay rankings
    cfg = toml(os.path.join(d, "judge.toml"), """
[rules.layout.judge]
crystal_mm = 15.0
source = { kind = "standard", document = "acceptance test limit" }
""")
    r = evaluate(paths["worse"], "-c", cfg, "--checks", "drc", "--no-drc")
    st = {c["check"]: c["status"] for c in (r["ev"] or {}).get("checks", [])}
    need(st.get("crystal") == "warn" and st.get("decap_loop") == "not judged", f"judged: statuses {st}")
    # a free-text source is refused
    cfg = toml(os.path.join(d, "free.toml"), '[rules.layout.judge]\ncrystal_mm = 15.0\nsource = "a forum post"\n')
    r = evaluate(paths["worse"], "-c", cfg, "--checks", "drc", "--no-drc")
    need(r["rc"] == 3 and "[rules.layout.judge]" in r["err"], f"free-text source: rc {r['rc']}, {r['err'][-300:]}")
    w = res["worse"]
    return ok(f"ref and worse layouts: every figure as constructed (U1 loop {res['ref']['decap_loop']['metrics']['U1 +3V3']['loop_mm']} / "
              f"{w['decap_loop']['metrics']['U1 +3V3']['loop_mm']} mm, crystal {w['crystal']['metrics']['Y1 XI']['to_ic_mm']} mm, "
              f"ground share {w['ground_share']['summary']['share']}); rankings not judged; a sourced limit judges; free text refused")


@case(97, "Layout score: a layout scored against a reference layout of the same design (RealPCB's reward): the reference scores 1.0 against itself, a worse placement below it and the reverse above it, an unfinished layout below 0.5")
def t97_layout_score():
    d = out_dir("t97")
    ref, worse, unf = (boards.layout_quality_board(d, "lq_" + v, v) for v in ("ref", "worse", "unfinished"))
    cfg = toml(os.path.join(d, "lq.toml"), '[board]\nreference_nets = ["GND"]\n')

    def score(a, b):
        rc, so, se, dt = run(["compare", a, b, "-c", cfg, "--checks", "drc"])
        m = re.search(r"compare: (.*)/compare\.html", so)
        need(m, f"compare did not finish: {se[-400:]}")
        return json.load(open(os.path.join(m.group(1), "compare.json")))["layout_score"]
    same = score(ref, ref)
    need(same.get("finished") and same.get("score") == 1.0, f"the reference against itself: {same}")
    s = score(ref, worse)
    dec = math.sqrt(max(1 / 3, (2.5 + 0.5) / (12.5 + 0.5)) * 1.0)       # U1 +3V3 clipped; U3 VIN unchanged
    sens = (20 + 10) / (44 + 10)                                         # XI + XO: 20 mm against 44 mm
    need(s.get("finished") and s["score"] < 1.0, f"worse against ref: {s}")
    need(_near(s["ratios"].get("decoupling_loop"), dec, 0.02), f"decoupling ratio {s['ratios'].get('decoupling_loop')}, expected {dec:.3f}")
    need(_near(s["ratios"].get("sensitive_length"), sens, 0.02), f"sensitive-length ratio {s['ratios'].get('sensitive_length')}, expected {sens:.3f}")
    back = score(worse, ref)
    need(back.get("finished") and back["score"] > 1.0, f"ref against worse: {back}")
    u = score(ref, unf)
    need(u.get("finished") is False and u["score"] < 0.5, f"unfinished against ref: {u}")
    return ok(f"itself 1.0; worse {s['score']} (decoupling {s['ratios']['decoupling_loop']}, sensitive length "
              f"{s['ratios']['sensitive_length']}); the reverse {back['score']}; unfinished {u['score']}")


# RealPCB's public boards (github.com/esunalabs/realpcb, Apache-2.0 grader; each board under its upstream licence).
# Only the production layout and the grader's recorded figures of each task are fetched, at the pinned commit, into
# the cache (never into the repository: the tasks carry a canary asking that they stay out of training corpora).
REALPCB = {"repo": "esunalabs/realpcb", "commit": "2202761f10238668867df3c748a1426a998c0e15",
           "tasks": ["130d4c4d250f", "1e999fc2fce0", "1eb812898493", "52315fc619a8", "541775ed7a30", "5ff21a6cd158",
                     "6b4cc11f313f", "6d4083b87a2e", "6fd61f8cabc1", "7d4140e41896", "8fca292701a9", "9353f31df915",
                     "9642ec5734b3", "a59cd79cee45", "a90a32fffb10", "ae69ca0a6455", "b14d297f97c9", "b89918602c84",
                     "c5ed705deccd", "fc658aa29823"]}


# Agreement asked of each figure. Loops and distances: RealPCB's two decimals. Switch-node area: raster against
# exact polygons (5 %: a raster cell of 0.05 mm along a thin node's edge). Ground share: openpcbsi counts dead-end stubs, which RealPCB leaves out. Sensitive-node length:
# RealPCB takes half the outline of the merged tracks (their widths included), openpcbsi the centre lines.
TOL_LOOP = lambda a: 0.02
TOL_AREA = lambda a: max(0.3, 0.05 * a)
TOL_SHARE = lambda a: 0.06


def _realpcb_fetch(task):
    import urllib.request
    d = os.path.join(ROOT, "cache", "realpcb", REALPCB["commit"][:12], "pcb-" + task)
    os.makedirs(d, exist_ok=True)
    out = {}
    for rel in ("solution/design.kicad_pcb", "tests/task.json"):
        dst = os.path.join(d, os.path.basename(rel))
        if not os.path.exists(dst):
            url = f"https://raw.githubusercontent.com/{REALPCB['repo']}/{REALPCB['commit']}/tasks/pcb-{task}/{rel}"
            req = urllib.request.Request(url, headers={"User-Agent": "openpcbsi-tests"})
            with urllib.request.urlopen(req, timeout=600) as r, open(dst + ".part", "wb") as f:
                shutil.copyfileobj(r, f)
            os.replace(dst + ".part", dst)
        out[rel] = dst
    return out["solution/design.kicad_pcb"], json.load(open(out["tests/task.json"]))["human"]


@case(98, "Layout quality against RealPCB's grader: on RealPCB's 20 public boards, the measures taken in RealPCB's reading (pin types not used, a ground entry by its centre, unfitted parts counted) equal the figures the grader recorded for each production layout", slow=True)
def t98_realpcb_oracle():
    sys.path.insert(0, ROOT)
    from openpcbsi import layout_quality as LQ
    from openpcbsi import run as R
    LQ.RELIEF_ENTRIES, LQ.PINTYPE_FILTER, LQ.FITTED_ONLY = False, False, False
    from collections import Counter
    bad, tot = [], Counter()
    try:
        for task in REALPCB["tasks"]:
            try:
                board, H = _realpcb_fetch(task)
            except Exception as e:
                return blocked(f"RealPCB board pcb-{task} could not be fetched: {e}")
            b, cfg, ctx = R.load(board)
            res = {x["rule"]: x for x in LQ.run(ctx, log=lambda *a: None)}
            m = {k: res[k]["metrics"] for k in res}
            rows = [("decoupling", {f"{w['ic']} {w['net']}": w["loop_mm"] for w in H.get("decoupling_worst") or []},
                     {k: v["loop_mm"] for k, v in m["decap_loop"].items()}, TOL_LOOP),
                    ("regulator", {f"{w['regulator']} {w['net']}": w["loop_mm"] for w in H.get("regulator_caps") or []},
                     {k: v["loop_mm"] for k, v in m["regulator_loop"].items() if v["kind"] == "linear"}, TOL_LOOP),
                    ("converter", {f"{w['inductor']} {w['net']}": w["loop_mm"] for w in H.get("hot_loops") or []},
                     {k: v["loop_mm"] for k, v in m["regulator_loop"].items() if v["kind"] == "switching"}, TOL_LOOP),
                    ("switch node", {f"{w['inductor']} {w['net']}": w["area_mm2"] for w in H.get("switch_nodes") or []},
                     {k: v["area_mm2"] for k, v in m["switch_node"].items()}, TOL_AREA),
                    ("crystal", {f"{w['crystal']} {w['net']}": w["to_ic_mm"] for w in H.get("crystals") or []},
                     {k: v["to_ic_mm"] for k, v in m["crystal"].items()}, TOL_LOOP)]
            for name, theirs, ours, tol in rows:
                for k, a in theirs.items():
                    tot[name] += 1
                    o = ours.get(k)
                    if o is None or abs(o - a) > tol(a):
                        bad.append(f"pcb-{task} {name} {k}: grader {a}, openpcbsi {o}")
            bd = m["layout_board"]["board"]
            for name, a, o, tol in (("ground share", H.get("ground_reference_share"), res["ground_share"]["summary"].get("share"), TOL_SHARE),
                                    # RealPCB counts a via on no net as a signal via; openpcbsi lists those apart
                                    ("signal vias", H.get("signal_vias"), bd["signal_vias"] + bd["vias_no_net"], lambda a: 0),
                                    ("sensitive length", H.get("sensitive_length_mm"), res["sensitive_node"]["summary"].get("length_mm"),
                                     lambda a: max(1.0, 0.08 * a)),
                                    ("sensitive coupling", H.get("sensitive_coupled_mm2"), res["sensitive_node"]["summary"].get("coupled_mm2"),
                                     lambda a: max(0.1, 0.1 * a)),
                                    ("parts per side", H.get("top_side_parts"), bd["top_parts"], lambda a: 0)):
                if a is None:
                    continue
                tot[name] += 1
                if o is None or abs(o - a) > tol(a):
                    bad.append(f"pcb-{task} {name}: grader {a}, openpcbsi {o}")
    finally:
        LQ.RELIEF_ENTRIES, LQ.PINTYPE_FILTER, LQ.FITTED_ONLY = True, True, True
    need(not bad, f"{len(bad)} of {sum(tot.values())} figures differ: " + "; ".join(bad[:12]))
    return ok(f"20 boards: {', '.join(f'{n} {k}' for k, n in tot.items())} figures equal the grader's")


@case(99, "Stackup: a dielectric thickness that KiCad has locked (\"(thickness 0.2104 locked)\") is read as its number")
def t99_locked_thickness():
    d = out_dir("t99")
    b = boards.pair_over_plane(d, "locked")
    txt = open(b).read()
    n = len(re.findall(r"\(thickness 1\.13\)", txt))
    need(n == 1, f"the fixture's 1.13 mm core is written {n} times")
    open(b, "w").write(txt.replace("(thickness 1.13)", "(thickness 1.13 locked)"))
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    core = [x for x in snapshot.parse_stackup(open(b).read()) if x.get("type") == "core"]
    need(len(core) == 1 and core[0]["thickness"] == 1.13, f"core read as {core}")
    r = check(b, "drc", "--rules", "stubs")
    need(r["rc"] == 0 and r["rep"], f"the board was not read: {r['err'][-300:]}")
    return ok("a locked 1.13 mm core read as 1.13 mm; the board is checked")


@case(100, "Board outline: a cut-out over the board's centre is a hole in the board (not the board taken for a hole); a board with no outline and no tracks is still read")
def t100_centre_cutout():
    d = out_dir("t100")
    b = boards.cutout_board(d)
    sys.path.insert(0, ROOT)
    from openpcbsi import geom
    from openpcbsi import run as R
    brd = R.load(b)[0]
    rings = brd.outline_rings()
    area = abs(geom.ring_area(rings[0])) - sum(abs(geom.ring_area(r)) for r in rings[1:]) if rings else 0.0
    need(len(brd.snap["outline"]) == 1 and len(rings) == 2 and abs(area - 976.0) < 0.01,
         f"outline: {len(brd.snap['outline'])} polygons, {len(rings)} rings, {area:.1f} mm2 (976 expected)")
    # the same board with its outline drawing removed: read, its extent taken from the parts
    txt = open(b).read()
    kept, i = [], 0
    for m in re.finditer(r"\n\t\(gr_(line|rect|arc|circle|poly)\b", txt):
        if m.start() < i:
            continue
        depth, j = 0, m.start() + 2
        while True:
            depth += {"(": 1, ")": -1}.get(txt[j], 0)
            j += 1
            if depth == 0:
                break
        if '(layer "Edge.Cuts")' in txt[m.start():j]:
            kept.append(txt[i:m.start()])
            i = j
    nb = os.path.join(d, "no_outline", "no_outline.kicad_pcb")
    os.makedirs(os.path.dirname(nb), exist_ok=True)
    open(nb, "w").write("".join(kept) + txt[i:])
    try:
        brd2 = R.load(nb)[0]
    except Exception as e:
        return need(False, f"a board with no outline and no tracks was not read: {type(e).__name__}: {e}")
    need(not brd2.snap["outline"] and brd2.bbox[0] < 6.0 < brd2.bbox[2], f"no-outline board: extent {brd2.bbox}")
    return ok(f"one polygon with its hole, {area:.0f} mm2; without an outline the extent comes from the parts")


@case(101, "Pad sizes: a rectangle, rounded rectangle, oval or circle pad's inscribed disc is min(w, h) exactly, in both readers; a custom (L-shaped) pad's is measured on the raster; 1,200 through-hole pads are read in under a minute")
def t101_pad_inscribed():
    d = out_dir("t101")
    b = boards.pad_shapes_board(d)
    sys.path.insert(0, ROOT)
    from openpcbsi import snapshot
    from openpcbsi.parse import monkey
    t = time.time()
    snap = monkey.extract(b)
    dt = time.time() - t
    gold = snapshot.extract(b)                          # the pcbnew reader
    lines = []
    for s, who in ((snap, "kicad-monkey"), (gold, "pcbnew")):
        u1 = {q["num"]: q for q in s["pads"] if q["ref"] == "U1"}
        for num, want in (("1", 0.8), ("2", 0.9), ("3", 1.0), ("4", 1.7)):
            got = u1[num]["dims"]["inscribed_d"]
            need(abs(got - want) < 1e-4, f"{who}: U1 pad {num} ({u1[num]['shape']}) inscribed {got} mm, {want} expected")
        L = u1["5"]["dims"]
        # an L of 0.6 mm arms: the largest disc sits in the inner corner, 2 sqrt2 t / (1 + sqrt2) = 0.703 mm across
        want = 2 * math.sqrt(2) * 0.6 / (1 + math.sqrt(2))
        need(abs(L["inscribed_d"] - want) < 0.01 and L["w"] > 1.9, f"{who}: the L-shaped pad: {L} ({want:.3f} mm expected)")
        lines.append(f"{who} L pad {L['inscribed_d']} mm")
    n = sum(1 for q in snap["pads"] if q["ref"].startswith("J"))
    need(n == 1200 and dt < 60, f"{n} header pads read in {dt:.0f} s")
    return ok(f"simple shapes exact in both readers; {', '.join(lines)}; {len(snap['pads'])} pads read in {dt:.1f} s")


# thetaJA and thetaJCbottom of 15 ADI uModule regulators, from their datasheets (revision; where the copy used was
# found: analog.com did not answer, so distributor copies were used). Every one derives thetaJA on ADI's 95 x 76 mm
# four-layer test board in still air (adi_test_board). (part, package w, h mm, thetaJA low, high, thetaJCbottom,
# revision, source). LTM4642 gives thetaJP (junction to pins) in place of thetaJCbottom; LTM4638 and LTM4657 state
# their values come from simulation.
ADI_UMODULES = [
    ("LTM4622", 6.25, 6.25, 22, 22, 11.0, "4622fd", "farnell.com/datasheets/2289390.pdf"),
    ("LTM4623", 6.25, 6.25, 22, 22, 11.0, "4623fb", "farnell.com/datasheets/1993889.pdf"),
    ("LTM4625", 6.25, 6.25, 22, 22, 11.0, "4625fb", "farnell.com/datasheets/2358021.pdf"),
    ("LTM4632", 6.25, 6.25, 20, 20, 11.0, "4632fa", "farnell.com/datasheets/2053841.pdf"),
    ("LTM4638", 6.25, 6.25, 16, 16, 4.2, "Rev. C", "farnell.com/datasheets/3927557.pdf"),
    ("LTM4657", 6.25, 6.25, 17, 17, 4.0, "Rev 0", "docs.rs-online.com/e2f9/A700000007247236.pdf"),
    ("LTM4705", 6.25, 7.5, 17, 17, 4.0, "Rev. A", "analog.com data sheet ltm4705"),
    ("LTM4642", 9.0, 11.25, 15, 15, 4.0, "4642fb", "analog.com data sheet ltm4642"),
    ("LTM4643", 9.0, 15.0, 10, 10, 2.75, "4643f", "farnell.com/datasheets/2163227.pdf"),
    ("LTM4644", 9.0, 15.0, 10, 10, 2.75, "4644fd", "farnell.com/datasheets/2187776.pdf"),
    ("LTM4613", 15.0, 15.0, 11, 14, 2.3, "4613f", "nonprod.docs.rs-online.com/05ae/0900766b81382eb7.pdf"),
    ("LTM4620", 15.0, 15.0, 7, 7, 1.5, "4620fb", "docs.rs-online.com/3c74/0900766b81382ebc.pdf"),
    ("LTM4628", 15.0, 15.0, 9.5, 11, 2.75, "4628fb", "farnell.com/datasheets/1444235.pdf"),
    ("LTM4637", 15.0, 15.0, 9.5, 9.5, 4.0, "4637fc", "docs.rs-online.com/9c78/0900766b8147778d.pdf"),
    ("LTM4650", 16.0, 16.0, 7, 7, 1.5, "4650fb", "farnell.com/datasheets/2193504.pdf"),
]


@case(102, "Thermal model against measured thetaJA: 15 ADI uModules on ADI's 95 x 76 mm test board in still air (ambient 80 C, as ADI's derating); model thetaJA = board rise under the package / P + thetaJCbottom; mean error within 10 %, each part within 25 %")
def t102_thermal_calibration():
    d = out_dir("t102")
    sys.path.insert(0, ROOT)
    from openpcbsi import run as R
    from openpcbsi import thermal
    rows, ctxs = [], {}
    for part, w, h, ja_lo, ja_hi, jcb, rev, src in ADI_UMODULES:
        if (w, h) not in ctxs:
            ctxs[(w, h)] = R.load(boards.adi_test_board(d, w, h))
        b, cfg, ctx = ctxs[(w, h)]
        P = 40.0 / ((ja_lo + ja_hi) / 2)                       # about 40 K junction rise, as in ADI's derating
        cfg.data["thermal"].update(ambient_c=80.0, h_top=0.0, h_bot=0.0, parts={"U1": {"power_w": P}})
        res = thermal.run(ctx, R.CACHE, d, log=lambda *a: None)
        t = next(r for r in res["parts"] if r["ref"] == "U1")["T_board_mean_c"]
        ja = (t - 80.0) / P + jcb
        err = 0.0 if ja_lo <= ja <= ja_hi else 100 * (ja - (ja_lo if ja < ja_lo else ja_hi)) / (ja_lo if ja < ja_lo else ja_hi)
        rows.append((part, ja, err, res["films"]))
    errs = [e for _, _, e, _ in rows]
    mean, sd = float(np.mean(errs)), float(np.std(errs))
    worst = max(rows, key=lambda r: abs(r[2]))
    table = "; ".join(f"{p} {ja:.1f} ({e:+.0f} %)" for p, ja, e, _ in rows)
    need(abs(mean) <= 10.0 and abs(worst[2]) <= 25.0,
         f"mean {mean:+.1f} %, worst {worst[0]} {worst[2]:+.1f} %: {table}")
    return ok(f"15 parts: mean {mean:+.1f} %, sd {sd:.1f} %, worst {worst[0]} {worst[2]:+.1f} % "
              f"(films {rows[0][3]['h_top']}/{rows[0][3]['h_bot']} W/m2K at the first part); {table}")


@case(103, "Rail voltages from the board: a feedback divider (Vref from the part table) and a fixed-output part name give a rail's voltage; a name that disagrees with its divider is flagged; a schematic analysis (kicad-happy) gives a voltage the board does not, and assumed currents and LDO dissipation marked as its")
def t103_rail_voltages():
    d = out_dir("t103")
    import tomllib
    b = boards.regulators_board(d)
    sch = os.path.join(d, "schematic.json")
    json.dump({"rail_voltages": {"VDD_AUX": 1.8, "VOUT_A": 3.3, "GND": None},
               "power_budget": {"rails": {
                   "VOUT_A": {"ic_count": 1, "ics": [], "estimated_load_mA": 250},
                   "VCC_IO": {"ic_count": 1, "ics": [], "estimated_load_mA": 100,
                              "regulator": {"ref": "U2", "value": "AMS1117-3.3", "topology": "LDO", "output_voltage": 3.3},
                              "ldo_dissipation": {"input_voltage": 12.0, "dropout": 8.7, "power_mW": 870.0}}}}},
              open(sch, "w"))
    rc, so, se, dt = run(["init", b, "--schematic-analysis", sch])
    cp = b[:-len(".kicad_pcb")] + ".openpcbsi.toml"
    need(rc == 0 and os.path.exists(cp), f"init: rc {rc}, {se[-300:]}")
    text = open(cp).read()
    rails = {r["net"]: (k, r) for k, r in tomllib.loads(text).get("rails", {}).items()}
    block = lambda net: text.split(f"[rails.{rails[net][0]}]")[1].split("\n[")[0]
    want = 0.8 * (1 + 31.6 / 10.0)
    need("VOUT_A" in rails and abs(rails["VOUT_A"][1]["v"] - want) < 1e-3 and "feedback divider of U1" in block("VOUT_A"),
         f"VOUT_A: {rails.get('VOUT_A')}")
    need(rails["VOUT_A"][1].get("current_a") == 0.25 and "kicad-happy's schematic estimate" in block("VOUT_A")
         and rails["VOUT_A"][1].get("current_assumed") is True, f"VOUT_A current: {rails['VOUT_A'][1]}")
    need("VCC_IO" in rails and rails["VCC_IO"][1]["v"] == 3.3 and "a fixed 3.3 V part" in block("VCC_IO"), f"VCC_IO: {rails.get('VCC_IO')}")
    need("+5V" in rails and rails["+5V"][1]["v"] == 5.0 and "# CHECK: the net name says 5 V" in block("+5V"),
         f"+5V: {rails.get('+5V')}\n{block('+5V') if '+5V' in rails else ''}")
    need("VDD_AUX" in rails and rails["VDD_AUX"][1]["v"] == 1.8 and "kicad-happy rail_voltages" in block("VDD_AUX"),
         f"VDD_AUX: {rails.get('VDD_AUX')}")
    need("# U2 = { power_w = 0.87 }" in text, "no assumed thermal draft for the LDO U2")
    # without the schematic analysis the board alone still gives the divider and the fixed part, not VDD_AUX
    rc, so, se, dt = run(["init", b, "--force"])
    rails2 = {r["net"] for r in tomllib.loads(open(cp).read()).get("rails", {}).values()}
    need({"VOUT_A", "VCC_IO"} <= rails2 and "VDD_AUX" not in rails2, f"board alone: {sorted(rails2)}")
    return ok(f"VOUT_A {rails['VOUT_A'][1]['v']:.3f} V from U1's divider, VCC_IO 3.3 V from AMS1117-3.3, +5V flagged against "
              f"its divider, VDD_AUX 1.8 V from the schematic analysis; current 0.25 A and U2 0.87 W as assumptions")


@case(104, "EMC cross-check: a plane pair's resonances in the EMC ranking carry the nearest rectangular-cavity mode (closed form, after kicad-happy's formulas): TM10, TM01, TM11 and TM20 match within 10 %; a resonance far below the first mode matches none")
def t104_emc_cavity():
    d = out_dir("t104")
    sys.path.insert(0, ROOT)
    from openpcbsi import emc_formulas as ef
    b = boards.plane_pair_board(d)
    cfg = toml(os.path.join(d, "p.toml"), """
[rails.V33]
net = "+3V3"
v = 3.3
tol_pct = 5.0
current_a = 1.0
source = "U1"
loads = ["U2"]
ripple_pct = 3.0
step_a = 0.5
[pdn]
fmax_hz = 2.5e9
points = 400
[engines]
dc = "openpcbsi"
pdn = "openpcbsi"
""")
    r = evaluate(b, "-c", cfg, "--checks", "pdn,emc", "--no-drc")
    need(r["rep"], f"no report: {r['err'][-300:]}")
    rows = [x for x in r["rep"]["checks"]["emc"]["rows"] if "plane resonance" in x["source"]]
    need(rows, f"no plane resonance in the EMC ranking: {r['rep']['checks']['emc']['rows'][:3]}")
    need(all("cavity_mode" in x for x in rows), f"a resonance without its cavity mode: {rows[:2]}")
    table = [(x["f_mhz"], x["cavity_mode"], x["cavity_ratio"]) for x in rows]
    matched = {x["cavity_mode"]: x for x in rows if x["cavity_match"]}
    need({"TM10", "TM01", "TM11", "TM20"} <= set(matched), f"cavity modes matched: {sorted(matched)}: {table}")
    sz = matched["TM10"]["cavity_size_mm"]
    for mode, (m, n) in (("TM10", (1, 0)), ("TM01", (0, 1)), ("TM11", (1, 1)), ("TM20", (2, 0))):
        f = ef.cavity_resonance_hz(sz[0] / 1e3, sz[1] / 1e3, matched[mode]["cavity_er"], m, n)
        need(abs(matched[mode]["f_mhz"] * 1e6 / f - 1) <= 0.10, f"{mode}: {matched[mode]['f_mhz']} MHz against {f / 1e6:.0f}: {table}")
    low = [x for x in rows if x["f_mhz"] < 500]
    need(not low or not any(x["cavity_match"] for x in low), f"a resonance far below the first cavity mode was matched to one: {low}")
    return ok("; ".join(f"{x['f_mhz']} MHz = {x['cavity_mode']} (x{x['cavity_ratio']})" for x in sorted(matched.values(), key=lambda x: x["f_mhz"]))
              + (f"; {low[0]['f_mhz']} MHz (vias against the plane capacitance) matched to no mode" if low else ""))


@case(105, "Copper density and thieving (MF26, ranking): local copper share, the largest empty circle, a controlled net in sparse copper, the local balance of each pair, copper without a net beside a 50-ohm line with a 2D bound on its impedance change, and the open areas for thieving clear of copper, holes, rule areas, the edge and the line; listed, not judged, unless [dfm.judge] gives sourced limits")
def t105_thieving():
    d = out_dir("t105")
    sys.path.insert(0, ROOT)
    b = boards.thieving_board(d)
    r = dfm(b, "--checks", "copper")
    need(r["ev"], f"no dfm.json: {r['err'][-400:]}")
    rk = _rule(r["ev"], "copper_density")
    need(_chk(r["ev"], "copper_density")["status"] == "ranked" and not [f for f in rk["findings"] if f["severity"] != "info"],
         f"MF26 judged without limits: {_chk(r['ev'], 'copper_density')}")
    rows = {e["layer"]: e for e in rk["rows"]}
    # the largest empty circles: B.Cu has no copper (half the 40 mm height); on F.Cu the clear band above RF0 is 19.9 mm
    need(abs(rows["B.Cu"]["empty_radius_mm"] - 20.0) <= 0.1, f"B.Cu empty circle r {rows['B.Cu']['empty_radius_mm']} (20 mm)")
    need(abs(rows["F.Cu"]["empty_radius_mm"] - 9.95) <= 0.1, f"F.Cu empty circle r {rows['F.Cu']['empty_radius_mm']} (9.95 mm)")
    need(rows["B.Cu"]["local_max_pct"] == 0 and rows["F.Cu"]["local_max_pct"] == 100, f"local shares {rows['F.Cu']}, {rows['B.Cu']}")
    pairs = {e["layer"]: e for e in rk["pairs"]}
    need(pairs["F.Cu"]["max_difference_pct"] == 100 and pairs["In1.Cu"]["max_difference_pct"] == 0, f"pairs {rk['pairs']}")
    need(rows["B.Cu"]["local_min_after_pct"] > 30 and rows["F.Cu"]["local_min_after_pct"] > rows["F.Cu"]["local_min_pct"],
         f"thieving does not raise the lowest share: {rows['B.Cu']}, {rows['F.Cu']}")
    iso = rk["isolated"]
    need(iso and iso[0]["net"] == "RF0" and "50" in iso[0]["reason"] and iso[0]["local_pct"] < 5, f"RF0 not first in sparse copper: {iso[:2]}")
    fl = rk["floating"]
    need(len(fl) == 1 and fl[0]["net"] == "RF0" and abs(fl[0]["gap_mm"] - 0.4) <= 0.03 and abs(fl[0]["island_mm"] - 1.0) <= 0.05,
         f"the island beside RF0: {fl}")
    f0 = fl[0]
    need(f0.get("dz_floating_pct") is not None and f0["dz_grounded_pct"] < f0["dz_floating_pct"] < 0,
         f"a floating strip must lower Z0 less than a grounded one: {f0}")
    need("F.Cu" in rk["fab_note"] and "B.Cu" in rk["fab_note"] and "In1.Cu" not in rk["fab_note"], f"note: {rk['fab_note']}")
    html = open(os.path.join(r["dir"], "dfm.html")).read()
    need("MF26" in html and all(os.path.exists(os.path.join(r["dir"], im)) for im in rk["images"].values()), "no MF26 section or images")
    # the open areas, cell by cell, against the construction
    from openpcbsi import run as runmod, thieving, fab as fab_mod
    bb, cfg, ctx = runmod.load(b)
    bb.label_nonet_pads()
    ctx.__init__(bb, cfg)
    m = thieving.rank(ctx, fab_mod.resolve(fab_mod.load("jlcpcb"), bb, cfg), keep_maps=True)["_maps"]
    G, cand = m["grid"], m["candidates"][0]
    ii, jj = np.nonzero(cand)
    x, y = G.xy(ii, jj)
    tol = G.cs / 2 + 1e-9
    to_rf = np.hypot(np.clip(x, 30, 55) - x, 20 - y) - 0.1
    bad = {"rule area": int(np.sum((x > 22 + tol) & (x < 28 - tol) & (y > 2 + tol) & (y < 8 - tol))),
           "RF0 (1 mm)": int(np.sum(to_rf < 1.0 - tol)),
           "hole wall (0.5 mm)": int(np.sum(np.hypot(x - 25, y - 32) - 1.5 < 0.5 - tol)),
           "edge (1 mm)": int(np.sum((x < 1 - tol) | (x > 59 + tol) | (y < 1 - tol) | (y > 39 + tol))),
           "pour (0.5 mm)": int(np.sum(x < 20.5 - tol))}
    need(not any(bad.values()), f"open cells too close: {bad}")
    # with sourced limits the same figures warn
    cfgp = toml(os.path.join(d, "judge.toml"), '[board]\nreference_nets = ["GND"]\n[classes.rf]\npatterns = ["RF0"]\nz_se = 50.0\n'
                '[dfm.judge]\nsource = { kind = "assembler", document = "test data", date = "2026-12-10" }\n'
                'local_copper_min_pct = 15.0\npair_difference_max_pct = 40.0\nthieving_dz_pct = 0.1\n')
    r2 = dfm(b, "--checks", "copper", "-c", cfgp, out=os.path.join(d, "dfm_judged"))
    kinds = {f["kind"] for f in _rule(r2["ev"], "copper_density")["findings"] if f["severity"] == "warning"}
    need(kinds == {"local_density", "pair_balance", "floating_near_line"}, f"judged kinds {kinds}")
    return ok(f"B.Cu empty r {rows['B.Cu']['empty_radius_mm']} mm, F.Cu {rows['F.Cu']['empty_radius_mm']} mm; RF0 at {iso[0]['local_pct']} % local copper; "
            f"island {f0['gap_mm']} mm from RF0: Z0 {f0['z_alone']} ohm, {f0['dz_floating_pct']:+g} % floating, {f0['dz_grounded_pct']:+g} % grounded; "
            f"open for thieving {rows['F.Cu']['candidate_pct']} % (F.Cu), {rows['B.Cu']['candidate_pct']} % (B.Cu), none too close; judged: {sorted(kinds)}")


@case(106, "Transmission-line coupons (after FieldForge's generator): the same coupon is the same file; both readers read both coupons alike; the 50-ohm microstrip measures within 3 % of Hammerstad-Jensen and passes its target; the coupled pair's odd mode lies below the single line and its even mode above, and the impedance check measures its 0.6 mm gap as a pair (pairs up to 3 dielectric heights apart); with kicad-cli the gerber2ems input set is written")
def t106_coupons():
    d = out_dir("t106")
    sys.path.insert(0, ROOT)
    import hashlib
    import json as _json
    from openpcbsi import coupons, run as runmod, snapshot, xsec
    cli = shutil.which("kicad-cli")
    se, diff = coupons.write_all(d, fab=bool(cli))
    h1 = [hashlib.sha256(open(p, "rb").read()).hexdigest() for p in (se, diff)]
    coupons.write_all(os.path.join(d, "again"))
    h2 = [hashlib.sha256(open(os.path.join(d, "again", os.path.basename(os.path.dirname(p)), os.path.basename(p)), "rb").read()).hexdigest()
          for p in (se, diff)]
    need(h1 == h2, "a coupon written twice differs")
    for p, n_tr in ((se, 1), (diff, 2)):
        b, cfg, ctx = runmod.load(p)
        x = snapshot.cross_check(b.snap, runmod.CACHE)
        need(not x.get("error") and x.get("n_problems") == 0, f"{os.path.basename(p)}: the readers differ: {x.get('error') or x.get('problems')}")
        need(len(b.tracks["w"]) == n_tr and [(d_["t"], d_["er"]) for d_ in b.stack.dielectrics] == [(1.51, 4.5)]
             and [b.layers[r] for r in ctx.ref_layers(0)] == ["B.Cu"], f"{os.path.basename(p)}: read {len(b.tracks['w'])} tracks, "
             f"stack {b.stack.dielectrics}")
    ref = _json.load(open(se.replace(".kicad_pcb", ".coupon.json")))["hammerstad_jensen_t0"]["z0_ohm"]
    r = evaluate(se, "--checks", "impedance")
    row = next(x for x in r["rep"]["checks"]["impedance"]["rows"] if "SE" in x["nets"])
    need(abs(row["Z0"] - ref) / ref <= 0.03 and row["within_target"], f"SE coupon Z0 {row['Z0']} ohm, Hammerstad-Jensen {ref} ohm")
    b, cfg, ctx = runmod.load(diff)
    xc = cfg["xsec"]
    single = xsec.solve_lines(xsec.build_section(b.stack, "F.Cu", ["B.Cu"], [coupons.DIFF_W], [], xc, xc["mask_er"]), xc["res_um"], (1e9,))["freqs"][0]
    pair = xsec.solve_lines(xsec.build_section(b.stack, "F.Cu", ["B.Cu"], [coupons.DIFF_W] * 2, [coupons.DIFF_GAP], xc, xc["mask_er"]),
                            xc["res_um"], (1e9,))["freqs"][0]
    need(pair["Zodd"] < single["Z0"] < pair["Zeven"], f"coupled pair: Zodd {pair['Zodd']:.1f}, single {single['Z0']:.1f}, Zeven {pair['Zeven']:.1f}")
    # the impedance check measures the pair as a pair: its 0.6 mm gap is under 3 dielectric heights (4.5 mm)
    r2 = evaluate(diff, "--checks", "impedance")
    prow = [x for x in r2["rep"]["checks"]["impedance"]["rows"] if x["kind"] == "pair"]
    need(len(prow) == 1 and sorted(prow[0]["nets"]) == ["DP_N", "DP_P"] and abs(prow[0]["gap"] - coupons.DIFF_GAP) < 0.005
         and abs(prow[0]["Zdiff_by_f"]["1GHz"] - pair["Zdiff"]) <= 0.005 * pair["Zdiff"], f"impedance check on the pair: {prow}")
    fab_note = "kicad-cli not found: no gerber2ems inputs"
    if cli:
        for p, nports in ((se, 2), (diff, 4)):
            fab = os.path.join(os.path.dirname(p), "fab")
            stem = os.path.basename(p)[:-len(".kicad_pcb")]
            want = [f"{stem}-{l}.gbr" for l in ("F_Cu", "B_Cu", "F_Mask", "B_Mask", "Edge_Cuts")] + ["stackup.json", f"{stem}-top-pos.csv"]
            need(all(os.path.exists(os.path.join(fab, f)) for f in want), f"{stem}: missing {[f for f in want if not os.path.exists(os.path.join(fab, f))]}")
            sim = _json.load(open(os.path.join(os.path.dirname(p), "simulation.json")))
            need(len(sim["ports"]) == nports, f"{stem}: {len(sim['ports'])} ports")
        fab_note = "gerber2ems inputs written"
    return ok(f"SE coupon {row['Z0']} ohm (Hammerstad-Jensen, t=0: {ref}); impedance check pair row Zdiff {prow[0]['Zdiff_by_f']['1GHz']} ohm at 1 GHz; pair Zdiff {pair['Zdiff']:.1f} ohm (Zodd {pair['Zodd']:.1f} < "
              f"{single['Z0']:.1f} < Zeven {pair['Zeven']:.1f}); readers agree; {fab_note}")


@case(107, "Second reader and quoted text: a footprint description holding \"(pad ...)\" or \"(net ...)\", or a string ending in a backslash, is text, not a block; each pad keeps its own net in both readers (a back-side header turned 90 degrees, as on the board that showed it), and a cross-check made by an older second reader is not reused")
def t107_quoted_text():
    d = out_dir("t107")
    sys.path.insert(0, ROOT)
    from openpcbsi.parse import kicadfiles as K
    from openpcbsi import run as runmod, snapshot as S
    b = boards.quoted_text_board(d)
    text = open(b).read()
    need("(pad centres" in text and '\\\\"' in text, "the fixture lacks its quoted text")
    rn = K.raw_nets(text)
    need(rn["pads"] == [["SIG_A", "SIG_B", "GND"], ["SIG_A", "GND"]], f"pad nets from the file text: {rn['pads']}")
    o = K.extract(b)
    got = sorted((p["ref"], p["num"], p["net"]) for p in o["pads"])
    need(got == [("J1", "1", "SIG_A"), ("J1", "2", "SIG_B"), ("J1", "3", "GND"), ("J2", "1", "SIG_A"), ("J2", "2", "GND")],
         f"second reader's pads: {got}")
    bb, cfg, ctx = runmod.load(b)
    x = S.cross_check(bb.snap, runmod.CACHE)
    need(not x.get("error") and x["n_problems"] == 0 and x["compared"].get("pads") == 5, f"cross-check: {x}")
    need(f"_x{S.CROSSCHECK_VERSION}_" in "".join(os.listdir(runmod.CACHE)), "the cross-check cache is not keyed by the second reader's version")
    return ok(f"pad nets {rn['pads']}; cross-check: {x['compared']}, no differences")


@case(80,"Built boards: the review finds nothing on a fabricated board that a working board cannot have (holes cutting into each other, another net inside a pad opening, a chip that cannot reach its pads, a reading that differs from KiCad's plot or netlist)", slow=True)
def t80_built_boards():
    sys.path.insert(0, os.path.join(ROOT, "tests", "harness"))
    import corpus
    built = [e["name"] for e in corpus.manifest() if e.get("built") and corpus.recorded(e["name"])]
    if not built:
        return blocked("no built board recorded in the corpus (python3 tests/harness/corpus.py build)")
    lines, bad = [], []
    base = out_dir("t80")
    impossible = {"hole_overlap": "holes that cut into each other", "exposed": "another net's copper inside a pad opening",
                  "diff:ipc356": "the netlist differs from the board"}
    for name in built:
        r = corpus.recorded(name)
        out = os.path.join(base, name)
        res = dfm(r["board"], "--checks", "copper,drill,mask,silk,parts,output", out=out, timeout=7200)
        ev = res["ev"]
        if not ev:
            bad.append(f"{name}: no dfm.json ({res['err'][-200:]})")
            continue
        for f in ev["findings"]:
            k = f.get("kind") or ""
            if f["severity"] == "fail" and (k in impossible or k.startswith("gap:")):
                bad.append(f"{name}: {impossible.get(k, 'a chip that cannot reach its pads')}: {f['reason'][:120]}")
        om = _chk(ev, "output_match")
        if om["status"] == "could not check":
            bad.append(f"{name}: KiCad's plot differs from the reading: {om['note'][:120]}")
        if (ev.get("reader") or {}).get("cross_check", {}).get("n_problems"):
            bad.append(f"{name}: the two readings differ")
        per = {c["check"]: (c["fail"], c["warn"]) for c in ev["checks"] if c["tier"] == "rule" and (c["fail"] or c["warn"])}
        lines.append(f"{name}: {ev['status']} " + ", ".join(f"{k} {a}f/{w}w" for k, (a, w) in per.items()))
    need(not bad, "; ".join(bad[:8]))
    return ok("; ".join(lines))


# ---- the 3D-region and pad-void tests (tests/acceptance_em.py), registered here ------------------
def _em_case(item, name, slow=False):
    def fn():
        import acceptance_em
        f = getattr(acceptance_em, name)
        try:
            note = f()
        except AssertionError as e:
            raise Fail(str(e))
        if isinstance(note, dict):
            return note
        if isinstance(note, str) and note.lower().startswith("blocked"):
            return blocked(note)
        return ok(note)
    fn.__name__ = name
    sys.path.insert(0, HERE)
    import acceptance_em as _m
    case(item, (getattr(_m, name).__doc__ or name).strip().splitlines()[0], slow=slow)(fn)


for _item, _name, _slow in ((58, "t_em_names", False), (59, "t_em_preflight_crossings", False), (60, "t_em_fit", False),
                            (61, "t_em_grid_reuse", False), (62, "t_em_pad_void", False), (63, "t_no_user_paths", False),
                            (64, "t_em_grid_reuse_openems", True), (65, "t_em_mesh_cost", False), (66, "t_em_lanes", False),
                            (68, "t_em_variants_and_stops", False), (69, "t_em_grid_agreement", False),
                            (70, "t_em_good_structures", True)):
    _em_case(_item, _name, _slow)


# =================================================================================================
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--items")
    ap.add_argument("--slow", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args()
    sel = [c for c in CASES if (a.slow or not c["slow"])]
    if a.items:
        want = {int(x) for x in a.items.split(",")}
        sel = [c for c in CASES if c["item"] in want]
    if a.list:
        for c in CASES:
            print(f"#{c['item']:2d} {'(slow) ' if c['slow'] else ''}{c['title']}")
        return 0
    os.makedirs(OUT, exist_ok=True)
    resf = os.path.join(OUT, "acceptance.json")
    results = _load(resf) or {}
    for c in sel:
        t = time.time()
        try:
            r = c["fn"]()
        except Fail as e:
            r = {"status": "fail", "note": str(e)}
        except Exception as e:
            r = {"status": "error", "note": f"{type(e).__name__}: {e}", "trace": traceback.format_exc()[-1500:]}
        r.update(item=c["item"], title=c["title"], seconds=round(time.time() - t, 1), date=time.strftime("%Y-%m-%d %H:%M"))
        print(f"#{c['item']:2d} {r['status'].upper():8s} {r['seconds']:7.1f}s  {c['title']}\n            {r['note'][:300]}", flush=True)
        results = _record(resf, str(c["item"]), r)
    write_md(results)
    return 1 if any(results[str(c["item"])]["status"] in ("fail", "error") for c in sel) else 0


def _record(resf, key, r):
    """Merge one item's result into the results file under a lock: two runs (fast and slow items) may
    write at the same time, and each must keep the other's items."""
    import fcntl
    with open(resf + ".lock", "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        results = _load(resf) or {}
        results[key] = r
        # a test that no longer exists leaves no result behind (docs/acceptance.md lists what is in the file)
        live = {str(c["item"]) for c in CASES}
        results = {k: v for k, v in results.items() if k in live}
        tmp = f"{resf}.{os.getpid()}.tmp"
        json.dump(results, open(tmp, "w"), indent=1)
        os.replace(tmp, resf)
    return results


def write_md(results):
    L = ["# Acceptance status", "", "Generated by `python3 tests/acceptance.py`. Each item's test builds boards with a known",
         "answer and compares openpcbsi's result with an oracle (planted defect, closed form, independent solver or",
         "physics invariant). `blocked` means the test needs an input this machine does not have.", "",
         "| # | Test | Status | Note |", "|---|------|--------|------|"]
    path = os.path.join(ROOT, "docs", "acceptance.md")
    kept = {}                 # a test with no result on this machine keeps the row it has (the slow tests, run elsewhere)
    if os.path.exists(path):
        for line in open(path):
            m = re.match(r"\| (\d+) \|", line)
            if m:
                kept[int(m.group(1))] = line.rstrip("\n")
    for c in CASES:
        r = results.get(str(c["item"]))
        if r is None and c["item"] in kept:
            L.append(kept[c["item"]])
            continue
        st, note = (r["status"], r["note"].replace("|", "/")[:160]) if r else ("not run", "")
        L.append(f"| {c['item']} | {c['title']} | {st} | {note} |")
    open(path, "w").write("\n".join(L) + "\n")


if __name__ == "__main__":
    sys.exit(main())
