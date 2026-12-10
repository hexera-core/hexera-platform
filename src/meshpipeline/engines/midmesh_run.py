# Responsibility: THE MID-MESH RUN (MIDMESH, lab route, not wired into the product yet): a thin-walled part (a STEP
# solid, or an IGES file of both skins) meshed as a shell WITHOUT a CAD mid-surface - the master skin (cad/midmesh)
# meshed by the product's own surface route (engines/surface_run: sewing, clean-up, the shell mesher with its feature
# layout, the writers), every node moved half a wall in just before the files are written, each node carrying its
# measured wall (CQUAD4 T1..T4). Writes midmesh.json beside the surface run's records: the plan, the move, the checks
# and the quality measured on the moved mesh.
# Boundaries: one part per call, in the caller's process (the shell mesher forks its own children). Writes only into
# the workspace. Never raises: a failure is said in midmesh.json.
# Collaborates with: cad/midmesh.py, engines/surface_run.py, engines/shell_run.py (name_parts: the hook point),
# engines/shell_quality.py, engines/gmsh/shell_features.py (irregular nodes).
from __future__ import annotations

import json
import logging
import math
import os
import time
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RECORD = "midmesh.json"
SKIN = "skin.brep"
#: the skin mesh and the moved mesh kept for the lab's pictures (nodes, elements)
MESHES = "midmesh_meshes.npz"
#: each node's move, coded in MESHES
HOW = {"normal": 0, "corner": 1, "junction": 2, "none": 3, "capped": 4}


def _rebuild(mesh, xyz, elements, kept):
    """The ShellMesh on merged nodes: elements (node lists, old element indices `kept`) re-sorted quads first, every
    per-element list and group carried."""
    from meshpipeline.engines.shell_mesh import ShellMesh

    quads = [(e, k) for e, k in zip(elements, kept, strict=True) if len(e) == 4]
    trias = [(e, k) for e, k in zip(elements, kept, strict=True) if len(e) == 3]
    order = [k for _e, k in quads] + [k for _e, k in trias]
    new_of = -np.ones(mesh.n_elements, dtype=int)
    new_of[order] = np.arange(len(order))

    def pick(arr):
        if arr is None:
            return None
        return [arr[k] for k in order] if isinstance(arr, list) else np.asarray(arr)[order]

    groups = {}
    for name, ids in (mesh.groups or {}).items():
        got = new_of[np.asarray(ids, dtype=int)]
        groups[name] = got[got >= 0]
    return ShellMesh(xyz=np.asarray(xyz, dtype=float),
                     quads=np.array([e for e, _k in quads], dtype=int).reshape(-1, 4),
                     trias=np.array([e for e, _k in trias], dtype=int).reshape(-1, 3),
                     wall=pick(mesh.wall), mid=pick(list(mesh.mid)), part=pick(list(mesh.part)), groups=groups,
                     node_wall=None, varies=pick(mesh.varies), zoffs=pick(mesh.zoffs), notes=list(mesh.notes),
                     part_names=dict(mesh.part_names))


