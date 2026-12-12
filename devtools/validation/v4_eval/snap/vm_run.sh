#!/bin/bash
# Snapshot v4 runner, ON one VM of several. Reads ~/snap/run.env and ~/snap/vm_plan.json and runs ONLY the
# (group, shard) units that plan gives THIS VM (by $VM_NAME), each as its own container, all concurrently.
#
# One shard set per ARM GROUP, so a shard runs one arm over its files instead of four in sequence (lane B14). Each
# group has its own wave id, its own --n-shards and its own shard plan; regroup.py presents them as one wave per
# split afterwards, which is what report.py reads.
#
# OPS may be EMPTY, which means "the commit's own Budget.ops": --ops is then not passed at all. Passing an empty
# `--ops ` made argparse exit 2 on every unit, and the pilot caught it.
# Writes out/<wave_id>/shard-<i>-of-<n>/ per unit, out/<vm>.<unit>.rc per unit, and out/<vm>.VMDONE at the end.
# Every VM writes into the SAME bucket prefix, so launch.sh collects one tree.
set -u
T=$HOME/snap; source $T/run.env
IMG=meshpipeline-mesh:native
IMAGE_ID=$(sudo docker inspect --format '{{.Id}}' $IMG)
mkdir -p $T/out $T/ledger $T/inputs; chmod 777 $T/out $T/ledger
date -u +%FT%TZ > $T/out/$VM_NAME.STAGE_START

# --- inputs: <sha256>/<basename>, every byte checked against the split's sha256 (v1r's staging, unchanged)
cut -d' ' -f1,2 $T/splits/inputs.txt | xargs -P 16 -n 2 sh -c 'mkdir -p "$0/inputs/$1" && gcloud storage cp -q "$2" "$0/inputs/$1/" >/dev/null 2>&1 || echo "$1 copy-failed"' $T > $T/out/$VM_NAME.stage_errors.txt
for attempt in 1 2 3; do
  failed=$(grep copy-failed $T/out/$VM_NAME.stage_errors.txt 2>/dev/null | cut -d' ' -f1 | sort -u)
  [ -z "$failed" ] && break
  : > $T/out/$VM_NAME.stage_errors.txt
  for sha in $failed; do url=$(grep "^$sha " $T/splits/inputs.txt | cut -d' ' -f2)
    sleep 2; gcloud storage cp -q "$url" "$T/inputs/$sha/" >/dev/null 2>&1 || echo "$sha copy-failed" >> $T/out/$VM_NAME.stage_errors.txt
  done
done
bad=0; n=0
while read -r sha url; do
  n=$((n+1)); f="$T/inputs/$sha/$(basename "$url")"
  got=$(sha256sum "$f" 2>/dev/null | cut -d' ' -f1); [ "$got" = "$sha" ] || { echo "$sha mismatch-or-missing" >> $T/out/$VM_NAME.stage_errors.txt; bad=$((bad+1)); }
done < $T/splits/inputs.txt
chmod -R a+rX $T/inputs
echo "staged=$n bad=$bad" > $T/out/$VM_NAME.STAGE_DONE
if [ "$bad" != 0 ]; then echo "input staging failed: $bad of $n" > $T/out/$VM_NAME.ABORTED; date -u +%FT%TZ > $T/out/$VM_NAME.VMDONE; exit 1; fi

prov() { # wave wave_id n split  (the split's file count prices a normal wave: $5 x files + 20%)
  # NOTE (lane C14): this store is FRESH, so plan_wave's slot claim here is local - it only shapes the provenance.
  # For the held-out wave the DURABLE, once-only claim of model-ledger/slot/held_out/1 is made by launch.sh against
  # the bucket before any VM exists, and the report verifies it (--markers-dir); the content written here is the same.
  sudo docker run --rm -v $T/code:/w:ro -v $T/splits:/eval/splits:ro -w /w -e PYTHONPATH=/w/src $IMG python -c "
import sys,tempfile; sys.path.insert(0,'/w/devtools/validation/v4_eval')
import evalspec as e, json
from meshpipeline.cad.repair_v4.model_ledger import FileMarkerStore
m=FileMarkerStore(tempfile.mkdtemp())
nf=len(json.load(open('/eval/splits/$4.json'))['files'])
print(json.dumps(e.plan_wave(e.wave('$1'),wave_id='$2',n_shards=$3,markers=m,n_files=nf).provenance(),sort_keys=True))" 2>/dev/null
}

