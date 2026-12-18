#!/usr/bin/env bash
# Responsibility: Provision the worker fleet - one instance template per digest, the managed group, and the policy that FIRST sizes it.
# Owns: template naming, the rolling update that moves an existing group onto a new digest, the proof that every running
#       VM reached it (or a loud failure), the fleet's SHAPE, and whether the autoscaler removes VMs or the idle workers
#       remove themselves (its MODE, and the grant that needs).
# Boundaries: instance metadata carries secret NAMES only; the group is rolled, never recreated, and never deleted;
#             an existing autoscaler's SIZING belongs to the admin console and is not reconciled here.

# Provision the WORKER FLEET: a digest-pinned instance template, the managed instance group that
# runs it, and the autoscaler that sizes the group from the queue-depth metric.
#
#   bash deploy/gcp/scripts/create-worker-fleet.sh
#
# Idempotent and RECONCILING. An instance template is immutable, so a new one is created whenever
# what a worker would run changes, and the existing GROUP is rolled onto it - `rolling-action
# start-update`, not a delete and recreate. The group keeps its name, its autoscaler, its in-flight
# instances and its history across every rotation.
#
# WHY METADATA CARRIES NAMES AND NOT VALUES. `gcloud compute instances describe` is readable by
# anyone holding compute.instances.get, and so is the template. deploy/gcp/worker/startup.sh
# already reads its five credentials BY NAME - metadata says `postgres-password-secret`, the
# instance fetches the value under its own identity, and the value only ever exists in a root-owned
# file. This script writes the names that contract expects and nothing else; rotating a credential
# is then a new secret version plus an instance roll, with no template to edit.
#
# WHO OWNS THE SCALING KNOBS. The floor, the ceiling, the cooldown and the jobs-per-instance
# assignment belong to the ADMIN CONSOLE once the autoscaler exists. This script sets them when it
# CREATES the autoscaler and never touches them again - see step 6. The autoscaler's MODE is not one
# of them: whether it may remove VMs follows from what the workers on the new template can do, so
# step 6 sets it on every run (WORKER_SELF_RETIRE).
#
# The reason is that two writers of one policy is a race whose loser is silent. Before this split,
# every run of this script re-applied whatever `generated.<env>.env` said, so a warm floor raised
# in the console to absorb a demo would be reset by the next unrelated deploy of an unrelated tier,
# and the symptom would arrive weeks later as a cold start under load. Nothing errored, and nothing
# said what had happened.
#
# The WORKER_MIG_* variables below therefore survive as CREATION DEFAULTS. They are what a fresh
# environment comes up with, and they stop describing the running fleet the moment anyone changes
# it from the console. The Fleet page is the authority after that.
#
# WHY THE FLOOR DIFFERS BY ENVIRONMENT. Build-out plan, Decision 4: scale-to-zero in dev, a warm
# pool in prod. Dev is a shared sandbox that is idle most of the day, and the queue-depth metric now
# comes from a scheduled job off the fleet (create-queue-depth-publisher.sh), so a group at zero can
# still be woken - which is what made a floor of zero reachable at all. Prod holds a warm pool
# because a cold worker pays for a VM boot, a docker install and a multi-gigabyte image pull before
# it takes the first job, and that latency is charged to a paying customer rather than to a
# developer who is watching the console anyway.
#
# INPUTS   the deployment env (APP_IMAGE, WORKER_*, VPC_*, REDIS_URL, MIGRATE_DB_*, the *_SECRET names)
# MUTATES  the worker identity, one accessor binding per declared secret, one instance template per
#          distinct worker specification, the managed instance group, and its autoscaling policy.
set -euo pipefail
# shellcheck source=lib.sh
source "$(dirname "$0")/lib.sh"
load_env
require_vars GCP_PROJECT_ID GCP_REGION DEPLOYMENT_ID

# A deployment may declare no fleet - the mesh-only arrangement runs the pipeline on the operator's
# machine. That is a skip and it is stated, the same way the migration and the publisher state
# theirs. The group is ZONAL because everything downstream already treats it that way:
# validate-config.sh refuses a WORKER_MIG without a WORKER_MIG_ZONE, and the published metric's
# `location` label - which the autoscaler filter matches on - is that zone.
if [ -z "${WORKER_MIG:-}" ] || [ -z "${WORKER_MIG_ZONE:-}" ]; then
  info "No worker fleet configured - skipping the fleet"
  log "set WORKER_MIG and WORKER_MIG_ZONE to run pipeline work on managed instances"
  exit 0
fi

# The image is the APPLICATION image, BY DIGEST - the same bytes the API serves and the migration
# applied. A tag is refused rather than re-resolved: the fleet is the longest-lived consumer of an
# image reference here, so a moved tag would be discovered weeks later as two workers running
# different code.
require_digest_reference APP_IMAGE "${APP_IMAGE:-}"
require_vars WORKER_ENV_URI REDIS_URL

# instance shape - the live fleet's, stated rather than remembered
WORKER_MACHINE_TYPE="${WORKER_MACHINE_TYPE:-e2-standard-4}"
WORKER_BOOT_DISK_GB="${WORKER_BOOT_DISK_GB:-100}"
WORKER_BOOT_DISK_TYPE="${WORKER_BOOT_DISK_TYPE:-pd-balanced}"
WORKER_IMAGE_FAMILY="${WORKER_IMAGE_FAMILY:-ubuntu-2204-lts}"
WORKER_IMAGE_PROJECT="${WORKER_IMAGE_PROJECT:-ubuntu-os-cloud}"
VPC_NETWORK="${VPC_NETWORK:-default}"
VPC_SUBNET="${VPC_SUBNET:-default}"
WORKER_BASE_INSTANCE_NAME="${WORKER_BASE_INSTANCE_NAME:-${WORKER_MIG}}"

# SPOT OR STANDARD, AND WHAT IT COSTS BESIDES MONEY. A Spot VM is the same machine at about a
# third of the price, on the condition that Compute Engine may reclaim it at any time with a
# SHUTDOWN WINDOW OF UP TO THIRTY SECONDS - not the ninety a deleted on-demand VM gets. That one
# number is the whole design below: the drain budget has to fit inside it or the hand-back does
# not finish, and a job whose hand-back does not finish waits out its WORKER_LEASE_SECONDS (900)
# before the reaper re-runs it as worker_lost.
#
# WHAT THE MEASURED DRAIN ACTUALLY NEEDS. application/worker_handoff.py: the run notices the drain
# mark within DRAIN_POLL_SECONDS (1 s), is cancelled, gets CANCEL_GRACE_SECONDS (15 s) to unwind,
# and then the job is re-launched and the lease released. About eighteen seconds, so it fits a
# thirty-second window with room - but NOT with the 75 s budget an on-demand VM is given, which
# would be SIGKILLed two thirds of the way through. Hence a per-model budget, below.
#
# WHY DEV AND NOT PROD. Dev work is bursty and restartable: over the fourteen days to 2026-11-05
# the dev fleets were busy in 77 separate periods, median 26 min and 57% under half an hour, and
# the E2 line of the bill averaged about fifteen e2-standard-4 running. Prod stays STANDARD because
# a reclaimed VM there means a customer's run restarts from the beginning - relaunch() re-dispatches
# a job, it does not resume one - and that is not a trade production makes to save money.
#
# Decided by APP_ENV, like the fleet's warm floor (bootstrap-env.sh). An explicitly stated
# WORKER_PROVISIONING_MODEL still wins either way.
WORKER_PROVISIONING_MODEL="${WORKER_PROVISIONING_MODEL:-STANDARD}"
WORKER_PROVISIONING_MODEL="$(printf '%s' "${WORKER_PROVISIONING_MODEL}" | tr '[:lower:]' '[:upper:]')"
case "${WORKER_PROVISIONING_MODEL}" in
  STANDARD|SPOT) ;;
  *) die "WORKER_PROVISIONING_MODEL must be STANDARD or SPOT, got '${WORKER_PROVISIONING_MODEL}'" ;;
esac

# THE DRAIN BUDGET, in seconds, for each of the two containers. Read by worker/startup.sh (the
# container's own --stop-timeout) and worker/shutdown.sh (the docker stop that the VM's shutdown
# runs), so both halves of the drain agree on one number instead of hard-coding it twice.
#
# SPOT: 25 s and 10 s. The window is "up to thirty seconds" and best effort, so the budget leaves
# five seconds of headroom for the shutdown script's own startup and docker's signalling.
# STANDARD: 75 s and 30 s, the values the live fleet has always used, inside the ~90 s a deleted
# VM gets.
if [ "${WORKER_PROVISIONING_MODEL}" = SPOT ]; then
  WORKER_STOP_TIMEOUT="${WORKER_STOP_TIMEOUT:-25}"
  GEOMETRY_STOP_TIMEOUT="${GEOMETRY_STOP_TIMEOUT:-10}"
else
  WORKER_STOP_TIMEOUT="${WORKER_STOP_TIMEOUT:-75}"
  GEOMETRY_STOP_TIMEOUT="${GEOMETRY_STOP_TIMEOUT:-30}"
fi
for _n in WORKER_STOP_TIMEOUT GEOMETRY_STOP_TIMEOUT; do
  [[ "${!_n}" =~ ^[0-9]+$ ]] && [ "${!_n}" -gt 0 ] \
    || die "${_n} must be a positive whole number of seconds, got '${!_n}'"
done
# The guard that makes the paragraph above a rule rather than a comment: a Spot fleet whose drain
# budget does not fit the reclaim window silently converts every preemption into a 15-minute
# worker_lost, which looks like flakiness and not like a misconfiguration.
if [ "${WORKER_PROVISIONING_MODEL}" = SPOT ] && [ "${WORKER_STOP_TIMEOUT}" -gt 25 ]; then
  die "WORKER_PROVISIONING_MODEL is SPOT but WORKER_STOP_TIMEOUT is ${WORKER_STOP_TIMEOUT}s. A
   reclaimed Spot VM is stopped after about THIRTY seconds, so a budget above 25 leaves the
   hand-back to be SIGKILLed and the job to wait out its 900 s lease. Lower the budget, or set
   WORKER_PROVISIONING_MODEL=STANDARD."
fi

# THE STUDY SLOTS ON ONE INSTANCE (workspace package 04): the --concurrency of the study container
# (worker/startup.sh), which drains `study_workers`. One slot holds one study worker's build. The
# study engine holds the pool to STUDY_POOL (settings/study.py, 16) by itself, so this only says how
# many of those run at once on each instance; four instances at the default give the whole pool.
STUDY_WORKER_SLOTS="${STUDY_WORKER_SLOTS:-4}"
[[ "${STUDY_WORKER_SLOTS}" =~ ^[0-9]+$ ]] && [ "${STUDY_WORKER_SLOTS}" -gt 0 ] \
  || die "STUDY_WORKER_SLOTS must be a positive whole number, got '${STUDY_WORKER_SLOTS}'"

# THE CHAT'S SLOTS ON ONE INSTANCE: the --concurrency of the talk container (worker/startup.sh), which drains
# `engineer_talk`. One slot holds one chat turn, mostly waiting on the model. create-queue-depth-publisher.sh
# reads the same variable, so the demand counts the slots the fleet really has.
TALK_WORKER_SLOTS="${TALK_WORKER_SLOTS:-128}"
[[ "${TALK_WORKER_SLOTS}" =~ ^[0-9]+$ ]] && [ "${TALK_WORKER_SLOTS}" -gt 0 ] \
  || die "TALK_WORKER_SLOTS must be a positive whole number, got '${TALK_WORKER_SLOTS}'"

# scaling - the same knobs create-queue-depth-publisher.sh reads, so the two writers of this policy
# cannot disagree about it
WORKER_MIG_MIN_REPLICAS="${WORKER_MIG_MIN_REPLICAS:-0}"
WORKER_MIG_MAX_REPLICAS="${WORKER_MIG_MAX_REPLICAS:-5}"
WORKER_MIG_COOLDOWN_SECONDS="${WORKER_MIG_COOLDOWN_SECONDS:-180}"
WORKER_JOBS_PER_INSTANCE="${WORKER_JOBS_PER_INSTANCE:-1}"
# at most this many instances removed per window - see create-queue-depth-publisher.sh step 7
WORKER_SCALE_IN_MAX_REPLICAS="${WORKER_SCALE_IN_MAX_REPLICAS:-1}"
WORKER_SCALE_IN_WINDOW_SECONDS="${WORKER_SCALE_IN_WINDOW_SECONDS:-1800}"
# Under the deployment's key prefix, exactly as create-queue-depth-publisher.sh derives it: the
# autoscaler filter below names this as the series' task_id, and the publisher writes the prefixed one.
QUEUE_NAME="${QUEUE_NAME:-${REDIS_KEY_PREFIX:-}simulation_jobs}"
# queued + running, not queued alone - see create-queue-depth-publisher.sh for why
METRIC="custom.googleapis.com/hexera/worker_demand"

# WHO REMOVES A WORKER VM. `true`: the autoscaler only scales OUT, and a worker that has held no
# job for WORKER_IDLE_RETIRE_MINUTES removes its own VM (src/meshpipeline/runtime/idle_retire.py).
# `false`: the autoscaler scales in by itself, at most WORKER_SCALE_IN_MAX_REPLICAS per window.
#
# WHY `true`. A Compute Engine group that scales in picks the VM to delete, and it cannot be told
# which VMs are idle. Shared dev, 2026-09-30: the rehearsal job bc5ddb08 lost its VM at 08:29:52
# (autoscaler 3 -> 2) and again at 09:00:13 (2 -> 1, 21 s after the 30-minute scale-in window
# ran out) - both times the group deleted the busy VM and kept the idle one, on a demand figure that
# was right. Only the VM knows it is idle, so the VM decides. `false` is the escape hatch for a
# deployment whose owner will not grant the workers the right to remove themselves (step 1b): its
# fleet shrinks again, and a job on a VM it picks is handed back and started over.
WORKER_SELF_RETIRE="${WORKER_SELF_RETIRE:-true}"
case "${WORKER_SELF_RETIRE}" in
  true|false) ;;
  *) die "WORKER_SELF_RETIRE must be true or false, got '${WORKER_SELF_RETIRE}'" ;;
