# Handoff: CRS v5 lenient-rules push (start a fresh session from here)

Read first: `docs/superpowers/specs/2026-12-02-crs-v5-lenient-rules-plan.md` (approved by the owner; sections 10–12 hold the final decisions).

## State on 2026-12-02

- Worktree: `/Users/kitts/archductor/worktrees/crs-v5-blockers-round2`, branch `crs-v5-blockers-round2`, PR #589, head `d98a6f2d9`, CI green.
- #589's effect is **unmeasured**: the paired run died on the branch side, at 38 of 109 rows.
- Uncommitted: the draft standing set `subsets/standing_22.json`, the `index.json` and test edits, and the plan and this handoff.
- Nothing from the plan is implemented. No agents or VMs are running.
- Merged earlier: #587 (run logging and admin viewer) and #588 (round 1, 5 of 74).

## Owner decisions (summary; the plan has details)

- **Limits:** 3x in product and eval.
- **Geometry:** CRS edits geometry, and editing comes before tuning the meshers.
- **"Same part" metrics:** bbox ±20% per axis, union volume within 30%, removed features under max(2 mm, 1% of the diagonal). A metric may come back "unreliable".
- **Verifier agent:**
  - It runs on every delivered file and can rescue a metric fail or veto a pass. Only a mesh-invalid output is a hard fail.
  - It uses the CRS model route, never a local model, and **images come first**.
  - Its inputs target each repaired site.
  - It writes an internal verdict to the run log (admin page) and a one-paragraph customer summary.
  - Budget: $2–5 per file, scaled by part complexity, with a reserved slice.
  - If it rejects a file, the customer still gets the best valid output with a warning.
- **Standing set:** 19 dev files + 5 clean controls for each iteration; the full blockers_109 run only before merge.
- **Rollout:** straight to prod. The coordinator pushes `v*` tags after green merges (the owner's exception to AGENTS.md).
- **Schedule:** 2-day time box, 5 parallel agents (split in plan §12). Re-judging the earlier repaired files comes later, on a small set first.

## Round 3 answers

No customers yet, so straight to prod is fine. Verdicts are cached per output hash. If time runs short, E ships before D2. The CRS route takes images. Cost is fine. The standing set rotates. Customer text is model-written. Open: whether #589's standing run gates its merge.

## Working style the owner asked for

- Question things rigorously, and ask the owner questions freely, as plain text; no interactive prompts.
- Plan before building. Build only after the owner says go. Report file-level results ("repaired X of N"), not process.
