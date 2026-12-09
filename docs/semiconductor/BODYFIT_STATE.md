# Body-fitted: what is wired and what is left

9 Dec 2026. A 15-agent read-only audit of `engines/bodyfit` plus five runs of the real cold plate
through the product as a customer. 24 confirmed defects, 10 of them able to stop a delivery.
Nothing here is a guess: every row was reproduced before it was written down.

## Closed

| what was wrong | why it mattered |
|---|---|
| Nothing wrote a machine decision, so the plan was priced against Cloud Run's 30.9 GB share | The plate's correct 69,704,256-cell plan was refused against a 19,207,307 gate. Now routes to n2-highmem-32; ceiling 153.7 M. |
| `run_timeout` was `min(72_000, OPENFOAM_COMMAND_TIMEOUT * 20)` = 30,000 s | The VM self-deletes at `run_timeout + 3600`, so the plate got a 9.33 h box against a build this engine records at 28.34 h. Now a 40 h floor the environment may lengthen and cannot shorten. |
| A size refusal advised "'standard' instead of 'max'" to a run that was standard | The only action offered changed nothing. The engine now states the rung below the one in force. |
| The recommendation never said the body-fitted requirement was what decided it | A customer could not tell whether we had heard the requirement. |
| A customer who said nothing about walls was never told the mesh would be staircased | Silence read as agreement on the one property they care most about. |
| `finalize.quality_of` whitelisted `mean_m` and `p50_m`, which `wall_position_error` never returns | **The gate that proves "body-fitted" could never pass.** A flawless delivery with the wall 0.000407 um from the CAD was refused with "area_weighted_mean_m=None is not a finite measurement". |
| `area_share_over` is keyed by a float and a manifest goes through json | `.get(5.0e-6)` answered None against the key `"5e-06"`, so the tail arm refused a mesh for carrying no tail measurement when it carried one. Matched by value now. |
| `_gate_across` rebuilt a three-key dict | **The cells-across gate could never pass.** Its quantisation arm never saw the width populations and its `all_gaps_off` arm could not fire. |
| The chain required `cells_across`, a field its gate never reads and nothing filled | `measure.cells_across` leaves it None "filled by the caller"; the only caller now fills it, dividing by the pitch measured off the mesh. |
| A stall came home as the wall | RUN-5 read a hang as "still working" and re-ran the identical stuck case on a VM with a 20 h wall. One line, keyed on rc -8. |
| The whole post-mesh stretch wrote no workspace log | A correct, finished, measured mesh was killed for silence. The measurement is ~17 min and the index pass runs over 186,654,298 faces against a 1,020 s grace. Both stretches are watched now. |
| The shipped conjugate solver case wrote `relaxationFactors { equations { ".*" 1; } }` | `".*"` matches `h`, so every case we ship relaxed the energy equation. Measured: -21.45% imbalance with the key, +0.002% without. A factor of 1 is not absence. |

## Open, and able to stop a delivery

| # | what | why it stops one |
|---|---|---|
| 2 | The spec tells intake to ask what to call the inlet and outlet, and nothing in the bundle can write a patch under a user-supplied name | A customer who answers the question gets a mesh built for hours and then refused by the blocking `patch_contract` gate. Same class as the 279,281,786-cell mesh refused over `wall` vs `wall_outer`. The tool that cuts ports lives in `devtools/`, outside the pipeline. |
| 4 | The only interior is a ~5.15 GiB fluid `internal.vtu`, 4.29x over the review worker's read ceiling, with no prepared cut to fall back to | The reviewer cannot open the one artifact that distinguishes a snapped wall from a staircased one. |
| 7 | A refused mesh of any size still exports its interior: the guard's cell count is always 0 | Hours of export on a mesh already refused. |
| 1 / 3 / 8 | The review budget still comes from `run_timeout`, an estimate, rather than from `native_time.wall_for(ws)` | Raising the floor to 40 h means the budget no longer bites before the 20 h wall, so this is defused rather than fixed. The structural fix is one keyword. |

## Open, and degrades one

| # | what |
|---|---|
| 11 / 20 / 24 | The layer verdict is read off the snap stage's log with the reader for a snap pass, and that log is written with `addLayers false`, so a post-split layer pass that did extrude reports as "no layer pass ran" |
| 12 | The console's engine-pick buttons silently discard a pick of bodyfit: its display name's comma and parentheses are tokenised as clause breaks |
| 13 | The body-fitted requirement is enforced nowhere except inside the measured ranking, and the intake catalog prose can still steer a wall-resolved case elsewhere |
| 14 | The 7 Dec test pins a spent budget against the OPTIONAL interior export and never against the REQUIRED surface, which is why that defect shipped |
| 15 | bodyfit's review renderer and viewer have no executing test: the registry-driven adapter suite is pinned to three engines |
| 16 | The angled-wall gate is tested in CI and has no caller in the product |
| 17 / 19 | `report["zones"]` is parsed out of the topoSet log instead of the `cellZones` file, so no delivery publishes a cell count |
| 21 | The reason recorded for a refused review surface names another engine's budget constant, which does not exist on this route |
| 22 | The delivered case's `controlDict` names `simpleFoam` while the spec declares the downstream solver is `chtMultiRegionSimpleFoam` |
| 23 | `validation_evidence.json` has no row for `('bodyfit', 'solid-assembly', 'multiregion-volume')`, which is the one missing row in the file |

## The ceiling I cannot move from inside the engine

The engine's own `validation_notes` record a plate at **61,512,000 cells in 28.34 h**, built by hand
on a box with no lifetime. Through the product the run is capped by
`native_time.VM_WALL_S = 20 h`, itself a backstop under the worker task's **24 h** limit. So a full
body-fitted plate cannot finish in one job, and raising the engine's own numbers does not change
that. Worth saying plainly rather than discovering it at hour 20: the snap is a serial pass, so a
bigger machine does not shorten it either, which also makes RUN-5's "off the wall, try a bigger
box" the wrong answer on this route even once the stall flag is right.

## What I am not claiming

The gates now pass on a flawless report built from the real measurement key sets, read back off
disk. That is not the same as a delivery having passed them: no body-fitted mesh has been through
the product end to end since the fixes, because of the 24 h ceiling above. The next honest step is
a part small enough to finish inside one job, which is what closes row 23 with a real job id.