esac
# The custom role that grant is made of - three permissions, on the project, for the worker identity.
WORKER_SELF_RETIRE_ROLE="${WORKER_SELF_RETIRE_ROLE:-hexeraWorkerSelfRetire}"
SELF_RETIRE_PERMISSIONS="compute.instanceGroupManagers.get,compute.instanceGroupManagers.update,compute.autoscalers.get"

# rotation - see step 5 for why these values and not others. WORKER_ROLLING_TYPE is CHOSEN in step 5
# unless it is set here: proactive or opportunistic, forced.
WORKER_ROLLING_TYPE="${WORKER_ROLLING_TYPE:-}"
WORKER_ROLLING_MAX_SURGE="${WORKER_ROLLING_MAX_SURGE:-1}"
WORKER_ROLLING_MAX_UNAVAILABLE="${WORKER_ROLLING_MAX_UNAVAILABLE:-0}"
WORKER_ROLLING_MIN_READY_SECONDS="${WORKER_ROLLING_MIN_READY_SECONDS:-180}"

# verification - see step 7. How long the running VMs get to move onto the new template by
# themselves before the rest are replaced (surge first, so a worker is always serving), how long the
# roll may go WITH NO VM MOVING before this stage fails (a stall window, not a total: a 20-VM roll
# that keeps moving takes as long as it takes - dev-areen run 40152656665 reached its target about a
# minute after a fixed 2400 s total had failed it), and how often it looks.
WORKER_ROLL_FORCE_AFTER_SECONDS="${WORKER_ROLL_FORCE_AFTER_SECONDS:-900}"
WORKER_ROLL_TIMEOUT_SECONDS="${WORKER_ROLL_TIMEOUT_SECONDS:-2400}"
WORKER_ROLL_POLL_SECONDS="${WORKER_ROLL_POLL_SECONDS:-20}"
# THE BACKSTOP, scaled to the fleet: a roll that keeps "moving" without ever landing (a VM that
# flaps between booting and failing) still ends - after the replacement point, one stall window and
# this much per VM in the group. Never the rule a healthy roll meets.
WORKER_ROLL_SECONDS_PER_VM="${WORKER_ROLL_SECONDS_PER_VM:-600}"
#: A guest-attribute heartbeat older than this is a watchdog that stopped (watchdog.sh writes one
#: every 30 s), so the health it last reported is not evidence of anything.
WORKER_ROLL_HEARTBEAT_MAX_AGE_SECONDS="${WORKER_ROLL_HEARTBEAT_MAX_AGE_SECONDS:-180}"

# Set updatePolicy.minReadySec on a managed instance group. gcloud exposes no flag for it on any
# track (see the roll below), so this goes through the Compute API.
#
# THE EXISTING POLICY IS READ AND MERGED, never assumed. A PATCH on instanceGroupManagers replaces
# a nested object wholesale rather than merging into it, so sending `{"updatePolicy":{"minReadySec":
# N}}` on its own would silently discard maxSurge, maxUnavailable, replacementMethod and type - the
# very settings set immediately above - and leave the fleet rolling under defaults nobody chose.
# Reading first and writing the union keeps this additive.
_mig_patch_min_ready() {  # <mig> <zone> <seconds>
  local mig="$1" zone="$2" secs="$3" token url policy
  token="$(gcloud auth print-access-token 2>/dev/null)" || return 1
  [ -n "${token}" ] || return 1
  url="https://compute.googleapis.com/compute/v1/projects/${GCP_PROJECT_ID}/zones/${zone}/instanceGroupManagers/${mig}"
  policy="$(curl -sS -f -H "Authorization: Bearer ${token}" "${url}" 2>/dev/null \
    | python3 -c '
import json, sys
try:
    current = json.load(sys.stdin).get("updatePolicy", {})
except Exception:
    sys.exit(1)
current["minReadySec"] = int(sys.argv[1])
json.dump({"updatePolicy": current}, sys.stdout)
' "${secs}")" || return 1
  [ -n "${policy}" ] || return 1
  curl -sS -f -X PATCH "${url}" \
    -H "Authorization: Bearer ${token}" -H "Content-Type: application/json" \
    -d "${policy}" >/dev/null 2>&1
}

# THE ENDPOINTS THE INSTANCE WILL READ FROM METADATA, checked before anything is created.
#
# A CREDENTIALED BROKER URL IS A SECRET whatever the settings catalogue calls the setting, and
# instance metadata is readable by anyone who can describe the instance. Refused rather than
# published - this is the same class of disclosure the live audit found in the Cloud Run spec.
case "${REDIS_URL}" in
  *"@"*) die "REDIS_URL carries credentials in its authority, and instance metadata is readable by
   anyone holding compute.instances.get. Put the password in Secret Manager and give REDIS_URL the
   host and port only." ;;
esac
case "${WORKER_ENV_URI}" in
  gs://*) ;;
  *) die "WORKER_ENV_URI must be a gs:// object - startup.sh fetches it with \`gcloud storage cp\`.
   It holds the deployment's NON-SECRET settings only; a credential in that object is readable by
   everyone who can read the bucket." ;;
esac

# THE SETTINGS OBJECT ITSELF, PUBLISHED HERE WHEN NOTHING ELSE HAS.
#
# This used to be done once, at creation, by a script an owner ran on a laptop before the first
# deploy. There is no such step any more: an environment is created BY the deploy that asks for
# it, so the first run to reach this line may be looking at a bucket that does not exist and a
# path nothing has ever written. startup.sh fetches this object on every instance boot, so the
# fleet would come up and fail to configure itself - on an environment that otherwise looks
# finished, which is the worst version of this failure.
#
# WHAT THE CONTENT IS. .env.example, which is not a stand-in for real settings: it is GENERATED
# from src/meshpipeline/settings/inventory.py, the one authority on what a setting is and what it
# defaults to, and it is what shared dev's own worker.env was made from. It carries policy, model
# routing and limits and NO credential - which is required rather than incidental, because both a
# bucket object and instance metadata are readable by anyone who can describe the instance.
# Endpoints and credentials are injected at boot from metadata and Secret Manager respectively.
#
# AN EXISTING OBJECT IS LEFT ALONE. It may carry settings an operator changed deliberately, and
# overwriting those from a checked-in template on every deploy would silently revert them.
_worker_env_path="${WORKER_ENV_URI#gs://}"
_worker_env_bucket="${_worker_env_path%%/*}"
if ! bucket_exists "${_worker_env_bucket}"; then
  info "Creating the transfer bucket gs://${_worker_env_bucket}"
  # Uniform access and public access prevention: this object is readable by the fleet's identity,
  # not by the internet. Private by construction rather than by a later correction.
  gcloud storage buckets create "gs://${_worker_env_bucket}" \
    --project "${GCP_PROJECT_ID}" --location "${GCP_REGION}" \
    --uniform-bucket-level-access --public-access-prevention >/dev/null \
    || die "could not create gs://${_worker_env_bucket}, which is where the fleet reads its
   settings from. Without it every instance boots and fails to configure itself."
  log "transfer bucket ${_worker_env_bucket}  (created)"
fi
if gcloud storage objects describe "${WORKER_ENV_URI}" --project "${GCP_PROJECT_ID}" >/dev/null 2>&1; then
  log "worker settings ${WORKER_ENV_URI}  (present - left untouched)"
else
  info "Publishing the worker settings object to ${WORKER_ENV_URI}"
  gcloud storage cp "${REPO_ROOT}/.env.example" "${WORKER_ENV_URI}" \
    --project "${GCP_PROJECT_ID}" --quiet \
    || die "could not write ${WORKER_ENV_URI}. startup.sh fetches this object on every boot, so
   the fleet would roll onto instances that cannot configure themselves."
  log "worker settings ${WORKER_ENV_URI}  (published from .env.example)"
fi

# WHERE THE WORKERS' DATABASE IS, checked before anything rolls (#541). The template's postgres-host
# (step 3, from MIGRATE_DB_HOST) wins over the env object; without one the object's POSTGRES_HOST is
# what a worker dials, and .env.example's is localhost. A worker pointed at its own loopback takes
# jobs it can only dead-letter, so a deploy that would build one stops here instead.
case "${MIGRATE_DB_HOST:-}" in
  localhost|127.*|::1)
    die "MIGRATE_DB_HOST=${MIGRATE_DB_HOST} names a LOCAL database, which no worker VM can reach.
   It should be the Cloud SQL instance's private address - bootstrap-env.sh resolves it from
   CLOUDSQL_INSTANCE." ;;
esac
if [ -z "${MIGRATE_DB_HOST:-}" ] && [ -z "${WORKER_DATABASE_URL:-}" ]; then
  _env_pg_host="$(gcloud storage cat "${WORKER_ENV_URI}" --project "${GCP_PROJECT_ID}" 2>/dev/null \
    | sed -n 's/^POSTGRES_HOST=//p' | tail -n 1 || true)"
  case "${_env_pg_host}" in
    ""|localhost|127.*|::1)
      die "the workers would dial database '${_env_pg_host:-<unset>}': no MIGRATE_DB_HOST is resolved
   for the template, and ${WORKER_ENV_URI} says POSTGRES_HOST=${_env_pg_host:-<nothing>}. Every job
   would be taken off the queue and dead-lettered. Set CLOUDSQL_INSTANCE (or MIGRATE_DB_HOST)." ;;
  esac
  log "worker database ${_env_pg_host}  (from ${WORKER_ENV_URI} - no MIGRATE_DB_HOST to state it)"
else
  log "worker database ${MIGRATE_DB_HOST:-<WORKER_DATABASE_URL>}/${MIGRATE_DB_NAME:-meshpipeline}  (template metadata)"
fi

# `database-url` IS DELIBERATELY EMPTY unless a deployment states one, and that is a trade-off worth
# naming. startup.sh treats metadata as authoritative for the database endpoint, but a DSN that
# authenticates carries the password - in metadata, in the clear, which is exactly what moving the
# credentials into Secret Manager removed. And a DSN WITHOUT a password is worse than none:
# settings/providers.py makes DATABASE_URL, when set, THE database and ignores the POSTGRES_* parts
# entirely, so a passwordless DSN would override the password the instance just fetched and the
# worker would authenticate with nothing. Empty leaves DATABASE_URL falsy, so the worker composes
# its connection from POSTGRES_* (the template's postgres-* keys, step 3, over the env object's
# lines) plus POSTGRES_PASSWORD from Secret Manager - the
# only arrangement where metadata holds no credential and the connection still authenticates.
WORKER_DATABASE_URL="${WORKER_DATABASE_URL:-}"
case "${WORKER_DATABASE_URL}" in
  *"@"*) die "WORKER_DATABASE_URL carries credentials, and instance metadata is readable by anyone
   holding compute.instances.get. Leave it unset: the worker then reads POSTGRES_HOST/PORT/DB/USER
   from the template (MIGRATE_DB_*) and POSTGRES_PASSWORD from Secret Manager." ;;
esac

# The rotation policy is checked HERE, before anything is created: a refusal that arrives after a
# template exists has already left a resource behind for a configuration this run will not apply.
# Step 5 says why these are the values that preserve a warm pool.
if [ "${WORKER_MIG_MIN_REPLICAS}" -ge 1 ] && [ "${WORKER_ROLLING_MAX_UNAVAILABLE}" -gt 0 ]; then
  die "WORKER_ROLLING_MAX_UNAVAILABLE=${WORKER_ROLLING_MAX_UNAVAILABLE} would let the group drop
   below its warm-pool floor of ${WORKER_MIG_MIN_REPLICAS} during a rotation, which is the one thing
   the floor exists to prevent. Leave it at 0 and let maxSurge create the replacement first."
fi
case "${WORKER_ROLLING_TYPE}" in
  ""|proactive|opportunistic) ;;
  *) die "WORKER_ROLLING_TYPE must be proactive or opportunistic (or unset, to let step 5 choose),
   got '${WORKER_ROLLING_TYPE}'" ;;
esac
if [ "${WORKER_ROLLING_MAX_SURGE}" -eq 0 ] && [ "${WORKER_ROLLING_MAX_UNAVAILABLE}" -eq 0 ]; then
  die "maxSurge and maxUnavailable are both 0 - a rolling update with neither can never replace an
   instance. Compute Engine rejects it, and so does this."
fi
for knob in WORKER_ROLL_FORCE_AFTER_SECONDS WORKER_ROLL_TIMEOUT_SECONDS WORKER_ROLL_POLL_SECONDS \
            WORKER_ROLL_HEARTBEAT_MAX_AGE_SECONDS WORKER_ROLL_SECONDS_PER_VM; do
  [[ "${!knob}" =~ ^[0-9]+$ ]] || die "${knob} must be a whole number of seconds, got '${!knob}'"
done
if [ "${WORKER_ROLL_FORCE_AFTER_SECONDS}" -ge "${WORKER_ROLL_TIMEOUT_SECONDS}" ]; then
  die "WORKER_ROLL_FORCE_AFTER_SECONDS=${WORKER_ROLL_FORCE_AFTER_SECONDS} is not before
   WORKER_ROLL_TIMEOUT_SECONDS=${WORKER_ROLL_TIMEOUT_SECONDS}: the roll would fail before the VMs
   that did not move themselves were ever replaced."
fi
# substitute needs somewhere to put the replacement, which is the surge; a group configured with no
# surge can only replace an instance in place.
if [ "${WORKER_ROLLING_MAX_SURGE}" -ge 1 ]; then
  REPLACEMENT_METHOD=substitute
else
  REPLACEMENT_METHOD=recreate
fi

