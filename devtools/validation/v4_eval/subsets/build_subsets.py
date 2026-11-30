#!/usr/bin/env python3
"""Build the CRS v5 fast-loop test sets (one per why-analysis bucket) as split files the arms already read.

    python devtools/validation/v4_eval/subsets/build_subsets.py \\
        [--wave-rows /path/to/snap-nrm-202611290944/partial-sync/out]   # fills prior_wall_s from the wave's rows

Every subset is a split file in the `PROVISIONAL_dev_v2.json` format, with each file entry copied VERBATIM from the
provisional split (`reprobe.read_split` builds a `ProbeRow` from each entry, so an entry carries no extra key). What
the subset knows about a file beyond that - its bucket, the classes v5 left on it, the wall the wave measured - lives
in the top-level `notes` map, keyed by sha256, which the runner reads for VM sizing and nothing else does.

THE SOURCE is the why-analysis of paired wave snap-nrm-202611290944 (commit 7c00602ed):
docs/superpowers/specs/2026-11-29-crs-v5-why-unrepaired.md. Its appendix table gives each of the 74 unrepaired files
a bucket and the classes left. Two splits the table cannot make are taken from the wave's events.jsonl
(`trace.v5_match.cause`), recorded below as constants so a rebuild does not need the 5 GB wave tree:

  * crossing_sliver: the files whose facet_crossing_local defects carry "cause sliver";
  * close_faces thin walls vs air gaps: a close_faces defect is a THIN WALL when its cause reads "thin wall" (faces
    of one body, a wall thinner than its feature), and an AIR GAP otherwise (near-coaxial / near-tangent faces, a facet
    sag bridging a gap between faces or bodies).

The clean control is a FIXED seeded sample of PROVISIONAL_clean_v2.json, and the smoke set is a fixed hand-picked
spread (two short files per bucket, one v5-repaired regression guard) plus five of the ten controls. Rebuilding with
the same inputs writes byte-identical files; changing a list means a new subset name, not an edit.
"""
from __future__ import annotations

import argparse
import glob
import json
import random
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
DOC = REPO / "docs/superpowers/specs/2026-11-29-crs-v5-why-unrepaired.md"
DEV_SPLIT = REPO / "devtools/validation/corpora/v4/provisional_v2/PROVISIONAL_dev_v2.json"
CLEAN_SPLIT = REPO / "devtools/validation/corpora/v4/provisional_v2/PROVISIONAL_clean_v2.json"
WAVE = "snap-nrm-202611290944"
WAVE_COMMIT = "7c00602ed0cf00d3f36b591d3f908fa43bdd9e70"
CLEAN_SEED = 20261129

#: facet_crossing_local defects whose cause the wave's events give as "cause sliver" (among the 74)
SLIVER = ("0e8e2236c74f", "4c1fc7d5579d", "67a0c04ed27a", "695d74ca7fa6", "7917f3122cae", "af9fc48e7581",
          "b13ba9c6a96e", "bbd860fa0f5a", "bc860ab1a1e1", "ce546aef9bd0", "f9501251fb30")
#: close_faces files whose defect cause reads "thin wall" (the why-analysis fix 3a list, plus 4ef8e443ffa2,
#: 7e626274654e and cbe8c3abc11c, whose events say thin wall too); every other close_faces file is an air gap
THIN_WALL = ("0522f1987786", "4ef8e443ffa2", "557c3c0563c1", "7918be4052b3", "7e626274654e", "b30914ae595a",
             "cbe8c3abc11c", "e8ed99fcd877", "f3878a48db8c")
#: the smoke set: two short files per bucket (distinct parts) and one file v5 REPAIRED in the wave (a regression guard)
SMOKE = {
    "crossing_sliver": ("695d74ca7fa6", "67a0c04ed27a"),
    "low_quality": ("615e4cde0518", "d4158ed46a3f"),
    "close_faces_thin_wall": ("557c3c0563c1", "4ef8e443ffa2"),
    "close_faces_air_gap": ("532be4434c61", "e357818b22f8"),
    "overlap_multibody": ("32ca3e9a6e9a", "448333aaadf6"),
    "surface_crossing": ("cfe077313b04", "6892359075ba"),
    "timed_out": ("f62ed385ec02", "85ab4da1c72c"),
}
SMOKE_CLEAN_N = 5
#: repaired by v5 in the wave, and FAST-DEV v1's regression guard before it (6 solids, input broken)
REPAIRED_GUARD = "2a387cc52f65"

