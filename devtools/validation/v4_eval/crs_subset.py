#!/usr/bin/env python3
"""ONE command for a paired CRS v5 subset run: REF against BASE, both v5, on one bucket's files, about an hour.

    make crs-subset SUBSET=low_quality REF=my-branch BASE=origin/main
    python devtools/validation/v4_eval/crs_subset.py --subset low_quality --ref my-branch --base origin/main
    python devtools/validation/v4_eval/crs_subset.py --subset smoke --families n2d     # only these families, in order
    python devtools/validation/v4_eval/crs_subset.py --list
    python devtools/validation/v4_eval/crs_subset.py --compare <run dir>      # re-print a finished run's table

What it does (RUNBOOK.md, "Fast loop"):
  1. reads the subset (subsets/index.json: a dev split and its clean control) and the walls the subset recorded;
  2. sizes the VMs: every dev file is its own shard, so the run takes about as long as its slowest file plus ~10 min
     of boot and collect. It reads the LIVE quota of every machine family (snap/machine_families.json: C2D, then N2D,
     then C2, then N2, each slot the same vCPU and memory) in every region, and places REF and BASE together:
     both on one family when any family holds both, otherwise on different families or regions. Every US region is
     tried before any europe-* one, and only then does the pair wait (up to QUOTA_WAIT_MIN) for quota to free;
  3. launches both sides with the versioned snap launcher (snap/launch.sh, profile snap/profiles/subset.env): the
     shared verdict cache, the commit's own budgets, VMs named dev-crsv5-sub-*, deleted on the way out;
  4. waits for both, then prints the honest-metric table (subset_compare.py), headed by the machine family each side
     ran on, and writes it beside the runs.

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
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
SNAP = HERE / "snap"
SUBSETS = HERE / "subsets"
REPO = HERE.parents[2]
PROJECT = "hexera-dev"
PROFILE = SNAP / "profiles" / "subset.env"
#: minutes of boot, image pull, staging and collect on top of the slowest file (measured on the waves: ~5 to 9 min)
OVERHEAD_MIN = 12.0
#: launches per side when a region has no capacity (each try excludes the (region, family) pools that refused)
MAX_TRIES = 4
#: minutes a pair waits for free quota (other runs finishing) before it refuses; polled every QUOTA_POLL_S
QUOTA_WAIT_MIN = float(os.environ.get("CRS_SUBSET_QUOTA_WAIT_MIN", "60"))
QUOTA_POLL_S = 120
#: the families a run may use, comma-separated, in order; empty = every family of machine_families.json in its order
FAMILIES_ENV = os.environ.get("CRS_SUBSET_FAMILIES", "")


def wave_cap_usd_of(n_files: int) -> float:
    """A normal wave's model cap for `n_files` files ($5 x files + 20%), read from the one place it is defined
    (`model_ledger.wave_cap_usd`) in this checkout."""
    if str(REPO / "src") not in sys.path:
        sys.path.insert(0, str(REPO / "src"))
    from meshpipeline.cad.repair_v4 import model_ledger

    return float(model_ledger.wave_cap_usd("normal", n_files))


def profile_value(key: str) -> str:
    for line in PROFILE.read_text().splitlines():
        if line.startswith(f"{key}="):
            return line.split("=", 1)[1].strip().strip('"')
    raise SystemExit(f"{PROFILE} sets no {key}")


def _prep():
    """The launcher's own sizing rules (slots per VM, the family ladders and zones), imported, not copied."""
    if str(SNAP) not in sys.path:   # once: called per sizing, it grew sys.path (and a child's PYTHONPATH) without bound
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


# ------------------------------------------------------------------------------------------------ families and quota

def families() -> dict:
    return _prep().FAMILIES


def family_order(only: str = "") -> list[str]:
    """The families a run may use, in preference order: `only` (comma-separated, in ITS order) or every family."""
    order = families()["order"]
    if not only:
        return list(order)
    want = [f.strip() for f in only.split(",") if f.strip()]
    bad = [f for f in want if f not in order]
    if bad or not want:
        raise SystemExit(f"no machine family {bad or only!r}; have {order}")
    return want


def all_regions() -> list[str]:
    return list(families()["regions"])


def is_us(region: str) -> bool:
    return region.startswith("us-")


def zones_of(region: str, family: str) -> str:
    """The zones of `region` that offer every size of `family`'s ladder; '' when the family is not offered there."""
    return families()["families"][family]["zones"].get(region, "")


Pool = tuple[str, str]   # (region, family)


