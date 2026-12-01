# Wall layers on the body-fitted route: not needed, and why that is a decision rather than a gap

> **Corrected 2026-11-30 by the audit in [AUDIT_CORRECTIONS.md](AUDIT_CORRECTIONS.md).** Numbers in this file that the audit changed have been updated in place; the ones it could not fix without a re-measurement are named there.

2026-11-30. Corintis said the layer count is ours to choose.

`dicts.snappy` carries an `addLayers` branch and `native.stages` a `layer_patch` argument, and
neither has ever been exercised on this route. That is deliberate, and this is the reasoning, so
nobody mistakes it for an untested path that ought to be tested.

## The route already resolves the channel without them

Layers exist to put fine cells against a wall when the bulk cell cannot. On the cfMesh route they
were the only anisotropy lever available, and the research measured them delivering **11 cells
across a 100.76 um channel from a 4.6-across base** - a ladder of 4.62 / 6.93 / 10.40 / 11.37 x5 /
10.40 / 6.93 / 4.62 um at 3 layers, expansion ratio 1.5, 100% coverage.

This route reaches **12.00 cells across at the 8.3858 um the probe window delivers** (13.00 was asked for at 7.7408), and 12.99 on the plate. Measured. So the thing
layers were for is already done, and by the mechanism that also makes the walls body-fitted.

## And the physics does not ask for more

| | |
|---|---|
| Hydraulic diameter | 187 um |
| Reynolds number | 34 to 800 |
| Regime | laminar, confirmed by them |
| Across-channel cell | 7.7408 um, so 13 cells across a 100.63 um channel |

**y+ is meaningless here.** It is a turbulent wall-function quantity and this is laminar. In laminar
duct flow the velocity profile is parabolic and 13 cells across it resolves the wall gradient
directly; there is no sublayer to resolve separately.

Our own measurements already said the across-count is not where accuracy comes from either: at 8
across, the conjugate Nusselt error spans -4.05% to +2.02% depending only on the WALL BAND, and an
octree base of 8 with one level on the outer cell beat a uniform 12. At 13 across with a
body-fitted wall there is nothing a layer stack adds that the bulk cell is not already doing.

## What layers would cost on this route

Every measured number is against them here:

- **The pre-split path fails silently on this geometry.** Measured: `addLayers true` with
  `layers { coolant_to_metal { nSurfaceLayers 3; } }` on the faceZone reported
  `Layers added in = 0.61 s` and `Finished meshing without any errors` while cells went
  281,216 -> 281,216. Zero cells added, exit code 0, no error. So layers have to go POST-split,
  which is an extra stage on a chain that already has fourteen.
- **Coverage was never 100% on the real part.** 90.71% on the full plate at `nLayerIter 10`, and
  the shortfall sits on surfaces that cannot take a stack - sharp interior corners where two walls
  meet. A layer gate then has to report a shortfall it cannot fix, which is the `layer_deficit`
  work that ate days on the cfMesh route.
- **Naming the region's own side patches at `nSurfaceLayers 0` measured 93.1% coverage with 92
  polyhedra and non-orthogonality 62.09**, against 100% and all-hex for saying nothing about them.
  So even the dict is a trap.
- **Cells.** 3 layers over 16.6M wall faces is tens of millions of cells on a plan whose whole case
  is that it is 4.8x smaller than what was delivered: 67,845,128 against 328,714,251. The 4.9x
  this read before was the ratio of the retracted 67,665,412.

## The decision

**No layers.** The across-channel count comes from the background, the wall comes from the snap, and
the regime is laminar. The `addLayers` branch stays in `dicts.snappy` because it is one parameter and
removing it would only mean writing it again if a turbulent part turns up, but it is **off** and the
route is not validated with it on.

**If this is revisited**, the two things to check first are both measured and both bad: the pre-split
path adds zero cells at exit code 0, so gate on `Layer mesh : cells:` strictly exceeding
`Snapped mesh : cells:`; and run it POST-split on the fluid region alone, keyed on the
`fluid_to_solid` patch, with the other interface patches named at `nSurfaceLayers 0` only if a
measurement says that is better than leaving them out, because last time it was worse.
