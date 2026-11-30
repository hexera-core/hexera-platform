#!/usr/bin/env python3
"""ONE command for a paired CRS v5 subset run: REF against BASE, both v5, on one bucket's files, about an hour.

    make crs-subset SUBSET=low_quality REF=my-branch BASE=origin/main
    python devtools/validation/v4_eval/crs_subset.py --subset low_quality --ref my-branch --base origin/main
    python devtools/validation/v4_eval/crs_subset.py --list
    python devtools/validation/v4_eval/crs_subset.py --compare <run dir>      # re-print a finished run's table

What it does (RUNBOOK.md, "Fast loop"):
  1. reads the subset (subsets/index.json: a dev split and its clean control) and the walls the subset recorded;
  2. sizes the VMs: every dev file is its own shard, so the run takes about as long as its slowest file plus ~10 min
     of boot and collect. It reads the LIVE C2D quota of each candidate region and gives REF and BASE disjoint
     slices of it, so the two sides run at the same time on the same machine type;
  3. launches both sides with the versioned snap launcher (snap/launch.sh, profile snap/profiles/subset.env): the
     shared verdict cache, the commit's own budgets, VMs named dev-crsv5-sub-*, deleted on the way out;
  4. waits for both, then prints the honest-metric table (subset_compare.py) and writes it beside the runs.

Exit status: 0 when both sides finished clean and the table was printed; 1 when a side failed (the table is still
printed from whatever rows exist, marked as NOT a measurement); 2 on a refusal before any VM.
"""
from __future__ import annotations

import argparse
import json
import os
import secrets
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAP = HERE / "snap"
SUBSETS = HERE / "subsets"
REPO = HERE.parents[2]
PROJECT = "hexera-dev"
PROFILE = SNAP / "profiles" / "subset.env"
#: Regions and the zones that OFFER c2d-standard-56 (`gcloud compute machine-types list --filter=name=c2d-standard-56`,
#: 2026-11-30; us-south1 and us-east5 have C2D quota but no c2d machines), in order of preference. northamerica-* would
#: make a VM name over 63 characters. The europe-* regions come LAST: every fix agent's runs share the US C2D quota
#: (~700 vCPU), and two sides of a 30-file subset ask for ~360 of it. Europe adds 500 vCPU of the same machine type;
#: the bucket and the image registry are in us-central1, which costs a minute of image pull and slower verdict-cache
#: gets there, so a side lands in Europe only when the US cannot hold it (the table prints each side's regions).
REGION_ZONES: tuple[tuple[str, str], ...] = (
    ("us-west1", "us-west1-a,us-west1-b,us-west1-c"),
    ("us-west4", "us-west4-a,us-west4-b,us-west4-c"),
    ("us-west2", "us-west2-a,us-west2-c"),
    ("us-east4", "us-east4-a,us-east4-b,us-east4-c"),
    ("us-central1", "us-central1-b,us-central1-a,us-central1-c,us-central1-f"),
    ("us-east1", "us-east1-b,us-east1-c,us-east1-d"),
    ("us-west3", "us-west3-c"),
    ("europe-west4", "europe-west4-a,europe-west4-b,europe-west4-c"),
    ("europe-west1", "europe-west1-b,europe-west1-c,europe-west1-d"),
    ("europe-west2", "europe-west2-a,europe-west2-b,europe-west2-c"),
    ("europe-west3", "europe-west3-a,europe-west3-b,europe-west3-c"),
    ("europe-central2", "europe-central2-a,europe-central2-b"),
)
#: minutes of boot, image pull, staging and collect on top of the slowest file (measured on the waves: ~5 to 9 min)
OVERHEAD_MIN = 12.0
#: launches per side when a region has no capacity (each try excludes the regions that refused)
MAX_TRIES = 4
#: minutes a side waits for free quota (other runs finishing) before it refuses; polled every QUOTA_POLL_S
QUOTA_WAIT_MIN = float(os.environ.get("CRS_SUBSET_QUOTA_WAIT_MIN", "60"))
QUOTA_POLL_S = 120


def profile_value(key: str) -> str:
    for line in PROFILE.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit(f"{PROFILE} sets no {key}")


