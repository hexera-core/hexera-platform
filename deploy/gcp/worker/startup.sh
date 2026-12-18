#!/bin/bash
# Responsibility: Bring one worker instance up - the pipeline container, the geometry-check and study containers beside it, and nothing else.
# Owns: docker install, registry auth, and the three containers' run arguments.
# Boundaries: it runs what it is told to run; the image digest and every endpoint arrive as instance metadata.
#
# This is the MIG instance startup script. It is deliberately free of configuration: the image
# DIGEST, the database, the broker and the object store all arrive as instance metadata, so the
# instance template is the single place a deployment's values are written, and rolling the template
# is what changes them.
#
# The simulation container runs the celery worker at concurrency 1 - the fleet's capacity is its
# instance count, so a job's cost is attributable to a whole instance and one stuck job cannot
# occupy a slot another job would need. The geometry-check container beside it is the slot the
# simulation queue cannot take: an upload is drawn while a job runs, not after it. The study
# container is a third set of slots, for a study's worker engineers, so a study never takes a slot a
# chat turn or a part check needs.
set -euxo pipefail

md() { curl -sf -H 'Metadata-Flavor: Google' "http://metadata.google.internal/computeMetadata/v1/instance/attributes/$1"; }
# The project this instance runs in, asked of the metadata server rather than passed in: it is a
# fact about where we are, and a template that restated it could disagree with reality.
md_project() { curl -sf -H 'Metadata-Flavor: Google' "http://metadata.google.internal/computeMetadata/v1/project/project-id"; }

WORKER_IMAGE="$(md worker-image)"
REDIS_URL="$(md redis-url)"
REDIS_KEY_PREFIX="$(md redis-key-prefix)"
DATABASE_URL="$(md database-url)"
ENV_URI="$(md env-uri)"

export DEBIAN_FRONTEND=noninteractive
if ! command -v docker >/dev/null 2>&1; then
  apt-get update -qq
  apt-get install -y ca-certificates curl gnupg
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg
  chmod a+r /etc/apt/keyrings/docker.gpg
  echo "deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -qq
  apt-get install -y docker-ce docker-ce-cli containerd.io
  systemctl enable --now docker
fi

# The instance's own service account authenticates to Artifact Registry; no key material is placed
# on the instance, and the image is named by DIGEST so a rolled tag cannot change what runs here.
gcloud auth configure-docker "$(echo "${WORKER_IMAGE}" | cut -d/ -f1)" --quiet
docker pull "${WORKER_IMAGE}"

