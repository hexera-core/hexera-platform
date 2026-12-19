# Responsibility: The gmsh-only CFD route for the engineer: the wall meshed by gmsh to the engineer's sizes, gmsh prism boundary layers on the whole wall, tetrahedra filling a far-field box, named patches, and an OpenFOAM case (gmshToFoam + checkMesh) where OpenFOAM is installed.
# Owns: the child program (`python -m meshpipeline.engineer.routes.gmsh_cfd build <job.json>`) and its parent runner.
# Boundaries: the same steps as hex core's route A (engines/bodyfit/bodyfit_mesh.volume without the cube fill): a wall
#             surface, geo.extrudeBoundaryLayer, a tetrahedral fill. It carries commands out and measures; the
#             far-field box and the far cell size are route defaults stated in the build's notes unless commanded.
# Collaborates with: engineer/gmsh_sizes.py (wall sizes), engineer/gmsh_facts.py, engineer/routes/gmsh_fea.py (scene facts), engines/bodyfit/foam_exec.py (OpenFOAM).
from __future__ import annotations

import json
import shutil
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any

from meshpipeline.engineer.routes.base import STALL_S, STALLED, BuildResult, run_child, run_watched, write_json
from meshpipeline.engineer.routes.gmsh_fea import GmshFea

MODULE = "meshpipeline.engineer.routes.gmsh_cfd"
#: the far-field box in body lengths (upstream, downstream, each side) and the far cell as a share of the body length,
#: unless the engineer commands them (a size on a region box sets the far cell)
UPSTREAM, DOWNSTREAM, SIDES = 3.0, 6.0, 3.0
FAR_CELL_SHARE = 0.5
#: gmsh's tetrahedra come out coarser than its size field: the median element size (each element's mean edge, the
#: product's measure) was 1.345x the field value inside a box, sphere, point, cylinder and cone alike at 2-12 mm
#: (1.33-1.40; 18 Dec lab, the wing on this route, Delaunay 3D + Optimize). A region's field asks this much finer so
#: the size the engineer asked is the size that lands - and the row says what was measured.
TET_EDGE_PER_FIELD = 1.345
#: a region whose measured median is within this share of the asked size is said to be at it
REGION_LAND_TOL = 0.05


def flow_of(controls: list[dict[str, Any]], extent) -> tuple[int, int, str]:
    """(axis, sign, words): the commanded flow direction, else along the body's longest side (+)."""
    for c in reversed(controls):
        if c.get("op") == "flow" and str(c.get("direction") or "x")[-1:] in ("x", "y", "z"):
            d = str(c["direction"])
            return "xyz".index(d[-1]), (-1 if d.startswith("-") else 1), f"the flow runs along {d} as commanded"
    ax = int(max(range(3), key=lambda i: float(extent[i])))
    return ax, 1, (f"the flow runs along +{'xyz'[ax]}, the body's longest side (no direction was set; "
                   "set_flow changes it)")


class GmshCfd(GmshFea):
    """CFD on gmsh alone: prism layers on the wall, tetrahedra in the air, an OpenFOAM case."""

    name = "gmsh_cfd"
    purpose = "cfd"
    module = MODULE

    @staticmethod
    def floor_lines() -> list[dict[str, Any]]:
        """CFD's floor is not the FEA shape floor: thin wall prisms sit far below minSICN 0.1 by design. Only an
        inverted element is a fail on every mesh; the case's own check (checkMesh) runs in the build."""
        return [{"id": "valid", "says": "no inverted elements", "measure": {"what": "inverted"}, "at_most": 0}]

    def build(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], *,
              stall_s: float = STALL_S) -> BuildResult:
        out = run_dir / "builds" / build_id
        job = {"cad": self.cad, "unit_to_mm": self.k, "out": str(out), "controls": controls,
               "scene": str(run_dir / "scene" / "scene.json"), "threads": self.threads}
        write_json(out / "job.json", job)
        code, seconds, tail = run_child(self.module, ["build", str(out / "job.json")], stall_s=stall_s,
                                        log=out / "build.log", watch=out)
        res_path = out / "result.json"
        if res_path.exists():
            res = json.loads(res_path.read_text(encoding="utf-8"))
            r = BuildResult.from_dict({**res, "build_id": build_id, "seconds": round(seconds, 1)})
            if code != 0 and r.ok:
                r.ok, r.error = False, f"the mesher stopped (exit {code}): {tail}"
            return r
        why = ("it made no progress for a long stretch (nothing new in its log or folder), so it was stopped"
               if code == STALLED else f"the mesher stopped (exit {code})")
        return BuildResult(build_id=build_id, ok=False, seconds=round(seconds, 1), engine=self.name,
                           error=f"{why}: {tail}")


