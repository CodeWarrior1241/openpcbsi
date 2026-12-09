# Thermal model and its calibration

openpcbsi's thermal check (`--checks thermal`, requirement G13) estimates the steady-state temperature of the
board and, from it, each part's junction. This page says what the model is, what it was calibrated against, and
how far to trust its numbers.

## The model

- **Board.** One node per copper layer per square cell (`[thermal] cell_mm`, default 1 mm).
  - In‑plane, each cell's copper (the share of the cell covered, from the board's own copper) conducts in parallel
    with the dielectric beside it.
  - Through the stack, the dielectric conducts in parallel with the via barrels in the cell.
- **Heat.**
  - Each part listed in `[thermal.parts]` puts its `power_w` into the board under its courtyard, on its side.
  - Each rail with a DC solution adds its I²R.
- **Air.** By default the board is in still air.
  - Each face loses heat by natural convection, using horizontal-plate correlations: a hot face looking up
    Nu = 0.54 Ra^¼, looking down Nu = 0.27 Ra^¼.
  - Each face also loses heat by radiation to surroundings at ambient (emissivity 0.9).
  - Both are taken at that face's solved mean temperature and iterated until they settle.
  - `orientation = "vertical"` uses the vertical-plate correlation instead; `"horizontal_flipped"` puts the back side
    up.
  - A config that gives `h_top` and `h_bot` above 0 uses those as fixed film coefficients instead. That was the
    default before this calibration, at 10 W/m²K.
- **Junction.** Tj = the hottest board temperature under the part + `power_w` × `theta_jb`.

The parts' own surfaces lose no heat in the model: all of a part's heat enters the board. For a module or a large
package with no heat sink this is close to true. A part with a heat sink, or a large part whose top sheds much of
its heat, reads hotter than it is.

## Calibration

The board‑to‑air part of the model was compared with the measured θJA of 15 Analog Devices µModule regulators.

**Why these parts.** Every one of their datasheets derives θJA on the same test board:
- 95 × 76 mm, 1.6 mm thick;
- four layers, with 2 oz copper outside and 1 oz inside;
- in still air.

ADI states that the values come from temperature measurements in a controlled chamber, correlated with its thermal
model. Two of the parts (LTM4638, LTM4657) state theirs come from simulation alone.

**The test.** Acceptance test #102 builds that board in openpcbsi:
- every layer a plane;
- the module at the centre as a heat source of its package size;
- a 1.27 mm grid of 0.3 mm vias under it.

It puts in the power that gives about a 40 K junction rise, at an 80 °C ambient, matching ADI's derating conditions
(the junction held at 120 °C at a raised ambient). It then compares:

    model θJA = (mean board temperature under the package − ambient) / P + θJCbottom

with each datasheet's θJA. θJCbottom is the package's own junction-to-bottom resistance, from the same datasheet.

