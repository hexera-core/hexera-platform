#!/bin/bash
# THE NIGHTLY FULL WAVE (CRS v5 fast loop, 2026-11-30): v5 at origin/main against search_ai, paired, on every dev
# file and the 40-file clean control, then the honest report to GCS. NOT scheduled; a human triggers it:
#
#   bash devtools/validation/v4_eval/nightly_wave.sh [--dry-run]
#   NIGHTLY_REF=<git ref> bash devtools/validation/v4_eval/nightly_wave.sh       # another commit than origin/main
#
# Runs the versioned snap launcher (snap/launch.sh, profile snap/profiles/nightly.env): about 6-7 h on ~28 shard slots
# (snap-nrm-202611290944 took that long). REGIONS is picked from the live C2D quota unless given. Afterwards:
#   gs://dev-crsv3-transfer-224734058693/eval/nightly/<ts>/honest.md       the honest-metric table (subset_compare.py)
#   gs://dev-crsv3-transfer-224734058693/eval/nightly/<ts>/honest.json
#   gs://dev-crsv3-transfer-224734058693/eval/nightly/<ts>/reports/        report.py / triage.py on the regrouped wave
#   gs://dev-crsv3-transfer-224734058693/eval/nightly/LATEST                the <ts> of the last run that wrote a table
# The rows themselves stay where every wave's do: gs://.../eval/snap-nightly-<ts>/partial-sync/out/.
set -u -o pipefail
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(git -C "$HERE" rev-parse --show-toplevel)
BUCKET=dev-crsv3-transfer-224734058693
DRY=""; [ "${1:-}" = "--dry-run" ] && DRY="--dry-run"
git -C "$REPO" fetch -q origin || { echo "git fetch failed" >&2; exit 1; }
COMMIT=$(git -C "$REPO" rev-parse --verify "${NIGHTLY_REF:-origin/main}^{commit}") || exit 1
TS=$(date -u +%Y%m%d%H%M)
RUNS=${SNAP_RUNS:-$HOME/archductor/snap-runs}; RUN=$RUNS/nightly-$TS
mkdir -p "$RUNS"
# 28 shard slots: prep plans 27 at TARGET_MIN=200 on subsets/wave_walls.json (dev_v5 14, dev_ai 11, one per clean
# group; it REFUSES and names the target that fits if the walls ever need more), plus one spare
REGIONS=${REGIONS:-$(python3 -I "$HERE/crs_subset.py" --pick-units "${NIGHTLY_UNITS:-28}")} \
  || { echo "no REGIONS: $REGIONS" >&2; exit 1; }
echo "nightly wave: commit $COMMIT, regions $REGIONS, run dir $RUN"
LABEL=nightly RUN_DIR="$RUN" REGIONS="$REGIONS" PRIOR_WALLS="$HERE/subsets/wave_walls.json" \
  bash "$HERE/snap/launch.sh" "$COMMIT" "$HERE/snap/profiles/nightly.env" $DRY > "$RUN.launch.out" 2>&1
RC=$?
tail -3 "$RUN.launch.out"
[ -n "$DRY" ] && exit $RC
[ -d "$RUN/out" ] || { echo "no rows came back (launch rc=$RC): see $RUN.launch.out" >&2; exit 1; }
NOTE=""; [ "$RC" = 0 ] || NOTE=" - NOT A MEASUREMENT: the launcher exited $RC (see launch.log)"
python3 -I "$HERE/subset_compare.py" --a "v5=$RUN/out:v5" --b "search_ai=$RUN/out:search_ai" \
  --dev-split "$RUN/splits/dev.json" --clean-split "$RUN/splits/clean.json" \
  --title "CRS v5 nightly wave $TS: v5 at ${COMMIT:0:9} vs search_ai$NOTE" --md "$RUN/honest.md" --json "$RUN/honest.json" \
  || { echo "the honest table could not be built" >&2; exit 1; }
DEST=gs://$BUCKET/eval/nightly/$TS
gcloud storage cp -q "$RUN/honest.md" "$RUN/honest.json" "$RUN/launch.log" "$RUN/launch_manifest.json" "$DEST/" \
  && { [ ! -d "$RUN/out/reports" ] || gcloud storage rsync -r -q "$RUN/out/reports" "$DEST/reports"; } \
  && printf '%s\n' "$TS" | gcloud storage cp -q - "gs://$BUCKET/eval/nightly/LATEST" \
  || { echo "upload to $DEST failed" >&2; exit 1; }
echo "honest report: $DEST/honest.md"
exit $RC