def _prep():
    """The launcher's own sizing rules (slots per VM, the c2d ladder), imported, not copied."""
    sys.path.insert(0, str(SNAP))
    import prep  # noqa: PLC0415 - the snap dir is not a package

    return prep


def load_index() -> dict[str, dict]:
    return json.loads((SUBSETS / "index.json").read_text())["subsets"]


def subset_paths(name: str) -> tuple[Path, Path]:
    idx = load_index()
    if name not in idx:
        raise SystemExit(f"no subset {name!r}; have: {', '.join(sorted(idx))}")
    if not idx[name]["dev"]:
        raise SystemExit(f"subset {name!r} is a clean control only; it rides along with every bucket subset")
    return SUBSETS / idx[name]["dev"], SUBSETS / idx[name]["clean"]


def prior_walls(dev: Path, clean: Path, out: Path) -> dict[str, float]:
    """The walls the subset manifests recorded, as prep.py's --prior-walls file. Returns sha256 -> v5 seconds."""
    walls: dict[str, float] = {}
    for f in (dev, clean):
        for sha, note in json.loads(f.read_text()).get("notes", {}).items():
            if note.get("prior_wall_s", {}).get("v5") is not None:
                walls[sha] = float(note["prior_wall_s"]["v5"])
    out.write_text(json.dumps({"walls": {s: {"v5": w} for s, w in sorted(walls.items())}}, indent=1) + "\n")
    return walls


def free_quota(region: str) -> int:
    """min(C2D_CPUS, CPUS) free in the region, live; 0 when it cannot be read."""
    try:
        raw = subprocess.run(["gcloud", "compute", "regions", "describe", region, "--project", PROJECT,
                              "--format=json"], capture_output=True, text=True, timeout=60, check=True).stdout
        q = {x["metric"]: x for x in json.loads(raw)["quotas"]}
        return int(min(q["C2D_CPUS"]["limit"] - q["C2D_CPUS"]["usage"], q["CPUS"]["limit"] - q["CPUS"]["usage"]))
    except (subprocess.SubprocessError, KeyError, ValueError, OSError):
        return 0


def free_quotas(exclude: set[str] | frozenset[str] = frozenset(), taken: dict[str, int] | None = None) -> dict[str, int]:
    """free_quota of every REGION_ZONES region at once, minus `taken`; 0 for an excluded region."""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    regions = [r for r, _ in REGION_ZONES]
    with ThreadPoolExecutor(len(regions)) as pool:
        live = dict(zip(regions, pool.map(free_quota, regions), strict=True))
    return {r: (0 if r in exclude else live[r] - (taken or {}).get(r, 0)) for r in regions}


def allocate(units: int, free: dict[str, int], slots_of) -> list[tuple[str, int, list[int]]]:
    """(region, vCPU, machine sizes) covering `units` shard slots from the free quota, largest machines first and the
    smallest machine that covers what is left last. The sizes come out non-increasing, so prep.vms_for, which fills a
    region's vCPU largest-first, rebuilds exactly these machines from the vCPU figure. Decrements `free`."""
    prep = _prep()
    ladder = sorted(prep.C2D_LADDER, reverse=True)

    def fill(room: int, need: int) -> tuple[list[int], int]:
        sizes: list[int] = []
        while need > 0:
            fits = [s for s in ladder if s <= room and slots_of(s) > 0]
            if not fits:
                break
            cover = [s for s in sorted(fits) if slots_of(s) >= need]
            size = cover[0] if cover else fits[0]
            if sizes and size > sizes[-1]:
                size = sizes[-1]
            sizes.append(size)
            room -= size
            need -= slots_of(size)
        return sizes, need

    # ONE region when one can hold the whole side (fewest VMs, one image pull region), the tightest fit first
    whole = [(r.startswith("europe-"), sum(s), i, r) for i, (r, _) in enumerate(REGION_ZONES)
             for s, n in [fill(free.get(r, 0), units)] if n <= 0]
    order = [min(whole)[3]] if whole else [r for r, _ in REGION_ZONES]
    out = []
    left = units
    for region in order:
        if left <= 0:
            break
        sizes, left = fill(free.get(region, 0), left)
        if sizes:
            out.append((region, sum(sizes), sizes))
            free[region] = free.get(region, 0) - sum(sizes)
    if left > 0:
        raise SystemExit(f"REFUSED: the free C2D quota covers {units - left} of {units} shard slots for this side "
                         f"(free now: {free}). Wait for other runs to finish or pass --regions.")
    return out


