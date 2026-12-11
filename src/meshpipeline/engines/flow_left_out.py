# Responsibility: A body the user left out of a flow mesh ("leave this body out" with a body picked, the model spec's leave_out) - taken out of the CAD before anything is staged, on every flow route, and shown absent on the built mesh (docs/RULES.md CFDREQ-66, CFDREQ-67).
# Owns: the kept-bodies STEP beside the run's geometry and its record, the record's copy in each attempt's workspace, the measured row.
# Boundaries: CAD in, CAD out (the source's own unit); reads the built polyMesh for the measure; it runs no mesher and never edits the upload.
# Collaborates with: contracts/model_spec (left_out), application/model_spec (for_flow_run carries the treatment), application/pipeline_run (swaps the run's geometry), engines/body_treatment (the bodies in the check's order), cad/air_region (the STEP writer in the source's unit), engines/cfd_requirements (read_for_attempt stages the record, report adds the row).
"""A BODY LEFT OUT OF THE FLOW MESH.

The model spec reads "leave this body out" (words, or a body picked) as the body's treatment `leave_out`. The shell
route drops such a body (body_treatment, NOTE-spec4); a flow run only told it. Now (CFDREQ-66), before the run's
geometry is staged, a CAD of several bodies is written again without them - the bodies in the order the check names
them (Part_1..N, body_treatment.solids_of), the file in the source's own unit (air_region.write_step_like) - and the
run meshes that file on every flow route: the surface staged round a body, the fluid built inside a part, the hex
core's fluid solid. Where it cannot be done (a triangle file has no bodies, every body was asked out, a body not in the
file) the whole part is meshed and that is said once with the result.

CFDREQ-67: the row is applied only when the built mesh shows it: no boundary face of the mesh lies on the left-out
body's surface (away from the bodies kept, where it touched them) - measured with the built polyMesh, told with the
numbers.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import numpy as np

logger = logging.getLogger(__name__)

#: a body left out of a flow mesh is taken out of the CAD before staging, on every flow route (rule id, cited in code)
RULE_PREP = "CFDREQ-66"
#: ...and told applied only when the built mesh has no face on it
RULE_MEASURED = "CFDREQ-67"
#: the record beside the run's geometry is <geometry file name><SUFFIX>; in a workspace it is FILE
SUFFIX = ".left_out.json"
FILE = "left_out_bodies.json"
#: the surfaces the measure reads, in a workspace (metres by the file's unit)
DROPPED_STL = "left_out_dropped.stl"
KEPT_STL = "left_out_kept.stl"
#: the kept file beside the run's geometry
KEPT_NAME = "geometry.kept.step"
FIELD = "left_out"
CAD_SUFFIXES = (".step", ".stp", ".iges", ".igs")
#: the left-out body is absent when the mesh's faces on it cover at most this share of its surface
ABSENT_SHARE = 0.02
#: the most points a surface is sampled with for the measure
MAX_SAMPLES = 300_000
#: the points per square of the spacing the sampler makes, at most (cfd_layers_here.SAMPLE_DENSITY)
_DENSITY = 28.0
#: the units the measure tries (a factor on the metres the file's unit gave), the run's frame being the staged one
_FACTORS = (1.0, 1e-3, 1e3, 0.0254, 1.0 / 0.0254, 10.0, 0.1)


def asked(spec: Mapping | None) -> list[str]:
    from meshpipeline.contracts import model_spec as MS
    return MS.left_out(spec)


def body_words(spec: Mapping | None, pid: str) -> str:
    """A body as the user saw it: its name, else "body N"."""
    b = ((spec or {}).get("bodies") or {}).get(pid) or {}
    name = str(b.get("name") or "").strip() if isinstance(b, Mapping) else ""
    num = str(pid).replace("Part_", "")
    return f"{name} (body {num})" if name else f"body {num}"


def record_path(geometry) -> Path:
    g = Path(geometry)
    return g.with_name(g.name + SUFFIX)


def _save(path: Path, rec: dict) -> None:
    try:
        path.write_text(json.dumps(rec, indent=1))
    except OSError:
        logger.warning("left-out bodies: the record was not written (%s)", path.name)


def _read(path: Path) -> dict:
    try:
        got = json.loads(Path(path).read_text())
        return got if isinstance(got, dict) else {}
    except (OSError, ValueError):
        return {}


def _tris(shape, mm_per_unit: float) -> np.ndarray:
    """(n, 3, 3) metres of a shape's faces."""
    from meshpipeline.cad.fea_measure import _brep_surface
    s = _brep_surface(shape, float(mm_per_unit))[0]
    xyz = np.asarray(s.xyz, dtype=float).reshape(-1, 3) / 1000.0
    tris = np.asarray(s.tris, dtype=np.int64).reshape(-1, 3)
    return xyz[tris] if len(tris) else np.zeros((0, 3, 3))