STARTUP="${DEPLOY_DIR}/worker/startup.sh"
[ -f "${STARTUP}" ] || die "worker startup script not found: ${STARTUP}"
# THE SHUTDOWN SCRIPT - what lets a worker VM be deleted without taking its job with it. Compute
# Engine runs it when the VM is stopped or deleted (autoscaler scale-in, a rolling update, an
# operator): it stops the worker container, whose job then hands itself back to the queue.
SHUTDOWN="${DEPLOY_DIR}/worker/shutdown.sh"
[ -f "${SHUTDOWN}" ] || die "worker shutdown script not found: ${SHUTDOWN}"
# THE WATCHDOG - what restarts a container whose consumer stopped working (docker's restart policy
# only acts on a process that exits), and what publishes the guest attributes step 7 verifies.
# startup.sh installs it from the `watchdog-script` metadata key.
WATCHDOG="${DEPLOY_DIR}/worker/watchdog.sh"
[ -f "${WATCHDOG}" ] || die "worker watchdog script not found: ${WATCHDOG}"

# Compute Engine is enabled HERE rather than in enable-apis.sh: that list is what EVERY deployment
# needs, and a mesh-only deployment has no fleet at all.
gc services enable compute.googleapis.com \
  || warn "could not enable the Compute Engine API - if it is already on, the steps below still
       work; if it is not, they fail and this is the command:
         gcloud services enable compute.googleapis.com --project ${GCP_PROJECT_ID}"

info "Worker fleet ${WORKER_MIG} in ${WORKER_MIG_ZONE}"
log "image (validated digest): ${APP_IMAGE}"

# 1) the worker identity. The live fleet runs as the project's DEFAULT COMPUTE service account with
#    the cloud-platform scope, which is why that is the fallback and not the recommendation: a named
#    account is what lets the secret grants below be about the workers rather than about every VM in
#    the project. The boundary is IAM on that account, not the access scope - a scope can only
#    narrow what a role already permits, and Secret Manager has no scope narrower than
#    cloud-platform to narrow to.
if [ -n "${WORKER_SERVICE_ACCOUNT:-}" ]; then
  WORKER_SA_EMAIL="${WORKER_SERVICE_ACCOUNT}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
  if sa_exists "${WORKER_SA_EMAIL}"; then
    log "worker identity ${WORKER_SA_EMAIL} (exists)"
  else
    info "Creating worker runtime identity ${WORKER_SA_EMAIL}"
    gc iam service-accounts create "${WORKER_SERVICE_ACCOUNT}" \
      --display-name "Hexera pipeline worker" \
      || die "could not create ${WORKER_SA_EMAIL}. Creating identities needs
   iam.serviceAccountAdmin, which a DEPLOY identity is deliberately not given. Create it once, as
   an owner:
     gcloud iam service-accounts create ${WORKER_SERVICE_ACCOUNT} --project ${GCP_PROJECT_ID} \\
       --display-name 'Hexera pipeline worker'"
  fi
else
  require_vars GCP_PROJECT_NUMBER
  WORKER_SA_EMAIL="${GCP_PROJECT_NUMBER}-compute@developer.gserviceaccount.com"
  warn "WORKER_SERVICE_ACCOUNT is unset - the fleet will run as the DEFAULT compute account
       ${WORKER_SA_EMAIL}, which every other VM in this project also runs as. Set it to give the
       workers an identity of their own."
fi
WORKER_SCOPES="${WORKER_SCOPES:-https://www.googleapis.com/auth/cloud-platform}"

# 1b) THE RIGHT TO LEAVE. A worker removes its own VM from the group (deleteInstances) or recreates
#     it on the group's current template (recreateInstances) - both are
#     compute.instanceGroupManagers.update on the group - after reading the group and its autoscaler
#     (.get on each). A custom role holds exactly those three rather than
#     roles/compute.instanceAdmin.v1, which would let every VM running as this identity create and
#     delete any VM in the project; on a fleet running as the DEFAULT compute account that is every
#     VM here.
#
#     A DEPLOY IDENTITY USUALLY CANNOT GRANT IT: creating a role needs iam.roles.create and binding
#     it needs the project's setIamPolicy, which a deployer is deliberately not given (shared dev's
#     github-deployer holds neither). So it is attempted, and a refusal prints the one command an
#     owner runs ONCE. Without the grant nothing breaks and no job is lost: each worker logs the same
#     command, stays up, and the group simply does not shrink or move onto a new template until the
#     grant exists - it takes effect at once, with no redeploy.
#
#     ITS REACH. The binding is on the project, unconditioned: IAM Conditions do not list instance
#     group managers among the resource types they can match, and a condition that silently matched
#     nothing would stop every fleet shrinking. So every VM running as this identity may resize or
#     recreate ANY group in the project - on shared dev that is the three worker fleets (dev,
#     dev-areen, dev-pranav), whose VMs are the only ones on the default compute account. A fleet
#     with its own WORKER_SERVICE_ACCOUNT confines it to that fleet's VMs.
#
#     The printed command joins its two halves with `;`, not `&&`: after a half-finished earlier
#     attempt the role already exists, its create fails, and the binding must still be made.
SELF_RETIRE_ROLE_REF="projects/${GCP_PROJECT_ID}/roles/${WORKER_SELF_RETIRE_ROLE}"
SELF_RETIRE_GRANT_CMD="gcloud iam roles create ${WORKER_SELF_RETIRE_ROLE} --project ${GCP_PROJECT_ID} --title 'Hexera worker self-retire' --permissions ${SELF_RETIRE_PERMISSIONS} --stage GA ; gcloud projects add-iam-policy-binding ${GCP_PROJECT_ID} --member serviceAccount:${WORKER_SA_EMAIL} --role ${SELF_RETIRE_ROLE_REF} --condition None"
if [ "${WORKER_SELF_RETIRE}" = true ]; then
  # The role: created, or brought up to date when it exists. Either may be refused; the BINDING is
  # the verdict, because a role that exists but is bound to nobody grants nothing.
  gc iam roles create "${WORKER_SELF_RETIRE_ROLE}" \
      --title "Hexera worker self-retire" \
      --description "Lets an idle worker remove or recreate its own VM in its managed instance group" \
      --permissions "${SELF_RETIRE_PERMISSIONS}" --stage GA >/dev/null 2>&1 \
    || gc iam roles update "${WORKER_SELF_RETIRE_ROLE}" \
      --permissions "${SELF_RETIRE_PERMISSIONS}" >/dev/null 2>&1 \
    || true
  if gc projects add-iam-policy-binding "${GCP_PROJECT_ID}" \
       --member "serviceAccount:${WORKER_SA_EMAIL}" \
       --role "${SELF_RETIRE_ROLE_REF}" --condition None >/dev/null 2>&1; then
    log "project += ${SELF_RETIRE_ROLE_REF} -> ${WORKER_SA_EMAIL}"
  else
    warn "could not grant ${WORKER_SA_EMAIL} the right to remove its own VM from ${WORKER_MIG}
       (${SELF_RETIRE_PERMISSIONS}). This deploy identity cannot change project IAM. If an owner
       has already granted it, nothing more is needed. If not, idle workers stay up and say so in
       their logs, and the group neither shrinks nor moves onto a new template until an owner runs,
       ONCE:
         ${SELF_RETIRE_GRANT_CMD}"
  fi
fi

# 2) the credentials the instance will fetch, BY NAME. Each entry is
#    `METADATA_KEY:ENV_VAR_HOLDING_THE_SECRET_NAME`, and the metadata keys are exactly the six
#    deploy/gcp/worker/startup.sh already reads. A credential this deployment does not use has no
#    key at all - startup.sh treats an absent key as "not used here" and carries on. (The Anthropic
#    key, AILOOP-11, is named only once ANTHROPIC_API_KEY_SECRET is set - empty by default.)
WORKER_SECRET_METADATA=()
WORKER_SECRET_NAMES=()
for pair in "postgres-password-secret:POSTGRES_PASSWORD_SECRET" \
            "minio-secret-key-secret:MINIO_SECRET_KEY_SECRET" \
            "deepinfra-api-key-secret:DEEPINFRA_API_KEY_SECRET" \
            "deepseek-api-key-secret:DEEPSEEK_API_KEY_SECRET" \
            "openai-api-key-secret:OPENAI_API_KEY_SECRET" \
            "anthropic-api-key-secret:ANTHROPIC_API_KEY_SECRET"; do
  meta_key="${pair%%:*}"
  holder="${pair##*:}"
  secret_name="${!holder:-}"
  [ -n "${secret_name}" ] || continue
  WORKER_SECRET_METADATA+=("${meta_key}=${secret_name}")
  WORKER_SECRET_NAMES+=("${secret_name}")
done

# The grant is PER SECRET, on the identity that opens them, rather than project-wide. A deploy
# identity may not hold secretmanager.admin; the attempt is made, a failure is reported with the
# command that fixes it, and the instance itself is the verdict - startup.sh refuses to start a
# worker whose credential it cannot read, so a missing binding cannot pass as a healthy fleet.
for secret_name in ${WORKER_SECRET_NAMES[@]+"${WORKER_SECRET_NAMES[@]}"}; do
  if grant_secret_accessor "${secret_name}" "${WORKER_SA_EMAIL}"; then
    log "secret/${secret_name} += roles/secretmanager.secretAccessor -> ${WORKER_SA_EMAIL}"
  else
    warn "could not set IAM on secret ${secret_name}. If the binding is already in place the fleet
       still starts; if it is not, every instance exits at startup and this is the command:
         gcloud secrets add-iam-policy-binding ${secret_name} --project ${GCP_PROJECT_ID} \\
           --member serviceAccount:${WORKER_SA_EMAIL} --role roles/secretmanager.secretAccessor"
  fi
done

# 2b) THE MESH EXECUTOR'S CALLER. The worker hands every mesh to the environment's Cloud Run job:
#    it uploads the workspace to the exchange bucket and starts the job with an override naming it.
#    apply-iam.sh grants that caller only when MESH_INVOKER is set, and no deploy sets it, so a
#    personal environment's fleet - the project's default compute account - could start nothing:
#    dev-areen job c337ad32 failed in 6 s, "the service that runs the mesher failed to take the
#    job", with no execution created (2026-10-11). Shared dev's bindings had been made by hand.
#    Scoped to this environment's job and bucket; a failure is reported with the command, since no
#    worker would notice it until its first mesh.
if [ -n "${CLOUDRUN_MESH_JOB:-}" ] && [ -n "${GCP_MESH_BUCKET:-}" ]; then
  if gc run jobs add-iam-policy-binding "${CLOUDRUN_MESH_JOB}" --region "${GCP_REGION}" \
       --member "serviceAccount:${WORKER_SA_EMAIL}" --role roles/run.jobsExecutorWithOverrides >/dev/null; then
    log "job/${CLOUDRUN_MESH_JOB} += roles/run.jobsExecutorWithOverrides -> ${WORKER_SA_EMAIL}"
  else
    warn "could not let ${WORKER_SA_EMAIL} start ${CLOUDRUN_MESH_JOB}. Every mesh this fleet runs
       fails at dispatch until it can; this is the command:
         gcloud run jobs add-iam-policy-binding ${CLOUDRUN_MESH_JOB} --project ${GCP_PROJECT_ID} \\
           --region ${GCP_REGION} --member serviceAccount:${WORKER_SA_EMAIL} \\
           --role roles/run.jobsExecutorWithOverrides"
  fi
  if gc storage buckets add-iam-policy-binding "gs://${GCP_MESH_BUCKET}" \
       --member "serviceAccount:${WORKER_SA_EMAIL}" --role roles/storage.objectUser >/dev/null; then
    log "gs://${GCP_MESH_BUCKET} += roles/storage.objectUser -> ${WORKER_SA_EMAIL}"
  else
    warn "could not let ${WORKER_SA_EMAIL} use gs://${GCP_MESH_BUCKET}, where every mesh's workspace
       is exchanged; this is the command:
         gcloud storage buckets add-iam-policy-binding gs://${GCP_MESH_BUCKET} --project ${GCP_PROJECT_ID} \\
           --member serviceAccount:${WORKER_SA_EMAIL} --role roles/storage.objectUser"
  fi
else
  warn "CLOUDRUN_MESH_JOB or GCP_MESH_BUCKET is unset - no mesh executor to let the fleet call"
fi

