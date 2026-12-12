# SPDX-License-Identifier: Apache-2.0
"""Transmission-line test coupons as native KiCad boards.

Adapted from FieldForge's coupon generator (github.com/0xSufi/fieldforge, commit 9336ec57fc07,
validation/make_coupon.py, Apache License 2.0; the licence text is in openpcbsi/licenses/Apache-2.0.txt).
FieldForge uses these coupons to simulate one artifact in two EM tools (its own and Antmicro's gerber2ems).
Changes from the original, as the licence asks:
  - the boards go to a folder given by the caller, not FieldForge's validation/boards;
  - UUIDs are derived from the coupon's name, so the same coupon is the same file every time (openpcbsi
    keys its caches on the board's SHA-256);
  - each coupon gets a board config beside it (<name>.openpcbsi.toml: GND the reference, the line's
    class, a 20 um step for the 2D solver) and <name>.coupon.json (geometry, ports, and the closed-form impedance of the single line);
  - the gerber2ems input set (Gerbers, drill, stackup.json, positions, simulation.json) is written only
    with `fab=True`, through kicad-cli;
  - a command line: python3 -m openpcbsi.coupons OUT_DIR [--fab].

The coupons, both 40 x 14 mm, 2 layers, 1.51 mm FR4 (er 4.5, tan d 0.02), a filled GND zone on B.Cu:

  coupon_se:   single 50-ohm microstrip, 2.8 mm wide, 30 mm long, 2 ports
  coupon_diff: edge-coupled microstrip pair, 1.0 mm lines 0.6 mm apart, 4 ports and one differential pair
"""
from __future__ import annotations

import argparse
import csv
import json
import shutil
import subprocess
import uuid
from pathlib import Path

# ---- shared coupon parameters (mm) ----------------------------------------
ORIGIN_X, ORIGIN_Y = 100.0, 100.0
BOARD_W, BOARD_H = 40.0, 14.0
TRACE_LEN = 30.0
X0 = ORIGIN_X + (BOARD_W - TRACE_LEN) / 2          # trace start x = 105
X1 = X0 + TRACE_LEN                                 # trace end x = 135
YC = ORIGIN_Y + BOARD_H / 2                         # 107

SE_W = 2.8            # ~50 ohm on 1.51 mm er=4.5
DIFF_W = 1.0
DIFF_GAP = 0.6        # edge to edge; center-to-center = 1.6
CU_T = 0.035
CORE_T = 1.51
EPS_R = 4.5
TAND = 0.02

FMAX_HZ = 20e9
PORT_LEN_UM = 500


class _Ids:
    """UUIDs from the coupon's name and a counter: the same coupon is the same file."""

    def __init__(self, name):
        self.ns, self.n = uuid.uuid5(uuid.NAMESPACE_URL, f"openpcbsi-coupon:{name}"), 0

    def __call__(self) -> str:
        self.n += 1
        return str(uuid.uuid5(self.ns, str(self.n)))


def _segment(u, x0, y0, x1, y1, w, layer, net) -> str:
    return (f'\t(segment (start {x0} {y0}) (end {x1} {y1}) (width {w}) '
            f'(layer "{layer}") (net {net}) (uuid "{u()}"))\n')


def _gnd_zone(u, net_id: int) -> str:
    """B.Cu GND zone covering the board, pre-filled (rectangular fill)."""
    x0, y0 = ORIGIN_X, ORIGIN_Y
    x1, y1 = ORIGIN_X + BOARD_W, ORIGIN_Y + BOARD_H
    pts = f"(xy {x0} {y0}) (xy {x1} {y0}) (xy {x1} {y1}) (xy {x0} {y1})"
    return f'''\t(zone
\t\t(net {net_id})
\t\t(net_name "GND")
\t\t(layer "B.Cu")
\t\t(uuid "{u()}")
\t\t(hatch edge 0.5)
\t\t(connect_pads (clearance 0.5))
\t\t(min_thickness 0.25)
\t\t(filled_areas_thickness no)
\t\t(fill yes (thermal_gap 0.5) (thermal_bridge_width 0.5))
\t\t(polygon (pts {pts}))
\t\t(filled_polygon (layer "B.Cu") (pts {pts}))
\t)
'''