def kept_geometry(source, spec: Mapping | None, *, dest_dir=None) -> dict:
    """CFDREQ-66: the CAD at `source` written again without the bodies `spec` leaves out, beside it (KEPT_NAME, the
    source's unit), and the record beside that file and the source: {"rule", "asked": [ids], "names": {id: words},
    "status": "applied" | "next_best", "why", "path" (the kept file, applied only), "source", "dropped_stl",
    "kept_stl"}. {} when nothing is left out. Never raises: what cannot be done is the whole part, said."""
    ids = asked(spec)
    if not ids:
        return {}
    src = Path(source)
    out_dir = Path(dest_dir) if dest_dir else src.parent
    names = {pid: body_words(spec, pid) for pid in ids}
    rec: dict[str, Any] = {"rule": RULE_PREP, "asked": ids, "names": names, "source": str(src)}

    def told(why: str) -> dict:
        r = {**rec, "status": "next_best", "why": why}
        _save(record_path(src), r)
        logger.warning("left-out bodies: %s (%s)", why, RULE_PREP)
        return r

    if src.suffix.lower() not in CAD_SUFFIXES:
        return told("this file holds triangles, not bodies, so no body could be left out: the whole part is meshed")
    try:
        from meshpipeline.cad.air_region import write_step_like
        from meshpipeline.cad.unit_evidence import parser_applied_unit
        from meshpipeline.contracts.geometry_units import SCALE_TO_METRES, LengthUnit
        from meshpipeline.engines import body_treatment as BT

        unit = parser_applied_unit(src) or LengthUnit.millimetre
        mm = float(SCALE_TO_METRES.get(unit, 1e-3)) * 1000.0
        solids = BT.solids_of(src, mm)
        known = {f"Part_{i + 1}": s for i, s in enumerate(solids)}
        missing = [pid for pid in ids if pid not in known]
        gone = [pid for pid in ids if pid in known]
        if not gone:
            return told(f"{', '.join(names[p] for p in ids)} is not a body of this file: the whole part is meshed")
        kept = [s for pid, s in known.items() if pid not in gone]
        if not kept:
            return told("every body was asked left out, which would leave nothing to mesh: the whole part is meshed")
        from meshpipeline.cad import midsurface as ms
        dest = out_dir / KEPT_NAME
        write_step_like(ms._compound(kept), dest, src)
        from meshpipeline.cad.ingest.surface import write_ascii_solids
        dropped = out_dir / (KEPT_NAME + "." + DROPPED_STL)
        kept_stl = out_dir / (KEPT_NAME + "." + KEPT_STL)
        write_ascii_solids(dropped, {pid: _tris(known[pid], mm) for pid in gone})
        write_ascii_solids(kept_stl, {"kept": np.concatenate([_tris(s, mm) for s in kept])})
        r = {**rec, "status": "applied", "why": "", "path": str(dest), "left_out": gone,
             "dropped_stl": str(dropped), "kept_stl": str(kept_stl), "bodies": len(known)}
        if missing:
            r["why"] = f"{', '.join(names[p] for p in missing)} is not a body of this file"
        _save(record_path(src), r)
        _save(record_path(dest), r)
        logger.info("left-out bodies: %s taken out of the CAD before staging (%d of %d bodies kept, %s)",
                    gone, len(kept), len(known), RULE_PREP)
        return r
    except Exception as exc:  # noqa: BLE001 - one bad spot never ends a run: the whole part is meshed, said
        logger.warning("left-out bodies: the CAD could not be written without them", exc_info=True)
        return told(f"the file could not be written without {', '.join(names[p] for p in ids)} "
                    f"({type(exc).__name__}): the whole part is meshed")


