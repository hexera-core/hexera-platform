#!/usr/bin/env bash
# Responsibility: Generate the deployment's configuration by discovering the live project rather than by hand.
# Boundaries: a name match is a hint, not a licence to guess - zero or several candidates stop with one fix.

# Generate deploy/gcp/generated.env by DISCOVERING the environment - no hand editing.
#
# Everything below is read from the authenticated gcloud session and the live project - the
# project number, the mesh job's runtime service account, the exchange bucket and the image
# URIs. The only inputs a human supplies are the five external credentials, which are
# configured in the application's own .env and never appear here.
#
# Idempotent: an existing `env` is REUSED, and only genuinely missing keys are filled in, so a
# value you deliberately changed (a region, a bucket, CORS_ORIGINS resolved by a previous deploy)
# survives a rerun. Pass --force to regenerate from scratch.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"

ENV_FILE="${DEPLOY_ENV_FILE:-${DEPLOY_DIR}/generated.env}"
FORCE=0
if [ "${1:-}" = "--force" ]; then FORCE=1; fi

# DEPLOYMENT_ID: the stable, generic ownership prefix for every resource this deployment creates.
# Never derived from the original project; defaults to the target project id (portable + unique).

# _require_exactly_one <what> <explicit-var> <newline-separated-candidates>
# Deterministic selection. A name match is a HINT, never a licence to guess: zero candidates or
# more than one both STOP the deploy with one instruction (set <explicit-var>), instead of the
# old `... | head -1` that silently accepted the first of several. On exactly one, the choice is
# left in the global _PICKED. Called as a normal statement so its `die` aborts cleanly under set -e.
_require_exactly_one() {
  local what="$1" var="$2" cands n
  cands="$(printf '%s\n' "$3" | sed '/^[[:space:]]*$/d')"
  n="$(printf '%s' "${cands}" | grep -c . || true)"
  if [ "${n}" -eq 0 ]; then
    die "no ${what} found. This deployment REUSES it and never creates it - provision it first, or set ${var} in ${ENV_FILE} to its exact name."
  elif [ "${n}" -gt 1 ]; then
    die "$(printf 'multiple candidates for the %s - refusing to guess. Set %s in %s to exactly one of:\n' "${what}" "${var}" "${ENV_FILE}")
$(printf '%s\n' "${cands}" | sed 's/^/    /')"
  fi
  _PICKED="${cands}"
}

