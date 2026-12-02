# CRS v5: why broken dev files stay unrepaired (paired wave snap-nrm-202611290944)

Analysis only. No code changed, nothing was rerun. Source: the wave's rows, `EXCLUDED.json` and `events.jsonl` for all
12 v5 shards (shard 10 comes from the `attempt_r10a` rerun, which `merged-dev` does not include) and all 10 search_ai
shards, from `gs://dev-crsv3-transfer-224734058693/eval/snap-nrm-202611290944/partial-sync/out/`. The commit is
`7c00602ed` (no rigid movement limit, with fix M's thin-wall check sizing). Rows are deduplicated by sha256, and
`rows.jsonl` wins over `rows.partial.jsonl`. Input STEP files were downloaded for the examples, and only their
headers were read.

## 0. Headline numbers and how they were counted

| | v5 | search_ai |
|---|---|---|
| dev files | 150 | 150 |
| not counted: EXCLUDED (checker failed / file wall / out of scope) | 24 (15 / 7 / 2) | 16 (8 / 6 / 2) |
| not counted: inconclusive rows | 7 | 2 |
| clean inputs | 10 | 10 |
| **broken and conclusive** | **109** | **122** |
| clean output (valid, and 4/4 meshers pass) | 35 | 32 |
| of which volume changed by more than 10% | 3 (41808f598524 x1.155, c79b8deb8e62 x1.107, e64716266634 x1.86, bbox x1.91) | 1 (448d830578c7 x1.155) |
| **unclean output (analysed below)** | **74** | 90 |

- The brief quotes 35/110 and 33/123. Recounting from the rows gives 35/109 and 32/122. Both arms are off by one in
  the same direction, so the summary probably counted one file differently. Nothing below depends on that file.
- The brief's definition of "repaired" excludes volume or size changes over 10%. Under it, v5 repaired 32 and the 3
  flagged files above also count as not repaired. The spec's gaming flag is >25% volume / >10% bbox shrink, and only
  e64716266634 trips it. The 3 flagged files are clean, so they are listed here and not given causes below.
- 13 of v5's 35 clean files came from the fallback (search_ai), 10 of those from the start state. The class loop on
  its own produced 22.
- 74 unrepaired files, but 68 distinct parts. 7 files are one 477-face, 7-solid shaft-in-bore geometry: 37b6afa4cf69,
  4c1fc7d5579d, 985de5aaaaab, bbd860fa0f5a, ce546aef9bd0, e63710eae340, f9501251fb30.

## 1. Primary cause per unrepaired file (the 74 conclusive broken files)

Rule, applied in order. (1) If the output is still layer-1 invalid, the cause is **invalid B-rep left**. (2) If every
located defect was fixed, it is **fixed all located, still failing**. (3) Otherwise, read the class loop's skip
reasons for the defects left. If skips for time (`wall`, `slice`, `cluster_cap`) are at least as many as all other
skips, the cause is **timed out**. If most skips are `no_survivor` (candidates entered the heats and every one
failed), it is **aimed, no candidate survived**. If most are `unaimable`/`no_entrant`, it is **unaimable**.

"Stopped on the wall" is not a useful bucket on its own. 71 of 74 rows carry `stopped_on_wall`, because the fallback
always runs search_ai until the file wall. So "timed out" here means the **class loop** ran out of time before it
could play the defects left.

| Primary cause | Files | Distinct parts | Notes |
|---|---|---|---|
| **Aimed, no candidate survived** | **33** | 30 | Every class-menu op either declined (`not_applied`) or ran and left the defect (`still_there`) |
| **Invalid B-rep left** | **26** | 26 | 23 still carry `overlap_self_intersection`. In 17 the class loop ran out of time before the overlap pairs were played, 8 had no surviving candidate, 1 was unaimable (open shell) |
| **Timed out (class loop)** | **14** | 11 | Valid output. The defects left were stopped by the tournament slice or the file wall. 4 of the 14 are the shaft-in-bore duplicate |
| Fixed all located, still failing | 1 | 1 | 263d5e2d5bab: both located defects fixed, panel 1/4 (low_quality SICN + HXT) |
| Nothing located | 0 | 0 | Every file had at least one located defect |
| Unaimable (primary) | 0 | 0 | Present as a secondary reason in 4 files (5e9f31e673fd, bc860ab1a1e1, dc2db5e7868f, 5abbaf0b5508) |
| Loss guard refused | 0 | 0 | No delivered output refused. 11 heats in these files were refused for `catastrophic_loss` (body lost), all in overlap tournaments |
| Checker failed / inconclusive (inside the 109) | 0 | 0 | Not counted by definition. See the out-of-denominator table below |

Cutting across the buckets:

- **Time limited at all** (at least one `wall`/`slice`/`cluster_cap` skip): 36 files. 31 of them are mostly limited
  by time. On large multi-body files the time goes before the class loop starts. 9d0d49a626e9 spent 789 s in
  pre-round (heal, conformal pass, first diagnosis) and 0 s on repairs. In 1b6481c3ecd0, all 151 overlap pairs went
  unplayed.
- **At least one class fixed and still failing** (the closest match to step 15's "repaired but still failing"): 32
  files.
- **Any `no_survivor`**: 58 files. Over all the heats in the 74 files: 549 `not_applied`, 272 `still_there`, 214
  `survived`, 39 `new_defect`, 11 `guard_refused`.

Defect classes left unrepaired (a file can carry several):

| Class left | Files | Sole class left |
|---|---|---|
| facet_crossing_local | 32 | 11 |
| low_quality | 32 | 11 |
| overlap_self_intersection | 25 | 0 |
| close_faces | 22 | 8 |
| open_shell_volume | 9 | 0 |
| surface_crossing | 8 | 3 |
| invalid_brep_tolerance | 6 | 0 |
| closed_periodic_face | 5 | 0 |
| unknown | 3 | 0 |

38 files are left only with in-body classes (close_faces, facet_crossing_local, low_quality, closed_periodic_face),
and 36 of those are valid. Overlap is never the only class left: fixing validity alone repairs almost nothing, though
it is a prerequisite for 23 files.

### Out of the denominator (also unrepaired, not in the 109)

| Cause | v5 files | search_ai on the same files |
|---|---|---|
| Inconclusive row (no verdict on the output) | 7 | 4 unclean, 2 inconclusive, 1 excluded |
| Checker failed: a panel member failed for pool reasons | 7 | 5 unclean, 2 excluded |
| Checker failed: `InconclusiveVerdict` (staged state could not be judged) | 3 | 3 excluded |
| Checker failed: `PanelWallExhausted` (no time left to start a panel) | 4 | 2 unclean, 2 excluded |
| Checker failed: `check_valid` timed out at 900 s | 1 | excluded too |
| File wall (1800 s to 4632 s) | 7 | 3 unclean, 4 also file-walled |
| Out of scope (unbounded geometry) | 2 | same |

That makes 29 unmeasured broken files for v5 against 16 for search_ai. search_ai cleaned none of them, so the repair
headline is not hiding v5 wins. But v5 loses about twice as many files to measurement as search_ai, and that is
lever 1 ("every file finishes") not yet done.

## 2. Final mesher verdicts on the unrepaired files

Taken from the deliver-phase panel (59 files). For 8 files the delivered state was not re-paneled, so the verdict is
approximated by the last full panel with the same pass count. 7 files have no usable panel. `capped_after_doom`
means the member ran after the panel was already doomed and hit the 60 s cap. It is **not a verdict**, so it hides
how gmsh_alt and netgen did on about half the files.

Layer-1 valid outputs (48 files: the timed-out, no-survivor and fixed-all buckets):

| Member | pass | crossing (`overlapping_facets` / `edge_through_face` / HXT `other`) | low_quality (SICN < 0.01) | other kinds | capped, no verdict | no panel |
|---|---|---|---|---|---|---|
| gmsh_prod | 5 | 21 (HXT "3D mesh failed") | 12 | periodic 1 | 4 | 5 |
| gmsh_default | 4 | 32 (21 overlapping facets, 10 segment-facet, 1 two facets intersect) | 6 | periodic 1 | 0 | 5 |
| gmsh_alt | 8 | 0 | 14 | no_volume 3, periodic 1 | 17 | 5 |
| netgen_occ | 15 | 0 | 2 | OCC triangulation / meshing failed 7 | 19 | 5 |

All 74 files: gmsh_prod HXT 30, low_quality 13, periodic 4, open_loop 2, import 1. gmsh_default overlapping facets
26, segment-facet 14, low_quality 10, periodic 3, open_loop 2. gmsh_alt low_quality 17, no_volume 3, open_loop 2,
periodic 2. netgen OCC-triangulation/meshing failed 17, low_quality 3, crash 1.

By dominant failure family (topology > periodic > crossing > netgen > quality): **crossing 41**, quality-only 10,
topology 6, periodic 5, netgen-only 5, no panel 7. **gmsh_default is the most common blocker: it fails on 42 of 48
valid outputs, almost always with a crossing.** Near misses at 3/4: 84148b671b4f and 7ab61ea7d641 (gmsh_prod SICN
only), f3819472cf82, and the invalid 532be4434c61 and cdb59a085a33.

## 3. search_ai on the same files

- **search_ai repaired 0 of v5's 74 unrepaired files.** Both arms are clean on the same 32 files. v5 alone cleaned 3
  more: bcf201b55323 and 78cbab541afb (the fallback run from the class-repaired state) and 532f9baa4a9d (search_ai
  hit its file wall).
- On the 74, search_ai's own outputs are as stuck: 46 valid but unclean, 28 invalid, and one (782680a42964) kept
  0.8% of the volume. So the 74 are not a gap between the arms. Neither arm's operation set gets through them.
- Inside v5, the fallback "improved on the class loop" on 19 of the 74 but cleaned none of them.

## 4. Examples

All ABC inputs are AP214 (`AUTOMOTIVE_DESIGN`), metre units, and 2018 Onshape translations. The STEP counts below
come from the header and entity scan only.

### Invalid B-rep left

- **9d0d49a626e9** `abc/0052_00520702_589e0c6497e5700f6ce179d1_step_000.step`. 36 solids, 1064 faces, 68 B-spline
  surfaces. Budget scale 2.1, file wall 3779 s. Meshers: gmsh_prod "HXT 3D mesh failed". gmsh_default "Invalid
  boundary mesh (overlapping facets) on surface 11 surface 11". What v5 tried: pre-round took 789 s. The conformal
  pass cut B13 by B20 and overlaps went from 7 to 6. Then the 3 body-overlap clusters (B15+B16+B34, B18+B36,
  B19..B22) and 4 facet crossings were "not attempted [the file's wall]", with 0 s spent on repairs. The diagnosis
  share of the wall also cut its measurement short. The fallback search_ai ran 1260 s, not clean.
- **1b6481c3ecd0** `abc/0061_00610091_0eac20cb919cf7202186d939_step_000.step`. 158 solids, 2247 faces, 153 B-spline
  surfaces. File wall 4948 s. Meshers: gmsh_prod "Impossible to mesh periodic surface 1704". gmsh_default "PLC Error:
  A segment and a facet intersect at point". What v5 tried: the conformal pass took overlaps from 153 to 151, then
  "151 of 151 pairs not played: the class loop's wall has ended". On the periodic face, split_closed was not checked
  (1 s left), rebuild_seam declined ("no seam off its surface"), and split_angle made the shape invalid. The fallback
  ran 1649 s plus 146 s, not clean.
- **3f2c63722646** `abc/0061_00610541_78c1575a5d7590cb833fd693_step_000.step`. 1 solid, 470 faces. Meshers:
  netgen "NgException: Meshing failed!". The gmsh members were capped. What v5 tried: on the self-intersection,
  fragment_drop_small declined 3 times ("nothing_left: every piece is under the threshold"). On the near-coaxial pair
  F338/F459 (0.1 mm apart, h 8.6 mm), split_aligned, split_angle and split_by_proximity all left it "still there",
  tweak had no parameters (one body), and defeature removed nothing.

### Aimed, no candidate survived

- **0522f1987786** `abc/0052_00526588_ae911af3880ea83f28728e58_step_000.step`. 1 solid, 847 faces, all analytic.
  Valid, panel 0/4. Meshers: gmsh_default "Invalid boundary mesh (overlapping facets) on surface 234 surface 407".
  The other three were capped. What v5 tried: the defect is a close_faces **thin wall**, F156/F177 0.294 mm apart
  with h 10.13 mm, so t/h = 0.03, below fix M's 0.1 threshold, yet still failing. split_angle and split_aligned had
  nothing to divide, defeature removed nothing, tweak had no parameters (one body), and split_by_proximity left it
  "still there (77.7 s)".
- **84148b671b4f** `00521046/00521046_589e2cfbdd79ff0fc41309a8_step_018.step`. 1 solid, 70 faces. Panel 3/4, a near
  miss. Meshers: gmsh_prod "minimum SICN 0.0004316 is below 0.01". What v5 tried: on the low_quality sites,
  remove_small and split_by_proximity "survived" ("gone"), but the worst element only **moved** 8 to 30 mm. On
  E331 (0.905 mm edge), remove_small caused brep_invalid, collapse_edge caused self_intersection, and
  split_by_proximity left it "still there". split_by_proximity was repeatedly "not BRepCheck-valid".
- **cfe077313b04** `occt/trj4_s1-ug-214.stp`. AP214, mm, 8 solids in STEP (11 in the part), 105 faces. Panel 1/4.
  Meshers: gmsh_prod "HXT 3D mesh failed". gmsh_default "PLC Error: A segment and a facet intersect at point". What v5
  tried: on the surface crossing, conformalise declined (cut/fragment degenerate) or left it "still there".
  imprint_crossing declined ("no face crosses the target faces"), unify_same_domain made no change, and defeature
  introduced new body_overlap on B1/B4 and B1/B5.

### Timed out (class loop)

- **f9501251fb30** `abc/0055_00555512_58adf189df48ba0f834d4e71_step_000.step`, and 6 more files of the same geometry.
  7 solids, 477 faces. This is the spec's C23 shaft-in-bore example. Panel 0/4. Meshers: gmsh_prod HXT 3D failed.
  gmsh_default "overlapping facets on surface 314 surface 450". gmsh_alt "minimum SICN 0.0001012". What v5 tried: the
  facet_crossing_local defects are "facets cross F376-F370 (adjacent), cause sliver". split_angle and defeature left
  them "still there", unify_same_domain made no change, and defeature timed out at 106 s. That was the slice. The
  sliver row has no merge_sliver. The fallback ran 842 s, not clean. Across the 7 duplicates the same failure is
  recorded as either "timed out" or "no survivor", depending on whether defeature hit the slice.
- **fa37bbd5673b** `abc/0053_00539618_58a6d600ebf14d0f8e1e94e1_step_008.step`. 5 solids, 458 faces. Meshers:
  gmsh_prod HXT 3D failed, gmsh_default segment-facet intersect. What v5 tried: conformalise left it "still there
  (82 s)" and then timed out four times at 1 to 3 s worker caps. imprint_crossing declined. unify_same_domain and
  defeature left it "still there", and the last defeature was not checked (3 s left).
- **7e626274654e** `abc/0057_00578194_02db97dfc9db7d283d359af0_step_000.step`. 41 solids, 2639 faces. File wall
  5199 s. Meshers: gmsh_prod HXT 3D failed, gmsh_default segment-facet intersect. What v5 tried: collapse_edge removed
  two 0.0022 mm edges (164 s and 118 s each), and then the wall stopped the remaining close_faces and low_quality
  defects. The fallback ran 1733 s, not clean.

### Out of the denominator

- **d0053d087084** `abc/0052_00521989_589ed79ccbc1f90fc89a1c02_step_000.step`. 46 solids, 1836 faces, 190 B-spline
  surfaces. "file_timeout: file wall clock 4632.3s exceeded". search_ai also hit its file wall.
- **07edbf934b8f** `abc/0051_00515810_589bdec38006660f7f91d8e2_step_014.step`. 4 solids, 49 faces. "inconclusive:
  the output had a panel member fail for pool reasons". This is a small part lost to infrastructure.

## 5. Candidate fixes, ranked by files unlocked

"Sole" counts files where the fix's class is the only one left, a plausible maximum if the fix works there.
"Ceiling" counts every file that carries the class. Nothing was rerun, so these are upper bounds, not predictions.

| # | Fix | Sole / ceiling | Effort | Scope |
|---|---|---|---|---|
| 1 | **In-body crossings on adjacent slivers** (`facet_crossing_local`, cause sliver). The sliver row is `defeature, unify_same_domain, split_angle` and has **no merge_sliver or collapse_edge**, although both exist (low_quality) and collapse_edge survives heats. Add them, then fix defeature's timeouts on these parts | 11 / 32 | Small (half a day for the menu row) to medium (if merge_sliver needs its own work on adjacent slivers) | In scope: lever 4 sliver merge, existing ops only |
| 2 | **low_quality that moves around**. Heats score "gone" when the worst element moves 8 to 30 mm away, but the panel still fails SICN < 0.01. Iterate until the worst element stops moving, and stop split_by_proximity from producing invalid shapes and remove_small/collapse_edge from introducing new defects | 11 / 32 (10 quality-only panels, 2 near misses at 3/4) | Medium | In scope: step 10 |
| 3 | **close_faces above the fidelity bound**. 15 measured pairs: near-coaxial gaps of 0.9 to 6 mm and thin walls of 0.01 to 1.5 mm, at a median gap of 3.6% of h. Splits leave them "still there" 106 times, and tweak cannot run on one body 25 times. (a) Thin walls that still fail under fix M: 0522f1987786, b30914ae595a, e8ed99fcd877, f3878a48db8c, 557c3c0563c1, 7918be4052b3. 557c3c0563c1 is at 0.23 h, above fix M's 0.1 h; the rest are below it, so find out why sizing did not take. (b) Air gaps between bodies: fix M deliberately leaves these to the repair, but sub-bound snapping (2026-11-26) does not reach gaps of 1 to 6 mm | 8 / 22 | (a) Small to medium. (b) Needs an owner decision: proximity sizing for air gaps, or re-surfacing | (a) In scope (fix M follow-up). (b) New direction |
| 4 | **Overlap throughput on multi-body parts**. Resolve a whole cluster in one General Fuse and keep or drop by volume, not per-pair tournaments with local checks. Bound pre-round (789 s on 9d0d49a626e9) | 0 / 25 (17 of the 23 invalid files with overlaps never got to it) | Medium | In scope: step 8 and lever 1. A prerequisite: unlocks validity, rarely cleanliness on its own |
| 5 | **Surface crossing location**. imprint_crossing declines because the point the mesher printed never becomes a face pair. Defeature adds body overlaps, and conformalise times out at a 1 to 3 s worker cap | 3 / 8 | Medium | In scope: step 9 |
| 6 | **Measurement losses** (pool-reason inconclusives, PanelWallExhausted, InconclusiveVerdict, 7 file walls) | about 0 to 2 repairs, 29 files measured again | Small to medium | In scope: lever 1 |
| 7 | **Class loop vs fallback time split**. The fallback cleaned 0 of the 74 while 31 were mostly limited by class-loop time. But the fallback produced 13 of the 35 repairs, 10 from the start state, so the split cannot simply be moved | 2 to 5 of the 14 timed out | Small (configuration) | Owner decision ("class loop 50% of wall; fallback always runs") |
| 8 | **Local re-surfacing** of in-body regions where every op declines | up to 38 files left only with in-body classes (36 valid) | Large | New direction, deferred in the spec |

Top 5 by plausible maximum: (1) sliver row 11, (2) low_quality convergence 11, (3) close_faces 8 (6 of them thin
walls under fix M), (5) surface crossing 3, (7) time split 2 to 5. Fix 4 unlocks almost nothing on its own but
blocks 23 files, so it pairs with 1 to 3.

## 6. What changed since the step-15 why-analysis

| | Step 15 (old strict metric) | Now (valid + 4/4, fix M check sizing) |
|---|---|---|
| Unclean files analysed | 107 | 74 (of 109 conclusive broken) |
| Repaired but still failing | 53 | 32 with at least one class fixed. 1 has every located defect fixed |
| Timed out | 28 | 14 primary on valid outputs. 31 mostly limited by class-loop time, counting invalid ones. 36 hit a time skip at all |
| Unlocated | 13 | **0**. Every file has located defects (brep facts plus mapping mesher failures to classes) |
| Unaimable | 11 | **0** primary, 4 secondary. The 7 previously unaimable ops are wired |
| New dominant bucket | none | **Aimed, no candidate survived: 33.** The question has moved from "can we aim" to "does the op actually remove the defect" |
| Invalid B-rep left | not separated | 26, mostly overlap pairs in multi-body parts that were never played |

The two are not directly comparable. The clean definition changed (faithfulness no longer gates), and fix M changed
the check meshers (thin-wall sizing raised input-only clean). The movement is still clear: location and aiming are
solved. The blockers now are op effectiveness on in-body crossings and slivers, quality that does not converge, and
time on large assemblies.

## Appendix: the 74 files

Bucket: N = aimed, no survivor. I = invalid B-rep. T = timed out. F = fixed all located. Panel = out/4. Classes =
classes left unrepaired.

| sha12 | faces/solids | bucket | panel | classes left |
|---|---|---|---|---|
| 01413e3ff099 | 265/19 | I | 2 | low_quality, overlap |
| 0522f1987786 | 847/1 | N | 0 | close_faces |
| 0e8e2236c74f | 504/2 | T | 0 | facet_crossing_local |
| 1b6481c3ecd0 | 2247/158 | I | 0 | periodic, overlap, surface_crossing |
| 1e6f8d8e11c7 | 1705/62 | I | 0 | close, tol, low_q, open_shell, overlap |
| 263d5e2d5bab | 74/4 | F | 1 | none |
| 32ca3e9a6e9a | 149/2 | I | 0 | close, tol, overlap |
| 37b6afa4cf69 | 477/7 | T | 0 | close_faces |
| 3e7c2a1197c3 | 629/8 | I | 0 | close, facet, low_q, overlap, surface |
| 3f2c63722646 | 470/1 | I | 0 | close, overlap |
| 448333aaadf6 | 17/2 | I | 1 | facet, overlap, surface |
| 4be89ef716e4 | 80/2 | I | 0 | facet, overlap |
| 4c1fc7d5579d | 477/7 | T | 0 | facet |
| 4edc147fba72 | 280/5 | I | 0 | facet, overlap, surface |
| 4ef8e443ffa2 | 84/11 | I | 0 | close, overlap |
| 532be4434c61 | 147/2 | I | 3 | close |
| 557c3c0563c1 | 124/1 | T | 0 | close, facet, unknown |
| 5abbaf0b5508 | 286/1 | N | 0 | facet, unknown |
| 5e9f31e673fd | 421/11 | I | 0 | periodic, facet, open_shell |
| 6109dea12cc5 | 747/13 | I | 0 | low_q, overlap |
| 615e4cde0518 | 226/10 | N | 2 | low_q |
| 67a0c04ed27a | 114/5 | N | 1 | facet |
| 6892359075ba | 230/3 | T | 1 | surface |
| 68ef8f5e662d | 1767/58 | I | 0 | facet, tol, low_q, open_shell, overlap |
| 695d74ca7fa6 | 90/1 | N | 0 | facet, low_q |
| 6d1c4eab6f18 | 446/12 | N | 0 | facet |
| 722c122c9b80 | 843/5 | N | 1 | low_q |
| 733142fc27a9 | 601/24 | I | 0 | periodic, facet, low_q, open_shell, overlap |
| 75e9d59b46e2 | 104/1 | N | 2 | facet, low_q |
| 7613ed549d9a | 49/1 | N | 2 | low_q |
| 782680a42964 | 1636/1 | I | 0 | tol, low_q, open_shell, overlap |
| 7917f3122cae | 226/14 | N | 1 | facet, low_q |
| 7918be4052b3 | 2452/134 | I | 0 | close, overlap |
| 7ab61ea7d641 | 214/1 | N | 3 | low_q |
| 7b13ec12fee5 | 146/11 | I | 0 | close, overlap |
| 7e626274654e | 2639/41 | T | 0 | close, low_q |
| 7f07861fcd0f | 36/1 | T | 2 | low_q |
| 80c009cb7456 | 418/23 | N | 0 | close |
| 84148b671b4f | 70/1 | N | 3 | low_q |
| 85ab4da1c72c | 268/1 | T | 0 | facet |
| 985de5aaaaab | 477/7 | N | 0 | close |
| 9ceb64b12b9c | 1514/9 | I | 0 | facet, overlap, surface |
| 9d0d49a626e9 | 1064/36 | I | 0 | facet, overlap |
| a0bc55165678 | 269/1 | N | 0 | low_q |
| a2807f9a2fef | 157/3 | N | 1 | facet, low_q, open_shell |
| af9fc48e7581 | 211/23 | N | 1 | facet |
| b102922dbd8e | 220/3 | N | 1 | close |
| b13ba9c6a96e | 156/1 | N | 0 | facet, low_q |
| b25999e0f8be | 7/1 | T | 2 | close, periodic, low_q, overlap |
| b26a079a5e88 | 352/1 | N | 1 | low_q |
| b30914ae595a | 713/11 | N | 0 | close, facet, low_q |
| bbd860fa0f5a | 477/7 | N | 0 | facet |
| bc860ab1a1e1 | 10/1 | N | 1 | facet, open_shell |
| bff959ced3a0 | 584/5 | I | 0 | facet, tol, overlap |
| cbe8c3abc11c | 548/5 | N | 0 | close |
| cdb59a085a33 | 518/1 | I | 3 | low_q |
| ce546aef9bd0 | 477/7 | T | 0 | facet |
| cfe077313b04 | 138/11 | N | 1 | surface |
| d4158ed46a3f | 139/1 | N | 2 | low_q |
| d45c51096902 | 818/2 | I | 0 | low_q, overlap |
| d6d8f9b3439b | 406/1 | N | 2 | low_q, open_shell |
| dc2db5e7868f | 178/11 | N | 0 | facet, overlap |
| de9ad40118a4 | 114/7 | N | 0 | low_q |
| e357818b22f8 | 44/5 | T | 1 | close, periodic |
| e533d000aa34 | 2244/27 | I | 0 | tol, overlap, unknown |
| e63710eae340 | 477/7 | N | 0 | close |
| e8ed99fcd877 | 1359/3 | I | 0 | close, low_q, overlap |
| e91b70f1e37c | 47/2 | N | 1 | facet, low_q |
| f1eef4cd072e | 294/1 | N | 0 | low_q, open_shell |
| f3819472cf82 | 223/3 | N | 3 | facet |
| f3878a48db8c | 1187/20 | I | 0 | close, low_q, overlap |
| f62ed385ec02 | 4/1 | T | 2 | facet |
| f9501251fb30 | 477/7 | T | 0 | facet |
| fa37bbd5673b | 458/5 | T | 0 | surface |
