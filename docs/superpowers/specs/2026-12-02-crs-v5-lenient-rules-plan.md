# CRS v5: lenient rules plan (owner rules of 2026-12-01 and 2026-12-02)

Planning only. Nothing here is implemented yet. Anything marked "TBD (verify)" was not checked before writing.
The owner's decisions of 2026-12-02 are merged into every section: 3x limits in product and eval, bbox ±20%, and a verifier agent on every delivered file that can rescue metric fails, using the CRS model route with a budget of $2–5 per file.

## 1. Where #589 stands

- Branch `crs-v5-blockers-round2`, PR #589, head `d98a6f2d9`, CI green. It contains the shaft mirrored-pair work, the tolerant identity fingerprint, the area-ratio guard, the union-volume baseline, the routing of zero-gap contacts to contact handling, per-face defeature with time limits, and fixes for 4 Greptile P1s.
- Uncommitted in the worktree: `subsets/standing_22.json` (draft standing set), plus edits to `index.json` and `tests/unit/dev/test_crs_subset.py`. Section 6 reviews them.

**Paired run (blockers_109 plus clean_control_10), branch `2f9226681` against main `251cb4e5a`. It did not finish.**

- `...-fa89` was a dry run with no results.
- `...-9506`:
  - The main side finished: 104 of 109 dev rows and 10 of 10 clean rows, in about 2 h 15 min, for about $30 of VM time.
  - The branch side stopped partway: the collect step failed on `us-west4-1` and the launcher was terminated. It has 38 of 109 dev rows and 10 of 10 clean rows.
- On the 38 files both sides finished, 10 are clean on each side: **no measured gain yet**. A median file took 1181 s on the branch and 1313 s on main.
- The clean control is 10 of 10 on both sides, so there are no regressions.
- On main, 66 of 104 dev files stopped on the wall. This is the evidence for raising the limits.
- 782680a42964 (main): volume ratio 0.008, area 0.11, bbox 1.0. The loss guard read the input as **solidless**, so the volume rule never ran on it. Under the new rules the verifier judges it (section 3).
- The branch side needs a rerun before #589's effect is known. Do it on the standing set under the new rules.

## 2. Limit changes (3x, product and eval alike)

Diagnosis costs about 400 s per round. Today the class loop gets about 600 s x scale, and diagnosis may use 55% of that: less than one round. At 3x the loop gets 1800 s, about 2–3 full rounds at scale 1, and more at the `BUDGET_SCALE_MAX` 3.0 that large parts already get.

