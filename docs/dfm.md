# Manufacturing review: rules, rankings, limits and files

`python3 -m openpcbsi dfm BOARD` reviews a layout against what a fabricator and an assembler
publish about their processes, before the files are sent.

```sh
python3 -m openpcbsi dfm board.kicad_pcb                              # JLCPCB profile, everything
python3 -m openpcbsi dfm board.kicad_pcb --fab sierra                 # Sierra Circuits, its default service (a custom quote)
python3 -m openpcbsi dfm board.kicad_pcb --gerbers out/gerbers        # check the files that will be sent
python3 -m openpcbsi dfm board.kicad_pcb --fab myfab.toml -c other.toml --waivers waivers.toml
python3 -m openpcbsi dfm board.kicad_pcb --checks copper,drill,mask   # some groups only
```

Two profiles come with openpcbsi: `jlcpcb` and `sierra` (Sierra Circuits). A fabricator's figures often
depend on the service it is ordered under (Sierra: Web PCB, Turnkey PRO, a custom quote, micro), the
mask colour and the IPC class; the board config says which (`[dfm] service`, `mask_color`, `ipc_class`).

## What it is, and what it is not

It is a review, not a sign-off. It reads the board and the files that will be sent; it cannot see
what the fabricator's CAM does to them, and the report lists what it does not check.

It has two kinds of output and keeps them apart.

- **Rules** judge drawn geometry against a limit that the fabricator publishes, that an industry
  standard gives, or that the board config sets. Only rules give the verdict and the exit code.
- **Rankings** order places on one board by a measurement or a model that no published limit covers
  and that has not been compared with fabricated boards or with an assembler's defect data. A
  ranking never passes, never fails and does not change the exit code. It gets a limit only when the
  board config supplies one with a source that can be checked (`[dfm.judge]`).

Rules apply everywhere on the board. There are no exempt areas: inside a BGA field the figure the
fabricator publishes for BGA fields is used, where it publishes one.

### Verdict and exit code

| Status | Exit | Means |
|--------|------|-------|
| `pass` | 0 | Every rule that ran passed, nothing it relied on was assumed, and the files that will be sent were checked (`--gerbers`). |
| `pass with assumptions` | 4 | Every rule passed, but the verdict rests on something the board config or the files do not state: the covering of the vias in pads, the stencil thickness, the hole-spacing reading, or (without `--gerbers`) that the files plotted now are the ones sent. The report lists them under *Assumed, not stated*; set them in `[dfm]`, state them in the order, or give `--gerbers`. |
| `warn` | 1 | At least one warning, no fail. |
| `fail` | 2 | At least one fail. |
| `could not check` | 3 | The review could not rely on its input or a rule could not measure: the board could not be read, the two independent readings of the board differ, KiCad's plot of the board and the reading differ (see [Reading the board](#reading-the-board)), or a rule's measurement cases fail. A fail still shows as `fail`. |