def _outward(X, T):
    """The wall's triangles turned one consistent way, then outward (positive enclosed volume)."""
    import numpy as np

    T = T.copy()
    edge_tris: dict[tuple[int, int], list[int]] = defaultdict(list)
    for i, (a, b, c) in enumerate(T):
        for u, v in ((a, b), (b, c), (c, a)):
            edge_tris[(min(u, v), max(u, v))].append(i)
    seen = np.zeros(len(T), dtype=bool)
    for start in range(len(T)):
        if seen[start]:
            continue
        seen[start] = True
        stack = [start]
        while stack:
            i = stack.pop()
            a, b, c = T[i]
            for u, v in ((a, b), (b, c), (c, a)):
                for j in edge_tris[(min(u, v), max(u, v))]:
                    if j == i or seen[j]:
                        continue
                    ja, jb, jc = T[j]
                    same_way = (u, v) in ((ja, jb), (jb, jc), (jc, ja))
                    if same_way:
                        T[j] = T[j][::-1]
                    seen[j] = True
                    stack.append(j)
    vol = float(np.einsum("ij,ij->i", X[T[:, 0]], np.cross(X[T[:, 1]], X[T[:, 2]])).sum()) / 6.0
    return (T[:, ::-1] if vol < 0 else T), abs(vol)


#: a layer stack never thinner than this share of its height where it is cut back (hex core's MIN_SCALE)
MIN_SCALE = 0.02


