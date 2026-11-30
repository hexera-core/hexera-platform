#!/usr/bin/env python3
"""Kernel OOM kills on a snapshot VM, as CRS v5 events (one JSON line each), attributed to the unit's container.

    sudo dmesg --time-format iso | python3 -I oom_scrape.py --vm NAME --containers MAP > out/NAME.oom_events.jsonl

MAP holds `<full container id> <container name>` lines (vm_run.sh appends `docker ps -a` to it every sample, so a
`--rm` container that has exited is still named). Step 13 saw 20 kernel OOM kills and no unit exit 137: the OOM killer
took pool workers and mesher children, never a unit's main process, so only the container id in the kill line says
which unit (and, with the unit's events, which file) it was. The query tool joins them (`events_query.py killed`).
"""

from __future__ import annotations

import argparse
import json
import re
import sys

KILL = re.compile(r"oom-kill:.*?task=([^,]+),pid=(\d+)")
MEMCG = re.compile(r"task_memcg=\S*?docker-([0-9a-f]{64})\.scope")
KILLED = re.compile(r"Killed process (\d+) \(([^)]*)\).*?anon-rss:(\d+)kB")
CONSTRAINT = re.compile(r"oom-kill:constraint=(CONSTRAINT_[A-Z_]+)")
TS = re.compile(r"^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[^ ]*)")


def parse(lines: list[str], names: dict[str, str], vm: str, mem_limit_mb: int | None = None) -> list[dict]:
    out: list[dict] = []
    pending: dict[str, dict] = {}
    for line in lines:
        ts = (TS.match(line) or [None, ""])[1]
        m = KILL.search(line)
        if m:
            cg = MEMCG.search(line)
            cid, task, pid = (cg.group(1) if cg else None), m.group(1), m.group(2)
            name = names.get(cid or "", "")
            ev = {"ts": ts, "event": "oom_kill", "severity": "CRITICAL", "vm": vm, "container_id": cid,
                  "container": name, "unit": name.removeprefix("snap-") or None, "task": task, "host_pid": int(pid)}
            c = CONSTRAINT.search(line)
            # memcg: the kill was inside one unit's --memory limit (contained); global: the VM itself ran out
            ev["scope"] = "memcg" if c and c.group(1) == "CONSTRAINT_MEMCG" else "global"
            if mem_limit_mb is not None:
                ev["mem_limit_mb"] = mem_limit_mb
            pending[pid] = ev
            out.append(ev)
            continue
        k = KILLED.search(line)
        if k and k.group(1) in pending:
            pending.pop(k.group(1))["anon_rss_mb"] = round(int(k.group(3)) / 1024, 1)
    return out


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--vm", required=True)
    p.add_argument("--containers", default="")
    p.add_argument("--limits", default="", help="vm_run.sh's out/<vm>.mem_limit (mem_limit_mb_per_unit=N)")
    a = p.parse_args()
    limit = None
    if a.limits:
        try:
            m = re.search(r"mem_limit_mb_per_unit=(\d+)", open(a.limits, encoding="utf-8").read())
            limit = int(m.group(1)) if m else None
        except OSError:
            pass
    names: dict[str, str] = {}
    if a.containers:
        try:
            with open(a.containers, encoding="utf-8") as fh:
                for row in fh:
                    parts = row.split()
                    if len(parts) >= 2:
                        names[parts[0]] = parts[1]
        except OSError:
            pass
    for ev in parse(sys.stdin.read().splitlines(), names, a.vm, limit):
        print(json.dumps(ev, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
