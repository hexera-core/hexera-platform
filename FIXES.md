# Fix tracker

Started 29 Nov 2026, after job `af095180` delivered 279,286,964 cells on the first attempt.
Tick as they land. Anything not ticked is not done, whatever a summary says.

Legend: `[x]` done and proven · `[~]` written, not yet verified or shipped · `[ ]` not started

---

## STATUS, 30 Nov 2026: the route changed and this tracker is now two trackers

Corintis require **body-fitted walls** and **12-15 cells across the 100.6 um fin channels**. A
Cartesian octree cannot give the first at any setting, and reaching the second through one costs a
background block and its grading shells. **The cfMesh conjugate path is FROZEN**, and the work
moved to `rehaan/body-fitted`. The plan is `docs/semiconductor/BODY_FITTED_PLAN.md`.

**What that does to the items below.** Everything about honesty, reporting, gates, the reviewer,
the viewer, delivery and the ECXML reader is **route-independent and still live**. Everything
about cfMesh's octree sizing, its layer pass and its staircase is **moot**: real findings that
can no longer be spent on. Each open item is marked.

### Landed 30 Nov, all pushed on `rehaan/semiconductor-conjugate`

- [x] The figure that names why a stack is short read zero on the three worst runs — `f23129a7`
- [x] A fixture I said was measured was partly invented; an advisory row said FAIL — `a2af8127`
- [x] The panel's whole account of five failed checks was "Did not pass" — `d8f26eb2`
- [x] The panel can now say WHICH checks did not pass — `eb182899`
- [x] The naive fix for the unmeasured-limit verdict is refuted, and the tracker says why — `6bdaa5cd`
- [x] A stopped beacon is not a departed machine; the worker deleted the box on it — `6ea47770`
- [x] **Deploy** — `dev-rehaan-mesh` is off the rolled-back digest and on
      `sha256:0d5bb9ae`, run 46445029842, 35 min. Built `6ea47770`, so the vmtk fix below is NOT
      in this image
- [x] vmtk reported a wall name the mesh it shipped did not carry — `45701cd4`
- [x] Both verdict-changing gates DECIDED NO, with reasons — see section 6

### Decided 30 Nov, do not re-open

- Acceptance is **CHT convergence**, not checkMesh. Every criterion below is a proxy for it.
- Illegal faces do not gate. Non-orthogonality limit 70 not applied.
- `port_a` is the OUTLET and `port_b` the INLET, confirmed by the customer.
- The 25 heat-source **FOOTPRINTS** are the operating case. **Their WATTS are not in the
  file**: all 44 `powerDissipation` elements read 0 and the root `<name>` is
  `dfsi_units W_m2`. Measured 30 Nov. This is a question for them, not for us.
- Layer count is **our call**.
- The deliverable is the **mesh only**; the convergence evidence is ours to produce.

---

## 0. Body-fitted route, `rehaan/body-fitted`

The cfMesh conjugate path is frozen. These are the items on the route that replaces it.

### Landed 30 Nov

- [x] **The plan**, one page and in depth — `465df932`, `a38f769d`
- [x] **Phase 0.2 and 0.3**, the requirements of record and this tracker — `11b9cbb1`, `c8ffbe86`
- [x] **Phase 0.4, the taper gate, PASSES.** Two independent instruments on the real STEP:
      8524 planar faces in the fin core, every one exactly horizontal or vertical to 1.047e-14
      against a 1e-9 bar, zero tilted, zero cones, five cylinder axes 0.000000 deg off Y; and a
      ray-cast chord scan at three heights giving identical wall positions. Zero taper over the
      full 1.4998 mm depth. `devtools/semiconductor/prismatic_check.py` — `cd74bf71`
- [x] The same instrument found the part is **TWO stacked prisms**, break bisected to
      (21.610115, 21.610178) mm, a 63 nanometre window. The sweepable extent is
      21.610162..23.110000, not 20.1102..23.1102: a tilt test alone would have handed Phase 1.2 a
      3.0 mm extent instead of 1.5 mm