@dataclass
class Quota:
    """Free vCPU, live: each family's own metric per region, and the region-wide CPUS that EVERY family draws from (so
    N2D taken in a region is gone for C2D there too)."""
    fam: dict[Pool, int] = field(default_factory=dict)
    cpus: dict[str, int] = field(default_factory=dict)

    def room(self, region: str, family: str) -> int:
        if not zones_of(region, family):
            return 0
        return max(0, min(self.fam.get((region, family), 0), self.cpus.get(region, 0)))

    def take(self, region: str, family: str, vcpu: int) -> None:
        self.fam[(region, family)] = self.fam.get((region, family), 0) - vcpu
        self.cpus[region] = self.cpus.get(region, 0) - vcpu

    def copy(self) -> Quota:
        return Quota(dict(self.fam), dict(self.cpus))

    def summary(self) -> str:
        """Free vCPU per family per region (only the non-zero ones), for a refusal or a wait line."""
        out = []
        for f in family_order():
            got = {r: self.room(r, f) for r in all_regions() if self.room(r, f) > 0}
            out.append(f"{f}: {got or 'none'}")
        return "; ".join(out)


def region_free(region: str) -> dict[str, int]:
    """metric -> free vCPU in the region, live (CPUS and every family's metric); {} when it cannot be read."""
    try:
        raw = subprocess.run(["gcloud", "compute", "regions", "describe", region, "--project", PROJECT,
                              "--format=json"], capture_output=True, text=True, timeout=60, check=True).stdout
        return {x["metric"]: int(x["limit"] - x["usage"]) for x in json.loads(raw)["quotas"]}
    except (subprocess.SubprocessError, KeyError, ValueError, OSError):
        return {}


def free_quotas(exclude: set[Pool] | frozenset[Pool] = frozenset(), taken: dict[Pool, int] | None = None) -> Quota:
    """The live Quota of every region at once, minus `taken` (vCPU the other side holds); an excluded pool reads 0."""
    from concurrent.futures import ThreadPoolExecutor  # noqa: PLC0415

    regions = all_regions()
    with ThreadPoolExecutor(len(regions)) as pool:
        live = dict(zip(regions, pool.map(region_free, regions), strict=True))
    q = Quota()
    for r in regions:
        q.cpus[r] = live[r].get("CPUS", 0)
        for name, f in families()["families"].items():
            q.fam[(r, name)] = 0 if (r, name) in exclude else live[r].get(f["quota_metric"], 0)
    for (r, f), v in (taken or {}).items():
        q.take(r, f, v)
    return q


Alloc = list[tuple[str, str, int, list[int]]]   # (region, family, vCPU, machine sizes)


def _fill(room: int, need: int, ladder: tuple[int, ...], slots_of: Callable[[int], int]) -> tuple[list[int], int]:
    """Machine sizes covering `need` slots inside `room` vCPU, largest first and the smallest machine that covers what
    is left last. Non-increasing, so prep.vms_for, which fills a region's vCPU largest-first, rebuilds exactly these."""
    big_first = sorted(ladder, reverse=True)
    sizes: list[int] = []
    while need > 0:
        fits = [s for s in big_first if s <= room and slots_of(s) > 0]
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


def _greedy(units: int, quota: Quota, pools: list[Pool], slots_of) -> Alloc | None:
    """Fill `pools` in order (decrementing `quota`); None when they cannot hold `units`."""
    prep = _prep()
    out: Alloc = []
    left = units
    for region, family in pools:
        if left <= 0:
            break
        sizes, left = _fill(quota.room(region, family), left, prep.ladder_of(family), slots_of)
        if sizes:
            out.append((region, family, sum(sizes), sizes))
            quota.take(region, family, sum(sizes))
    return out if left <= 0 else None