def _merge(mesh, moved, skin_xyz, size_mm: float):
    """MIDMESH-5: the junction nodes made one where they meet; flat elements left on a junction dropped; the mesh
    rebuilt in place. Returns (moved, skin_xyz, record) on the merged nodes."""
    from meshpipeline.cad import midmesh as mm

    conn = mesh.elements()
    among = np.array([h == "junction" for h in moved.how])
    if not among.any():
        return moved, skin_xyz, {}
    xyz, els, old_to_new, kept = mm.merge_close(mesh.xyz, conn, among, mm.MERGE_SIZE * size_mm)
    flat = 0
    keep_e, keep_k = [], []
    for e, k in zip(els, kept, strict=True):
        P = xyz[e]
        a = 0.5 * np.linalg.norm(np.cross(P[2] - P[0], (P[1] - P[0]) if len(e) == 3 else (P[3] - P[1])))
        if a <= 1e-3 * size_mm ** 2:
            flat += 1
            continue
        keep_e.append(e)
        keep_k.append(k)
    new = _rebuild(mesh, xyz, keep_e, keep_k)
    for name in ("xyz", "quads", "trias", "wall", "mid", "part", "groups", "varies", "zoffs"):
        setattr(mesh, name, getattr(new, name))
    first: dict[int, int] = {}
    for i, j in enumerate(old_to_new.tolist()):
        if j >= 0 and j not in first:
            first[j] = i
    pick = [first[j] for j in range(len(xyz))]
    m2 = mm.Moved(xyz=xyz, wall=moved.wall[pick], r_err=moved.r_err[pick], how=[moved.how[i] for i in pick],
                  faces_of=[moved.faces_of[i] for i in pick], counts=moved.counts)
    return m2, skin_xyz[pick], {"merged_nodes": int(len(old_to_new) - len(xyz)),
                                "dropped_elements": int(len(conn) - len(keep_e)), "flat_dropped": flat}


def apply(mesh, p, *, size_mm: float, ws: Path) -> dict:
    """MIDMESH-3..6 on the mesh of the skin, in place: nodes moved, nodal walls set; returns the record's part."""
    from meshpipeline.cad import midmesh as mm
    from meshpipeline.engines import shell_quality
    from meshpipeline.engines.gmsh import shell_features as SF

    t0 = time.time()
    pr = mm.Probes(p)
    skin_xyz = np.array(mesh.xyz, dtype=float)
    moved = mm.move_nodes(skin_xyz, p, pr)
    t_move = time.time() - t0
    mesh.xyz = moved.xyz
    moved, skin_xyz, zipped = _merge(mesh, moved, skin_xyz, size_mm)
    wall = np.array(moved.wall, dtype=float)
    bad = ~np.isfinite(wall)
    if bad.any():
        wall[bad] = float(np.nanmedian(wall)) if np.isfinite(wall).any() else p.t_med
    mesh.node_wall = wall
    conn = mesh.elements()
    mesh.varies = np.ones(len(conn), dtype=bool)
    mesh.wall = np.array([float(wall[np.asarray(e)].mean()) for e in conn])
    chk = mm.checks(skin_xyz, moved, conn, p, pr, size_mm=size_mm)
    q = shell_quality.measure(mesh)
    try:
        irr = float(SF.irregular_per100(mesh))
    except Exception:  # noqa: BLE001 - not read
        irr = None
    np.savez_compressed(ws / MESHES, skin=skin_xyz, xyz=mesh.xyz, quads=mesh.quads, trias=mesh.trias, wall=wall,
                        how=np.array([HOW.get(h, 9) for h in moved.how]))
    return {"move": {**moved.counts, "seconds": round(t_move, 1)}, "zip": zipped,
            "checks": chk, "quality_moved": _small(q), "irregular_per100": irr,
            "elements": int(mesh.n_elements), "quads": int(len(mesh.quads)), "trias": int(len(mesh.trias)),
            "tria_share": round(len(mesh.trias) / max(mesh.n_elements, 1), 4),
            "wall_mm": [round(float(np.min(wall)), 3), round(float(np.median(wall)), 3), round(float(np.max(wall)), 3)]}


def _small(q: dict) -> dict:
    keep = {}
    for k, v in (q or {}).items():
        if isinstance(v, (int, float, str, bool)) or v is None:
            keep[k] = v
        elif isinstance(v, dict) and len(json.dumps(v, default=float)) < 4000:
            keep[k] = v
    return keep


