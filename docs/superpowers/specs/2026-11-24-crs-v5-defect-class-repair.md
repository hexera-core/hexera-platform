# CRS v5: defect-class repair (owner-approved redesign, 2026-11-24)

## Why
v4's general search over ~20 operations stopped scaling. A sweep with up to 2 hours and 3 steps per file found zero extra clean files. Most of the last day's bugs were in the machinery around repair (harness, caches, bookkeeping, agent hand-offs), not in geometry. The real progress came from diagnosing specific defects and writing one targeted repair for each. Example: crossing facets on a near-coaxial shaft and bore, fixed by the aligned split. v5 is shaped like Raymond's simplification work: recognise, repair with a dedicated operation, verify cheap-first, keep or revert.

## Goal and rules (owner decisions; updated 2026-12-02)
- Clean = valid + meshes on all four meshers with their shipped settings (prod gmsh, default gmsh, alt gmsh, Netgen). Never tune the meshers to make files pass.
- Success is "clean AND still the same part". This supersedes "faithfulness is reported, never gating" and the gaming-flag thresholds (>25% volume, >10% bbox shrink): see AGENTS.md "CRS rules" 2-4 (owner, 2026-12-01 / 2026-12-02). Same part = metrics (body count after intended joins and drops, each real bbox axis within ±20% or 2 mm, union volume within 30%, each removed feature under max(2 mm, 1% of the diagonal)) plus a verifier agent whose judgment wins; the only hard floor is a mesh-invalid output. Plan: `2026-12-02-crs-v5-lenient-rules-plan.md`.
- Safety guards stay: degenerate-Boolean and inside-out refusal. The catastrophic-loss check (<10% of the volume, area or bbox kept) becomes a strong fail signal for the same-part verdict instead of a refusal on its own.
- No merge to main, no deploy, no prod flags. Held-out split sealed; one run only, after a freeze tag.
- Feature first: no full test suites before merges; tiny targeted tests only.
- Count DISTINCT PARTS, not files (dev_v2 contains duplicate geometries).