def allocate_waiting(units: int, slots_of, exclude: set[str], taken: dict[str, int] | None = None,
                     wait_min: float = QUOTA_WAIT_MIN, abort=lambda: "") -> list[tuple[str, int, list[int]]]:
    """allocate() on the live quota (minus `exclude` and the vCPU in `taken`, which the other side was just given),
    re-reading it every QUOTA_POLL_S until it fits or `wait_min` has passed. Six fix agents share the quota: a run
    that waits twenty minutes for another to finish beats one that refuses and is relaunched by hand. `abort()`
    returning a reason (the other side of the pair failed) ends the wait at once: half a pair measures nothing."""
    deadline = time.time() + wait_min * 60.0
    while True:
        free = free_quotas(exclude, taken)
        try:
            return allocate(units, free, slots_of)
        except SystemExit as exc:
            if time.time() >= deadline:
                raise
            print(f"waiting for quota ({exc}); next look in {QUOTA_POLL_S} s", flush=True)
            end = time.time() + QUOTA_POLL_S
            while True:
                why = abort()
                if why:
                    raise SystemExit(f"stopped waiting for quota: {why}") from exc
                if time.time() >= end:
                    break
                time.sleep(min(5.0, max(0.0, end - time.time())))


def spec_vcpu(spec: str) -> dict[str, int]:
    """The vCPU per region a REGIONS spec (<region>:<vcpu>:<zones> ...) asks for."""
    out: dict[str, int] = {}
    for part in spec.split():
        region, vcpu = part.split(":")[:2]
        out[region] = out.get(region, 0) + int(vcpu)
    return out


def regions_spec(alloc: list[tuple[str, int, list[int]]]) -> str:
    zones = dict(REGION_ZONES)
    return " ".join(f"{r}:{v}:{zones[r]}" for r, v, _ in alloc)


def resolve(ref: str) -> str:
    return subprocess.run(["git", "-C", str(REPO), "rev-parse", "--verify", f"{ref}^{{commit}}"], capture_output=True,
                          text=True, check=True).stdout.strip()


def launch(side: str, commit: str, label: str, run_dir: Path, dev: Path, clean: Path, walls: Path, regions: str,
           total_usd: float, dry: bool) -> subprocess.Popen:
    env = dict(os.environ, LABEL=label, RUN_DIR=str(run_dir), DEV_SPLIT=str(dev), CLEAN_SPLIT=str(clean),
               PRIOR_WALLS=str(walls), REGIONS=regions, TOTAL_USD=f"{total_usd:.2f}")
    run_dir.parent.mkdir(parents=True, exist_ok=True)
    log = open(run_dir.parent / f"{side}.launch.out", "w")  # noqa: SIM115 - held open for the child's life
    cmd = ["bash", str(SNAP / "launch.sh"), commit, str(PROFILE)] + (["--dry-run"] if dry else [])
    return subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, cwd=str(REPO))


def table(base_dir: Path, meta: dict) -> tuple[str, int]:
    sys.path.insert(0, str(HERE))
    import subset_compare  # noqa: PLC0415

    ref_out = Path(meta.get("ref_dir", base_dir / "ref")) / "out"
    base_out = Path(meta.get("base_dir", base_dir / "base")) / "out"
    title = (f"CRS v5 subset `{meta['subset']}`: REF {meta['ref'][:9]} ({meta['ref_arg']}) vs BASE "
             f"{meta['base'][:9]} ({meta['base_arg']})")
    md, body = subset_compare.compare(subset_compare.Side("REF", ref_out, "v5"),
                                      subset_compare.Side("BASE", base_out, "v5"),
                                      Path(meta["dev_split"]), Path(meta["clean_split"]), title)
    wall = meta.get("wall_min")
    head = []
    if not meta.get("clean_finish", False):
        head.append("**NOT A MEASUREMENT: a side did not finish cleanly** "
                    f"(REF rc={meta.get('ref_rc')}, BASE rc={meta.get('base_rc')}; see {base_dir}/*.launch.out)\n")
    if wall is not None:
        head.append(f"Wall time {wall:.0f} min (launch to table). Runs: {base_dir}\n")
    md = md.replace("\n\n", "\n\n" + "".join(h + "\n" for h in head), 1) if head else md
    (base_dir / "table.md").write_text(md)
    (base_dir / "table.json").write_text(json.dumps(body, indent=1, sort_keys=True, default=str) + "\n")
    return md, 0