- [x] **Phase 1.1 passes all three requirements.** The delivered conjugate interface is on the CAD
      to an area-weighted **0.118 um** on a patch that contains the channel floor (the
      0.0002 um first reported was a floor-free patch, corrected same day); **12.00** cells
      across, still inside the customer's 12-15 (published here as 13.00, which was the cell asked
      for; the probe window delivers 8.3858 um, see `docs/semiconductor/AUDIT_CORRECTIONS.md`);
      conformal proven three ways (784 faces each side, areas equal to 4.0e-16 relative,
      identical coordinate hashes at 10 pm). `docs/semiconductor/PHASE_1_1_SNAPPY.md` — `cd30b4f4`
- [x] **Phase 0.1, the mesh register.** 51 boundary indexes, 17 payloads, 63 manifests, all
      measured. It reconciles six plate cell counts between 279.3M and 328.7M, kills the
      22 um fine cell (402.5248 / 16 = 25.1578), and finds that the manifests asked for 10
      across the BROAD passages, not 4 - the thin channels got 3.9988 as a consequence.
      
- [x] **Phase 0.5, the chip voids.** Both fills ARE declared in the file; our reader built one of
      them 1 mm upward through four other solids, leaving the 70 um void as air (623x the
      resistance) and overwriting 60.3% of the TIM, which is the chip-to-plate interface the
      conformal mesh is about. Fixed as a gap rule in `_plate`, 8 tests, 6 of which fail on the
      version before it. `docs/semiconductor/ECXML_CHIP.md`

- [x] **Phase 1 decided: the route is snappyHexMesh on an anisotropic background, localised by
      single-axis `refineMesh`.** `docs/semiconductor/PHASE_1_VERDICT.md` — `a5ed93ab`. The price, taken
      as the stack the chain actually builds: the fin band plus plate metal is
      **67,845,128 cells at 12.99 across** on the as-declared domain and **67,960,337 at 13.0000**
      padded commensurate, 0.17% apart, so the plate is **one number** and not the "53M or 68M" I
      refused to quote. At 1,610 B/cell that is a **109.2 GB** peak and **136.5 GB** with the 1.25x
      margin. Against the delivered 328,714,251 at a median 3.9988 across it is **4.85x fewer cells
      at 3.25x the resolution**
