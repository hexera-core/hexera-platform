#!/usr/bin/env bash
# Responsibility: NODE-5 (clean-out, 18 Dec 2026) - no hidden off-switch. Every behaviour flag that changes what a user
# gets (deploy/gcp/behaviour_flags.txt) carries a stated value on this deploy, on EVERY environment: a slug, shared dev
# and prod. An empty value states nothing: the environment keeps whatever its saved worker.env or a hand edit last
# left, and runs then say "X is off here" with nobody having chosen it (dev-areen, 18 Dec: CAD repair was off because
# no deploy input set it).
# Boundaries: reads the job's environment only; calls no cloud.
#
# usage: check-behaviour-flags.sh
#   An unstated flag FAILS the deploy, naming every one. No environment is only warned (D20).
set -euo pipefail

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
for name in "${missing[@]}"; do
  echo "::error::${name} has no stated value on this deploy (NODE-5): state it in the provision job's env, not by omission."
done
exit 1