# The application's NON-SECRET settings (policy, model routing, limits) come from the deployment's
# env object. It carries no credential: a bucket object and instance metadata are both readable by
# anyone who can describe the instance, which is how the four credentials in the live audit came to
# be published in the first place.
mkdir -p /etc/hexera
gcloud storage cp "${ENV_URI}" /etc/hexera/worker.env --quiet
chmod 600 /etc/hexera/worker.env
# Endpoints are authoritative from metadata: whatever the env object says about where the database
# and broker live is stale the moment a deployment moves them.
{
  echo "DATABASE_URL=${DATABASE_URL}"
  echo "REDIS_URL=${REDIS_URL}"
  echo "CELERY_BROKER_URL=${REDIS_URL}"
  echo "CELERY_RESULT_BACKEND=${REDIS_URL}"
  echo "REDIS_KEY_PREFIX=${REDIS_KEY_PREFIX}"
} >> /etc/hexera/worker.env
# ...and so are the database endpoint, the object store and the deployment's own names
# (create-worker-fleet.sh), because the env object is .env.example in a personal environment:
# published once, never refreshed, and pointing the database at localhost:5432 and the store at
# localhost:9000. Each is appended only when the template states it, so an
# empty value leaves the env object's own line in force. `|| true`: a template made before these
# keys existed has no such attribute, and the metadata server answers 404.
for pair in "deployment-id:DEPLOYMENT_ID" \
            "postgres-host:POSTGRES_HOST" \
            "postgres-port:POSTGRES_PORT" \
            "postgres-db:POSTGRES_DB" \
            "postgres-user:POSTGRES_USER" \
            "minio-endpoint:MINIO_ENDPOINT" \
            "minio-public-endpoint:MINIO_PUBLIC_ENDPOINT" \
            "minio-access-key:MINIO_ACCESS_KEY" \
            "minio-bucket:MINIO_BUCKET" \
            "minio-region:MINIO_REGION" \
            "minio-secure:MINIO_SECURE" \
            "gcp-mesh-bucket:GCP_MESH_BUCKET" \
            "cloudrun-job:CLOUDRUN_JOB" \
            "cad-repair-enabled:CAD_REPAIR_ENABLED" \
            "cad-repair-review-enabled:CAD_REPAIR_REVIEW_ENABLED" \
            "cad-repair-fill-planar-holes:CAD_REPAIR_FILL_PLANAR_HOLES" \
            "cad-repair-fill-nonplanar-holes:CAD_REPAIR_FILL_NONPLANAR_HOLES" \
            "cad-repair-heal-self-intersections:CAD_REPAIR_HEAL_SELF_INTERSECTIONS" \
            "cad-repair-fix-small-faces:CAD_REPAIR_FIX_SMALL_FACES" \
            "cad-repair-max-ops:CAD_REPAIR_MAX_OPS" \
            "cad-repair-timeout-s:CAD_REPAIR_TIMEOUT_S" \
            "cad-repair-stall-limit:CAD_REPAIR_STALL_LIMIT" \
            "cad-inspect-timeout-s:CAD_INSPECT_TIMEOUT_S" \
            "cad-repair-llm-planner:CAD_REPAIR_LLM_PLANNER" \
            "cad-repair-region-loop:CAD_REPAIR_REGION_LOOP" \
            "cad-repair-mesh-probe:CAD_REPAIR_MESH_PROBE" \
            "cad-repair-package-review:CAD_REPAIR_PACKAGE_REVIEW" \
            "cad-repair-split-closed-faces:CAD_REPAIR_SPLIT_CLOSED_FACES" \
            "cad-repair-fragment-bodies:CAD_REPAIR_FRAGMENT_BODIES" \
            "cad-repair-rebuild-face:CAD_REPAIR_REBUILD_FACE" \
            "cad-repair-close-wire-gaps:CAD_REPAIR_CLOSE_WIRE_GAPS" \
            "cad-repair-resolve-sub-mesh-gap:CAD_REPAIR_RESOLVE_SUB_MESH_GAP" \
            "cad-repair-meshability-pass:CAD_REPAIR_MESHABILITY_PASS" \
            "cad-repair-tolerant-probe:CAD_REPAIR_TOLERANT_PROBE" \
            "cad-repair-investigator:CAD_REPAIR_INVESTIGATOR" \
            "cad-repair-auto-accept:CAD_REPAIR_AUTO_ACCEPT" \
            "cad-repair-budget-attempts:CAD_REPAIR_BUDGET_ATTEMPTS" \
            "cad-repair-tournament:CAD_REPAIR_TOURNAMENT" \
            "cad-repair-tournament-k:CAD_REPAIR_TOURNAMENT_K" \
            "cad-repair-memory:CAD_REPAIR_MEMORY" \
            "cad-repair-review-objection:CAD_REPAIR_REVIEW_OBJECTION" \
            "cad-repair-escalate-requires-attempts:CAD_REPAIR_ESCALATE_REQUIRES_ATTEMPTS" \
            "cad-repair-mesh-handback:CAD_REPAIR_MESH_HANDBACK" \
            "cad-repair-standalone-jobs:CAD_REPAIR_STANDALONE_JOBS" \
            "cad-repair-investigation-trace:CAD_REPAIR_INVESTIGATION_TRACE" \
            "cad-repair-engine:CAD_REPAIR_ENGINE" \
            "crs-v5-file-usd-cap:CRS_V5_FILE_USD_CAP" \
            "crs-v5-event-stdout:CRS_V5_EVENT_STDOUT" \
            "crs-v5-force-fail:CRS_V5_FORCE_FAIL" \
            "shell-ai-fix:SHELL_AI_FIX" \
            "shell-ai-fix-max-seconds:SHELL_AI_FIX_MAX_SECONDS" \
            "shell-ai-fix-max-calls:SHELL_AI_FIX_MAX_CALLS" \
            "intake-provider:INTAKE_PROVIDER" \
            "intake-model:INTAKE_MODEL" \
            "intake-effort:INTAKE_EFFORT" \
            "chat-provider:CHAT_PROVIDER" \
            "chat-model:CHAT_MODEL" \
            "chat-effort:CHAT_EFFORT" \
            "builder-provider:BUILDER_PROVIDER" \
            "builder-model:BUILDER_MODEL" \
            "builder-effort:BUILDER_EFFORT" \
            "visual-reviewer-provider:VISUAL_REVIEWER_PROVIDER" \
            "visual-reviewer-model:VISUAL_REVIEWER_MODEL" \
            "visual-reviewer-effort:VISUAL_REVIEWER_EFFORT" \
            "search-summarizer-provider:SEARCH_SUMMARIZER_PROVIDER" \
            "search-summarizer-model:SEARCH_SUMMARIZER_MODEL" \
            "search-summarizer-effort:SEARCH_SUMMARIZER_EFFORT" \
            "planner-provider:PLANNER_PROVIDER" \
            "planner-model:PLANNER_MODEL" \
            "planner-effort:PLANNER_EFFORT" \
            "shell-fixer-provider:SHELL_FIXER_PROVIDER" \
            "shell-fixer-model:SHELL_FIXER_MODEL" \
            "shell-fixer-effort:SHELL_FIXER_EFFORT" \
            "deepseek-model:DEEPSEEK_MODEL" \
            "reviewer-model:REVIEWER_MODEL" \
            "fea-local-rework:FEA_LOCAL_REWORK" \
            "shell-local-rework:SHELL_LOCAL_REWORK" \
            "public-trace-mode:PUBLIC_TRACE_MODE" \
            "allow-public-raw-trace:ALLOW_PUBLIC_RAW_TRACE" \
            "mesh-progressive-snapshot-enabled:MESH_PROGRESSIVE_SNAPSHOT_ENABLED" \
            "mesh-snappy-ranks:MESH_SNAPPY_RANKS"; do
  value="$(md "${pair%%:*}" || true)"
  if [ -n "${value}" ]; then
    echo "${pair##*:}=${value}" >> /etc/hexera/worker.env
  fi
