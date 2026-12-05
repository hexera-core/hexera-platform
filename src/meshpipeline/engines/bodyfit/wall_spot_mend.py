# Responsibility: Local mends of the wall surface where a volume fill cannot start (LAD-cfd-tmp61): a body on the ground
# whose wall keeps faces lying in the floor plane (contact the floor already covers, or a fold onto it), mended before
# the layers and the cubes are built and again at the places a last-rung fill names.
# Owns: which wall triangles are taken out at such a spot, the box's floor laid again round the changed contact, and the
# record of what changed (counts, where, how far).
# Boundaries: never moves a wall point; takes out only triangles lying in the floor plane; the floor is laid by
# engines/bodyfit/wrap_floor.box_round_wall. Leaves the files as they were when the floor cannot be laid again.
# Collaborates with: engines/bodyfit/runner.py (floor_contact before the core), engines/bodyfit/last_rung.py (mend).
from __future__ import annotations

import shutil
from pathlib import Path

import numpy as np

RULE = "LAD-cfd-tmp61"
#: a point lies in the floor when it is this share of the wall's span from it (the floor code's own tolerance)
FLOOR_TOL = 1e-6


def _floor_rows(V: np.ndarray, T: np.ndarray, spec: dict) -> np.ndarray:
    """The wall triangles (rows of T) with all three corners in the floor plane."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    fl = BM.floor_mm(spec)
    if fl is None or not len(T):
        return np.zeros(0, np.int64)
    ax, at, _up = fl
    span = float(np.ptp(V, axis=0).max()) or 1.0
    on = np.abs(V[:, ax] - float(np.float32(at))) <= FLOOR_TOL * span
    return np.flatnonzero(on[T].all(axis=1))


def floor_contact(ws: Path, spec: dict) -> dict:
    """LAD-cfd-tmp61: a grounded wall's triangles lying in the floor plane are taken out (no fluid lies on either side of
    a wall face in the floor: it is contact, or a fold onto the floor that the floor's own mesh already covers), and the
    box's floor is laid again round the changed contact. Returns the record ({} when nothing lies in the floor)."""
    from meshpipeline.engines.bodyfit import bodyfit_mesh as BM
    if not spec.get("ground") or spec.get("wrapped") or not (ws / BM.SURFACE_STL).exists():
        # (a wrapped wall's floor contact is the wrap's own floor cut, closed by its caps: never touched here)
        return {}
    V, T = BM._read_wall(ws)
    rows = _floor_rows(V, T, spec)
    if not len(rows):
        return {}
    out: dict = {"rule": RULE, "triangles_taken_out": int(len(rows)),
                 "at_mm": V[T[rows]].mean(axis=1)[:8].round(3).tolist()}
    keep = np.ones(len(T), bool)
    keep[rows] = False
    stash = ws / "_floor_mend"
    shutil.rmtree(stash, ignore_errors=True)
    stash.mkdir()
    had_box = (ws / BM.BOX_FILE).exists()
    for name in (BM.SURFACE_STL, BM.BOX_FILE):
        if (ws / name).exists():
            shutil.copy2(ws / name, stash / name)
    try:
        BM._write_stl(ws / BM.SURFACE_STL, V[T[keep]])
        if had_box:
            from meshpipeline.engines.bodyfit.wrap_floor import box_round_wall
            rec: dict = {}
            rc = box_round_wall(ws, spec, rec)
            if rc:
                raise ValueError(str(rec.get("why") or "the floor could not be laid again"))
        out["changed"] = True
    except Exception as exc:  # noqa: BLE001 - a mend that cannot finish leaves the wall and its box as they were
        for name in (BM.SURFACE_STL, BM.BOX_FILE):
            if (stash / name).exists():
                shutil.copy2(stash / name, ws / name)
        out.update(changed=False, why=str(exc)[:200])
    finally:
        shutil.rmtree(stash, ignore_errors=True)
    return out


def mend(ws: Path, spec: dict, points_mm: list) -> dict:
    """LAD-cfd-tmp61 at the places a last-rung fill named (`points_mm`): the floor contact mended when the wall has
    faces lying in the floor. {"changed": bool, "spots": n, "moved_max_mm": 0.0, ...}: "changed" False when there was
    nothing this mend can change (the same fill is then not run again)."""
    got = floor_contact(ws, spec)
    if got.get("changed"):
        return {**got, "spots": max(1, len(points_mm or [])), "moved_max_mm": 0.0}
    return {"rule": RULE, "changed": False, "spots": 0, "why": got.get("why") or "nothing at the named places to mend"}


__all__ = ["FLOOR_TOL", "RULE", "floor_contact", "mend"]
