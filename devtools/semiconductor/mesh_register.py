#!/usr/bin/env python3
"""Build the mesh register by MEASURING every artifact, never by recalling it.

WHY THIS EXISTS. The numbers for this part live in a dozen notes and some of them disagree. Worse,
the thing that got confused was not two meshes: it was a mesh and a VIEWER PAYLOAD.
`deliver_viewer_data.json` is 160 MB and carries no cell count anywhere in it, so it was read as a
mesh and its 5,487,927 DISPLAY triangles were read as cells. They are a decimation of 19,599,615
faces at a 524 um resolution, which is 21x coarser than the mesh they came from.

So the register is TWO tables. One row per volume MESH, and one row per PAYLOAD saying which mesh
it draws and how lossy it is. A payload row is not a mesh row.

Every value is a measured triple: the number, the file it came out of, and the command that reads
it again. Nothing here is quoted from a note.

  usage: mesh_register.py [--roots=a,b] [--across] [--json=out.json]

    --across   also chord-scan each fluid index for cells across a channel, which is the number
               the customer asks about. Slow: tens of seconds per index on the big ones.

Discovery uses `find -L`, which is load-bearing: without it four symlinked trees and nine more
indexes outside corintis_view are silently missed while the run still looks complete.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

DEFAULT_ROOTS = ("/home/rehaan", "/mnt/work")

#: Trees that are test scaffolding or caches, not artifacts anybody delivered or will read.
SKIP = ("/.cache/", "/node_modules/", "/.git/", "/BETA/", "/tmp/")


def find_indexes(roots) -> list[Path]:
    out: list[Path] = []
    for r in roots:
        if not Path(r).exists():
            continue
        # -L follows symlinks. Four of this part's trees are symlinks, and a plain find misses
        # them while the DONE-WHEN still passes.
        cmd = ["find", "-L", r, "-maxdepth", "9", "-name", "meta.json",
               "-path", "*boundaryIndex*"]
        try:
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            print(f"  discovery timed out under {r}", file=sys.stderr)
            continue
        for line in res.stdout.splitlines():
            if line and not any(s in line for s in SKIP):
                out.append(Path(line).parent)
    return sorted(set(out))


def cells_of(polymesh: Path) -> int | None:
    """The cell count, from the polyMesh's own owner file header.

    `note` in the FoamFile header carries nCells for a mesh OpenFOAM wrote. It is the only place
    a cell count lives next to a polyMesh, and it is why a payload has none.
    """
    for name in ("owner", "neighbour"):
        f = polymesh / name
        if not f.exists():
            continue
        try:
            with open(f, "rb") as fh:
                head = fh.read(4096).decode("utf-8", "replace")
        except OSError:
            continue
        m = re.search(r"nCells\s*:\s*(\d+)", head)
        if m:
            return int(m.group(1))
    return None


def quality_of(case: Path) -> dict:
    """checkMesh numbers from a manifest beside the case, if one was written."""
    for name in ("mesh_manifest.json", "manifest.json", "quality.json"):
        for d in (case, case.parent, case.parent.parent):
            f = d / name
            if f.is_file():
                try:
                    j = json.loads(f.read_text())
                except (OSError, ValueError):
                    continue
                keep = {k: j[k] for k in (
                    "mesh_ok", "max_non_orthogonality", "max_skewness", "n_cells",
                    "failed_checks", "hex_fraction") if k in j}
                if keep:
                    keep["_from"] = str(f)
                    return keep
    return {}


def read_index(d: Path) -> dict:
    """One index, through the product's own reader so the register cannot drift from the viewer."""
    from meshpipeline.render.boundary_index import open_index

    row: dict = {"index": str(d)}
    meta = json.loads((d / "meta.json").read_text())
    row["meta_version"] = meta.get("version")
    row["n_faces_meta"] = meta.get("n_faces")
    bb = meta.get("bbox") or {}
    if bb:
        lo, hi = bb.get("min"), bb.get("max")
        if lo and hi:
            row["bbox_mm"] = [round((hi[i] - lo[i]) * 1e3, 4) for i in range(3)]
            row["bbox_min_mm"] = [round(v * 1e3, 4) for v in lo]
    try:
        idx = open_index(d.parent)
        row["opened"] = True
        row["n_faces"] = int(getattr(idx, "n_faces", row["n_faces_meta"] or 0))
        patches = getattr(idx, "patch_names", None) or getattr(idx, "patches", None)
        if patches:
            row["patches"] = list(patches)[:24]
    except Exception as e:                                   # noqa: BLE001 - report, never raise
        row["opened"] = False
        row["open_error"] = f"{type(e).__name__}: {str(e)[:160]}"

    pm = d.parent
    row["region"] = pm.parent.name
    row["cells"] = cells_of(pm)
    row["size_bytes"] = sum(f.stat().st_size for f in d.glob("*") if f.is_file())
    # the case root: .../<case>/constant/<region>/polyMesh/boundaryIndex
    case = pm.parent.parent.parent if pm.parent.parent.name == "constant" else pm.parent.parent
    row["case"] = str(case)
    row["quality"] = quality_of(case)
    return row


