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

The next lever is not a knob on this dict. The relaxed non-orthogonality limit is what the pass is
hitting, and the measured  work on the cfMesh path found the same
shape of answer: the first addition is where the coverage goes. Either the stack is sized to fit
inside the quality limits (a thinner `finalLayerThickness` than 0.5 of a 7.74 um cell), or the
layers are left out and the resolution carries the near-wall gradient on its own.

**Not done:** no run has tried a thinner stack, and nothing has measured what the near-wall
gradient actually needs on this geometry. Both are open.
