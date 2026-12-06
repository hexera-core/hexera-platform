#!/bin/bash
# THE CRS wave launcher (moved into the repo 2026-11-30 from the untracked .superpowers/sdd/2026-11-22-crs-search-
# repair-plan/snap-v4/, which is superseded: launch from here, edit here, keep no other copy). Switches, all opt-in
# through the environment so a profile behaves as it did: PROFILE may be a path to an .env file; LABEL, RUN_DIR, VM_PREFIX and VM_OWNER override the
# defaults; PRIOR_WALLS (a JSON of sha256 -> measured seconds, e.g. a subset manifest) may stand in for PRIOR_ROWS;
# ALLOW_ARM_SUBSET=1 lets the groups run some of a wave's arms (the paired-commit subset runs run only `v5`);
# POST=0 skips the regroup/report step, which needs every arm of the wave. Driven by crs_subset.py and nightly_wave.sh
# (devtools/validation/v4_eval/RUNBOOK.md, "Fast loop").
#
# ONE command for a CRS v4 snapshot on SEVERAL VMs in SEVERAL REGIONS (lane B14/B17). Resolves the commit, checks
# everything that needs no VM and no model, creates the VMs the plan asks for, stages inputs on each, runs that VM's
# own (arm group, shard) units, syncs partial rows every 10 min, regroups and reports, DELETES every VM, and EXITS
# NON-ZERO if any of that failed.
#
#   bash devtools/validation/v4_eval/snap/launch.sh <commit> <profile name or .env path> [--dry-run]
#
# What it does beyond the earlier snap-v1r launcher:
#   * PER-ARM GROUPS, each sized to its own measured work; search_ai is capped at the in-flight ceiling by prep.py.
#   * MULTI-REGION: REGIONS is a profile variable, not a hardcoded zone list. Each REGIONS entry names its machine
#     family (c2d when it names none; families in machine_families.json), and every VM's PROVENANCE records its machine
#     type, so walls are compared per family.
#   * REGROUP: post.py presents the groups as one wave per split, so report.py's gates apply unchanged.
# MEASURED cross-region cost (B17, one c2d VM per region): a verdict-cache get is 345 ms from us-east1 against
# 110 ms in us-central1, input staging 71 MB in 6 s against 5 s, and the 4.34 GB image pulls in 50 s in BOTH.
#
# WRITTEN FOR BASH 3.2 (macOS): no mapfile, no `declare -A`, no `wait -n`, no `${v,,}`, no `case` inside `$( )`. The VM list is a file and each VM's
# zone, exit code and outcome are files, because an array of arrays is exactly what this needed and could not have.
set -u -o pipefail
HERE=$(cd "$(dirname "$0")" && pwd); REPO=$(git -C "$HERE" rev-parse --show-toplevel)
COMMIT_ARG=${1:?usage: launch.sh <commit> <profile> [--dry-run]}; PROFILE=; DRY=0
for x in "${@:2}"; do case $x in --dry-run) DRY=1;; *) PROFILE=$x;; esac; done
KEYS="LABEL VM_PREFIX VM_OWNER PRIOR_ROWS PRIOR_WALLS ALLOW_ARM_SUBSET POST REGIONS TARGET_MIN TOTAL_USD MAX_RUN IMAGE IMAGE_COMMIT OPS ARM_GROUPS FILE_TIMEOUT_S SEARCH_WALL_S VCPU_PER_SHARD WORKERS PANEL_THREADS KERNEL_POOL_WORKERS LOAD_FACTOR MEM_RESERVE_MB"
for k in $KEYS; do eval "OVR_$k=\${$k:-}"; done
[ -n "$PROFILE" ] || { echo "usage: launch.sh <commit> <profile> [--dry-run]; profiles: $(ls "$HERE/profiles")" >&2; exit 2; }
if [ -f "$PROFILE" ]; then source "$PROFILE"; else source "$HERE/profiles/$PROFILE.env"; fi
for k in $KEYS; do eval "v=\$OVR_$k"; [ -n "$v" ] && eval "$k=\$v"; done
OPS=${OPS:-}
PROJECT=hexera-dev; BUCKET=dev-crsv3-transfer-224734058693; SECRET=openai-api-key
TS=$(date -u +%Y%m%d%H%M); RUN=${RUN_DIR:-${SNAP_RUNS:-$HOME/archductor/snap-runs}/$LABEL-$TS}
RESUME=0
if [ "${HELDOUT:-0}" = 1 ] && [ -n "${HELDOUT_RESUME_TS:-}" ]; then
  # RESUME (lane C14b): relaunch a held-out run that died AFTER it claimed the once-only slot, under the SAME run stamp,
  # hence the same wave id (claim_wave_slot allows a resume of the same id), the same sync prefix and the same fresh
  # verdict cache. Shards re-run from their start; their LEDGERS are restored from the sync prefix first, so what the
  # dead run spent still counts against the $250 cap (a shard whose log never reached the bucket refuses with
  # LostShardLog: an unknown spend is not started at $0).
  echo "$HELDOUT_RESUME_TS" | grep -qE '^[0-9]{12}$' || { echo "HELDOUT_RESUME_TS must be the dead run's 12-digit stamp" >&2; exit 1; }
  TS=$HELDOUT_RESUME_TS; RESUME=1
  RUN=${SNAP_RUNS:-$HOME/archductor/snap-runs}/$LABEL-$TS-resume-$(date -u +%Y%m%d%H%M)
fi
SYNC=gs://$BUCKET/eval/snap-$LABEL-$TS/partial-sync
FAILURES=0
log() { echo "[$(date -u +%H:%M:%S)] $*" | tee -a "$RUN/launch.log"; }
die() { log "STOP: $*" >&2; exit 1; }
fail() { FAILURES=$((FAILURES + 1)); log "FAILURE: $*"; }
mkdir -p "$RUN/splits" "$RUN/tools"