| file:line | now | proposed | why |
|---|---|---|---|
| src/meshpipeline/settings/cad_repair.py:414 `CRS_V5_FILE_WALL_S` | 1800 | 5400 | **product** per-file wall, 3x |
| cad_repair.py:417 `CRS_V5_SEARCH_WALL_S` | 600 | 1800 | product search wall, 3x |
| devtools/validation/v4_eval/evalspec.py:67 `DEFAULT_FILE_TIMEOUT_S` | 1800 | 5400 | eval matches product |
| evalspec.py:316 `Budget.wall_s` | 600 | 1800 | class loop and fallback size from it |
| evalspec.py:317 `Budget.ops` | 60 | 180 | applied-op cap |
| repair_v5/engine.py:29 `SEARCH_OPS` | 60 | 180 | mirrors Budget.ops |
| engine.py:27 `MAX_TURNS` | 12 | 36 | AI rounds; the $ budget still bounds them |
| repair_v4/seq.py:69 `MAX_ROUNDS` | 3 | 5 | rounds; a round that keeps nothing still stops |
| seq.py:67 `MAX_ALTERNATIVES` | 3 | 6 | defeature sits 4th–6th in most ladders and is never reached at 3 |
| repair_v5/tournament.py:63 `MAX_ENTRANTS` | 6 | 12 | per-heat breadth |
| tournament.py:370 `MAX_CLUSTER_PAIRS` | 16 | 48 | overlap pairs left unplayed (1b6481c3ecd0 has 151) |
| repair_v4/limits.py:122 `PER_BODY_MEMBER_TIMEOUT_S` | 90 | 270 | per-call hang limit |
| limits.py:123-124 `PER_BODY_MAX_BODIES` / `_PAIRS` | 64 / 12 | 192 / 36 | op-count caps |
| limits.py:87 `DELIVER_RESERVE_MIN_S` | 240 | 600 | final panel plus the verifier must always start |
| limits.py:75 `CHECKER_CALL_TIMEOUT_S` | 900 | 1800 | hang limit, below the file wall |
| repair_v4/verdict/assemble.py:37 `MEMBER_TIMEOUT_S` | 300 | 900 | per-mesher hang limit; mesher settings unchanged |
| repair_v4/ops/_timed.py:33/36 `UNIT_CALL_S` / `BATCH_CALL_S` | 20 / 30 | 60 / 90 | per-face and whole-set defeature calls |
| repair_v5/*_kernel.py `CALL_BUDGET_S`, diagnose.py:120/124/531, quality.py:274/326, narrow.py:58, overlap_kernel.py:34, facet_local.py:470, conformal.py:64 | 20–120 | 3x each | per-op kernel hang limits |
| repair_v4/loss.py:98 `CALL_TIMEOUT_S` | 300 | 900 | the measurement must not fail open on time |
| verdict/faithful_kernel.py:41 `BUDGET_S` | 240 | 720 | the same-part measurement |
| limits.py:152 `BUDGET_SCALE_MAX` | 3.0 | keep | already multiplies everything |
| snap/profiles/subset.env:28 `MAX_RUN` | 3h | 8h | so VMs aren't deleted mid-shard (5400 s x scale) |

Per-call limits stay real timeouts: they catch hangs and are not budgets. Each comment's justification gets one line: "raised 3x by owner rule 2026-12-02". Other per-call budgets not listed: TBD (verify) during PR B.

## 3. "Still the same part": metrics plus the verifier

**Where the gates live now**

- `repair_v4/verdict/faithful_kernel.py:39` `RATIO_TOLERANCE = 0.02`, and lines 431-455: `area_changed`, `volume_changed` and `body_count_changed` set `faithful.ok`. Any edit over 2% counts as "unfaithful", which is wrong.
- `verdict/assemble.py:191` `clean_of`: clean = valid + panel.
- `devtools/validation/v4_eval/report.py:822-857`: the gaming flags (volume 25%, bbox shrink 10%). `repaired` (line 243) means clean and not gaming.
- `repair_v4/loss.py:92-103`: the destroyed-part refusal (`KEEP_FRACTION` 0.10, `AREA_KEEP_FRACTION` 0.25, `BBOX_KEEP_FRACTION` 0.10), called from `repair_v5/tournament.py:223-228` and at delivery.
- `repair_v5/result.py:244-245`: product review flags.

**New metric check.** One pure function, `same_part(faithful, loss, history) -> (verdict, reasons)`, in a new `repair_v4/verdict/same_part.py`. Each metric returns pass, fail or **unreliable**, with a reason:

1. Body count: bodies after = bodies before − intended joins (fuse, boolean_by_volume, resolve_cluster, conformalise or fill_gap joins, drop_duplicate_body) − intended drops (drop_solid or fragment_drop_small within rule 4). Counted from the op history.
2. Bbox: each real axis (at least 1% of the diagonal) within **±20%** of the input, or within 2 mm.
3. Union volume (overlaps counted once): |out/in − 1| ≤ **0.30**. If either side is solidless or unmeasured, the result is **unreliable**, not a pass.
4. Removed features: each connected group of removed faces, and each dropped body, has a bbox diagonal ≤ max(2 mm, 1% of the part diagonal). The groups also add up: the summed removed area is reported.
5. Destroyed-part signal (the old loss guard): under 10% of the volume, area or bbox kept. It now feeds the verdict as a strong fail signal instead of being a refusal on its own.

**Known unreliable metrics** (the verifier exists because of these):

- Volume breaks on broken or open input faces (782680a42964 reads 0.8%), and on overlaps counted twice. Hollow or thin features swing it.
- Bbox: removing a long tab, pin or fin legitimately shrinks an axis, and fusing an overlap moves the box.
- Body count: intended fuses and drops change it. Split slivers inflate it (80c009cb7456 went from 23 to 81).
- Feature size: a 0.1 mm-wide, 200 mm-long fillet strip has no single "size", and many small removals add up.
- Face and edge counts: these swing with merges and splits, so they are reported but never judged.
- Mesher panel: some files flip between runs (7f07861fcd0f).
- Identity fingerprint: false fails come from save-and-reload bbox noise (3e7c2a1197c3).

**Final verdict.** The metrics give pass, fail or unreliable. **The verifier agent runs on every delivered file** and its judgment wins: it can rescue a metric fail and veto a metric pass. The only hard floor it can't override is a mesh-invalid output.

**Repaired** = broken input, clean output (valid + the 4 shipped meshers), and the verifier says it is the same part. The old `faithful.ok` and the gaming flags are dropped from the headline; `max_dev_mm` is still reported.

**782680a42964:** the volume metric is unreliable here (solidless input read), so the verifier decides it. No special case in code.

**Rule-flips.** report.py scores every row under the old rule (`repaired_v0` = clean and not gaming) and the new rule. A rule-flip is the same output changing status only because the rule changed, and it is listed apart from repair gains. Verifier rescues and verifier vetoes each get their own list.

**Tests**

- `same_part` unit tests: a fused overlap passes; a 1.5 mm fillet removed on a 100 mm part passes; a 5 mm boss removed fails; union volume −25% passes and −35% fails; a bbox axis −15% passes and −25% fails; a solidless input's volume is "unreliable".
- Verifier integration (with a fake model): a rescue overrides a metric fail; a veto overrides a pass; a mesh-invalid output can't be rescued; the verifier still runs when the search has spent its budget (reserve).
- report.py: rule-flips, gains, rescues and vetoes are counted separately.

## 4. The verifier agent

**Model and budget.** It uses the same route as the rest of CRS (`repair_v4/model_route.metered_call`, currently `gpt-6-astra`), under the per-file `ModelLedger`. The per-file model budget rises from $1 to **$2–5, scaled by part complexity**: $2 for a small single-body part, rising with body count, face count and defect count to $5 for large multi-body parts. It is shared by the repair search and the verifier, with about $0.50 reserved so the verifier always runs. **Image support on the CRS route comes first** (owner, 2026-12-02): `proposer.py:956` notes it is unproven in-repo. PR D starts by making image input work on `model_route.metered_call` and proving it with a real call. There is no text-only fallback.

**Inputs (targeted).** For each repaired defect site:
- before and after close-up renders of that region;
- the defect class and the op applied, with its parameters;
- that site's removed or changed feature sizes, and its area and volume deltas;
- the metric results with the "unreliable" reasons.

As context: whole-part renders from about 6 angles, the global metrics and the body list. Renders come from the existing render path (TBD (verify): the repo renderer used by the admin UI and reports).

**Outputs.** One structured response with two versions:
- **Internal:** a verdict (same part / not same part), confidence, a judgment per site, the reasons, the metrics it relied on or overrode, and the model and cost. It is written to the job run log (#587), so it shows in the admin run-log view (`/jobs/<jobId>/log`) and on the repair job page.
- **Customer:** a **one-paragraph** plain summary of what changed and why the part is still theirs. No per-feature list. It strips metric names, op names, thresholds, paths and model details. It goes in the delivery report and the customer UI.

**If the verifier says "not the same part":** the customer still gets the best valid output the search found. It is flagged "changes may be significant", and the one-paragraph summary says what changed. The internal verdict goes to the run log.

**When it runs:** on every delivered file, even if the result only goes to the admin page. The owner accepts the added delivery latency, roughly 30–90 s. During the search, only the cheap metric check runs, at no model cost (section 5). This keeps model spend to about one verifier call per file.

## 5. Geometry editing

**Existing ops**

- Defeature: `repair_v4/ops/defeature.py` (holes and blends; blends under 3% of the diagonal, `BLEND_RATIO`), and `remove_small`.
- Slivers and narrow faces: `ops/quality.py` (`MergeSliver`, `CollapseEdge`, `DropSolid`) and `ops/edge_collapse.py`.
- Merging and reshaping faces: `unify_same_domain`, and `ops/faces.py` (`RebuildFace`, `Reapproximate`, `ToCanonical`, `RefitCluster`).
- Fusing: `ops/bodies.py` (`Fuse`, `Conformalise`) and `ops/overlap.py` (`BooleanByVolume`, `FragmentDropSmall`, `ResolveCluster`).
- Fills: `ops/gap_close.py` `fill_gap`.
- Fins and knife edges: `cut_knife`. TBD (verify) where it lives.

**What changes**

1. **Ladder order.** Removal and merge ops come first when the defect is small. In `repair_v5/loop.py:55-110`, `facet_local.py:80-108` and `quality.py:119`, move `defeature`, `merge_sliver` and `remove_small` ahead of splits whenever the defect's measured size is within rule 4. Splits stay first only for shaft-in-bore and coaxial rows. `MAX_ALTERNATIVES` 6 makes the tail reachable.
2. **Ranking:** valid, then panel passes, then the cheap same-part check, then least change (`assemble.py:554-580`).
3. **Candidates during the search:** the cheap metric check runs from the op record (removed-group span, union-volume delta, body count). A candidate that clearly fails is dropped and the search continues. "Unreliable" results don't drop it; they are left for the verifier.
4. **No mesher tuning.** Panel profiles stay as shipped (`mesh_child._profile`), with no new sizing work.

**Validation per edit:** local verify, then the cheap same-part check, then the full panel at the end of the round. At delivery: the full metrics, then the verifier.

## 6. The standing set

The draft `standing_22.json` is sound, but at 22 + 5 = 27 it over-samples periodic, overlap and crossings and has no true crossing-sliver file. Proposal: **19 dev + 5 clean = 24**, renamed `standing.json`.

| file (sha prefix) | group | why |
|---|---|---|
| f9501251fb30 | shaft_in_bore | the jig shaft part |
| 695d74ca7fa6 | crossing_sliver **(add)** | fix #1 bucket; fast (654 s) |
| 7ab61ea7d641 | sliver_low_quality | NIST, fast |
| 7f07861fcd0f | sliver_low_quality / timed out | defeature hang case; panel flips |
| 3e7c2a1197c3 | overlap / air gap | the identity false-fail case |
| d45c51096902 | overlap | multibody, union-volume case |
| 4be89ef716e4 | overlap | pre-round time sink |
| 9d0d49a626e9 | overlap, pre-round timed out **(add)** | tests the new limits |
| 0522f1987786 | thin_wall | tiny notches and fins |
| e8ed99fcd877 | thin_wall + brep_invalid **(add)** | flipped faithful in run 9506 |
| 80c009cb7456 | touching_contact / air gap | zero-gap contacts |
| b25999e0f8be | periodic / air gap / timed out | three groups |
| 5e9f31e673fd | open_shell | unaimable secondary |
| 6892359075ba | surface_crossing | edge through face |
| cfe077313b04 | surface_crossing | flipped faithful in run 9506 |
| f3819472cf82 | facet_crossing | fastest (527 s) |
| 448333aaadf6 | small_two_body | small bodies |
| 782680a42964 | verifier case | unreliable volume; the verifier decides |
| f62ed385ec02 | regression watch | clean on both sides, 134 s |
| smoke_clean_5 (0b20e9cd191d, 1352537ef98e, 5111e67e2347, 597c9420a5a4, 8235bc6f6a3a) | clean control | regressions must be 0 |

Dropped from the draft: e357818b22f8, 01413e3ff099, fa37bbd5673b, 85ab4da1c72c, d4158ed46a3f and 84148b671b4f (all duplicates of covered groups).

## 7. AGENTS.md "CRS rules" text (also into the 2026-11-24 spec's "Goal and rules")

```markdown
## CRS rules (owner, 2026-12-01 / 2026-12-02)

1. Be generous with time. Budgets and op caps are 3x what they were on 2026-11-30, in the product and in
   evals alike (file wall 5400 s, search wall 1800 s, 180 ops, 5 rounds, 6 alternatives per defect).
   One diagnosis costs about 400 s, so a file must have room for several rounds. Per-call timeouts stay,
   sized generously: they catch hangs and are not budgets. Change limits only in `repair_v4/limits.py`,
   `settings/cad_repair.py` and `v4_eval/evalspec.py`, never inline.
2. CRS edits the geometry. Defeaturing small fillets, slivers, notches and fins, merging or reshaping faces,
   and fusing overlaps are normal repairs. Success is "clean (valid + the four shipped meshers) AND still
   the same part".
3. "Same part" is judged by metrics plus a verifier agent, and the verifier wins. Metrics: body count after
   intended fuses and drops; each real bbox axis within ±20% (or 2 mm); union volume within 30%; each removed
   feature under max(2 mm, 1% of the diagonal). A metric may be "unreliable" (e.g. volume on broken input
   faces). The verifier runs on every delivered file, sees targeted before/after views of each repaired
   site, and can rescue a metric fail or veto a pass. The only hard floor is a mesh-invalid output.
4. The verifier uses the same model route as the rest of CRS (never a local model), with images. The
   per-file budget scales from $2 to $5 with part complexity, with a reserved slice so the verifier always
   runs. It writes an internal verdict to the run log (admin page) and a one-paragraph customer summary
   without internal details for the delivery report.
5. Prefer geometry repair over tuning the check. Meshers run with their shipped settings.
6. Iterate on the standing set (`subsets/standing.json` + `smoke_clean_5`, 24 files). Run the full
   blockers_109 + clean_control_10 only before merge.
7. Every results table reports repair gains, rule-flips, verifier rescues and verifier vetoes separately.
   Clean-control regressions must be 0.
```

In the spec, replace "Faithfulness is reported, never gating" and the gaming-flag thresholds with a pointer to rules 2–4.

## 8. Measurement

- **Each iteration:** the standing set, paired branch against main, both under the new limits. Expect about 2–4 h of wall time per run; TBD (verify) after the first run.
- **VM cost:** run 9506's main side cost about $30 for 119 files at today's walls. The standing set is 24 files at up to 3x the time per file, so about $10–25 per side.
- **Model cost:** up to $2–5 per file. The verifier is about one call per file, and the search spends the rest. That is at most about $50–120 per side on the standing set.
- **Before merge:** the full blockers_109 + clean_control_10, paired. About $90–180 of VM per side, up to about $600 of model per side, and 5–8 h.
- **Reporting:** repaired under the new rule, repaired under the old rule, and named lists of repair gains, rule-flips, verifier rescues and verifier vetoes.

## 9. Order of work (PR-sized)

1. **PR A, rules and docs (0.5 day).** The AGENTS.md CRS rules, the spec edit, and the standing set (19 + 5) with its test and index entry.
2. **PR B, limits 3x (0.5 day).** The section 2 table, product settings included, plus MAX_RUN and the pinned-limit tests. Then the first standing run, #589 + A + B against main + B. #589 merges if the clean control shows 0 regressions.
3. **PR C, same_part metrics and report (1 day).** `same_part.py` with pass, fail and unreliable; report.py dual scoring and the separate lists; the loss guard turned into a signal; tests.
4. **PR D, verifier agent (1.5–2 days).**
   - **first:** image input on the CRS model route, proven with a real call;
   - targeted site renders and diffs;
   - the model call on the CRS route;
   - the budget scaled from $2 to $5 by part complexity, with a reserved slice;
   - internal and customer outputs;
   - run-log entries in the admin page;
   - customer text in the delivery report and UI.

   Tests use a fake model, plus one live call that proves images work.
5. **PR E, prefer edits (1–2 days).** Ladder reordering, the cheap check in heats and the ranking key. Then a standing run.
6. **Iterate** on standing-set failures, one repair per PR.
7. **Before merging the stack:** one full blockers_109 run.

Each PR is also deployed to a personal dev slug and exercised there, per AGENTS.md. Shared dev comes after merge.

**Rollout: straight to prod** (owner, 2026-12-02). No feature flag and no shadow mode: each PR goes live as it merges and its prod release ships. So every PR must be safe on its own. Merge order A → B → C → D → E, so the limits never ship without the measurement, and the verifier never ships without images.

**Done:** no repaired-count target. The push is **time-boxed** (length: open question), and we ship whatever is merged at the end, then keep iterating.

## 10. Owner decisions (2026-12-02), resolved

1. Images: build image input on the CRS model route first. No text-only fallback.
2. Verifier latency on every delivery is fine.
3. The per-file budget scales from $2 to $5 with part complexity.
4. Customers get a one-paragraph summary only.

5. Verifier says "not the same part": deliver the best valid output with a warning and the summary.
6. Rollout: straight to prod, each PR as it merges.
7. Union-volume threshold: 30%.
8. No repaired-count target; time-box the push.

9. Time box: **2 days**, using 5 parallel agents.
10. Prod releases: the coordinator pushes the `v*` tag after each green merge. The owner authorized this on 2026-12-02 as an exception to the AGENTS.md rule.
11. Re-judging the earlier repaired files: yes, but later, and on a small set first.

**Status: GO (2026-12-02).**

## 12. Parallel work split (5 agents, each on its own branch and PR)

1. **A+B on #589:** the rules, the standing set and the 3x limits, as commits on `crs-v5-blockers-round2`. Then the paired standing run. #589 merges if the clean control shows 0 regressions.
2. **C, same_part metrics and report:** `verdict/same_part.py`, report.py dual scoring and its lists, and the loss guard turned into a signal.
3. **D1, images on the CRS model route:** image input on `model_route.metered_call`, proven with a real call, plus the targeted site renders.
4. **D2, the verifier agent:**
   - the verdict logic;
   - the budget scaled $2–5 with a reserved slice;
   - internal and customer outputs;
   - run-log and admin display, plus the delivery report;
   - the "best valid output + warning" path.

   It builds against interfaces from C and D1.
5. **E, prefer edits:** ladder order, the cheap check in heats, and the ranking key.

## 13. Owner answers (2026-12-02, round 3)

- **Straight to prod is fine:** no customers use CRS yet, so no kill switch or advisory period is needed.
- **Verifier verdicts are cached** per output file (keyed by the output STEP hash plus the verifier version), so reruns reuse them and measurements don't wobble.
- **If the time box slips, E (defeature before split) ships before D2 (the verifier).**
- **The CRS model route takes images**, so no route change is needed.
- **Cost:** $2–5 per file is fine in prod for now.
- **Standing set rotates:** swap a few files partway through to avoid overfitting, and note each swap in the results table.
- **Customer summary:** the model-written text ships as is; no human template approval.
- Open: does #589 wait for its standing run before merging (coordinator recommends yes)?

## 14. Owner answers (2026-12-02, round 4)

- #589 waits for its standing-set run (0 clean-control regressions) before merging.
- The verifier judges the final output only, not partial defeature steps.
- If a merged PR fails its shared-dev or prod check, the coordinator tells the owner and waits; no automatic revert.
- Build started in the coordinator session with 5 agents (A+B on #589, C, D1, D2, E).
