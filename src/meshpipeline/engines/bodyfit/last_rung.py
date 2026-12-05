# Responsibility: The hex core's last rung (LAD-cfd-tmp60): when no route gave a mesh with sound cells, the bare wall is
# filled with plain tetrahedra and no wall layers - by HXT (T), then by gmsh's Delaunay filler (T1) - and where a fill
# stops at a place it names, the wall is mended there (engines/bodyfit/wall_spot_mend) and the same fill runs once more,
# changed. Delivered and told; never a stop while a sound mesh can be written.
# Owns: the rung's plan (its reserve of the run's time, from counts), its record and its words.
# Boundaries: the fill itself is bodyfit_mesh.volume's (routes T and T1); the route's conversion and check are the
# runner's (_route).
# Collaborates with: engines/bodyfit/runner.py (calls run() after the routes, and keeps reserve_seconds() for it),
# engines/bodyfit/wrapped_run.py (the same, on a wrapped wall), engines/bodyfit/wall_spot_mend.py.
from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path

RULE = "LAD-cfd-tmp60"
#: the rungs in order: the bare wall by HXT, then by gmsh's Delaunay filler (bodyfit_mesh.LAST_RUNG_ROUTES)
ROUTES = ("T", "T1")
#: the rung's planned time, from counts with fixed rates (never a measured second): the tetrahedra the bare wall makes
#: (wrapped_run.TETS_CELLS_PER_WALL_TRIANGLE a wall triangle) at FILL_CELLS_PER_S, plus FIXED_S for the conversion and
#: the check. Lab (5 Dec): a 450,944-triangle wall filled bare in 40 s (2.95 M tetrahedra) and converted and checked
#: in about 90 s.
FILL_CELLS_PER_S = 40_000.0
FIXED_S = 150.0
#: a fill that stopped at named places is run once more on a wall mended there, at most this many times a rung
MEND_TRIES = 2
#: a wrapped wall is not made yet when its attempt starts: its reserve is planned on this many wall triangles (the
#: wrapped walls of the lab sweep: 0.25-1.0 M), so the attempt's safety stop comes that much before the run's end
WRAP_TRIANGLES_PLAN = 500_000


def reserve_seconds(wall_triangles: int) -> float:
    """The seconds the last rung is planned to take on a wall of `wall_triangles` (counts and fixed rates only)."""
    from meshpipeline.engines.bodyfit.wrapped_run import TETS_CELLS_PER_WALL_TRIANGLE
    return FIXED_S + TETS_CELLS_PER_WALL_TRIANGLE * max(0, int(wall_triangles)) / FILL_CELLS_PER_S


def sound(r: dict | None) -> bool:
    """A route entry whose mesh was checked with no broken cell."""
    if not r:
        return False
    return "mesh_ok" in r and not r.get("fatal")


def words(why: str, mended: dict | None = None) -> str:
    """The sentence the user reads with a last-rung mesh."""
    said = ("The wall layers and the cube fill could not be built on this part"
            + (f" ({why})" if why else "")
            + ", so the air is filled with plain tetrahedra from the wall, with no wall layers.")
    if mended and int(mended.get("triangles_taken_out") or 0):
        said += " " + floor_words(int(mended["triangles_taken_out"]))
    return said


def floor_words(n: int) -> str:
    """LAD-cfd-tmp61's sentence: wall faces lying flat on the floor taken out."""
    return (f"{n} small wall face{'s' if n != 1 else ''} lying flat on the floor under the body "
            f"{'were' if n != 1 else 'was'} taken out where the fill could not start (the floor covers {'them' if n != 1 else 'it'}).")


def run(ws: Path, spec: dict, record: dict, *, route_fn: Callable[..., dict], bashrc: str, deadline: float,
        threads: int, log_lines: list, why: str = "") -> dict | None:
    """The last rung: T, then T1; a fill that names where it stopped gets the wall mended there and runs once more.
    Returns the sound entry (its mesh in constant/polyMesh) or None. record["last_rung"] says what was tried."""
    from meshpipeline.engines.bodyfit import hexcore as HX
    from meshpipeline.engines.bodyfit import wall_spot_mend as WM
    out: dict = {"rule": RULE, "tries": [], "why_first": why}
    record["last_rung"] = out
    mended_all: dict = {"spots": 0, "triangles_taken_out": 0}
    t0 = time.monotonic()
    for route in ROUTES:
        mends = 0
        while True:
            r = route_fn(ws, route, spec, bashrc=bashrc, deadline=deadline, threads=threads, filler=HX.TETS)
            r["filler"] = HX.TETS
            out["tries"].append({k: r.get(k) for k in ("route", "why", "mesh_ok", "fatal", "cells", "seconds",
                                                        "fill_points_mm", "stopped") if r.get(k) not in (None, [])})
            record.setdefault("routes", []).append({k: v for k, v in r.items() if k != "quality"})
            log_lines.append(f"[bodyfit] last rung {route}: "
                             + ("mesh OK" if sound(r) else str(r.get("why") or r.get("fatal") or "no mesh")))
            if sound(r):
                r["filler_why"] = HX.WHY_STOP
                r["filler_words"] = "the layers and the cube fill could not be built on this part"
                out.update(route=route, delivered=True, seconds=round(time.monotonic() - t0, 1),
                           mended=mended_all if mended_all["spots"] else None,
                           words=words(why, mended_all))
                return r
            pts = r.get("fill_points_mm") or []
            if r.get("stopped") or not pts or mends >= MEND_TRIES:
                break
            # the wall mended where the fill stopped, then the same fill once more on the changed wall
            try:
                got = WM.mend(ws, spec, pts)
            except Exception as exc:  # noqa: BLE001 - a mend that stops is no change; the next rung is tried
                got = {"changed": False, "why": f"{type(exc).__name__}: {str(exc)[:160]}"}
            out.setdefault("mends", []).append(got)
            if not got.get("changed"):
                break
            mends += 1
            mended_all["spots"] += int(got.get("spots") or 0)
            mended_all["triangles_taken_out"] += int(got.get("triangles_taken_out") or 0)
    out.update(delivered=False, seconds=round(time.monotonic() - t0, 1))
    return None


__all__ = ["FILL_CELLS_PER_S", "FIXED_S", "MEND_TRIES", "ROUTES", "RULE", "WRAP_TRIANGLES_PLAN", "floor_words",
           "reserve_seconds", "run", "sound", "words"]