# the discovered facts
discover() {
  PROJECT_ID="${GCP_PROJECT_ID:-$(gcloud config get-value project 2>/dev/null)}"
  # EVERY PROBE BELOW IS PINNED TO THAT PROJECT, and this one line is what pins them. Discovery
  # asks gcloud a dozen questions - does this job exist, does this bucket, has this instance an
  # address - and a bare `gcloud` answers them about whichever project the MACHINE last selected,
  # not the one being discovered. In CI the two always agree, because the auth action sets
  # CLOUDSDK_CORE_PROJECT from the deploy target; on a developer's laptop they routinely do not.
  #
  # The failure is silent and it lies in the convincing direction: discovering hexera-dev-pranav
  # from a shell pointed at hexera-dev reported "mesh job dev-mesh exists - reusing it", because
  # dev-mesh exists in hexera-dev. A generated.env built from another project's answers is bound
  # to the right project and describes the wrong one.
  export CLOUDSDK_CORE_PROJECT="${PROJECT_ID}"
  [ -n "${PROJECT_ID}" ] && [ "${PROJECT_ID}" != "(unset)" ] \
    || die "no GCP project set - run: gcloud config set project <PROJECT_ID>"

  PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)' 2>/dev/null)" \
    || die "cannot read project ${PROJECT_ID} - is the account authorised for it?"

  # Region: explicit env > gcloud run/config default > the region the mesh job actually lives in.
  REGION="${GCP_REGION:-$(gcloud config get-value run/region 2>/dev/null)}"
  if [ "${REGION}" = "(unset)" ]; then REGION=""; fi
  if [ -z "${REGION}" ]; then
    REGION="$(gcloud run jobs list --format='value(metadata.labels."cloud.googleapis.com/location")' \
                --limit 1 2>/dev/null | head -1)"
  fi
  REGION="${REGION:-us-central1}"

  # THE OPERATOR'S DECLARED NAMES. .env is where a person writes which job and bucket they want,
  # and the application reads those same values at run time, so provisioning must use them
  # verbatim rather than derive its own - otherwise it creates resources the application will
  # never look for. Values already exported win, so a caller can still override.
  if [ -f "${REPO_ROOT}/.env" ]; then
    while IFS='=' read -r _k _v; do
      case "${_k}" in
        GCP_PROJECT_ID|GCP_REGION|CLOUDRUN_JOB|GCP_MESH_BUCKET|DEPLOYMENT_ID)
          [ -n "${_v}" ] && [ -z "$(eval printf '%s' "\${${_k}:-}")" ] && export "${_k}=${_v}" ;;
      esac
    done < <(grep -E '^[A-Z_]+=' "${REPO_ROOT}/.env" 2>/dev/null || true)
  fi
  # The job the operator declared, under the name they declared it.
  CLOUDRUN_MESH_JOB="${CLOUDRUN_MESH_JOB:-${CLOUDRUN_JOB:-}}"

  # DEPLOYMENT_ID: generic ownership prefix; default = the target project id (unique + portable).
  DEPLOY_ID="${DEPLOYMENT_ID:-${PROJECT_ID}}"

  # Each mesh resource is decided on its own: if the named resource exists it is REUSED and
  # validated; if it does not, this tooling creates it. There is no mode to choose - a project
  # that already owns a mesh job can still have its exchange bucket created here.
  MESH_JOB="${CLOUDRUN_MESH_JOB:-${DEPLOY_ID}-mesh}"
  MESH_SA="${MESH_SERVICE_ACCOUNT:-${DEPLOY_ID}-mesh}"
  # the exchange bucket must be GLOBALLY unique - suffix with the project number (stable per project)
  MESH_BUCKET="${GCP_MESH_BUCKET:-${DEPLOY_ID}-exchange-${PROJECT_NUMBER}}"

  # The two OPTIONAL tiers. Their NAMES are derived here like every other resource this tooling
  # owns; what they point AT - a database, a broker, a worker group - is never guessed. Discovery
  # asks the project what exists; a database is not something to find by resemblance and attach a
  # migration to, so those stay empty until a deployment states them.
  MIGRATE_JOB="${CLOUDRUN_MIGRATE_JOB:-${DEPLOY_ID}-migrate}"
  MIGRATE_SA="${MIGRATE_SERVICE_ACCOUNT:-${DEPLOY_ID}-migrate}"
  QUEUE_DEPTH_JOB="${CLOUDRUN_QUEUE_DEPTH_JOB:-${DEPLOY_ID}-queue-depth}"
  QUEUE_DEPTH_SA="${QUEUE_DEPTH_SERVICE_ACCOUNT:-${DEPLOY_ID}-queue-depth}"
  QUEUE_DEPTH_SCHEDULER="${QUEUE_DEPTH_SCHEDULER_JOB:-${DEPLOY_ID}-queue-depth}"
  # Left empty rather than defaulted to a name: a deployment gets a console because it asked for
  # one, not because this script invented a service for it.
  CONSOLE_SERVICE="${CLOUDRUN_CONSOLE_SERVICE:-}"
  # Same reasoning for the admin console: empty until a deployment states it.
  ADMIN_SERVICE="${CLOUDRUN_ADMIN_SERVICE:-}"

  if gcloud run jobs describe "${MESH_JOB}" --region "${REGION}" >/dev/null 2>&1; then
    MESH_JOB_DISPOSITION=reused
    # Read the job's REAL runtime identity off the job itself; a job that declares none genuinely
    # runs as the default compute identity.
    _SA_FULL="$(gcloud run jobs describe "${MESH_JOB}" --region "${REGION}" \
      --format='value(spec.template.spec.template.spec.serviceAccountName)' 2>/dev/null || true)"
    if [ -n "${_SA_FULL}" ]; then MESH_SA="${_SA_FULL%%@*}"; else MESH_SA="${PROJECT_NUMBER}-compute"; fi
    MESH_SA_DISPOSITION=reused
    info "mesh job ${MESH_JOB} exists in ${REGION} - reusing it (identity ${MESH_SA})"
  else
    MESH_JOB_DISPOSITION=created
    # THE ACCOUNT IS NOT THE JOB, and inferring one disposition from the other was wrong. The mesh
    # job is created at stage 10; its runtime identity may already exist long before that - and in
    # an environment whose earlier stages have already run it always does. Probing rather than
    # inferring is what makes a partial deploy - one that created the identity and then failed
    # before the job - resumable rather than confusing.
    #
    # Declaring the account `created` here made preflight demand iam.serviceAccounts.create on
    # every run that had not yet made the job, and refuse the deploy for a permission it would
    # never have exercised - the account it was going to create was already sitting there. Probed
    # rather than assumed.
    if gcloud iam service-accounts describe \
         "${MESH_SA}@${PROJECT_ID}.iam.gserviceaccount.com" --project "${PROJECT_ID}" \
         >/dev/null 2>&1; then
      MESH_SA_DISPOSITION=reused
    else
      MESH_SA_DISPOSITION=created
    fi
    info "mesh job ${MESH_JOB} not found in ${REGION} - it will be created (identity ${MESH_SA}: ${MESH_SA_DISPOSITION})"
  fi

  if gcloud storage buckets describe "gs://${MESH_BUCKET}" >/dev/null 2>&1; then
    MESH_BUCKET_DISPOSITION=reused
    info "exchange bucket gs://${MESH_BUCKET} exists - reusing it"
  else
    MESH_BUCKET_DISPOSITION=created
    info "exchange bucket gs://${MESH_BUCKET} not found - it will be created"
  fi

  # THE DATA TIER'S ADDRESSES ARE DISCOVERED, NOT DECLARED. MIGRATE_DB_HOST and REDIS_URL are
  # allocated by Google when the instances are created, so a workflow that pins them pins a value
  # that is correct only until an instance is replaced. What the deployment DECLARES is the
  # instance NAME; the address is read back from it here, in the discovery stage, read-only.
  #
  # THIS RUNS EVEN WHEN THE DATA TIER IS NOT BEING RECONCILED, which is the whole point.
  # create-data-tier.sh also writes these values back, but it is stage 7 and only runs when 'data'
  # is among DEPLOY_COMPONENTS - so a deploy of just 'images,migrate' would otherwise reach the
  # migration with no host and either skip the schema or refuse. Discovery is the right owner: it
  # is where every other target is resolved, it costs one read per tier, and it makes the address
  # available to validation at stage 2 rather than three stages after it is first needed.
  if [ -z "${MIGRATE_DB_HOST:-}" ] && [ -n "${CLOUDSQL_INSTANCE:-}" ]; then
    # PRIVATE_ADDRESS specifically. An instance may also carry a public one, and the migration job
    # reaches the database over Direct VPC egress - resolving to the public IP would work until
    # somebody removes it, then fail for a reason nothing in the deploy explains.
    # The SAME resolution create-data-tier.sh uses, deliberately - two spellings of "the private
    # address" would be two things that can disagree, and this one is already proven against an
    # instance carrying a public address as well as a private one.
    _SQL_IP="$(gcloud sql instances describe "${CLOUDSQL_INSTANCE}" --project "${PROJECT_ID}" \
      --flatten='ipAddresses[]' --format='value(ipAddresses.type,ipAddresses.ipAddress)' 2>/dev/null \
      | awk '$1=="PRIVATE"{print $2; exit}' || true)"
    if [ -n "${_SQL_IP}" ]; then
      MIGRATE_DB_HOST="${_SQL_IP}"
      info "resolved MIGRATE_DB_HOST=${MIGRATE_DB_HOST} from Cloud SQL ${CLOUDSQL_INSTANCE}"
    else
      info "Cloud SQL ${CLOUDSQL_INSTANCE} has no private address yet - the data tier stage must create it"
    fi
  fi
  if [ -z "${REDIS_URL:-}" ] && [ -n "${REDIS_INSTANCE:-}" ]; then
    _REDIS_HOST="$(gcloud redis instances describe "${REDIS_INSTANCE}" --region "${REGION}" \
      --project "${PROJECT_ID}" --format='value(host)' 2>/dev/null || true)"
    _REDIS_PORT="$(gcloud redis instances describe "${REDIS_INSTANCE}" --region "${REGION}" \
      --project "${PROJECT_ID}" --format='value(port)' 2>/dev/null || true)"
    if [ -n "${_REDIS_HOST}" ]; then
      REDIS_URL="redis://${_REDIS_HOST}:${_REDIS_PORT:-6379}/${REDIS_DB_INDEX:-0}"
      info "resolved REDIS_URL from Memorystore ${REDIS_INSTANCE}"
    else
      info "Memorystore ${REDIS_INSTANCE} has no address yet - the data tier stage must create it"
    fi
  fi

  # THE CONSOLE'S API ORIGIN, DISCOVERED THE SAME WAY: HEXERA_API_BASE_URL is an address Google
  # allocates when the API's Cloud Run service is created, not a name this deployment picks - so
  # it is read back from the live service here rather than pinned anywhere. What the deployment
  # DECLARES is CLOUDRUN_API_SERVICE, exactly as CLOUDSQL_INSTANCE and REDIS_INSTANCE are declared
  # above; this just reads the URL off it. NEXT_PUBLIC_HEXERA_API_BASE_URL defaults to this value
  # (see emit_env), so resolving it here carries both the server-side proxy target and the
  # browser-compiled one in one read.
  #
  # ONLY ATTEMPTED WHEN A CONSOLE IS ACTUALLY CONFIGURED: a deployment with no console has no
  # /api/v1 proxy to point anywhere, so there is nothing here worth a gcloud call.
  #
  # DEGRADES SILENTLY, ON PURPOSE. The API service may not exist yet - a console can be discovered
  # before the API tier's first deploy, or this could be a rerun ahead of it - and a name that
  # does not resolve must never be guessed into a URL. Leaving HEXERA_API_BASE_URL empty here is
  # exactly what lets validate-config.sh produce its own stated refusal for a console with no API
  # origin; inventing one would just trade a clear refusal for a broken proxy nobody can explain.
  if [ -z "${HEXERA_API_BASE_URL:-}" ] && [ -n "${CONSOLE_SERVICE}" ] && [ -n "${CLOUDRUN_API_SERVICE:-}" ]; then
    _API_URL="$(gcloud run services describe "${CLOUDRUN_API_SERVICE}" --region "${REGION}" \
      --project "${PROJECT_ID}" --format='value(status.url)' 2>/dev/null || true)"
    if [ -n "${_API_URL}" ]; then
      HEXERA_API_BASE_URL="${_API_URL}"
      info "resolved HEXERA_API_BASE_URL=${HEXERA_API_BASE_URL} from Cloud Run ${CLOUDRUN_API_SERVICE}"
    else
      info "Cloud Run API service ${CLOUDRUN_API_SERVICE} has no URL yet - the console stage needs HEXERA_API_BASE_URL set before it can proceed"
    fi
  fi

  return 0
}