#: MIDMESH-9: A FACE THAT HANGS THE MESHER ONCE IS SET ASIDE AT ONCE. A master face gmsh holds past SHMESH-71's
#: watchdog before the first whole mesh stops the skin mesh there; it gives its place to its partner (the wall's other
#: side: the same mid-surface) and the skin is meshed again - at most HUNG_ROUNDS times, then the mesher leaves out
#: what still hangs. Its watchdog ladder is off in this route (HUNG_LADDER: no rung): a face it cannot swap is left
#: out at its first trip, said. The air spring: two B-spline faces under its cut-out, each meshed alone, hung beside
#: their neighbours 7-8 times (~290 s) and left a floating strip; on some runs a rung hung past the 15-minute cap
HUNG_ROUNDS = 3
HUNG_LADDER: tuple = ()
#: MIDMESH-11: THE WHOLE RUN FITS THE PRODUCT'S 15 MINUTES. Unless the runner set its own stop (SHMESH-31g), the skin
#: mesh of every round must end RUN_LIMIT_S after the run started less MOVE_RESERVE_S (the node move, the checks and
#: the mid-surface after it) - the shell mesher's quality passes and candidates then use only what is left. The air
#: spring took 961 s: 77 s lost to the hung face, then a skin mesh given its own full 900 s, then an 85 s move
#: (lab: HEXERA_MIDMESH_RUN_S sets it; 0 is no limit but the mesher's own)
RUN_LIMIT_S = float(os.environ.get("HEXERA_MIDMESH_RUN_S", "900"))
MOVE_RESERVE_S = 100.0
#: MIDMESH-12 (lab only): HEXERA_MIDMESH_LAB_S > 0 gives the whole run that many seconds instead - the route's stop and
#: the shell mesher's own limit (MESH_DEADLINE_S) both - so the layout-first mesh can be seen however long it takes
LAB_S = float(os.environ.get("HEXERA_MIDMESH_LAB_S", "0"))


#: MIDMESH-13: THE SKIN IS MESHED WITH A DEFAULT LAYOUT PLAN (SHMESH-181), the way a person sets up a shell mesh
#: before meshing it: rows across every narrow strip (fillets, bends, groove walls) and across every band (a four-sided
#: face, no hole in it, its two long sides at least BAND_RATIO times its two short ones: a groove floor, a flange
#: ring), rows about the element size wide; with "rings", RINGS rings round every round hole that has room (the mesher
#: would put a washer there), each ring about as wide as the rim's spacing so its quads are square, one ring where two
#: do not fit inside RING_ROOM of the room to the nearest edge, feature line or half-way to the next hole. General
#: rules only: read from describe_layout's draft, never from a face id. The mesher holds every wish inside the user's
#: limits and says in applied["layout"] what it met, changed or could not do; the judge may still set the plan's whole
#: mesh aside (said). HEXERA_MIDMESH_PLAN: "off" (no plan: as before), "rows" (default), "rings" (rows and rings).
PLAN_MODE = os.environ.get("HEXERA_MIDMESH_PLAN", "rows").strip().lower()
BAND_RATIO = 3.0
#: a band's two long sides (and its two short ones) within this share of each other
BAND_EVEN = 0.6
#: a strip narrower than this share of its face's size is a sliver: left to the mesher
STRIP_MIN_SHARE = 0.25
#: SHMESH-191: ONE ring - the founder's concentric washer - in one or two even layers per hole (washer_layers)
RINGS = 1
RING_ROOM = 0.85


#: MIDMESH-14: a big hole's rings (one past the mesher's washer limit) take the count their OUTER circle needs: elements
#: there at most OUTER_MATCH times the face's size, the rim's no shorter than RIM_LEAST of it. Its count by the rim
#: alone (a size long there) left the outer ring's elements 1.7 sizes long on a real 20 mm hole, and the face's mesh met
#: them with a full circle of triangles.
OUTER_MATCH = 1.15
RIM_LEAST = 0.6
#: ... OFF by default: unproven on the real part (its run had more triangles in all)
OUTER_COUNT = False