done

# THE PROJECT, asked of the metadata server for the same reason the secrets block asks it: it is a
# fact about where this instance runs, so nothing has to state it and nothing can state it wrongly.
# It has no metadata attribute and the env object is .env.example, where the line is EMPTY - so
# without this a personal fleet has no project at all, and every mesh dispatch was refused with
# "Cloud Run compute is required for meshing but is not configured - missing: GCP_PROJECT_ID"
# while the fleet looked healthy. The job name and the exchange bucket beside it came through the
# loop above, which is why that one name was the only thing missing.
project="$(md_project || true)"
if [ -n "${project}" ]; then
  echo "GCP_PROJECT_ID=${project}" >> /etc/hexera/worker.env
fi

# A WORKER THAT CANNOT REACH THE DATABASE MUST NOT TAKE WORK. One whose database is this VM's own
# loopback took every job off the queue, failed it before the claim, dead-lettered it and could not
# record the failure - the job stayed `pending` with nothing queued (#541). Refusing to start keeps
# the job queued and makes the roll in create-worker-fleet.sh step 7 fail on this VM, by name.
# The LAST line for a name is the one docker's --env-file keeps.
if [ -z "${DATABASE_URL}" ]; then
  pg_host="$(sed -n 's/^POSTGRES_HOST=//p' /etc/hexera/worker.env | tail -n 1)"
  case "${pg_host}" in
    ""|localhost|127.*|::1)
      echo "FATAL: the worker's database is '${pg_host:-<unset>}' - this VM's own loopback. The template states no postgres-host and ${ENV_URI} carries no reachable POSTGRES_HOST; refusing to start a worker that would dead-letter every job" >&2
      exit 1 ;;
  esac
fi

