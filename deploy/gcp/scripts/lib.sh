#!/usr/bin/env bash
# Responsibility: Provide what every deploy script shares - config loading, assertions and idempotent probes.
# Owns: the rule that a deployment image reference is already a digest, refused here rather than re-resolved.
# Boundaries: sourced, never executed; loading it mutates nothing.

# Shared helpers for the deploy/gcp scripts. SOURCED, never run directly:
#   source "$(dirname "$0")/lib.sh"
# Provides env loading, required-var assertions, derived SA emails, idempotent
# resource helpers, and a confirmation gate. No side effects on source.

# logging
log()  { printf '  %s\n' "$*"; }
info() { printf '\033[1m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[33mWARN:\033[0m %s\n' "$*" >&2; }
die()  { printf '\033[31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# env loading
# Load deploy/gcp/generated.env (or $DEPLOY_ENV_FILE) and EXPORT every var so `envsubst`
# and child `gcloud` calls see them.
# NEVER let gcloud ask. On a project whose APIs are not enabled yet it offers to enable and
# retry, and these scripts route command output away from the terminal - so the question is
# invisible and the run waits on an answer nobody can see. Provisioning enables the APIs it needs
# explicitly, in its own step, which is the only place that decision belongs.
export CLOUDSDK_CORE_DISABLE_PROMPTS=1

DEPLOY_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "${DEPLOY_DIR}/../.." && pwd)"
export DEPLOY_DIR REPO_ROOT   # used by every sourcing script

load_env() {
  local file="${DEPLOY_ENV_FILE:-${DEPLOY_DIR}/generated.env}"
  [ -f "${file}" ] || die "generated config '${file}' not found - it is created by discovery; run: make bootstrap"
  # What the CALLER asked for, captured before the file can overwrite it. `set -a; . file` makes
  # every assignment in the file win over the environment, so exporting GCP_PROJECT_ID and running
  # a provisioner silently operated on whichever project the file was generated for. That is not a
  # cosmetic mix-up: standing up prod while generated.env still describes dev pointed every step at
  # dev, and the run reported success.
  local _requested="${GCP_PROJECT_ID:-}"
  # RESOURCE NAMES the caller pinned, captured for the same reason and restored below. `set -a`
  # makes the file win over the environment, so exporting CLOUDSQL_INSTANCE and running a
  # provisioner used the file's name instead - and a provisioner told to reconcile a name that
  # does not exist CREATES it. That is how a duplicate, dev-sized Cloud SQL instance and a
  # duplicate Redis appeared beside the prod-sized ones they were meant to adopt. Unlike the
  # project, a pinned resource name is not a contradiction: it is the caller saying which existing
  # resource to reconcile, so it is honoured rather than refused.
  local _pinned_sql="${CLOUDSQL_INSTANCE:-}" _pinned_redis="${REDIS_INSTANCE:-}"
  local _pinned_bucket="${GCP_ARTIFACTS_BUCKET:-}" _pinned_mig="${WORKER_MIG:-}"
  set -a
  # shellcheck disable=SC1090
  . "${file}"
  set +a
  # A DISAGREEMENT IS AN ERROR, not something to resolve by preferring one side. The file's other
  # values - bucket, job, service-account and registry names - were all discovered for its own
  # project, so honouring an overriding GCP_PROJECT_ID would build a deployment out of one
  # project's identity and another's resource names. Regenerating is the supported way to move.
  [ -z "${_pinned_sql}" ]    || export CLOUDSQL_INSTANCE="${_pinned_sql}"
  [ -z "${_pinned_redis}" ]  || export REDIS_INSTANCE="${_pinned_redis}"
  [ -z "${_pinned_bucket}" ] || export GCP_ARTIFACTS_BUCKET="${_pinned_bucket}"
  [ -z "${_pinned_mig}" ]    || export WORKER_MIG="${_pinned_mig}"
  if [ -n "${_requested}" ] && [ "${_requested}" != "${GCP_PROJECT_ID}" ]; then
    die "GCP_PROJECT_ID=${_requested} was requested, but $(basename "${file}") describes ${GCP_PROJECT_ID}.
  Every other name in that file - bucket, job, service account, registry - belongs to
  ${GCP_PROJECT_ID}, so this run would mix one project's identity with another's resources.
  Point at the other project with its own file:
    DEPLOY_ENV_FILE=<path> ...
  or rediscover for ${_requested}:
    GCP_PROJECT_ID=${_requested} bash scripts/bootstrap-env.sh --force"
  fi
  # derived values used across scripts
  MESH_SA_EMAIL="${MESH_SERVICE_ACCOUNT}@${GCP_PROJECT_ID}.iam.gserviceaccount.com"
  export MESH_SA_EMAIL
}

