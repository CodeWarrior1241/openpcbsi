# openpcbsi

Signal- and power-integrity checks for KiCad 10 boards: the electrical review that KiCad's DRC
does not do. openpcbsi reads a `.kicad_pcb` and reports return-path problems, impedance,
crosstalk, channel loss, supply drop, PDN impedance and board temperature, with every finding
placed on the board. It can also compare two layouts of the same design, and review a layout and its
Gerber files against a fabricator's and an assembler's published limits before the files are sent.

openpcbsi is research software. Its solvers are checked against closed-form reference cases, and
its signal-integrity model has been checked against a real, fabricated board: Antmicro's open
Signal Integrity Test Board, whose VNA measurements are public. On that board the model's stub
resonances land within 5 % of the measured ones (see
[Correlation with a measured board](#correlation-with-a-measured-board)). That is one board, one
frequency range and one kind of structure; the rest of the tool is not yet correlated with
measurements.

## What it checks

- **Return paths**: reference-plane continuity under each trace, crossings of plane gaps and
  splits, return vias at layer changes, stitching along fast routes and the board edge, wide pads
  over solid reference planes.
- **Routing**: differential-pair coupling and skew, spacing and parallel length to other nets,
  distance to plane and board edges, via stubs and their resonance (blind, buried and back-drilled
  vias included), dangling ends, breakout necks inside BGA and connector fields.
- **Stitching**: a board-wide map of the distance to the nearest via joining the ground planes, with
  its percentiles and the largest via-free areas; return paths on boards without planes.
- **Impedance**: a 2D field solver for every trace width and pair geometry on every layer (P/N tracks
  up to 0.5 mm or 3 dielectric heights apart, whichever is wider, are a pair), with
  dielectric and conductor loss, copper roughness, etch and solder mask, against the targets of
  each signal class, with manufacturing corners (etch, dielectric thickness, permittivity).
- **Crosstalk**: near- and far-end coupling for every victim and aggressor within range.
- **Signal integrity**: per-net SPICE and Touchstone models (lines, vias, pads), point-to-point,
  T and fly-by nets with one result per receiver, step response with a linear driver, channel loss
  and eye estimates, propagation delay and skew per matching group.
- **3D regions**: openEMS models of discontinuities (layer changes, AC-coupling capacitors, splits,
  connector launches, breakouts) cut from the board with transmission-line ports, mixed-mode
  S-parameters and TDR, each with its standard fix as a variant.
- **Supply drop**: DC drop from each regulator or current-sense shunt to the load pins, the
  ground return included, against the rail's tolerance window; where the drop is spent along the
  current path; track heating and current per via.
- **PDN impedance**: |Z(f)| at the loads against a target from ripple and step current inside each
  rail's band, an optional package and die model, the droop for a load step, plane resonances, and
  a decoupling-capacitor optimiser. Where a rail states the inductance beyond its load pins (a
  connector to a module, a package) with its source, the board is judged against the target only
  where it can affect it, and against that inductance above; mated connectors with a sourced
  inductance are in `openpcbsi/connectors.toml`, and `init` names one when a rail's load matches it.
  A buck regulator's ripple at the loads is judged against the rail's noise limit. Inputs marked as
  assumed give warnings, not fails. These apply with either PDN engine (openpcbsi's or KiPI).
- **Thermal**: a 2.5D board temperature map from part dissipation and I²R heating, in still air (convection
  and radiation), calibrated against the measured θJA of 15 ADI µModules: results carry ±15 % (1σ) on the
  temperature rise ([docs/thermal.md](docs/thermal.md)).
- **EMC**: a ranked list of likely radiators, for review, with closed-form cross-checks beside it: each plane
  resonance's nearest rectangular-cavity mode (none within 10 %: more likely a capacitor anti-resonance), and a
  skewed pair's common mode by Ott's formula.
- **Layout quality** (rankings, after RealPCB's grader): each IC supply pin's decoupling loop and
  whether its capacitor is wired to it directly, regulator input and capacitor loops, switch-node
  copper, crystal distance, the length and coupling of sensitive nodes (op-amp inputs, crystal nets),
  and the share of signal tracks over a plane. What each net is for is read from the netlist. These
  judge nothing unless `[rules.layout.judge]` gives a limit with a source; `compare` also scores a
  layout against a reference layout of the same design (the reference scores 1.0).
- **KiCad DRC**: KiCad's own design-rule check and schematic parity, run as part of the evaluation.
- **Manufacturing** (`dfm`, a separate command): against a fabricator's published limits, track
  width, copper spacing, same-net gaps, holes and annular rings, hole and edge clearances, solder-mask
  webs and openings, vias in pads, stencil apertures, land patterns, part spacing and what the
  assembly service accepts; whether KiCad's own design rules are as strict as the fabricator's; and
  whether the Gerber and drill files match the geometry that was checked. Separately, and without a
  verdict, it ranks acute copper corners, each part's place in a modelled reflow, how far apart in
  time the two joints of each chip melt, and the local copper density of each layer, with where copper
  thieving could go and how much floating copper near a controlled line can move its impedance.

## Example: an FPGA carrier board

An 8-layer, 100 × 100 mm carrier for an XCAU7P FPGA with an FMC LPC connector was laid out by an
agentic KiCad tool (Backplane), which called it complete with KiCad DRC clean: 0 violations,
0 unconnected, schematic parity. openpcbsi's sign-off found the issues below in that board. The
final board, still DRC clean, is what Backplane made of them:

- **Supply drop.** Initial: VCCBRAM lost 36.5 mV from regulator to balls (143 % of its ±3 %
  window) and MGTVCCAUX 58.2 mV (108 %). openpcbsi splits each drop into shunt and copper, which
  pointed at the layout's share: a 0.2 mm feed bar into the ball field, and a 56 mm run of thin
  +1V8 plane shared with two LDOs. Final: both widened; MGTVCCAUX 36.2 mV (67 %), VCCBRAM's copper
  share 4.7 mV instead of 14.6 mV. The rest of VCCBRAM's drop is its 50 mΩ sense shunt, a
  schematic choice.
- **Track heating.** Initial: four VCCAUX balls fed only by a chain of 0.1 mm inner-layer tracks,
  0.27 A in the worst segment, a 58 °C rise by IPC-2221. Final: two parallel paths per link,
  0.07 A and 3.2 °C, and the VCCAUX drop down from 29.4 to 21.9 mV.
- **Pads over solid plane.** Initial: the 0402 AC-coupling capacitors on the GTH receive lane and
  reference clock, and six GTH pads of the FMC connector, sat over solid ground. For the receive
  capacitors, a separate openEMS model gave a −29 % TDR dip and −10.4 dB return loss at 6.25 GHz.
  Final: the plane is cut out under all of them, and openpcbsi's own 3D region passes the receive
  capacitors as clean: TDR within 3.1 %, return loss −22 dB.
- **Return paths.** Initial: the GTH reference clock changed layers 6.2 / 6.8 mm from the nearest
  return via, the board edge ran 364 mm with no stitching, and stretches of the GTH pairs ran up to
  20 mm without a ground via. Final: about 230 ground vias; return vias at every pair layer change,
  stitching gaps of at most 13.2 mm on the edge and 3.2 mm along the GTH pairs.
- **Manufacturing.** The review against the fabricator's limits found 14 same-net copper gaps of
  0.12–0.22 mm, under its 0.25 mm minimum, and 62 vias in SMD pads. Final: 11 gaps filled (the other
  three cannot be without coming within 0.09 mm of another net), and the vias in pads called out to
  be ordered filled and capped.

What remains on the final board was assessed and kept, which is how openpcbsi is meant to be used:
its findings are inputs for an engineer, not a certificate. VCCBRAM still uses 104 % of its window,
all of it in the sense shunt. The PDN targets at 100 MHz are stricter than AMD's own guidance.
Fan-out necks are electrically short at LVDS rates. The power-split crossings cost under 1 % on the
differential signal in openEMS. The GTH stitching gaps of 2.7–3.2 mm sit just over a 2.3 mm rule
of thumb. openpcbsi's DC results agree with KiPI's to within +3 to +13 %. The board also tested
openpcbsi itself: when it first ran here, none of its 3D field-solver regions gave a usable answer.
After the fixes this board prompted, all seven do. Five pass or are usable, and two raise TDR
warnings (one of them needs a longer time cap).

## Requirements

- `kicad-cli` of KiCad 10 (tested: 10.0.8; it refills zones on a copy, runs KiCad's DRC and plots files). For a board
  saved by a newer KiCad (KiCad 10.99, as Backplane's KiCad writes it), a `kicad-cli` of that KiCad:
  openpcbsi takes `OPENPCBSI_KICAD_CLI`, then `BACKPLANE_KICAD_CLI`, then the one on the `PATH`, the
  first that opens the board's file version.
- Python 3.12 or 3.13. The parsers' pinned wheels exist for these two only, so `deps/setup_parsers.sh`
  cannot install on 3.11 or 3.14. Tested: CPython 3.12 on Linux x86-64. On 3.13 nothing has been run, and
  the tested numpy does not exist for it (numpy 1.26 has no 3.13 build).
- numpy 1.26.4, scipy 1.11.4 and matplotlib 3.6.3 or newer (`pyproject.toml`). These exact versions are
  the tested ones (Ubuntu 24.04's `python3-numpy`, `python3-scipy`, `python3-matplotlib`, which the
  parsers' site uses too); newer releases, numpy 2 among them, have not been tested.
- The file parsers: `deps/setup_parsers.sh` checks out kicad-monkey 2026.12.4.post1 and KiCadFiles 1.0.5 at
  their pinned commits (`deps/parsers.lock`) and installs kicad-monkey's dependencies into `deps/`.
  openpcbsi reads boards with them; KiCad's own `pcbnew` Python module, which KiCad has deprecated,
  is no longer needed. It can still be used (`OPENPCBSI_READER=pcbnew`, KiCad's system `python3`).
  The first setup downloads from GitHub and PyPI and checks every file against its pinned SHA-256.
- Optional: [KiPI](https://github.com/drewsum/KiPI), a finite-element DC and PDN solver that
  openpcbsi can use in place of its own. `deps/setup_kipi.sh` installs the pinned version into
  `deps/` in its own environment; see [deps/README.md](deps/README.md).
- Optional: [openEMS](https://openems.de) for full-wave runs on small board regions. Point
  `OPENPCBSI_OPENEMS_PYTHON` at the Python of an environment that has openEMS and CSXCAD.
- Optional: [kicad-python](https://pypi.org/project/kicad-python/) (`kipy`) in its own environment,
  for `evaluate --live`. Point `OPENPCBSI_KIPY_PYTHON` at that environment's Python.

Tested on Linux (x86-64); Windows and macOS are untested.

Run openpcbsi from the repository root, or install it with `pip install .` to get an `openpcbsi`
command; an installed copy finds the parsers through `OPENPCBSI_DEPS` (a `deps/` folder set up by
`deps/setup_parsers.sh`).
Caches and results go to `cache/` and `runs/` beside a checkout, or under `./openpcbsi/` for an
installed copy; `OPENPCBSI_CACHE`, `OPENPCBSI_RUNS` and `OPENPCBSI_DEPS` set them. The board is only
read, never modified.

A fresh checkout in any folder is recreated by `deps/setup_parsers.sh` (and `deps/setup_kipi.sh` for
KiPI); nothing else of the tool lives outside the repository. Kept out of it on purpose: each board's
configuration (`<board>.openpcbsi.toml` beside the board), the fabricators' documents that `fab-check`
compares against (`OPENPCBSI_FAB_DOCS`), and the boards of the reference corpus.

### Running the tests

`python3 tests/acceptance.py` runs the fast tests (`--slow` adds the long ones, `--items 1,3` picks some).
The tests build their boards through KiCad's own `pcbnew` Python module, so they run under the Python
that KiCad installs it for (the system `python3` on Linux; tested with KiCad 10.0.8). A test that lacks an
input reports `blocked` and says which:

| Tests | Need |
|---|---|
| #85 (KiCad 10.99 files) | `OPENPCBSI_KICAD_CLI` or `BACKPLANE_KICAD_CLI`: a `kicad-cli` that opens 10.99 files |
| #32 (live board) | `OPENPCBSI_KIPY_PYTHON`: a Python with kicad-python (`kipy`) |
| `--slow` 3D tests | `OPENPCBSI_OPENEMS_PYTHON`: a Python with openEMS and CSXCAD |
| #50, #80 (reference corpus, `--slow`) | `python3 tests/harness/corpus.py build` first (about an hour), which fetches the open boards from GitHub at their pinned commits and reads KiCad's demo boards from `KICAD_DEMOS` (default `/usr/share/kicad/demos`). Run `python3 -m openpcbsi correlate --fetch` before it, or the measured Antmicro board is skipped. The private boards (`OPENPCBSI_PILOT_BOARD`, `OPENPCBSI_AU7P_BACKPLANE_BOARD`) are skipped when unset. A `SNAPSHOT_VERSION` change needs the corpus built again. |
| #98 (`--slow`) | network: RealPCB's public boards, fetched from GitHub at a pinned commit into the cache |
| #106 (coupons) | `kicad-cli` on the `PATH` for the gerber2ems input set; without it that part is skipped |

openpcbsi reads KiCad 10.0 and KiCad 10.99 board files as they are (the file reader, on kicad-monkey;
footprints placed by `(transform ...)` included). Zone refill, KiCad's DRC and plots run with a
`kicad-cli` that opens the file, so a board saved by Backplane's KiCad is checked by that KiCad, with its
project's rules. Without one, openpcbsi stops with a message saying which variable to set. The
deprecated `pcbnew` reader still reads KiCad 10.0 files only (a newer file is downgraded for it).

## Quick start

```sh
git clone https://github.com/CodeWarrior1241/openpcbsi.git
cd openpcbsi
deps/setup_parsers.sh                     # the pinned file parsers, checked against their releases (once)
python3 -m openpcbsi evaluate path/to/board.kicad_pcb
```

KiCad 10's `kicad-cli` must be on the `PATH`; see Requirements above.

1. **Evaluate with no configuration.** openpcbsi detects the board's signal classes, BGA and
   connector fields, and power rails from the netlist and footprints. It runs every check and
   KiCad's DRC, and writes a scorecard to `runs/<board>_<hash>/evaluation.html`. The page lists
   everything detection had to assume.

2. **Draft a configuration and review it.**

   ```sh
   python3 -m openpcbsi init path/to/board.kicad_pcb      # writes path/to/board.openpcbsi.toml
   ```

   The draft holds what was detected, with the assumptions as comments. A rail's voltage comes from its
   net name, else from its regulator: a fixed-output part's name (AMS1117-3.3) or the feedback divider on
   its FB pin (Vref from a part table); a name that disagrees with its divider is marked `# CHECK`. A
   switching rail's draft names the part table's switching frequency, as an assumption.

   With a schematic analysis from [kicad-happy](https://github.com/aklofas/kicad-happy) (the JSON of its
   `analyze_schematic.py`), `init BOARD --schematic-analysis FILE` also takes rail voltages the board does
   not give, and drafts its estimated rail currents and LDO dissipations; both stay marked as assumptions,
   as kicad-happy guesses them from part names.

   Fill in what the board cannot tell you:
   - edge rates of the signal classes;
   - rail currents (until you do, a rail is marked `current_assumed` and its DC drop is never
     judged worse than a warning);
   - tolerances and ripple targets per rail;
   - part dissipations for the thermal check.

   The config belongs to the board, not to openpcbsi: it sits beside the board as
   `<board>.openpcbsi.toml`, goes into the board's own repository, and every command uses it when no
   `-c` is given. [docs/config-reference.toml](docs/config-reference.toml) shows every section, with
   comments.

3. **Evaluate against the reviewed configuration**, adding waivers for findings you have accepted:

   ```sh
   python3 -m openpcbsi evaluate board.kicad_pcb --waivers waivers.toml     # uses board.openpcbsi.toml
   ```

4. **Compare two layouts** of the same design:

   ```sh
   python3 -m openpcbsi compare a.kicad_pcb b.kicad_pcb -c a.openpcbsi.toml
   ```

`evaluate` exits with 0 when nothing fails or warns, 1 for warnings only, 2 when anything fails and
3 when the board could not be evaluated, so it can gate a CI job.

### During layout

openpcbsi can also be called while a board is being laid out (by a person, a script, or a layout
tool). It detects the layout stage: before routing is complete, connections that are not routed yet
are reported as `pending`, not as failures. Each finding has a stable ID, so successive runs can be
compared, and findings on geometric rules carry a first fix.

```sh
python3 -m openpcbsi evaluate board.kicad_pcb --families g1,rp -o runs/now        # rule checks: seconds
python3 -m openpcbsi evaluate board.kicad_pcb --since runs/before/evaluation.json  # new / resolved findings
python3 -m openpcbsi plan board.kicad_pcb --layer In2.Cu --zdiff 100 --gap 0.15     # width for a target
```

A tool can also call `openpcbsi.api.evaluate(snapshot, config, families, changed)` on a board
snapshot, without writing files. Solver results are cached by their inputs, so an unchanged geometry
is never solved twice.

The board open in KiCad can be evaluated as it stands, unsaved edits included, through KiCad's IPC
API:

```sh
python3 -m openpcbsi evaluate --live --families g1,rp
```

This needs KiCad running with its API server enabled (Preferences > Plugins > Enable IPC API server)
and a Python that has [kicad-python](https://pypi.org/project/kicad-python/) (`kipy`), named by
`OPENPCBSI_KIPY_PYTHON`. openpcbsi runs `kipy` in that Python, never in its own. A live board gives
the same findings as the same board saved, and acceptance test #32 checks this against a headless
KiCad.

### Sign-off

```sh
python3 -m openpcbsi signoff board.kicad_pcb --waivers waivers.toml --reviewer NAME
python3 -m openpcbsi verify-signoff runs/<board>_<hash>/signoff.json
```

`signoff.json` ties the verdict to the SHA-256 of the board, its KiCad project files, the
configuration and the waivers; `verify-signoff` fails if any of them changed since, and recomputes the
verdict, counts and blockers from the evaluation instead of trusting the record. `--sign-key KEY` signs
the record with an SSH key and `verify-signoff --allowed-signers FILE` checks it: only that
authenticates the reviewer. `--rerun` evaluates the board again.

### Manufacturing review

```sh
python3 -m openpcbsi dfm board.kicad_pcb [-c CONFIG] [--fab jlcpcb|sierra] [--gerbers DIR] [--waivers waivers.toml]
```

`dfm` reviews the layout against a fabricator profile and writes `runs/<board>_<hash>/dfm/dfm.html`.
It is a review, not a sign-off: it cannot see what the fabricator's CAM does to the files, and the
report lists what it does not check. Two profiles are shipped:
[openpcbsi/fabs/jlcpcb.toml](openpcbsi/fabs/jlcpcb.toml) (JLCPCB, with its Standard and Economic
assembly services) and [openpcbsi/fabs/sierra.toml](openpcbsi/fabs/sierra.toml) (Sierra Circuits:
Web PCB, Turnkey PRO, a custom quote, micro). A board config chooses the service, mask colour and IPC
class (`[dfm] service`, `mask_color`, `ipc_class`). For another fabricator, copy one and pass the file
with `--fab`.

The output has two parts, kept apart.

**Rules** judge drawn geometry against a limit the fabricator publishes, an industry standard gives,
or the board configuration sets. They alone give the verdict and the exit code (0 pass, 1 warn, 2
fail, 3 could not check, 4 pass with assumptions),
they use the finding model and waiver format of `evaluate`, and they apply to the whole board,
BGA fields included (with the figures the fabricator publishes for them).

| Rule | What it judges |
|------|----------------|
| `rule_audit` | KiCad's board-setup rules against the fabricator's limits: whether a clean KiCad DRC is evidence at all. |
| `output_match` | The Gerber, drill, placement and BOM files (`--gerbers DIR`) against the copper, mask openings, holes and parts that were checked. KiCad's own plot of the board is always compared too, as the run-time check of the reader; without `--gerbers` the review assumes those plotted files are the ones sent ("pass with assumptions"). |
| `fab_track`, `fab_space` | Track width; the measured gap between copper of different nets. |
| `same_net_gap` | Gaps beside a track narrower than the fabricator's same-net track spacing. |
| `service` | The board against the service it is ordered under: layers, size, blind and buried vias, IPC class, through-hole parts. |
| `fab_drill` | Via and hole sizes, annular rings, hole to hole (wall to wall), hole to copper on every layer and copper to the board edge, measured exactly on the vector data (to 10 nm); aspect ratios, hole to the board edge, hole density, back-drill clearance. |
| `mask_web`, `mask_exposed`, `via_pad` | Mask webs as drawn and at the fabricator's own expansion; copper inside or beside an opening; vias in or beside pads, each by its own covering (KiCad's per-via filling and plugging). |
| `paste` | Stencil aperture area and aspect ratios (IPC-7525) at the stencil thickness the board config gives (`[dfm] stencil_mm`), else the one the fabricator's guide gives for the finest-pitch part, judged across the guide's recommended range for it (then an assumption, and the review is "pass with assumptions"), and which standard thicknesses print every aperture. |
| `silk` | Silkscreen line width, text height, distance to pad openings, silk over holes (warnings). |
| `footprint`, `part_spacing`, `part_edge`, `assembly` | Two-pad chip land patterns whose pads are further apart than the chip's EIA body can reach; spacing between parts (and the assembler's courtyard, chip, connector and pad-to-hole tables, listed); parts near the board edge; pin pitch, package size, sides and fiducials (size, opening, distance to the edge) for the assembly service. |

**Rankings** order places on the board by a measurement or a model that no published limit covers
and that has not been compared with fabricated boards: acute corners in copper (`acid_trap`), copper
share per layer, local copper density and copper thieving (`copper_density`: sparse areas, the largest empty circle, controlled
nets in sparse copper, the local balance of each pair of layers, copper without a net beside controlled nets with a 2D bound on the
impedance change, the area open for thieving and a draft fabrication note), how each pad joins its pours (`thermal_relief`: spokes or solid), each part's distance from the board's median peak in a modelled reflow (`reflow`),
and the modelled time between the two joints of each chip melting (`chips`), each with a range over
the assumed inputs. A ranking never passes or fails and does not change the exit code. It gets a
limit only when the configuration supplies one with its source (`[dfm.judge]`), and
`--observed FILE` scores each ranking against defects seen on built boards.

The spacing measurement is checked against KiCad's own DRC on boards the tests did not draw; the
other rules are tested on generated boards with planted defects. Models, limits, what is not
checked and the file formats: [docs/dfm.md](docs/dfm.md).

## Commands

Run every command as `python3 -m openpcbsi <command>`; `<command> --help` lists all of its options.
Without `-c CONFIG`, the configuration is detected from the board and the report says what it assumed.

### Reviewing a layout

| Command | Use it to |
|---|---|
| `init BOARD` | Draft a configuration for a new board (`<board>.openpcbsi.toml`, beside it) to review. |
| `evaluate BOARD -c CFG` | Run every check plus KiCad DRC: a scorecard and an exit code (0 ok, 1 warn, 2 fail). |
| `check BOARD -c CFG --checks ...` | Run only some checks, without the scorecard or DRC: quick, during layout. |
| `compare A B -c CFG` | See what changed between two layouts of the same design, and score B against A as the reference (1.0 = as good as A). |
| `plan BOARD --layer L --zdiff Z` | Find the track width for a target impedance (`--z0 Z` for single-ended). |

`--checks` takes a comma-separated list from `drc` (electrical rules), `impedance`, `crosstalk`, `si`,
`vias`, `timing`, `dc`, `pdn`, `thermal` and `emc`. `evaluate --families` selects whole groups instead:
`g1`, `rp`, `sd`, `si`, `th`, `emc`, `ev`.

### Before ordering

| Command | Use it to |
|---|---|
| `dfm BOARD --fab jlcpcb --gerbers DIR` | Check the layout and the files you will send against a fabricator's and assembler's limits. |
| `signoff BOARD -c CFG --reviewer NAME` | Evaluate and write `signoff.json`, tied to the exact inputs (and signed, with `--sign-key`). |
| `verify-signoff RECORD` | Confirm a sign-off still matches its board and files. |
| `fab-check [PROFILE]` | Confirm a fabricator profile's quoted limits are still on the fabricator's pages (and in its documents, from a local copy: `OPENPCBSI_FAB_DOCS`). |

### Going deeper

| Command | Use it to |
|---|---|
| `whatif BOARD -c CFG SPEC` | Sweep one line's length, driver and termination before routing it. |
| `evaluate BOARD -c CFG --em run` | Also solve automatic 3D regions in openEMS (minutes to hours each); `--em plan` only lists them. |
| `region BOARD -c CFG SPEC` | Solve one 3D region you describe yourself. |
| `validate [--3d]` | Run the solvers' reference cases; `--3d` adds the openEMS cases. |
| `correlate` | Compare openpcbsi with a measured board ([Correlation](#correlation-with-a-measured-board)). |
| `rediff RUN_A RUN_B` | Compare two finished runs again without re-running them. |
| `snapshot BOARD` | Re-read the board into the cache. |

A 3D region names its nets and a box; ports go where the nets cross the box edge:

```toml
[region]
name = "rx0_caps"
nets = ["RX0_P", "RX0_N", "RX0C_P", "RX0C_N"]
box = [118.0, 62.0, 126.0, 70.0]      # mm
fmax_ghz = 20
```

Each region is solved on two grids and ends with one verdict line: `pass: clean`, `usable`, `usable for
the TDR only`, `not usable` (the grids disagree) or `no answer` (stopped, with the reason). A model that
cannot give an answer is refused before it is solved, and `max_hours` (default 6) caps the run time.
Options, the checks before and during a run, and how to read the results are in
[docs/regions.md](docs/regions.md).

## Outputs

Each run writes a directory under `runs/` (or `-o DIR`):

| File | Content |
|------|---------|
| `evaluation.html`, `evaluation.json` | Scorecard per check family, every finding with a stable ID, value, limit and position, and waiver status. Format: [docs/evaluation.md](docs/evaluation.md). |
| `report.html`, `report.json` | Every metric and finding of every check. |
| `layer_<layer>.png` | Findings drawn on each copper layer. |
| `pdn_<rail>.png`, `thermal_top.png` | PDN impedance per rail; temperature map. |
| `nets/` | A SPICE subcircuit and a Touchstone file per extracted net. |
| `kicad_drc.json` | KiCad's DRC report. |
| `progress.json`, `report.partial.json` | What has run so far, written before each check. |
| `signoff.json` | The sign-off record (`signoff` only). |
| `em_jobs/` | The automatic 3D region specs (`--em plan` / `run`). |
| `<board>_openpcbsi.kicad_pcb` | A copy of the board with errors and warnings as markers on layer User.9. |

`compare` writes `compare.html` and `compare.json` to `runs/compare_<A>_vs_<B>/`. `dfm` writes
`dfm.html`, `dfm.json`, the Gerber and drill files it compared (`fab_files/`), its own layer images,
`reflow_peak_top.png` and a marker board to the `dfm/` folder of the run ([docs/dfm.md](docs/dfm.md)).

## Configuration

A board configuration is a TOML file. It sets:
- signal classes (net patterns, edge rate, impedance target);
- exclusion areas;
- reference layers and the limits of each rule;
- power rails (net, voltage, tolerance, current, source, loads, ripple target);
- thermal parts and channels.

Every key has a default. To use KiPI for the DC and PDN solves:

```toml
[engines]
dc = "kipi"           # or "openpcbsi" (default)
pdn = "kipi"
cross_check = true    # also run the built-in solver and tabulate the difference
```

KiPI's PDN sweep is slow on large boards; leave `pdn` out of `--checks` for a quick run.

Without a configuration, openpcbsi uses the KiCad project itself: netclasses (pattern and explicit
assignments in the `.kicad_pro`), custom rules in the `.kicad_dru`, and footprint fields such as
`Current` (a load's current) and `Tj_max`. Limits are taken from, in this order: a `.kicad_dru` rule
covering the net, the board configuration, the interface standard the net's name maps to (PCIe, USB,
HDMI, MIPI, LVDS, Ethernet, SATA, multi-gigabit transceivers), and openpcbsi's defaults. Every
evaluation says which inputs were sourced and which were assumed.

## Correlation with a measured board

openpcbsi's models are compared with a board that was fabricated and measured by someone else, so
that the comparison does not depend on a measurement setup of our own.

### The reference data and where it comes from

| | |
|---|---|
| Board | [Antmicro Signal Integrity Test Board](https://github.com/antmicro/signal-integrity-test-board), rev 1.0.1: a 4-layer KiCad project (KiCad 6 format, which KiCad 10 reads), 0.185 mm microstrip on F.Cu over In1 through 0.12 mm of dielectric (εr 4.18), SMA edge connectors |
| Measurements | VNA S11 from 0.2 to 6 GHz (1000 points), published by Antmicro in the examples of their [gerber2ems](https://github.com/antmicro/gerber2ems) repository (`examples/stub_short/vna.csv`, `examples/stub_long/vna.csv`) |
| Licence | Apache-2.0, © Antmicro. openpcbsi does not copy these files into its repository |
| Pin | `deps/references.lock` names both repositories, the commits used (board `de0b592`, data `5001f1a`) and the SHA-256 of every file |

`python3 -m openpcbsi correlate --fetch` downloads the four files at those commits into the cache,
checks every hash, and runs the comparison. A file that does not match its hash stops the run.

### How the measured structures were matched to the board

Each gerber2ems example is a slice of the test board. Their part-position files and port positions
locate them on the KiCad board:

| Case | Net on the board | Structure | Measured from |
|---|---|---|---|
| `stub_short` | `Net-(J10-Pad1)` | 45.4 mm through-line J9 to J10 with an 8.35 mm stub ending at R4 | J9; J10 terminated in 50 Ω by the VNA's second port |
| `stub_long` | `Net-(J7-Pad1)` | 45.4 mm through-line J7 to J8 with a 20.9 mm stub ending at R3 | J7; J8 terminated in 50 Ω |

R3 and R4, 0 Ω resistors that would short the stubs to ground, carry a `DNP` field on the board, so
the measured stubs are open. That agrees with the measurement: near-total reflection where an open
stub is a quarter wavelength long. Antmicro's own simulation set-up for these slices (port 1
excited, port 2 a 50 Ω port) gives the termination.

### How openpcbsi is compared

openpcbsi models each case from the KiCad board alone, as it would any board. It extracts the
net's path from the measured connector, with the branch to R3 or R4 as a stub. The lines come from
its 2D field solver for the board's stackup (here Z0 52.3 Ω, εeff 3.16). The pads add their excess
capacitance against the reference copper actually under them. The far connector is a 50 Ω load.

The pass criterion was fixed before the first comparison. The quarter-wave reflection peak and the
half-wave null must fall within 5 % of the measured frequency, which corresponds to about 10 % in
εeff. These frequencies depend on the stubs' length and εeff, which the board model contains, and
barely on the SMA launches and cables, which it does not. The |S11| curve error is reported but not
judged. The measurement has a ripple with a period of about 260 MHz, from its cables, so both curves
are averaged over 300 MHz before the features are read.

### Results

| Case | Feature | Model | Measured | Error |
|---|---|---|---|---|
| `stub_short` | quarter-wave peak | 4.80 GHz | 5.03 GHz | −4.6 % |
| `stub_long` | quarter-wave peak | 1.99 GHz | 1.90 GHz | +4.6 % |
| `stub_long` | half-wave null | 4.22 GHz | 4.21 GHz | +0.3 % |

The smoothed |S11| curves differ by 1.8 dB rms up to 4 GHz. The sharp half-wave null is the most
reliable figure. The quarter-wave peaks are broad, and where their maximum is read depends on how
the cable ripple is averaged. With 50 MHz averaging instead of 300 MHz the `stub_long` peak is
within 0.9 %, but the `stub_short` peak, broad and near the top of the band, is 6.9 % off, which
fails.

`runs/correlation/antmicro_si.json` holds the full result and `antmicro_si.png` overlays the
curves. Acceptance test #8 runs this comparison.

### What the comparison changed

Running openpcbsi against this board found four faults, all fixed before the results above:
- **Do-not-populate fields.** The board marks unfitted parts with a `DNP` field (KiCad 6) rather
  than the attribute; openpcbsi read only the attribute and would have modelled the stubs as
  shorted.
- **T-junctions.** A stub branching part way along a track was not joined to it, so the first
  model had no stub at all.
- **Launch pads over voids.** The excess capacitance of the SMA pads was taken against solid In1,
  where the board has a void under them (about 2.8 pF instead of the real fraction), which made the
  whole line reflect.
- **Smoothing.** The first feature finder read the highest peak, not the first one.

### Limits

- One board, one fab, one measurement set, by a third party.
- 0.2–6 GHz, through SMA launches and cables that are not de-embedded.
- Outer-layer microstrip only: no stripline, vias or differential pairs.
- Signal integrity only. The DC drop, PDN, thermal and 3D results are checked against closed forms
  and other solvers, not against measurements.

## How it works

openpcbsi reads the board file once into a cached snapshot, with its own file reader on
kicad-monkey: zones are refilled first by `kicad-cli` on a copy, and every polygon (pads of every
shape, mask openings, paste apertures, the outline) is computed by openpcbsi. The reading is checked
against KiCad's own (its `pcbnew` module and its IPC-2581 export) on a corpus of real boards, and the
manufacturing review and sign-off read every board a second time with an independent parser,
KiCadFiles ([docs/dfm.md](docs/dfm.md#reading-the-board)). Boards saved by KiCad 10.99 are read as they
are (checked against KiCad's own reading of a 10.0 copy). Copper is rasterised per layer at
25 µm, and plane questions (reference copper, splits, antipads, edges) are answered on the rasters;
traces stay vector geometry.

Each check uses its own model:
- impedance and crosstalk: a 2D finite-volume field solver (copper beside a line on its own layer as
  coplanar ground or as floating copper, checked against the exact coplanar-stripline and the grounded-CPW
  closed forms);
- DC drop: a resistive network of the copper;
- PDN impedance: a cavity and capacitor network;
- temperature: a 2.5D finite-volume model;
- manufacturing geometry: spacing, gaps and corners measured on a 6.25 µm raster drawn from the
  vector data; holes, mask openings and paste apertures as polygons; the Gerber and drill files read
  back and compared with that geometry;
- reflow rankings: the temperature model with heat capacity, stepped through the oven's zones, and
  a finer window around each chip whose edge follows the board model.

Each finding carries a severity, a stable ID and a position, so waivers survive re-runs and two
layouts can be compared finding by finding.

## License

MIT, see [LICENSE](LICENSE). KiPI is not included; `deps/setup_kipi.sh` fetches it under its own
GPL-3.0 licence. `openpcbsi/regulator_data.py` (regulator reference voltages and switching frequencies) and
`openpcbsi/emc_formulas.py` (cavity modes, skew common mode, loop radiation) are taken from
[kicad-happy](https://github.com/aklofas/kicad-happy) (MIT, © 2025 Andrew Klofas), with its notice in each
file. `openpcbsi/coupons.py` (transmission-line test coupons, `python3 -m openpcbsi.coupons OUT [--fab]`) is
adapted from [FieldForge](https://github.com/0xSufi/fieldforge)'s coupon generator under the Apache License
2.0 ([openpcbsi/licenses/Apache-2.0.txt](openpcbsi/licenses/Apache-2.0.txt)); the file lists its changes.