## Pipeline (one path)
1. Read the input and run the staged healer (as in v4, with today's time fixes).
2. DIAGNOSE: one full check. Every failure becomes a defect with a CLASS, a LOCATION (faces/bodies/points, from layer-1 findings and the meshers' parsed output) and a CAUSE measurement (gap, clash depth, angle, segment count...).
3. For each defect in priority order (validity first, then mesh), apply the class's DEDICATED REPAIR, with parameters computed from the measurement. Verify LOCALLY (touched bodies/region only). Keep it if fixed and nothing new broke; otherwise try the class's next repair (max 2), then mark the defect unrepaired with a reason.
4. One full four-mesher check at the end. Re-diagnose and loop, max 3 rounds.
5. Fallback: if the file isn't clean and time remains, run the v4 AI search (search_ai) from the best state, so v5 is never worse than v4's best.
6. Deliver through the safety guards. Write a readable trace: defect -> cause -> repair -> result.

## AI role (narrow)
- Classify defects the rules can't classify (with a short description), and choose between a class's repairs when the rule is ambiguous. No open-ended search except inside the fallback.
- Cap: $1 per file.

## Defect classes (ordered by distinct parts blocked; each gets an owner)
1. Coarse-facet crossing: near-coaxial/near-tangent curved faces with a tiny gap (shaft in bore). Repair: split_aligned (built).
2. True surface crossings / edge through face (meshers report a point). Repairs: imprint/split along the intersection, unify near-coincident faces, refit a thin wedge.
3. Overlapping bodies + self-intersection on the same parts. Repairs: fuse with re-heal, fragment and drop slivers, cut chosen by volume; face rebuild from boundary for a self-intersecting face.
4. Low-quality elements (slivers, narrow faces, tiny edges). Repairs: remove_small at measured width, merge sliver into neighbour, collapse tiny edges.
5. Unknown: AI-classified, reviewed weekly into new classes.

## Measurement (frozen, no new tools)
- The fast loop (dev subset) after each merge batch; full dev_v2 wave every few hours, on the two-region launcher.
- Per class: distinct parts fixed / distinct parts in class. Overall: clean distinct parts, regressions (must be 0), time per file, timeouts (target <=5%).
- Baseline to beat: v4's search_ai (39/102 clean files).

## Owner decisions 2026-11-24 (after the v4 post-mortem)
Full design, post-mortem, prior art and predictions: Claude Doc "CRS v5 - Defect-Class Repair: Design".
- Build plan adds four levers (target 70-80% of dev files clean, v4 search_ai 27%):
  1. Every file finishes: parallel panel members, wall-aware panel start, "checker failed" is an outcome not a defect.
     Large parts get a larger budget: file wall and per-mesher timeout scale with part size, up to 3x base (rule set
     from the paired baseline's wall-vs-size data).
  2. Conformal assembly pass before any class repair (Cubit order): misalignment check, fuzzy General Fuse imprint at a
     tolerance stepped from measured gaps and capped below the smallest real gap, overlap check, Boolean by volume.
  3. Reliable coarse-crossing repair: gap-vs-sag test at shipped settings, shared-angle split with segments from the
     measured cause; extend from coaxial pairs to any close non-adjacent pair.
  4. Sliver merge: thresholds relative to shipped mesh size (e = 10% of it), merge/collapse as real topology edits,
     deviation measured.
- Seven classes (replace the list above): close_faces (was coarse-facet crossing; any close non-adjacent pair the
  facet sag can bridge), overlap_self_intersection, surface_crossing, low_quality, open_shell_volume (open_shell,
  no_volume, open_loop), invalid_brep_tolerance (brep_invalid, pcurve/SameParameter, poles), closed_periodic_face
  (periodic_surface). `checker_failed` (crash/timeout with no location) is an outcome, not a defect. `unknown` = an
  unlocatable failure only; the AI DESCRIBES unknowns for weekly review and never assigns a class.
- Per-defect tournament in the judgement classes (overlap/self-intersection, surface crossing, open shell): <=6
  entrants (rule repairs always, agent <=3 from the class menu with a defect-local brief, retrieval later), heats on
  copies in parallel (applied -> local validity -> local mesh -> rank by fixed, no new failures, deviation, volume),
  $0.15/defect, $1/file. Every match logged; a source that doesn't beat the rule in a class is switched off.
- HORIZONTAL COVERAGE: every known defect kind (v4 layer-1 codes, mesher kinds, prior-art kinds) has a detector, a
  class, a rule repair and an injected test case - before it is seen on dev. Coverage matrix in the design doc. New
  work: detectors for duplicate body, duplicate faces, floating/tiny solid, badly parameterised spline, units/scale;
  ~12 new injectors in devtools/validation/v4_eval/inject.py (shaft-in-bore, thin wall, misalignment, duplicate body,
  self-intersecting face, edge through face, duplicate faces, floating solid, no volume, non-manifold, inside-out,
  unbounded, pole, units); promote the 4 quarantined injectors once a mesher probe fails on them. Each class step
  ships its kinds' detector + injector + repair + test; class gates count injected cases as well as dev parts.
  Every layer-1 code maps to a non-unknown class (test-enforced); boolean_failed is checker_failed.
- TOURNAMENT FOR EVERY DEFECT (supersedes "judgement classes only" and "max 2 repairs per class"): the class sets the
  menu, parameter rules and the rule seed; the rule seed always enters and wins ties, so never worse than the rule.
  Entrant tiers, <=6: rule seed, class menu + parameter variants (free), retrieval (later), agent (only when no free
  entrant wins, or a small random exploration share; $0.15/defect, $1/file). Entrants scale with part size (OOM risk:
  small parts parallel, largest sequential in tier order with early stop).
- Walkthrough decisions: class loop 50% of wall; fallback always runs; max 3 rounds; whole-part close-pair scan;
  thresholds calibrated on the 32 close-face files; units rescale only when header and geometry clearly disagree
  (reported), else report only; units_changed/round_trip_invalid -> invalid_brep_tolerance, orientation_unchecked ->
  checker_failed.
- Build order (13 steps): baseline; one Defect model; tournament runner + applied-or-why + wire the 7 unaimable ops
  (sew, make_volume, orient_and_close, trim_unbounded, tighten_tolerances, rebuild_edge_as_intersection, split_closed)
  and fill_loop's edge aim; every file finishes; quick wins (closed/periodic face, invalid/tolerance); conformal pass;
  close faces; overlap/self-int; surface crossing; low quality; open shell/volume; agent entrants; full wave + freeze.
- Tournament details: rank = defect gone > no new failures on touched bodies > least deviation > least volume change
  > rule seed > cheapest. Defects run one tournament at a time in priority order, each from the previous winner's
  state (parallel only within a tournament). Agent also enters on a 10% exploration share of defects free entrants
  already solved (~$0.02/file).
- GATE CHANGE (owner, 2026-11-25): per-class gates for steps 5-11 are DEFECT-level - high local fix rate on the
  class's dev defects, injected cases clean, zero regressions vs input. Clean FILES are judged only at step 13 (all
  classes + fallback on), because most dev files carry defects from several classes.
- LOSS GUARD on self-intersecting solids (owner, 2026-11-25, option A): the rule (keep >= 10% of part and of each
  body) is unchanged; only the MEASUREMENT changes. When layer 1 says an input body self-intersects, its kept volume
  is not taken from Common(body, output) (OCCT Booleans return ~0 on self-interfering arguments - b25999e0f8be:
  "kept 0.0" on a 1e-5 change); instead tessellate both and compare volumes plus interior point sampling. Built in
  step 8.
- UNITS (owner, 2026-11-25, option A): detect and REPORT a suspected unit mismatch only; never rescale. The `rescale`
  op leaves every menu (injected wrong-unit parts mesh clean anyway; a wrong rescale silently corrupts real size).
  Supersedes the earlier "rescale only on clear header mismatch" rule.
- LOSS GUARD COST (owner, 2026-11-26): the guard never gets a timeout that lets a repair through unmeasured; it is
  made CHEAP instead (changed bodies only, per-file cached input data, exact screens before any Boolean). The 10%
  rule is unchanged. Every phase of a file must finish within a bounded share of the file wall ("everything resolves
  in reasonable time").
- Round 2 (2026-11-25/26) added: facet_crossing_local class (+ split_turn, cut_knife), rebuild_boundary_edge,
  rebuild_seam, robust Booleans + drop_sheet (owner-approved), narrow-region low_quality, fallback guaranteed
  search_ai's whole search wall, streaming event log + events_query.py.
- GAP CLOSING (owner, 2026-11-26): v5 MAY close a gap between two faces/bodies when the gap is smaller than the
  fidelity bound (snap/glue the faces so they touch or share topology). Moved distance reported as deviation; loss
  guard and gaming flags still apply. Supersedes the conformal pass's "fuzzy capped below the smallest real gap".
  Evidence: 44 of 93 unclean round-3 files have a face pair at a median 1.1% of the element size; splits cannot fix it.
- TIME SPLIT B (owner, 2026-11-30): class loop 1.0x the search window, fallback unchanged. The split is data in
  `limits.py` (`CLASS_LOOP_SHARE` 1.0, was 0.5; `MIN_FALLBACK_S` 60). The fallback still gets the whole search wall;
  where the file wall cannot fit both, the class loop is shortened so the fallback keeps at least `MIN_FALLBACK_S`.
  Evidence (snap-nrm-202611290944): on the 74 unrepaired files the fallback took 53% of the time and cleaned 0, 126
  defects were never attempted and a median 871 s of file wall went unused; B fits the file wall on 60 of 74
  unrepaired and 35 of 35 repaired files and costs none of the fallback's 13 rescues.
- DEFERRED: local re-surfacing (approximating patch) of unrepairable regions; revisit only after the full paired wave.
- NO RIGID MOVEMENT LIMIT (owner, 2026-11-29: "we might need to readjust a wall by a meter"). Supersedes the fidelity
  bound min(0.1 mm, 0.1% of the diagonal) as a delivery/acceptance rule, and the same day's interim "lenient bound"
  min(5 mm, 1%), which never shipped.
  - Delivery: a candidate that makes the part valid and meshable may be delivered whatever its max deviation. Layer 3
    has no `deviation_exceeds_bound` reason any more; it measures and reports. The catastrophic-loss refusal (B22:
    under 10% of the part or of a body kept, or a body lost) is unchanged and is the one refusal left.
  - Ranking: among states at the same verdict level the smallest change wins (max deviation, then volume change, then
    bbox change; `verdict.assemble.least_change` / `delivery_rank`): the search's best-state rule, v5's choice between
    the class repairs and the fallback, and the tournament (rank unchanged; a surviving rule seed no longer stops the
    entrants queued behind it; only the >10k-face sequential budget still takes the first survivor).
  - Review, not refusal: a change past the auto-accept threshold (`limits.AUTO_ACCEPT_MM` = 0.1 mm, or the run's
    declared threshold) sets `needs_review`; the gaming checks (volume >25%, bbox shrink >10%) are review flags.
    `allowed_change_mm` in the result now carries that threshold ("applied without review up to X; no limit, reviewed
    above X"). Bypass and auto-accept behave as before.
  - What is left of the old number is the SLIP SIZE `limits.coincidence_tolerance` (min(0.1 mm, 0.1% of diagonal),
    one definition): what counts as the same surface, and the unit op parameters are proposed in (the search's
    re-approximation/canonical tolerances, the conformal tweak and fuzzy steps - so GAP CLOSING above still closes
    gaps under it - facet_local's tolerances, the staged ladders). It refuses no clean result.
  - Eval headline: "repaired X of N broken" = broken input, output valid + 4/4 meshers + not gaming-flagged. Files
    clean on input are out of it; gaming-flagged clean files are counted beside it; the repaired files' deviation
    spread and how many would need review are reported. Recount of saved rows (no reruns; OLD = clean and
    `out_faithful_ok` under the 0.1 mm / 0.1% bound, NEW = the headline above):

    | wave | arm | broken | clean out | OLD repaired | NEW repaired | gaming-flagged | would need review (>0.1 mm) |
    |---|---|---|---|---|---|---|---|
    | snap-v5e-202611252302 | v5 | 119 | 39 | 22 | 35 | 4 | 12 |
    | snap-v5e-202611252302 | search_ai | 132 | 40 | 25 | 35 | 5 | 9 |
    | snap-v5f-202611260350 | v5 | 132 | 39 | 23 | 37 | 2 | 12 |
    | snap-v5f-202611260350 | search_ai | 136 | 40 | 23 | 36 | 4 | 12 |
    | snap-m2a-202611271708 | v5 | 59 | 15 | 7 | 14 | 1 | 6 |
    | snap-m2a-202611271708 | search_ai | 63 | 14 | 7 | 14 | 0 | 7 |
    | snap-m2b-202611271708 | v5 | 43 | 12 | 7 | 12 | 0 | 4 |
    | snap-m2b-202611271708 | search_ai | 29 | 10 | 5 | 10 | 0 | 5 |
    | snap-m2a-202611272323 | v5 | 70 | 18 | 9 | 18 | 0 | 6 |
    | snap-m2a-202611272323 | search_ai | 85 | 22 | 15 | 22 | 0 | 6 |
    | snap-m2b-202611272323 | v5 | 49 | 10 | 4 | 10 | 0 | 4 |
    | snap-m2b-202611272323 | search_ai | 45 | 10 | 6 | 10 | 0 | 3 |

    Conclusive rows only, deduplicated per (arm, file), final rows over partial ones; clean-control regressions were 0
    in every wave; snap-m2a/m2b-202611271208 have no conclusive rows. Most repaired files moved under 0.01 mm; the
    rest spread from 0.1 mm to tens of mm, with single outliers at 140 mm (v5e/v5f v5) and 25-26 m (m2a-1708, both
    arms) that the review screen and the deviation heatmap must show.

    Paired wave on the change (snap-nrm-202611290944, commit 7c00602ed): v5 repaired 35 of 110 broken (OLD metric
    25), search_ai 33 of 123 (OLD 28). On the 109 broken files both judged, v5 34 and search_ai 33 (both 32, v5 only 2,
    search_ai only 1). Clean-control regressions 0 of 49 for both arms. Gaming-flagged: v5 1, search_ai 0. Would need
    review (>0.1 mm): v5 10, search_ai 7. Largest deviation of a repaired file: v5 8.8 mm, search_ai 3.6 mm. The
    owner's 0057_00578564 is now clean at 0.042 mm (it was 0.854 mm in m2a-2323): the least change won.
- CLOSE AIR GAPS (owner, 2026-11-30). v5 closes AIR GAPS between bodies and between faces of any size when that makes
  the part meshable, and each closure goes to the review screen. Supersedes GAP CLOSING's "smaller than the fidelity
  bound" (2026-11-26) for the close_faces class; the least change still wins.
  - An air gap is two bodies apart, or two faces of one body with air between them (a slot, a groove, a clearance). A
    MATERIAL WALL (two faces of one body with its material between, e.g. a tube wall) is valid geometry and is not a
    gap: the check's thin-wall sizing (fix M) resolves it, and the repair never closes or moves it.
  - The close_faces cause carries the kind (`repair_v5/gap_close.py`): `wall[_coaxial]`, `unsure[_coaxial]` (one
    body, nothing measured between: fill_gap first - it declines a wall itself - then the wall's row), or
    `gap_one|gap_two[_coaxial][_slip][_sag]`, measured by `v5_pair_facts` (the closest points' midpoint against the
    pair's solid). An air gap's row holds the closures: the glue (the registry's `conformalise`, fragment mode, at a
    fuzzy value of 1.1 x the gap - two bodies a slip apart, the coincidence tolerance; a fuzzy value of millimetres
    would snap every feature within it), `fill_gap` (any size, one body or two, its new boundary held to 1.6 x the
    gap), `tweak` (two bodies a slip apart, parallel faces, never coaxial). A material wall's row is the splits and
    defeature; one body is never handed to `tweak` (it read "1 bodies" 25 times in snap-nrm-202611290944; a
    re-located defect now takes the measured pair's two bodies).
  - ONE ENGINE (owner, 2026-11-30): `fill_gap` is ONE op, registered once (`repair_v4/ops/gap_close.py`);
    `repair_v5/gap_close.py` is the class's menu rows and aim (kind, rows, move limit, glue parameters), not an op.
    The glue is `conformalise`, not a copy of it. The rows plug into `loop.CLASS_REPAIRS` as `close_faces:<kind>`
    and the tournament, verdict and ranking are the single path.
  - The splits enter an air gap's row only where the facet sag at h can bridge the gap: a split subdivides faces, it
    cannot close a gap (they left close_faces "still there" 106 times in snap-nrm-202611290944). Where they can, they
    lead the row (a split moves no surface: the least change, and on a large part the first survivor wins).
  - Review: a delivered part whose history used `fill_gap` carries the `gap_closed` flag ("A gap between two surfaces
    was closed"), so it goes to review whatever deviation layer 3 measures (a 0.05 mm fill moves less than 0.1 mm). The
    slip glue moves at most the slip size (<= 0.1 mm) and follows the 0.1 mm review line, as the conformal pass's
    imprint always has.
  - The shared Boolean check that held "fix K" back is the fuzzy union allowance every fuzzy Boolean now gets
    (`body_kernel._degenerate(fuzzy_mm=...)`, #547); the glue uses it unchanged, and no exact Boolean is judged
    differently.

## Build
- One chat builds v5 end to end, one class at a time, in small reviewable commits. No lanes, no lead/merger, no agent hand-offs (owner, 2026-11-24: the multi-lane loop produced bloat and duplicate machinery).
- One `Defect` model and one class list; nothing lands that duplicates an existing v4/v5 mechanism.