| Part | Rating | Package (mm) | θJA, datasheet (°C/W) | θJCbottom (°C/W) | Datasheet revision, copy used | θJA, model (°C/W) | Error |
|---|---|---|---|---|---|---|---|
| LTM4622 | dual 2.5 A | 6.25 × 6.25 LGA | 22 | 11 | 4622fd, farnell.com/datasheets/2289390.pdf | 21.2 | −4 % |
| LTM4623 | 3 A | 6.25 × 6.25 LGA | 22 | 11 | 4623fb, farnell.com/datasheets/1993889.pdf | 21.2 | −4 % |
| LTM4625 | 5 A | 6.25 × 6.25 BGA | 22 | 11 | 4625fb, farnell.com/datasheets/2358021.pdf | 21.2 | −4 % |
| LTM4632 | dual ±3 A (DDR VTT) | 6.25 × 6.25 LGA | 20 | 11 | 4632fa, farnell.com/datasheets/2053841.pdf | 21.2 | +6 % |
| LTM4638 | 15 A | 6.25 × 6.25 BGA | 16 (simulated) | 4.2 | Rev. C, farnell.com/datasheets/3927557.pdf | 14.3 | −11 % |
| LTM4657 | 8 A | 6.25 × 6.25 BGA | 17 (simulated) | 4.0 | Rev 0, docs.rs-online.com/e2f9/A700000007247236.pdf | 14.1 | −17 % |
| LTM4705 | dual 5 A | 6.25 × 7.5 BGA | 17 | 4 | Rev. A, analog.com | 13.7 | −20 % |
| LTM4642 | dual 4 A | 9 × 11.25 BGA | 15 | 4 (θJP) | 4642fb, analog.com | 12.3 | −18 % |
| LTM4643 | quad 3 A | 9 × 15 LGA | 10 | 2.75 | 4643f, farnell.com/datasheets/2163227.pdf | 10.5 | +5 % |
| LTM4644 | quad 4 A | 9 × 15 BGA | 10 | 2.75 | 4644fd, farnell.com/datasheets/2187776.pdf | 10.5 | +5 % |
| LTM4613 | 8 A, low EMI | 15 × 15 LGA | 11–14 | 2.3 | 4613f, nonprod.docs.rs-online.com/05ae/0900766b81382eb7.pdf | 9.6 | −12 % |
| LTM4620 | dual 13 A | 15 × 15 LGA | 7 | 1.5 | 4620fb, docs.rs-online.com/3c74/0900766b81382ebc.pdf | 8.5 | +22 % |
| LTM4628 | dual 8 A | 15 × 15 LGA | 9.5–11 | 2.75 | 4628fb, farnell.com/datasheets/1444235.pdf | 10.0 | 0 % |
| LTM4637 | 20 A | 15 × 15 LGA | 9.5 | 4 | 4637fc, docs.rs-online.com/9c78/0900766b8147778d.pdf | 11.2 | +18 % |
| LTM4650 | dual 25 A | 16 × 16 BGA | 7 | 1.5 | 4650fb, farnell.com/datasheets/2193504.pdf | 8.4 | +19 % |

For a part whose datasheet gives a θJA range, the error is measured to the nearer end of the range, and is 0 inside
it. The datasheets were read from distributor copies because analog.com did not answer from the machine that ran
the calibration. LTM4705 and LTM4642 were already on hand.

**Result.** The mean error is −0.9 %, with a spread of 13.0 % (1σ). The worst part is LTM4620 at +22 %.

Test #102 passes while the mean error stays within ±10 % and every part within ±25 %. It is part of the fast
acceptance suite (`python3 tests/acceptance.py`) and needs no download: the 15 parts' figures are in the test.

The same comparison with the old fixed 10 W/m²K films gave a mean of +18 % (with vias) to +30 % (without), and up
to +76 % on the large high-power parts. That is why still air is now the default.

## How far to trust the numbers

- **Uncertainty.** A temperature rise from this model carries **±15 % (1σ)**. Every thermal result states it.
  Most of the spread is in the reference data rather than in the model. LTM4613 and LTM4620 have the same
  15 × 15 mm package on the same board, yet their datasheets imply board-to-air resistances of 10.2 and 5.5 °C/W.
  No board model can match both.
- **What the calibration covers.** It checks how heat spreads in the board and leaves it to still air. It does not
  check the inputs:
  - the parts' dissipation (`power_w`);
  - their `theta_jb`;
  - whether all the loads run at once.

  On a real design those inputs usually matter more than the model.
- **Copper.** The board is modelled with the copper it has. An unrouted board, or one without its planes or
  thermal vias, reads hotter than the finished board. The model has no copper it is not given.
- **Outside the board.** Enclosures, heat sinks, airflow, and parts or cards mounted off the board are not modelled.
- **Verdicts.** The thermal check judges a junction only against a sourced limit (`Tj_max` from the part or
  `[thermal.parts]`). The model's numbers are estimates within the band above, not measurements.