def _layer_scale(gmsh, surf: int, total: float, rec: dict[str, Any]) -> int:
    """The layer height per wall node (0-1): hex core's own (engines/bodyfit/bodyfit_mesh._layer_scale: cut where
    layer tops would meet in a corner, where the body is met again within reach, and where a layer-top triangle would
    fold) when it can be imported; else the same corner and fold rules without the gap rays. Returns gmsh's view."""
    try:
        from meshpipeline.engines.bodyfit.bodyfit_mesh import _layer_scale as hexcore_scale
        return int(hexcore_scale(gmsh, surf, total, rec))
    except Exception:      # noqa: BLE001 - no vtk here: the corner and fold rules alone
        pass
    import numpy as np

    tags, xyz, _ = gmsh.model.mesh.getNodes(2, surf, includeBoundary=True)
    idx = {int(t): i for i, t in enumerate(tags)}
    X = xyz.reshape(-1, 3)
    _et, _t, en = gmsh.model.mesh.getElements(2, surf)
    T = np.array([idx[int(v)] for v in en[0]], dtype=np.int64).reshape(-1, 3)
    fn = np.cross(X[T[:, 1]] - X[T[:, 0]], X[T[:, 2]] - X[T[:, 0]])
    N = np.zeros_like(X)
    for k in range(3):
        np.add.at(N, T[:, k], fn)
    N /= np.maximum(np.linalg.norm(N, axis=1)[:, None], 1e-300)
    E = np.unique(np.sort(np.vstack([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1), axis=0)
    d = X[E[:, 1]] - X[E[:, 0]]
    dn = N[E[:, 1]] - N[E[:, 0]]
    dd = np.einsum("ij,ij->i", d, dn)
    l2 = np.einsum("ij,ij->i", d, d)
    tstar = np.where(dd < 0, -l2 / np.where(dd < 0, dd, -1), np.inf)
    sc = np.ones(len(X))
    lim = np.minimum(1.0, 0.4 * tstar / total)
    np.minimum.at(sc, E[:, 0], lim)
    np.minimum.at(sc, E[:, 1], lim)
    for _ in range(5):
        nb = np.ones(len(X)) * 2
        np.minimum.at(nb, E[:, 0], sc[E[:, 1]])
        np.minimum.at(nb, E[:, 1], sc[E[:, 0]])
        sc = np.minimum(sc, 0.5 * (sc + nb))
    sc = np.maximum(sc, MIN_SCALE)
    fnu = fn / np.maximum(np.linalg.norm(fn, axis=1)[:, None], 1e-300)
    A0 = 0.5 * np.linalg.norm(fn, axis=1)
    for _ in range(40):
        Y = X + (total * sc)[:, None] * N
        ft = np.cross(Y[T[:, 1]] - Y[T[:, 0]], Y[T[:, 2]] - Y[T[:, 0]])
        At = 0.5 * np.linalg.norm(ft, axis=1)
        bad = (np.einsum("ij,ij->i", ft, fnu) / np.maximum(2 * At, 1e-300) < 0.5) | (At < 0.2 * A0)
        if not bad.any():
            break
        sc[np.unique(T[bad].ravel())] *= 0.7
    rec["bl_scale_share_reduced"] = float(np.mean(sc < 0.999))
    rec["bl_scale_min"] = float(sc.min())
    vt = gmsh.view.add("blscale")
    gmsh.view.addModelData(vt, 0, "cfd", "NodeData", tags.tolist(), [[float(s)] for s in sc])
    return gmsh.view.getIndex(vt)


def _layers(controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> dict[str, Any] | None:
    got = None
    for c in controls:
        if c.get("op") != "layers":
            continue
        where = c.get("where") or []
        whole = "all" in where or all(str(w).startswith("P") for w in where)
        if int(c.get("count") or 0) == 0:
            got = None
            applied.append({"id": c.get("id"), "op": "layers", "done": True, "note": "no boundary layers"})
            continue
        got = {"count": int(c["count"]), "first_mm": c.get("first_mm"), "growth": float(c.get("growth") or 1.2),
               "total_mm": c.get("total_mm"), "id": c.get("id")}
        applied.append({"id": c.get("id"), "op": "layers", "done": True,
                        "note": f"{got['count']} layers on the whole wall" + (
                            "" if whole else " (this route lays gmsh layers on the whole wall, not on single faces)")})
    return got


def _build(job: dict[str, Any]) -> None:
    import gmsh
    import numpy as np

    from meshpipeline.engineer import gmsh_facts as GF
    from meshpipeline.engineer.gmsh_sizes import Sizer, set_background

    out = Path(job["out"])
    controls = list(job.get("controls") or [])
    scene = json.loads(Path(job["scene"]).read_text(encoding="utf-8"))
    result: dict[str, Any] = {"ok": False, "engine": "gmsh_cfd", "applied": [], "notes": [], "error": ""}
    t0 = time.monotonic()
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 1)
    gmsh.option.setNumber("General.NumThreads", int(job.get("threads") or 2))
    try:
        # 1. the wall: the body's faces meshed to the engineer's sizes
        GF.load(gmsh, job["cad"], float(job.get("unit_to_mm") or 1.0))
        sizer = Sizer(gmsh, scene)
        field = sizer.run(controls)
        result["applied"] += sizer.applied
        set_background(gmsh, field)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        index = {int(t): i for i, t in enumerate(tags)}
        X = xyz.reshape(-1, 3)
        tris = []
        for _d, s in gmsh.model.getEntities(2):
            types, _e, nodes = gmsh.model.mesh.getElements(2, s)
            for t, n in zip(types, nodes, strict=True):
                if int(t) == 2:
                    tris.append(np.array([index[int(v)] for v in n], dtype=np.int64).reshape(-1, 3))
        T = np.vstack(tris)
        used = np.unique(T)
        remap = np.full(len(X), -1, dtype=np.int64)
        remap[used] = np.arange(len(used))
        X, T = X[used], remap[T]
        T, body_vol = _outward(X, T)
        edge = np.linalg.norm(X[T[:, 0]] - X[T[:, 1]], axis=1)
        wall_cell = float(np.median(edge))
        gmsh.finalize()

        # 2. layers on the wall and tetrahedra to the far-field box (hex core's route A, without the cubes)
        lo, hi = X.min(axis=0), X.max(axis=0)
        length = float((hi - lo).max())
        box_lo, box_hi = lo.copy(), hi.copy()
        flow_ax, flow_sign, flow_words = flow_of(controls, hi - lo)
        result["notes"].append(flow_words)
        for c in controls:
            if c.get("op") == "flow":
                result["applied"].append({"id": c.get("id"), "op": "flow", "done": True, "note": flow_words})
        for ax in range(3):
            if ax == flow_ax:
                up, down = (UPSTREAM, DOWNSTREAM) if flow_sign > 0 else (DOWNSTREAM, UPSTREAM)
                box_lo[ax] -= up * length
                box_hi[ax] += down * length
            else:
                box_lo[ax] -= SIDES * length
                box_hi[ax] += SIDES * length
        far = max(FAR_CELL_SHARE * length, 4.0 * wall_cell)
        # a size on a region (a box, a sphere, a point with a radius, a cylinder or a cone in the air: a wake, a gap,
        # a jet) refines the air there, growing back out. Cylinders, cones and points were dropped without a word
        # until 18 Dec (the wall's sizer said them done or "not a part"): every region kind the commands take is built
        from meshpipeline.engineer.gmsh_sizes import REGION_KINDS, region_field
        regions = [(c.get("id"), r, float(c["size_mm"])) for c in controls if c.get("op") == "size"
                   for r in c.get("where") or [] if isinstance(r, dict) and any(k in r for k in REGION_KINDS)]
        result["notes"].append(f"far field: a box {UPSTREAM:g} body lengths upstream, {DOWNSTREAM:g} downstream, "
                               f"{SIDES:g} to each side; far cells {far:.3g} mm (route defaults)")
        growth = next((float(c["rate"]) for c in reversed(controls) if c.get("op") == "growth"), 1.3)
        layers = _layers(controls, result["applied"])
        gmsh.initialize(["-noenv"])
        gmsh.option.setNumber("General.Terminal", 1)
        gmsh.option.setNumber("General.NumThreads", int(job.get("threads") or 2))
        gmsh.model.add("cfd")
        geo = gmsh.model.geo
        wall = gmsh.model.addDiscreteEntity(2)
        gmsh.model.mesh.addNodes(2, wall, (np.arange(len(X)) + 1).tolist(), X.ravel().tolist())
        gmsh.model.mesh.addElementsByType(wall, 2, [], (T + 1).ravel().tolist())
        inner = [wall]
        layer_vols: list[int] = []
        layer_rec: dict[str, Any] = {}
        if layers:
            n = layers["count"]
            g = layers["growth"]
            if layers.get("first_mm"):
                h1 = float(layers["first_mm"])
            elif layers.get("total_mm"):
                h1 = float(layers["total_mm"]) * (g - 1) / (g ** n - 1) if g != 1 else float(layers["total_mm"]) / n
            else:
                h1 = 0.05 * wall_cell
                result["notes"].append(f"first layer {h1:.3g} mm: a twentieth of the wall cell (route default)")
            hs = np.cumsum(h1 * g ** np.arange(n))
            gmsh.option.setNumber("Geometry.ExtrudeReturnLateralEntities", 0)
            scale_rec: dict[str, Any] = {}
            view = _layer_scale(gmsh, wall, float(hs[-1]), scale_rec)
            e = geo.extrudeBoundaryLayer([(2, wall)], [1] * n, hs.tolist(), True, False, view)
            inner = [x[1] for x in e if x[0] == 2]
            layer_vols = [x[1] for x in e if x[0] == 3]
            layer_rec = {"asked": n, "first_mm": round(h1, 6), "growth": g, "total_mm": round(float(hs[-1]), 6),
                         "thinned_share": round(float(scale_rec.get("bl_scale_share_reduced", 0.0)), 4),
                         "thinnest_scale": round(float(scale_rec.get("bl_scale_min", 1.0)), 4)}
        p = {}
        for i in range(2):
            for j in range(2):
                for k in range(2):
                    p[i, j, k] = geo.addPoint([box_lo, box_hi][i][0], [box_lo, box_hi][j][1], [box_lo, box_hi][k][2],
                                              far)

        def face(corners):
            ls = [geo.addLine(p[a], p[b]) for a, b in zip(corners, corners[1:] + corners[:1], strict=True)]
            return geo.addPlaneSurface([geo.addCurveLoop(ls)])

        fc = {(0, 0): face([(0, 0, 0), (0, 1, 0), (0, 1, 1), (0, 0, 1)]),
              (0, 1): face([(1, 0, 0), (1, 0, 1), (1, 1, 1), (1, 1, 0)]),
              (1, 0): face([(0, 0, 0), (0, 0, 1), (1, 0, 1), (1, 0, 0)]),
              (1, 1): face([(0, 1, 0), (1, 1, 0), (1, 1, 1), (0, 1, 1)]),
              (2, 0): face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]),
              (2, 1): face([(0, 0, 1), (0, 1, 1), (1, 1, 1), (1, 0, 1)])}
        # Each face made its own edge lines; merge the copies or the volume
        # mesher sees crossing segments ("PLC Error").
        geo.removeAllDuplicates()
        geo.synchronize()
        air = geo.addVolume([geo.addSurfaceLoop(list(fc.values())), geo.addSurfaceLoop(inner)])
        geo.synchronize()
        d = gmsh.model.mesh.field.add("Distance")
        gmsh.model.mesh.field.setNumbers(d, "SurfacesList", inner)
        th = gmsh.model.mesh.field.add("Threshold")
        for key, val in (("InField", d), ("SizeMin", wall_cell), ("SizeMax", far), ("DistMin", 0.0),
                         ("DistMax", max(far - wall_cell, 0.0) / max(growth - 1.0, 1e-6))):
            gmsh.model.mesh.field.setNumber(th, key, float(val))
        fields = [th]
        for _cid, r, size in regions:
            ramp = max(far - size, 0.0) / max(growth - 1.0, 1e-6)
            fields.append(region_field(gmsh.model.mesh.field, r, size / TET_EDGE_PER_FIELD, far, ramp))
        if len(fields) > 1:
            both = gmsh.model.mesh.field.add("Min")
            gmsh.model.mesh.field.setNumbers(both, "FieldsList", fields)
            gmsh.model.mesh.field.setAsBackgroundMesh(both)
        else:
            gmsh.model.mesh.field.setAsBackgroundMesh(th)
        gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", 0)
        gmsh.option.setNumber("Mesh.MeshSizeFromPoints", 0)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        sides = [fc[(dd, s)] for dd in range(3) for s in range(2) if dd != flow_ax]
        inlet_side, outlet_side = (0, 1) if flow_sign > 0 else (1, 0)
        gmsh.model.addPhysicalGroup(2, [wall], name="wall")
        gmsh.model.addPhysicalGroup(2, [fc[(flow_ax, inlet_side)]], name="inlet")
        gmsh.model.addPhysicalGroup(2, [fc[(flow_ax, outlet_side)]], name="outlet")
        gmsh.model.addPhysicalGroup(2, sides, name="farfield")
        gmsh.model.addPhysicalGroup(3, [air, *layer_vols], name="fluid")
        gmsh.model.mesh.generate(3)
        for c in controls:
            if c.get("op") == "elements" and str(c.get("kind")) not in ("tetrahedra", "prisms_and_tetrahedra"):
                result["applied"].append({"id": c.get("id"), "op": "elements", "done": False,
                                          "note": "this route makes prisms on the wall and tetrahedra in the air"})
        facts, arrays = GF.mesh_facts(gmsh)
        region_rows(regions, result["applied"], arrays["C"], arrays["H"])
        prisms = int(facts["kinds"].get("prisms", 0))
        if layers:
            built = prisms / max(len(T), 1)
            layer_rec["built"] = round(built, 3)
            layer_rec["coverage_pct"] = round(100.0 * min(built / layers["count"], 1.0), 1)
            facts["layers"] = {"all": round(built, 3), **{f["id"]: round(built, 3) for f in scene["faces"]},
                               **{pp["id"]: round(built, 3) for pp in scene["parts"]}}
        facts["cfd"] = {"wall_cell_mm": round(wall_cell, 5), "far_cell_mm": round(far, 4),
                        "box_mm": [round(float(v), 3) for v in [*box_lo, *box_hi]], "layers": layer_rec,
                        "patches": ["wall", "inlet", "outlet", "farfield"], "body_volume_mm3": round(body_vol, 3)}
        facts["order"] = 1
        result["elements"] = int(facts["elements"])
        gmsh.option.setNumber("Mesh.MshFileVersion", 2.2)
        gmsh.option.setNumber("Mesh.Binary", 0)
        gmsh.option.setNumber("Mesh.SaveAll", 0)
        gmsh.write(str(out / "mesh.msh"))
        gmsh.option.setNumber("Mesh.ScalingFactor", 1e-3)
        gmsh.write(str(out / "mesh_m.msh"))
        gmsh.option.setNumber("Mesh.ScalingFactor", 1.0)
        np.savez_compressed(out / "mesh_facts.npz", **arrays)
        facts["openfoam"] = _openfoam(out)
        for key in ("max_non_ortho", "max_skewness"):
            if key in facts["openfoam"]:
                facts["quality"][key] = facts["openfoam"][key]
        write_json(out / "mesh_facts.json", facts)
        result.update(ok=True, mesh_path=str(out / "mesh.msh"), facts_path=str(out / "mesh_facts.json"),
                      arrays_path=str(out / "mesh_facts.npz"))
        result["notes"].append(facts["openfoam"]["words"])
    except Exception as exc:      # noqa: BLE001 - one bad build is reported, never fatal to the run
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if not result["error"]:
            unused_rows(controls, result["applied"])
        result["seconds"] = round(time.monotonic() - t0, 2)
        write_json(out / "result.json", result)
        if gmsh.isInitialized():
            gmsh.finalize()