# 2c) THE BIG-MACHINE ROUTE (RUN-4). A plan too big for the mesh job runs on a Compute Engine VM that
#    runs the job's own image AS the job's own service account (adapters/mesh_execution/gce_vm.py). That
#    route needs three more grants, and no deploy made them: shared dev and dev-pranav refused every
#    such pass with "403 Forbidden ... jobs/dev-mesh", the fTetWild rung too (job bf863215, 26 Oct, 39
#    minutes); dev-areen's had been made by hand.
#      - the fleet READS the job for its image and identity: roles/run.viewer on the job (run.jobs.get;
#        jobsExecutorWithOverrides above runs it but cannot read it);
#      - the fleet starts the VM AS the job's identity: roles/iam.serviceAccountUser on that account;
#      - the job's identity PULLS the image onto the VM (Cloud Run pulls with its own service agent, a
#        VM with the account it runs as): roles/artifactregistry.reader on the image's repository.
#    Creating the VM (compute.instances.create, its disk and network) is a PROJECT grant a deploy
#    identity is not given; the worker checks every one of these at start, as itself, and logs the
#    command for any it lacks (adapters/mesh_execution/access_check.py). Each grant here is attempted;
#    a refusal prints the command that makes it.
if [ -n "${CLOUDRUN_MESH_JOB:-}" ]; then
  MESH_JOB_SA="$(gc run jobs describe "${CLOUDRUN_MESH_JOB}" --region "${GCP_REGION}" \
    --format='value(spec.template.spec.template.spec.serviceAccountName)' 2>/dev/null || true)"
  MESH_JOB_SA="${MESH_JOB_SA:-${MESH_SA_EMAIL:-}}"
  MESH_JOB_IMAGE="$(gc run jobs describe "${CLOUDRUN_MESH_JOB}" --region "${GCP_REGION}" \
    --format='value(spec.template.spec.template.spec.containers[0].image)' 2>/dev/null || true)"
  if gc run jobs add-iam-policy-binding "${CLOUDRUN_MESH_JOB}" --region "${GCP_REGION}" \
       --member "serviceAccount:${WORKER_SA_EMAIL}" --role roles/run.viewer >/dev/null; then
    log "job/${CLOUDRUN_MESH_JOB} += roles/run.viewer -> ${WORKER_SA_EMAIL}"
  else
    warn "could not let ${WORKER_SA_EMAIL} read ${CLOUDRUN_MESH_JOB}. Every mesh too big for the job
       fails at its VM until it can; this is the command:
         gcloud run jobs add-iam-policy-binding ${CLOUDRUN_MESH_JOB} --project ${GCP_PROJECT_ID} \\
           --region ${GCP_REGION} --member serviceAccount:${WORKER_SA_EMAIL} --role roles/run.viewer"
  fi
  if [ -n "${MESH_JOB_SA}" ]; then
    if gc iam service-accounts add-iam-policy-binding "${MESH_JOB_SA}" \
         --member "serviceAccount:${WORKER_SA_EMAIL}" --role roles/iam.serviceAccountUser >/dev/null; then
      log "serviceAccount/${MESH_JOB_SA} += roles/iam.serviceAccountUser -> ${WORKER_SA_EMAIL}"
    else
      warn "could not let ${WORKER_SA_EMAIL} start a VM as ${MESH_JOB_SA}; this is the command:
         gcloud iam service-accounts add-iam-policy-binding ${MESH_JOB_SA} --project ${GCP_PROJECT_ID} \\
           --member serviceAccount:${WORKER_SA_EMAIL} --role roles/iam.serviceAccountUser"
    fi
    # the repository the image lives in: <location>-docker.pkg.dev/<project>/<repository>/<image>
    if [[ "${MESH_JOB_IMAGE}" =~ ^([a-z0-9-]+)-docker\.pkg\.dev/([^/]+)/([^/]+)/ ]]; then
      MESH_REPO="projects/${BASH_REMATCH[2]}/locations/${BASH_REMATCH[1]}/repositories/${BASH_REMATCH[3]}"
      if gc artifacts repositories add-iam-policy-binding "${MESH_REPO}" \
           --member "serviceAccount:${MESH_JOB_SA}" --role roles/artifactregistry.reader >/dev/null; then
        log "${MESH_REPO} += roles/artifactregistry.reader -> ${MESH_JOB_SA}"
      else
        warn "could not let ${MESH_JOB_SA} pull the mesh image onto its VM (a repository's IAM needs
       artifactregistry.repositories.setIamPolicy). Until it can, a big mesh's VM boots and never
       starts the mesher; this is the command:
         gcloud artifacts repositories add-iam-policy-binding ${BASH_REMATCH[3]} --project ${BASH_REMATCH[2]} \\
           --location ${BASH_REMATCH[1]} --member serviceAccount:${MESH_JOB_SA} --role roles/artifactregistry.reader"
      fi
    else
      warn "the mesh job's image (${MESH_JOB_IMAGE:-unknown}) is not in Artifact Registry: make sure
       ${MESH_JOB_SA} may pull it, or a big mesh's VM boots and never starts the mesher"
    fi
  else
    warn "the mesh job's identity is unknown, so the big-machine route's actAs and image grants were not made"
  fi
fi

# 2d) WHAT THE WORKER'S OWN BOOT NEEDS, checked before anything rolls. startup.sh pulls ${APP_IMAGE}
#     and copies ${WORKER_ENV_URI} as ${WORKER_SA_EMAIL}, and a VM that cannot do either never starts
#     a container. Without this check that showed up 40 minutes into the roll as "its watchdog has
#     published nothing yet" (v0.2.5 in prod, 2026-11-14: the default compute account had lost the
#     project role that used to cover both). Each grant is attempted. A refusal is then judged from
#     the IAM policies: a binding proven absent stops the deploy here, with the command that adds it.
#     A policy this identity cannot read proves nothing, so that case only warns, and the roll in
#     step 7 reads the VM's serial console and stops within minutes if the boot really fails.
_access_py='
import json, subprocess, sys
member, permission, sufficient = "serviceAccount:" + sys.argv[1], sys.argv[2], set(sys.argv[3].split(","))
indirect = ("group:", "domain:", "principalSet:", "principal:", "allUsers", "allAuthenticatedUsers")
unknown = False
for doc in sys.argv[4:]:
    try:
        parsed = json.loads(doc) if doc.strip() else None
    except ValueError:
        parsed = None
    if parsed is None:
        unknown = True
        continue
    policies = [p.get("policy") or {} for p in parsed] if isinstance(parsed, list) else [parsed]
    for binding in (b for p in policies for b in p.get("bindings") or []):
        role, members = binding.get("role", ""), binding.get("members") or []
        custom = role.startswith(("projects/", "organizations/"))
        if binding.get("condition") and member in members and (role in sufficient or custom):
            unknown = True  # a condition may leave this repo or bucket out
        elif member in members:
            if role in sufficient:
                sys.exit(0)
            if custom:
                got = subprocess.run(["gcloud", "iam", "roles", "describe", role, "--format=json"],
                                     capture_output=True, text=True)
                try:
                    if permission in json.loads(got.stdout or "{}").get("includedPermissions", []):
                        sys.exit(0)
                except ValueError:
                    unknown = True
                if got.returncode != 0:
                    unknown = True
        elif (role in sufficient or custom) and any(m.startswith(indirect) for m in members):
            unknown = True
sys.exit(2 if unknown else 1)
'
WORKER_BOOT_GRANTS=""
_boot_missing=""
_boot_unknown=""
_boot_access() {  # <what> <permission> <sufficient roles> <grant command> <policy json>...
  local what="$1" permission="$2" sufficient="$3" cmd="$4" rc=0
  shift 4
  python3 -c "${_access_py}" "${WORKER_SA_EMAIL}" "${permission}" "${sufficient}" "$@" || rc=$?
  case "${rc}" in
    0) log "worker boot     ${WORKER_SA_EMAIL} may ${what} (already granted)" ;;
    1) _boot_missing+="       - ${what}: ${cmd}"$'\n' ;;
    *) _boot_unknown+="       - ${what}: ${cmd}"$'\n' ;;
  esac
}
_ancestors_policy="$(gc projects get-ancestors-iam-policy "${GCP_PROJECT_ID}" --format=json 2>/dev/null || true)"
if [[ "${APP_IMAGE}" =~ ^([a-z0-9-]+)-docker\.pkg\.dev/([^/]+)/([^/]+)/ ]]; then
  _app_repo="projects/${BASH_REMATCH[2]}/locations/${BASH_REMATCH[1]}/repositories/${BASH_REMATCH[3]}"
  _cmd="gcloud artifacts repositories add-iam-policy-binding ${BASH_REMATCH[3]} --project ${BASH_REMATCH[2]} --location ${BASH_REMATCH[1]} --member serviceAccount:${WORKER_SA_EMAIL} --role roles/artifactregistry.reader"
  WORKER_BOOT_GRANTS+="     ${_cmd}"$'\n'
  if gc artifacts repositories add-iam-policy-binding "${_app_repo}" \
       --member "serviceAccount:${WORKER_SA_EMAIL}" --role roles/artifactregistry.reader >/dev/null; then
    log "${_app_repo} += roles/artifactregistry.reader -> ${WORKER_SA_EMAIL}"
  else
    _repo_ancestors="${_ancestors_policy}"
    [ "${BASH_REMATCH[2]}" = "${GCP_PROJECT_ID}" ] \
      || _repo_ancestors="$(gc projects get-ancestors-iam-policy "${BASH_REMATCH[2]}" --format=json 2>/dev/null || true)"
    _boot_access "pull ${APP_IMAGE}" artifactregistry.repositories.downloadArtifacts \
      roles/artifactregistry.reader,roles/artifactregistry.writer,roles/artifactregistry.repoAdmin,roles/artifactregistry.admin,roles/viewer,roles/editor,roles/owner \
      "${_cmd}" \
      "$(gc artifacts repositories get-iam-policy "${_app_repo}" --format=json 2>/dev/null || true)" \
      "${_repo_ancestors}"
  fi
else
  warn "${APP_IMAGE} is not in Artifact Registry: make sure ${WORKER_SA_EMAIL} may pull it, or every
       worker boots and never starts a container"
fi
_cmd="gcloud storage buckets add-iam-policy-binding gs://${_worker_env_bucket} --member serviceAccount:${WORKER_SA_EMAIL} --role roles/storage.objectViewer"
WORKER_BOOT_GRANTS+="     ${_cmd}"$'\n'
if gcloud storage buckets add-iam-policy-binding "gs://${_worker_env_bucket}" --project "${GCP_PROJECT_ID}" \
     --member "serviceAccount:${WORKER_SA_EMAIL}" --role roles/storage.objectViewer >/dev/null; then
  log "gs://${_worker_env_bucket} += roles/storage.objectViewer -> ${WORKER_SA_EMAIL}"
else
  # project-level grants count only from the project that owns the bucket; an owner not
  # established leaves them unproven
  _bucket_ancestors=""
  _bucket_owner="$(gcloud storage buckets describe "gs://${_worker_env_bucket}" --project "${GCP_PROJECT_ID}" \
    --raw --format='value(projectNumber)' 2>/dev/null || true)"
  _own_number="${GCP_PROJECT_NUMBER:-$(gc projects describe "${GCP_PROJECT_ID}" --format='value(projectNumber)' 2>/dev/null || true)}"
  if [ -n "${_bucket_owner}" ] && [ "${_bucket_owner}" = "${_own_number}" ]; then
    _bucket_ancestors="${_ancestors_policy}"
  elif [ -n "${_bucket_owner}" ]; then
    _bucket_ancestors="$(gc projects get-ancestors-iam-policy "${_bucket_owner}" --format=json 2>/dev/null || true)"
  fi
  _boot_access "read ${WORKER_ENV_URI}" storage.objects.get \
    roles/storage.objectViewer,roles/storage.objectUser,roles/storage.objectAdmin,roles/storage.admin,roles/storage.legacyObjectReader,roles/storage.legacyObjectOwner,roles/viewer,roles/editor,roles/owner \
    "${_cmd}" \
    "$(gcloud storage buckets get-iam-policy "gs://${_worker_env_bucket}" --project "${GCP_PROJECT_ID}" --format=json 2>/dev/null || true)" \
    "${_bucket_ancestors}"
fi
[ -z "${_boot_missing}" ] || die "${WORKER_SA_EMAIL}, which every worker runs as, cannot boot a worker. Its IAM
   policies show no grant for:
${_boot_missing}   Nothing was rolled: a worker made now would start no container. This deploy identity cannot
   grant IAM, so an owner runs the command(s) above once, then reruns the deploy."
[ -z "${_boot_unknown}" ] || warn "could not grant ${WORKER_SA_EMAIL} what every worker's boot needs, and could not read
       the IAM policies that would show it already holds it. If it does not, the roll below stops
       as soon as a worker's startup script fails. An owner makes the grants with:
${_boot_unknown}"

# 3) the metadata the instance reads. Names in the clear, credentials never - the values were
#    checked above, before anything was created.
WORKER_METADATA=(
  "worker-image=${APP_IMAGE}"
  "redis-url=${REDIS_URL}"
  # The same keyspace the API is given - see create-api-service.sh. A fleet reading unprefixed keys
  # while the API writes prefixed ones is a queue nobody drains.
  "redis-key-prefix=${REDIS_KEY_PREFIX:-}"
  "database-url=${WORKER_DATABASE_URL}"
  "env-uri=${WORKER_ENV_URI}"
  # THE DRAIN BUDGET, read by BOTH halves of the drain: startup.sh sets it as each container's own
  # --stop-timeout, shutdown.sh uses it for the docker stop it runs when the VM goes down. Passed
  # as metadata rather than baked into the two scripts because it depends on the provisioning model
  # (a reclaimed Spot VM has ~30 s, a deleted on-demand VM ~90 s) and the scripts are static files.
  "worker-stop-timeout=${WORKER_STOP_TIMEOUT}"
  "geometry-stop-timeout=${GEOMETRY_STOP_TIMEOUT}"
  # The study container's slots (STUDY_WORKER_SLOTS above), read by startup.sh as its --concurrency.
  "study-worker-slots=${STUDY_WORKER_SLOTS}"
  # ...and the talk container's (TALK_WORKER_SLOTS above).
  "talk-worker-slots=${TALK_WORKER_SLOTS}"
  # THE OBJECT STORE AND THE DEPLOYMENT'S OWN NAMES, from the same variables create-api-service.sh
  # gives the API. The env object above is published once, from .env.example, the first time a
  # personal environment's fleet is created and never again - so without these a dev-<slug> worker
  # dialled localhost:9000: it took each geometry check off the queue, could not fetch the upload,
  # could not store the failure either, and the check stayed "pending" until the API gave up
  # (dev-areen, 2026-10-11). startup.sh appends each non-empty one to the worker's env, exactly as it
  # does the database and the broker. The ACCESS KEY ID is the public half of the HMAC pair, a plain
  # value on the API service too; the secret half stays a Secret Manager NAME (minio-secret-key-secret).
  "deployment-id=${DEPLOYMENT_ID:-}"
  # THE DATABASE ENDPOINT, from the same MIGRATE_DB_* the API service is given (create-api-service.sh
  # POSTGRES_*). The env object above is .env.example in a personal environment, which says
  # POSTGRES_HOST=localhost and POSTGRES_DB=meshpipeline - so a dev-<slug> worker dialled
  # localhost:5432, took each job off the queue, failed it before the claim, dead-lettered it in Redis
  # and could not write the failure to the database: the job stayed `pending` with an empty queue, and
  # the idle VM removed itself ten minutes later (#541; crsv5ship 26 Nov, crsv5b 29 Nov). Endpoints,
  # not credentials: the password stays a Secret Manager NAME (postgres-password-secret).
  "postgres-host=${MIGRATE_DB_HOST:-}"
  "postgres-port=${MIGRATE_DB_HOST:+${MIGRATE_DB_PORT:-5432}}"
  "postgres-db=${MIGRATE_DB_HOST:+${MIGRATE_DB_NAME:-meshpipeline}}"
  "postgres-user=${MIGRATE_DB_HOST:+${MIGRATE_DB_USER:-meshpipeline}}"
  "minio-endpoint=${MINIO_ENDPOINT:-}"
  "minio-public-endpoint=${MINIO_PUBLIC_ENDPOINT:-${MINIO_ENDPOINT:-}}"
  "minio-access-key=${MINIO_ACCESS_KEY:-}"
  "minio-bucket=${MINIO_BUCKET:-}"
  "minio-region=${MINIO_REGION:-}"
  "minio-secure=${MINIO_SECURE:-${MINIO_ENDPOINT:+true}}"
  "gcp-mesh-bucket=${GCP_MESH_BUCKET:-}"
  "cloudrun-job=${CLOUDRUN_MESH_JOB:-}"
  # Lets the VM's watchdog publish `hexera/*` guest attributes - the image each container runs and
  # its health - which is how step 7 knows a rolled VM really runs the new digest.
  "enable-guest-attributes=TRUE"
)
# The CAD repair switches, only when the deploy stated them (the workflow's cad_repair input); absent
# attributes leave the env object's shipped values in force.
[ -z "${CAD_REPAIR_ENABLED:-}" ] || WORKER_METADATA+=("cad-repair-enabled=${CAD_REPAIR_ENABLED}")
[ -z "${CAD_REPAIR_REVIEW_ENABLED:-}" ] \
  || WORKER_METADATA+=("cad-repair-review-enabled=${CAD_REPAIR_REVIEW_ENABLED}")