- [x] **CORRECTED 30 Nov, and the line above used to be wrong twice in a way that landed near the
      right answer.** It read "67.7M cells for the fin band plus plate metal at 13.00 across ...
      3.94x fewer cells at 3.25x the resolution". The 67.7M was `67,665,412`, the figure
      `fine_box_divisions` got by rounding where `boxToCell` counts centres, and it is **not** the
      67,845,128 above: they sit 179,716 cells and 0.26% apart by coincidence, nothing derives one
      from the other, and a retracted number that happens to read like the new one is the worst kind
      to leave standing. The 13.00 was the cell asked for and not one the chain builds, because
      177.5 mm over 358 divisions is a 7.74693 um fine cell, which is 12.99 across, and 13.0000
      needs the padded domain. Only the 3.25x survives unchanged: 25.1578 / 7.7408 on the cell asked
      for, 3.2475 on the plate's delivered 7.74693 um.

      THE 3.94x WAS NOT THIS FIGURE'S RATIO EITHER. It is 328,714,251 / 83,480,420, the
      manifold-inclusive row as `PHASE_1_VERDICT.md` carried it then, attached to a number it was
      never computed from. That allowance is priced as a stack now: the manifold's 9.336 mm slab
      takes 22 background rows on either basis, so its 1,976,876 background cells at x8 added to
      67,845,128 give **83,660,136**, and the manifold-inclusive ratio is **3.93x**. The 4.85x
      above has the reach the 3.94x was meant to have, a plate-plus-fin-band figure against a
      delivered mesh that includes the manifold passages.

      WHERE THE 14.9 MILLION WENT MISSING. The depth division count is 100 and not 98: each band
      takes a whole number of rows and they round UP, because the background cell is the coarsest
      the surrounding metal may be, and `ceil` on four bands adds two rows that
      `round(extent / background)` does not have. And the fine box spans FOUR rows of the fin band,
      not the three `_centres_in` counts: the fine box's own faces ARE depth planes, so its rows are
      counted and not guessed, and three rows of the delivered 426.898 um background under-cover the
      1,500 um band by 219.3 um.

      AND THE PRICE IS WHAT THE REFUSAL READS. `refuse_for_memory` was reading the uniform figure,
      so a plate needing a 137 GB box passed as a fit on a 107 GB one. `Plan.depth_planes` is a
      FIELD of the plan now, where it used to be a keyword on `dicts.block_mesh` and
      `native.stages` with the plan knowing nothing about it; `Plan.stack_cells`,
      `Plan.uniform_cells` and `Plan.stack_divisions` are new; `Plan.total_cells` returns the
      stack's figure when the plan carries planes; and `dicts.block_mesh` refuses a planes argument
      that disagrees with the plan it was handed. 15 tests in
      `tests/unit/engines/test_a_bodyfit_plan_prices_the_mesh_the_chain_will_build.py`. Written up
      in `docs/semiconductor/COMMENSURABILITY.md`, "The plate is 67.9M cells"
- [x] **The scale-out lever, which nobody had checked.** snappy's own refinement halves all three
      axes at once, so it cannot take a coarse background to a fine cell in x alone, and a
      background fine in x over the whole 177.5 mm plate is 9.0e9 cells. `refineMesh` with
      `directions ( tan1 )` doubles ONE axis inside a cellSet and it IS in the image: measured
      25,000 -> 25,357 -> 26,022 -> 27,320 cells with the max aspect ratio going 1 -> 2 -> 4 -> 8
      and checkMesh OK at every step
- [x] **Phase 2: the engine's plan, dicts, stage chain, measurement and gates**, all five modules
      with 57 tests, driving a two-region conformal mesh on the real coolant surface from the
      engine's own code. `docs/semiconductor/PHASE_2_ENGINE.md` — `fd141ecc`, `f089b0e6`
- [x] **The across-channel count is a chord scan in the ENGINE**, not an edge-length division and
      not a devtools script. An edge-length division reports under 1 across on a mesh with a true
      13, and that mis-measurement is what started all of this
- [x] **The Phase 2 test baseline is a file**: 1 failed, 5764 passed, 47 skipped on
      `tests/unit/engines render pipeline`, in a worktree with no `.env`. The one failure is
      pre-existing. `docs/semiconductor/TEST_BASELINE.txt`

### Decided, do not re-open

- **One root case, three region directories.** `splitMeshRegions` already produces separate
  polyMesh directories coupled by matched interface faces, which is literally what they asked
  for, and a second case directory breaks three route-independent readers.
- **12-15 across is a CHORD SCAN**, never a mean-edge-length division. `passage.measure_passage`
  divides by the mean WALL edge length, which on an anisotropic wall is the tangential and depth
  edges, so a mesh with a true 13 across reports under 1. That mis-measurement is how a customer
  came to be quoted four.
- **Three retractions**, all because the measurement does not support them: the 92.84% staircase
  figure reproduces on no sidecar; "4.46 across" is a median of 3.9988 at a 25.1578 um cell, not
  22 um; and the angle metric cannot gate body-fittedness at all, because the CAD is 90.17%
  axis-parallel in that band and a staircase is 100%.

### Blocking, and new