emit_env() {
  # THE WORKER FLEET'S WARM FLOOR, AND WHY IT IS NOT 1 EVERYWHERE. The floor is the number of
  # e2-standard-4 VMs the autoscaler holds even with an empty queue, so it is a bill that runs
  # whether or not anybody is simulating anything: one VM is ~24 core-hours and ~96 GiB-hours a
  # day, per environment, forever. Production wants that - the first job of the morning should not
  # wait for a VM to boot and a container to pull. A dev environment does not: shared dev and every
  # personal dev-<slug> fleet spend most of their life idle, and the whole point of the queue-depth
  # metric plus the off-fleet publisher is that a group at zero can still be woken.
  #
  # So the DEFAULT is decided by APP_ENV, which deploy.yml pins per target (prod for a v* tag, dev
  # for shared dev and for every slug). An explicitly stated WORKER_MIG_MIN_REPLICAS still wins, in
  # either direction - that is what "unless explicitly set" means here, and it is how a dev
  # environment that genuinely wants a warm worker asks for one.
  #
  # THIS ONLY DECIDES A NEW FLEET'S FLOOR. create-queue-depth-publisher.sh deliberately preserves
  # the LIVE autoscaler's sizing (the admin console owns it), so lowering this default does NOT
  # pull an existing fleet down to zero. Reclaiming an already-warm dev fleet is one command per
  # group - see docs/deployment/personal-environments.md.
  #
  # NO BACKTICKS ANYWHERE IN THIS FUNCTION, including out here above the heredoc: the heredoc is
  # unquoted, and the guard that enforces it (tests/unit/deploy/test_personal_environments.py)
  # slices emit_env whole rather than just its body.
  local _worker_min_default=0
  if [ "${APP_ENV:-dev}" = prod ]; then _worker_min_default=1; fi
  # THE PROVISIONING MODEL, decided by the same lever for the same kind of reason. A Spot VM is the
  # same machine at about a third of the price, on the condition that Compute Engine may reclaim it
  # with roughly thirty seconds notice. Dev work is bursty and restartable, so dev takes the trade;
  # production does not, because relaunch() re-dispatches a job rather than resuming it, and a
  # reclaimed prod VM means a customer's run starts over. create-worker-fleet.sh holds the drain
  # budget that makes the reclaim window survivable, and refuses a budget that does not fit it.
  local _worker_model_default=SPOT
  if [ "${APP_ENV:-dev}" = prod ]; then _worker_model_default=STANDARD; fi
  cat <<ENVFILE
# deploy/gcp/generated.env - GENERATED deployment state (scripts/bootstrap-env.sh).
# DO NOT HAND-EDIT: rerunning discovery preserves existing values, and deploy stages write the
# image/CORS results back here. To override a discovered value deliberately, edit and rerun -
# but this file is internal state, not a template.
# NO SECRET VALUES: only Secret Manager CONTAINER names appear below. This file is .gitignored.
#
# BOUND TO project ${PROJECT_ID} / region ${REGION}. If the active gcloud project or region
# changes, bootstrap-env REJECTS this file rather than deploy elsewhere - regenerate with --force.
# Generated $(date -u +%Y-%m-%dT%H:%M:%SZ).

# ownership
DEPLOYMENT_ID=${DEPLOY_ID}
# per-resource disposition - 'created' (this deployment owns it) or 'reused' (supplied, untouched).
# A resource marked 'reused' is validated and never modified by this tooling.
MESH_JOB_DISPOSITION=${MESH_JOB_DISPOSITION}
MESH_SA_DISPOSITION=${MESH_SA_DISPOSITION}
MESH_BUCKET_DISPOSITION=${MESH_BUCKET_DISPOSITION}

# discovered GCP environment
GCP_PROJECT_ID=${PROJECT_ID}
GCP_PROJECT_NUMBER=${PROJECT_NUMBER}
GCP_REGION=${REGION}

# Artifact Registry. The IMAGE references are deliberately left EMPTY here.
ARTIFACT_REGISTRY_REPOSITORY=${AR_REPO}
# The Cloud Run MESH JOB. The local application reads it as CLOUDRUN_JOB.
CLOUDRUN_MESH_JOB=${MESH_JOB}
# The mesh IMAGE, written by scripts/promote-release.sh as the validated digest; empty until then,
# because empty stops the deploy with one instruction rather than promoting an unvalidated image.
MESH_IMAGE=${MESH_IMAGE:-}

# the GCS exchange bucket the local pipeline and the mesh job trade workspaces through
GCP_MESH_BUCKET=${MESH_BUCKET}

# the mesh runtime identity (ID; email derived <id>@<project>.iam.gserviceaccount.com)
MESH_SERVICE_ACCOUNT=${MESH_SA}

# mesh job sizing. 8 vCPU is what the engine assessments ran on; memory is 32 GiB, the most a
# Cloud Run job allows at 8 vCPU. 16 GiB OOM-killed snappyHexMesh (exit 137) twice on the
# shell-and-tube rehearsal of 2026-09-30, at about 30 cells across the bore. snappy runs one rank
# per 3 GiB up to the vCPU count (engines/snappy/native.py), so 32 GiB runs 8 ranks at 4 GiB each
# where 16 GiB ran 5 at 3.2 GiB. Billed only while a mesh runs: about 0.12 USD more per mesh-hour.
# A deploy may override any of the three from its environment. generated.prod.env pins prod's own
# values and is not affected.
MESH_CPU=${MESH_CPU:-8}
MESH_MEMORY=${MESH_MEMORY:-32Gi}
MESH_TIMEOUT_SECONDS=${MESH_TIMEOUT_SECONDS:-14400}

# The APPLICATION image, written by scripts/promote-release.sh as the validated digest. The API
# runs it; the migration job and the queue-depth publisher run application code from the same bytes.
APP_IMAGE=${APP_IMAGE:-}

# The CONSOLE image, written by scripts/promote-release.sh as the validated digest; empty until
# then, for the same reason MESH_IMAGE and APP_IMAGE start empty. Without this, a fresh
# regeneration silently dropped a previously promoted console digest - harmless inside deploy.sh
# (the promote stage re-adds it before the console stage runs) but fatal to running
# create-console-service.sh standalone right after a bootstrap, where the API and mesh tiers
# already survive a regeneration and the console did not.
CONSOLE_IMAGE=${CONSOLE_IMAGE:-}

# the network the private-address tiers below are reached over (Cloud SQL, Memorystore)
VPC_NETWORK=${VPC_NETWORK:-default}
VPC_SUBNET=${VPC_SUBNET:-default}

# PRE-DEPLOY MIGRATION (scripts/run-migrations.sh). Migrations run ONCE from the deploy, before
# anything serves the promoted image; the API entrypoint keeps its advisory-locked self-migration as
# the safety net. EMPTY MIGRATE_DB_HOST means this deployment declares no hosted database and the
# stage is skipped - except under DEPLOY_NONINTERACTIVE, where automation may not skip a schema step.
# POSTGRES_PASSWORD_SECRET is a Secret Manager CONTAINER NAME; the value never appears here or in
# the job spec.
CLOUDRUN_MIGRATE_JOB=${MIGRATE_JOB}
MIGRATE_SERVICE_ACCOUNT=${MIGRATE_SA}
MIGRATE_DB_HOST=${MIGRATE_DB_HOST:-}
MIGRATE_DB_PORT=${MIGRATE_DB_PORT:-5432}
MIGRATE_DB_NAME=${MIGRATE_DB_NAME:-meshpipeline}
MIGRATE_DB_USER=${MIGRATE_DB_USER:-meshpipeline}
POSTGRES_PASSWORD_SECRET=${POSTGRES_PASSWORD_SECRET:-}

# QUEUE-DEPTH PUBLISHER (scripts/create-queue-depth-publisher.sh). One scheduled writer of the
# metric the worker fleet scales on, off the fleet itself so a group at zero instances can still be
# woken. EMPTY WORKER_MIG means this deployment declares no worker fleet and the stage is skipped.
#
# The thresholds are STATED (build-out plan, item 6): the autoscaler runs one instance per
# WORKER_JOBS_PER_INSTANCE queued jobs, between MIN and MAX, no faster than COOLDOWN allows. MAX is
# the cost ceiling. WORKER_JOBS_PER_INSTANCE is 1 because the worker runs celery at concurrency 1.
# The SCHEDULE is every two minutes because one publish takes ~75 s on the application image - at
# one minute the publisher overlaps itself and its writes can arrive out of order.
CLOUDRUN_QUEUE_DEPTH_JOB=${QUEUE_DEPTH_JOB}
QUEUE_DEPTH_SERVICE_ACCOUNT=${QUEUE_DEPTH_SA}
QUEUE_DEPTH_SCHEDULER_JOB=${QUEUE_DEPTH_SCHEDULER}
QUEUE_DEPTH_SCHEDULE="${QUEUE_DEPTH_SCHEDULE:-*/2 * * * *}"
# THE KEYSPACE THIS DEPLOYMENT OWNS. Empty means it has its Redis instance to itself, which is
# shared dev, production and the compose stack. A personal environment shares one Memorystore
# instance with every other one and sets dev-<slug>: so that Celery's queue names - which are
# literals in celery_app.py - cannot collide between environments.
REDIS_KEY_PREFIX=${REDIS_KEY_PREFIX:-}
# THE QUEUE, UNDER THE KEY THE WORKERS ACTUALLY WRITE. Celery stores a queue as a Redis list named
# <global_keyprefix><queue name>, and queue_depth_publisher.py does a bare LLEN of whatever it is
# handed. Composed HERE rather than defaulted in create-queue-depth-publisher.sh, because load_env
# sources this file with set -a - the file wins over the environment, so a default computed in
# the consumer would be overwritten by the value written here and never take effect.
QUEUE_NAME=${QUEUE_NAME:-${REDIS_KEY_PREFIX:-}simulation_jobs}
# The geometry-check queue, under the same prefix. Published beside QUEUE_NAME as a second series
# of the same metric (create-queue-depth-publisher.sh); the fleet is never sized on it.
GEOMETRY_QUEUE_NAME=${GEOMETRY_QUEUE_NAME:-${REDIS_KEY_PREFIX:-}geometry_checks}
# The chat's queue, the same way (celery_app.py task_routes `engineer_talk`).
TALK_QUEUE_NAME=${TALK_QUEUE_NAME:-${REDIS_KEY_PREFIX:-}engineer_talk}
REDIS_URL=${REDIS_URL:-}
WORKER_MIG=${WORKER_MIG:-}
WORKER_MIG_ZONE=${WORKER_MIG_ZONE:-}
WORKER_MIG_MIN_REPLICAS=${WORKER_MIG_MIN_REPLICAS:-${_worker_min_default}}
WORKER_PROVISIONING_MODEL=${WORKER_PROVISIONING_MODEL:-${_worker_model_default}}
WORKER_MIG_MAX_REPLICAS=${WORKER_MIG_MAX_REPLICAS:-5}
WORKER_MIG_COOLDOWN_SECONDS=${WORKER_MIG_COOLDOWN_SECONDS:-180}
WORKER_JOBS_PER_INSTANCE=${WORKER_JOBS_PER_INSTANCE:-1}

# DATA TIER (scripts/create-data-tier.sh). Discovered or created there, recorded here so the stages
# that consume them - migrations, the API service, the worker fleet - read one source.
CLOUDSQL_INSTANCE=${CLOUDSQL_INSTANCE:-}
CLOUDSQL_CONNECTION_NAME=${CLOUDSQL_CONNECTION_NAME:-}
CLOUDSQL_TIER=${CLOUDSQL_TIER:-}
REDIS_INSTANCE=${REDIS_INSTANCE:-}
REDIS_TIER=${REDIS_TIER:-}

# OBJECT STORE (scripts/create-object-storage.sh). MINIO_ACCESS_KEY is the HMAC key's PUBLIC id and
# MUST round-trip: it is what the provisioner tests to decide whether a usable key already exists.
# Dropping it here made every deploy believe there was none and mint another - GCP allows five per
# account, so the fifth deploy failed and the four before it had each left a live S3 credential
# behind. The SECRET half is a Secret Manager container name; the value never appears here.
GCP_ARTIFACTS_BUCKET=${GCP_ARTIFACTS_BUCKET:-}
OBJECT_STORE_SERVICE_ACCOUNT=${OBJECT_STORE_SERVICE_ACCOUNT:-}
MINIO_BUCKET=${MINIO_BUCKET:-}
MINIO_ENDPOINT=${MINIO_ENDPOINT:-}
MINIO_PUBLIC_ENDPOINT=${MINIO_PUBLIC_ENDPOINT:-}
MINIO_REGION=${MINIO_REGION:-}
MINIO_SECURE=${MINIO_SECURE:-}
MINIO_ACCESS_KEY=${MINIO_ACCESS_KEY:-}
MINIO_SECRET_KEY_SECRET=${MINIO_SECRET_KEY_SECRET:-}

# API SERVICE and WORKER FLEET identities (scripts/create-api-service.sh, create-worker-fleet.sh).
# EMPTY CLOUDRUN_API_SERVICE means this deployment serves no API and that stage is skipped.
CLOUDRUN_API_SERVICE=${CLOUDRUN_API_SERVICE:-}
# THE RUNTIME'S OWN HARDENING SWITCH, and it has to be emitted HERE or it does not exist at all.
# This file is REGENERATED on every deploy (stage 1) before validate-config.sh reads it (stage 2),
# so a setting this heredoc does not name is erased no matter who wrote it - including a value the
# workflow exported for exactly this purpose. That is not hypothetical: APP_ENV was set by hand in
# a prod state file, this template dropped it on the next run, and stage 2's own guard then refused
# the deploy for its absence - so no production deploy could complete AND none of the hardening
# reached create-api-service.sh.
#
# The defaults below are create-api-service.sh's own (APP_ENV=dev, API_CORS_ORIGINS=*), so a
# deployment that states neither is byte-identical to what it got before this line existed. The
# '${VAR:-default}' form is what carries a stated value through regeneration: .github/workflows/
# deploy.yml exports APP_ENV=prod and API_CORS_ORIGINS=https://console.hexera.ai for prod, and
# those survive into the regenerated file rather than being overwritten with the defaults.
#
# settings/policy.py exempts {dev, development, local, test, testing, ci} from every hardening
# guard, so APP_ENV is what decides whether the API enforces MESH_API_KEY and USER_TOKEN_SECRET or
# accepts whatever X-User-Id a caller sends. API_CORS_ORIGINS is quoted for the same reason
# QUEUE_DEPTH_SCHEDULE above is: its default is a bare '*'.
APP_ENV=${APP_ENV:-dev}
API_CORS_ORIGINS="${API_CORS_ORIGINS:-*}"
API_SERVICE_ACCOUNT=${API_SERVICE_ACCOUNT:-}
API_MIN_INSTANCES=${API_MIN_INSTANCES:-0}
API_MAX_INSTANCES=${API_MAX_INSTANCES:-5}
API_ALLOW_UNAUTHENTICATED=${API_ALLOW_UNAUTHENTICATED:-0}
GEOMETRY_CHECK_ENABLED=${GEOMETRY_CHECK_ENABLED:-false}
WORKER_SERVICE_ACCOUNT=${WORKER_SERVICE_ACCOUNT:-}
WORKER_ENV_URI=${WORKER_ENV_URI:-}

# THE OUTREACH TIER. Every one of these uses the VAR-or-empty form deliberately: load_env does
# 'set -a' and sources this file, which
# makes it win over the environment, so a bare assignment here would CLOBBER the value the
# workflow exported. Declared rather than omitted so the contract is visible - an undeclared
# variable that happens to survive is indistinguishable from one nobody meant to pass.
#
# Empty OUTREACH_ENABLED means this deployment does not run outreach, and both the section link
# and the sender stage state their own skip. Outreach is prod-only: one partner list, one mailbox.
OUTREACH_ENABLED=${OUTREACH_ENABLED:-}
OUTREACH_WORKER_JOB=${OUTREACH_WORKER_JOB:-}
# The database. OUTREACH_DB_HOST doubles as the Cloud SQL socket path - /cloudsql/CONNECTION_NAME -
# which is how the Cloud Run integration exposes it, and create-admin-service.sh adds the instance
# to the service when it sees that form.
OUTREACH_DB_HOST=${OUTREACH_DB_HOST:-}
OUTREACH_DB_NAME=${OUTREACH_DB_NAME:-}
OUTREACH_DB_USER=${OUTREACH_DB_USER:-}
OUTREACH_CLOUDSQL_INSTANCE=${OUTREACH_CLOUDSQL_INSTANCE:-}
# The KMS key the mailbox refresh token is sealed with. Absent, the console REFUSES to store a
# token rather than writing a usable credential in the clear - see lib/outreach/crypto.ts.
OUTREACH_KMS_KEY=${OUTREACH_KMS_KEY:-}
# The OAuth client. GOOGLE_CLIENT_ID is public and travels as a plain value; the secret half is a
# Secret Manager container name (GOOGLE_CLIENT_SECRET_SECRET), never a value.
GOOGLE_CLIENT_ID=${GOOGLE_CLIENT_ID:-}
GOOGLE_REDIRECT_URI=${GOOGLE_REDIRECT_URI:-}
# \`${VAR-default}\`, NOT \`${VAR:-default}\`, and the colon is the whole point. These two name secret
# containers that exist only where the feature does: dev runs no outreach and has no OAuth client,
# so its picker states every value in this block as the EMPTY STRING - "this deployment does not
# have one" - which is a decision, not an omission. \`:-\` substitutes on unset OR empty, so it
# overwrote that decision with prod's container names, the admin stage bound them as secret
# references, and Cloud Run refused the revision:
#
#   Permission denied on secret: projects/224734058693/secrets/google-client-secret/versions/latest
#
# which reads as a missing IAM grant and is not one - hexera-dev has no such container at all (GCS
# and Secret Manager both report an absent resource as a permission error rather than confirm it
# does not exist). Dropping the colon honours a stated empty and still defaults when the variable is
# genuinely unset, which is the local \`make bootstrap\` case this default was written for.
#
# Every other default in this file is safe under \`:-\`: they are sizes, or names derived from
# DEPLOY_ID, or containers that exist in every project. These two are the only ones that name an
# OPTIONAL feature's secret.
GOOGLE_CLIENT_SECRET_SECRET=${GOOGLE_CLIENT_SECRET_SECRET-google-client-secret}
OUTREACH_DB_PASSWORD_SECRET=${OUTREACH_DB_PASSWORD_SECRET-outreach-db-password}

# THE CONSOLE TIER. Empty CLOUDRUN_CONSOLE_SERVICE means this deployment serves no browser console
# and that stage is skipped - the same arrangement an API-less deployment uses above.
CLOUDRUN_CONSOLE_SERVICE=${CONSOLE_SERVICE}
CONSOLE_SERVICE_ACCOUNT=${CONSOLE_SERVICE_ACCOUNT:-${DEPLOY_ID}-console}
# Sizing. The console renders pages and proxies; it runs no model call and holds no mesh, so it is
# deliberately the smallest tier here.
CONSOLE_CPU=${CONSOLE_CPU:-1}
CONSOLE_MEMORY=${CONSOLE_MEMORY:-512Mi}
CONSOLE_CONCURRENCY=${CONSOLE_CONCURRENCY:-80}
CONSOLE_MIN_INSTANCES=${CONSOLE_MIN_INSTANCES:-0}
CONSOLE_MAX_INSTANCES=${CONSOLE_MAX_INSTANCES:-3}
# The request cap is also how long one live job-stream socket may last: the console relays the run
# page's WebSocket to the API (apps/console/src/server/stream-relay.ts), and Cloud Run ends a socket
# at its service's timeout. 900 matches the API's own cap, so the relay never cuts a socket sooner
# than the API would; the page reconnects with its cursor either way and loses no event.
CONSOLE_TIMEOUT_SECONDS=${CONSOLE_TIMEOUT_SECONDS:-900}
# THE CONSOLE IS THE PUBLIC FRONT DOOR and is invokable by anyone by design: its own Auth.js
# session is the gate, not Cloud Run's IAM. This is a stated choice, not an inherited default.
CONSOLE_INGRESS=${CONSOLE_INGRESS:-all}
CONSOLE_ALLOW_UNAUTHENTICATED=${CONSOLE_ALLOW_UNAUTHENTICATED:-1}
# NO SECRET VALUES: container names only, in the same <SETTING>_SECRET spelling every other
# credential here uses.
AUTH_SECRET_SECRET=${AUTH_SECRET_SECRET:-console-auth-secret}
# The Identity Platform web config the console signs in against. PUBLIC by design - it identifies
# the project and authorises nothing on its own - so these are plain settings, never a
# <SETTING>_SECRET container name.
NEXT_PUBLIC_FIREBASE_API_KEY=${NEXT_PUBLIC_FIREBASE_API_KEY:-}
NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN=${NEXT_PUBLIC_FIREBASE_AUTH_DOMAIN:-}
NEXT_PUBLIC_FIREBASE_PROJECT_ID=${NEXT_PUBLIC_FIREBASE_PROJECT_ID:-}
# Where the console reaches the product API. The server-side value is used by the authenticated
# /api/v1 proxy; the NEXT_PUBLIC_ one is compiled into the browser bundle and is what the
# WebSocket dials, because the stream goes browser->API directly and not through the proxy.
HEXERA_API_BASE_URL=${HEXERA_API_BASE_URL:-}
NEXT_PUBLIC_HEXERA_API_BASE_URL=${NEXT_PUBLIC_HEXERA_API_BASE_URL:-${HEXERA_API_BASE_URL:-}}

# THE ADMIN TIER. Empty CLOUDRUN_ADMIN_SERVICE means this deployment serves no admin console and
# that stage is skipped, the same arrangement the API and console tiers use.
#
# THERE IS DELIBERATELY NO PUBLIC-INVOKER TOGGLE FOR THIS TIER (the console has one, because its
# sign-in page must be publicly reachable). The admin console's gate is IAP, and IAP in front of a
# service that still carries an allUsers binding protects nothing - the two are separate checks.
# Making that a setting would make the protection optional, so it is not one.
CLOUDRUN_ADMIN_SERVICE=${ADMIN_SERVICE}
ADMIN_SERVICE_ACCOUNT=${ADMIN_SERVICE_ACCOUNT:-${DEPLOY_ID}-admin}
# The smallest tier here: it renders pages for a handful of people and runs no model call.
ADMIN_CPU=${ADMIN_CPU:-1}
ADMIN_MEMORY=${ADMIN_MEMORY:-1Gi}
ADMIN_CONCURRENCY=${ADMIN_CONCURRENCY:-80}
ADMIN_MIN_INSTANCES=${ADMIN_MIN_INSTANCES:-0}
ADMIN_MAX_INSTANCES=${ADMIN_MAX_INSTANCES:-2}
ADMIN_INGRESS=${ADMIN_INGRESS:-all}
# The promoted digest, kept across regeneration exactly as MESH_IMAGE and APP_IMAGE are.
ADMIN_IMAGE=${ADMIN_IMAGE:-}

# THE EDGE. Empty domains mean this deployment serves no custom hostname and that stage is
# skipped - the same arrangement every other optional tier uses.
#
# Cloud Run hands out no IP, so a hostname is a load balancer: a reserved global address, a
# serverless NEG per service, a URL map that routes by host, and a Google-managed certificate.
# The names below are the resources create-edge.sh reconciles; they are stated rather than derived
# so an operator can find them in the console without reading a script.
CONSOLE_DOMAIN=${CONSOLE_DOMAIN:-}
ADMIN_DOMAIN=${ADMIN_DOMAIN:-}
EDGE_IP_NAME=${EDGE_IP_NAME:-${DEPLOY_ID}-edge-ip}
EDGE_URL_MAP=${EDGE_URL_MAP:-${DEPLOY_ID}-edge}
EDGE_CERT=${EDGE_CERT:-${DEPLOY_ID}-edge-cert}

# SECRET CONTAINER NAMES (scripts/create-secrets.sh). Names only, never values - the guard in
# devtools/quality/check_deploy_secrets.py fails the build on a value here.
DEEPINFRA_API_KEY_SECRET=${DEEPINFRA_API_KEY_SECRET:-deepinfra-api-key}
DEEPSEEK_API_KEY_SECRET=${DEEPSEEK_API_KEY_SECRET:-deepseek-api-key}
OPENAI_API_KEY_SECRET=${OPENAI_API_KEY_SECRET:-openai-api-key}
# OPTIONAL and EMPTY by default (AILOOP-11): the Anthropic key's container, named only once it holds a version (a
# worker given a secret name it cannot read refuses to start). Set by the GitHub variable of the same name.
ANTHROPIC_API_KEY_SECRET=${ANTHROPIC_API_KEY_SECRET:-}
MESH_API_KEY_SECRET=${MESH_API_KEY_SECRET:-mesh-api-key}
USER_TOKEN_SECRET_SECRET=${USER_TOKEN_SECRET_SECRET:-user-token-secret}

# BILLING, OPT-IN PER DEPLOYMENT. Empty is "this deployment does not charge": the API answers its
# billing routes 503, the admin console's Billing page reports itself unconfigured, and the meter
# sweep is a stated skip. Set by GitHub ENVIRONMENT variables of the same names (deploy.yml), and
# only once the containers hold a version - a reference to an empty container is a revision that
# never becomes ready. The price ids name objects in ONE Stripe account, so each environment
# carries its own. See docs/deployment/billing.md.
STRIPE_API_KEY_SECRET=${STRIPE_API_KEY_SECRET:-}
STRIPE_WEBHOOK_SECRET_SECRET=${STRIPE_WEBHOOK_SECRET_SECRET:-}
ADMIN_API_KEY_SECRET=${ADMIN_API_KEY_SECRET:-}
STRIPE_PRICE_STARTER=${STRIPE_PRICE_STARTER:-}
STRIPE_PRICE_STARTER_OVERAGE=${STRIPE_PRICE_STARTER_OVERAGE:-}
STRIPE_PRICE_TEAM=${STRIPE_PRICE_TEAM:-}
STRIPE_PRICE_TEAM_OVERAGE=${STRIPE_PRICE_TEAM_OVERAGE:-}
STRIPE_PRICE_EXTRA_CREDITS=${STRIPE_PRICE_EXTRA_CREDITS:-}
EXTRA_CREDITS_AMOUNT=${EXTRA_CREDITS_AMOUNT:-1000}
CONSOLE_BASE_URL=${CONSOLE_BASE_URL:-}

# WORKLOAD IDENTITY FEDERATION (scripts/create-workload-identity.sh). Owner-run bootstrap, not a
# deploy stage: creating service accounts and setting project IAM is outside the deployer's roles.
WIF_POOL=${WIF_POOL:-github-actions}
WIF_PROVIDER=${WIF_PROVIDER:-github}
DEPLOYER_SERVICE_ACCOUNT=${DEPLOYER_SERVICE_ACCOUNT:-github-deployer}
ENVFILE
}