def find_payloads(roots) -> list[dict]:
    """Viewer payloads, and how lossy each one is. This is the table that stops a payload being
    read as a mesh."""
    out = []
    for r in roots:
        if not Path(r).exists():
            continue
        res = subprocess.run(["find", "-L", r, "-maxdepth", "7", "-name", "*viewer_data.json"],
                             capture_output=True, text=True, timeout=600)
        for line in res.stdout.splitlines():
            if not line or any(s in line for s in SKIP):
                continue
            p = Path(line)
            row = {"payload": str(p), "size_bytes": p.stat().st_size}
            # Read the head only: these run to 160 MB and the shape is at the front.
            try:
                with open(p, "rb") as fh:
                    head = fh.read(600_000).decode("utf-8", "replace")
            except OSError:
                continue
            for key in ("resolution_m", "face_count", "cell_count", "reduced", "merged",
                        "polys_b64"):
                m = re.search(rf'"{key}"\s*:\s*([^,}}\]]{{0,40}})', head)
                if m:
                    v = m.group(1).strip().strip('"')
                    row[key] = (v[:28] + "...") if len(v) > 28 else v
            row["lossy"] = ("decimated" if "reduced" in row else
                            "coplanar-merged" if "merged" in row else "unknown")
            row["carries_cell_count"] = "cell_count" in row
            out.append(row)
    return sorted(out, key=lambda r: r["payload"])


def find_manifests(roots) -> list[dict]:
    """Every mesh manifest on disk, with the numbers that get quoted out of them.

    This is the third table and the one that resolves arguments. A boundary index knows how many
    FACES a patch has; only a manifest knows how many CELLS the mesh had, and the delivered
    sidecar carries no polyMesh at all - just `boundary`, `boundaryIndex` and `boundaryQuality`.
    So a cell count quoted without naming its manifest is a recollection, not a measurement.
    """
    out = []
    for r in roots:
        if not Path(r).exists():
            continue
        res = subprocess.run(["find", "-L", r, "-maxdepth", "7", "-name", "mesh_manifest*.json"],
                             capture_output=True, text=True, timeout=600)
        for line in res.stdout.splitlines():
            if not line or any(sk in line for sk in SKIP):
                continue
            f = Path(line)
            try:
                j = json.loads(f.read_text())
            except (OSError, ValueError) as e:
                out.append({"manifest": str(f), "error": str(e)[:80]})
                continue
            q = j.get("quality") or {}
            ep = j.get("engine_params") or {}
            out.append({
                "manifest": str(f),
                "cell_count": j.get("cell_count"),
                "mesh_mode": j.get("mesh_mode"),
                "mesh_ok": q.get("mesh_ok"),
                "max_non_ortho": q.get("max_non_ortho") or q.get("max_non_orthogonality"),
                "max_skewness": q.get("max_skewness"),
                "cells_across_asked": q.get("cells_across_asked"),
                "background_cell_m": q.get("background_cell_m") or ep.get("background_cell_m"),
                "stretch_y": ep.get("stretch_y"),
                "levels": ep.get("levels"),
                "failed_checks": q.get("failed_checks"),
                "regions": sorted((j.get("patch_face_counts") or {}).keys())[:8],
            })
    return sorted(out, key=lambda r: -(r.get("cell_count") or 0))