- [ ] **REGISTRATION IS DEFERRED, and the repo's own contract is why.** `EngineSpec` says a
      capability is either production-supported, T5-backed, artifact-reconciled and selectable, or
      it does not exist. This engine has never delivered a mesh, has no machine to run on, and its
      chip interface extent is 2.02x uncertain, so there is no `spec.py` and no catalog row.
      `registry._discover` cannot see a package without one, so nothing can select it. What
      registration then costs is read off the roster and written down in
      `PHASE_2_ENGINE.md`, in one commit, against the baseline above

- [ ] **No machine exists that can convert the deliverable.** `gmshToFoam` needs **970 bytes per
      cell** in one serial process, so 51.9M is 50 GB and 130M is **126 GB**. `mesh-bench` was
      handed back and its disk archived; this laptop has 15.4 GB and caps at about 15M cells.
      Blocks Phase 2 delivery, and it is a provisioning item with a number attached
- [ ] **The chip interface extent is 2.02x uncertain.** `chip.ecxml` makes the chip body
      70.0 x 78.6 mm and the TIM that bonds it 49.9 x 59.2354 mm; our own requirements doc said
      49.8 x 54.8 mm. A conformal interface needs a cell plane at a known extent. Ask them
- [ ] **The power map is not in the chip file.** Blocks Phase 3: the acceptance test is a
      converging conjugate case and a conjugate case needs a heat load. Ask them, and in the
      meantime run the ladder on a stated load with its provenance beside it

### Open on the route

- [ ] Buy back the angled segments' skewness: **317 highly skew faces of 3,665** on a window
      centred at 23 deg, against **0 of 4,766** on an axis-parallel one. Single-variable runs,
      about a second each
- [ ] Raise the across-channel chord scan into the ENGINE as a gate, not a devtools script
- [ ] Wire the 4-to-6.5-cells-across snap floor into `engines/preflight.py` as a refusal. Level 1
      at 3.23 across gives 25 illegal faces; level 2 at 6.46 is clean
- [ ] `render_snappy_multiregion_dict` hard-codes `minVol 1e-13`, an ABSOLUTE face-pyramid volume
      that is **2,156,011x** too large for a 7.74 um cell. `snappy_runner.layer_min_vol` already
      computes the scale-aware bar and the multiregion renderer does not call it. Every face of a
      perfect mesh reads illegal and layers go to 0% at exit code 0
- [ ] The repo case scaffold does not set `writePrecision`, and OpenFOAM defaults to 6 digits. At
      x ~ 20 mm with a 7.74 um cell snappy REFUSES TO START, offering binary writeFormat as the
      fix. Binary breaks the viewer and the boundary index, so the scaffold must raise the
      precision
- [ ] `multiregion_runner.background_box` rounds divisions per axis independently, so the cells
      are neither cubic nor the requested size: measured 7.855 x 7.9925 x 7.751 um at level 10
- [ ] `configure_mesh` derives the base cell as `diag / 40.0`, which on a 208.6 mm diagonal is
      5.214 mm, and 5.214 / 2^L is never the commensurate 7.7408 um. The base cell must be an input
- [ ] Raise an unoccupied gap in a declared stack into a GATE. The data is already in
      `sidecar["thin_gaps"]` and the build report said "Smallest gap between parts: 70 um (air
      between Interposer_1 and chip_substrate_3_1)" all along, and nothing read it. The existing
      fill check cannot catch it: "solids plus air fill the domain to 0.0e+00" passes, because air
      is a legitimate fill

### Landed 30 Nov, later: the ECXML gap rule, the sweep ladder, and the layer path

