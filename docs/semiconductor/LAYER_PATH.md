# The layer path, run end to end for the first time

30 Nov 2026, `rehaan/body-fitted`, on the 4-pitch window (211,328 cells) in the mesh image.
Reproduce with `.venv/bin/python3 -I devtools/semiconductor/bodyfit_engine_three.py <case>
--wide=4 --layers=4`.

The six mandatory `addLayersControls` keys went in this morning without the path ever being run.
It runs now, and the result is a working pass with a bad answer. Both halves are the finding.

## It cannot run in the snap pass at all, and that is measured

Two names were tried in the snap dict and both added **zero** layers at exit code 0.

| the entry named | what OpenFOAM said |
|---|---|
| `fluid_to_solid` | nothing: `splitMeshRegions` has not run, so the patch does not exist |
| the faceZone `fluid` | `Cannot find any patch or group names matching fluid`, `Layer specification for fluid does not match any patch`, `No layers to generate ...`, then **211,328 cells in and 211,328 out** |

`layerParameters` matches **patch and group names only**. There is no third name to try, and that
is measured off the same run rather than inferred:

- the pre-split root mesh carries **exactly one patch**, `domain_box`, 30,168 faces;
- both faceZones are **EMPTY**: `names 2 ( fluid chip )` in the header against `faceLabels
  List<label> 0()` in each, which is the same header-versus-contents trap `native.cell_zones`
  already warns about;
- the patch the layers belong on, `fluid_to_solid` with **25,916 faces**, is made by
  `splitMeshRegions`.

With `castellatedMesh false` there is no surface-derived patch during the snap, because
castellation is what would have made one. So the layers are a pass of their own, after the split.

## The post-split pass, and one more thing OpenFOAM resolves differently

`castellatedMesh false; snap false; addLayers true;` per fluid region, run as
`snappyHexMesh -overwrite -region fluid`, on that region's own interface patch.

The first attempt at it died on a path: with `-region fluid` and
`-dict system/snappyHexMeshDict.layers.fluid`, OpenFOAM resolved the dict under the REGION's own
system directory and said `cannot find file "/case/system/fluid/snappyHexMeshDict.layers.fluid"`.
A region's dicts live in `system/<region>/`, so the dict goes there and `-dict` goes away. **The
whole chain still exited 0 with that stage dead**, which is why the verdict is read out of the
stage's own log and a missing `Layer mesh : cells:` line is not a pass.

A die gets no layers unless it is named. The deliverable zones the coolant AND the chip, and a
conduction problem through silicon has no boundary layer to resolve; a loop over every zoned
region would have put four layers on it.

## What it delivered: 0.139 layers of 4

```
patch          faces   layers          overall thickness
                       target   mesh   [m]        [%]
fluid_to_solid 25916   4        0.139   3.44e-07   3.69
```

| | before the layers | after |
|---|---|---|
| fluid cells | 99,008 | **102,616** (+3,608, 3.6%) |
| max aspect ratio | 13.84 | **99.82** |
| max non-orthogonality | 0 | **70.39**, with 30 faces over 70 |
| max skewness | 7.1e-13 | 0.738 |
| checkMesh | Mesh OK | Mesh OK |
| **both conformal interfaces** | 0.000e+00 relative, 7.758e-18 m | **unchanged** |

**The interfaces surviving is the one thing that had to hold, and it holds by construction**: the
pass extrudes INTO the fluid from the interface patch, so the patch's own faces are the base of
the stack and are not moved. 25,916 faces each side before and after, areas equal to 0.000e+00
relative.

**Everything else about this is bad.** 3.5% of a layer bought a seven-fold worse aspect ratio and
30 severely non-orthogonal faces. The coverage is not lost at the end, it is lost over the
iterations:

```
iteration   0      1      2      3      4      5      6      7
extruded    80.1%  57.0%  38.0%  30.5%  19.0%  16.1%  ...    3.48%
```

`displacementMedialAxis : Reducing layer thickness at 0 nodes` every time, so it is not the medial
axis. The extrusion is being REMOVED face by face - `Removed extrusion at 4809 faces` on the first
iteration alone - which is the quality controls refusing the cells. The run ends at 70.39 max
non-orthogonality against `maxNonOrtho 65` with `relaxed { maxNonOrtho 75; }`, so it is sitting on
the relaxed limit and dropping extrusion to stay inside it.

## What this says about the route

A 0.139-layer stack 344 nm thick is not a boundary layer. The route's case does not rest on it:
the channel is already resolved at **13.00 cells across** with the first cell 7.74 um and the
walls body-fitted to 0.718 um area-weighted, which is what Corintis asked for. Layers would be a
refinement of the near-wall gradient on top of that, and on this evidence they cost mesh quality
without buying one.

The relaxed non-orthogonality limit is what the pass is hitting, and the measured `LAYERS.md` work
on the cfMesh path found the same shape of answer: the first addition is where the coverage goes.