# require_vars VAR1 VAR2 ... - die if any is empty/unset.
require_vars() {
  local missing=() name
  for name in "$@"; do
    [ -n "${!name:-}" ] || missing+=("${name}")
  done
  [ ${#missing[@]} -eq 0 ] || die "required config missing: ${missing[*]}"
}

# THE AI MODEL ROLES a personal environment may move (the workflow's <ROLE>_PROVIDER_<SLUG>,
# <ROLE>_MODEL_<SLUG> and <ROLE>_EFFORT_<SLUG> repository variables; settings/inventory.py ROUTE_MATRIX
# plus the chat writer). Both the worker fleet and the API service are given every stated one.
AI_MODEL_ROLES=(INTAKE CHAT BUILDER VISUAL_REVIEWER SEARCH_SUMMARIZER PLANNER SHELL_FIXER)

# resolve_ai_models - fill the role settings from AI_MODEL_ALL ("provider/model", e.g.
# anthropic/claude-opus-5-5) for every role that states neither its provider nor its model, so a
# per-role variable always wins. Then carry the two capture-provenance names (DEEPSEEK_MODEL is
# intake's model, REVIEWER_MODEL the visual reviewer's) so a moved role is not recorded under the
# shipped model. Nothing stated: nothing changes and the shipped routes stand.
resolve_ai_models() {
  local all="${AI_MODEL_ALL:-}" role pv mv
  if [ -n "${all}" ]; then
    local provider="${all%%/*}" model="${all#*/}"
    case "${all}" in
      */*) ;;
      *) die "AI_MODEL_ALL='${all}' is not provider/model (e.g. anthropic/claude-opus-5-5)" ;;
    esac
    [ -n "${provider}" ] && [ -n "${model}" ] \
      || die "AI_MODEL_ALL='${all}' is not provider/model (e.g. anthropic/claude-opus-5-5)"
    for role in "${AI_MODEL_ROLES[@]}"; do
      pv="${role}_PROVIDER"
      mv="${role}_MODEL"
      if [ -z "${!pv:-}" ] && [ -z "${!mv:-}" ]; then
        printf -v "${pv}" '%s' "${provider}"
        printf -v "${mv}" '%s' "${model}"
        export "${pv}" "${mv}"
      fi
    done
  fi
  if [ -n "${INTAKE_MODEL:-}" ]; then DEEPSEEK_MODEL="${INTAKE_MODEL}"; export DEEPSEEK_MODEL; fi
  if [ -n "${VISUAL_REVIEWER_MODEL:-}" ]; then REVIEWER_MODEL="${VISUAL_REVIEWER_MODEL}"; export REVIEWER_MODEL; fi
  return 0
}

# gcloud with project pinned (never relies on ambient config).
gc() { gcloud --project "${GCP_PROJECT_ID}" "$@"; }

# confirmation gate
# confirm "message" - prompt y/N; ASSUME_YES=1 skips (for CI). Dies on anything else.
confirm() {
  if [ "${ASSUME_YES:-0}" = "1" ]; then
    log "ASSUME_YES=1 - proceeding without prompt"
    return 0
  fi
  local reply
  printf '\n%s\n  type "yes" to proceed: ' "$1"
  read -r reply
  [ "${reply}" = "yes" ] || die "aborted by operator"
}

# idempotent existence checks (read-only)
sa_exists()      { gc iam service-accounts describe "$1" >/dev/null 2>&1; }
bucket_exists()  { gcloud storage buckets describe "gs://$1" >/dev/null 2>&1; }
secret_exists()  { gc secrets describe "$1" >/dev/null 2>&1; }

# grant_secret_accessor SECRET SA_EMAIL - bind secretAccessor, riding out the propagation window.
#
# A SERVICE ACCOUNT IS NOT IMMEDIATELY VISIBLE TO IAM after it is created. A binding attempted
# seconds later fails with "Service account ... does not exist" - a propagation delay reported as a
# missing resource, which reads like a bug in the caller and is not.
#
# create-workload-identity.sh has retried its own roster for this reason since hexera-prod was
# stood up. Every stage that CREATES a runtime identity and then binds a secret to it has the same
# race, and it stopped being rare when environments began being created BY the deploy rather than
# by an owner beforehand: the account is now always seconds old.
#
# Measured, on the first personal deploy that hit it: the console identity was created at :56, its
# first binding failed at :58, and the two that followed at :59 and :01 both succeeded. Only the
# first binding after creation is really at risk, so a short ramp is enough - but the cost of being
# wrong is a rollout that fails IAM checks several minutes later, naming the secret and not the
# race, so this retries rather than hopes.
grant_secret_accessor() {
  local secret="$1" sa="$2" attempt
  for attempt in 1 2 3 4 5 6; do
    if gc secrets add-iam-policy-binding "${secret}" \
         --member "serviceAccount:${sa}" \
         --role roles/secretmanager.secretAccessor --condition=None >/dev/null 2>&1; then
      return 0
    fi
    sleep $(( attempt * 3 ))
  done
  return 1
}

# secret_confirmed_absent NAME - true only when Secret Manager AFFIRMATIVELY says the container
# does not exist (its error names NOT_FOUND). `secret_exists` failing is not proof of absence: the
# same non-zero exit also covers this identity lacking secretmanager.viewer, a transient API
# error, or Secret Manager being disabled - none of which mean the container is missing. Callers
# that need to distinguish "I can act on this" from "I merely could not confirm it" use this
# instead of inverting secret_exists.
secret_confirmed_absent() {
  local out
  out="$(gc secrets describe "$1" 2>&1)" && return 1   # describe succeeded - it exists
  case "${out}" in
    *NOT_FOUND*) return 0 ;;   # Secret Manager affirmatively says it is not there
    *)           return 2 ;;   # inconclusive - do not treat this as absence
  esac
}
run_job_exists() { gc run jobs describe "$1" --region "${GCP_REGION}" >/dev/null 2>&1; }
run_svc_exists() { gc run services describe "$1" --region "${GCP_REGION}" >/dev/null 2>&1; }
# Delete a service's revisions that serve no traffic and carry no tag, keeping the newest
# REVISION_KEEP (default 3) as rollback targets. Every deploy adds a revision and nothing removed
# them, so shared dev had passed 200 per service against Cloud Run's per-service cap of 1000.
# Best-effort: when the live traffic cannot be read nothing is deleted, and a failed delete warns
# rather than failing the rollout that just succeeded.
prune_idle_revisions() {
  local svc="$1" keep="${REVISION_KEEP:-3}" live rev n=0
  local -a idle=()
  case "${keep}" in
    '' | *[!0-9]*)
      warn "REVISION_KEEP=${keep} is not a whole number, so no revision was pruned"
      return 0
      ;;
  esac
  live="$(gc run services describe "${svc}" --region "${GCP_REGION}" \
    --format='value(status.traffic[].revisionName)' 2>/dev/null || true)"
  if [ -z "${live}" ]; then
    warn "could not read ${svc}'s traffic, so no revision was pruned"
    return 0
  fi
  live=";${live};"
  while read -r rev; do
    [ -n "${rev}" ] || continue
    n=$((n + 1))
    [ "${n}" -le "${keep}" ] && continue
    case "${live}" in *";${rev};"*) continue ;; esac
    idle+=("${rev}")
  done < <(gc run revisions list --service "${svc}" --region "${GCP_REGION}" \
    --sort-by='~metadata.creationTimestamp' --format='value(metadata.name)' 2>/dev/null || true)
  if [ ${#idle[@]} -gt 0 ]; then
    # Parallel because the first prune of a long-lived service is a backlog of hundreds.
    printf '%s\n' "${idle[@]}" | xargs -P 8 -I{} gcloud --project "${GCP_PROJECT_ID}" \
      run revisions delete {} --region "${GCP_REGION}" --async --quiet >/dev/null 2>&1 \
      || warn "some of ${svc}'s ${#idle[@]} idle revisions could not be deleted; the next deploy retries them"
  fi
  log "revisions     pruned ${#idle[@]} idle; kept the newest ${keep} and any with traffic or a tag"
}
ar_repo_exists() {
  gc artifacts repositories describe "${ARTIFACT_REGISTRY_REPOSITORY}" \
    --location "${GCP_REGION}" >/dev/null 2>&1
}

# Resolve an image reference to an immutable digest (REGION-docker.pkg.dev/.../img@sha256:..).
# Echoes the digest form; returns non-zero if it cannot be resolved.
# A deployment image reference must ALREADY be an immutable digest, resolved once at PROMOTION
# time from the release record - never re-resolved here from a mutable tag. Re-resolving is what
# let the bytes that deployed drift from the bytes that were validated: between validation and
# rollout, the tag can be moved.
require_digest_reference() {
  local var="$1" value="${2:-}"
  case "${value}" in
    *@sha256:*) return 0 ;;
    "") die "${var} is unset - run scripts/promote-release.sh to write the validated digest" ;;
    *) die "${var}=${value} is a TAG, not a digest.
       Deployment identity must be immutable. Run:
         make release-validate && make release-publish
       then deploy, which promotes the recorded <registry>/<component>@sha256:... reference." ;;
  esac
}

resolve_digest() {
  local image="$1"
  case "${image}" in
    *@sha256:*) printf '%s\n' "${image}"; return 0 ;;  # already pinned
  esac
  gcloud artifacts docker images describe "${image}" \
    --format='value(image_summary.fully_qualified_digest)' 2>/dev/null
}

# The product version, read from the ONE authority: src/meshpipeline/__init__.py. Parsed textually
# so it works without the package installed and without a Python import (this runs on a deploy host,
# before anything is built). pyproject.toml deliberately carries NO static version - it derives one
# from this same attribute - so it cannot be the source here.
product_version() {
  sed -n 's/^__version__[[:space:]]*=[[:space:]]*"\(.*\)"/\1/p' \
    "${REPO_ROOT}/src/meshpipeline/__init__.py" | head -1
}

# The immutable IMAGE TAG for this source. A git checkout tags by commit SHA; a HISTORY-FREE
# RELEASE ARCHIVE (the supported fresh-organisation install - no .git at all) tags by RELEASE_TAG
# if supplied, else by the product version. Deployment must never REQUIRE .git.
source_tag() {
  local sha ver top
  # The tag must describe THIS tree. `git rev-parse` walks up to an enclosing repository, so a
  # product extracted into a subdirectory of some unrelated checkout would otherwise be tagged
  # with that checkout's commit - a wrong, confidently-reported image tag. Only accept git when
  # the repository it found is rooted here.
  top=""
  if command -v git >/dev/null 2>&1; then
    top="$(git -C "${REPO_ROOT}" rev-parse --show-toplevel 2>/dev/null || true)"
  fi
  if [ -n "${top}" ] && [ "$(cd "${top}" && pwd -P)" = "$(cd "${REPO_ROOT}" && pwd -P)" ] \
     && git -C "${REPO_ROOT}" rev-parse --short=12 HEAD >/dev/null 2>&1; then
    sha="$(git -C "${REPO_ROOT}" rev-parse --short=12 HEAD)"
    if git -C "${REPO_ROOT}" diff --quiet HEAD 2>/dev/null; then printf '%s\n' "${sha}"
    else printf '%s-dirty\n' "${sha}"; fi
    return 0
  fi
  if [ -n "${RELEASE_TAG:-}" ]; then printf '%s\n' "${RELEASE_TAG}"; return 0; fi
  ver="$(product_version)"
  printf 'release-%s\n' "${ver}"
}

# Render a manifest template through envsubst and echo the path it was written to.
#
# RENDER_DIR chooses where rendered manifests land; it defaults to the deployment's own
# .rendered/ directory, which is what every production path uses. It exists so a caller that
# must not write into the checkout (a sandbox, a read-only tree, a test) can point it elsewhere
# without the renderer knowing who the caller is.
render_manifest() {
  local src="$1" out dir
  dir="${RENDER_DIR:-${DEPLOY_DIR}/.rendered}"
  mkdir -p "${dir}"
  out="${dir}/$(basename "${src}")"
  envsubst < "${src}" > "${out}"
  printf '%s\n' "${out}"
}