#: the class names the appendix abbreviates
CLASS = {"facet": "facet_crossing_local", "facet_crossing_local": "facet_crossing_local", "low_q": "low_quality",
         "low_quality": "low_quality", "close": "close_faces", "close_faces": "close_faces",
         "overlap": "overlap_self_intersection", "surface": "surface_crossing", "surface_crossing": "surface_crossing",
         "open_shell": "open_shell_volume", "tol": "invalid_brep_tolerance", "periodic": "closed_periodic_face",
         "unknown": "unknown", "none": None}
BUCKET = {"N": "aimed_no_survivor", "I": "invalid_brep_left", "T": "timed_out", "F": "fixed_all_located"}


def appendix(doc: Path) -> dict[str, dict]:
    """sha12 -> {faces, solids, bucket, panel, classes} from the why-analysis appendix table."""
    text = doc.read_text().split("## Appendix", 1)[1]
    out = {}
    for m in re.finditer(r"^\| ([0-9a-f]{12}) \| (\d+)/(\d+) \| (\w) \| (\d) \| (.*?) \|$", text, re.M):
        classes = sorted({CLASS[c.strip()] for c in m.group(6).split(",") if CLASS[c.strip()]})
        out[m.group(1)] = {"faces": int(m.group(2)), "solids": int(m.group(3)), "bucket": BUCKET[m.group(4)],
                           "panel": int(m.group(5)), "classes_left": classes}
    if len(out) != 74:
        raise SystemExit(f"the appendix of {doc} lists {len(out)} files, not the 74 it states")
    return out


def wave_walls(root: Path | None) -> dict[str, dict[str, float]]:
    """sha256 -> {arm: measured wall_s} in the wave, for v5 and search_ai (rows.jsonl over rows.partial.jsonl). An
    EXCLUDED file is charged the file wall it ran under (`file_wall_s`), what it cost. Empty without --wave-rows."""
    if root is None:
        return {}
    walls: dict[str, dict[str, float]] = {}
    for group in ("snap-nrm-dev_v5-*", "snap-nrm-clean_v5-*", "snap-nrm-dev_ai-*", "snap-nrm-clean_ai-*"):
        for name in ("rows.partial.jsonl", "rows.jsonl"):
            for f in sorted(glob.glob(str(root / group / "shard-*" / name))):
                for line in Path(f).read_text().splitlines():
                    if line.strip():
                        r = json.loads(line)
                        walls.setdefault(r["sha256"], {})[r["arm"]] = round(float(r["wall_s"]), 1)
        for f in sorted(glob.glob(str(root / group / "shard-*" / "EXCLUDED.json"))):
            for e in json.loads(Path(f).read_text()):
                cost = e.get("wall_s") or e.get("file_wall_s")
                if cost is not None:
                    walls.setdefault(e["sha256"], {}).setdefault(e["arm"], round(float(cost), 1))
    return walls