[ -z "${CAD_REPAIR_FILL_PLANAR_HOLES:-}" ] \
  || WORKER_METADATA+=("cad-repair-fill-planar-holes=${CAD_REPAIR_FILL_PLANAR_HOLES}")
[ -z "${CAD_REPAIR_FILL_NONPLANAR_HOLES:-}" ] \
  || WORKER_METADATA+=("cad-repair-fill-nonplanar-holes=${CAD_REPAIR_FILL_NONPLANAR_HOLES}")
[ -z "${CAD_REPAIR_HEAL_SELF_INTERSECTIONS:-}" ] \
  || WORKER_METADATA+=("cad-repair-heal-self-intersections=${CAD_REPAIR_HEAL_SELF_INTERSECTIONS}")
[ -z "${CAD_REPAIR_FIX_SMALL_FACES:-}" ] \
  || WORKER_METADATA+=("cad-repair-fix-small-faces=${CAD_REPAIR_FIX_SMALL_FACES}")
[ -z "${CAD_REPAIR_MAX_OPS:-}" ] \
  || WORKER_METADATA+=("cad-repair-max-ops=${CAD_REPAIR_MAX_OPS}")
[ -z "${CAD_REPAIR_TIMEOUT_S:-}" ] \
  || WORKER_METADATA+=("cad-repair-timeout-s=${CAD_REPAIR_TIMEOUT_S}")
# The WORKER is where both of these actually bite: node_repair_inspect and node_repair_attempt
# run here, so an inspection clock set only on the API changes nothing about what gets repaired.
[ -z "${CAD_REPAIR_STALL_LIMIT:-}" ] \
  || WORKER_METADATA+=("cad-repair-stall-limit=${CAD_REPAIR_STALL_LIMIT}")
[ -z "${CAD_INSPECT_TIMEOUT_S:-}" ] \
  || WORKER_METADATA+=("cad-inspect-timeout-s=${CAD_INSPECT_TIMEOUT_S}")
[ -z "${CAD_REPAIR_LLM_PLANNER:-}" ] \
  || WORKER_METADATA+=("cad-repair-llm-planner=${CAD_REPAIR_LLM_PLANNER}")
# The CRS v3 postures (the workflow's crs_v3 input, personal environments only). Absent, the env
# object's shipped value (off) stands.
[ -z "${CAD_REPAIR_REGION_LOOP:-}" ] \
  || WORKER_METADATA+=("cad-repair-region-loop=${CAD_REPAIR_REGION_LOOP}")
[ -z "${CAD_REPAIR_MESH_PROBE:-}" ] \
  || WORKER_METADATA+=("cad-repair-mesh-probe=${CAD_REPAIR_MESH_PROBE}")
[ -z "${CAD_REPAIR_PACKAGE_REVIEW:-}" ] \
  || WORKER_METADATA+=("cad-repair-package-review=${CAD_REPAIR_PACKAGE_REVIEW}")
[ -z "${CAD_REPAIR_SPLIT_CLOSED_FACES:-}" ] \
  || WORKER_METADATA+=("cad-repair-split-closed-faces=${CAD_REPAIR_SPLIT_CLOSED_FACES}")
[ -z "${CAD_REPAIR_FRAGMENT_BODIES:-}" ] \
  || WORKER_METADATA+=("cad-repair-fragment-bodies=${CAD_REPAIR_FRAGMENT_BODIES}")
[ -z "${CAD_REPAIR_REBUILD_FACE:-}" ] \
  || WORKER_METADATA+=("cad-repair-rebuild-face=${CAD_REPAIR_REBUILD_FACE}")
[ -z "${CAD_REPAIR_CLOSE_WIRE_GAPS:-}" ] \
  || WORKER_METADATA+=("cad-repair-close-wire-gaps=${CAD_REPAIR_CLOSE_WIRE_GAPS}")
[ -z "${CAD_REPAIR_RESOLVE_SUB_MESH_GAP:-}" ] \
  || WORKER_METADATA+=("cad-repair-resolve-sub-mesh-gap=${CAD_REPAIR_RESOLVE_SUB_MESH_GAP}")
[ -z "${CAD_REPAIR_MESHABILITY_PASS:-}" ] \
  || WORKER_METADATA+=("cad-repair-meshability-pass=${CAD_REPAIR_MESHABILITY_PASS}")
[ -z "${CAD_REPAIR_TOLERANT_PROBE:-}" ] \
  || WORKER_METADATA+=("cad-repair-tolerant-probe=${CAD_REPAIR_TOLERANT_PROBE}")
[ -z "${CAD_REPAIR_INVESTIGATOR:-}" ] \
  || WORKER_METADATA+=("cad-repair-investigator=${CAD_REPAIR_INVESTIGATOR}")
[ -z "${CAD_REPAIR_AUTO_ACCEPT:-}" ] \
  || WORKER_METADATA+=("cad-repair-auto-accept=${CAD_REPAIR_AUTO_ACCEPT}")
[ -z "${CAD_REPAIR_BUDGET_ATTEMPTS:-}" ] \
  || WORKER_METADATA+=("cad-repair-budget-attempts=${CAD_REPAIR_BUDGET_ATTEMPTS}")
[ -z "${CAD_REPAIR_TOURNAMENT:-}" ] \
  || WORKER_METADATA+=("cad-repair-tournament=${CAD_REPAIR_TOURNAMENT}")
[ -z "${CAD_REPAIR_TOURNAMENT_K:-}" ] \
  || WORKER_METADATA+=("cad-repair-tournament-k=${CAD_REPAIR_TOURNAMENT_K}")
[ -z "${CAD_REPAIR_MEMORY:-}" ] \
  || WORKER_METADATA+=("cad-repair-memory=${CAD_REPAIR_MEMORY}")
[ -z "${CAD_REPAIR_REVIEW_OBJECTION:-}" ] \
  || WORKER_METADATA+=("cad-repair-review-objection=${CAD_REPAIR_REVIEW_OBJECTION}")
[ -z "${CAD_REPAIR_ESCALATE_REQUIRES_ATTEMPTS:-}" ] \
  || WORKER_METADATA+=("cad-repair-escalate-requires-attempts=${CAD_REPAIR_ESCALATE_REQUIRES_ATTEMPTS}")
[ -z "${CAD_REPAIR_MESH_HANDBACK:-}" ] \
  || WORKER_METADATA+=("cad-repair-mesh-handback=${CAD_REPAIR_MESH_HANDBACK}")
[ -z "${CAD_REPAIR_STANDALONE_JOBS:-}" ] \
  || WORKER_METADATA+=("cad-repair-standalone-jobs=${CAD_REPAIR_STANDALONE_JOBS}")
[ -z "${CAD_REPAIR_INVESTIGATION_TRACE:-}" ] \
  || WORKER_METADATA+=("cad-repair-investigation-trace=${CAD_REPAIR_INVESTIGATION_TRACE}")
# The shell AI fix (AILOOP-11), stated on every deploy (NODE-5). With it on, shell and surface runs are made on the
# worker (the mesh job holds no model key) and their finished mesh is tidied by the loop's model route.
[ -z "${SHELL_AI_FIX:-}" ] || WORKER_METADATA+=("shell-ai-fix=${SHELL_AI_FIX}")
[ -z "${SHELL_AI_FIX_MAX_SECONDS:-}" ] || WORKER_METADATA+=("shell-ai-fix-max-seconds=${SHELL_AI_FIX_MAX_SECONDS}")
[ -z "${SHELL_AI_FIX_MAX_CALLS:-}" ] || WORKER_METADATA+=("shell-ai-fix-max-calls=${SHELL_AI_FIX_MAX_CALLS}")
# THE AI MODEL OF EVERY ROLE, per personal environment and only when stated (the workflow's
# <ROLE>_PROVIDER/_MODEL/_EFFORT_<SLUG> variables, or AI_MODEL_ALL_<SLUG> for all roles at once - see
# resolve_ai_models in lib.sh). Absent attributes leave the env object's shipped routes in force.
resolve_ai_models
[ -z "${INTAKE_PROVIDER:-}" ] || WORKER_METADATA+=("intake-provider=${INTAKE_PROVIDER}")
[ -z "${INTAKE_MODEL:-}" ] || WORKER_METADATA+=("intake-model=${INTAKE_MODEL}")
[ -z "${INTAKE_EFFORT:-}" ] || WORKER_METADATA+=("intake-effort=${INTAKE_EFFORT}")
[ -z "${CHAT_PROVIDER:-}" ] || WORKER_METADATA+=("chat-provider=${CHAT_PROVIDER}")
[ -z "${CHAT_MODEL:-}" ] || WORKER_METADATA+=("chat-model=${CHAT_MODEL}")
[ -z "${CHAT_EFFORT:-}" ] || WORKER_METADATA+=("chat-effort=${CHAT_EFFORT}")
[ -z "${BUILDER_PROVIDER:-}" ] || WORKER_METADATA+=("builder-provider=${BUILDER_PROVIDER}")
[ -z "${BUILDER_MODEL:-}" ] || WORKER_METADATA+=("builder-model=${BUILDER_MODEL}")
[ -z "${BUILDER_EFFORT:-}" ] || WORKER_METADATA+=("builder-effort=${BUILDER_EFFORT}")
[ -z "${VISUAL_REVIEWER_PROVIDER:-}" ] || WORKER_METADATA+=("visual-reviewer-provider=${VISUAL_REVIEWER_PROVIDER}")
[ -z "${VISUAL_REVIEWER_MODEL:-}" ] || WORKER_METADATA+=("visual-reviewer-model=${VISUAL_REVIEWER_MODEL}")
[ -z "${VISUAL_REVIEWER_EFFORT:-}" ] || WORKER_METADATA+=("visual-reviewer-effort=${VISUAL_REVIEWER_EFFORT}")
[ -z "${SEARCH_SUMMARIZER_PROVIDER:-}" ] || WORKER_METADATA+=("search-summarizer-provider=${SEARCH_SUMMARIZER_PROVIDER}")
[ -z "${SEARCH_SUMMARIZER_MODEL:-}" ] || WORKER_METADATA+=("search-summarizer-model=${SEARCH_SUMMARIZER_MODEL}")
[ -z "${SEARCH_SUMMARIZER_EFFORT:-}" ] || WORKER_METADATA+=("search-summarizer-effort=${SEARCH_SUMMARIZER_EFFORT}")
[ -z "${PLANNER_PROVIDER:-}" ] || WORKER_METADATA+=("planner-provider=${PLANNER_PROVIDER}")
[ -z "${PLANNER_MODEL:-}" ] || WORKER_METADATA+=("planner-model=${PLANNER_MODEL}")
[ -z "${PLANNER_EFFORT:-}" ] || WORKER_METADATA+=("planner-effort=${PLANNER_EFFORT}")
[ -z "${SHELL_FIXER_PROVIDER:-}" ] || WORKER_METADATA+=("shell-fixer-provider=${SHELL_FIXER_PROVIDER}")
[ -z "${SHELL_FIXER_MODEL:-}" ] || WORKER_METADATA+=("shell-fixer-model=${SHELL_FIXER_MODEL}")
[ -z "${SHELL_FIXER_EFFORT:-}" ] || WORKER_METADATA+=("shell-fixer-effort=${SHELL_FIXER_EFFORT}")
# capture provenance (the job record's model names), kept equal to the routes above
[ -z "${DEEPSEEK_MODEL:-}" ] || WORKER_METADATA+=("deepseek-model=${DEEPSEEK_MODEL}")
[ -z "${REVIEWER_MODEL:-}" ] || WORKER_METADATA+=("reviewer-model=${REVIEWER_MODEL}")
# The FEA local change (VER-mark24), stated on every deploy (NODE-5). With it on, a change asked at marks on a
# delivered solid mesh is made there on the worker (engines/fea_local_rework), every other element as it was.
[ -z "${FEA_LOCAL_REWORK:-}" ] || WORKER_METADATA+=("fea-local-rework=${FEA_LOCAL_REWORK}")
# The shell local change (VER-shmark3), the same way: the worker hands it to the shell run with the change's marks.
[ -z "${SHELL_LOCAL_REWORK:-}" ] || WORKER_METADATA+=("shell-local-rework=${SHELL_LOCAL_REWORK}")
# What the live page may show (D21): the workers publish trace events too, so they carry the same two switches.
[ -z "${PUBLIC_TRACE_MODE:-}" ] || WORKER_METADATA+=("public-trace-mode=${PUBLIC_TRACE_MODE}")
[ -z "${ALLOW_PUBLIC_RAW_TRACE:-}" ] || WORKER_METADATA+=("allow-public-raw-trace=${ALLOW_PUBLIC_RAW_TRACE}")
# Whether a running mesh may publish a decimated frame of itself for the viewer. The WORKER holds
# the decision - it passes the switch to the mesher as a per-execution override, because the mesh
# job and the big VM carry no env of their own - so turning this off takes effect on the next run
# rather than the next mesh image deploy.
[ -z "${MESH_PROGRESSIVE_SNAPSHOT_ENABLED:-}" ] \
  || WORKER_METADATA+=("mesh-progressive-snapshot-enabled=${MESH_PROGRESSIVE_SNAPSHOT_ENABLED}")