# CREDENTIALS are fetched by NAME, under this instance's own identity, and only ever exist in a
# root-owned file on the instance. Metadata carries the secret's name; the value is never in the
# template, never in an object in a bucket, and never in `gcloud compute instances describe`.
# Rotating a credential is then a new secret version plus an instance roll, with nothing to edit.
#
# TRACING OFF for this block, and it must stay off. This script runs under `set -x`, which echoes
# every expanded command to the startup log and the serial console - so the assignment below would
# print each secret in full, republishing exactly what moving it into Secret Manager removed. The
# guard against a plaintext credential in a spec would still pass while the log carried the value.
set +x
for pair in "POSTGRES_PASSWORD:postgres-password-secret" \
            "MINIO_SECRET_KEY:minio-secret-key-secret" \
            "DEEPINFRA_API_KEY:deepinfra-api-key-secret" \
            "DEEPSEEK_API_KEY:deepseek-api-key-secret" \
            "OPENAI_API_KEY:openai-api-key-secret" \
            "ANTHROPIC_API_KEY:anthropic-api-key-secret"; do
  var="${pair%%:*}"; key="${pair##*:}"
  name="$(md "${key}" || true)"
  [ -n "${name}" ] || continue          # a credential this deployment does not use
  # --secret= names it; the value goes straight to the file and is never an argument or a log line.
  if value="$(gcloud secrets versions access latest --secret="${name}" --project="$(md_project)" 2>/dev/null)"; then
    printf '%s=%s\n' "${var}" "${value}" >> /etc/hexera/worker.env
  else
    echo "FATAL: cannot read secret ${name} for ${var} - refusing to start with a missing credential" >&2
    exit 1
  fi
done
unset value
set -x

# THE WORKER'S DIRECTORIES, owned by the user the image runs as. A bind mount keeps the host's
# ownership, and docker creates a missing mount point as root - while the worker runs as the
# image's non-root user. So the container could not create a single job workspace: every job on
# the fleet died on its first mkdir with "Permission denied", before the pipeline had done
# anything. The uid is read off the image rather than restated here, so a Dockerfile that changes
# it does not strand the fleet the same way again.
WORKER_UID="$(docker run --rm --entrypoint id "${WORKER_IMAGE}" -u 2>/dev/null || echo 1000)"
mkdir -p /var/lib/hexera/workspaces /var/lib/hexera/data
chown "${WORKER_UID}:${WORKER_UID}" /var/lib/hexera/workspaces /var/lib/hexera/data

# EVERY CONTAINER CARRIES THE VM'S HOSTNAME, so their celery node names are celery@<vm>,
# geometry@<vm>, talk@<vm> and study@<vm> rather than unrelated container ids. An idle simulation worker about
# to remove its own VM (src/meshpipeline/runtime/idle_retire.py) asks geometry@, talk@ and study@<its own
# hostname> whether they are running anything first - which only works if those names are
# predictable from inside the container.
WORKER_HOSTNAME="$(hostname)"

# A LIVE PROCESS IS NOT A WORKING WORKER. Shared dev, 2026-10-16: the geometry worker's broker
# connection was reset, its reconnect hung, and the container stayed "Up" for three days while no
# geometry check ran - `--restart always` only acts on a process that exits. So both containers carry
# a healthcheck that fails once the consumer's own event loop stops beating
# (src/meshpipeline/runtime/worker_liveness.py), and the watchdog installed below restarts a
# container docker has marked unhealthy. The start period covers boot and the first connect; three
# failed checks 30 s apart on top of a 120 s staleness limit restarts a stuck worker in ~4 minutes.
HEALTH_FLAGS=(--health-cmd "python -m meshpipeline.runtime.worker_liveness check"
              --health-interval 30s --health-timeout 15s --health-retries 3 --health-start-period 180s)

# --stop-timeout: when the VM is deleted, docker's own shutdown may stop this container before the
# shutdown script does (shutdown.sh). Docker's default is 10 seconds and then SIGKILL; this gives
# the running job the same budget to hand itself back to the queue whichever stop comes first.
#
# THE BUDGET COMES FROM THE TEMPLATE, because it depends on how this VM can die. A deleted
# on-demand VM gets about ninety seconds, so the budget is 75; a RECLAIMED SPOT VM gets about
# thirty, so it is 25 - and the same number has to be on the container and in shutdown.sh or
# whichever stop arrives first would use the wrong one. create-worker-fleet.sh decides it and
# passes it here; the defaults below are the on-demand values, for an instance whose template
# predates this metadata.
WORKER_STOP_TIMEOUT="$(md worker-stop-timeout || true)"
GEOMETRY_STOP_TIMEOUT="$(md geometry-stop-timeout || true)"
[[ "${WORKER_STOP_TIMEOUT}" =~ ^[0-9]+$ ]] || WORKER_STOP_TIMEOUT=75
[[ "${GEOMETRY_STOP_TIMEOUT}" =~ ^[0-9]+$ ]] || GEOMETRY_STOP_TIMEOUT=30
docker rm -f hexera-worker >/dev/null 2>&1 || true
docker run -d --name hexera-worker --restart always --stop-timeout "${WORKER_STOP_TIMEOUT}" --hostname "${WORKER_HOSTNAME}" \
  "${HEALTH_FLAGS[@]}" \
  --env-file /etc/hexera/worker.env \
  -v /var/lib/hexera/workspaces:/srv/workspaces \
  -v /var/lib/hexera/data:/srv/data \
  "${WORKER_IMAGE}" \
  celery -A meshpipeline.runtime.celery_worker worker \
    --queues simulation_jobs --concurrency 1 --loglevel info