# ---------------------------------------------------------------- 1. commit
COMMIT=$(git -C "$REPO" rev-parse --verify "$COMMIT_ARG^{commit}") || die "cannot resolve $COMMIT_ARG"
log "profile=$PROFILE commit=$COMMIT regions=$REGIONS run dir $RUN"
HELDOUT=${HELDOUT:-0}
if [ "$HELDOUT" = 1 ]; then
  # THE FREEZE GUARD (lane C14), before ANYTHING else - dry run included: the held-out wave runs once, on the commit a
  # freeze tag names, and that commit must carry every REQUIRE_COMMITS entry (B18's anytime rule). A refusal, not a
  # warning: the held-out files are spent the moment they run.
  REQ_ARGS=""; for r in ${REQUIRE_COMMITS:-}; do REQ_ARGS="$REQ_ARGS --require $r"; done
  FROZEN=$(python3 -I "$HERE/freeze_guard.py" --repo "$REPO" --commit "$COMMIT" \
    --pattern "${FREEZE_PATTERN:?a held-out profile sets FREEZE_PATTERN}" $REQ_ARGS 2>"$RUN/freeze_guard.err") \
    || die "$(cat "$RUN/freeze_guard.err")"
  log "freeze guard: $FROZEN"
fi
git -C "$REPO" archive --format=tar "$COMMIT" > "$RUN/code.tar" || die "git archive failed"
mkdir -p "$RUN/code" && tar xf "$RUN/code.tar" -C "$RUN/code" devtools src || die "extract failed"
# IMPORT PRE-FLIGHT, before any VM: byte-compile the engine and the eval code of THIS commit. A SyntaxError (the
# ws_kernel docstring that broke 36261625..b53614732) fails here in a second instead of on every unit twenty
# minutes into a wave. A full import needs OCP and the image; the compile catches what the image cannot fix.
python3 -I -m compileall -q "$RUN/code/src/meshpipeline/cad/repair_v4" "$RUN/code/devtools/validation/v4_eval" \
  $( [ -d "$RUN/code/src/meshpipeline/cad/repair_v5" ] && echo "$RUN/code/src/meshpipeline/cad/repair_v5" ) \
  > "$RUN/compile.log" 2>&1 || die "commit $COMMIT does NOT compile (see $RUN/compile.log): $(grep -m1 -E 'Error' "$RUN/compile.log")"
log "pre-flight: repair_v4 and v4_eval compile at $COMMIT"

# ---------------------------------------------------------------- 2. the op budget is the COMMIT's own
DEFAULT_OPS=$(cd "$RUN/code" && PYTHONPATH="$RUN/code/src" python3 -c "
import sys; sys.path.insert(0,'devtools/validation/v4_eval')
import evalspec; print(int(evalspec.SHARED_BUDGET.ops))") || die "cannot read evalspec.SHARED_BUDGET.ops from $COMMIT"
if [ -z "$OPS" ]; then
  log "ops: the commit's own default ($DEFAULT_OPS); run_arm is not given --ops"
else
  [ "$OPS" -le "$DEFAULT_OPS" ] || die "OPS=$OPS is above the commit's Budget.ops $DEFAULT_OPS: run_arm only LOWERS it"
  log "ops: $OPS (BELOW the commit's default $DEFAULT_OPS - set OPS= empty unless you mean to lower it)"
fi

# ---------------------------------------------------------------- 3. splits
resolve_split() { # spec override out
  local spec=$1 override=$2 out=$3
  case $spec in COMMIT:*) spec="$COMMIT:${spec#COMMIT:}";; esac   # a split frozen IN the run commit
  if [ -n "$override" ]; then [ -f "$override" ] || die "split file $override not found"; cp "$override" "$out"; echo "file:$override"; return; fi
  if git -C "$REPO" cat-file -e "$spec" 2>/dev/null; then git -C "$REPO" show "$spec" > "$out"; echo "git:$spec@$(git -C "$REPO" rev-parse "${spec%%:*}")"; return; fi
  die "split $spec is not written yet (pass DEV_SPLIT=/path or CLEAN_SPLIT=/path)"
}
DEV_SRC=$(resolve_split "$DEV_SPLIT_SPEC" "${DEV_SPLIT:-}" "$RUN/splits/dev.json") || exit 1
CLEAN_SRC=$(resolve_split "$CLEAN_SPLIT_SPEC" "${CLEAN_SPLIT:-}" "$RUN/splits/clean.json") || exit 1
log "dev split $DEV_SRC; clean split $CLEAN_SRC"
if [ "$HELDOUT" = 1 ] && [ -n "${HELDOUT_SPLIT_SHA256:-}" ]; then
  GOT=$(shasum -a 256 "$RUN/splits/dev.json" | cut -d' ' -f1)
  [ "$GOT" = "$HELDOUT_SPLIT_SHA256" ] || die "the held-out manifest in $COMMIT has sha256 $GOT, not the pinned $HELDOUT_SPLIT_SHA256: the sealed split changed"
  log "held-out manifest sha256 $GOT (pinned)"
fi

# ---------------------------------------------------------------- 4. inputs, groups, VM plan, caps (prep.py)
if [ "$HELDOUT" = 1 ]; then
  # NO WILDCARD over the inputs prefix: it would list every held-out object name. Each URL is built from a split's
  # own sha256 + basename. The calibration split (dev, NOT held-out) and the clean control are listed explicitly; the
  # HELD-OUT objects are listed only on a REAL run (sizes for staging and packing). A dry run touches no held-out
  # object at all and plans them at a nominal size, so its shard counts are indicative, not final.
  CALIB_SRC=$(resolve_split "${CALIB_SPLIT_SPEC:?a held-out profile sets CALIB_SPLIT_SPEC}" "" "$RUN/splits/calib.json") || exit 1
  python3 -I -c "