A rule's own status is `fail`, `could not check`, `warn`, `pass with assumptions`, `pass`, `nothing
to check` or `not run`. No `pass` or `warn` verdict stands on a rule that could not check.

## What a limit measures

Every published value in a profile carries the page it is from, the page's own words, what it
measures, and how certain that reading is. Findings name the limit's origin, and the report's
*Limits used* table shows all of it.

A limit marked `recommended` (the fabricator advises it: "should", "recommended") is listed (`info`),
never a warning or a fail. A limit from a document (a handbook, slides) names the document and its
date; one from a web page names the page.

| Certainty | Means | In a rule |
|-----------|-------|-----------|
| `stated` | The page says what the figure measures. | May fail a board. |
| `interpreted` | The page does not say; the profile had to choose a reading (named in its note). | Warns at most: a fail on it is shown as a warning, marked "reading interpreted". |
| `chosen` | The board owner chose the reading (named in the note). | May fail a board. |
| `confirmed` | The fabricator answered the question (the note says who and when). | May fail a board. |

A value's *use* is `limit` (judged by a rule), `order` (an order option: the order checklist),
`input` (an input to a model or a choice, such as the standard stencil thicknesses) or `record`
(recorded, not judged). A full run lists published limits that no check compared geometry with in
`limits_not_judged` (acceptance test 39 requires the list to be empty).

For JLCPCB, read from its pages on 2026-11-16:

- **Hole-to-hole spacing** (0.2 mm vias, 0.45 mm pad holes): no page says whether it is wall to wall
  or centre to centre. It is judged wall to wall: interpreted. Read centre to centre, the figure could
  never fire, since holes of 0.2 mm or more closer than 0.2 mm centre to centre already overlap. Holes
  that touch or overlap fail as such (geometry). A board config may read it centre to centre
  (`[dfm] hole_spacing = "centre"`); that is then an assumption of the verdict and an item of the
  order checklist.
- **The smallest SMD pad** ("Minimum SMD pad: 0.25mm × 0.25mm") is read as too small in both
  directions: interpreted.
- **Filled vias**: the capability page says "Compatible with via diameters from 0.15 to 0.55 mm"; the
  via-covering article says "Plugged and epoxy-filled vias holes should not be larger than 0.5 mm".
  The drill is judged, 0.15 to 0.5 mm, and the conflict is recorded.
- **Castellated holes**: 0.5 mm diameter and 0.5 mm edge to edge from the capability page; the
  castellated-PCB guide's 0.6 mm is recorded as conflicting.
- **The reflow temperature** ("Reflow temperature: 240+/-5 °C") is read as the peak: interpreted.
- **Copper weight**: limits that depend on it are chosen per layer from that layer's own copper in
  the stackup. JLCPCB has no row for inner layers or for 0.5 oz (its default inner copper); the 1 oz
  row is used there, the strict side, and the report says so.
- **Aspect ratio**: JLCPCB's 16:1 is from its HDI page; no other page gives one, so it is used for every
  board: interpreted.

For Sierra Circuits, from its pages and three documents read on 2026-11-30 (see [The Sierra profile](#the-sierra-profile)):

- **Track width and spacing, custom service**: the DFM handbook's table is by *start* copper, outer and
  inner layers. The finished outer copper is read as start copper plus the 0.5 oz Sierra plates ("We
  start with ½ oz foil and plate up to 1 oz", its Turnkey PRO page): interpreted, so the outer rows warn
  at most. Inner layers are not plated: their rows are stated.
- **Mask dam**: the Web PCB page gives "3 mil ... -4 mil for green"; the 4 mil end is used (interpreted).
  The DFM handbook gives 4 mil for green and red and 5 mil for the other colours, and also "As an
  absolute minimum ... 2 mils" (recorded as conflicting).
- **Hole to hole**: 7 mil wall to wall (the handbook's list of order holds says how it is measured); its
  drilling table's "Drill to drill clearance 6 mils" is recorded as conflicting.
- **Aspect ratio**: the handbook calls 10:1 "ideal" for through holes: interpreted. Microvias: 0.75:1.
- **Mask opening**: the handbook says 1:1 openings "would be edited to suit the manufacturing process"
  and gives a preferred opening per side by colour (green 1.25 mil): read as the opening Sierra's CAM
  gives each pad (interpreted), the expansion the web at the fabricator's own expansion is computed at.

## Rules

| Check | Group (`--checks`) | Judges | Limit from |
|-------|--------------------|--------|------------|
| `service` (MF22) | `service` | The board against the service it is ordered under: layer count (and the counts a service builds), board size, area and smallest size, blind and buried vias, the IPC class, the number of through-hole parts, one pitch and one ball size per BGA. A board outside it needs another service (the order checklist says so). | published |
| `rule_audit` (MF19) | `audit` | Each of KiCad's board-setup rules against every profile figure of the same measurand (KiCad's one hole clearance against the via, plated-hole, inner-layer and NPTH figures; its clearance against track-to-track and pad-to-track), the custom rules of the `.kicad_dru` that relax one of them, DRC tests set to ignore, rules not set. A rule is "as strict" only for the figures it meets, and the verdict names the rest. A custom rule limited to the courtyards of BGA fields (`insideCourtyard('U1')`) is compared with the fabricator's BGA figures; any other condition is not read, and the finding says the rule was compared as if it applied everywhere. Since one KiCad number cannot hold every figure, a looser rule is listed (`info`) when the `dfm` check that measures the same figure runs in this review, and is a warning only when it does not. SMD pad-to-pad and the non-plated hole minimum have no KiCad board-setup rule that could hold them without forbidding other features; `mask_web` and `fab_drill` measure them. | profile |
| `output_match` (MF20) | `output` | The files that are sent against the geometry the other checks worked on (see [The files](#the-files)), and the IPC-D-356 netlist among them against the board's nets. | the files |
| `fab_track` (MF3) | `copper` | Track width per layer, at the row of that layer's copper weight; the BGA figure inside BGA fields. | published |
| `fab_space` (MF12) | `copper` | The gap between copper of different nets, measured: track to track and pad to track, per layer's copper weight, with the BGA figures inside BGA fields. A gap within the measuring slack of the limit is `marginal` (a warning; see [How the measurements are made](#how-the-measurements-are-made-and-how-exact-they-are)). | published |
| `same_net_gap` (MF2) | `copper` | Gaps in copper of one net narrower than the same-net track spacing. Warns where a track bounds the gap; a gap between pads or pour copper only is information, since the published figure is for tracks. In a BGA fan-out the fabricator's BGA spacing applies (JLCPCB: "3 mil is acceptable in BGA fan-outs"). | published |
| `fab_drill` (MF13) | `drill` | Via hole, via pad and via ring; through-hole annular ring (fail below the absolute minimum, warn below the recommended); non-plated hole, largest drill, plated slot width; castellated holes (diameter, spacing); hole to hole and holes that cut into each other; hole to copper of another net on every layer the hole passes (inner layers by their own figure), and copper to the board edge (castellated pads excepted), both measured exactly; hole wall to the board edge; the aspect ratio of plated through holes (board thickness over drill) and of blind and micro vias (the dielectric they cross over their drill); holes per square inch of board; back-drilled vias (KiCad 10's back drill): the back drill, drill plus the fabricator's oversize, to copper of other nets on the layers it cuts; board thickness against the minimum, the maximum and the thicknesses a service builds. Hole-to-hole spacing is wall to wall. Slots are slots: an oval hole is a stadium, so its ends are judged. Annular rings use each copper layer's own pad (padstacks). | published |
| `mask_web` (MF4) | `mask` | Pad spacing; the mask web as drawn (fail below the minimum, warn where openings merge); the web that would remain at the expansion the fabricator says it plots; pads of one net with no web between them (warn between parts); the smallest SMD pad, measured from its copper (a custom pad's anchor is not its size). | published |
| `mask_exposed` (MF5) | `mask` | Copper of another net inside a pad's opening as drawn (fail), or closer to it than the opening-to-track clearance (warn). | published |
| `via_pad` (MF14) | `mask` | A via in an SMD pad: when filled and capped, its drill against the process range; otherwise a fail. An untented via with no mask web to a pad; plugged-via rules. Under a service that does not tent vias (Sierra's Web PCB and Turnkey PRO), every via KiCad tents is judged open. Each via is judged by its own covering: as the design marks it (KiCad 10 stores filling, capping and plugging per via, and as board defaults), else `[dfm] via_cover` for every unmarked via, else the fabricator's default for the layer count, applied only to the vias in pads (JLCPCB fills the vias the order names) while every other via is judged as KiCad tents it. An assumed covering of vias in pads makes the verdict at best `pass with assumptions`, and the order checklist asks to name them. | published |
| `paste` (MF15) | `paste` | Every paste aperture, from its own polygon (margins applied, custom apertures as drawn): area ratio and aspect ratio at the stencil thickness (IPC-7525: at least 0.66 and 1.5; the aperture's width is the largest disc that fits in it); the aperture against the stencil's minimum; an SMD part with no paste. A predicted stencil is judged at every thickness of the guide's recommended range (see [Stencil thickness](#stencil-thickness)). Also reports which standard thicknesses print every aperture. | standard, published |
| `footprint` (MF16) | `parts` | Two-pad chip land patterns: fails when the pads are further apart than the chip's EIA body is long, so the part cannot reach both pads. The chip table holds nominal lengths with no sourced tolerance, so the nominal length is the limit and the finding says so. Where the assembler publishes the land pattern it follows (Sierra: L, W, D, A per EIA size), pads closer than its gap are listed. Nothing else about the land pattern is judged; the toe of the pads beyond the body and the ratio of the pad areas are listed in the `chips` ranking. | EIA body size; published (recommended) |
| `part_edge` (MF24) | `parts` | Parts near the board edge. A published minimum (JLCPCB: component body to edge, 2.5 mm) is a rule, met by edge rails when the service requires them or the config says the board has them (`[dfm] edge_rails`); a recommended table (Sierra: by part size) is listed. | published |
| `silk` (MF23) | `silk` | The silkscreen: line width, text height, distance to pads' mask openings (on a 25 um raster), silk over drilled holes. Silk does not change what the board does and the fabricator clips it at openings: its findings warn, one per kind and layer, naming the parts. | published |
| `part_spacing` (MF17) | `parts` | The distance between neighbouring parts, outline to outline (pads and the body drawn on the fabrication layer), as the assembler's measurement diagram shows, against its table by package class. A part's class comes from its EIA size, KiCad's library (`Package_DFN_QFN`, `Package_QFP`, ...), its name, then its pads; a part of no class is listed with the reason, not judged. The table is a recommendation, not a limit: parts closer than it are listed (`info`), never a warning or a fail. Where the assembler publishes them (Sierra): courtyards closer than its clearance by part class (0.15 mm below 0603, 0.25 mm, 0.5 mm for connectors, crystals and cans, 1.0 mm for BGAs); chips closer than its table by orientation (in line pad to pad, at right angles, side by side body to body); through-hole connectors (vertical, horizontal, to other through-hole parts; SMT connectors to plated holes); SMD pads near another item's hole wall or annular ring. All listed, never judged. | published (recommended) |
| `assembly` (MF18) | `parts` | Smallest package, pin and ball pitch, parts on both sides, fiducials, for the assembly service chosen. A side with SMD parts and no fiducial is an item of the order checklist when the service requires edge rails (they carry the fiducials), and a warning otherwise. Each fiducial: its diameter, its mask opening against the copper, its distance (with its opening) to the board edge; their number per side; two local fiducials at fine-pitch quad packages; leadless packages one above the other on the two sides. | published |

### Order checklist

The report lists what the order must state for the verdict to hold, since the fabricator otherwise
chooses: the via covering (with the number of vias in pads and the fabricator's own words on saying
which to fill), the stencil thickness, the files to send (those checked with `--gerbers`, or those
plotted by the run), the hole-spacing reading when the board config chose centre to centre, edge
rails for the assembly service, the solder-mask colour; the service and IPC class (and whether the
board fits it), vias a service will not tent, DNP parts that carry paste apertures (Sierra asks for none),
the controlled-impedance tolerance of the service; and what the fabricator asks to receive, from the
profile's `[published.order]` (Sierra: an IPC-D-356 netlist, the stack-up, a drill chart with tolerances
and the via-in-pad holes, a note on the non-plated holes, net ties, an assembly drawing, an impedance
table, fab notes).

### Stencil thickness

The paste rules depend on the stencil thickness, and the fabricator chooses it unless the order
states one. JLCPCB's ordering page: "You can either select a thickness by yourself, or you can just
let JLCPCB engineer to select the appropriate thickness for you based on your Gerber file features."

- With `[dfm] stencil_mm` set, the paste rules judge at that thickness.
- Without it, the review predicts the fabricator's choice from the profile's `[guidance.stencil]`
  table. For JLCPCB that is its article "How to choose a solder paste stencil": per package type and
  pitch, a recommended range and a commonly used thickness. The board's finest-pitch part decides, as
  JLCPCB's stencil design guide says ("Give most of your attention to the board's smallest pitch
  component"). The report names the part and the table row.
- Since the fabricator may choose any thickness of that row's recommended range, the apertures are
  judged at the commonly used one and at every standard thickness within the range (for 0.5 mm-pitch
  ICs: 0.12, 0.13 and 0.15 mm). An aperture that prints at the commonly used thickness but not at a
  thicker one in the range is a warning, naming the thickest stencil that prints it.
- A predicted thickness is an assumption: the verdict is at best `pass with assumptions`, and the
  order checklist asks for that thickness. Setting `stencil_mm` removes the assumption.
- A part the table does not cover (01005 chips, pitches finer than its rows) leaves the thickness
  unknown: the paste check is `could not check` until `stencil_mm` is set.

The guide is a JLCPCB article, not its capability page, so its figures are marked as guidance. Its
pages disagree in places: the article lists 0.13 mm among the standard thicknesses, which the
capability and ordering pages do not (a predicted stencil is judged at 0.13 mm too), and its quick
answer gives 0.10 mm for every pitch up to 0.5 mm while its table gives 0.12 mm for 0.5 mm-pitch ICs.
The table is used.

### How the measurements are made, and how exact they are

- **Pads** are measured from their polygons. A custom pad's anchor (often 0.2 mm) is kept as
  `anchor` and no check reads it; paste-only and mask-only pads are measured from their own openings.
  The copper ring of a non-plated hole (a mounting pad) is copper like any other; a bare hole has none.
  A padstack pad has a polygon per copper layer.
- **What is copper.** Tracks, arcs, vias, pads and zone fills, and also graphics and text on copper
  layers (board and footprint level: lines, arcs, circles, rectangles, polygons, curves, text in
  KiCad's stroke font or an outline font). Copper without a net (fiducials, mounting pads, a stub, a
  logo, text) gets a label of its own; items without a net that touch share one, so they are not
  judged against each other. Knockout text and text boxes on copper are not read by the file reader:
  the review stops with a message (OPENPCBSI_READER=pcbnew reads them).
- **Rasters.** Copper is drawn per layer at 25 µm with one label per net. Candidate places are found
  there (wider than any reading error of the raster) and measured again on the vector data.
- **Spacing (MF12)** is measured exactly on the vector data, as below: every pair of copper items of
  different nets in a candidate tile, a track against an arc to the arc itself. Two tracks drawn
  0.090 mm apart pass a 0.09 mm limit; 0.088 mm fails as 0.088 mm.
- **Spacing, hole to copper and copper to the edge** are measured exactly, on the vector data: the hole as its
  circle or a slot's stadium; a straight track as its centre line and half width; an arc track as its
  arc (each chord carries the arc's circle); a via as its circle; a standard pad (round, oval,
  rectangle, rounded rectangle, trapezoid) as an exact core and radius, with no arc approximation; a
  zone fill as the polygon KiCad wrote; a graphic or text stroke as a stroke, a filled shape as its
  polygon. A limit is met when the distance is within 10 nm of it: KiCad
  stores whole nanometres, and copper drawn at a limit can sit a few nanometres short from rounding.
  Some things are not exact and carry a stated bound instead: a custom pad or a chamfered pad with
  round corners (its polygon lies up to 2 µm inside the true shape), text read through KiCad's
  polygons (pcbnew reader; 2 µm), two arcs against each other (both sagittas), and an arc of the board
  outline (each chord lies its sagitta inside, well under 1 µm). Only where the limit falls inside such a bound
  is the place `marginal`. On the pilot board, the 2,928 vias that sat in the old 3.3 µm band measure
  0.2005 mm against 0.2 mm (KiCad's zone filler keeps about 0.5 µm beyond the clearance) and pass.
- **Same-net gaps (MF2).** A ball of radius 0.125 mm is rolled through the space between copper;
  what it cannot reach, where every wall is copper of one net, is a pocket. A pocket of constant
  width is a gap. The radius is a measuring scale, not a property of a process.

A rule that passes means: the geometry meets the limit, to 10 nm where the measurement is exact and
by the stated bound where it is not.

### The files

With `--gerbers DIR` the files in that folder are read: these should be the files that are sent.
Files plotted from the auxiliary origin (KiCad's "use drill/place file origin") are moved back by one
shift for all layers and the drill files: estimated from the first copper layer's image, then made
exact from the median offset of that layer's flashes from the board's pad and via centres (kept as
estimated unless three or more agree to 1 µm). A single layer moved against the others still differs.
The comparison works on the zone fill as refilled; files plotted from a stored fill that is out of
date differ on the pours.

- **Feature by feature**, to 1 µm: every straight track as a draw with the same ends and width,
  every pad and via as a flash at its centre with its size, every paste aperture as a flash with the
  size of the board's aperture. Arc tracks and custom pads, which plotter and reader cut into other
  chords or regions, are left to the image comparison.
- **Images**, at 25 µm, for everything else on copper, mask and paste: differences wider than two
  pixels.
- **Holes** from the drill files, by position and size.
- **Outline**: every draw of the Edge.Cuts file on the board outline, and its length the outline's.
- **Placement** (a `pos` file among the files): fitted parts, positions to 2 µm, sides, and rotation
  to 0.01° (KiCad's placement file gives each part its footprint's own angle on both sides; checked on
  the reference corpus).
- **IPC-D-356 netlist** (a `.d356`, `.ipc` or `.356` file among the files; the run also plots one with
  `kicad-cli pcb export ipcd356`): every pad record on the net the board gives that pad, net names read
  through the file's `NNAME` aliases (the writer puts `?` for characters the format cannot hold). A pad on
  another net fails: the fabricator's netlist test would check the wrong connections.
- **BOM** (a CSV with a Reference or Designator column among the files): the board's fitted parts,
  DNP and BOM-excluded footprints respected, and each part's value and footprint (values compared in
  one spelling: case, spaces, ohm and micro signs do not matter). A different value or footprint
  fails: it orders another part.

The board is also always plotted by `kicad-cli` into `dfm/fab_files/` (zones refilled first, as the
reader's copy was; with `OPENPCBSI_NO_REFILL=1` the stored fill is plotted, as it is read) and
compared the same way. openpcbsi empties that folder only when it made it (a `.openpcbsi-plot` file
marks it); a folder of that name holding other files is refused, never cleared. That
is KiCad's own rendering of every pad (custom primitives, padstacks), mask and paste opening and the
outline, against what the reader read: the run-time check of the reader on everything the KiCadFiles
cross-check does not read. A difference there means the checks may have worked on wrong geometry: the
check, and the review, are `could not check`. Without `--gerbers`, the plotted files stand in for the
ones sent: the verdict is at best `pass with assumptions`, and the order checklist says to send those
files. A construct the reader does not draw (an aperture with a hole, step-and-repeat) is named and
that file is not compared in part.

### What has been compared with something independent

- **The board reading** against KiCad's own (acceptance tests 50 and 51): see
  [Reading the board](#reading-the-board).
- **Spacing against KiCad's own DRC** (test 46). On Antmicro's SI test board and, when it is given,
  any other board, every clearance is set to one figure and KiCad's DRC is run with all track errors
  reported. Every net pair KiCad reports clearly below the limit must be measured below it, nothing
  may be reported here that KiCad lacks, and the gaps must agree. On an 8-layer FPGA board at 0.13 mm:
  107 net pairs reported by both, gaps within 4 µm.
- **The files against the board** compare two independent paths: KiCad's plotter and this tool's own
  reading of the board. Test 45 plants file faults the images cannot see: tracks plotted 40 µm narrow,
  a layer moved by 10 µm, a missing paste aperture, a cut outline, a moved part, a BOM missing a part.
- **Every pad shape against KiCad** (test 53): on a generated board with padstacks (front/inner/back
  and per layer), turned oval, rounded, trapezoid and chamfered pads, a custom pad, paste-only and
  mask-only pads, arc tracks and filled, capped and plugged vias, the file reader equals pcbnew's
  reading in every field, every vertex of KiCad's own pad polygons lies within 1 nm of the exact pad
  shapes, and KiCad's plot agrees with the reading.
- **At the limit** (test 54): copper exactly at the hole-to-copper limit passes and 0.5 µm inside it
  fails, for a straight track, an arc track, a turned rounded pad's corner and a plated slot.
- **The pilot board's known answers** (test 51): a custom pad is judged by its copper, paste
  apertures by their own outline, 0.3 mm vias in pads against the drill range, part spacing outline to
  outline.
- The other rules are tested on generated boards with one planted defect each and the same board
  without it (tests 37 to 49, 72 to 77). That shows each check finds what it was written to find, and no more.
- **Services** (test 72): the same board under Sierra's web, custom, Turnkey PRO and micro services gets
  each service's published figures, every published limit is judged, and a board the web service does
  not build (too small, a blind via, 21 through-hole parts, class 3) fails it while the custom service takes it.
- **Documents** (test 78): fab-check finds a quote on its cited page of a local copy, reports one cited to
  the wrong page, leaves quotes unverified without a copy and refuses another edition.

## Reading the board

The board is read from the file by openpcbsi's file reader, on kicad-monkey (pinned in
`deps/parsers.lock`). Zones are refilled first by `kicad-cli pcb drc --refill-zones --save-board` on a
copy in the cache; the board file itself is never written. Every polygon (pads of every shape,
custom pads with all their primitives, mask openings and paste apertures with their margins, the
board outline) is computed by openpcbsi. Padstacks (KiCad 9 and later: a pad whose shape differs per
copper layer, front/inner/back or per layer) are read per layer; a padstack feature the reader does
not model (another mode, a per-layer offset) stops the review (exit 3) instead of being guessed. Each
standard pad also carries its exact shape (a core and a radius) for the exact measurements, and each
via its filling, capping and plugging.

Where kicad-monkey draws a board otherwise than KiCad, openpcbsi's reader draws it as KiCad does, each
case found on the reference corpus and checked against pcbnew's reading and KiCad's plot:

- **Text.** Variables (`${REVISION}`, `${REFERENCE}`, the title block, the project's text variables) are
  resolved before the text is drawn; a text of several lines is laid out line by line (KiCad's pitch is
  1.61 x the height, the block placed by its first line, middle or last line; a trailing line break adds
  no line); left- and right-justified
  text is moved inwards by its pen width / 1.52; top- and bottom-aligned text by 0.0457 x height -
  0.0515 x pen and -(0.1243 x height + 0.0515 x pen); the pen is clamped to a quarter of the text size.
- **Pads.** A rounded rectangle with chamfered corners is built corner by corner: the corners listed as
  chamfered are chamfered (square at a chamfer of 0), only the others rounded (net-tie pads).
- **Vias.** A via whose unused layers are removed keeps its pad on a layer where a pad of its own net
  overlaps the via's pad (kicad-monkey looks at the hole only).
- **Mask and paste.** A zone on mask or paste layers (often a copper zone on several layers) opens the
  mask or adds paste there; graphics and text on those layers are read as copper graphics are.

For the review, the board is read a second time by an independent parser, KiCadFiles, and the two
readings are compared on the fields KiCadFiles reads: nets, tracks and arcs, via position, size, drill
and net, footprint placement and value, pad number, type, net, size, drill and position, and zone fill
area per net and layer. KiCadFiles turns KiCad 10's name-only nets into net 0; for KiCad 10 files the
net names of its items are read from the file text by openpcbsi instead (`net_names_from` in the
report). It does not read pad and via copper layers, custom-pad primitives, mask and paste openings,
the outline, dielectric plies or footprint attributes; those are checked at run time against KiCad's
own plot of the board instead (see [The files](#the-files)). A difference makes the review `could not
check` (exit 3) and blocks `signoff`. `--no-cross-check` skips the second reading.

Both readers are compared with KiCad's own reading (the pcbnew snapshot) and KiCad's IPC-2581 export
on a reference corpus of real boards (acceptance test 50, the boards listed in `tests/corpus.toml`):
the pilot board; the AU7P card as Backplane laid it out (a KiCad 10.99 file, recorded from the 10.0
copy Backplane's own kicad-cli writes); Antmicro's SI test board and six more of Antmicro's open boards
(a Kintex-7 410T development board, an LPDDR4 test board, the Jetson Orin baseboard, an OCuLink 10GbE
adapter, an SDI fiber adapter, a CM4 baseboard), fetched at pinned commits; and five of KiCad's demo
boards, among them boards with 71, 39 and 16 custom pads. The readings include the silkscreen. KiCad's
pcbnew reader remains available (`OPENPCBSI_READER=pcbnew`) while KiCad ships it.

The boards known to have been built (Antmicro's) are also reviewed (acceptance test 80, slow): a review
of a built, working board must not report what such a board cannot have (holes that cut into each
other, another net's copper inside a pad opening, a chip that cannot reach its pads, a reading that
differs from KiCad's plot or netlist). What else it reports is listed for review: a fabricator's limit
stricter than what was built, or a false alarm of a check.

## Rankings

| Ranking | Group | Orders | Basis |
|---------|-------|--------|-------|
| `acid_trap` (MF1) | `copper` | Corners in copper of one net with an opening angle below 90° (less a measurement margin), thinnest track first. | The drafting rule of thumb about acute angles. No fabricator in the profile publishes a limit for it, and nothing here models etching. |
| `copper` (MF21) | `copper` | Copper share of each layer and the difference between each pair of layers about the centre of the stack. | No published limit. |
| `copper_density` (MF26) | `copper` | Local copper share of each layer (in a 10 mm window), its largest copper-free circle, plated features of the outer layers in sparse copper (impedance-controlled and fast nets first), the local difference of each pair of layers, copper without a net beside impedance-controlled and fast nets with a bound on the impedance change, and where copper thieving could go, with a draft fabrication note. | No published limit for plating or etch uniformity. |
| `thermal_relief` (MF25) | `parts` | How each pad joins a pour of its own net: solid, or the number and width of its thermal spokes (measured on the zone fill in a band 80 um wide outside the pad), through-hole pads joined solid first. | No published limit; the fabricator's advice (Sierra: four spokes, 1/3 to 1/2 of the pad) is shown, not judged. |
| `reflow` (MF7) | `reflow` | Parts by how far their modelled peak temperature lies from the board's median, with its sensitivity to the model's parameters. | Thermal model, below. |
| `chips` (MF8) | `chips` | Two-terminal chips by the modelled time between their two joints reaching liquidus, with its sensitivity, and the land geometry. | Thermal model, below. |

**Copper density and thieving (MF26).** Copper thieving is copper with no signal, usually floating
dots or squares, added to empty areas so that a layer plates and etches evenly: in electroplating the
current crowds onto isolated features of an outer layer, which plate thicker (and an outer-layer
controlled line with them) than copper in dense areas; large empty inner areas etch and fill with resin
unevenly; a layer much heavier than its mirror bends the board. The copper is read on a 0.1 mm grid.

- *Local share*: the copper in a `window_mm` window around each point, over the part of the window on
  the board (so the edge does not read as empty): minimum, 5th percentile, median, maximum, and the
  share of the board below `list_below_pct`.
- *Largest empty circle*: the distance transform of the copper-free board area; its radius and centre.
- *Sparse plated features*: on the outer layers, every net's lowest local share along its tracks
  (sampled every cell), vias and pads; nets below `list_below_pct`, impedance-controlled (a class with
  `z_se` or `z_diff`) and fast (`nyquist_ghz` at or above `[em] fast_ghz`) nets first.
- *Pair balance*: the largest local difference between each layer and its mirror about the centre,
  and the share of the board where it exceeds `pair_list_above_pct`.
- *Copper without a net* (`<no net>` copper: thieving, logos, floating pours, mounting pads) within
  `report_within_mm` of an impedance-controlled or fast net on the same layer: the gap, the island's
  size, and the 2D solver's Z0 of the nearest track alone, beside a floating strip as wide as the island
  (up to `strip_max_mm`) along the whole line, and beside the same strip grounded. A floating conductor
  is reduced exactly in the quasi-static limit (the Schur complement of the capacitance matrix), so the
  strip figure bounds the change a row of dots at that distance can make. Differences below about
  0.1 % are within the solver's resolution (the two solves use different grids).
- *Open for thieving*: board area with no copper, at least `clear_mm` from copper and hole walls,
  `edge_mm` (at least the fabricator's copper-to-edge figure) from the edge, `keepout_h` dielectric
  heights to the layer's reference (at least `keepout_min_mm`) from impedance-controlled and fast nets,
  and outside rule areas on the layer. The lowest local share is recomputed with that area filled by
  the proposed pattern (`dot_mm` squares at `dot_mm + gap_mm` pitch), and a draft fabrication note
  names the layers with at least `note_min_mm2` of open area. One image per layer shows the local share
  and the open area.

`[dfm.judge]` keys: `local_copper_min_pct`, `pair_difference_max_pct`, `thieving_dz_pct`.

**Acute corners.** With E the distance from a wedge's tip to the nearest ball centre, the opening
angle is 2 asin(r / E), which does not depend on r. A corner formed by a track is listed with the
track's width, since a thin track has the least copper to lose; corners between pads and pour copper
only are counted and not listed. There is no flush-time or capillary model.

**Reflow (MF7).** The 2.5-D finite-volume model of the thermal check with heat capacity: laminate,
copper, and each part as a lump on the cells under it. Both faces and the sides of each part exchange
heat with the oven air through a film coefficient; each point of the board enters a zone when the
belt carries it there. The spike zones are shifted until the median peak over the parts is the
assembler's stated reflow temperature, so the absolute peak is an input and only the differences
between parts are a result. The run is repeated with the film coefficient at 0.6 and 1.6 times and the
estimated bodies at 0.5 and 2 times; each part's difference from the median is given with its spread
over those runs. That spread is the result's sensitivity to those parameters, not an error bar: the
runs share one model form.

Only soldered parts are modelled. Fiducials, test points, mounting holes, board-only and BOM-excluded
footprints and footprints with no paste are left out and listed. A part's body is the first of:

1. its `[reflow.parts]` entry in the board config, or a Mass or Height field;
2. the chip table (EIA chips);
3. its 3D model: `kicad-cli pcb export glb` places every footprint's model on the board, and the
   part's height, the area it covers and the volume its surfaces enclose are read from it (the heat
   capacity is that volume at 2.0 J/cm³K, between moulded epoxy and copper; the row is `from_model`);
4. for a part of a package class (BGA, QFN, QFP, SOP, SOT) with none of these: the outline drawn on
   its fabrication layer (else its courtyard) times a typical seated height for its class (BGA 1.8 mm,
   QFN 0.9, QFP and SOP 1.6, SOT 1.1), as moulded epoxy, marked `estimated`.

A part with none of these (a connector whose model file is missing, say) is left out of the model and
listed with what to give for it: no body is guessed for it. The run is repeated with every model or
estimated body at 0.5 and 2 times, so a row's range shows how much its body matters.

**Chips (MF8).** A window around each chip: its own copper layer at 50 µm, the others at 200 µm, the
chip as two nodes heated over their own surface and joined to the pads through the unmelted paste and
to each other through the body. The window's edge takes its values from the board model, so planes
do not end at the window. One number per chip, *dt*, the time between its two joints reaching
liquidus:

- the difference of the two joints' lag times, τ = (K + H)⁻¹ C 1 (in a slow ramp the two joints reach
  liquidus that far apart), solved for every chip;
- plus the belt term: the belt carries one pad into each zone before the other, by their distance
  along the belt over its speed. It is added for the direction the board travels, `[reflow] travel`.
  When that is not stated, *dt* excludes it and the range covers all four directions.

The range is over the paste conductance (0.5 and 2 times), the film coefficient (0.6 and 1.6 times), a
window twice as large, and the belt term. For the first `detail` layouts the same window is also
marched through the oven profile: a check of *dt* (two computations of one quantity), not a second
figure. Where the two disagree by more than the parameter sensitivity the row is marked not resolved,
its range is widened to cover both, and the disagreement is reported as a model problem. Chips with
the same layout and nearly the same result share a row.

Each row also carries its *rank range*: the ranks it could hold given its range and the others'.
Rows whose ranges overlap are not ordered by this ranking; the summary says how many of the first
rows have a rank of their own. The summary also gives how far each listed geometry feature alone
explains the order (the concordance of a plane via at one pad only, the ratio of the copper leaving
the pads, and the toe, with *dt*: 0.5 none, 1 all of it). Where a simple feature explains most of it,
the model adds little beyond that feature. Timing is one input to tombstoning. The wetting
forces (pad geometry, paste volume and offset, placement, alloy) are not modelled; the toe of the pads
beyond the body and the ratio of the pad areas are listed beside the timing, with the copper leaving
each pad, whether it sits in a pour, and vias in or near it.

**What the models leave out.** Latent heat, flux, shadowing by tall parts, the non-uniform film
coefficient of real ovens, infrared heating, the temperature inside a part (a part is as warm as the
board under it, so the centre of a BGA cannot lag its corners), panels, and the second pass of a
double-sided board. The oven profile is generic.

**Solver cases.** `python3 -m openpcbsi validate` runs closed-form cases: step response and ramp lag
of a uniform board, the lag time, the two-resolution window against the lumped value; for the
measurements, the angle of drawn wedges, the width of a drawn slot and the gap between two nets
drawn at five angles. They show that the code solves its equations, not that the equations describe
an oven.

### Giving a ranking a limit, and scoring it

```toml
[dfm.judge]
source = { kind = "observed", file = "defects.toml", sha256 = "3f2a..." }   # required, and checked
joint_dt_s = 0.5          # chips whose joints melt further apart warn
reflow_cold_c = 8.0       # parts peaking more than this below the median warn
acute_deg = 60.0          # corners sharper than this ...
acute_track_mm = 0.15     # ... on a track this thin or thinner warn
local_copper_min_pct = 15.0     # a layer whose local copper share falls below this warns (MF26)
pair_difference_max_pct = 40.0  # a pair of layers whose local copper differs by more warns (MF26)
thieving_dz_pct = 2.0           # copper without a net that can move a controlled net's Z0 more warns (MF26)
```

The source must be a table that can be checked: `kind = "observed"` names the `--observed` file and
its SHA-256 (verified), `kind = "assembler"` needs a `document` and a `date`, `kind = "standard"` a
`document`. A free-text source is refused (exit 3). Findings from these limits carry the source as
their basis and count in the exit code.

`--observed defects.toml` scores the rankings against defects seen on built boards:

```toml
boards_built = 40          # required: how many boards were assembled

