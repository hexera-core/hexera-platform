# CAD simplification - operator guide

What the "Simplify for faster solves" option does, where it runs, how to turn it off, and what to read when a run
behaves unexpectedly. The design is `docs/superpowers/specs/2026-11-19-cad-simplification-design.md`; every number and
decision behind it is in `docs/simplification/DEVLOG.md` (FEA) and `docs/simplification/CFD-NOTES.md` (CFD research).

## What it does

On an FEA run whose upload is a STEP file, the customer may tick **Simplify for faster solves**. The worker then:

1. recognises small features - holes, fillets, chamfers - that a smaller mesh would not need;
2. removes them from a copy of the CAD;
3. checks each removal with a local CalculiX simulation under a standard test load (or the supports and loads the
   customer marked), and keeps it only when the part's stiffness answer moves by less than the budget
   (`CAD_SIMPLIFY_BUDGET`, 0.1%), judged per feature and then for the kept features together;
4. meshes and solves the simplified part, and delivers the simplified STEP alongside the results.

Anything it cannot remove, cannot check, or checks over the budget stays in the part. When nothing can be kept, or
anything in the simplification goes wrong, **the run continues on the part exactly as uploaded** and the result says
why in plain words. And when the simplified part is kept but then fails later - geometry admission, the volume mesh,
the solve - with no earlier sound mesh to deliver, **the run goes back to the part as it was and meshes that once
more** (`pipeline/simplify_revert.py`); the simplified STEP is then not delivered.

It is FEA only. CFD runs are not offered the option: the stiffness check says nothing about a flow, and the CFD work
(a cell-cost gate plus a flow check) is research, not product - see `CFD-NOTES.md`.

## Where it runs

| Step | Code |
|---|---|
| The box on the FEA form, and the confirmation it sends | `apps/console/public/static/js/render/simplify_choice.js`, `render/fea_form.js` |
| Offered only when switched on, for an FEA route and a STEP upload | `api/v1/geometry.py` (`simplify_offer`, `confirm_check`) |
| Carried in the dispatch | `agents/intake/approval.py`, `application/dispatch_contract.py`, `application/pipeline_run.py` |
| Graph: after repair, before geometry admission | `pipeline/graph.py` -> `pipeline/simplify_inspect.py` -> `pipeline/simplify_attempt.py` |
| Recognise, remove, check | `cad/simplify/recognise.py`, `cad/simplify/simplify.py`, `cad/simplify/verify.py` |
| The simplified part replaces the original for every later stage | `pipeline/simplify_promote.py` |
| A later failure of the simplified part: one more mesh on the part as it was | `pipeline/simplify_revert.py` (from `pipeline/graph.py` `_sound_or_end`) |
| What the customer is told | `pipeline/simplify_result.py`, `render/simplify_result.js` |

An assembly (a STEP with several solids) is checked solid by solid, each under its own test load and its own budget;
a removal that would push material into another solid is put back.

## Switches

All in `settings/cad_simplify.py`, declared in `settings/inventory.py`, listed in `docs/reference/configuration.md`.

| Setting | Default | What it bounds |
|---|---|---|
| `CAD_SIMPLIFY_ENABLED` | `false` | **The kill switch.** Off: the box is not offered, and an attempt is refused in the node and again before any kernel call. |
| `CAD_SIMPLIFY_BUDGET` | `0.001` | The largest stiffness change a kept simplification may make (0.1%). |
| `CAD_SIMPLIFY_SCREEN_MARGIN` | `0.5` | A feature is kept only when its estimate is within this share of the budget. |
| `CAD_SIMPLIFY_TIMEOUT_S` | `600` | The whole attempt (removal, check, proof). Past it the run goes on with the original. |
| `CAD_SIMPLIFY_CHECK_S` | `300` | The simulation check's clock (`CAD_SIMPLIFY_CHECK_MARKED_S`, 360, when loads are marked). A feature not reached in time stays in the part. |
| `CAD_SIMPLIFY_REMOVE_S` | `60` | How long removal may start new kernel calls. |
| `CAD_SIMPLIFY_MAX_FEATURES` | `24` | The most features one attempt removes and checks. |
| `CAD_SIMPLIFY_MAX_VOLUME_CHANGE` | `0.05` | A package moving the volume more than this is refused before any solve. |
| `CAD_SIMPLIFY_MAX_SOLVE_TETS` | `500000` | The largest mesh the check solves; a larger part is not checked, so nothing is removed. |
| `CAD_SIMPLIFY_REVIEWER` | `off` | The vision review of the candidates: `off`, `shadow` (asked and recorded only) or `live` (what it keeps stays). |
| `CAD_SIMPLIFY_LLM_PLANNER` | `off` | The model's order of the candidates to try: `off`, `shadow` or `live`. |