import json,sys
from pathlib import PurePosixPath as P
b=sys.argv[1]
def urls(f):
    return [f'gs://{b}/eval/v4-reprobe/inputs/{x[\"sha256\"]}/{P(x[\"name\"]).name}' for x in json.load(open(f))['files']]
open(sys.argv[2],'w').write('\n'.join(urls(sys.argv[3])+urls(sys.argv[4]))+'\n')
open(sys.argv[5],'w').write('\n'.join(urls(sys.argv[6]))+'\n')
" "$BUCKET" "$RUN/ls_open.txt" "$RUN/splits/calib.json" "$RUN/splits/clean.json" "$RUN/ls_sealed.txt" "$RUN/splits/dev.json" \
    || die "cannot build the input URLs from the splits"
  : > "$RUN/inputs_ls.txt"
  tr '\n' '\0' < "$RUN/ls_open.txt" | xargs -0 -n 50 gcloud storage ls -l >> "$RUN/inputs_ls.txt" 2>"$RUN/inputs_ls.err" \
    || die "cannot list the calibration/clean inputs (see $RUN/inputs_ls.err)"
  if [ "$DRY" = 1 ]; then
    sed 's|^|1000000  1970-01-01T00:00:00Z  |' "$RUN/ls_sealed.txt" >> "$RUN/inputs_ls.txt"
    log "held-out inputs: $(wc -l < "$RUN/ls_sealed.txt" | tr -d ' ') objects NOT touched (dry run: nominal 1 MB each)"
  else
    tr '\n' '\0' < "$RUN/ls_sealed.txt" | xargs -0 -n 50 gcloud storage ls -l >> "$RUN/inputs_ls.txt" 2>>"$RUN/inputs_ls.err" \
      || die "cannot list the held-out inputs by name"
  fi
else
  gcloud storage ls -l "gs://$BUCKET/eval/v4-reprobe/inputs/**" > "$RUN/inputs_ls.txt" 2>"$RUN/inputs_ls.err" || die "cannot list inputs"
fi
[ -s "$RUN/inputs_ls.txt" ] || die "the inputs listing is empty"
PRIOR_ARGS=""
if [ -n "${PRIOR_WALLS:-}" ]; then
  [ -f "$PRIOR_WALLS" ] || die "PRIOR_WALLS $PRIOR_WALLS does not exist"
  PRIOR_ARGS="--prior-walls $PRIOR_WALLS"