[[defect]]
ref = "C12"
kind = "tombstone"
count = 3                  # on how many of the boards (default 1)
```

Each part's defect rate is its count over `boards_built` (listed in the report). For each ranking it
reports the share of (defective, sound) pairs it puts in the right order, each defective part
weighted by its rate (0.5 is chance, 1 is perfect; a part that failed on 30 of 50 boards counts thirty
times one that failed once), with its bootstrap 95 % interval and the counts it rests on. A count
above `boards_built` is refused. With fewer than 5 defective parts it reports "insufficient data"
instead of a score. That is the evidence a limit in `[dfm.judge]` should rest on.

## Not checked

- What the fabricator's CAM does to the files: etch compensation, changes to mask openings,
  panelisation.
- The etched cross-section and the finished track width (the published tolerance is recorded).
- Copper balance, warpage and plating uniformity against a limit (none is published as a design
  rule; the copper shares, the local density and the areas open for thieving are listed).
- Part height, shadowing in reflow, the second pass of a double-sided board.
- A land pattern against its part's data sheet. Only two-pad chips are judged, and only on whether
  their EIA body can reach both pads.
- Stencil aperture shapes and paste volume beyond the IPC-7525 ratios.
- Test access, panel rails and tooling holes; silkscreen legibility beyond line width, text height and
  the distance to openings.

## Fabricator profile

A TOML file. [openpcbsi/fabs/jlcpcb.toml](../openpcbsi/fabs/jlcpcb.toml) is the exemplar, from
JLCPCB's capability, assembly, stencil, via-covering and part-spacing pages on the date in the file.
`--fab NAME` reads `openpcbsi/fabs/NAME.toml`; `--fab FILE` reads a file.

| Section | Holds | Used by |
|---------|-------|---------|
| `[fab.pages]` | The pages the figures are from, by a short key. | Every published value names its page. |
| `[fab.documents]` | Documents the figures are from (a handbook, slides): title, date, file name and SHA-256. A quote from one gives `doc_page`, the PDF's page. | `fab-check` reads a local copy. |
| `[published]` | The fabricator's own limits, each as `{ value, page, quote, measurand, certainty, use, note, conflict, recommended }`; an entry may branch by service, mask colour or IPC class (below). Tables (`track`, `pth_ring`, `board_size`) have rows; `part_spacing`, `chip_spacing`, `land_pattern`, `courtyard_gap`, `part_to_edge`, `connector_spacing` are tables with one page and quote; `[published.order]` lists what the order must carry. | Rules, the order checklist. |
| `[standard]` | Figures of an industry standard (IPC-7525 stencil ratios). | Rules. |
| `[guidance]` | The fabricator's design articles: the stencil thickness per package and pitch. | Predictions, never limits. |
| `[assumed]` | Typical figures neither states: film coefficient, etch factor, oven type. | Rankings only. No rule reads them. |
| `[notes]` | What the pages do not publish. | The report. |

**Branches.** An entry that differs by service, mask colour or IPC class is a table of branches, each a
full entry with its own page and quote:

```toml
[published.clearance.inner_via_hole_to_copper_mm.web]
value = 0.3302
page = "web"
quote = "Minimum Inner Layer Drill-to-Copper Spacing: 13 mil (0.013 in/0.3302 mm)"
measurand = "hole_wall_to_copper"
[published.clearance.inner_via_hole_to_copper_mm.default]
value = 0.2032
page = "dfm_hb"
doc_page = 81
quote = "Drill to copper Min. 8 mils (0.008\")"
measurand = "hole_wall_to_copper"
```

The branch taken is the one named for the board's service (`[dfm] service`, else `[fab]
default_service`), its mask colour or its class (`class2`, `class3`); else `default`, `other` or
`others`; else the fabricator publishes no figure for the board (a note says so). Rows filter instead:
`services = [...]`, `side = "outer"|"inner"`, `ipc_class = [...]`; `copper = "start"` marks rows by start
copper, found from the finished copper less `[published.copper] outer_plating_oz` on the outer layers;
a row without `oz` holds for any copper weight.

`openpcbsi.fab.lint(profile)` lists published values that lack a page, the page's words or a
measurand, a document quote without its page, branches that are not a service, colour, class or
default, and readings marked interpreted or chosen without a note; acceptance tests 39 and 72 require
the two profiles to have none.

**Is the profile still current?** `python3 -m openpcbsi fab-check [PROFILE]` reads every page the
profile cites and looks for every quoted figure on it: word for word, or a "label: value" table row
with the value beside its label, or each part of a quote the profile joined from several places. It
lists the quotes it cannot find (exit 1): those figures must be checked by hand and the profile
updated. A document is read from a local copy, found in the folders of `OPENPCBSI_FAB_DOCS` (a folder,
or a list separated by `:`), its SHA-256 checked (another edition is refused) and each quote looked for
on its cited page (`pdftotext`). Without a copy its quotes are listed as not verified, not as missing:
documents are copyright and are not in the repository. `[fab] retrieved` is when the figures were read
and `verified` when `fab-check` last found them all; the review warns (MF19) when the later of the two is
more than 180 days old. On 2026-11-30 all 97 quotes of the JLCPCB profile and all 152 of the Sierra
profile (web pages and documents) were found.

### The Sierra profile

[openpcbsi/fabs/sierra.toml](../openpcbsi/fabs/sierra.toml) reads Sierra Circuits' capability pages
(overview, Web PCB, quick-turn, Turnkey PRO, micro, assembly) and three documents: *The Designer's
Handbook for DFM* (file dated January 2024; its pages say 2019 and 2022), the *Design for Assembly
Handbook* (2022) and the webinar *Turning Your PCB Layout into an Assembly-Ready Prototype*. Services:

| Service | What its figures come from |
|---------|----------------------------|
| `web` | the Web PCB page (fabrication, up to 14 layers, 4/4 mil, 6 mil rings, 13 mil inner-layer drill to copper, IPC class 2, no tented, blind or buried vias) and the quick-turn page (its assembly: 0201, 0.4 / 0.5 mm pitch, 20 through-hole parts) |
| `turnkey_pro` | the Turnkey PRO page (fabrication and assembly, 2 to 8 layers, 6 mil rings, no tented vias, 80 holes per sq in, one BGA pitch) |
| `custom` (default) | Sierra's general capability: the DFM handbook's tables (by start copper, 8 mil drill to copper, 6 mil hole to edge, 7 mil hole to hole, mask by colour), the overview page (30 layers, 20 x 30 in) and the assembly page (0.35 mm pitch, 01005) |
| `micro` | the micro page (2/2 mil, 4 mil holes, 2 mil rings, 20:1, 0.75:1 laser vias) |

A `default` branch is Sierra's general capability and applies to a service whose page gives no figure.
Where a document states Sierra's own capability ("The following are Sierra Circuits drilling
tolerances", "Sierra's capabilities"), the figure is published; where it recommends, the entry is
`recommended` and listed only; advice without a figure (thermal spokes, teardrops for class 3) is
guidance, shown with the rankings. Sierra publishes no stencil thickness by package: set `[dfm]
stencil_mm`, or the paste check cannot check.

## Configuration

Every key has a default.

```toml
[dfm]
fab = "jlcpcb"                 # profile name or file
mask_color = "green"           # black and white need a wider pad spacing at some fabricators
service = ""                   # the fabricator's service ([fab] services of the profile); "" = its default
assembly_service = "standard"  # older configs: the assembly column of JLCPCB's table (service takes precedence)
ipc_class = 2                  # IPC class the board is built to: a service may build some classes only
edge_rails = false             # assembled with edge rails: parts and fiducials near the board edge are carried by them
via_cover = ""                 # tented, plugged or filled, for vias the design does not mark; "" = the fabricator's default for vias in pads (an assumption)
stencil_mm = 0.0               # the stencil thickness that will be ordered; 0 = the fabricator guide's choice (an assumption)
hole_spacing = ""              # "centre": read hole-to-hole figures centre to centre (an assumption); "" = the profile's (wall to wall)
bga_refs = []                  # parts treated as BGA fields besides those whose footprint name says BGA
gerbers = ""                   # folder of the files that will be sent (also --gerbers)
workers = 0                    # worker processes; 0 = a quarter of the CPUs, at most 8