# Defaults for the names we own (kept stable so reruns reconcile rather than duplicate).
AR_REPO="${ARTIFACT_REGISTRY_REPOSITORY:-mesh}"

if [ -f "${ENV_FILE}" ] && [ "${FORCE}" -eq 0 ]; then
  # Reuse what is already configured: load it, then regenerate so any NEW key introduced by a
  # later version of this script appears, without discarding existing choices.
  info "Reusing existing ${ENV_FILE} (pass --force to regenerate)"
  # Capture what the OPERATOR explicitly requested BEFORE sourcing the file overwrites it.
  _REQ_REGION="${GCP_REGION:-}"
  _REQ_PROJECT="${GCP_PROJECT_ID:-}"
  set -a
  # shellcheck disable=SC1090  # path is chosen at runtime (DEPLOY_ENV_FILE)
  . "${ENV_FILE}"
  set +a

 # STALE-STATE GUARD
  # generated.env is BOUND to the project (and region) that produced it. If the active gcloud
  # project - or an explicitly requested region - has since changed, reusing this file would
  # silently deploy to the OLD target. Reject it and make the operator rediscover ON PURPOSE,
  # rather than deploy somewhere they did not intend.
  #
  # AN EXPLICIT REQUEST OUTRANKS THE AMBIENT CONFIG, and reading only the ambient one was a bug.
  # `gcloud config get-value project` answers "which project did this machine last `gcloud config
  # set`" - a fact about the developer's shell, not about what this run was asked to do. A caller
  # that exports GCP_PROJECT_ID has SAID which project it means. That is how CI runs (no ambient
  # config exists there at all) and how any caller targeting a project which is deliberately NOT
  # the one the operator's gcloud happens to point at says so - and reading the ambient value there
  # refused a run whose target was never in doubt, in a message naming a project nobody mentioned.
  #
  # This is the precedence lib.sh's load_env already applies, and the same treatment the region
  # check below has always had through _REQ_REGION; the project simply never got it. The protection
  # is unchanged when nothing was requested: with no GCP_PROJECT_ID the ambient project is still
  # the signal, so a developer who switched projects and forgot is still caught.
  _ambient_project="${_REQ_PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}"
  if [ -n "${_ambient_project}" ] && [ "${_ambient_project}" != "(unset)" ] \
     && [ -n "${GCP_PROJECT_ID:-}" ] && [ "${_ambient_project}" != "${GCP_PROJECT_ID}" ]; then
    die "${ENV_FILE} is bound to project '${GCP_PROJECT_ID}', but '${_ambient_project}' was requested.
   Refusing to deploy to a different project than the generated state was built for. Either:
     - point at the file's project:  GCP_PROJECT_ID=${GCP_PROJECT_ID}
     - or regenerate:    bash $(basename "${BASH_SOURCE[0]}") --force   (rediscovers for ${_ambient_project})"
  fi
  # Region: only an EXPLICIT request - the operator's own GCP_REGION (captured above) or a set
  # gcloud run/region - is a change signal; a discovered region has no ambient echo to compare to.
  _ambient_region="${_REQ_REGION:-$(gcloud config get-value run/region 2>/dev/null || true)}"
  if [ -n "${_ambient_region}" ] && [ "${_ambient_region}" != "(unset)" ] \
     && [ -n "${GCP_REGION:-}" ] && [ "${_ambient_region}" != "${GCP_REGION}" ]; then
    die "${ENV_FILE} is bound to region '${GCP_REGION}', but region '${_ambient_region}' was requested.
   Refusing to deploy to a different region. Regenerate for it: bash $(basename "${BASH_SOURCE[0]}") --force"
  fi

  AR_REPO="${ARTIFACT_REGISTRY_REPOSITORY:-${AR_REPO}}"
  discover
  # keep already-discovered/overridden values
  PROJECT_ID="${GCP_PROJECT_ID:-${PROJECT_ID}}"
  PROJECT_NUMBER="${GCP_PROJECT_NUMBER:-${PROJECT_NUMBER}}"
  REGION="${GCP_REGION:-${REGION}}"
  MESH_JOB="${CLOUDRUN_MESH_JOB:-${MESH_JOB}}"
  MESH_BUCKET="${GCP_MESH_BUCKET:-${MESH_BUCKET}}"
  MESH_SA="${MESH_SERVICE_ACCOUNT:-${MESH_SA}}"
else
  info "Discovering the deployment environment from gcloud"
  discover
fi

emit_env > "${ENV_FILE}"
info "Wrote ${ENV_FILE}"
log "deployment id  ${DEPLOY_ID}"
log "project        ${PROJECT_ID} (#${PROJECT_NUMBER})"
log "region         ${REGION}"
log "mesh job       ${MESH_JOB}  (${MESH_JOB_DISPOSITION})"
log "mesh SA        ${MESH_SA}   (${MESH_SA_DISPOSITION})"
log "mesh bucket    gs://${MESH_BUCKET}  (${MESH_BUCKET_DISPOSITION})"
log "migration      ${MIGRATE_JOB}  (${MIGRATE_DB_HOST:-no hosted database declared})"
log "queue depth    ${QUEUE_DEPTH_JOB}  (${WORKER_MIG:-no worker fleet declared})"