else
  case "$PRIOR_ROWS" in /*) PRIOR="$PRIOR_ROWS";; *) PRIOR="$REPO/$PRIOR_ROWS";; esac
  [ -d "$PRIOR" ] || die "PRIOR_ROWS $PRIOR does not exist: the shard plan is sized on a prior wave's MEASURED walls"
  PRIOR_ARGS="--prior-rows $PRIOR"
fi
python3 -I "$HERE/prep.py" --code "$RUN/code" --profile "$PROFILE" --dev-split "$RUN/splits/dev.json" \
  --clean-split "$RUN/splits/clean.json" --dev-wave "$DEV_WAVE" --clean-wave "$CLEAN_WAVE" \
  --total-usd "$TOTAL_USD" --file-usd-cap "$FILE_USD_CAP" --inputs-ls "$RUN/inputs_ls.txt" \
  $PRIOR_ARGS --regions $REGIONS --target-min "$TARGET_MIN" --route "$ROUTE" \
  --label "$LABEL" --ts "$TS" ${OPS:+--ops "$OPS"} ${ARM_GROUPS:+--groups "$ARM_GROUPS"} \
  ${FILE_TIMEOUT_S:+--file-timeout-s "$FILE_TIMEOUT_S"} ${SEARCH_WALL_S:+--search-wall-s "$SEARCH_WALL_S"} \
  ${VCPU_PER_SHARD:+--vcpu-per-shard "$VCPU_PER_SHARD"} ${DEV_SPLIT_NAME:+--dev-split-name "$DEV_SPLIT_NAME"} \
  --panel-threads "${PANEL_THREADS:-1}" --workers "${WORKERS:-1}" \
  ${KERNEL_POOL_WORKERS:+--kernel-pool-workers "$KERNEL_POOL_WORKERS"} ${LOAD_FACTOR:+--load-factor "$LOAD_FACTOR"} \
  ${VM_PREFIX:+--vm-prefix "$VM_PREFIX"} $( [ "${ALLOW_ARM_SUBSET:-0}" = 1 ] && echo --allow-arm-subset ) \
  --out "$RUN/splits" | tee -a "$RUN/launch.log"
[ "${PIPESTATUS[0]}" = 0 ] || die "prep refused"
cp "$RUN/splits/launch_manifest.json" "$RUN/splits/vm_plan.json" "$RUN/"
# THE PLANNED LOAD, per VM, BEFORE any VM exists (round 2: a c2d-16 given 4 units at PANEL_THREADS=4 sat at load ~124).
# prep sized the slots from the unit's real thread count; this re-reads the plan it wrote and refuses a VM over the
# bound, so a hand-edited plan or a prep regression cannot oversubscribe a VM again.
python3 -I -c "
import json,sys
plan=json.load(open(sys.argv[1])); lf=float(sys.argv[2]); bad=[]
for v in plan['vms']:
    t=int(v.get('unit_threads') or 0); n=len(v['units']); load=n*t
    print(f'planned load {v[\"name\"]} {v[\"machine\"]}: {n} units x {t} threads = {load} on {v[\"vcpu\"]} vCPU ({load/v[\"vcpu\"]:.2f} x)')
    if t <= 0: bad.append(v['name'] + ': no unit_threads in the plan')
    elif load > lf * v['vcpu'] + 1e-9: bad.append(f'{v[\"name\"]}: {load} > {lf:g} x {v[\"vcpu\"]}')
if bad: sys.exit('LOAD REFUSED: ' + '; '.join(bad))
" "$RUN/vm_plan.json" "${LOAD_FACTOR:-1.2}" | tee -a "$RUN/launch.log"
[ "${PIPESTATUS[0]}" = 0 ] || die "a VM's planned load is over ${LOAD_FACTOR:-1.2} x its vCPU"

# ---------------------------------------------------------------- 5. quota, per region, against the plan
# Per region: each machine family's own metric (C2D_CPUS, N2D_CPUS, ... from the VM's quota_metric; a plan from
# before the families file is c2d) and the region-wide CPUS, which every family draws from.
python3 -I -c "
import json,sys,collections
plan=json.load(open(sys.argv[1]))
need=collections.defaultdict(collections.Counter)
for v in plan['vms']:
    need[v['region']][v.get('quota_metric') or 'C2D_CPUS'] += int(v['vcpu'])
    need[v['region']]['CPUS'] += int(v['vcpu'])
for r in sorted(need): print(r, ','.join(f'{m}={n}' for m,n in sorted(need[r].items())))
" "$RUN/vm_plan.json" > "$RUN/quota_need.txt" || die "cannot read the VM plan"
[ -s "$RUN/quota_need.txt" ] || die "the VM plan asks for no VM"
log "machines: $(python3 -I -c "
import json,sys,collections
print(', '.join(f'{k} x{n}' for k,n in sorted(collections.Counter(v['region']+' '+v['machine'] for v in json.load(open(sys.argv[1]))['vms']).items())))
" "$RUN/vm_plan.json")"
while read -r REGION NEED; do
  gcloud compute regions describe "$REGION" --project $PROJECT --format=json </dev/null \
    > "$RUN/quota_$REGION.json" || die "cannot read $REGION quota"
  python3 -I -c "
import json,sys
q={x['metric']:x for x in json.load(open(sys.argv[1]))['quotas']}
region=sys.argv[3]; bad=[]
for item in sys.argv[2].split(','):
    m,need=item.split('='); need=int(need)
    free=q[m]['limit']-q[m]['usage']
    print(f'{region} {m}: limit {q[m][\"limit\"]:.0f} usage {q[m][\"usage\"]:.0f} free {free:.0f}, need {need}')
    if free < need: bad.append(f'{m} free {free:.0f} < {need}')
if bad: sys.exit('QUOTA REFUSED in ' + region + ': ' + '; '.join(bad))
" "$RUN/quota_$REGION.json" "$NEED" "$REGION" | tee -a "$RUN/launch.log"
  [ "${PIPESTATUS[0]}" = 0 ] || die "quota refused in $REGION"
done < "$RUN/quota_need.txt"

IMAGE_REF=${IMAGE:?set IMAGE to a digest-pinned image}
IMAGE_COMMIT=${IMAGE_COMMIT:?set IMAGE_COMMIT to the sha the image label must carry}
LABEL_REV=$(python3 -I "$HERE/image_label.py" "$IMAGE_REF" --token "$(gcloud auth print-access-token)" --expect "$IMAGE_COMMIT") \
  || die "image label check refused: $IMAGE_REF label '$LABEL_REV', expected $IMAGE_COMMIT"
log "image $IMAGE_REF label=$LABEL_REV"

# the model key must EXIST and have content before a single VM is created: an empty read used to leave every
# search_ai unit exiting 6 and the launcher still printing DONE
# NEVER written to local disk: the length is checked through a pipe, and each VM gets its own fresh read
KEY_LEN=$(gcloud secrets versions access latest --secret "$SECRET" --project $PROJECT 2>"$RUN/key.err" \
  | tr -d '\n' | wc -c | tr -d ' ')
[ "${KEY_LEN:-0}" -ge 20 ] || die "secret $SECRET read back ${KEY_LEN:-0} characters: that is not a key ($(tail -1 "$RUN/key.err" 2>/dev/null))"
log "model key: $KEY_LEN characters from Secret Manager ($SECRET)"

cat > "$RUN/run.env" <<EOF
LABEL=$LABEL
TS=$TS
COMMIT=$COMMIT
IMAGE_REF=$IMAGE_REF
IMAGE_COMMIT=$IMAGE_COMMIT
MACHINE=multi
OPS=$OPS
FILE_USD_CAP=$FILE_USD_CAP
ROUTE=$ROUTE
BUCKET=$BUCKET
# LEAD-3: ONE persistent verdict cache across runs. The key is (STEP sha256, panel config hash incl. member
# timeouts and mesher versions, VERDICT_CODE_VERSION), so a verdict is reused only for the same file under the same
# judge; the input verdict (up to ~1100 s on slow files, phase probe 2026-11-24) is paid once, not per run.
# VERDICT_CACHE=fresh restores a per-run cache (cold-wall timing comparisons).
CACHE=$( [ "${VERDICT_CACHE:-shared}" = fresh ] && echo gs://$BUCKET/eval/snap-$LABEL-$TS/verdict-cache || echo gs://$BUCKET/eval/verdict-cache-shared )
SYNC=$SYNC
FILE_TIMEOUT_S=${FILE_TIMEOUT_S:-}
SEARCH_WALL_S=${SEARCH_WALL_S:-}
# D22: concurrent candidate evaluation per file (run_arm --workers) and lane A's panel threads; the product should be
# <= VCPU_PER_SHARD, or it is oversubscription
WORKERS=${WORKERS:-1}
PANEL_THREADS=${PANEL_THREADS:-1}
# per-container memory limit = (VM RAM - MEM_RESERVE_MB) / units on the VM, computed ON the VM by vm_run.sh
MEM_RESERVE_MB=${MEM_RESERVE_MB:-3072}
# POST=0: collect.sh pulls the rows and skips regroup/report (a run of some of a wave's arms cannot be regrouped)
POST=${POST:-1}
FROZEN_COMMIT=$( [ "$HELDOUT" = 1 ] && echo "$COMMIT" )
HELDOUT_SLOT=$( [ "$HELDOUT" = 1 ] && echo "gs://$BUCKET/model-ledger/slot/held_out/1" )
EOF
cp "$HERE/vm_run.sh" "$HERE/post.py" "$HERE/regroup.py" "$HERE/collect.sh" "$HERE/oom_scrape.py" "$RUN/tools/"
python3 -I -c "
import json,sys
print('\n'.join(v['name'] for v in json.load(open(sys.argv[1]))['vms']))
" "$RUN/vm_plan.json" > "$RUN/vms.txt" || die "cannot list the plan's VMs"
log "VMs: $(tr '\n' ' ' < "$RUN/vms.txt")"
if [ "$HELDOUT" = 1 ]; then
  # THE ONCE-ONLY SLOT (evalspec.claim_wave_slot's key, value = the held-out group's wave_id, model_ledger's
  # ObjectMarkerStore layout). The dry run READS it and refuses if another wave holds it; a real run CLAIMS it here,
  # with the bucket's create-if-absent (--if-generation-match=0), before any VM exists. vm_run.sh's own plan_wave runs
  # on a fresh local store and only shapes the provenance; this object is the claim the report verifies.
  HO_WID=$(python3 -I -c "
import json,sys
g=[v for v in json.load(open(sys.argv[1]))['groups'].values() if v['split']=='dev']
assert len(g)==1, g
print(g[0]['wave_id'])" "$RUN/launch_manifest.json") || die "the held-out run must be ONE group with one wave id"
  SLOT="gs://$BUCKET/model-ledger/slot/held_out/1"
  HOLDER=$(gcloud storage cat "$SLOT" 2>/dev/null || true)
  if [ "$RESUME" = 1 ]; then
    [ "$HOLDER" = "$HO_WID" ] || die "HELDOUT_RESUME_TS=$TS: the slot holds '${HOLDER:-nothing}', not $HO_WID: there is no claimed run of that stamp to resume"
    LIVE=$(gcloud compute instances list --project $PROJECT --filter="labels.snapshot=$LABEL" --format='value(name)' </dev/null 2>/dev/null)
    [ -z "$LIVE" ] || die "resume refused: held-out VMs still exist ($LIVE). The launcher ADOPTS a VM of the same name; delete them (or let the dead run finish) first"
    log "RESUME of $HO_WID: the slot is this run's; shards restart with their ledgers restored from $SYNC/ledger"
  fi
  if [ -n "$HOLDER" ] && [ "$HOLDER" != "$HO_WID" ]; then
    die "the held_out slot is SPENT: $SLOT holds wave '$HOLDER'. The held-out files run once (evalspec.claim_wave_slot); releasing the slot is a deliberate human act, not a launcher option."
  fi
  log "held_out slot $SLOT: ${HOLDER:-free}; this run's wave id $HO_WID"
fi
if [ "$DRY" = 1 ]; then
  log "DRY RUN complete: no VM created, no model called; the key was length-checked through a pipe, never stored."
  cat "$RUN/run.env" | tee -a "$RUN/launch.log"
  exit 0
fi

# ---------------------------------------------------------------- 6. the VMs (always deleted on the way out)
# EVERY VM, every time, and a survivor is a FAILURE - not a line in the log. The first pilot leaked one for 35
# minutes because `gcloud` inside a `while read` loop CONSUMED the loop's stdin and the second VM was never
# iterated: hence `for ... $(cat)` and `< /dev/null` on every gcloud call in a loop.
delete_vms() {
  for vm in $(cat "$RUN/vms.txt"); do
    [ "${KEEP_VM:-0}" = 1 ] && continue
    # delete this NAME in EVERY zone it exists in, not only the recorded one: a leaked duplicate is never left
    # behind (the fast-loop lane's fix; my pilot 1 leaked exactly that way, a second VM of the same name in
    # another zone after a failed create). `< /dev/null` on every gcloud call because inside a loop reading a
    # file ssh would EAT the rest of the VM list and only the first VM would be deleted.
    for z in $(gcloud compute instances list --project $PROJECT --filter="name=$vm" --format='value(zone.basename())' </dev/null 2>/dev/null); do
      gcloud compute ssh "$vm" --zone "$z" --project $PROJECT --command 'shred -u ~/snap/secret.env 2>/dev/null; true' </dev/null >/dev/null 2>&1
      gcloud compute instances delete "$vm" --zone "$z" --project $PROJECT --quiet </dev/null >> "$RUN/launch.log" 2>&1 &
    done
  done
  wait
}
# THIS RUN's surviving VMs, never another run's. `labels.snapshot` is the PROFILE ("fast"), shared by every fast
# run, so a second concurrent run reported the first's live VMs as LEAKED and exited 1 on a wave that was fine
# (19:34Z 2026-11-24). delete_vms only ever deletes this run's own vms.txt, so nothing was destroyed - but the
# report has to be about this run too. Intersect the label query with the names this run created.
surviving() {
  [ -s "$RUN/vms.txt" ] || return 0
  gcloud compute instances list --project $PROJECT --filter="labels.snapshot=$LABEL" \
    --format='value(name,zone,status)' </dev/null 2>&1 | grep -F -f "$RUN/vms.txt" || true
}
cleanup() {
  local rc=$?
  delete_vms
  surviving > "$RUN/vm_surviving.txt" 2>&1
  if [ -s "$RUN/vm_surviving.txt" ] && [ "${KEEP_VM:-0}" != 1 ]; then
    log "VMs STILL PRESENT after the first delete: $(tr '\n' ' ' < "$RUN/vm_surviving.txt"); retrying"
    delete_vms
    surviving > "$RUN/vm_surviving.txt" 2>&1
    if [ -s "$RUN/vm_surviving.txt" ]; then
      log "LEAKED VM(S), DELETE THEM BY HAND NOW: $(tr '\n' ' ' < "$RUN/vm_surviving.txt")"
      [ "$rc" = 0 ] && rc=1
    fi
  fi
  log "VM deletes done; surviving: $(tr '\n' ' ' < "$RUN/vm_surviving.txt")"
  exit $rc
}
trap cleanup EXIT INT TERM
if [ "$HELDOUT" = 1 ] && [ -z "$HOLDER" ]; then
  printf '%s' "$HO_WID" > "$RUN/slot.value"
  gcloud storage cp --if-generation-match=0 "$RUN/slot.value" "$SLOT" >> "$RUN/launch.log" 2>&1 \
    || die "could not CLAIM the held_out slot $SLOT (another launcher may have taken it a moment ago): nothing was run"
  [ "$(gcloud storage cat "$SLOT")" = "$HO_WID" ] || die "the held_out slot read back something other than $HO_WID"
  log "CLAIMED the held_out slot for $HO_WID"
fi

cat > "$RUN/startup.sh" <<EOF
#!/bin/bash
if [ ! -f /var/snap-ready ]; then
  apt-get update -y && apt-get install -y docker.io && systemctl enable --now docker
  gcloud auth configure-docker us-central1-docker.pkg.dev --quiet
  docker pull $IMAGE_REF && docker tag $IMAGE_REF meshpipeline-mesh:native && touch /var/snap-ready
fi
EOF

vm_field() { python3 -I -c "
import json,sys
v=next(v for v in json.load(open(sys.argv[1]))['vms'] if v['name']==sys.argv[2])
f=v[sys.argv[3]]
print(' '.join(f) if isinstance(f,list) else f)
" "$RUN/vm_plan.json" "$1" "$2"; }

for vm in $(cat "$RUN/vms.txt"); do
  machine=$(vm_field "$vm" machine); zones=$(vm_field "$vm" zones); created=""
  for z in $zones; do
    if gcloud compute instances create "$vm" --project $PROJECT --zone "$z" --machine-type "$machine" \
        --provisioning-model=STANDARD --max-run-duration="$MAX_RUN" --instance-termination-action=DELETE \
        --labels deployment-id=dev-crsv4,purpose=v4-snapshot,owner=${VM_OWNER:-lane-b17},snapshot=$LABEL \
        --image-family debian-12 --image-project debian-cloud --boot-disk-size 200GB --boot-disk-type pd-balanced \
        --scopes cloud-platform --metadata-from-file startup-script="$RUN/startup.sh" >> "$RUN/launch.log" 2>&1; then
      echo "$z" > "$RUN/zone.$vm"; created=$z; break
    fi
    # A create can exit non-zero AFTER the instance was inserted (an operation timeout, a post-insert error). Trying
    # the next zone then makes a SECOND VM of the same name that nothing keyed on name can see (the B17 pilot leak).
    # So before any other zone: does this name exist anywhere? If it does, ADOPT it and stop.
    found=$(gcloud compute instances list --project $PROJECT --filter="name=$vm" --format='value(zone.basename())' 2>>"$RUN/launch.log")
    if [ -n "$found" ]; then
      [ "$(echo "$found" | wc -l | tr -d ' ')" = 1 ] || die "$vm exists in several zones ($found): refusing to continue"
      log "create of $vm in $z reported failure but the VM exists in $found: adopting it, no other zone tried"
      echo "$found" > "$RUN/zone.$vm"; created=$found; break
    fi
  done
  [ -n "$created" ] || die "no zone of '$zones' had $machine capacity for $vm"
  log "created $vm in $created"
done

with_timeout() { # seconds cmd... : bash 3.2 has no `timeout` and macOS ships none; TERM then KILL at the bound
  local s=$1; shift
  "$@" & local pid=$!
  ( sleep "$s"; kill -TERM $pid 2>/dev/null; sleep 5; kill -KILL $pid 2>/dev/null ) >/dev/null 2>&1 & local w=$!
  wait $pid; local rc=$?
  kill $w 2>/dev/null; wait $w 2>/dev/null
  return $rc
}
stage_severity() { # result : INFO / WARNING / ERROR. NOT a `case` inside $( ): bash 3.2 (macOS /bin/bash) closes the
  # substitution at the first pattern's `)`, which wrote the case's own text into every event's severity (round 2)
  case $1 in
    staged_by_scp) echo INFO;;
    staged_by_gcs|vmdone_by_gcs|final_sync_by_gcs) echo WARNING;;
    *) echo ERROR;;
  esac
}
stage_event() { # vm what seconds : one JSON line per staging outcome, beside the units' events in the bucket
  local sev
  sev=$(stage_severity "$2")
  printf '{"ts":"%s","event":"stage","severity":"%s","run_id":"snap-%s-%s","vm":"%s","result":"%s","wall_s":%s}\n' \
    "$(date -u +%FT%TZ)" "$sev" "$LABEL" "$TS" "$1" "$2" "$3" >> "$RUN/launch_events.jsonl"
  log "stage $1: $2 after $3 s"
}
# a marker the VM wrote, as the bucket sees it: the VM's own sync loop copies out/ every SYNC_EVERY_S, so this answers
# when SSH to a loaded VM does not (round 2: us-east4-3 had VMDONE but was marked no-VMDONE on one failed SSH)
in_bucket() { # object name under $SYNC/out
  gcloud storage ls "$SYNC/out/$1" </dev/null >/dev/null 2>&1
}
# the GCS fallback's tarball: the same tree scp copies, staged ONCE for every VM
STAGE_TGZ=gs://$BUCKET/eval/snap-$LABEL-$TS/stage/snap.tgz
if [ "$DRY" != 1 ]; then
  tar czf "$RUN/stage.tgz" -C "$RUN" code splits tools run.env vm_plan.json \
    && gcloud storage cp -q "$RUN/stage.tgz" "$STAGE_TGZ" >> "$RUN/launch.log" 2>&1 \
    || die "could not stage the fallback tarball at $STAGE_TGZ"
fi

push_and_run() { # name
  local vm=$1 z i st
  z=$(cat "$RUN/zone.$vm")
  SSH() { gcloud compute ssh "$vm" --zone "$z" --project $PROJECT --command "$1" 2>>"$RUN/ssh.$vm.err"; }
  # READINESS IS BOUNDED: 40 x 30 s. An unbounded loop here is how a launcher hangs for ever.
  for i in $(seq 1 40); do
    SSH 'test -f /var/snap-ready && echo ready' | grep -q ready && break
    sleep 30
  done
  SSH 'test -f /var/snap-ready && echo ready' | grep -q ready || { echo "never-ready" > "$RUN/outcome.$vm"; return 1; }
  SSH 'mkdir -p ~/snap' >/dev/null 2>&1
  # STAGING IS BOUNDED (step 13: `gcloud compute scp` sat at 0 bytes for 17 min on all 6 VMs with no timeout). scp gets
  # STAGE_SCP_S; on a timeout or failure the VM pulls the same tree as ONE tarball from GCS (staged once, below).
  local t0=$(date +%s) how=scp
  if ! with_timeout "${STAGE_SCP_S:-300}" gcloud compute scp --recurse "$RUN/code" "$RUN/splits" "$RUN/tools" \
      "$RUN/run.env" "$RUN/vm_plan.json" "$vm:~/snap/" --zone "$z" --project $PROJECT --quiet >> "$RUN/launch.log" 2>&1; then
    how=gcs; stage_event "$vm" scp_failed_or_timed_out "$(( $(date +%s) - t0 ))"
    with_timeout "${STAGE_GCS_S:-600}" SSH "cd ~/snap && gcloud storage cp -q $STAGE_TGZ /tmp/snap.tgz && tar xzf /tmp/snap.tgz && test -f vm_plan.json && echo staged" \
      | grep -q staged || { stage_event "$vm" gcs_failed "$(( $(date +%s) - t0 ))"; echo "stage-failed" > "$RUN/outcome.$vm"; return 1; }
  fi
  stage_event "$vm" "staged_by_$how" "$(( $(date +%s) - t0 ))"
  # the key, from Secret Manager, with its CONTENT verified ON the VM
  { printf 'OPENAI_API_KEY='; gcloud secrets versions access latest --secret "$SECRET" --project $PROJECT; echo; } \
    | SSH 'umask 077; cat > ~/snap/secret.env; grep -qE "^OPENAI_API_KEY=.{20,}$" ~/snap/secret.env && echo key-ok' \
    | grep -q key-ok || { echo "key-not-written" > "$RUN/outcome.$vm"; return 1; }
  if [ "$RESUME" = 1 ]; then
    # the dead run's shard ledgers, so its spend still binds (model_ledger refuses a marker without its log)
    SSH "mkdir -p ~/snap/ledger && gcloud storage rsync -r -q $SYNC/ledger ~/snap/ledger && echo restored" | grep -q restored \
      || { echo "ledger-restore-failed" > "$RUN/outcome.$vm"; return 1; }
  fi
  # out/ (rows AND the streamed events.jsonl) every SYNC_EVERY_S, and the ledgers: a held-out run can only be resumed
  # with its ledgers (lane C14b), and a VM that dies keeps its events up to the last sync
  SSH "export VM_NAME=$vm; nohup setsid bash -c 'while :; do gcloud storage rsync -r -q ~/snap/out $SYNC/out >/dev/null 2>&1; [ -d ~/snap/ledger ] && gcloud storage rsync -r -q ~/snap/ledger $SYNC/ledger >/dev/null 2>&1; sleep ${SYNC_EVERY_S:-120}; done' >/dev/null 2>&1 < /dev/null & echo synced" >/dev/null 2>&1
  SSH "cd ~/snap; VM_NAME=$vm nohup setsid bash tools/vm_run.sh > vm_run.$vm.log 2>&1 < /dev/null & echo started" \
    | grep -q started || { echo "driver-did-not-start" > "$RUN/outcome.$vm"; return 1; }
  # poll for this VM's own VMDONE, bounded by the reaper
  # (SSH, then the bucket: a VM under load drops SSH while its sync loop keeps copying out/)
  local done_by="" misses=0
  # THE POLL FOLLOWS THE VM's OWN LIFE (2026-11-29): it was a fixed 240 x 60 s = 4 h and cut the last waves short
  # while their VMs (MAX_RUN 6 h) were still working. Now it is MAX_RUN plus 30 min (the reaper deletes the VM at
  # MAX_RUN, after which there is nothing left to wait for); POLL_MAX_MIN overrides it.
  local run_min
  case "$MAX_RUN" in *h) run_min=$(( ${MAX_RUN%h} * 60 ));; *m) run_min=${MAX_RUN%m};; *s) run_min=$(( ${MAX_RUN%s} / 60 ));; *) run_min=480;; esac
  for i in $(seq 1 "${POLL_MAX_MIN:-$(( run_min + 30 ))}"); do
    sleep 60
    st=$(SSH "cd ~/snap/out 2>/dev/null && { ls $vm.VMDONE 2>/dev/null; cat $vm.ABORTED 2>/dev/null; }" | tr '\n' ' ')
    case "$st" in *VMDONE*) done_by=ssh; break;; esac
    in_bucket "$vm.VMDONE" && { done_by=gcs; break; }
    # ONE FAILED DESCRIBE IS NOT A VANISHED VM (2026-12-04): a single API/network blip at the same second marked all
    # four VMs of a standing run "vm-vanished" while they kept running. Only three misses in a row count.
    if gcloud compute instances describe "$vm" --zone "$z" --project $PROJECT --format='value(status)' >/dev/null 2>&1; then
      misses=0
    else
      misses=$(( ${misses:-0} + 1 ))
      [ "$misses" -ge 3 ] && { echo "vm-vanished" > "$RUN/outcome.$vm"; return 1; }
    fi
  done
  # VMDONE is DECIDED by SSH OR the bucket; only when NEITHER has it is the VM failed
  if [ -z "$done_by" ]; then
    if SSH "test -f ~/snap/out/$vm.VMDONE && echo done" | grep -q 'done'; then done_by=ssh
    elif in_bucket "$vm.VMDONE"; then done_by=gcs
    else echo "no-VMDONE" > "$RUN/outcome.$vm"; return 1
    fi
  fi
  [ "$done_by" = gcs ] && stage_event "$vm" vmdone_by_gcs 0
  if SSH "test -f ~/snap/out/$vm.ABORTED && echo aborted" | grep -q aborted || in_bucket "$vm.ABORTED"; then
    echo "aborted" > "$RUN/outcome.$vm"; return 1
  fi
  if ! SSH "cd ~/snap && gcloud storage rsync -r -q out $SYNC/out && gcloud storage rsync -r -q ledger $SYNC/ledger && echo synced" \
      | grep -q synced; then
    # the final sync by SSH failed. vm_run.sh writes VMDONE LAST and the VM's own loop keeps syncing out/ AND ledger/,
    # so one more loop period after VMDONE reached the bucket, the bucket holds everything the VM wrote
    sleep $(( ${SYNC_EVERY_S:-120} + 30 ))
    in_bucket "$vm.VMDONE" && in_bucket "$vm.RUN_DONE" \
      || { echo "final-sync-failed" > "$RUN/outcome.$vm"; return 1; }
    stage_event "$vm" final_sync_by_gcs 0
  fi
  echo "ok" > "$RUN/outcome.$vm"
}

log "running $(wc -l < "$RUN/vms.txt" | tr -d ' ') VMs"
for vm in $(cat "$RUN/vms.txt"); do ( push_and_run "$vm" </dev/null; echo $? > "$RUN/rc.$vm" ) & done
wait
# EVERY VM's outcome is READ. A staging abort on one VM leaves its groups short, and that used to log DONE.
for vm in $(cat "$RUN/vms.txt"); do
  rc=$(cat "$RUN/rc.$vm" 2>/dev/null || echo missing)
  outcome=$(cat "$RUN/outcome.$vm" 2>/dev/null || echo missing)
  log "VM $vm: rc=$rc outcome=$outcome"
  [ "$rc" = 0 ] && [ "$outcome" = ok ] || fail "$vm did not finish cleanly (rc=$rc outcome=$outcome)"
done

# ---------------------------------------------------------------- 7. collect, regroup, report on ONE VM
FIRST=$(head -1 "$RUN/vms.txt"); FZ=$(cat "$RUN/zone.$FIRST")
# ONE remote script, not a chained --command string: every step reports its own status into collect.log, so a
# failure here names the step instead of being "the collect/post step failed" with nothing under it (pilot 3).
gcloud compute ssh "$FIRST" --zone "$FZ" --project $PROJECT --command 'bash ~/snap/tools/collect.sh' </dev/null \
  > "$RUN/collect.log" 2>&1
COLLECT_RC=$?
grep '^COLLECT ' "$RUN/collect.log" | while read -r line; do log "$line"; done
[ "$COLLECT_RC" = 0 ] || fail "the collect/post step on $FIRST exited $COLLECT_RC (see collect.log)"
mkdir -p "$RUN/out"
gcloud storage rsync -r -q "$SYNC/out" "$RUN/out" >> "$RUN/launch.log" 2>&1 || fail "could not pull $SYNC/out"
gcloud storage cp -q "$RUN/launch_events.jsonl" "$SYNC/out/launch_events.jsonl" >> "$RUN/launch.log" 2>&1 || log "launch events not copied"

# ---------------------------------------------------------------- 8. read every exit code that matters
POST_RC=$(cat "$RUN/out/post.rc" 2>/dev/null || echo missing)
[ "$POST_RC" = 0 ] || fail "post.py rc=$POST_RC (regroup or report refused; see out/post.log and out/reports/)"
[ -f "$RUN/out/ALLDONE" ] || fail "no ALLDONE marker"
# the UNITS' exit codes: <vm>.<group>-<shard>.rc (post.rc is the post step's, counted on its own above)
UNIT_BAD=$(ls "$RUN/out"/*.rc 2>/dev/null | grep -v '/post\.rc$' | xargs cat 2>/dev/null | grep -vc '^0$' || true)
[ "${UNIT_BAD:-0}" = 0 ] || fail "$UNIT_BAD shard unit(s) exited non-zero (out/*.rc)"
ABORTS=$(ls "$RUN/out"/*.ABORTED 2>/dev/null | wc -l | tr -d ' ')
[ "$ABORTS" = 0 ] || fail "$ABORTS VM(s) aborted staging (out/*.ABORTED)"
log "collected into $RUN/out; post.rc=$POST_RC; failures=$FAILURES"
if [ "$FAILURES" != 0 ]; then
  log "FINISHED WITH $FAILURES FAILURE(S): the wave is NOT a measurement. partial-sync: $SYNC"
  exit 1
fi
log "DONE, every VM and every unit clean. partial-sync prefix: $SYNC"