# THE GEOMETRY CHECK, IN A CONTAINER OF ITS OWN. The scout draws an upload the moment it lands and
# the naming runs when the user says what the part is: seconds of work, with a person watching.
# Routed to the simulation queue they waited behind whichever job the slot above was running - for
# as long as that job took, up to the pipeline deadline - while the console said "drawing your
# part... in a few seconds". This container consumes ONLY `geometry_checks` (celery_app.py
# task_routes), so a check always has a slot a mesh job cannot occupy. Same image, same settings,
# same mounts. Two slots, because two uploads arriving together is ordinary and a check is light
# enough that the instance carries both beside a running job. COUNTED by the autoscaler (1 Nov): the
# demand it reads is the larger of the simulation queue's jobs and the instances the queued + running
# checks need at two slots each (queue_depth_publisher.demand - its GEOMETRY_SLOTS_PER_INSTANCE is this
# --concurrency, held equal by tests/unit/deploy/test_geometry_check_queue.py).
docker rm -f hexera-geometry-worker >/dev/null 2>&1 || true
docker run -d --name hexera-geometry-worker --restart always --stop-timeout "${GEOMETRY_STOP_TIMEOUT}" --hostname "${WORKER_HOSTNAME}" \
  "${HEALTH_FLAGS[@]}" \
  --env-file /etc/hexera/worker.env \
  -v /var/lib/hexera/workspaces:/srv/workspaces \
  -v /var/lib/hexera/data:/srv/data \
  "${WORKER_IMAGE}" \
  celery -A meshpipeline.runtime.celery_worker worker \
    --queues geometry_checks --concurrency 2 --loglevel info --hostname geometry@%h

# THE CHAT, IN A CONTAINER OF ITS OWN (18 Dec). One turn of the engineer's chat is one `worker.tasks.engineer_talk`
# on `engineer_talk` (celery_app.py task_routes). On the geometry queue's two slots a message waited behind scouts,
# namings and part readings: 60 to 388 s measured on dev, with a person watching. No chat waits for another: a turn
# mostly waits on the model, so its turns are THREADS of one process (`--pool threads`), as many at once as the template
# says (`talk-worker-slots`, create-worker-fleet.sh), default 128; the part is read on the geometry queue and pictures
# are drawn in processes of their own (runtime/drawing_child.py). Prefetch 1: a turn is acknowledged when it ends, so a busy container must not hold turns another VM
# could start. Same image, settings, mounts, healthcheck and stop budget as the geometry container. COUNTED by the
# autoscaler (queue_depth_publisher.demand, TALK_SLOTS_PER_INSTANCE), which asks for another VM when the chats fill half
# of this one's, so a message wakes a fleet at zero and the fleet grows before a chat could wait; and an
# idle simulation worker keeps its VM while this container holds a turn (CeleryTap.neighbour_holding).
TALK_WORKER_SLOTS="$(md talk-worker-slots || true)"
[[ "${TALK_WORKER_SLOTS}" =~ ^[1-9][0-9]*$ ]] || TALK_WORKER_SLOTS=128
docker rm -f hexera-talk-worker >/dev/null 2>&1 || true
docker run -d --name hexera-talk-worker --restart always --stop-timeout "${GEOMETRY_STOP_TIMEOUT}" --hostname "${WORKER_HOSTNAME}" \
  "${HEALTH_FLAGS[@]}" \
  --env-file /etc/hexera/worker.env \
  -v /var/lib/hexera/workspaces:/srv/workspaces \
  -v /var/lib/hexera/data:/srv/data \
  "${WORKER_IMAGE}" \
  celery -A meshpipeline.runtime.celery_worker worker \
    --queues engineer_talk --pool threads --concurrency "${TALK_WORKER_SLOTS}" --prefetch-multiplier 1 --loglevel info --hostname talk@%h