[dfm.fab_limits]               # override any resolved limit; marked "config" in the report
mask_web_mm = 0.12

[dfm.thieving]                 # MF26: figures it lists by, not limits
window_mm = 10.0               # window of the local copper share
cell_mm = 0.1                  # measurement grid
list_below_pct = 20.0          # local shares below this are counted and listed as sparse
pair_list_above_pct = 30.0     # local pair differences above this are counted
clear_mm = 0.5                 # open for thieving: this far from copper and hole walls,
edge_mm = 1.0                  #   from the board edge (at least the fabricator's copper-to-edge figure),
keepout_h = 3.0                #   this many dielectric heights from impedance-controlled and fast nets,
keepout_min_mm = 1.0           #   but at least this far
dot_mm = 1.5                   # the proposed pattern: squares of dot_mm,
gap_mm = 0.5                   #   gap_mm apart
report_within_mm = 2.0         # copper without a net this close to a controlled net is listed
strip_max_mm = 5.0             # widest floating strip the impedance bound assumes
max_solves = 12                # 2D solves for the bound, closest first
note_min_mm2 = 25.0            # open area a layer needs for a line in the draft note

[reflow]
zones_c = [110, 140, 160, 175, 185, 200, 260, 270]   # oven air per zone
zone_s = 30
zone_mm = 350                  # with zone_s: the belt speed
travel = ""                    # board axis along the belt (x, -x, y, -y); "" = not known: chip timing covers all four