def region_words(ref: dict[str, Any], asked: float, C, H) -> tuple[str, bool]:
    """(words, landed) for one region after the build: the measured median element size inside it against the asked
    size - "at" only when it landed within REGION_LAND_TOL, otherwise how much coarser or finer, with the number."""
    import numpy as np

    from meshpipeline.engineer.mesh_facts import inside_region

    kind = next(k for k in ("box", "sphere", "point", "cylinder", "cone") if k in ref)
    sel = inside_region(ref, np.asarray(C), nearest=False) if len(C) else np.zeros(0, dtype=bool)
    if not sel.any():
        return (f"the {kind} region holds no cell of the air (it lies inside the body or outside the far-field box), "
                f"so its {asked:g} mm sizes nothing"), False
    got = float(np.median(np.asarray(H)[sel]))
    off = got / asked - 1.0
    if abs(off) <= REGION_LAND_TOL:
        return f"the {kind} region measured {got:.3g} mm against the {asked:g} mm asked (median element size)", True
    return (f"the {kind} region measured {got:.3g} mm, {abs(off) * 100:.0f}% {'coarser' if off > 0 else 'finer'} "
            f"than the {asked:g} mm asked (median element size)"), off < 0


def region_rows(regions: list[tuple[Any, dict[str, Any], float]], applied: list[dict[str, Any]], C, H) -> None:
    """Each size command's region words become what was measured inside the region (the wall's sizer wrote what was
    asked, before any tetrahedron existed). A region that came out coarser than asked makes its command not done."""
    for cid, ref, asked in regions:
        row = next((a for a in applied if a.get("id") == cid and a.get("op") == "size"), None)
        if row is None:
            continue
        words, landed = region_words(ref, asked, C, H)
        kind = next(k for k in ("box", "sphere", "point", "cylinder", "cone") if k in ref)
        said = f"the {kind} region at {asked:g} mm"
        note = str(row.get("note") or "")
        row["note"] = note.replace(said, words, 1) if said in note else "; ".join(x for x in (note, words) if x)
        row["done"] = bool(row.get("done")) and landed


