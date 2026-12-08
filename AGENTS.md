# Agent rules

Rules for any coding agent working in this repository. Human contributors may read them as
guidance; for an agent they are the default and a departure needs a reason stated in the change.

## The default loop is personal dev, then shared dev

This repository has a documented per-developer cloud environment: your own API, console, mesh job
and worker fleet inside `hexera-dev`, named `dev-<slug>-*`, created by the first deploy that names
the slug. See [personal environments](docs/deployment/personal-environments.md) for what you get,
what you share and what it costs.

**Use one.** `make dev-up` (docker-compose plus a Cloud Run mesh job) still works and is still
documented in [development overview](docs/development/overview.md), but it is no longer where an
agent should spend its time. A personal environment runs the real API image, the real Cloud SQL
schema, the real worker fleet and the real mesh job; a compose stack runs a locally built image
against local Postgres, Redis and MinIO, so every failure it reproduces still has to be re-proved
somewhere real. Cloud spend is not the constraint here — an agent's wall-clock and a reviewer's
trust in the result are.

The working loop is:

1. Run the fast host gates.
2. Deploy the branch to the task's personal dev slug.
3. Test the changed behaviour there, against the real deployed API, console, workers, data and mesh
   pieces it needs.
4. Deploy extra containers only when the change needs them: `data` for schema/storage changes,
   `fleet` for worker or mesh changes, `console` when browser behaviour changed, and `app` when API
   behaviour changed.
5. Iterate in that personal slug until the PR is merged.
6. After merge, test the same behaviour in shared dev. Agents do not deploy shared dev themselves:
   propose the empty-slug deploy command, let a human run it, then verify the merged behaviour there.
7. If shared dev exposes another issue, go back to a personal slug and repeat the loop with a new
   small PR.

### What stays on the host

Fast, hermetic, no infrastructure. Run these locally, every time, before deploying anything:

```bash
make lint
make typecheck
make test-fast
make check-fast     # lint + import sweep + graph wiring + configuration certification
```

If one of these fails, fix it on the host. Deploying to find out that ruff is unhappy wastes
twenty minutes for an answer that took two seconds.

### What goes to your environment

Anything that needs Postgres, Redis, the object store, a real image, a worker, or a mesh goes first
to the personal slug: the integration and container tiers, end-to-end pipeline runs, console and API
behaviour, worker autoscaling, migrations, and anything whose failure you cannot explain from unit
tests. Prefer a redeploy over an hour of local reconstruction. Use shared dev only after the PR has
merged, to prove the merged path in the shared environment.

## Deploying

```bash
# first deploy of a NEW slug is two runs - see personal-environments.md §4
gh workflow run deploy.yml --ref "$(git branch --show-current)" \
  -f slug=<slug> -f app=true -f data=true -f fleet=true
gh workflow run deploy.yml --ref "$(git branch --show-current)" \
  -f slug=<slug> -f console=true -f fleet=true

# every deploy after that: select only the changed tiers
gh workflow run deploy.yml --ref "$(git branch --show-current)" \
  -f slug=<slug> -f app=true -f console=true

gh run watch                                          # follow it
make destroy-env SLUG=<slug>                          # when the branch is done
```

Reaching what you deployed:

```bash
gcloud run services describe dev-<slug>-api --region us-central1 --format='value(status.url)'
gcloud logging read 'resource.labels.service_name="dev-<slug>-api"' --limit 50 --freshness 10m
```

Every stage is idempotent, so a failed run is rerun rather than unwound. Do not tick `data`,
`fleet`, `console` or `app` out of habit; deploy the containers and infrastructure tiers the change
actually needs.

## What an agent may deploy, and what it may not

| Target | Reached by | Agent |
|---|---|---|
| a personal environment | `-f slug=<slug>` | **yes** — deploy, redeploy and destroy freely, without asking |
| shared dev | an EMPTY slug, or a merge to `main` | no — propose the command, let a human run it |
| production | a `v*` tag, after approval | no, and the workflow will not accept one from a branch anyway |

Deploy only to a slug the task owns. Never guess somebody else's slug, and never run
`make destroy-env` against one you did not create: it deletes a database with no undelete window.