def _outer_count(d_mm: float, size: float, n: int) -> int:
    """MIDMESH-14: the even count round a hole of diameter d_mm whose RINGS rings (each as wide as the rim's spacing)
    end in elements about the face's size long (see OUTER_MATCH), from n up."""
    r = 0.5 * d_mm

    def outer(k: int) -> float:
        return 2 * math.pi * (r + RINGS * math.pi * d_mm / k) / k

    n += n % 2
    while outer(n) > OUTER_MATCH * size and math.pi * d_mm / (n + 2) >= RIM_LEAST * size:
        n += 2
    return n


def default_plan(draft: dict, mode: str = "rows", notes: list | None = None) -> dict:
    """MIDMESH-13: the default layout plan for a skin from describe_layout's draft (see PLAN_MODE). `notes` gets
    each hole given fewer than RINGS rings, and why."""
    plan: dict = {"strips": {}}
    size_of = {f["id"]: (f.get("default") or {}).get("size_mm") for f in draft.get("faces") or []}
    holed = {h.get("face") for h in draft.get("holes") or []}
    strip_ids = {s["id"] for s in draft.get("strips") or []}
    for s in draft.get("strips") or []:
        size = size_of.get(s["id"])
        rows = (s.get("default") or {}).get("rows")
        if not size or not rows or float(s.get("width_mm") or 0.0) < STRIP_MIN_SHARE * float(size):
            continue
        plan["strips"][s["id"]] = {"rows": max(1, int(rows))}
    for f in draft.get("faces") or []:
        sides, size = f.get("sides_mm"), size_of.get(f["id"])
        if (not f.get("four_sided") or f["id"] in strip_ids or f["id"] in holed or not size or not sides
                or len(sides) != 4):
            continue
        a, b = (sides[0], sides[2]), (sides[1], sides[3])
        longs, shorts = (a, b) if sum(a) >= sum(b) else (b, a)
        if min(shorts) < STRIP_MIN_SHARE * float(size) or min(longs) < BAND_RATIO * max(shorts):
            continue
        if min(longs) < BAND_EVEN * max(longs) or min(shorts) < BAND_EVEN * max(shorts):
            continue
        plan["strips"][f["id"]] = {"rows": max(2, int(round(0.5 * sum(shorts) / float(size))))}
    if mode == "rings":
        from meshpipeline.engines.gmsh import shell_first_washer as SFW
        plan["holes"] = {}
        for h in draft.get("holes") or []:
            d = h.get("default") or {}
            why = str(d.get("why") or "")
            size = size_of.get(h.get("face"))
            if int(d.get("rings") or 0) and d.get("count"):
                n = int(d["count"])
            elif why.startswith("larger than the washer limit") and size:
                # (SHMESH-184: the washer limit is a default the plan overrides - elements about a size long round it)
                n = max(8, int(math.ceil(math.pi * float(h["diameter_mm"]) / float(size))))
                if OUTER_COUNT:
                    n = _outer_count(float(h["diameter_mm"]), float(size), n)
            else:
                if notes is not None:
                    notes.append({"hole": h["id"], "rings": 0, "why": why or "no washer by the mesher's own rules"})
                continue
            n += n % 2
            pitch = math.pi * float(h["diameter_mm"]) / n
            room = min([float(h[k]) for k in ("to_edge_mm", "to_line_mm") if h.get(k) is not None]
                       + ([0.5 * float(h["to_hole_mm"])] if h.get("to_hole_mm") is not None else []) or [math.inf])
            rings = next((k for k in range(RINGS, 0, -1) if k * pitch <= RING_ROOM * room), 0)
            if rings:
                # (SHMESH-191: its washer's layers by the fastener rule, the plan's to change)
                lay = SFW.layers_for(float(h["diameter_mm"]),
                                     min([float(h[k]) for k in ("to_edge_mm", "to_line_mm") if h.get(k) is not None]
                                         or [math.inf]),
                                     float(size or pitch),
                                     float(h["to_hole_mm"]) if h.get("to_hole_mm") is not None else math.inf,
                                     round_=h.get("shape") == "round")
                plan["holes"][h["id"]] = {"rings": rings, "ring_mm": round(rings * pitch, 3), "count": n,
                                          "washer_layers": lay}
            if rings < RINGS and notes is not None:
                notes.append({"hole": h["id"], "rings": rings,
                              "why": f"room for {rings} ring(s) {pitch:.2f} mm wide: {room:.2f} mm to the nearest "
                                     "edge, feature line or half-way to the next hole"})
    return plan