def for_run(materialized: Any, spec: Mapping | None) -> Any:
    """CFDREQ-66 at the run's start: the materialized geometry the flow run meshes - the kept-bodies file when a body
    is left out and that could be done, else the geometry as it was (the record says why). Never raises."""
    if materialized is None or not asked(spec):
        return materialized
    try:
        rec = kept_geometry(Path(materialized.path), spec)
        if rec.get("status") == "applied" and rec.get("path"):
            return dataclasses.replace(materialized, local_path=Path(rec["path"]))
    except Exception:  # noqa: BLE001 - the run as before
        logger.warning("left-out bodies: the run meshes the whole part", exc_info=True)
    return materialized


def original(geometry) -> str:
    """The upload a kept-bodies file was written from ("" when `geometry` is not one): the faces picked on the model
    are numbered on it."""
    rec = _read(record_path(geometry)) if geometry else {}
    return str(rec.get("source") or "") if rec.get("status") == "applied" and rec.get("path") == str(geometry) else ""


def stage(ws, geometry) -> dict:
    """The record (and the surfaces the measure reads) copied into an attempt's workspace; {} and nothing written when
    the run leaves no body out. Never raises."""
    ws = Path(ws)
    (ws / FILE).unlink(missing_ok=True)
    if not geometry:
        return {}
    rec = _read(record_path(geometry))
    if not rec:
        return {}
    try:
        import shutil
        for key, name in (("dropped_stl", DROPPED_STL), ("kept_stl", KEPT_STL)):
            if rec.get(key) and Path(rec[key]).exists():
                shutil.copyfile(rec[key], ws / name)
                rec[key] = name
        _save(ws / FILE, rec)
    except OSError:
        logger.warning("left-out bodies: the record was not staged", exc_info=True)
    return rec


def read(ws) -> dict:
    return _read(Path(ws) / FILE)


def _samples(T: np.ndarray, h: float) -> np.ndarray:
    from meshpipeline.engines.cfd_layers_here import _samples as S
    return S(T, h)[0]


def _area(T: np.ndarray) -> float:
    return float(0.5 * np.linalg.norm(np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0]), axis=1).sum()) if len(T) else 0.0