- [x] **A 2D plate was landing on whichever side of its plane had the bigger gap** - `d3d2346dd`,
      `804519862`, `7dcbff3f9`. The rule was right about the one real customer file and wrong
      about **fourteen** other configurations, every one built and measured. The void below a
      plane left as AIR; a plane inside a solid cutting 33.3% out of it; two plates in one gap
      coming out **SWAPPED**; a 3333 m sentinel and a 200 um wide plate both DROPPED from the
      mesh; 66.4% of a heat sink and 30.2% of an enclosure overwritten; a cylinder's bbox corner
      read as material; `-xy` built on the `+` side; a 10 um sliver of a neighbour setting a whole
      10 mm layer; a pin crossing 1% of a footprint deleting the plate; a plate over two stacks
      overwriting 43% of a lid; and `thickness_m 3.333e+09 um` of aluminium shipped as a
      conducting wall with no warning anywhere.

      **The plane's SIGN is not an instruction, and the customer's own file is the proof**: both
      its `solid2dBlock`s are `+xy` and they need OPPOSITE sides. A fix that honoured it would
      have broken the only real file we have. 24 tests, 22 failing on the branch's first commit,
      and the `.ecxml_lab` corpus is identical across all 34 files.
- [x] **Every unbuilt object was told it lies outside the air box** - `8ac6641b8`. One warning per
      reason now, out of each row's own `why`, and the view translates the schema's "solution
      domain" into the customer's "air box". On the parent commit a plate buried in a solid
      produced **no warning at all** while cutting 33% out of that solid.
- [x] **The sweep ladder said "one sweep covers the part" from an instrument that could not see
      the band** - `4699208f4`. Its resolution is `span / (steps - 1)`, which at 24 samples over
      the 41.836 mm plate is **1.8117 mm against a 1.500 mm fin band**, and it was never printed.
      A single band is never an unqualified pass now. 11 tests, all 11 failing before.
- [x] **The plate is 67,845,128 cells and the plan priced a background the chain does not build** -
      `a1c53c549`, and across every doc that published it in `8a5c89300`. `refuse_for_memory` was
      reading a figure 22% below the mesh it was about to build, so a plate needing a 137 GB box
      passed as a fit on a 107 GB one. 15 tests.
- [x] **A refuted route was still the plan of record in four places** - `eafb01386`. The Gmsh 2.5D
      recipe carries its refutation wherever it was presented as live, with the evidence named.

### The layer path, run end to end for the first time

- [x] **A layer pass CANNOT run in the same snappy invocation as a castellate-false mesh**, and
      that is measured rather than argued. Both names were tried and both added zero layers at
      exit code 0: `<fluid>_to_<solid>` does not exist yet, and the faceZone `fluid` gets
      `Cannot find any patch or group names matching fluid`, because `layerParameters` matches
      PATCH and group names only. There is no third name, because the pre-split root mesh carries
      exactly **one** patch (`domain_box`, 30,168 faces) and both faceZones are **EMPTY**
      (`names 2 ( fluid chip )` in the header against `faceLabels List<label> 0()` in each). The
      patch the layers belong on, `fluid_to_solid` with 25,916 faces, is made by
      `splitMeshRegions`.
- [x] **So the layers are a post-split pass of their own**: `castellatedMesh false; snap false;
      addLayers true;` per fluid region, on that region's own interface patch, which is the route
      the research sweep measured working. `--layers=N` on the devtool reaches it, which nothing
      could do before: the six mandatory keys went in without the path ever being run.
- [x] **A die gets no layers unless it is named.** The deliverable zones the coolant AND the chip,
      and a conduction problem through silicon has no boundary layer to resolve; running the pass
      over every zoned region would have put four layers on it. `layer_zones` is explicit and a
      name that is not zoned is a refusal.
- [ ] **The post-split pass has not yet produced a layer.** It is built and the chain reaches it;
      what it does to the conformal interface is the next measurement.

---

## 1. Already shipped