## What chooses the candidates, and what cannot

Rules recognise holes, fillets and chamfers (`cad/simplify/recognise.py`). On machined single parts they are right; on
real assemblies a fifth of what they name is not that feature (`RECOGNISER-REVIEW.md`). Four things now stand
between the rules and a removal, each only ever KEEPING a feature in the part - the simulation check alone makes a
removal safe:

- **Occupancy** (always on, exact): a hole another solid passes through - a modelled screw, pin, rod or insert - is
  kept (`occupied`), `cad/simplify/occupancy.py`.
- **Fastener seats** (always on, exact; owner, 13 Dec: fastener holes are never removed): a counterbored or
  countersunk hole, a hole on one axis with a hole of another solid (a bolt's path), and the round or chamfer at the
  mouth of such a hole or an occupied one are kept (`fastener_seat`), `cad/simplify/fasteners.py`. A plain hole stays
  a candidate: the check decides.
- **The reviewer** (`CAD_SIMPLIFY_REVIEWER`): an external vision model, on the CRS image route, is shown each candidate
  drawn on the part (`cad/simplify/views.py`) and says what it is; in `live` its keeps stay (`reviewer_kept`).
  Score it against the labels first: `devtools/simplify/review_eval.py`.
- **The planner** (`CAD_SIMPLIFY_LLM_PLANNER`): a model orders what is left, so the check's clock goes to the
  features most worth trying.

## Turning it on and off

- **Deploy:** the `cad_simplify` tick of `deploy.yml` sets `CAD_SIMPLIFY_ENABLED=true` in a **personal** environment
  only; shared dev and production state nothing, so it is off there. Every personal deploy must carry the tick - the
  setting is declarative, so a deploy without it turns simplification off. `cad_simplify` with `app` needs `fleet`
  too: workers on an older image refuse a dispatch that carries the choice.
- **Off in a hurry:** redeploy without the tick (personal) or set `CAD_SIMPLIFY_ENABLED=false` on the API and the
  workers. The setting is read when a process starts, so the API must be redeployed and the workers restarted (their
  environment is read at boot) before it takes effect. Either side off on its own is safe: an API that is off sends no
  choice, and a worker that is off declines the attempt and the card says simplification is not available. Runs
  already past their attempt keep the geometry they chose; nothing else needs undoing.

## Outcomes the customer can see

Each run's `simplification` section (`GET /api/v1/simulation/{id}`) carries the outcome and one sentence, `said`:

- **simplified** - what was removed, the estimated stiffness change against the limit, and that loads on or next to a
  removed feature can move the result more;
- **refused** - why, in one of a fixed set of plain reasons (no candidate, every feature over the limit, the check
  could not finish within its limit, the removals together could not be measured, an assembly removal that would
  overlap another solid, ...); the part was meshed as uploaded;
- **reverted** - the features were removed, but the simplified part did not mesh, so the run went back to the part
  with every feature;
- **declined** - not attempted (switched off, not ticked, not a STEP, a shell part, repair-only or as-uploaded runs).

## Limits worth knowing

- **The clock.** The check stops at 300 s on the live worker (e2-standard-4). A part whose first whole-part solve
  alone takes most of that - about 450k tets and up on that worker - is refused for time, and nothing is removed.
- **The test load.** The 0.1% holds for the standard test load or the supports and loads the customer marked. A load
  applied later on or next to a removed feature can move the result more; the result says so.
- **What it removes.** Holes, fillets, chamfers. Not threads, bosses, slots or text.
- **Threads.** Inspection, removal and the staging proof run on daemon threads (`pipeline/detached.py`): one abandoned
  on its clock (a kernel call cannot be interrupted) runs on in the worker process but never holds up the run's end or
  the next job.

## Evidence

The branch's state on the 114-part bench corpus and live, each change against the one before it, is in `DEVLOG.md`.
The most recent full A/B (12 Dec): 58 of 114 parts simplified, none lost against the version before; live on
`dev-raymond`, 15 of 16 previously simplified parts kept the same features.
