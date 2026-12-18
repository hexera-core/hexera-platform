#!/usr/bin/env bash
# Responsibility: D5 (clean-out, 18 Dec 2026) - the API and the workers run the same behaviour flags. Flags reach the
# API on every app deploy, but the workers only when `fleet` is ticked (an instance template is immutable). So an app
# deploy without `fleet` that states a value the workers do not carry would split one environment in two. This stops it.
# Boundaries: reads the worker group's current instance template with two gcloud describe calls; changes nothing.
#
# usage: check-worker-flags-agree.sh
#   Reads DEPLOY_COMPONENTS, WORKER_MIG, WORKER_MIG_ZONE, GCP_PROJECT_ID and every flag in behaviour_flags.txt.
#   Passes when the fleet rolls with this deploy, when the API is not deployed, or when there is no worker group.
#   Otherwise every flag must equal the value in the current template's metadata, or the deploy FAILS naming each one.
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
list="${here}/../behaviour_flags.txt"

# deploy.sh treats an empty selection as `all`, so this does too
components=",${DEPLOY_COMPONENTS:-all},"
case "${components}" in
  *,all,*|*,workers,*)
    echo "The fleet rolls with this deploy: the workers take the stated values too."
    exit 0 ;;
  *,images,*) ;;
  *)
    echo "The API is not deployed here, so neither side's values change."
    exit 0 ;;
esac

if [ -z "${WORKER_MIG:-}" ] || [ -z "${WORKER_MIG_ZONE:-}" ]; then
  echo "This environment has no worker fleet: nothing to compare."
  exit 0
fi

gc() { gcloud --project "${GCP_PROJECT_ID:?GCP_PROJECT_ID is required}" "$@"; }

# The group's CURRENT template, read the way create-worker-fleet.sh reads it before a roll.
if ! mig_err="$(gc compute instance-groups managed describe "${WORKER_MIG}" --zone "${WORKER_MIG_ZONE}" \
    --format='value(name)' 2>&1 >/dev/null)"; then
  case "${mig_err}" in
    *"not found"*|*"was not found"*)
      echo "No worker group ${WORKER_MIG} yet: the first fleet deploy builds it with the stated values."
      exit 0 ;;
  esac
  echo "::error::Could not read the worker group ${WORKER_MIG} to compare its behaviour flags with this deploy (D5): ${mig_err}"
  echo "::error::Tick fleet to roll the workers onto these values."
  exit 1
fi
template_url="$(gc compute instance-groups managed describe "${WORKER_MIG}" --zone "${WORKER_MIG_ZONE}" \
  --format='value(versions[0].instanceTemplate)' 2>/dev/null || true)"
[ -n "${template_url}" ] || template_url="$(gc compute instance-groups managed describe "${WORKER_MIG}" \
  --zone "${WORKER_MIG_ZONE}" --format='value(instanceTemplate)' 2>/dev/null || true)"
template="${template_url##*/}"
if [ -z "${template}" ] \
    || ! template_json="$(gc compute instance-templates describe "${template}" --format=json 2>/dev/null)"; then
  echo "::error::Could not read the worker template${template:+ ${template}} of ${WORKER_MIG}, so this deploy cannot show the workers run its behaviour flags (D5)."
  echo "::error::Tick fleet to roll the workers onto these values."
  exit 1
fi

flags=()
while IFS= read -r line; do
  name="${line%%#*}"
  name="$(printf '%s' "${name}" | tr -d '[:space:]')"
  if [ -n "${name}" ]; then flags+=("${name}"); fi
done < "${list}"

# One line per flag: NAME=value when the template carries its metadata key, a bare NAME when it does not.
# The key is the flag's name in lower case with '-' for '_', as create-worker-fleet.sh writes it.
worker_values="$(printf '%s' "${template_json}" | python3 -c '
import json, sys
props = json.load(sys.stdin).get("properties") or {}
items = (props.get("metadata") or {}).get("items") or []
meta = {i.get("key"): i.get("value", "") for i in items}
for name in sys.argv[1:]:
    key = name.lower().replace("_", "-")
    print(name + ("=" + meta[key] if key in meta else ""))
' "${flags[@]}")"

differ=0
while IFS= read -r entry; do
  [ -n "${entry}" ] || continue
  name="${entry%%=*}"
  stated="${!name:-}"
  if [ "${entry}" = "${name}" ]; then
    echo "::error::${name}: this deploy states '${stated}', but the workers (template ${template}) carry no value for it."
    differ=1
  elif [ "${entry#*=}" != "${stated}" ]; then
    echo "::error::${name}: this deploy states '${stated}', but the workers (template ${template}) run '${entry#*=}'."
    differ=1
  fi
done <<<"${worker_values}"

if [ "${differ}" -ne 0 ]; then
  echo "::error::The API and the workers would run different behaviour flags (D5). Tick fleet to roll the workers onto these values."
  exit 1
fi
echo "The workers (template ${template}) already run every stated behaviour flag."