def by_sha12(entries: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for e in entries:
        k = e["sha256"][:12]
        if k in out:
            raise SystemExit(f"sha12 {k} is ambiguous in the split")
        out[k] = e
    return out


def write(out_dir: Path, name: str, split: str, desc: str, entries: list[dict], notes: dict[str, dict],
          subset_of: str) -> dict:
    body = {"subset": name, "split": split, "description": desc, "subset_of": subset_of,
            "derived_from": {"wave": WAVE, "commit": WAVE_COMMIT, "doc": str(DOC.relative_to(REPO))},
            "files": sorted(entries, key=lambda e: e["sha256"]),
            "notes": {e["sha256"]: notes[e["sha256"]] for e in sorted(entries, key=lambda e: e["sha256"])}}
    (out_dir / f"{name}.json").write_text(json.dumps(body, indent=1, sort_keys=True) + "\n")
    return body


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--wave-rows", type=Path, default=None, help="the wave's partial-sync/out tree (prior walls)")
    p.add_argument("--out", type=Path, default=HERE)
    a = p.parse_args()
    table = appendix(DOC)
    dev = by_sha12(json.loads(DEV_SPLIT.read_text())["files"])
    clean_all = json.loads(CLEAN_SPLIT.read_text())["files"]
    walls_path = a.out / "wave_walls.json"
    if a.wave_rows is not None:
        per_arm = wave_walls(a.wave_rows)
        walls_path.write_text(json.dumps({"wave": WAVE, "commit": WAVE_COMMIT, "walls": per_arm}, indent=1,
                                         sort_keys=True) + "\n")
    else:  # the walls already recorded, so a rebuild without the wave tree is identical
        per_arm = json.loads(walls_path.read_text())["walls"] if walls_path.is_file() else {}
    walls = {s: arms["v5"] for s, arms in per_arm.items() if "v5" in arms}
    missing = sorted(set(table) - set(dev))
    if missing:
        raise SystemExit(f"appendix files not in {DEV_SPLIT.name}: {missing}")

    def note(sha12: str, bucket: str) -> dict:
        e = dev[sha12]
        n = {"bucket": bucket, **{k: table[sha12][k] for k in ("faces", "solids", "panel", "classes_left")},
             "why_bucket": table[sha12]["bucket"]}
        if e["sha256"] in walls:
            n["prior_wall_s"] = {"v5": walls[e["sha256"]]}
        return n

    def has(sha12: str, cls: str) -> bool:
        return cls in table[sha12]["classes_left"]

    close = [s for s in table if has(s, "close_faces")]
    if not set(THIN_WALL) <= set(close) or not set(SLIVER) <= {s for s in table if has(s, "facet_crossing_local")}:
        raise SystemExit("the event-derived lists name a file the appendix does not give that class")
    buckets: dict[str, tuple[str, list[str]]] = {
        "crossing_sliver": ("facet_crossing_local left, cause sliver (why-analysis fix 1)", list(SLIVER)),
        "low_quality": ("low_quality left (fix 2)", [s for s in table if has(s, "low_quality")]),
        "close_faces_thin_wall": ("close_faces left, a thin wall inside one body (fix 3a)", list(THIN_WALL)),
        "close_faces_air_gap": ("close_faces left, an air gap between faces or bodies (fix 3b)",
                                [s for s in close if s not in THIN_WALL]),
        "overlap_multibody": ("overlap_self_intersection left on a part of 2+ solids (fix 4)",
                              [s for s in table if has(s, "overlap_self_intersection") and table[s]["solids"] > 1]),
        "surface_crossing": ("surface_crossing left (fix 5)", [s for s in table if has(s, "surface_crossing")]),
        "timed_out": ("primary cause: the class loop timed out (why-analysis bucket T)",
                      [s for s in table if table[s]["bucket"] == "timed_out"]),
    }
    index: dict[str, dict] = {}
    notes: dict[str, dict] = {}
    for name, (desc, shas) in buckets.items():
        for s in shas:
            notes[dev[s]["sha256"]] = note(s, name)
        write(a.out, name, "dev", desc, [dev[s] for s in shas], notes, DEV_SPLIT.name)
        index[name] = {"dev": f"{name}.json", "clean": "clean_control_10.json", "files": len(shas)}

    # the clean control: a FIXED seeded sample of the 40 clean files
    pick = sorted(random.Random(CLEAN_SEED).sample(sorted(clean_all, key=lambda e: e["sha256"]), 10),
                  key=lambda e: e["sha256"])
    cnotes = {e["sha256"]: {"bucket": "clean_control", **({"prior_wall_s": {"v5": walls[e["sha256"]]}}
                                                          if e["sha256"] in walls else {})} for e in pick}
    write(a.out, "clean_control_10", "clean", f"a fixed sample of 10 clean-control files (seed {CLEAN_SEED})", pick,
          cnotes, CLEAN_SPLIT.name)
    write(a.out, "smoke_clean_5", "clean", "the first five of clean_control_10 by sha256", pick[:SMOKE_CLEAN_N],
          cnotes, CLEAN_SPLIT.name)

    smoke = [(s, b) for b, ss in SMOKE.items() for s in ss]
    snotes = {dev[s]["sha256"]: note(s, b) for s, b in smoke}
    entries = [dev[s] for s, _ in smoke]
    e = dev[REPAIRED_GUARD]
    entries.append(e)
    snotes[e["sha256"]] = {"bucket": "repaired_guard", "why_bucket": "repaired in the wave (input broken, output "
                           "valid + 4/4, not gaming-flagged)",
                           **({"prior_wall_s": {"v5": walls[e["sha256"]]}} if e["sha256"] in walls else {})}
    write(a.out, "smoke", "dev", "two short files per bucket and one v5-repaired regression guard", entries, snotes,
          DEV_SPLIT.name)
    index["smoke"] = {"dev": "smoke.json", "clean": "smoke_clean_5.json", "files": len(entries)}
    index["clean_control_10"] = {"dev": None, "clean": "clean_control_10.json", "files": 10}
    (a.out / "index.json").write_text(json.dumps({"wave": WAVE, "subsets": index}, indent=1, sort_keys=True) + "\n")
    for k, v in sorted(index.items()):
        print(f"{k:24s} {v['files']:3d} files  dev={v['dev']} clean={v['clean']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
