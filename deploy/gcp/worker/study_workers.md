# The study queue's workers (workspace package 04) - written, not applied

A study's worker Opus engineers run as the Celery task `worker.tasks.study_worker_turn` on the queue `study_workers`
(`src/meshpipeline/adapters/pipeline_execution/celery_app.py`). Nothing consumes that queue until a deployment adds
the container below. This file is the config to add; it has not been applied anywhere. Applying it is Areen's deploy.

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
- Opus calls: 16 workers at once need the Opus concurrency budget of the engineer's quota domain raised to match
  (`<ROLE>_CONCURRENCY_BUDGET`, `src/meshpipeline/settings/inventory.py`), plus the lead's calls.

## The container (beside the two in `startup.sh`)

Add to `deploy/gcp/worker/startup.sh`, after the geometry-check container, with the same image and env file:

```bash
# THE STUDY QUEUE (workspace package 04): a study's worker Opus engineers, apart from the chat's geometry queue so a
# study never slows another user's chat. Concurrency = the study pool on one instance; more instances add slots.
docker run -d --name hexera-study-workers --restart unless-stopped \
  --env-file /etc/hexera/worker.env \
  -v /var/hexera/jobs:/var/hexera/jobs \
  "${WORKER_IMAGE}" \
  celery -A meshpipeline.adapters.pipeline_execution.celery_app:celery_app worker \
    --queues study_workers --concurrency "${STUDY_WORKER_SLOTS:-4}" --prefetch-multiplier 1 \
    --hostname "study@%h" --loglevel INFO
```

`STUDY_WORKER_SLOTS` comes from instance metadata like the other values (`md study-worker-slots`), default 4: four
instances of the worker template give the 16 places of the pool.

## Compose (local stack)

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
