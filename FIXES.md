# Fix tracker

Started 29 Nov 2026, after job `af095180` delivered 279,286,964 cells on the first attempt.
Tick as they land. Anything not ticked is not done, whatever a summary says.

Legend: `[x]` done and proven · `[~]` written, not yet verified or shipped · `[ ]` not started

---

## 1. Already shipped tonight

- [x] Review aid no longer deletes a finished mesh — `SLAB_CLIP_CEILING_CELLS`, commit `ce748c34`
- [x] A lost machine is not a settled failure — `no_progress`, commit `da51c07b`
- [x] Eight illegal faces no longer shown as "0" per million — commit `fa0ceafa`
- [x] The fake 97% hexahedra progress bar deleted — commit `fa0ceafa`
- [x] checkMesh's only Error class named honestly, bar of 0 stated — commit `fa0ceafa`
- [x] `mesh_ok` and `fatal` reach the customer panel — commit `a398ae13`
- [x] Nine browser assertions proving the panel really renders it — commit `9f9521e8`
- [x] api and worker containers rebuilt, fixes verified live
- [x] Salvage VM deleted, cloud clean

## 2. Written by the parallel streams, awaiting the sweep and commit

- [~] checkMesh verdict is three states, not two — a check that died before its verdict no longer
      reads as clean; `fatal` gets `NO_VERDICT`; the invented zeros are guarded
- [~] Carry `unmeasured`, the verdict, the failed-check names and `max_cell_openness` home
- [~] Unreadable boundary file no longer passes the boundary gate
- [~] Undeclared coolant piece count publishes as unjudged instead of passing twice
- [~] Non-orthogonality 0.0 no longer published as a measurement when nothing was measured
- [~] The two hotspot producers agree on what `[]` means
- [~] Parallel transfer uses threads, not processes — recovers ~22 min that never once worked
- [~] A script that says which code is actually running (`devtools/env/running_code.py`)

## 3. Next up, no blockers

- [ ] Deploy the mesh image — gets off the rolled-back digest
- [ ] Carry the failed-check NAMES all the way to the panel, so "FAILED 5" says which five
- [ ] Add a pre-layer checkMesh — and run both passes parallel, which is a net time **win**
- [ ] Make `CONJUGATE_FINE_CELL_M` per-part instead of deployment-wide
- [ ] Viewer per-face heatmap skipped on every delivered mesh ("no points file")
- [ ] Re-derive the retired 92% sentence out of old delivered records
- [ ] Stop the worker deleting a box that is still producing output
- [ ] `limit_met` None lets an unmeasured run verdict clean

## 4. Mesh quality

- [x] ~~Commensurate lattice / drop the 3x stretch~~ — **REFUTED, do not do.** We already run
      pitch/8 with the same background, same thin cell and the same `scaleY 3` as the hand mesh.
- [ ] `featureAngle` single-variable experiment at shipped smoothing — 45–50 min, layer-only, no
      code, no deploy. 120 is today, 150 is refuted (stalls), **180 has never been run alone**
- [ ] Tighten the solid's fine band to 3.5 cells — ~8.4M cells recovered, the only candidate left
      for the solid's max non-orthogonality
- [ ] Decide whether to chase 13 cells across the 2.112 mm passage (expensive, reviewer calls it
      advisory, volume gate passes)

## 5. Your call — these change a shipped verdict

- [ ] Make illegal faces gate — would refuse the mesh you already have, over 10 faces in 752 M
- [ ] Apply the non-orthogonality limit of 70 — re-verdicts Corintis to CONCERNS at 70.84

## 6. Plate + chip, the actual goal

- [x] **Does the existing multi-file upload already join them? YES.** Measured: plate STEP +
      chip STEP → 200, one 25-solid assembly, intake read it end to end and counted all 25
- [ ] Fix the text-join naming — 9 of the chip's 19 bodies get no region at all today **(0.5 d, do
      this first, region names are the delivery contract)**
- [ ] Let an ECXML contribute solids only, with no air region (1 d)
- [ ] Give the physics sidecar a durable home — materials, powers, fans and vents vanish silently
      when the ECXML is joined at upload (2 d)
- [ ] Placement must become a post-scout step — the join runs inside the upload request, but the
      inside-space map that derives the parting face arrives 225 s later
- [ ] Derive the chip placement rather than hand-setting it — the quarter turn, the centring and
      all three checks are derivable; only the microchannel band was hand-set, and the scout
      already measures it
- [ ] Four-region box domain: coolant, plate metal, chip, air. Concatenated shells are refuted; a
      box with zones is the only thing that meshes
- [ ] Reviewer, delivery and viewer for 4 regions and 3 interfaces

## 7. Open anomalies, found and not yet chased

- [ ] Scout reports `size_mm [177.5, 101.25, 101.0]` on the joined part; the real bbox is
      177.509 × 106.632 × 101.009. Middle axis short by 5.38 mm, and `"pieces": 14` against 25
      solids. Something drops part of the chip from the measured skin
- [ ] `vmtk` ships a declared wall name only in the review surface; the polyMesh still says `wall`