run_unit() { # group shard n split wave arms cap wave_type split_name
  local group=$1 shard=$2 n=$3 split=$4 wave=$5 arms=$6 cap=$7 wtype=${8:-normal} sname=${9:-$4}
  local wid="snap-$LABEL-$group-$TS"
  local name="$VM_NAME.$group-$shard"
  local P; P=$(prov $wave $wid $n $split)
  local out=$T/out/$wid/shard-${shard}-of-${n}; mkdir -p $out; chmod 777 $out
  date -u +%FT%TZ > $T/out/$name.start
  # CRS v5 EVENT LOG: every unit streams repair_v5/events.py lines to <shard out>/events.jsonl (synced to the bucket
  # with rows by the launcher's sync loop) AND to stdout, which the gcplogs driver ships to Cloud Logging labelled by
  # run/shard/vm (query: devtools/validation/v4_eval/RUNBOOK.md "Event log"). `docker run` attached still writes the
  # unit's .log: attach does not go through the log driver.
  echo "{\"ts\":\"$(date -u +%FT%TZ)\",\"event\":\"unit_limits\",\"vm\":\"$VM_NAME\",\"unit\":\"$group-$shard\",\"mem_limit_mb\":$MEM_LIMIT_MB,\"mem_total_mb\":$MEM_TOTAL_MB,\"units_on_vm\":$N_UNITS}" >> $T/out/$VM_NAME.limits.jsonl
  # --memory: the unit's OWN cgroup ceiling. A file that balloons (step_001 of 00608593... reached 11.6 GB in both arms)
  # is OOM-killed INSIDE its container - the kernel line then names docker-<id>.scope, i.e. this unit, and its file
  # comes from the unit's events - instead of a global OOM that takes the VM's other units and sshd with it.
  # --memory-swap equal: no swap on top of the limit.
  sudo docker run --rm --name snap-$group-$shard --memory=${MEM_LIMIT_MB}m --memory-swap=${MEM_LIMIT_MB}m \
    -v $T/code:/w:ro -v $T/splits:/eval/splits:ro \
    -v $T/inputs:/eval/inputs:ro -v $out:/eval/out -v $T/ledger:/eval/ledger -w /w -e PYTHONPATH=/w/src \
    -e CRS_V4_PANEL_THREADS=${PANEL_THREADS:-1} \
    -e CRS_V5_EVENT_LOG=/eval/out/events.jsonl -e CRS_V5_RUN_ID=$wid -e CRS_V5_SHARD=$group-$shard/$n \
    -e CRS_V5_VM=$VM_NAME -e CRS_V5_COMMIT=$COMMIT \
    --label crs_run_id=$wid --label crs_shard=$group-$shard --label crs_vm=$VM_NAME \
    --log-driver=gcplogs --log-opt labels=crs_run_id,crs_shard,crs_vm --log-opt gcp-log-cmd=false \
    --env-file $T/secret.env $IMG \
    python devtools/validation/v4_eval/run_arm.py \
    --mode arms --arms "$arms" --h-mm auto ${OPS:+--ops $OPS} --workers ${WORKERS:-1} --cache-uri $CACHE --commit $COMMIT \
    --image $IMAGE_ID --machine-type $MACHINE --wave $wave --split $sname \
    --split-file /eval/splits/$split.json --shard-plan /eval/splits/plan_$group.json --shard ${shard}/${n} \
    --inputs /eval/inputs --out /eval/out --plan-provenance "$P" --route $ROUTE --wave-id $wid \
    --wave-type $wtype --n-shards $n --ledger-path /eval/ledger/$wid-s$shard.jsonl --marker-bucket $BUCKET \
    --model-usd-cap $cap --file-usd-cap $FILE_USD_CAP ${FILE_TIMEOUT_S:+--file-timeout-s $FILE_TIMEOUT_S} \
    ${SEARCH_WALL_S:+--search-wall-s $SEARCH_WALL_S} > $T/out/$name.log 2>&1
  echo $? > $T/out/$name.rc; date -u +%FT%TZ > $T/out/$name.end
}

unit_with_retry() { # same args: one retry when the shard refused BEFORE any file (exit 6: no key, route probe)
  local group=$1 shard=$2
  run_unit "$@"
  if [ "$(cat $T/out/$VM_NAME.$group-$shard.rc)" = 6 ]; then
    mkdir -p $T/out/attempt1
    for x in log rc start end; do cp $T/out/$VM_NAME.$group-$shard.$x $T/out/attempt1/ 2>/dev/null; done
    rm -f $T/out/snap-$LABEL-$group-$TS/shard-$shard-of-$3/PROVENANCE.json
    echo "$VM_NAME.$group-$shard" >> $T/out/RETRIED
    run_unit "$@"
  fi
}