def _board(name: str, nets: list[str], traces: list[tuple], desc: str) -> str:
    """nets: names (id = index+1); traces: (y_center, width, net_id)."""
    u = _Ids(name)
    net_decls = '\t(net 0 "")\n' + "".join(
        f'\t(net {i + 1} "{n}")\n' for i, n in enumerate(nets))
    gnd_id = nets.index("GND") + 1

    segs = "".join(_segment(u, X0, y, X1, y, w, "F.Cu", nid)
                   for y, w, nid in traces)

    ex, ey = ORIGIN_X, ORIGIN_Y
    ex2, ey2 = ORIGIN_X + BOARD_W, ORIGIN_Y + BOARD_H
    edge = (f'\t(gr_rect (start {ex} {ey}) (end {ex2} {ey2}) '
            f'(stroke (width 0.1) (type default)) (fill none) '
            f'(layer "Edge.Cuts") (uuid "{u()}"))\n')

    return f'''(kicad_pcb
\t(version 20241229)
\t(generator "pcbnew")
\t(generator_version "9.0")
\t(general
\t\t(thickness {CU_T * 2 + CORE_T})
\t\t(legacy_teardrops no)
\t)
\t(paper "A4")
\t(title_block
\t\t(title "{desc}")
\t\t(comment 1 "transmission-line coupon - openpcbsi.coupons (after FieldForge's make_coupon.py)")
\t)
\t(layers
\t\t(0 "F.Cu" signal)
\t\t(2 "B.Cu" signal)
\t\t(1 "F.Mask" user)
\t\t(3 "B.Mask" user)
\t\t(5 "F.SilkS" user "F.Silkscreen")
\t\t(7 "B.SilkS" user "B.Silkscreen")
\t\t(25 "Edge.Cuts" user)
\t)
\t(setup
\t\t(stackup
\t\t\t(layer "F.SilkS" (type "Top Silk Screen"))
\t\t\t(layer "F.Mask" (type "Top Solder Mask") (thickness 0.01))
\t\t\t(layer "F.Cu" (type "copper") (thickness {CU_T}))
\t\t\t(layer "dielectric 1" (type "core") (thickness {CORE_T}) (material "FR4")
\t\t\t\t(epsilon_r {EPS_R}) (loss_tangent {TAND}))
\t\t\t(layer "B.Cu" (type "copper") (thickness {CU_T}))
\t\t\t(layer "B.Mask" (type "Bottom Solder Mask") (thickness 0.01))
\t\t\t(layer "B.SilkS" (type "Bottom Silk Screen"))
\t\t\t(copper_finish "None")
\t\t\t(dielectric_constraints no)
\t\t)
\t\t(pad_to_mask_clearance 0)
\t)
{net_decls}{segs}{edge}{_gnd_zone(u, gnd_id)})
'''