def measure(ws) -> dict | None:
    """CFDREQ-67: for each body left out, the mesh's boundary faces lying on its surface and not on a body kept:
    {pid: {"faces", "share" (of the body's surface they cover)}} plus "_factor" (the unit that put the kept bodies on
    the mesh). None when not measurable (no mesh, no record, the frames do not meet)."""
    from scipy.spatial import cKDTree

    from meshpipeline.cad.stl_io import read_stl_solids
    from meshpipeline.engines import cfd_cell_measures as CM

    ws = Path(ws)
    rec = read(ws)
    if rec.get("status") != "applied" or not (ws / DROPPED_STL).exists() or not (ws / KEPT_STL).exists():
        return None
    if not (ws / "constant" / "polyMesh" / "boundary").exists():
        return None
    try:
        m = CM.read(ws)
    except Exception:  # noqa: BLE001
        return None
    if m is None:
        return None
    from meshpipeline.engines import cfd_picked as CP
    bnd = CP._boundary(ws)
    rows = [(s, k) for s, k, _t in bnd.values()]
    idx = np.concatenate([np.arange(s, s + k) for s, k in rows]) if rows else np.zeros(0, dtype=np.int64)
    if not len(idx):
        return None
    P, V, first, size = m["points"], m["verts"], m["start"], m["size"]
    sub = {"points": P, "verts": np.concatenate([V[first[f]:first[f] + size[f]] for f in idx]), "size": size[idx]}
    sub["start"] = np.cumsum(sub["size"]) - sub["size"]
    ctr, Sf = CM._faces(sub)
    A = np.linalg.norm(Sf, axis=1)
    w = np.sqrt(A)
    tol = 0.5 * float(np.median(w))
    face_tree = cKDTree(ctr)
    kept = np.asarray([t for v in read_stl_solids(ws / KEPT_STL).values() for t in v], dtype=float).reshape(-1, 3, 3)
    dropped = {str(k): np.asarray(v, dtype=float).reshape(-1, 3, 3) for k, v in read_stl_solids(ws / DROPPED_STL).items()}
    if not len(kept):
        return None
    # the frame: the unit that puts the kept bodies' surface on the mesh's boundary (the staged frame)
    rng = np.random.default_rng(0)
    kp = kept.mean(axis=1)
    kp = kp[rng.choice(len(kp), size=min(len(kp), 4000), replace=False)]
    best, best_share = None, 0.0
    for f in _FACTORS:
        d, _i = face_tree.query(kp * f, distance_upper_bound=4.0 * tol)
        share = float(np.isfinite(d).mean())
        if share > best_share:
            best, best_share = f, share
    if best is None or best_share < 0.02:
        return None
    kept = kept * best
    h_k = max(0.5 * tol, math.sqrt(_DENSITY * _area(kept) / MAX_SAMPLES))
    kd, _ = cKDTree(_samples(kept, h_k)).query(ctr, distance_upper_bound=max(tol, h_k))
    off_kept = ~np.isfinite(kd)
    out: dict[str, Any] = {"_factor": best}
    for pid, T in dropped.items():
        T = T * best
        area = _area(T)
        if area <= 0:
            continue
        h = max(0.5 * tol, math.sqrt(_DENSITY * area / MAX_SAMPLES))
        dd, _ = cKDTree(_samples(T, h)).query(ctr, distance_upper_bound=max(tol, h))
        on = np.isfinite(dd) & off_kept
        out[pid] = {"faces": int(on.sum()), "share": round(float(min(1.0, A[on].sum() / area)), 4)}
    return out


def report_rows(ws) -> list[dict]:
    """CFDREQ-66/67: one row per body asked left out - not applied with why (the whole part meshed), applied when the
    built mesh has no face on it (measured), applied but not measured when it could not be read. [] when none."""
    rec = read(ws)
    if not rec or not rec.get("asked"):
        return []
    names = rec.get("names") or {}
    rows: list[dict] = []
    left = set(rec.get("left_out") or [])
    got = None
    if rec.get("status") == "applied":
        try:
            got = measure(ws)
        except Exception:  # noqa: BLE001 - a measure never fails the report
            logger.warning("left-out bodies: not measured", exc_info=True)
            got = None
    for i, pid in enumerate(rec["asked"], 1):
        who = str(names.get(pid) or pid)
        row = {"id": f"lo{i}", "field": FIELD, "asked": f"{who} left out of the mesh", "rule": RULE_MEASURED}
        if rec.get("status") != "applied" or pid not in left:
            why = str(rec.get("why") or "it could not be left out")
            rows.append({**row, "applied": False, "met": None, "delivered": f"not applied - {why}"})
            continue
        m = (got or {}).get(pid)
        if m is None:
            rows.append({**row, "applied": True, "met": None,
                         "delivered": "taken out of the model before meshing; the mesh was not measured for it"})
            continue
        share = float(m["share"])
        if share <= ABSENT_SHARE:
            near = (f" (only {m['faces']} faces touch it, {100 * share:.1f}% of its surface, where it met the "
                    "parts kept)" if m["faces"] else "")
            rows.append({**row, "applied": True, "met": True,
                         "delivered": f"taken out of the model before meshing; no face of the mesh lies on it{near}"})
        else:
            rows.append({**row, "applied": False, "met": False,
                         "delivered": f"not applied - {m['faces']} faces of the mesh still lie on it "
                                      f"({100 * share:.0f}% of its surface)"})
    return rows


__all__ = ["ABSENT_SHARE", "FIELD", "FILE", "RULE_MEASURED", "RULE_PREP", "asked", "body_words", "for_run",
           "kept_geometry", "measure", "original", "read", "record_path", "report_rows", "stage"]