def allocate(units: int, quota: Quota, slots_of, fams: list[str] | None = None,
             regions: list[str] | None = None) -> Alloc:
    """(region, family, vCPU, sizes) covering `units` shard slots from the free quota. Decrements `quota`.

    Order: the US regions first, and only then every region (europe-* last). Within that, family by family in
    preference order (C2D across two regions beats N2D in one):
      1. ONE region of the family that holds the whole side, the tightest (fewest VMs, one image-pull region);
      2. the family over several regions;
    and only when no single family can: 3. several families over several regions.
    """
    prep = _prep()
    fams = fams or family_order()
    regs = regions or all_regions()
    tiers = [t for t in ([r for r in regs if is_us(r)], regs) if t]
    for i, tier in enumerate(tiers):
        if i and tier == tiers[i - 1]:
            continue
        for f in fams:
            whole = [(sum(s), k, r) for k, r in enumerate(tier)
                     for s, n in [_fill(quota.room(r, f), units, prep.ladder_of(f), slots_of)] if n <= 0]
            if whole:
                region = min(whole)[2]
                sizes, _ = _fill(quota.room(region, f), units, prep.ladder_of(f), slots_of)
                quota.take(region, f, sum(sizes))
                return [(region, f, sum(sizes), sizes)]
            # spread over the roomiest regions first (fewest VMs and regions), region order breaking ties
            trial = quota.copy()
            got = _greedy(units, trial, sorted(((r, f) for r in tier), key=lambda p: -quota.room(*p)), slots_of)
            if got is not None:
                quota.fam, quota.cpus = trial.fam, trial.cpus
                return got
        # several families: family order first, the roomiest regions of each first
        trial = quota.copy()
        pools = [p for f in fams for p in sorted(((r, f) for r in tier), key=lambda p: -quota.room(*p))]
        got = _greedy(units, trial, pools, slots_of)
        if got is not None:
            quota.fam, quota.cpus = trial.fam, trial.cpus
            return got
    raise SystemExit(f"REFUSED: the free quota ({', '.join(fams)}) cannot hold {units} shard slots for this side "
                     f"(free now: {quota.summary()}). Wait for other runs to finish or pass --regions-ref/--regions-base.")


def allocate_pair(units: int, quota: Quota, slots_of, fams: list[str] | None = None) -> tuple[Alloc, Alloc]:
    """REF's and BASE's placements, BOTH from one look at the quota, so neither side is started while the other cannot
    run. Preference, US regions before europe-*: both sides on ONE family (in preference order; the pair stays like for
    like), then REF on one family and BASE wherever it fits, then both anywhere. Decrements `quota`."""
    fams = fams or family_order()
    regs = all_regions()
    tiers = [[r for r in regs if is_us(r)], regs]

    def both(fa: list[str], fb: list[str], tier: list[str]) -> tuple[Alloc, Alloc] | None:
        trial = quota.copy()
        try:
            a = allocate(units, trial, slots_of, fa, tier)
            b = allocate(units, trial, slots_of, fb, tier)
        except SystemExit:
            return None
        quota.fam, quota.cpus = trial.fam, trial.cpus
        return a, b

    for tier in tiers:
        for f in fams:
            got = both([f], [f], tier)
            if got:
                return got
        for f in fams:
            got = both([f], fams, tier)
            if got:
                return got
        got = both(fams, fams, tier)
        if got:
            return got
    raise SystemExit(f"REFUSED: the free quota ({', '.join(fams)}) cannot hold both sides ({units} shard slots each) "
                     f"at once (free now: {quota.summary()}).")


def _wait(place: Callable[[Quota], object], read: Callable[[], Quota], wait_min: float, abort) -> object:
    """`place(read())` until it fits or `wait_min` has passed, re-reading the quota every QUOTA_POLL_S. `abort()`
    returning a reason ends the wait at once."""
    deadline = time.time() + wait_min * 60.0
    while True:
        try:
            return place(read())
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


def allocate_waiting(units: int, slots_of, exclude: set[Pool], taken: dict[Pool, int] | None = None,
                     wait_min: float = QUOTA_WAIT_MIN, abort=lambda: "", fams: list[str] | None = None) -> Alloc:
    """ONE side's allocate() on the live quota of every family and region (minus `exclude` and `taken`), waiting for it
    to free. Used for a side whose other side is fixed (--regions-*) and for a capacity retry. `abort()` returning a
    reason (the other side of the pair failed) ends the wait: half a pair measures nothing."""
    return _wait(lambda q: allocate(units, q, slots_of, fams), lambda: free_quotas(exclude, taken), wait_min, abort)


def allocate_pair_waiting(units: int, slots_of, wait_min: float = QUOTA_WAIT_MIN,
                          fams: list[str] | None = None) -> tuple[Alloc, Alloc]:
    """allocate_pair on the live quota of the WHOLE fleet (every family, every region), waiting for it to hold both."""
    return _wait(lambda q: allocate_pair(units, q, slots_of, fams), free_quotas, wait_min, lambda: "")


def spec_vcpu(spec: str) -> dict[Pool, int]:
    """The vCPU per (region, family) a REGIONS spec (<region>:<vcpu>:<zones>[:<family>] ...) asks for."""
    out: dict[Pool, int] = {}
    for part in spec.split():
        bits = part.split(":")
        key = (bits[0], bits[3] if len(bits) > 3 and bits[3] else _prep().DEFAULT_FAMILY)
        out[key] = out.get(key, 0) + int(bits[1])
    return out


