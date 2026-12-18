#!/usr/bin/env bash
# Responsibility: NODE-5 (clean-out, 18 Dec 2026) - no hidden off-switch. Every behaviour flag that changes what a user
# gets (deploy/gcp/behaviour_flags.txt) carries a stated value on this deploy. An empty value states nothing: the
# environment keeps whatever its saved worker.env or a hand edit last left, and runs then say "X is off here" with
# nobody having chosen it (dev-areen, 18 Dec: CAD repair was off because no deploy input set it).
# Boundaries: reads the job's environment only; calls no cloud.
#
# usage: check-behaviour-flags.sh <personal: true|false>
#   personal=true  (a slug deploy): an unstated flag FAILS the deploy, naming every one.
#   personal=false (shared dev, prod): an unstated flag is a WARNING - values there are changed only by a person.
set -euo pipefail

personal="${1:?personal: true or false}"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
list="${here}/../behaviour_flags.txt"

missing=()
while IFS= read -r line; do
  name="${line%%#*}"
  name="$(printf '%s' "${name}" | tr -d '[:space:]')"
  [ -z "${name}" ] && continue
  if [ -z "${!name:-}" ]; then
    missing+=("${name}")
  else
    echo "stated: ${name}=${!name}"
  fi
done < "${list}"

if [ ${#missing[@]} -eq 0 ]; then
  echo "Every behaviour flag is stated."
  exit 0
fi
if [ "${personal}" = "true" ]; then
  for name in "${missing[@]}"; do
    echo "::error::${name} has no stated value on this personal environment (NODE-5): state it in the deploy, not by omission."
  done
  exit 1
fi
for name in "${missing[@]}"; do
  echo "::warning::${name} has no stated value here (NODE-5): this environment keeps whatever it already carries."
done
exit 0