# The rank pin that makes a frame reachable at all. It travels with the switch above because the
# two are one decision: a frame is only read from a SERIAL snappy run, so the flag without this
# leaves a deployment holding both halves of a feature and seeing none of it.
[ -z "${MESH_SNAPPY_RANKS:-}" ] || WORKER_METADATA+=("mesh-snappy-ranks=${MESH_SNAPPY_RANKS}")
WORKER_METADATA+=(${WORKER_SECRET_METADATA[@]+"${WORKER_SECRET_METADATA[@]}"})

# The metadata list is handed to gcloud with '|' as its delimiter. Neither of the obvious
# separators works: a comma is legal inside a URL, and '@' is in every image digest - passing this
# list comma- or '@'-separated splits `app@sha256:...` into two entries and pins the fleet to
# nothing. A pipe occurs in none of these values, and that is checked rather than assumed.
for entry in "${WORKER_METADATA[@]}"; do
  case "${entry}" in
    *"|"*) die "the metadata entry '${entry%%=*}' has a '|' in its value, which is the delimiter
   this list is passed with. Give it a value without one." ;;
  esac
done

# 4) THE TEMPLATE NAME, and why it is built the way it is. An instance template is immutable, so
#    every change to what a worker runs needs a NEW NAME - and a name that collided with an existing
#    template would leave the group running the old specification while every log line claimed the
#    new one.
#
#    The name therefore carries the image digest, so a new digest always yields a new template, AND
#    a short hash of the whole specification, so a change that is NOT the digest - the machine type,
#    the broker address, a renamed secret container, an edit to startup.sh itself - also rotates the
#    fleet instead of being silently ignored until the next image build. The digest is in the name
#    in the clear because that is the thing an operator reads a template name to learn.
DIGEST="${APP_IMAGE##*@sha256:}"
# THE SELF-RETIRE MARK. A label on the template saying "VMs made from this retire themselves when
# idle" - step 5 reads it off the group's CURRENT template to decide whether the workers already
# running can be trusted to move themselves onto the new one. A worker built before
# runtime/idle_retire.py existed cannot, and no label says it can. Part of the hash below, so turning
# WORKER_SELF_RETIRE off or on is a new template, never a relabelled old one.
if [ "${WORKER_SELF_RETIRE}" = true ]; then
  SELF_RETIRE_LABEL=",self-retire=v1"
else
  SELF_RETIRE_LABEL=""
fi

# THE PROVISIONING FLAGS, composed HERE so that the hash below covers them. A template is reused
# when its NAME matches, and the name is the digest plus this hash - so a provisioning flag that is
# not hashed is a flag that cannot be changed. That is not hypothetical: the first Spot deploy
# (dev-spotcheck, 2026-11-06) built a template carrying --instance-termination-action DELETE, the
# group refused it, and removing the flag changed no hashed input - so the next run would have
# found the same name, reported "reused - the specification is unchanged", and failed identically.
# Hashing the flags makes a change to them a new template, which is the only thing that can fix it.
#
# NO --instance-termination-action. It reads like the right thing - a reclaimed VM that merely
# STOPS would sit in the group as a TERMINATED instance for the group to repair, where a deleted
# one is just recreated - and Compute Engine REFUSES it outright for a group member:
#
#   ERROR: (gcloud.compute.instance-groups.managed.create) Could not fetch resource:
#    - Spot virtual machines with termination action set to DELETE cannot be used with
#      Managed Instance Groups.
#
# The group already owns that decision: a managed instance group deletes and recreates its own
# reclaimed Spot VMs. gcloud derives the rest of what SPOT implies - automaticRestart false,
# onHostMaintenance TERMINATE - so stating those here would only conflict with it.
PROVISIONING_FLAGS=(--provisioning-model "${WORKER_PROVISIONING_MODEL}")

SPEC_HASH="$(printf '%s\n' "${APP_IMAGE}" "${WORKER_MACHINE_TYPE}" "${WORKER_BOOT_DISK_GB}" \
  "${PROVISIONING_FLAGS[@]}" \
  "${WORKER_BOOT_DISK_TYPE}" "${WORKER_IMAGE_FAMILY}" "${WORKER_IMAGE_PROJECT}" "${VPC_NETWORK}" \
  "${VPC_SUBNET}" "${WORKER_SA_EMAIL}" "${WORKER_SCOPES}" "${WORKER_METADATA[@]}" \
  "${SELF_RETIRE_LABEL}" \
  | cat - "${STARTUP}" "${SHUTDOWN}" "${WATCHDOG}" \
  | python3 -c 'import hashlib,sys;print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest()[:6])')"