- [x] Review aid no longer deletes a finished mesh — `SLAB_CLIP_CEILING_CELLS`, commit `ce748c34`
- [x] A lost machine is not a settled failure — `no_progress`, commit `da51c07b`
- [x] Eight illegal faces no longer shown as "0" per million — commit `fa0ceafa`
- [x] The fake 97% hexahedra progress bar deleted — commit `fa0ceafa`
- [x] checkMesh's only Error class named honestly, bar of 0 stated — commit `fa0ceafa`
- [x] `mesh_ok` and `fatal` reach the customer panel — commit `a398ae13`
- [x] Nine browser assertions proving the panel really renders it — commit `9f9521e8`
- [x] api and worker containers rebuilt, fixes verified live
- [x] Salvage VM deleted, cloud clean

## 2. Parallel streams — committed in `762435fd`

- [x] checkMesh verdict is three states, not two — a check that died before its verdict no longer
      reads as clean; `fatal` gets `NO_VERDICT`; the invented zeros are guarded
- [x] Carry `unmeasured`, the verdict, the failed-check names and `max_cell_openness` home
- [x] Unreadable boundary file no longer passes the boundary gate
- [x] Undeclared coolant piece count publishes as unjudged instead of passing twice
- [x] Parallel transfer uses threads, not processes — recovers ~22 min that never once worked
- [x] A script that says which code is actually running (`devtools/env/running_code.py`)

## 3. Second wave — committed in `32deb181` and `abc85fa1`

All proven by reverting the sources and watching the new tests fail: 10 of 13 cad, 2 of 11 ui,
9 of 432 render, and all five surviving `13`-guards shown to fire when the thing they guard breaks.

- [x] **The join named nothing on the real customer file.** `_PRODUCT` demanded a quoted string
      where `ColdPlateAssembly_CLEAN.step` writes `$`, so it matched none of its six parts. And
      naming the product alone was never enough — `cad/regions` reads the OCCURRENCE. The real
      pair reported **16 regions for 25 bodies**; it now reports 25
- [x] An ECXML can contribute solids only, with the air built, checked, then dropped and recorded
- [x] The angle a layer pass ran at leaves the box (`layer_knobs.txt`: asked, used, nLayerIter)
- [x] 13 cells across: evidence written beside the constant, guards that fail if it is deleted or
      if an engine's own copy drifts. **No constant changed**
- [x] An error warning the number has not earned — the illegal-faces row is graded by its measured
      share. Count and bar of 0 stated either way; "worth acting on" only when the share earns it
- [x] A bar with nothing behind it is not a pass — `max`/`n_over`/`scale_to`/`max_count` omitted
      rather than published as the best possible reading of no measurement
- [x] Both hotspot producers agree on what `[]` means
- [x] **And the hotspot order is now a property of the mesh, not of how it was stored** — found
      while reconciling the held tests: ties broke on face id, so one 3-hex row read two ways
      named different worst faces. Now breaks on the quantised centroid
- [x] A decomposed case is skipped as decomposed, not as a missing points file

## 4. Next up, no blockers

- [ ] Deploy the mesh image — gets off the rolled-back digest `290bbc82189e`. **Nothing else
      ships until this does**