date -u +%FT%TZ > $T/out/$VM_NAME.LAUNCHED
# PACKING PILOT evidence (owner directive): every 15 s, load per core, memory and running containers; at the end the
# kernel's OOM kills and every unit that exited 137 (SIGKILL: the OOM killer's signature for a docker run)
( printf 'utc\tnproc\tload1\tload_per_core\tmem_used_mb\tmem_avail_mb\tcontainers\n'
  while [ ! -f $T/out/$VM_NAME.RUN_DONE ]; do
    read l1 _ < /proc/loadavg; np=$(nproc); set -- $(free -m | awk '/^Mem:/{print $3, $7}')
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$(date -u +%H:%M:%S)" "$np" "$l1" "$(awk -v a=$l1 -v b=$np 'BEGIN{printf "%.2f", a/b}')" "$1" "$2" "$(sudo docker ps -q | wc -l)"
    # OOM kills as events, attributed to the unit's container (a --rm container is named from this running map)
    sudo docker ps -a --no-trunc --format '{{.ID}} {{.Names}}' >> $T/containers.map 2>/dev/null
    sudo dmesg --time-format iso 2>/dev/null | python3 -I $T/tools/oom_scrape.py --vm $VM_NAME --containers $T/containers.map --limits $T/out/$VM_NAME.mem_limit \
      > $T/out/$VM_NAME.oom_events.jsonl.tmp 2>/dev/null && mv $T/out/$VM_NAME.oom_events.jsonl.tmp $T/out/$VM_NAME.oom_events.jsonl
    sleep 15
  done ) > $T/out/$VM_NAME.sysmon.tsv 2>/dev/null &
SAMPLER=$!   # NOT waited on below: a bare `wait` on it deadlocked the VM (it stops on RUN_DONE, written after the wait)
# the units for THIS VM, one line each: group shard n split wave arms cap
python3 -I -c "
import json,sys
plan=json.load(open('$T/vm_plan.json'))
vm=next((v for v in plan['vms'] if v['name']=='$VM_NAME'), None)
if vm is None: sys.exit('no units for $VM_NAME in vm_plan.json')
for u in vm['units']:
    # cents ROUNDED DOWN: rounded to nearest, a 4.1667 slice became --model-usd-cap 4.17 and the ledger refused it
    # (nrm-202611290944 dev_v5-10, exit 4 before any file)
    print(u['group'], u['shard'], u['n'], u['split'], u['wave'], ','.join(u['arms']), f\"{int(u['cap_usd'] * 100) / 100:.2f}\",
          u.get('wave_type', 'normal'), u.get('split_name', u['split']))