TEMPLATE="${WORKER_TEMPLATE_PREFIX:-${WORKER_MIG}-tpl}-${DIGEST:0:12}-${SPEC_HASH}"
[ ${#TEMPLATE} -le 63 ] \
  || die "instance template name '${TEMPLATE}' is ${#TEMPLATE} characters; Compute Engine allows 63.
   Shorten it with WORKER_TEMPLATE_PREFIX."
[[ "${TEMPLATE}" =~ ^[a-z]([-a-z0-9]*[a-z0-9])?$ ]] \
  || die "instance template name '${TEMPLATE}' is not a valid Compute Engine name (lowercase letter,
   then lowercase letters, digits or hyphens). Set WORKER_TEMPLATE_PREFIX."

if gc compute instance-templates describe "${TEMPLATE}" >/dev/null 2>&1; then
  TEMPLATE_DISPOSITION=reused
  log "template        ${TEMPLATE}  (reused - the specification is unchanged)"
else
  TEMPLATE_DISPOSITION=created
  # REGION-QUALIFIED SUBNET. An instance template is a global resource, so a bare subnet name is
# ambiguous - every region has a `default` - and gcloud refuses it with "Underspecified resource
# [default]". The fleet's subnet is the one in the deployment's own region.
WORKER_SUBNET_REF="projects/${GCP_PROJECT_ID}/regions/${GCP_REGION}/subnetworks/${VPC_SUBNET}"
info "Creating instance template ${TEMPLATE} (${WORKER_PROVISIONING_MODEL})"
  # THE PROVISIONING MODEL, and the flag that must NOT accompany it. --provisioning-model carries
  # STANDARD or SPOT; gcloud derives the rest of what SPOT implies - no automatic restart, no live
  # migration - so passing those here would only conflict with it.
  #
  # The flags were composed ABOVE, before SPEC_HASH, so that changing them rotates the template.
  # --no-address: a worker has no public address and reaches Artifact Registry, Secret Manager and
  # the model providers through Cloud NAT, which is what the live fleet already does.
  gc compute instance-templates create "${TEMPLATE}" \
    "${PROVISIONING_FLAGS[@]}" \
    --machine-type "${WORKER_MACHINE_TYPE}" \
    --image-family "${WORKER_IMAGE_FAMILY}" \
    --image-project "${WORKER_IMAGE_PROJECT}" \
    --boot-disk-size "${WORKER_BOOT_DISK_GB}GB" \
    --boot-disk-type "${WORKER_BOOT_DISK_TYPE}" \
    --network "${VPC_NETWORK}" \
    --subnet "${WORKER_SUBNET_REF}" \
    --no-address \
    --service-account "${WORKER_SA_EMAIL}" \
    --scopes "${WORKER_SCOPES}" \
    --labels "app=hexera,component=worker,version=0-0-1,deployment-id=${DEPLOYMENT_ID},managed-by=deploy${SELF_RETIRE_LABEL}" \
    --metadata-from-file "startup-script=${STARTUP},shutdown-script=${SHUTDOWN},watchdog-script=${WATCHDOG}" \
    --metadata "^|^$(IFS='|'; printf '%s' "${WORKER_METADATA[*]}")"
  log "template        ${TEMPLATE}  (created - ${#WORKER_SECRET_METADATA[@]} secret NAME(s) in metadata, no value)"
fi

# 5) THE GROUP, and the rotation. A group that does not exist is created at its floor. A group that
#    DOES exist is rolled - never deleted, never recreated - so its name, its autoscaler, its
#    instance history and any work in flight all survive the change of digest.
#
#    THE SURGE MATH IS THE WARM-POOL GUARANTEE. maxUnavailable=0 means the group may never take an
#    instance out of service to replace it; maxSurge=1 means it creates the replacement first. A
#    prod pool of N therefore sits at N+1 for the length of the rotation and never at N-1, so the
#    floor that exists to absorb the first job of the day is never absent while a deploy runs.
#    minReady is 180 s because "RUNNING" is not "working": a fresh instance still has to install
#    docker and pull a multi-gigabyte image before it consumes anything from the queue, and without
#    a readiness delay the group would count it as available and delete the instance that actually
#    was.
#
#    OPPORTUNISTIC WHEN THE RUNNING WORKERS CAN MOVE THEMSELVES, PROACTIVE WHEN THEY CANNOT.
#
#    A proactive roll replaces VMs whatever they are running. Shared dev, 2026-09-30 08:57:57: a
#    fleet deploy (run 36690862673) replaced the VM running the rehearsal job bc5ddb08 mid-mesh; the
#    job was handed back (deploy/gcp/worker/shutdown.sh) and started again from the beginning on
#    another VM - the second of its three moves that morning. Survivable, not acceptable.
#
#    An opportunistic roll only sets the template NEW VMs start on. On its own that never reaches a
#    warm pool that does not scale, so the rotation would silently not happen - which is why this
#    was proactive. What changes that is runtime/idle_retire.py: a worker on an outdated template
#    recreates its own VM on the current one as soon as it is idle, one worker at a time. A busy
#    worker finishes its job on the code it started with, then moves.
#
#    That holds only for workers that HAVE that code, so the choice is made off the template the
#    group runs NOW: its `self-retire` label (step 4) says its VMs move themselves. A group still on a
#    template without it - the first deploy after this change, or WORKER_SELF_RETIRE=false - is
#    rolled proactively, one last time. WORKER_ROLLING_TYPE forces either.
#
#    AN OPPORTUNISTIC ROLL IS A REQUEST, NOT A RESULT. It moves a VM only if that VM's worker moves
#    itself, and nothing here used to check that one did. Shared dev, 2026-10-17 to 10-19: four fleet
#    deploys went green while dev-workers-tjj1 kept running image 09518cf25b23 from 10-12. Its workers'
#    broker connections had hung on 10-16, so the idle worker could not stop its own consumer ("did
#    not stop taking work within 10s - staying", every two minutes) and never recycled itself; the
#    VM was only replaced when it was recreated by hand. Step 7 therefore waits for every running VM
#    to reach the new template, replaces the ones that have not after WORKER_ROLL_FORCE_AFTER_SECONDS,
#    and fails the stage if no VM has moved any closer for the stall window.
if gc compute instance-groups managed describe "${WORKER_MIG}" --zone "${WORKER_MIG_ZONE}" >/dev/null 2>&1; then
  CURRENT_TEMPLATE_URL="$(gc compute instance-groups managed describe "${WORKER_MIG}" \
    --zone "${WORKER_MIG_ZONE}" --format='value(versions[0].instanceTemplate)' 2>/dev/null || true)"
  [ -n "${CURRENT_TEMPLATE_URL}" ] || CURRENT_TEMPLATE_URL="$(gc compute instance-groups managed describe \
    "${WORKER_MIG}" --zone "${WORKER_MIG_ZONE}" --format='value(instanceTemplate)' 2>/dev/null || true)"
  CURRENT_TEMPLATE="${CURRENT_TEMPLATE_URL##*/}"
  if [ "${CURRENT_TEMPLATE}" = "${TEMPLATE}" ]; then
    MIG_DISPOSITION=reused
    log "fleet           ${WORKER_MIG}  (reused - already on ${TEMPLATE})"
  else
    MIG_DISPOSITION=rolled
    if [ -n "${WORKER_ROLLING_TYPE}" ]; then
      ROLL_REASON="forced by WORKER_ROLLING_TYPE"
    else
      CURRENT_SELF_RETIRES=""
      if [ -n "${CURRENT_TEMPLATE}" ]; then
        CURRENT_SELF_RETIRES="$(gc compute instance-templates describe "${CURRENT_TEMPLATE}" \
          --format='value(properties.labels.self-retire)' 2>/dev/null || true)"
      fi
      if [ "${WORKER_SELF_RETIRE}" = true ] && [ -n "${CURRENT_SELF_RETIRES}" ]; then
        WORKER_ROLLING_TYPE=opportunistic
        ROLL_REASON="the running workers move themselves once idle - none is replaced mid-job"
      else
        WORKER_ROLLING_TYPE=proactive
        ROLL_REASON="the running workers cannot move themselves - a job on a replaced VM is handed back and starts again"
      fi
    fi
    info "Rolling ${WORKER_MIG} from ${CURRENT_TEMPLATE:-<unknown>} onto ${TEMPLATE} (${WORKER_ROLLING_TYPE})"
    log "roll: ${ROLL_REASON}"
    # MIN-READY IS SET THROUGH THE API, NOT THE CLI. `--min-ready` was a flag on
    # `rolling-action start-update` and gcloud has removed it - it is absent from the GA track, from
    # beta, and from `instance-groups managed update`'s `--update-policy-*` family, which exposes
    # surge, unavailable, minimal-action and replacement-method and nothing for this. Passing it now
    # aborts the command with `unrecognized arguments: --min-ready`, exit 2, which is what stopped
    # the v0.1.5 release at stage 18/19. Only a RELEASE reaches this stage - a merge to main deploys
    # `images,migrate,console,admin` and never rolls the fleet - so the flag went stale unnoticed.
    #
    # updatePolicy.minReadySec is still a Compute API field, so the guard is kept rather than
    # dropped: it is PATCHed onto the group first, then the roll reads it. Without it the next
    # instance can be replaced the moment its successor reports RUNNING, which for a worker is
    # before it has pulled a single job - the roll would march through the fleet at boot speed and
    # leave nothing draining the queue.
    gc compute instance-groups managed update "${WORKER_MIG}" \
      --zone "${WORKER_MIG_ZONE}" \
      --update-policy-max-surge "${WORKER_ROLLING_MAX_SURGE}" \
      --update-policy-max-unavailable "${WORKER_ROLLING_MAX_UNAVAILABLE}" \
      --update-policy-replacement-method "${REPLACEMENT_METHOD}" \
      --update-policy-type "${WORKER_ROLLING_TYPE}" >/dev/null \
      || die "could not set the fleet's update policy on ${WORKER_MIG}"
    _mig_patch_min_ready "${WORKER_MIG}" "${WORKER_MIG_ZONE}" "${WORKER_ROLLING_MIN_READY_SECONDS}" \
      || die "could not set updatePolicy.minReadySec=${WORKER_ROLLING_MIN_READY_SECONDS} on ${WORKER_MIG}.
   The roll was NOT started: without it an instance is considered available the moment it reports
   RUNNING, which for a worker is before it has pulled a job."
    gc compute instance-groups managed rolling-action start-update "${WORKER_MIG}" \
      --zone "${WORKER_MIG_ZONE}" \
      --version "template=${TEMPLATE}" \
      --type "${WORKER_ROLLING_TYPE}" \
      --replacement-method "${REPLACEMENT_METHOD}" \
      --max-surge "${WORKER_ROLLING_MAX_SURGE}" \
      --max-unavailable "${WORKER_ROLLING_MAX_UNAVAILABLE}"
    log "fleet           ${WORKER_MIG}  (rolled - surge ${WORKER_ROLLING_MAX_SURGE}, unavailable ${WORKER_ROLLING_MAX_UNAVAILABLE},"
    log "                min-ready ${WORKER_ROLLING_MIN_READY_SECONDS}s, ${WORKER_ROLLING_TYPE}/${REPLACEMENT_METHOD})"
    log "                the roll runs asynchronously; watch it with:"
    log "                gcloud compute instance-groups managed describe ${WORKER_MIG} --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID}"
  fi
else
  MIG_DISPOSITION=created
  info "Creating managed instance group ${WORKER_MIG} at its floor of ${WORKER_MIG_MIN_REPLICAS}"
  # The initial size is the FLOOR, not the ceiling: the autoscaler below owns the size from here on,
  # and starting at the floor means a dev group starts at zero and costs nothing until work arrives.
  gc compute instance-groups managed create "${WORKER_MIG}" \
    --zone "${WORKER_MIG_ZONE}" \
    --template "${TEMPLATE}" \
    --size "${WORKER_MIG_MIN_REPLICAS}" \
    --base-instance-name "${WORKER_BASE_INSTANCE_NAME}"
  log "fleet           ${WORKER_MIG}  (created - size ${WORKER_MIG_MIN_REPLICAS}, template ${TEMPLATE})"
fi

# 6) THE AUTOSCALING POLICY. The same shape create-queue-depth-publisher.sh applies, computed from
#    the same variables, so the two writers of this policy converge instead of fighting: the fleet
#    is provisioned before the publisher, and each run leaves the policy identical.
#
#    The filter must select exactly ONE time series - that is the contract
#    single-instance-assignment is defined against - so it names every label that identifies the
#    series the publisher writes. Desired size is then total queue depth divided by the work one
#    instance carries, bounded by the floor and the ceiling.
#
#    A BRAND-NEW FLEET POINTS AT A METRIC WITH NO DATA, because the publisher runs after this. The
#    autoscaler reports CUSTOM_METRIC_INVALID until the first point lands and then clears itself -
#    the live project already went through exactly that once. It holds at the floor meanwhile,
#    which is the correct behaviour for a group nobody has queued work for yet.
FILTER="resource.type = \"generic_task\""
FILTER="${FILTER} AND resource.labels.location = \"${WORKER_MIG_ZONE}\""
FILTER="${FILTER} AND resource.labels.namespace = \"${DEPLOYMENT_ID}\""
FILTER="${FILTER} AND resource.labels.job = \"queue-depth\""
FILTER="${FILTER} AND resource.labels.task_id = \"${QUEUE_NAME}\""

# DOES THE GROUP ALREADY HAVE AN AUTOSCALER? Read from the group's own `status.autoscaler`, which
# is the authoritative link, rather than by guessing the autoscaler's name: `set-autoscaling` names
# it after the group today, but nothing in the API promises that, and a wrong guess here would read
# as "no autoscaler" and re-apply the policy - the exact failure this check exists to prevent.
AUTOSCALER_URL="$(gc compute instance-groups managed describe "${WORKER_MIG}" \
  --zone "${WORKER_MIG_ZONE}" --format='value(status.autoscaler)' 2>/dev/null || true)"

# THE MODE IS NOT A SIZING KNOB, and it is the one part of the policy this stage owns. Whether the
# autoscaler may remove VMs depends on whether the workers remove themselves, which is a property
# of the template this stage just rolled onto - so it is set HERE, on every run, and nothing else in
# the policy is touched. `only-scale-out` still grows the group on demand and still holds the floor;
# it never picks a VM to delete. The admin console writes the policy back whole, mode included, so a
# console edit keeps it; create-queue-depth-publisher.sh carries it through its own rewrite.
if [ "${WORKER_SELF_RETIRE}" = true ]; then
  AS_MODE=only-scale-out
  AS_MODE_API=ONLY_SCALE_OUT
else
  AS_MODE=on
  AS_MODE_API=ON
fi

if [ -n "${AUTOSCALER_URL}" ]; then
  LIVE_MODE="$(gc compute instance-groups managed describe "${WORKER_MIG}" \
    --zone "${WORKER_MIG_ZONE}" --format='value(autoscaler.autoscalingPolicy.mode)' 2>/dev/null || true)"
  if [ "${LIVE_MODE}" = OFF ]; then
    # switched off by hand - an operator decision, and not this stage's to undo
    log "autoscaler mode OFF (left as set) - the group's size is fixed until someone turns it back on"
  elif [ "${LIVE_MODE}" = "${AS_MODE_API}" ]; then
    log "autoscaler mode ${AS_MODE_API} (unchanged)"
  elif gc compute instance-groups managed update-autoscaling "${WORKER_MIG}" \
         --zone "${WORKER_MIG_ZONE}" --mode "${AS_MODE}" >/dev/null; then
    log "autoscaler mode ${LIVE_MODE:-<unread>} -> ${AS_MODE_API}"
  else
    warn "could not set the autoscaler for ${WORKER_MIG} to --mode ${AS_MODE}. It keeps its current
       mode (${LIVE_MODE:-unknown}); if that is ON, it can still delete a VM that is running a job.
       Set it by hand:
         gcloud compute instance-groups managed update-autoscaling ${WORKER_MIG} --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID} --mode ${AS_MODE}"
  fi
fi

if [ -n "${AUTOSCALER_URL}" ]; then
  AUTOSCALING_DISPOSITION="left to the console"
  info "Leaving the autoscaling policy for ${WORKER_MIG} alone"
  log "autoscaler ${AUTOSCALER_URL##*/} exists - the floor, ceiling, cooldown and jobs-per-instance"
  log "belong to the ADMIN CONSOLE and are not reconciled here. Two writers of one policy is a race"
  log "whose loser is silent: a floor raised in the console and reset by this deploy would surface"
  log "weeks later as a cold start under load."
  log "The WORKER_MIG_* values in this deployment's env are creation defaults and no longer"
  log "describe the running fleet - read it on the console's Fleet page."
else
  AUTOSCALING_DISPOSITION="created"
  info "Creating the autoscaling policy for ${WORKER_MIG}"
  gc compute instance-groups managed set-autoscaling "${WORKER_MIG}" \
    --zone "${WORKER_MIG_ZONE}" \
    --min-num-replicas "${WORKER_MIG_MIN_REPLICAS}" \
    --max-num-replicas "${WORKER_MIG_MAX_REPLICAS}" \
    --cool-down-period "${WORKER_MIG_COOLDOWN_SECONDS}" \
    --update-stackdriver-metric "${METRIC}" \
    --stackdriver-metric-filter "${FILTER}" \
    --stackdriver-metric-single-instance-assignment "${WORKER_JOBS_PER_INSTANCE}" \
    --scale-in-control "max-scaled-in-replicas=${WORKER_SCALE_IN_MAX_REPLICAS},time-window=${WORKER_SCALE_IN_WINDOW_SECONDS}" \
    --mode "${AS_MODE}"
fi

# 7) THE ROLL IS VERIFIED, NOT ASSUMED - on every run, not only the run that made a new template: a
#    group already pointed at the right template can still be running VMs from an older one (the
#    re-run of a deploy whose roll never finished reads "reused" in step 5 and is exactly that case).
#
#    DONE means every VM in the group is on ${TEMPLATE}, RUNNING with nothing pending, and its watchdog
#    (deploy/gcp/worker/watchdog.sh) reports - in guest attributes it refreshed within the last
#    WORKER_ROLL_HEARTBEAT_MAX_AGE_SECONDS - that BOTH containers were started from exactly
#    ${APP_IMAGE} and docker's healthcheck calls both healthy. Being made from the new template is
#    not proof of the new code: a VM whose startup failed is on the new template too.
#
#    THE ESCALATION. Idle workers move themselves within minutes (runtime/idle_retire.py). A VM still
#    on an older template after WORKER_ROLL_FORCE_AFTER_SECONDS is either running a long job or not
#    working at all, and from here the two look the same - so the group is switched to a PROACTIVE
#    roll with the same surge and unavailability as step 5: the replacement is created and must be
#    ready before the old VM goes, so a worker keeps serving the queue throughout. A job on a replaced
#    VM is handed back by shutdown.sh and starts again on another worker, which is the price of a
#    deploy that is guaranteed to land rather than one that may never.
#
#    A GROUP AT ZERO is done at once: the next VM the autoscaler starts boots from ${TEMPLATE}.
_roll_verdict_py='
import json, os, sys, time
instances_file, attrs_dir, template, image, max_age, progress_file, silent_file = sys.argv[1:8]
with open(instances_file) as fh:
    text = fh.read().strip()
instances = json.loads(text) if text else []
now = time.time()
rows, outdated, pending, where, silent = [], 0, 0, [], []
for inst in instances:
    name = inst.get("name") or str(inst.get("instance", "")).rsplit("/", 1)[-1]
    tpl = str((inst.get("version") or {}).get("instanceTemplate") or inst.get("instanceTemplate") or "").rsplit("/", 1)[-1]
    status, action = inst.get("instanceStatus", "?"), inst.get("currentAction", "?")
    if tpl != template:
        outdated += 1
        where.append((name, "outdated", tpl))
        rows.append((name, "on %s, not %s (%s, %s)" % (tpl or "<unknown>", template, status, action)))
        continue
    if status != "RUNNING" or action != "NONE":
        pending += 1
        where.append((name, "pending", status + "/" + action))
        rows.append((name, f"on the new template, still {status}/{action}"))
        continue
    try:
        attrs = {a.get("key"): a.get("value", "") for a in json.load(open(f"{attrs_dir}/{name}.json")) or []}
    except Exception:
        attrs = {}
    problems = []
    beat = attrs.get("heartbeat", "")
    if not beat.isdigit():
        problems.append("its watchdog has published nothing yet (or its guest attributes cannot be read)")
        if not os.path.exists(f"{attrs_dir}/{name}.unreadable"):
            silent.append("%s %s" % (name, inst.get("id") or "-"))
    elif now - int(beat) > float(max_age):
        problems.append(f"its watchdog last reported {now - int(beat):.0f}s ago")
    for label in ("worker", "geometry"):
        got = attrs.get(label + "-image", "")
        if got != image:
            problems.append("%s container runs %s" % (label, got or "<nothing>"))
        health = attrs.get(label + "-health", "")
        if health != "healthy":
            problems.append("%s container is %s" % (label, health or "<unreported>"))
    if problems:
        pending += 1
        rows.append((name, "; ".join(problems)))
        where.append((name, "unverified", ",".join(sorted(attrs.get(k + "-health", "") for k in ("worker", "geometry")))))
    else:
        rows.append((name, "on the new digest, both containers healthy"))
        where.append((name, "done", ""))
# WHERE EACH VM STANDS, without clocks in it (no heartbeat ages): it changes only when a VM moves -
# a new one appears, one goes, one reaches the template, starts running, turns healthy. Step 7 fails
# on THIS standing still, never on a total time.
with open(progress_file, "w") as fh:
    json.dump(sorted(where), fh)
