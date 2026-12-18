# The study queue's workers (workspace package 04) - applied in startup.sh

A study's worker Opus engineers run as the Celery task `worker.tasks.study_worker_turn` on the queue `study_workers`
(`src/meshpipeline/adapters/pipeline_execution/celery_app.py`). On the GCP worker fleet the container
`hexera-study-worker` in `deploy/gcp/worker/startup.sh` consumes it; a VM runs it only once its template is rolled,
which is the next fleet deploy. The compose stack below is still not applied.

## Why a queue of its own

- A study starts up to `STUDY_POOL` (16, `src/meshpipeline/settings/study.py`) workers at once. On `geometry_checks`
  they would sit in front of other users' chat turns and part checks.
- The pool is enforced by the study engine itself (`application/study_service.pump`), over every process: the fleet
  only has to offer at least that many slots. Extra slots stay idle; fewer slots make workers wait in the queue
  (each still shows "Starting" in the study, and keeps its place).

## Sizing

- gmsh FEA builds run inside the worker (a child program per build). One slot holds one build: about 2 vCPU and
  4-8 GiB for the public bracket; large parts need more. 16 at once needs 16 slots.
- Hex core and CFD builds run on the mesh machine; the worker slot only waits on it.
- Opus calls: the engineer (lead and workers) calls through the planner route, its checker through the visual
  reviewer route. 16 workers at once need the concurrency budget of that quota domain raised to match, plus the
  lead's calls: `MODEL_DOMAIN_BUDGETS` (`provider:account:model=N`) or the roles' `<ROLE>_CONCURRENCY_BUDGET`
  (`src/meshpipeline/settings/inventory.py`). A personal environment reads both from its worker env object
  (`gs://<deployment>-transfer-<project number>/worker.env`), not from the code defaults.

## The container (in `startup.sh`)

`hexera-study-worker`, after the geometry-check container: the same image, env file, mounts, healthcheck, restart
policy and hostname as the other two, `--queues study_workers --concurrency ${STUDY_WORKER_SLOTS}
--prefetch-multiplier 1 --hostname study@%h`, and the geometry container's stop budget (a turn is never handed back).
`shutdown.sh` stops it and `watchdog.sh` restarts it when unhealthy and publishes `study-image` / `study-health`.

`STUDY_WORKER_SLOTS` comes from instance metadata (`md study-worker-slots`), which `create-worker-fleet.sh` writes from
its own `STUDY_WORKER_SLOTS`, default 4: four instances of the worker template give the 16 places of the pool.

The autoscaler does not count the study queue. An idle simulation worker keeps its VM while the study container holds
a turn (`runtime/celery_worker.py` `CeleryTap.neighbour_holding`), but nothing starts a VM for study demand alone.

## Compose (local stack) - not applied

```yaml
  worker-study:
    extends: { service: worker }
    command: celery -A meshpipeline.adapters.pipeline_execution.celery_app:celery_app worker
             --queues study_workers --concurrency 4 --prefetch-multiplier 1 --hostname study@%h
```

## The database

Migration `alembic/versions/0029_studies.py` adds `studies` and `study_rounds` (after `0028_part_builds`). It runs
with the normal migrate step; it changes no existing row.

## Checking it after a deploy (not before)

1. `celery -A meshpipeline.adapters.pipeline_execution.celery_app:celery_app inspect active_queues` lists
   `study_workers` on the study container.
2. Start a study of 2 builds on the public bracket from the console; both workers show "working" within a minute,
   and `GET /api/v1/parts/{sid}/studies/{id}` shows both rounds' workers settle to done or failed.