" > $T/units.txt || { echo "no units" > $T/out/$VM_NAME.ABORTED; date -u +%FT%TZ > $T/out/$VM_NAME.VMDONE; exit 1; }
# THIS VM's machine type (e.g. n2d-standard-64) into every unit's PROVENANCE (run_arm --machine-type), not run.env's
# 'multi': the families differ in speed, so a wall is read against the machine it ran on
MACHINE=$(python3 -I -c "
import json
print(next(v for v in json.load(open('$T/vm_plan.json'))['vms'] if v['name']=='$VM_NAME')['machine'])" 2>/dev/null || echo "$MACHINE")
echo "machine=$MACHINE" > $T/out/$VM_NAME.machine
# PER-UNIT MEMORY LIMIT from THIS VM's RAM: (MemTotal - MEM_RESERVE_MB for the OS, docker, sshd and the sync loop) /
# units here. Logged per VM (out/<vm>.mem_limit) and per unit (out/<vm>.limits.jsonl, beside its OOM events).
N_UNITS=$(grep -c . $T/units.txt)
MEM_TOTAL_MB=$(awk '/^MemTotal:/{print int($2/1024)}' /proc/meminfo)
MEM_LIMIT_MB=$(( (MEM_TOTAL_MB - ${MEM_RESERVE_MB:-3072}) / (N_UNITS > 0 ? N_UNITS : 1) ))
[ "$MEM_LIMIT_MB" -ge 1024 ] || MEM_LIMIT_MB=1024
echo "mem_total_mb=$MEM_TOTAL_MB reserve_mb=${MEM_RESERVE_MB:-3072} units=$N_UNITS mem_limit_mb_per_unit=$MEM_LIMIT_MB nproc=$(nproc)" \
  | tee $T/out/$VM_NAME.mem_limit
while read -r group shard n split wave arms cap wtype sname; do
  unit_with_retry "$group" "$shard" "$n" "$split" "$wave" "$arms" "$cap" "$wtype" "$sname" &
  UNIT_PIDS="${UNIT_PIDS:-} $!"
done < $T/units.txt
wait $UNIT_PIDS          # the units only (the sampler is stopped right after)
kill $SAMPLER 2>/dev/null
date -u +%FT%TZ > $T/out/$VM_NAME.RUN_DONE
sudo dmesg -T 2>/dev/null | grep -i -E 'out of memory|oom-kill|killed process' > $T/out/$VM_NAME.oom.txt
grep -l '^137$' $T/out/$VM_NAME.*.rc 2>/dev/null > $T/out/$VM_NAME.rc137.txt
# memcg = contained by a unit's --memory limit (the unit is named); global = the VM ran out (what the limit prevents)
echo "oom_kernel_lines=$(wc -l < $T/out/$VM_NAME.oom.txt) units_exit_137=$(wc -l < $T/out/$VM_NAME.rc137.txt)" \
  "oom_kills_memcg=$(sudo dmesg 2>/dev/null | grep -c 'oom-kill:constraint=CONSTRAINT_MEMCG')" \
  "oom_kills_global=$(sudo dmesg 2>/dev/null | grep 'oom-kill:' | grep -vc 'constraint=CONSTRAINT_MEMCG')" \
  "mem_limit_mb_per_unit=$MEM_LIMIT_MB" > $T/out/$VM_NAME.pack_summary
shred -u $T/secret.env 2>/dev/null; ls $T/secret.env >/dev/null 2>&1 && echo present > $T/out/$VM_NAME.SECRET_STILL_THERE
date -u +%FT%TZ > $T/out/$VM_NAME.VMDONE

# ---------------------------------------------------------------------------------------------------------------------
# SELF-DELETE (2026-12-05): a finished VM must not wait for the launcher to delete it. On 5 Dec the launcher's collect
# step failed (the controller's network dropped) and 22 finished VMs (1,232 vCPU) sat idle ~4 h until MAX_RUN reaped
# them: ~4,900 vCPU-hours for nothing. Now, after its own final sync:
#   * every VM but the plan's FIRST deletes itself SELF_DELETE_GRACE_MIN (20) after its VMDONE - collect reads the
#     bucket, never these VMs;
#   * the FIRST VM (collect/regroup run ON it) waits until every VM's VMDONE is in the bucket, then
#     COLLECT_GRACE_MIN (60) more for the launcher's collect, then deletes itself.
# SELF_DELETE=0 in run.env turns it off (a debugging session that wants to ssh in afterwards).
if [ "${SELF_DELETE:-1}" != 0 ]; then
  nohup setsid bash -c '
    T=$HOME/snap; source $T/run.env
    gcloud storage rsync -r -q $T/out $SYNC/out >/dev/null 2>&1
    [ -d $T/ledger ] && gcloud storage rsync -r -q $T/ledger $SYNC/ledger >/dev/null 2>&1
    FIRST=$(python3 -I -c "import json; print(json.load(open(\"$T/vm_plan.json\"))[\"vms\"][0][\"name\"])")
    ALL=$(python3 -I -c "import json; print(\" \".join(v[\"name\"] for v in json.load(open(\"$T/vm_plan.json\"))[\"vms\"]))")
    if [ "$VM_NAME" = "$FIRST" ]; then
      while :; do
        missing=0; for v in $ALL; do gcloud storage ls "$SYNC/out/$v.VMDONE" >/dev/null 2>&1 || missing=1; done
        [ $missing = 0 ] && break; sleep 300
      done
      sleep $(( ${COLLECT_GRACE_MIN:-60} * 60 ))
    else
      sleep $(( ${SELF_DELETE_GRACE_MIN:-20} * 60 ))
    fi
    MD=http://metadata.google.internal/computeMetadata/v1/instance
    ZONE=$(curl -s -H "Metadata-Flavor: Google" $MD/zone | awk -F/ "{print \$NF}")
    date -u +%FT%TZ | gcloud storage cp - "$SYNC/out/$VM_NAME.SELF_DELETED" >/dev/null 2>&1
    gcloud compute instances delete "$VM_NAME" --zone "$ZONE" --quiet
  ' > $T/self_delete.log 2>&1 < /dev/null &
fi