def regions_spec(alloc: Alloc) -> str:
    return " ".join(f"{r}:{v}:{zones_of(r, f)}:{f}" for r, f, v, _ in alloc)


def spec_families(spec: str) -> list[str]:
    return sorted({f for _, f in spec_vcpu(spec)})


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


def side_machines(side_dir: Path | None, spec: str) -> dict:
    """What a side ran on: its families and machines (the launcher's vm_plan.json when it got that far, else the
    REGIONS spec it was given)."""
    plan = side_dir / "vm_plan.json" if side_dir else None
    if plan and plan.exists():
        vms = json.loads(plan.read_text())["vms"]
        fams = sorted({v.get("family") or v["machine"].split("-")[0] for v in vms})
        machines = Counter(f"{v['region']} {v['machine']}" for v in vms)
        return {"families": fams, "machines": dict(sorted(machines.items())), "source": "vm_plan"}
    return {"families": spec_families(spec) if spec else [], "machines": {}, "source": "regions spec"}


def machines_line(ref: dict, base: dict) -> str:
    def one(m: dict) -> str:
        fam = "+".join(m["families"]) or "?"
        vms = ", ".join(f"{k} x{n}" for k, n in m["machines"].items())
        return f"{fam}" + (f" ({vms})" if vms else "")

    line = f"Machines: REF {one(ref)}; BASE {one(base)}."
    if ref["families"] != base["families"]:
        line += (" **The sides ran on different machine families**: walls, and anything a time budget bounds, are "
                 "not like for like.")
    return line + "\n"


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
    machines = {s: side_machines(Path(meta[f"{s}_dir"]) if meta.get(f"{s}_dir") else None, meta.get(f"regions_{s}", ""))
                for s in ("ref", "base")}
    body["machines"] = {"REF": machines["ref"], "BASE": machines["base"]}
    wall = meta.get("wall_min")
    head = []
    if not meta.get("clean_finish", False):
        head.append("**NOT A MEASUREMENT: a side did not finish cleanly** "
                    f"(REF rc={meta.get('ref_rc')}, BASE rc={meta.get('base_rc')}; see {base_dir}/*.launch.out)\n")
    head.append(machines_line(machines["ref"], machines["base"]))
    if wall is not None:
        head.append(f"Wall time {wall:.0f} min (launch to table). Runs: {base_dir}\n")
    md = md.replace("\n\n", "\n\n" + "".join(h + "\n" for h in head), 1)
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
    p.add_argument("--regions-ref", default="",
                   help="override REF's REGIONS spec (<region>:<vcpu>:<zones>[:<family>] ...)")
    p.add_argument("--regions-base", default="", help="override BASE's REGIONS spec")
    p.add_argument("--families", default=FAMILIES_ENV,
                   help="machine families to use, comma-separated, in preference order (default every family of "
                        "snap/machine_families.json: c2d,n2d,c2,n2; env CRS_SUBSET_FAMILIES)")
    p.add_argument("--runs", type=Path, default=Path(os.environ.get("SNAP_RUNS", Path.home() / "archductor/snap-runs")))
    p.add_argument("--dry-run", action="store_true", help="plan both sides (prep, quota, image, key) and stop")
    p.add_argument("--pick-units", type=int, default=0, help="print a REGIONS spec for N shard slots and exit")
    a = p.parse_args(argv)
    fams = family_order(a.families)

    if a.pick_units:
        # nightly_wave.sh: a REGIONS spec for N shard slots of the subset profile's shape, from the live quota
        prep = _prep()
        thr = prep.unit_threads(int(profile_value("PANEL_THREADS")), int(profile_value("WORKERS")))
        vps_, lf_ = float(profile_value("VCPU_PER_SHARD")), float(profile_value("LOAD_FACTOR"))
        print(regions_spec(allocate(a.pick_units, free_quotas(), lambda s: prep.slots_for(s, vps_, thr, lf_), fams)))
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
    elif a.regions_ref or a.regions_base:
        # one side fixed by hand: the other is given the live quota minus what the fixed side asks for
        fixed = a.regions_ref or a.regions_base
        other = regions_spec(allocate_waiting(units, slots_of, set(), spec_vcpu(fixed), fams=fams))
        spec_ref, spec_base = (fixed, other) if a.regions_ref else (other, fixed)
    else:
        print(f"free vCPU per family and region: {free_quotas().summary()}")
        alloc_ref, alloc_base = allocate_pair_waiting(units, slots_of, fams=fams)
        spec_ref, spec_base = regions_spec(alloc_ref), regions_spec(alloc_base)
    # $5 x the files + 20% (model_ledger.wave_cap_usd, owner 2026-12-02): ~$144 for the 24-file standing set
    total_usd = wave_cap_usd_of(n_dev + n_clean)
    slowest = max((walls.get(f["sha256"], 1800.0) for f in json.loads(dev.read_text())["files"]), default=0.0)
    meta = {"subset": a.subset, "ref_arg": a.ref, "base_arg": a.base, "ref": ref, "base": base, "ts": ts, "tag": tag,
            "dev_split": str(dev), "clean_split": str(clean), "dev_files": n_dev, "clean_files": n_clean,
            "units_per_side": units, "regions_ref": spec_ref, "regions_base": spec_base, "families_allowed": fams,
            "families_ref": spec_families(spec_ref), "families_base": spec_families(spec_base),
            "total_usd_per_side": total_usd, "projected_min": round(slowest / 60.0 + OVERHEAD_MIN),
            "dry_run": a.dry_run}
    (base_dir / "meta.json").write_text(json.dumps(meta, indent=1) + "\n")
    print(f"subset {a.subset}: {n_dev} dev + {n_clean} clean files; REF {ref[:9]} vs BASE {base[:9]}")
    print(f"  REF  {'+'.join(meta['families_ref'])} in {spec_ref}\n  BASE {'+'.join(meta['families_base'])} in {spec_base}")
    print(f"  projected ~{meta['projected_min']} min (slowest file {slowest / 60:.0f} min + ~{OVERHEAD_MIN:.0f} min "
          f"boot/collect); runs in {base_dir}")

    t0 = time.time()
    sides = {"ref": {"commit": ref, "spec": spec_ref, "try": 1, "fixed": bool(a.regions_ref)},
             "base": {"commit": base, "spec": spec_base, "try": 1, "fixed": bool(a.regions_base)}}
    bad_pools: set[Pool] = set()

    def start(side: str) -> subprocess.Popen:
        s = sides[side]
        name = side if s["try"] == 1 else f"{side}-try{s['try']}"
        s["dir"] = base_dir / name
        meta[f"{side}_dir"], meta[f"regions_{side}"] = str(s["dir"]), s["spec"]
        meta[f"families_{side}"] = spec_families(s["spec"])
        return launch(name, s["commit"], f"s{short}-{side[0]}{tag}{s['try']}", s["dir"], dev, clean,
                      base_dir / "prior_walls.json", s["spec"], total_usd, a.dry_run)

    procs = {k: start(k) for k in sides}
    # A side refused for CAPACITY before it ran anything (no zone had the machine, the quota moved since it was read) is
    # relaunched on other (region, family) pools, up to MAX_TRIES. Any other failure stops the other side: half a pair
    # measures nothing, and its VMs cost wall-clock and quota. TERM is what launch.sh traps to delete its VMs.
    rcs: dict[str, int] = {}
    while len(rcs) < len(procs):
        for k in list(procs):
            v = procs[k]
            if k in rcs or v.poll() is None:
                continue
            out = Path(f"{sides[k]['dir']}.launch.out").read_text()
            capacity = "capacity for" in out or "QUOTA REFUSED" in out
            if v.returncode != 0 and capacity and not sides[k]["fixed"] and sides[k]["try"] < MAX_TRIES:
                bad_pools.update(spec_vcpu(sides[k]["spec"]))
                def other_failed(k: str = k) -> str:
                    return next((f"{o} exited {w.poll()}" for o, w in procs.items()
                                 if o != k and w.poll() not in (None, 0)), "")

                try:
                    sides[k]["spec"] = regions_spec(allocate_waiting(units, slots_of, bad_pools, abort=other_failed,
                                                                     fams=fams))
                except SystemExit as exc:
                    print(f"{k}: no pool left to retry in ({exc})")
                else:
                    sides[k]["try"] += 1
                    print(f"{k}: no capacity in {sorted(bad_pools)}; retry {sides[k]['try']} in {sides[k]['spec']}")
                    procs[k] = start(k)
                    continue
            rcs[k] = v.returncode
            # A side that FINISHED its wave with some units non-zero (a refused file, a budget ceiling) still collected
            # everything it ran; stopping the other side then throws away a whole measurement for one refused row.
            finished_wave = "FINISHED WITH" in out or "collected into" in out
            if v.returncode != 0 and not finished_wave:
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