`outreach` is never ticked on a personal run — the sender can email real people.

## Cost hygiene

Redeploying is cheap and encouraged; leaving resources standing is what costs. So:

- `data` and `fleet` are for the first deploy of an environment. Every run after that is
  `app`/`console` unless the schema or the fleet actually changed.
- `make destroy-env SLUG=<slug>` when the branch merges or is abandoned. Read what it reports as
  surviving — it deletes only what carries your `deployment-id` label.
- One environment per developer, not one per branch. Redeploy the same slug from a new branch.
- An environment with no deploy for 14 days is destroyed by the Sunday sweep
  (`sweep-personal-envs.yml`); redeploying resets the clock.

## Verification

Claim a thing works only after running the command that proves it, and say which command that was.
"Deployed successfully" is a statement about the workflow, not about the change: name the request
you made, the log line you read, or the tier that passed. A green deploy with an unexercised code
path is an untested change. For merged work, the claim is not complete until the changed behaviour
has also been checked in shared dev, or until you state exactly why shared-dev verification is out
of scope for this change.

## CRS rules (owner, 2026-12-01 / 2026-12-02)

These govern the CAD repair service (CRS). The plan behind them is
[2026-12-02-crs-v5-lenient-rules-plan.md](docs/superpowers/specs/2026-12-02-crs-v5-lenient-rules-plan.md).

1. Be generous with time. Budgets and op caps are 3x what they were on 2026-11-30, in the product and in
   evals alike (file wall 5400 s, search wall 1800 s, 180 ops, 5 rounds, 6 alternatives per defect).
   One diagnosis costs about 400 s, so a file must have room for several rounds. Per-call timeouts stay,
   sized generously: they catch hangs and are not budgets. Change limits only in `repair_v4/limits.py`,
   `settings/cad_repair.py` and `v4_eval/evalspec.py`, never inline.
2. CRS edits the geometry. Defeaturing small fillets, slivers, notches and fins, merging or reshaping faces,
   and fusing overlaps are normal repairs. Success is "clean (valid + it meshes with Hexera) AND still
   the same part". Owner decision 2026-12-05: clean is judged by Hexera's own FEA mesh pass (the
   `product_fea` member, `CRS_TARGET_MESHER=product`); the search ranks with `gmsh_prod` as its cheap proxy,
   and gmsh defaults, gmsh alt and Netgen are diagnostics only. `CRS_TARGET_MESHER=portable` restores the
   all-four-meshers rule.
3. "Same part" is judged by metrics plus a verifier agent, and the verifier wins. Metrics: body count after
   intended fuses and drops; each real bbox axis within ±20% (or 2 mm); union volume within 30%; each removed
   feature under max(2 mm, 1% of the diagonal). A metric may be "unreliable" (e.g. volume on broken input
   faces). The verifier runs on every delivered file, sees targeted before/after views of each repaired
   site, and can rescue a metric fail or veto a pass. The only hard floor is a mesh-invalid output.
   Verifier verdicts are cached per output file (output STEP hash + verifier version), so reruns reuse them.
4. The verifier uses the same model route as the rest of CRS (never a local model), with images. The
   per-file model budget scales from $2 to $5 with part complexity (body, face and defect counts), shared by
   the search and the verifier, with a reserved slice so the verifier always runs. It writes an internal
   verdict to the run log (admin page) and a one-paragraph customer summary without internal details for
   the delivery report. If it says "not the same part", the customer still gets the best valid output,
   flagged "changes may be significant".
5. Prefer geometry repair over tuning the check. Meshers run with their shipped settings.
6. Iterate on the standing set (`subsets/standing.json` + `smoke_clean_5`, 19 + 5 = 24 files), paired
   branch against main under the same limits and machine type. The standing set rotates: swap a few files
   partway through to avoid overfitting, and note each swap in the results table. Run the full
   blockers_109 + clean_control_10 only before merge.
7. Every results table reports repair gains, rule-flips, verifier rescues and verifier vetoes separately.
   Clean-control regressions must be 0.

## Change size

Prefer small, reviewable changes. Explain verification clearly.