def _plan_hook(orig, mode: str, said: dict):
    """SA.mesh_run with the default layout plan (MIDMESH-13) where its caller gave none; the draft, the plan and the
    mesher's report of it kept in `said`. A draft that cannot be made is the mesh with no plan (said)."""

    def mesh_run(out_dir, *a, **k):
        if mode not in ("rows", "rings") or k.get("plan") is not None:
            return orig(out_dir, *a, **k)
        from meshpipeline.cad import midsurface as ms
        from meshpipeline.engines.gmsh import shell_layout as SL

        t0 = time.time()
        try:
            out = Path(out_dir)
            record = k.get("record") or json.loads((out / ms.RECORD_FILE).read_text())
            brep = Path(k["surface"]) if k.get("surface") is not None else out / ms.SURFACE_FILE
            draft = SL.describe_layout(brep, record, k.get("requirements"), float(k.get("mm_per_unit") or 1.0))
            said["holes_short"] = []
            k["plan"] = default_plan(draft, mode, said["holes_short"])
            said["plan"] = k["plan"]
            said["draft_holes"] = [{x: h.get(x) for x in ("id", "face", "shape", "diameter_mm", "to_edge_mm",
                                                          "to_hole_mm", "to_line_mm", "at", "default")}
                                   for h in draft.get("holes") or []]
        except Exception as exc:  # noqa: BLE001 - the mesh with no plan, said
            logger.warning("midmesh: no layout plan (%s)", exc)
            said["no_plan"] = f"{type(exc).__name__}: {str(exc)[:200]}"
        said["draft_s"] = round(time.time() - t0, 1)
        mesh, applied = orig(out_dir, *a, **k)
        said["report"] = (applied or {}).get("layout")
        return mesh, applied

    return mesh_run


class _Hung(BaseException):
    """MIDMESH-9: gmsh hung on skin face `face` (index into the plan's faces): the skin mesh is stopped (a
    BaseException: the surface route's own Exception catches never swallow it)."""

    def __init__(self, face: int, centre, area: float) -> None:
        super().__init__(face)
        self.face, self.centre, self.area = face, centre, area