[reflow.parts.L1]
mass_g = 2.4
height_mm = 4.0
```

## Files

Written to `runs/<board>_<hash>/dfm/` (or `-o DIR`). Paths in these files are relative to the folder
they are in, so a report passed on does not show the author's folders (`OPENPCBSI_ABSOLUTE_PATHS=1`
writes absolute ones).

| File | Content |
|------|---------|
| `dfm.html` | Verdict of the rules, assumptions and the order checklist, the rule and ranking tables, what is not checked, findings with the origin of each limit, the audit of KiCad's rules, the file comparison, the limits used (with the page's words, measurand and certainty), and each ranking. |
| `dfm.json` | Schema `openpcbsi-dfm/2`, below. |
| `fab_files/` | The Gerber, drill and placement files plotted by the run and compared (marked by `.openpcbsi-plot`). |
| `layer_<layer>.png` | Findings on each copper layer. |
| `reflow_peak_top.png` | Modelled peak temperature of the top layer. |
| `density_<layer>.png` | MF26: local copper share, and copper with the area open for thieving, per layer. |
| `<board>_openpcbsi.kicad_pcb` | A copy of the board with a marker per warning and failure on User.9 (Cmts.User where the board has no User.9), written as text into the copy. |

### `dfm.json`

| Field | Content |
|-------|---------|
| `schema`, `tool`, `version`, `date`, `seconds` | Schema id, `openpcbsi`, its version, time and duration of the run. |
| `board`, `board_sha256`, `kicad`, `config`, `config_hash` | The inputs. |
| `reader` | `primary` (kicad-monkey or pcbnew), `kicad`, and `cross_check`: the second reader, items compared, differences, what is not cross-checked. |
| `fab` | `name`, `retrieved`, `pages`, `profile`, `profile_hash`, `notes`, and `limits`: a list of `{key, value, source, page, url, quote, measurand, certainty, use, note, conflict, judged_by}`. |
| `limits_not_judged` | Published and standard limits no check compared geometry with (a full run only). |
| `exit_code`, `status`, `counts` | Verdict of the rules (see the table above) and totals outside waivers. |
| `assumptions`, `order_checklist` | What the verdict assumed, and what the order must state. |
| `checks` | Per check: `check`, `requirement`, `tier` (`rule` or `ranking`), `status`, counts, `note`, `seconds`. |
| `findings` | Every finding in the model of `evaluation.json`, with `tier`, `basis` (the origin of its limit), `field` (BGA) and, for a fail turned into a warning because its limit's reading is interpreted, `capped`. |
| `rules` | Per rule: `params`, `metrics`, its own `findings`; `rule_audit` has `rows`. |
| `rankings` | Per ranking: `params`, `summary`, `rows` (every row), and `findings` when `[dfm.judge]` applies. |
| `not_checked`, `bga_fields`, `cases_pass`, `solver_versions` | What the review does not cover; the BGA parts; whether the closed-form cases pass. |
| `observed`, `judge` | With `--observed`: the score of each ranking; the `[dfm.judge]` table in force. |
| `waivers_file`, `waivers_hash`, `waivers`, `images`, `marker_board` | As in `evaluation.json`. |