with open(silent_file, "w") as fh:
    fh.write("".join(line + "\n" for line in silent))
for name, what in rows:
    print(f"    {name}: {what}")
sys.exit(0 if not outdated and not pending else (10 if outdated else 11))
'
#    A VM ON THE NEW TEMPLATE THAT NEVER REPORTS is not moved by that escalation, which only
#    replaces VMs on an older template, and its startup script does not run again by itself. So the
#    serial console of every such VM is read on each look. A startup script that failed gets the VM
#    recreated once: the cause may be fixed since that boot (an owner's IAM grant, before the
#    deploy was rerun). If it fails again on the recreated VM, the stage stops at once with the
#    console's error lines and does not wait out the stall window. A VM that stays silent for
#    WORKER_ROLL_FORCE_AFTER_SECONDS is recreated once as well, but only when its console is
#    readable and shows its boot neither failed nor finished: a console showing the watchdog up
#    means only its guest attributes are unreadable, and recreating it would kill running jobs.
_boot_failure_py='
import re, sys
text = open(sys.argv[1], errors="replace").read()
boots = [m.start() for m in re.finditer(r"Linux version ", text)]
text = text[boots[-1]:] if boots else text
if not re.search(r"Script \"startup-script\" failed", text):
    # a boot that got as far as the watchdog is up; only its guest attributes are unreadable
    sys.exit(5 if re.search(r"hexera-watchdog: watching|Finished running startup scripts", text) else 0)
lines = []
for line in text.splitlines():
    _, sep, said = line.partition("startup-script: ")
    if sep and re.search(r"error|denied|fatal|forbidden|403", said, re.I) and said not in lines:
        lines.append(said.strip())
print("\n".join("       | " + line[:400] for line in lines[-4:]) or "       | (no error line before the failure)")
sys.exit(3 if re.search(r"denied|forbidden|403|does not have|permission", "\n".join(lines), re.I) else 4)
'
_recreate_vm() {  # <vm> <instance id> <why>
  warn "${1} is on ${TEMPLATE} but ${3}. Recreating it once, so its startup script runs again:
       gcloud compute instance-groups managed recreate-instances ${WORKER_MIG} --instances ${1} --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID}"
  gc compute instance-groups managed recreate-instances "${WORKER_MIG}" --zone "${WORKER_MIG_ZONE}" \
      --instances "${1}" >/dev/null \
    || die "could not recreate ${1}, which never started its workers. Recreate it with the command above."
  printf '%s' "${2}" > "${_roll_dir}/recreated.${1}"
  _roll_moved="$(date +%s)"
  _roll_recreated="${_roll_recreated}, ${1} recreated"
}
_roll_dir="$(mktemp -d)"
trap 'rm -rf "${_roll_dir}"' EXIT
_roll_started="$(date +%s)"
_roll_moved="${_roll_started}"
_roll_where=""
_roll_forced=false
_roll_recreated=""
info "Waiting for every ${WORKER_MIG} VM to run ${APP_IMAGE##*@} and report healthy"
log "replace what has not moved after ${WORKER_ROLL_FORCE_AFTER_SECONDS}s; fail only when no VM has moved for ${WORKER_ROLL_TIMEOUT_SECONDS}s"
while :; do
  _now="$(date +%s)"
  _elapsed=$(( _now - _roll_started ))
  if ! gc compute instance-groups managed list-instances "${WORKER_MIG}" --zone "${WORKER_MIG_ZONE}" \
       --format=json > "${_roll_dir}/instances.json" 2>"${_roll_dir}/list.err"; then
    warn "could not list the instances of ${WORKER_MIG}: $(tail -c 300 "${_roll_dir}/list.err")"
    : > "${_roll_dir}/unlisted"
  else
    rm -f "${_roll_dir}/unlisted"
    for _vm in $(python3 -c '
import json, sys
text = open(sys.argv[1]).read().strip()
for i in (json.loads(text) if text else []):
    print(i.get("name") or str(i.get("instance", "")).rsplit("/", 1)[-1])
' "${_roll_dir}/instances.json"); do
      rm -f "${_roll_dir}/${_vm}.unreadable"
      if ! gc compute instances get-guest-attributes "${_vm}" --zone "${WORKER_MIG_ZONE}" \
           --query-path "hexera/" --format=json > "${_roll_dir}/${_vm}.json" 2> "${_roll_dir}/${_vm}.err"; then
        echo '[]' > "${_roll_dir}/${_vm}.json"
        # nothing published yet is a 404; anything else is a read that failed, not a silent VM
        grep -qiE "404|not ?found" "${_roll_dir}/${_vm}.err" || : > "${_roll_dir}/${_vm}.unreadable"
      fi
    done
  fi
  _verdict_rc=0
  if [ -e "${_roll_dir}/unlisted" ]; then
    _verdict_rc=12
    _verdict_text="    (the group's instances could not be listed)"
  else
    _verdict_text="$(python3 -c "${_roll_verdict_py}" "${_roll_dir}/instances.json" "${_roll_dir}" \
      "${TEMPLATE}" "${APP_IMAGE}" "${WORKER_ROLL_HEARTBEAT_MAX_AGE_SECONDS}" \
      "${_roll_dir}/where.json" "${_roll_dir}/silent")" || _verdict_rc=$?
    # PROGRESS: any VM standing somewhere new since the last look restarts the stall window
    _where_now="$(cat "${_roll_dir}/where.json" 2>/dev/null || true)"
    if [ -n "${_where_now}" ] && [ "${_where_now}" != "${_roll_where}" ]; then
      [ -n "${_roll_where}" ] && _roll_moved="${_now}"
      _roll_where="${_where_now}"
    fi
  fi
  if [ ! -e "${_roll_dir}/unlisted" ] && [ -s "${_roll_dir}/silent" ]; then
    while read -r -u 3 _vm _id; do
      [ -e "${_roll_dir}/silent-since.${_vm}.${_id}" ] || printf '%s' "${_now}" > "${_roll_dir}/silent-since.${_vm}.${_id}"
      _boot_rc=0
      _boot_lines=""
      if gc compute instances get-serial-port-output "${_vm}" --zone "${WORKER_MIG_ZONE}" \
           > "${_roll_dir}/serial.txt" 2>/dev/null; then
        _boot_lines="$(python3 -c "${_boot_failure_py}" "${_roll_dir}/serial.txt")" || _boot_rc=$?
      else
        _boot_rc=5  # no console to judge by: silence alone never recreates a VM
      fi
      if [ -e "${_roll_dir}/recreated.${_vm}" ]; then
        # the same instance id is the VM before the recreate took effect, not its replacement
        if [ "${_boot_rc}" -ne 0 ] && [ "${_boot_rc}" -ne 5 ] && { [ "${_id}" = "-" ] || [ "$(cat "${_roll_dir}/recreated.${_vm}")" != "${_id}" ]; }; then
          _hint=""
          [ "${_boot_rc}" -eq 3 ] && _hint="
   That is a permission ${WORKER_SA_EMAIL} lacks. What every worker's boot needs:
${WORKER_BOOT_GRANTS}"
          die "${_vm} cannot start its workers: its startup script failed again after this deploy
   recreated it, so another recreate will not help. From its serial console:
${_boot_lines}${_hint}
   The deploy is NOT done. Fix the cause and rerun the deploy (it recreates the VM itself). The whole log:
     gcloud compute instances get-serial-port-output ${_vm} --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID}"
        fi
      elif [ "${_boot_rc}" -eq 3 ] || [ "${_boot_rc}" -eq 4 ]; then
        _recreate_vm "${_vm}" "${_id}" "its startup script failed:
${_boot_lines}"
      elif [ "${_boot_rc}" -eq 0 ] && [ $(( _now - $(cat "${_roll_dir}/silent-since.${_vm}.${_id}") )) -ge "${WORKER_ROLL_FORCE_AFTER_SECONDS}" ]; then
        _recreate_vm "${_vm}" "${_id}" "has reported nothing for $(( _now - $(cat "${_roll_dir}/silent-since.${_vm}.${_id}") ))s"
      fi
    done 3< "${_roll_dir}/silent"
  fi
  _still=$(( _now - _roll_moved ))
  _vms="$(python3 -c 'import json,sys; t=open(sys.argv[1]).read().strip(); print(len(json.loads(t)) if t else 0)' \
    "${_roll_dir}/instances.json" 2>/dev/null || echo 0)"
  _backstop=$(( WORKER_ROLL_FORCE_AFTER_SECONDS + WORKER_ROLL_TIMEOUT_SECONDS + _vms * WORKER_ROLL_SECONDS_PER_VM ))
  if [ "${_verdict_rc}" -eq 0 ]; then
    if [ -z "${_verdict_text}" ]; then
      log "fleet roll      no VM is running - the next one boots from ${TEMPLATE}"
    else
      log "fleet roll      every VM is on ${TEMPLATE} and verified after ${_elapsed}s:"
      printf '%s\n' "${_verdict_text}"
    fi
    break
  fi
  if [ "${_still}" -ge "${WORKER_ROLL_TIMEOUT_SECONDS}" ] || [ "${_elapsed}" -ge "${_backstop}" ]; then
    _even=""
    [ "${_roll_forced}" = true ] && _even=", even after a proactive replacement"
    if [ "${_still}" -ge "${WORKER_ROLL_TIMEOUT_SECONDS}" ]; then
      _why="no VM moved any closer for ${_still}s (after ${_elapsed}s in all)"
    else
      _why="it kept changing for ${_elapsed}s without landing (the backstop for ${_vms} VMs)"
    fi
    die "the fleet ${WORKER_MIG} did not reach ${TEMPLATE} (image ${APP_IMAGE}): ${_why}${_even}.
   The deploy is NOT done - workers may still run the old code. Where each VM stands:
${_verdict_text}
   Look closer with:
     gcloud compute instance-groups managed list-instances ${WORKER_MIG} --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID}
     gcloud compute instances get-guest-attributes <vm> --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID} --query-path hexera/
     gcloud compute instances get-serial-port-output <vm> --zone ${WORKER_MIG_ZONE} --project ${GCP_PROJECT_ID}"
  fi
  if [ "${_verdict_rc}" -eq 10 ] && [ "${_roll_forced}" = false ] \
     && [ "${_elapsed}" -ge "${WORKER_ROLL_FORCE_AFTER_SECONDS}" ]; then
    warn "after ${_elapsed}s some ${WORKER_MIG} VMs have not moved onto ${TEMPLATE} by themselves -
       they are busy with a long job or not working at all. Replacing them now (proactive,
       surge ${WORKER_ROLLING_MAX_SURGE}, unavailable ${WORKER_ROLLING_MAX_UNAVAILABLE}: each
       replacement is ready before the VM it replaces goes; a job on a replaced VM is handed back
       and starts again on another worker):
${_verdict_text}"
    gc compute instance-groups managed update "${WORKER_MIG}" \
      --zone "${WORKER_MIG_ZONE}" \
      --update-policy-type proactive >/dev/null \
      || die "could not switch ${WORKER_MIG} to a proactive update policy, so the VMs above stay on
   their old template"
    gc compute instance-groups managed rolling-action start-update "${WORKER_MIG}" \
      --zone "${WORKER_MIG_ZONE}" \
      --version "template=${TEMPLATE}" \
      --type proactive \
      --replacement-method "${REPLACEMENT_METHOD}" \
      --max-surge "${WORKER_ROLLING_MAX_SURGE}" \
      --max-unavailable "${WORKER_ROLLING_MAX_UNAVAILABLE}" >/dev/null \
      || die "could not start the proactive replacement of ${WORKER_MIG}'s outdated VMs"
    _roll_forced=true
    # the replacement is the roll moving: it gets a whole stall window to show it
    _roll_moved="$(date +%s)"
    MIG_DISPOSITION="${MIG_DISPOSITION}, then replaced proactively"
  fi
  log "fleet roll      waiting (${_elapsed}s, last VM moved ${_still}s ago):"
  printf '%s\n' "${_verdict_text}"
  sleep "${WORKER_ROLL_POLL_SECONDS}"
done

MIG_DISPOSITION="${MIG_DISPOSITION}${_roll_recreated}"
if [ "${WORKER_MIG_MIN_REPLICAS}" -eq 0 ]; then
  FLOOR_STATE="0 - scales to zero (Decision 4: dev pays for nothing while idle)"
else
  FLOOR_STATE="${WORKER_MIG_MIN_REPLICAS} - warm pool, held through every rotation"
fi

log "worker fleet    ${WORKER_MIG}  (${MIG_DISPOSITION})"
log "  template      ${TEMPLATE}  (${TEMPLATE_DISPOSITION})"
log "  identity      ${WORKER_SA_EMAIL}"
log "  image         ${APP_IMAGE}"
log "  floor         ${FLOOR_STATE}"
log "  ceiling       ${WORKER_MIG_MAX_REPLICAS} instances, one per ${WORKER_JOBS_PER_INSTANCE} job(s) queued or running, cooldown ${WORKER_MIG_COOLDOWN_SECONDS}s"
log "  scaling       ${AUTOSCALING_DISPOSITION} - the floor/ceiling above are CREATION DEFAULTS; the"
log "                live policy is the admin console's once the autoscaler exists"
if [ "${WORKER_SELF_RETIRE}" = true ]; then
  log "  scale-in      by the idle workers themselves - the autoscaler only scales out, so a VM running"
  log "                a job is never the one removed (runtime/idle_retire.py; needs ${SELF_RETIRE_ROLE_REF})"
else
  log "  scale-in      by the autoscaler, at most ${WORKER_SCALE_IN_MAX_REPLICAS} per ${WORKER_SCALE_IN_WINDOW_SECONDS}s - it may pick a busy VM"
fi
log "  credentials   ${#WORKER_SECRET_METADATA[@]} secret NAME(s) in metadata - the values are fetched per instance"
log "done"