def main(argv: list[str] | None = None) -> int:  # noqa: PLR0915 - one linear script
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--subset")
    p.add_argument("--ref", default="HEAD")
    p.add_argument("--base", default="origin/main")
    p.add_argument("--list", action="store_true")
    p.add_argument("--compare", type=Path, default=None, help="re-print the table of a finished run directory")
    p.add_argument("--regions-ref", default="", help="override REF's REGIONS spec (<region>:<vcpu>:<zones> ...)")
    p.add_argument("--regions-base", default="", help="override BASE's REGIONS spec")
    p.add_argument("--runs", type=Path, default=Path(os.environ.get("SNAP_RUNS", Path.home() / "archductor/snap-runs")))
    p.add_argument("--dry-run", action="store_true", help="plan both sides (prep, quota, image, key) and stop")
    p.add_argument("--pick-units", type=int, default=0, help="print a REGIONS spec for N shard slots and exit")
    a = p.parse_args(argv)

    if a.pick_units:
        # nightly_wave.sh: a REGIONS spec for N shard slots of the subset profile's shape, from the live quota
        prep = _prep()
        thr = prep.unit_threads(int(profile_value("PANEL_THREADS")), int(profile_value("WORKERS")))
        vps_, lf_ = float(profile_value("VCPU_PER_SHARD")), float(profile_value("LOAD_FACTOR"))
        free_ = free_quotas()
        print(regions_spec(allocate(a.pick_units, free_, lambda s: prep.slots_for(s, vps_, thr, lf_))))
        return 0
    if a.list:
        for k, v in sorted(load_index().items()):
            print(f"{k:24s} {v['files']:3d} files  dev={v['dev']} clean={v['clean']}")
        return 0
    if a.compare:
        meta = json.loads((a.compare / "meta.json").read_text())
        md, rc = table(a.compare, meta)
        print(md)
        return rc
    if not a.subset:
        p.error("--subset is required (see --list)")

    dev, clean = subset_paths(a.subset)
    ref, base = resolve(a.ref), resolve(a.base)
    ts = datetime.now(UTC).strftime("%Y%m%d%H%M")
    tag = secrets.token_hex(2)
    short = "".join(w[:3] for w in a.subset.split("_"))[:9]
    base_dir = a.runs / f"subset-{a.subset}-{ts}-{tag}"
    base_dir.mkdir(parents=True, exist_ok=True)
    walls = prior_walls(dev, clean, base_dir / "prior_walls.json")
    n_dev = len(json.loads(dev.read_text())["files"])
    n_clean = len(json.loads(clean.read_text())["files"])
    units = n_dev + 1  # one shard per dev file; the clean control is one short shard

    prep = _prep()
    threads = prep.unit_threads(int(profile_value("PANEL_THREADS")), int(profile_value("WORKERS")))
    vps, lf = float(profile_value("VCPU_PER_SHARD")), float(profile_value("LOAD_FACTOR"))
    def slots_of(size: int) -> int:
        return prep.slots_for(size, vps, threads, lf)
    if a.regions_ref and a.regions_base:
        spec_ref, spec_base = a.regions_ref, a.regions_base
    else:
        print(f"free C2D vCPU per region: {free_quotas()}")
        # the side picked second is given the free quota minus what the first side holds, fixed or picked
        spec_ref = a.regions_ref or regions_spec(allocate_waiting(units, slots_of, set(), spec_vcpu(a.regions_base)))
        spec_base = a.regions_base or regions_spec(allocate_waiting(units, slots_of, set(), spec_vcpu(spec_ref)))
    total_usd = n_dev * float(profile_value("FILE_USD_CAP")) + 2.5
    slowest = max((walls.get(f["sha256"], 1800.0) for f in json.loads(dev.read_text())["files"]), default=0.0)
    meta = {"subset": a.subset, "ref_arg": a.ref, "base_arg": a.base, "ref": ref, "base": base, "ts": ts, "tag": tag,
            "dev_split": str(dev), "clean_split": str(clean), "dev_files": n_dev, "clean_files": n_clean,
            "units_per_side": units, "regions_ref": spec_ref, "regions_base": spec_base, "total_usd_per_side": total_usd,
            "projected_min": round(slowest / 60.0 + OVERHEAD_MIN), "dry_run": a.dry_run}
    (base_dir / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(f"subset {a.subset}: {n_dev} dev + {n_clean} clean files; REF {ref[:9]} vs BASE {base[:9]}")
    print(f"  REF  regions {spec_ref}\n  BASE regions {spec_base}")
    print(f"  projected ~{meta['projected_min']} min (slowest file {slowest / 60:.0f} min + ~{OVERHEAD_MIN:.0f} min "
          f"boot/collect); runs in {base_dir}")

    t0 = time.time()
    sides = {"ref": {"commit": ref, "spec": spec_ref, "try": 1, "fixed": bool(a.regions_ref)},
             "base": {"commit": base, "spec": spec_base, "try": 1, "fixed": bool(a.regions_base)}}
    bad_regions: set[str] = set()

    def start(side: str) -> subprocess.Popen:
        s = sides[side]
        name = side if s["try"] == 1 else f"{side}-try{s['try']}"
        s["dir"] = base_dir / name
        meta[f"{side}_dir"], meta[f"regions_{side}"] = str(s["dir"]), s["spec"]
        return launch(name, s["commit"], f"s{short}-{side[0]}{tag}{s['try']}", s["dir"], dev, clean,
                      base_dir / "prior_walls.json", s["spec"], total_usd, a.dry_run)

    procs = {k: start(k) for k in sides}
    # A side refused for CAPACITY before it ran anything (no zone had the machine, the quota moved since it was read) is
    # relaunched in other regions, up to MAX_TRIES. Any other failure stops the other side: half a pair measures
    # nothing, and its VMs cost wall-clock and quota. TERM is what launch.sh traps to delete its VMs.
    rcs: dict[str, int] = {}
    while len(rcs) < len(procs):
        for k in list(procs):
            v = procs[k]
            if k in rcs or v.poll() is None:
                continue
            out = Path(f"{sides[k]['dir']}.launch.out").read_text()
            capacity = "capacity for" in out or "QUOTA REFUSED" in out
            if v.returncode != 0 and capacity and not sides[k]["fixed"] and sides[k]["try"] < MAX_TRIES:
                bad_regions.update(x.split(":")[0] for x in sides[k]["spec"].split())
                def other_failed(k: str = k) -> str:
                    return next((f"{o} exited {w.poll()}" for o, w in procs.items()
                                 if o != k and w.poll() not in (None, 0)), "")

                try:
                    sides[k]["spec"] = regions_spec(allocate_waiting(units, slots_of, bad_regions,
                                                                     abort=other_failed))
                except SystemExit as exc:
                    print(f"{k}: no region left to retry in ({exc})")
                else:
                    sides[k]["try"] += 1
                    print(f"{k}: no capacity in {sorted(bad_regions)}; retry {sides[k]['try']} in {sides[k]['spec']}")
                    procs[k] = start(k)
                    continue
            rcs[k] = v.returncode
            if v.returncode != 0:
                for other, w in procs.items():
                    if other not in rcs and w.poll() is None:
                        print(f"{k} exited {v.returncode}: stopping {other} (its VMs are deleted on the way out)")
                        w.terminate()
        time.sleep(5)
    meta.update(ref_rc=rcs["ref"], base_rc=rcs["base"], wall_min=(time.time() - t0) / 60.0,
                clean_finish=rcs["ref"] == 0 and rcs["base"] == 0)
    (base_dir / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    for side in ("ref", "base"):
        tail = Path(f"{sides[side]['dir']}.launch.out").read_text().splitlines()[-4:]
        print(f"[{side} rc={rcs[side]}] " + " | ".join(tail))
    if a.dry_run:
        return 0 if meta["clean_finish"] else 2
    md, _ = table(base_dir, meta)
    print(md)
    return 0 if meta["clean_finish"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