def unused_rows(controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> None:
    """Every command Opus set gets a row (E2): one this route did not use is said as not applied, never left silent.
    The engine choice is not a mesh setting, so it gets none."""
    said = {str(r.get("id")) for r in applied if r.get("id") is not None}
    for c in controls:
        op = str(c.get("op") or "")
        if op == "engine" or c.get("id") is None or str(c.get("id")) in said:
            continue
        applied.append({"id": c.get("id"), "op": op, "done": False,
                        "note": f"not applied: the gmsh flow route has no setting for {op.replace('_', ' ') or 'this'}"
                                "; the mesh was built without it"})


def _openfoam(out: Path) -> dict[str, Any]:
    """gmshToFoam on the metres mesh, then checkMesh: the OpenFOAM case, where OpenFOAM is installed."""
    case = out / "case"
    if shutil.which("gmshToFoam") is None:
        try:
            from meshpipeline.engines.bodyfit.foam_exec import _DEFAULT_BASHRC
            bashrc = _DEFAULT_BASHRC if Path(_DEFAULT_BASHRC).exists() else ""
        except Exception:      # noqa: BLE001
            bashrc = ""
        if not bashrc:
            return {"written": False, "words": "OpenFOAM is not installed where this build ran: the case is written "
                                                 "(gmshToFoam, checkMesh) where the CFD mesher runs"}
        prefix = f"source {bashrc} >/dev/null 2>&1; "
    else:
        prefix = ""
    # the body-fitted route's case files: controlDict, fvSchemes, fvSolution. checkMesh on OpenFOAM v2412 reads
    # fvSchemes and stopped with "cannot find file system/fvSchemes" on every build of this route until 18 Dec
    from meshpipeline.engines.bodyfit.case_scaffold import write_case_skeleton
    (case / "system").mkdir(parents=True, exist_ok=True)
    (case / "constant").mkdir(parents=True, exist_ok=True)
    write_case_skeleton(case)
    words = []
    ok = True
    for cmd, log in (("gmshToFoam ../mesh_m.msh -case .", "gmshToFoam.log"), ("checkMesh -case .", "checkMesh.log")):
        try:      # (no clock: stopped only on a stall, like the build itself - routes/base.run_watched)
            code, _s, _tail = run_watched(["bash", "-lc", prefix + cmd], log=case / log, cwd=case, watch=case)
            if code == STALLED:
                ok = False
                words.append(f"{cmd.split()[0]} made no progress for a long stretch and was stopped")
            elif code != 0:
                ok = False
                words.append(f"{cmd.split()[0]} failed")
        except OSError as exc:
            ok = False
            words.append(f"{cmd.split()[0]} did not run: {exc}")
        if log == "gmshToFoam.log" and ok:
            try:      # gmshToFoam names every patch `type patch`; the body's wall becomes `type wall`
                from meshpipeline.engines.bodyfit.runner import retype_walls
                retype_walls(case / "constant" / "polyMesh", ["wall"])
            except Exception:      # noqa: BLE001 - the case stands with a plain patch
                words.append("the wall patch kept type patch")
    log_text = (case / "checkMesh.log").read_text(encoding="utf-8", errors="replace") \
        if (case / "checkMesh.log").exists() else ""
    clean = ok and "Mesh OK" in log_text
    figures: dict[str, float] = {}
    for row in log_text.splitlines():      # checkMesh's own report lines (a tool log, not the user's words)
        try:
            if "non-orthogonality Max:" in row:
                figures["max_non_ortho"] = float(row.split("Max:")[1].split()[0])
            elif "skewness =" in row:
                figures["max_skewness"] = float(row.split("=")[1].split()[0])
        except (IndexError, ValueError):
            continue
    return {"written": ok, "check_mesh_ok": clean, "case": str(case), **figures,
            "words": "OpenFOAM case written; checkMesh: " + ("Mesh OK" if clean else "see checkMesh.log")
            if ok else "; ".join(words)}


def main(argv: list[str]) -> int:
    verb, job_path = argv[1], argv[2]
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    Path(job["out"]).mkdir(parents=True, exist_ok=True)
    if verb == "build":
        _build(job)
        return 0
    if verb == "scene":
        from meshpipeline.engineer.routes.gmsh_fea import _scene
        _scene(job)
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