- [x] Carry the failed-check NAMES all the way to the panel, so "FAILED 5" says which five
      — they were parsed, carried onto RegionReport and across `native._as_dict`, then read
      by NOTHING: 0 mentions in `finalize.py` and 0 in `mesh_facts.py`, two independent
      stops. Published as `checkmesh_failed_names` (NOT under the count's name) and only
      when every region printed a verdict, so `[]` stays readable as "judged and clean"
- [ ] **MOOT under the body-fitted route.** Add a pre-layer checkMesh — and run both passes parallel, which is a net time **win**. This
      is also the measurement that would pin all five failed checks to the layer pass outright
- [ ] **MOOT under the body-fitted route.** Make `CONJUGATE_FINE_CELL_M` per-part instead of deployment-wide
- [ ] Viewer per-face heatmap skipped on every delivered mesh — the sentence is fixed, the
      underlying gap (no reconstructed `points`) is not
- [ ] Re-derive the retired 92% sentence out of old delivered records
- [x] Stop the worker deleting a box that is still producing output — `gce_vm.vm_state`
      asks GCE directly before anything is destroyed, and a box that answers RUNNING (or
      cannot be asked) is left alone on BOTH exits: the `gone` delete and the timeout one.
      The first version of the guard only reached the first, so a live box fell through and
      was deleted anyway with a different reason
- [ ] `limit_met` None lets an unmeasured run verdict clean — **REAL, and the naive fix is
      REFUTED. Do not just flag every None row.** The defect is real: `limit_met` returns None for
      an unmeasured row and says it "decides nothing", but `missed_limits` and `failed_gating` both
      select on `is False`, so a None row is in neither list and `verdict` falls through to
      OUTCOME_CLEAN. An unmeasured production limit is reported as a clean mesh, and an unmeasured
      GATING row slips through too whenever `valid` is True.

      WHAT WAS TRIED AND WHY IT FAILED. Flagging every None row as unjudged and returning CONCERNS
      passed 16 targeted tests and then broke three real ones. Measured on the FEA fixture in
      `tests/unit/engines/test_fea_results.py`, a mesh with every one of its six FEA numbers
      measured and met still had four None rows: `regions` (a CONJUGATE concept - a gmsh FEA mesh
      has none), `through_wall_min` (wall thickness, not about this mesh), `elements_under_floor`
      and `fatal`. `verdict_limits.inputs_for` emits the engine's WHOLE limit roster and leaves
      `measured: None` for anything the manifest does not carry, so it cannot tell "expected and
      could not be measured" from "does not apply to this mesh". Shipped, that turns nearly every
      real verdict into CONCERNS, because every manifest lacks some row of the roster - and a
      CONCERNS that always fires is worse than the defect.

      WHAT IT ACTUALLY NEEDS: `inputs_for` must mark a row as EXPECTED or NOT APPLICABLE, which is
      a decision about the limit roster and not a change to `verdict`. Only an expected-and-absent
      row may move the outcome.
- [ ] **STILL LIVE, and now the root cause.** Route `passage_resolution` so an engine is
      judged against its OWN rule. `engines/passage.py: PASSAGE_CELLS_ACROSS = 13` sits
      inside the customer's 12-15; the conjugate engine ignored it, sized from
      `CELLS_ACROSS_BY_FIDELITY` (4-8) and reported the shortfall UNGATED. That is how we
      came to quote 4 across to a customer who wanted 13
      (`CELLS_ACROSS_BY_FIDELITY`, standard 5) and not the tet-derived 13 it does not size from.
      The mesh delivered 10.5 across — **double its own engine's target**

## 5. Mesh quality — the honest state

**No mesh-quality change has landed.** Everything above makes the mesh honestly *described*, not
better. What follows is what the measurements actually allow.

- [x] ~~Commensurate lattice / drop the 3x stretch~~ — **REFUTED, do not do.** We already run
      pitch/8 with the same background, same thin cell and the same `scaleY 3` as the hand mesh
- [x] ~~`featureAngle` 180 single-variable run~~ — **REFUTED, do not spend a VM run.** fa180
      misses **three** floors, not one: kept-of-offered 90.84/91.11/91.09 vs 95.0, thickness
      71.8/71.9 vs 75.0, 229.9/239.4 faces-in-error per million vs 200.0. It does not remove the
      loss, it moves it out of the first addition and into repair
- [x] ~~Try bl8's layer dictionary~~ — **REFUTED, already on disk.** A full diff against
      production is three trivial hunks and a byte-identical `meshQualityDict`. Three production
      runs at that exact dict landed at 2.25 layers
- [x] ~~`MIN_THICKNESS_OF_STACK` / `nBufferCellsNoExtrude` not reaching the dict~~ — **checked,
      no defect.** Both reach it (`layers.py:709`, `:947`, `:959`); the logs showing `3e-06`
      predate `4cc09eb2`, which is what replaced it
- [ ] **MOOT under the body-fitted route** (cfMesh's own layer pass). The 28x isolated-point gap: 2,371,211 isolated points where
      extrusion stopped on ours against 82,412 on bl8, with near-identical interface face counts
      (16,582,198 vs 16,619,777). The difference is in the mesh the layers grow ON, not the layer
      settings — 15 configurations swept, every shipped value verified as reaching the dictionary.
      Chasing it needs a measurement run, not an edit
- [ ] **MOOT under the body-fitted route.** Tighten the solid's fine band to 3.5 cells — ~8.4M cells recovered

**And the trend runs against us with resolution**, which is why the 2-across sweep's "failure
modes eliminated" never transferred: 2 failed checks at 2 across, 4 at 8 across, **5 at delivery**.
`featureAngle` excludes a fixed FRACTION of faces by angle; the absolute defect count scales with
the number of staircase steps, and a finer mesh has more of them.

## 6. Your call — these change a shipped verdict

- [x] ~~Make illegal faces gate~~ — **DECIDED NO, 30 Nov.** Corintis's acceptance test is that
      the mesh CONVERGES for a CHT case. Ten faces in 752 M (1.3e-8) cannot stop a solve, so
      gating on them would refuse a mesh that passes the real criterion
- [x] ~~Apply the non-orthogonality limit of 70~~ — **DECIDED NO, 30 Nov.** 9 faces over 70 of
      103M, max 72.3; solvers carry that on non-orthogonal correctors. A convergence run is the
      evidence, not a threshold we invented. Non-orthogonality is still the one checkMesh number
      that is a real proxy for solvability, so it stays reported and watched

## 7. Plate + chip, the actual goal

- [x] **Does the existing multi-file upload already join them? YES.** Measured: plate STEP +
      chip STEP → 200, one 25-solid assembly, intake read it end to end and counted all 25
- [x] **Fix the text-join naming** — was 16 regions for 25 bodies, nine chip bodies with no
      region at all. Now 25. Commit `32deb181`
- [x] **Let an ECXML contribute solids only, with no air region.** Commit `32deb181`
- [ ] Give the physics sidecar a durable home — materials, powers, fans and vents vanish silently
      when the ECXML is joined at upload
- [ ] Placement must become a post-scout step — the join runs inside the upload request, but the
      inside-space map that derives the parting face arrives 225 s later
- [ ] Derive the chip placement rather than hand-setting it — the quarter turn, the centring and
      all three checks are derivable; only the microchannel band was hand-set, and the scout
      already measures it
- [ ] Four-region box domain: coolant, plate metal, chip, air. Concatenated shells are refuted; a
      box with zones is the only thing that meshes
- [ ] Reviewer, delivery and viewer for 4 regions and 3 interfaces

## 8. Open anomalies, found and not yet chased

- [ ] Scout reports `size_mm [177.5, 101.25, 101.0]` on the joined part; the real bbox is
      177.509 × 106.632 × 101.009. Middle axis short by 5.38 mm, and `"pieces": 14` against 25
      solids. Something drops part of the chip from the measured skin
- [x] ~~`vmtk` ships a declared wall name only in the review surface; the polyMesh still
      says `wall`~~ — **fixed `45701cd4`.** `export_openfoam_case` now asks
      `workspace_facts.contract_wall_patch`, the same reader snappy uses, instead of
      hardcoding the engine keyword into `$PhysicalNames`. The engine's own CellEntityId 1
      tag stays "wall" — `gates.py:129` and `review_targets` match it exactly. Five tests
      read the delivered `mesh_volume.msh`, not the declaration
- [ ] The planner cannot reach 25.1578 um on its own — `plan_two_scales` derives twelve reachable
      values and defaults to 22.0035. 25.1578 is reachable only through the deployment-wide
      `CONJUGATE_FINE_CELL_M`, so the delivered resolution is not reproducible from the part