# THE STUDY QUEUE (workspace package 04), IN A CONTAINER OF ITS OWN. A study's worker Opus engineers
# each run as one `worker.tasks.study_worker_turn` on `study_workers` (celery_app.py task_routes),
# apart from the geometry queue, so a study of sixteen builds never sits in front of another user's
# chat turn or part check. Same image, same settings, same mounts, same healthcheck. Its slots come
# from the template (`study-worker-slots`, create-worker-fleet.sh), default 4: one slot holds one
# build. The study engine itself holds the pool to STUDY_POOL (settings/study.py) across every
# process, so extra slots stay idle and fewer make workers wait their turn in the queue. Prefetch 1:
# a turn is acknowledged on receipt, so a worker should not reserve turns it cannot start yet. The
# stop budget is the geometry container's: a turn is never handed back (the study reaps a lost one),
# so a longer one would buy nothing. NOT COUNTED by the autoscaler: an idle simulation worker keeps
# its VM while this container holds a turn (runtime/celery_worker.py CeleryTap.neighbour_holding).
STUDY_WORKER_SLOTS="$(md study-worker-slots || true)"
[[ "${STUDY_WORKER_SLOTS}" =~ ^[1-9][0-9]*$ ]] || STUDY_WORKER_SLOTS=4
docker rm -f hexera-study-worker >/dev/null 2>&1 || true
docker run -d --name hexera-study-worker --restart always --stop-timeout "${GEOMETRY_STOP_TIMEOUT}" --hostname "${WORKER_HOSTNAME}" \
  "${HEALTH_FLAGS[@]}" \
  --env-file /etc/hexera/worker.env \
  -v /var/lib/hexera/workspaces:/srv/workspaces \
  -v /var/lib/hexera/data:/srv/data \
  "${WORKER_IMAGE}" \
  celery -A meshpipeline.runtime.celery_worker worker \
    --queues study_workers --concurrency "${STUDY_WORKER_SLOTS}" --prefetch-multiplier 1 --loglevel info --hostname study@%h

# THE WATCHDOG (watchdog.sh, delivered as the `watchdog-script` metadata key): restarts a container
# docker has marked unhealthy, and publishes the `hexera/*` guest attributes - each container's image
# reference and health - that create-worker-fleet.sh reads to prove a rolled VM runs the new digest.
# A systemd unit, so it outlives this script and comes back if it dies. Cleared first: a reboot
# reruns this script, and a shutdown mark left by an earlier stop must not keep the watchdog idle.
rm -f /run/hexera-shutting-down
md watchdog-script > /usr/local/bin/hexera-worker-watchdog
chmod 755 /usr/local/bin/hexera-worker-watchdog
cat > /etc/systemd/system/hexera-worker-watchdog.service <<'UNIT'
[Unit]
Description=Hexera worker watchdog - restart an unhealthy worker container, publish what runs here
After=docker.service
Requires=docker.service

[Service]
ExecStart=/usr/local/bin/hexera-worker-watchdog
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable hexera-worker-watchdog
systemctl restart hexera-worker-watchdog

# NOTHING ELSE RUNS HERE. The queue-depth exporter used to: a systemd unit beside every worker,
# publishing the group-wide backlog against this instance's own resource. That made the fleet the
# only writer of the number that wakes the fleet, so a group at zero instances could never come
# back - the reason its minimum is 1. Publication moved to a scheduled Cloud Run job
# (deploy/gcp/scripts/create-queue-depth-publisher.sh), which reports the depth whether or not any
# instance exists.
#
# NO BEAT HERE EITHER. celery_app.py's schedule - the stalled-job reaper, the upload purge, the
# orphan reconcile - runs for a hosted deployment as the maintenance sweep, a scheduled Cloud Run
# job (deploy/gcp/scripts/create-maintenance-sweep.sh). A beat beside every worker would run the
# schedule once per instance, and the workers here consume only the simulation, geometry-check and
# study queues, so a beat's cleanup tasks would have no consumer anyway. Until that job existed nothing hosted ran the
# reaper, and a job whose instance the autoscaler replaced stayed `running` for good.
# tests/unit/deploy/test_fleet_schedule_contract.py holds both facts.