**I guessed the direction of the fix here and guessed wrong.** This paragraph used to say the lever
was a thinner `finalLayerThickness` than 0.5 of a 7.74 um cell. It is the opposite, measured four
ways in the next section: a thinner layer cell is MORE non-orthogonal, so a thinner stack delivers
nothing at all.

## Four runs, one lever, and a mechanism I got wrong in the middle

The section above said the coverage was lost against the relaxed non-orthogonality limit and that a
thinner stack was the lever nobody had tried. The first half was right, the second was backwards,
and in between I published a third explanation that is simply false. Four single-variable runs on
the same 4-pitch window settle it.

| `finalLayerThickness` | `minThickness` | wanted near-wall | faces over 65 deg | layers of 4 | cells added | extrusion |
|---|---|---|---|---|---|---|
| 0.25 | 0.1 | 573 nm | **8,874** | **0.000** | 0 | 0% on iteration 0 |
| 0.50 | 0.1 | 1.147 um | 8,034 | 0.139 | +3,608 | 80.1% to 3.48% |
| 0.50 | **0.01** | 1.147 um | 8,034 | 0.139 | +3,608 | identical to the row above |
| 1.00 | 0.1 | 2.294 um | **7,226** | **1.93** | +49,904 | 86.4% holding at 65.9% |

**A THINNER LAYER CELL IS MORE NON-ORTHOGONAL, NOT LESS.** That is the counter-intuitive result and
it is why a thinner stack was the wrong lever: a very flat cell against a snapped, stepped wall has
its face normal far off the line between its own cell centres, so `maxNonOrtho` removes the
extrusion. The face count over 65 degrees falls monotonically as the layer gets THICKER - 8,874,
8,034, 7,226 - and the delivered layers rise with it.

**WHAT I PUBLISHED IN BETWEEN AND HAVE RETRACTED.** I read the 0.25 run's `near-wall 5.73e-07`
against `minThickness 0.1` of a 7.74 um cell and concluded the innermost layer was below its own
minimum. OpenFOAM's annotated dict says otherwise: "Minimum overall thickness of **total** layers."
The total at 0.25 is 0.602 of a cell, **4.66 um against a 774 nm floor** - six times clear of it.

The third row is the single-variable proof. Dropping `minThickness` **tenfold** at the same
`finalLayerThickness` changes **nothing to the digit**: 0.139 layers, 3.44e-07 m, 3.69%, +3,608
cells, 8,034 faces over 65 degrees, max aspect 99.82. `minThickness` is irrelevant on this
geometry. `minVol` is 1.382775e-18 in all four runs and gates nothing either.

## What a full-cell layer actually buys, and costs

| | bare | final 0.5 | final 1.0 |
|---|---|---|---|
| fluid cells | 99,008 | 102,616 | **148,912** |
| layers of 4 | - | 0.139 | **1.93** |
| overall stack | - | 344 nm | **8.86 um** (47.5%) |
| max aspect ratio | 13.84 | 99.82 | **53.26** |
| max non-orthogonality | 0 | 70.39 | 78.37 |
| faces over 70 deg | 0 | 30 | 982 |
| checkMesh, all 3 regions | Mesh OK | Mesh OK | Mesh OK |
| cells across | 13.0000, CV 0.00% | unchanged | unchanged |
| **both conformal interfaces** | 0.000e+00, 7.758e-18 m | unchanged | **unchanged** |

Worth noting against intuition again: the max aspect ratio is **better** at a full cell (53.3) than
at a half cell (99.8), because the half-cell run keeps only the few faces that survived relaxation
and those are the distorted ones.

**The interfaces hold at every setting, by construction**: the pass extrudes INTO the fluid from
the interface patch, so the patch's own faces are the base of the stack and never move. 25,916 and
832 faces each side, areas equal to 0.000e+00 relative, before and after, at all four settings.

## So is the route's answer layers or no layers

**The route's case does not rest on them.** The channel is resolved at 13.0000 cells across with
the first cell 7.74 um and the walls body-fitted to 0.718 um area-weighted, which is what Corintis
asked for. Layers would refine the near-wall gradient on top of that.

What the measurement says about the trade: **1.93 layers of 4 and an 8.86 um stack cost 982
severely non-orthogonal faces and 50% more cells in the fluid region**, and the near-wall cell it
delivers is 2.29 um rather than something genuinely thin. On this geometry a thin first cell is not
reachable through `addLayers` at all, because thinness is what the quality control rejects.

**The default is unchanged at 0.5 and that is deliberate.** 1.0 is not obviously better - more
layers, worse non-orthogonality, more cells - and which side of that trade is right depends on
whether a near-wall gradient is wanted at all, which is a question for Corintis and not for this
dict. `--layerfinal=` and `--layermin=` expose both dials for whoever answers it.

**Still not measured:** what the near-wall gradient needs on this geometry. Nothing here says
whether 2.29 um is enough or whether layers matter to a converging conjugate case, which is the
acceptance test. That needs a solver run and a heat load, and the heat load is not in the file.