def run(workspace: Path | str, path: Path | str, *, mm_per_unit: float = 1.0, requirements: dict | None = None,
        target: dict | None = None, size_mm: float | None = None) -> dict:
    """The mid-mesh of the part in `path` into `workspace`. Returns midmesh.json's record."""
    from meshpipeline.cad import midmesh as mm
    from meshpipeline.cad import surface_model as sm
    from meshpipeline.cad.scout import read_cad
    from meshpipeline.engines import shell_run, surface_run

    ws = Path(workspace)
    ws.mkdir(parents=True, exist_ok=True)
    started = time.time()
    rec: dict = {"rule": mm.RULE, "made": False, "part": str(path)}
    try:
        shape = read_cad(Path(path))
        asked = size_mm or ((requirements or {}).get("sizes") or {}).get("global_mm")
        p = mm.plan(shape, mm_per_unit=mm_per_unit, meshes=face_mesher(asked, mm_per_unit) if PROBE_S > 0 else None)
        rec["plan"] = p.summary()
        rec["plan_s"] = round(time.time() - started, 1)
        if not p.master:
            rec["why"] = "no thin wall found: " + "; ".join(p.notes)
            return rec
        from OCP.BRepTools import BRepTools

        from meshpipeline.engines.gmsh import shell_adapter as SA

        size = float(size_mm or ((requirements or {}).get("sizes") or {}).get("global_mm") or 2.0 * p.t_med)
        got: dict = {}
        orig_name, orig_read, orig_two = shell_run.name_parts, sm.read, surface_run.TWO_SKINS
        orig_child, orig_ladder = SA._mesh_shell_child, SA.FACE_LADDER
        orig_mesh_run = SA.mesh_run
        lay: dict = {}
        whole = [False]

        def hooked(mesh, ws_):
            try:
                got.update(apply(mesh, p, size_mm=size, ws=ws))
            except Exception as exc:  # noqa: BLE001 - said; the skin mesh is written as it is
                logger.exception("midmesh: the move failed")
                got["error"] = f"{type(exc).__name__}: {str(exc)[:300]}"
            return orig_name(mesh, ws_)

        def read(*a, **k):
            if k.get("hole_max_mm") is None:
                k["hole_max_mm"] = p.t_med        # a punched hole is no narrower than the wall: never filled
            return orig_read(*a, **k)

        def child(*a, **k):
            # MIDMESH-9: a master face gmsh hangs on before the first whole mesh is swapped to its partner at once
            back = orig_child(*a, **k)
            if back[0] == "ok":
                whole[0] = True
            elif back[0] == "trip" and not whole[0]:
                try:
                    c_, a_ = back[1][1][:2]
                    f = mm.face_at(p, c_, float(a_))
                except Exception:  # noqa: BLE001 - not found: the mesher leaves it out
                    f = None
                if f is not None and f in p.master and f < p.n0 and f not in p.hung:
                    raise _Hung(f, c_, float(a_))
            return back

        hung: list[dict] = []
        shell_run.name_parts, sm.read, surface_run.TWO_SKINS = hooked, read, False
        SA._mesh_shell_child, SA.FACE_LADDER = child, HUNG_LADDER
        SA.mesh_run = _plan_hook(orig_mesh_run, PLAN_MODE, lay)
        env_was = {k: os.environ.get(k) for k in (SA.SHELL_END_ENV, SA.SHELL_CAP_ENV)}
        deadline_was = SA.MESH_DEADLINE_S
        if LAB_S > 0:
            # MIDMESH-12 (lab): the run's own long limit, for the mesher too
            SA.MESH_DEADLINE_S = max(float(deadline_was), LAB_S)
            os.environ[SA.SHELL_END_ENV] = os.environ[SA.SHELL_CAP_ENV] = f"{started + LAB_S - MOVE_RESERVE_S:.0f}"
        elif RUN_LIMIT_S > 0 and env_was[SA.SHELL_END_ENV] is None:
            # MIDMESH-11: every round's mesh ends before the run's own limit, the move kept time for
            end = f"{started + RUN_LIMIT_S - MOVE_RESERVE_S:.0f}"
            os.environ[SA.SHELL_END_ENV] = end
            if env_was[SA.SHELL_CAP_ENV] is None:
                os.environ[SA.SHELL_CAP_ENV] = end
        try:
            for _round in range(HUNG_ROUNDS + 1):
                BRepTools.Write_s(mm.skin(p), str(ws / SKIN))
                whole[0] = False
                got.clear()
                t_r = time.time()
                try:
                    srec = surface_run.run(ws, ws / SKIN, mm_per_unit=mm_per_unit, thickness_mm=p.t_med,
                                           said_shell=True, requirements=requirements, target=target)
                except _Hung as h:
                    swapped = mm.set_aside(p, {h.face})
                    hung.append({"face": h.face + 1, "area_mm2": round(h.area * p.mm ** 2, 1),
                                 "centre_mm": [round(float(v) * p.mm, 1) for v in h.centre],
                                 "swapped": bool(swapped), "lost_s": round(time.time() - t_r, 1)})
                    logger.warning("midmesh: gmsh hung on Face_%d (%.0f mm2) beside its neighbours: %s (MIDMESH-9)",
                                   h.face + 1, h.area * p.mm ** 2,
                                   "meshed from the wall's other side" if swapped else "left out")
                    if _round == HUNG_ROUNDS - 1:
                        SA._mesh_shell_child = orig_child      # (the last round: the mesher leaves out what hangs)
                    continue
                break
        finally:
            shell_run.name_parts, sm.read, surface_run.TWO_SKINS = orig_name, orig_read, orig_two
            SA._mesh_shell_child, SA.FACE_LADDER = orig_child, orig_ladder
            SA.mesh_run = orig_mesh_run
            SA.MESH_DEADLINE_S = deadline_was
            for k_, v_ in env_was.items():
                if v_ is None:
                    os.environ.pop(k_, None)
                else:
                    os.environ[k_] = v_
        if lay:
            rec["layout"] = {"mode": PLAN_MODE, **lay}
        if hung:
            rec["hung"] = hung
            rec["plan"] = p.summary()
        rec.update(got)
        rec["made"] = bool(srec.get("made")) and "error" not in got and "checks" in got
        rec["why"] = srec.get("why") if not srec.get("made") else got.get("error")
        rec["surface"] = {k: srec.get(k) for k in ("elements", "quads", "trias", "open_edges", "free_edges", "mesh_s")}
        if rec["made"]:
            rec["midsurface"] = write_midsurface(p, ws)
    except Exception as exc:  # noqa: BLE001 - said in the record
        logger.exception("midmesh: run failed")
        rec["why"] = f"{type(exc).__name__}: {str(exc)[:300]}"
    rec["seconds"] = round(time.time() - started, 1)
    (ws / RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    return rec


#: the surface route's own midsurface.brep is the skin the mesh was made on (half a wall off the mid-mesh): kept as
SKIN_MESHED = "skin_meshed.brep"
#: the mid-mesh's nodes read against the offset faces at most this many of them (a sample, evenly spread)
GAP_SAMPLES = 600


def write_midsurface(p, ws: Path) -> dict:
    """ws/midsurface.brep = the master faces offset half a wall (cad/midmesh.mid_faces), so tools that put new nodes
    on "the mid-surface" (engines/gmsh/shell_region_tools.load_run) use the surface the mid-mesh lies on; the skin
    the surface route wrote there is kept as SKIN_MESHED. Returns what was written and how far the mid-mesh's own
    nodes lie from it (mm: median, 99th percentile, max over a sample)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepTools import BRepTools
    from OCP.gp import gp_Pnt

    from meshpipeline.cad import midmesh as mm

    out: dict = {}
    mid = ws / "midsurface.brep"
    if mid.exists():
        mid.replace(ws / SKIN_MESHED)
    comp, made = mm.mid_faces(p)
    BRepTools.Write_s(comp, str(mid))
    out.update(made)
    try:
        xyz = np.load(ws / MESHES)["xyz"] / p.mm
        pick = xyz[np.linspace(0, len(xyz) - 1, min(GAP_SAMPLES, len(xyz))).astype(int)]
        gaps = []
        for x in pick:
            ds = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, x))).Vertex(), comp)
            if ds.IsDone() and ds.NbSolution() > 0:
                gaps.append(float(ds.Value()) * p.mm)
        if gaps:
            g = np.asarray(gaps)
            out["node_gap_mm"] = {"median": round(float(np.median(g)), 4),
                                  "p99": round(float(np.percentile(g, 99)), 4), "max": round(float(g.max()), 4),
                                  "read": len(g)}
    except Exception as exc:  # noqa: BLE001 - the file is written; the measure is said missing
        out["node_gap_mm"] = f"not read: {type(exc).__name__}"
    return out


#: MIDMESH-8: each master face is meshed alone first (the product's 2D algorithm and recombination, the run's size),
#: in forked children PROBE_PAR at a time, each stopped after PROBE_S: a face that hangs or fails is swapped. Off
#: unless HEXERA_MIDMESH_PROBE_S is set: on the air spring every face meshed alone (its two hangs happen only beside
#: its neighbours) and the probe cost 43 s
PROBE_S = float(os.environ.get("HEXERA_MIDMESH_PROBE_S", "0"))   # off by default: see MIDMESH-8 in RULES
PROBE_PAR = 8


def _probe_one(face, size: float, path: str) -> None:
    """In a forked child: mesh one face alone; exit 0 when it made elements."""
    import os

    code = 1
    try:
        import gmsh
        from OCP.BRepTools import BRepTools

        from meshpipeline.engines.gmsh import shell_adapter as SA

        BRepTools.Write_s(face, path)
        gmsh.initialize(["-noenv"], readConfigFiles=False)
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(path)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.MeshSizeMin", 0.5 * size)
        gmsh.option.setNumber("Mesh.MeshSizeMax", size)
        gmsh.option.setNumber("Mesh.Algorithm", SA.ALGORITHM)
        gmsh.option.setNumber("Mesh.RecombineAll", 1)
        gmsh.option.setNumber("Mesh.RecombinationAlgorithm", SA.RECOMBINATION)
        gmsh.model.mesh.generate(2)
        _t, tags, _n = gmsh.model.mesh.getElements(2)
        code = 0 if sum(len(x) for x in tags) > 0 else 1
    except Exception:  # noqa: BLE001, S110 - a face that throws does not mesh
        code = 1
    os._exit(code)


def face_mesher(size_mm: float | None, mm_per_unit: float):
    """MIDMESH-8: meshes(faces, ids, t_mm) -> the ids whose face meshes alone within PROBE_S at the run's size (the
    size asked, else two walls) (Linux fork; elsewhere every face is taken to mesh)."""
    import multiprocessing as mp
    import tempfile

    def meshes(faces: list, ids: list[int], t_mm: float) -> set[int]:
        if "fork" not in mp.get_all_start_methods() or not ids:
            return set(ids)
        size = float(size_mm or 2.0 * t_mm) / float(mm_per_unit)
        ctx = mp.get_context("fork")
        ok: set[int] = set()
        with tempfile.TemporaryDirectory(prefix="midmesh_probe_") as d:
            todo = list(ids)
            running: dict[int, tuple] = {}
            while todo or running:
                while todo and len(running) < PROBE_PAR:
                    k = todo.pop(0)
                    pr = ctx.Process(target=_probe_one, args=(faces[k], size, f"{d}/f{k}.brep"))
                    pr.start()
                    running[k] = (pr, time.monotonic())
                for k, (pr, t0) in list(running.items()):
                    if not pr.is_alive():
                        pr.join()
                        if pr.exitcode == 0:
                            ok.add(k)
                        del running[k]
                    elif time.monotonic() - t0 > PROBE_S:
                        pr.kill()
                        pr.join()
                        del running[k]
                time.sleep(0.05)
        return ok

    return meshes


def main(argv: list[str] | None = None) -> int:
    """midmesh_run <workspace> <part> [mm_per_unit] [requirements.json]"""
    import sys

    a = list(sys.argv[1:] if argv is None else argv)
    req = None
    if len(a) > 3 and a[3]:
        from meshpipeline.engines import shell_run

        Path(a[0]).mkdir(parents=True, exist_ok=True)
        (Path(a[0]) / "mesh_requirements.json").write_text(Path(a[3]).read_text())
        req = shell_run.requirements_in(a[0])
    rec = run(a[0], a[1], mm_per_unit=float(a[2]) if len(a) > 2 else 1.0, requirements=req)
    print(json.dumps({k: rec.get(k) for k in ("made", "why", "seconds", "elements", "tria_share", "checks")},
                     default=float))
    return 0 if rec.get("made") else 1


if __name__ == "__main__":
    raise SystemExit(main())