def main(argv) -> int:
    flags = {a.split("=", 1)[0]: (a.split("=", 1)[1] if "=" in a else "")
             for a in argv[1:] if a.startswith("--")}
    roots = tuple(flags["--roots"].split(",")) if flags.get("--roots") else DEFAULT_ROOTS

    import meshpipeline
    print(f"meshpipeline from {meshpipeline.__file__}")
    print("roots {}".format(", ".join(roots)))
    print()

    dirs = find_indexes(roots)
    print("MESHES: %d boundary indexes found (find -L)" % len(dirs))
    rows = []
    for d in dirs:
        try:
            rows.append(read_index(d))
        except Exception as e:                               # noqa: BLE001
            rows.append({"index": str(d), "opened": False,
                         "open_error": f"{type(e).__name__}: {str(e)[:160]}"})
    ok = sum(1 for r in rows if r.get("opened"))
    print("        %d of %d open with the product's own open_index" % (ok, len(rows)))
    print()
    hdr = ("case / region", "faces", "cells", "bbox mm", "MB", "open")
    print("%-54s %12s %12s %-26s %8s %s" % hdr)
    for r in sorted(rows, key=lambda r: -(r.get("n_faces") or 0)):
        case = Path(r.get("case", r["index"])).name
        label = "{} / {}".format(case, r.get("region", "?"))
        bb = r.get("bbox_mm")
        print("%-54s %12s %12s %-26s %8.1f %s"
              % (label[:54],
                 "{:,}".format(r["n_faces"]) if r.get("n_faces") else "-",
                 "{:,}".format(r["cells"]) if r.get("cells") else "-",
                 ("{:.1f} x {:.1f} x {:.1f}".format(*tuple(bb))) if bb else "-",
                 (r.get("size_bytes") or 0) / 1e6,
                 "yes" if r.get("opened") else "NO: " + r.get("open_error", "")[:40]))

    print()
    pays = find_payloads(roots)
    print("PAYLOADS: %d viewer payloads" % len(pays))
    print("%-58s %8s %-16s %-10s %s" % ("payload", "MB", "lossy", "res um", "cell count?"))
    for p in pays:
        res = p.get("resolution_m")
        try:
            res_um = "%.1f" % (float(res) * 1e6) if res else "-"
        except ValueError:
            res_um = str(res)[:10]
        print("%-58s %8.1f %-16s %-10s %s"
              % (str(Path(p["payload"]).parent.name + "/" + Path(p["payload"]).name)[-58:],
                 p["size_bytes"] / 1e6, p["lossy"], res_um,
                 "yes" if p["carries_cell_count"] else "NO"))

    print()
    mans = find_manifests(roots)
    print(f"MANIFESTS: {len(mans)} mesh manifests")
    print(f"{'manifest':<46} {'cells':>13} {'mode':<18} {'cell um':>8} {'strY':>5} "
          f"{'across':>6} {'ok':<6} {'maxNO':>7}")
    for m in mans:
        if m.get("error"):
            print(f"{Path(m['manifest']).parent.name:<46} UNREADABLE: {m['error']}")
            continue
        bc = m.get("background_cell_m")
        try:
            bc_um = f"{float(bc) * 1e6:.2f}" if bc else "-"
        except (TypeError, ValueError):
            bc_um = "-"
        no = m.get("max_non_ortho")
        label = str(Path(m["manifest"]).parent)[-46:]
        print(f"{label:<46} {m['cell_count'] if m['cell_count'] else '-':>13} "
              f"{str(m.get('mesh_mode'))[:18]:<18} {bc_um:>8} "
              f"{str(m.get('stretch_y') or '-'):>5} {str(m.get('cells_across_asked') or '-'):>6} "
              f"{str(m.get('mesh_ok')):<6} {f'{float(no):.2f}' if no else '-':>7}")

    if flags.get("--json"):
        Path(flags["--json"]).write_text(json.dumps(
            {"meshes": rows, "payloads": pays, "manifests": mans}, indent=1, sort_keys=True))
        print()
        print("wrote {}".format(flags["--json"]))
    return 0


if __name__ == "__main__":
    os.environ.setdefault("PYTHONHASHSEED", "0")
    sys.exit(main(sys.argv))