def write_se_coupon(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    pcb = out / "coupon_se.kicad_pcb"
    pcb.write_text(_board(
        "coupon_se", ["SE", "GND"], [(YC, SE_W, 1)],
        "Single-ended 50ohm microstrip coupon"))
    return pcb


def write_diff_coupon(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    pcb = out / "coupon_diff.kicad_pcb"
    c2c = DIFF_W + DIFF_GAP
    pcb.write_text(_board(
        "coupon_diff", ["DP_P", "DP_N", "GND"],
        [(YC - c2c / 2, DIFF_W, 1), (YC + c2c / 2, DIFF_W, 2)],
        "Edge-coupled differential microstrip coupon"))
    return pcb


# ---------------------------------------------------------------------------
# gerber2ems input generation
# ---------------------------------------------------------------------------

def export_fab(pcb: Path, ports: list[dict], diff_pairs: list[dict], kicad_cli: str = "kicad-cli") -> None:
    """kicad-cli Gerber/drill export + stackup.json + positions + simulation.json."""
    fab = pcb.parent / "fab"
    if fab.exists():
        shutil.rmtree(fab)
    fab.mkdir()

    layers = "F.Cu,B.Cu,F.Mask,B.Mask,F.Silkscreen,B.Silkscreen,Edge.Cuts"
    subprocess.run([kicad_cli, "pcb", "export", "gerbers", "-l", layers,
                    "--no-protel-ext", "--subtract-soldermask",
                    "-o", str(fab) + "/", str(pcb)],
                   check=True, capture_output=True)
    subprocess.run([kicad_cli, "pcb", "export", "drill", "--format", "excellon",
                    "--excellon-separate-th", "-o", str(fab) + "/", str(pcb)],
                   check=True, capture_output=True)

    # gerber2ems wants <name>-<Layer>.gbr naming (KiCad default) + PTH drill;
    # KiCad emits -PTH.drl only when the board has holes - create empty else
    pth = list(fab.glob("*-PTH.drl"))
    if not pth:
        (fab / f"{pcb.stem}-PTH.drl").write_text("M48\nFMAT,2\nMETRIC,TZ\n%\nM30\n")

    # stackup.json (format the Antmicro stackup exporter produces)
    stack = {"layers": [
        {"name": "F.Mask", "type": "Top Solder Mask", "color": None,
         "thickness": 0.01, "material": None, "epsilon": None,
         "lossTangent": None, "user-name": "F_Mask"},
        {"name": "F.Cu", "type": "copper", "color": None, "thickness": CU_T,
         "material": None, "epsilon": None, "lossTangent": None,
         "user-name": "F_Cu"},
        {"name": "dielectric 1", "type": "core", "color": None,
         "thickness": CORE_T, "material": "FR4", "epsilon": EPS_R,
         "lossTangent": TAND, "user-name": "dielectric 1"},
        {"name": "B.Cu", "type": "copper", "color": None, "thickness": CU_T,
         "material": None, "epsilon": None, "lossTangent": None,
         "user-name": "B_Cu"},
        {"name": "B.Mask", "type": "Bottom Solder Mask", "color": None,
         "thickness": 0.01, "material": None, "epsilon": None,
         "lossTangent": None, "user-name": "B_Mask"},
    ], "format_version": "1.0"}
    (fab / "stackup.json").write_text(json.dumps(stack, indent=1))

    # positions CSV: gerber2ems maps its geometry to the Edge_Cuts bounding
    # box with origin at the board's bottom-left corner, y-up (the Antmicro
    # flow exports positions against the drill/aux origin placed there), so
    # emit board-local coordinates in that frame.
    with open(fab / f"{pcb.stem}-top-pos.csv", "w", newline="") as f:
        w = csv.writer(f, quoting=csv.QUOTE_NONNUMERIC)
        w.writerow(["Ref", "Val", "Package", "PosX", "PosY", "Rot", "Side"])
        for p in ports:
            local_x = p["x"] - ORIGIN_X
            local_y = (ORIGIN_Y + BOARD_H) - p["y"]   # y-up from bottom edge
            w.writerow([f"SP{p['number']}", "Simulation_Port", "Simulation_Port",
                        f"{local_x:.6f}", f"{local_y:.6f}", f"{p['rot']:.6f}", "top"])

    sim = {
        "format_version": "1.2",
        "frequency": {"start": 200e6, "stop": FMAX_HZ},
        "max_steps": 300000,
        # wider margins (um): the 1.5 mm default puts the absorber close
        # enough to ring the box
        "grid": {"margin": {"xy": 4000.0, "z": 5000.0}},
        "ports": [
            {"number": p["number"], "width": p["width_um"],
             "length": PORT_LEN_UM, "impedance": 50,
             "layer": 0, "plane": 1, "excite": p["excite"]}
            for p in ports
        ],
    }
    if diff_pairs:
        sim["differential_pairs"] = diff_pairs
    (pcb.parent / "simulation.json").write_text(json.dumps(sim, indent=2))


def _ports_se():
    # Rot -90 -> port extends +x (left end), 90 -> -x (right end)
    return [{"number": 1, "x": X0, "y": YC, "rot": -90.0, "width_um": int(SE_W * 1000), "excite": True},
            {"number": 2, "x": X1, "y": YC, "rot": 90.0, "width_um": int(SE_W * 1000), "excite": False}]


def _ports_diff():
    c2c = DIFF_W + DIFF_GAP
    yp, yn = YC - c2c / 2, YC + c2c / 2
    return [{"number": 1, "x": X0, "y": yp, "rot": -90.0, "width_um": int(DIFF_W * 1000), "excite": True},
            {"number": 2, "x": X1, "y": yp, "rot": 90.0, "width_um": int(DIFF_W * 1000), "excite": False},
            {"number": 3, "x": X0, "y": yn, "rot": -90.0, "width_um": int(DIFF_W * 1000), "excite": True},
            {"number": 4, "x": X1, "y": yn, "rot": 90.0, "width_um": int(DIFF_W * 1000), "excite": False}]


def _describe(pcb: Path, kind: str, ports: list[dict], config: str) -> None:
    """The board config beside the coupon and <name>.coupon.json (what the coupon is, for tests)."""
    from . import xsec
    pcb.with_name(pcb.stem + ".openpcbsi.toml").write_text(config)
    d = {"coupon": pcb.stem, "kind": kind, "board_mm": [BOARD_W, BOARD_H], "origin_mm": [ORIGIN_X, ORIGIN_Y],
         "trace_mm": {"x0": X0, "x1": X1, "length": TRACE_LEN}, "core_mm": CORE_T, "er": EPS_R, "tand": TAND, "cu_mm": CU_T,
         "ports": ports}
    if kind == "se":
        z, ee = xsec.hammerstad_jensen(SE_W, CORE_T, EPS_R)
        d.update(w_mm=SE_W, hammerstad_jensen_t0={"z0_ohm": round(z, 3), "eeff": round(ee, 4)})
    else:
        d.update(w_mm=DIFF_W, gap_mm=DIFF_GAP)
    pcb.with_name(pcb.stem + ".coupon.json").write_text(json.dumps(d, indent=1))


# the 2D solver's finest step: millimetre-wide lines need no 5 um cells (140 cells across the 2.8 mm line)
XSEC = "[xsec]\nres_um = 20.0\n"


def write_all(out, fab=False, kicad_cli="kicad-cli"):
    """Both coupons (and with `fab` their gerber2ems inputs) in out/coupon_se and out/coupon_diff. Returns the
    two board paths."""
    out = Path(out)
    se = write_se_coupon(out / "coupon_se")
    _describe(se, "se", _ports_se(),
              '[board]\nreference_nets = ["GND"]\n[classes.se50]\npatterns = ["SE"]\nz_se = 50.0\nz_tol = 10.0\n' + XSEC)
    diff = write_diff_coupon(out / "coupon_diff")
    _describe(diff, "diff", _ports_diff(), '[board]\nreference_nets = ["GND"]\n[classes.dp]\npatterns = ["DP_*"]\n' + XSEC)
    if fab:
        export_fab(se, _ports_se(), diff_pairs=[], kicad_cli=kicad_cli)
        export_fab(diff, _ports_diff(), diff_pairs=[{"start_p": 0, "stop_p": 1, "start_n": 2, "stop_n": 3, "name": "DP"}],
                   kicad_cli=kicad_cli)
    return str(se), str(diff)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m openpcbsi.coupons", description="Write the transmission-line test coupons.")
    ap.add_argument("out", help="folder for coupon_se/ and coupon_diff/")
    ap.add_argument("--fab", action="store_true", help="also export the gerber2ems input set with kicad-cli")
    a = ap.parse_args(argv)
    for p in write_all(a.out, fab=a.fab):
        print(f"wrote {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
