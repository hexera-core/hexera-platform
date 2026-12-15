# Responsibility: The FEA solid route on gmsh for the engineer: scene facts of the CAD, and a build that carries the engineer's commands out as gmsh's own controls, then measures the mesh.
# Owns: the child program (`python -m meshpipeline.engineer.routes.gmsh_fea scene|build <job.json>`) and its parent runner.
# Boundaries: no decision of what to mesh; a command it cannot carry out comes back as not done, with gmsh's words.
# Collaborates with: engineer/gmsh_facts.py, engineer/gmsh_sizes.py, engineer/routes/base.py, engineer/session.py.
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any

from meshpipeline.engineer.routes.base import STALL_S, STALLED, BuildResult, run_child, write_json

MODULE = "meshpipeline.engineer.routes.gmsh_fea"
#: a count target is met by scaling every size together; this many tries, keeping the closest
COUNT_TRIES = 3
COUNT_TOLERANCE = 0.15


class GmshFea:
    """FEA solid meshes on gmsh: tetrahedra (linear or quadratic), hexahedra where the shape is made of blocks."""

    name = "gmsh"
    purpose = "fea"

    def __init__(self, cad_path: str | Path, unit_to_mm: float = 1.0, threads: int = 2):
        self.cad = str(cad_path)
        self.k = float(unit_to_mm)
        self.threads = int(threads)

    @staticmethod
    def floor_lines() -> list[dict[str, Any]]:
        """The product's quality floor for an FEA solid, as checklist lines: the same floor the final code check
        holds the delivered mesh to (engines/gmsh/gmsh_runner.quality_shortfalls)."""
        from meshpipeline.engineer.gmsh_facts import SHAPE_FLOOR
        return [{"id": "floor", "says": f"every element's shape at least {SHAPE_FLOOR:g} (gmsh minSICN, 1 is ideal: "
                                        "the product's quality floor)",
                 "measure": {"what": "min_quality"}, "at_least": SHAPE_FLOOR},
                {"id": "valid", "says": "no inverted elements", "measure": {"what": "inverted"}, "at_most": 0}]

    def scene(self, run_dir: Path) -> Path:
        job = {"cad": self.cad, "unit_to_mm": self.k, "out": str(run_dir / "scene")}
        write_json(run_dir / "scene" / "job.json", job)
        code, _s, tail = run_child(MODULE, ["scene", str(run_dir / "scene" / "job.json")],
                                   log=run_dir / "scene" / "scene.log", watch=run_dir / "scene")
        out = run_dir / "scene" / "scene.json"
        if code != 0 or not out.exists():
            raise RuntimeError(f"the part could not be read: {tail}")
        return out

    def build(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], *,
              stall_s: float = STALL_S) -> BuildResult:
        out = run_dir / "builds" / build_id
        job = {"cad": self.cad, "unit_to_mm": self.k, "out": str(out), "controls": controls,
               "scene": str(run_dir / "scene" / "scene.json"), "threads": self.threads}
        write_json(out / "job.json", job)
        code, seconds, tail = run_child(MODULE, ["build", str(out / "job.json")], stall_s=stall_s,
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


# ---------------------------------------------------------------------------------------------------- child side
def _scene(job: dict[str, Any]) -> None:
    import gmsh
    import numpy as np

    from meshpipeline.engineer import gmsh_facts as GF

    out = Path(job["out"])
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 1)
    try:
        loaded = GF.load(gmsh, job["cad"], float(job.get("unit_to_mm") or 1.0))
        facts, arrays = GF.scene_facts(gmsh)
        facts["loaded"] = loaded
        np.savez_compressed(out / "scene.npz", **arrays)
        write_json(out / "scene.json", facts)
    finally:
        gmsh.finalize()


def _elements(gmsh, controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> int:
    order = 1
    for c in controls:
        if c.get("op") != "elements":
            continue
        kind = str(c.get("kind") or "tetrahedra")
        order = int(c.get("order") or order)
        note = ""
        done = True
        if kind == "tetrahedra":
            note = "tetrahedra"
        elif kind == "hexahedra":
            gmsh.model.mesh.setTransfiniteAutomatic(recombine=True)
            gmsh.option.setNumber("Mesh.Recombine3DAll", 0)
            note = "hexahedra on every block-shaped volume (structured); tetrahedra where the shape is not a block"
        elif kind == "hexahedra_by_splitting":
            gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 2)
            note = "all hexahedra, each tetrahedron split in four (shapes are poorer than a swept or block mesh)"
        else:
            done = False
            note = f"gmsh's FEA route makes tetrahedra or hexahedra, not {kind}"
        applied.append({"id": c.get("id"), "op": "elements", "done": done,
                        "note": f"{note}, order {order}" if done else note})
    return order


#: a linear mesh with an element under this shape (minSICN) gets Netgen's optimiser - only then, since it also
#: moves sizes away from the ones asked for (the product's own FEA floor: engines/gmsh/driver.SICN_FLOOR)
SLIVER_FLOOR = 0.1


def _worst_tet4(gmsh) -> float | None:
    tags, _n = gmsh.model.mesh.getElementsByType(4)
    if not len(tags):
        return None
    return float(min(gmsh.model.mesh.getElementQualities(list(tags), "minSICN")))


def _mend_slivers(gmsh, result: dict[str, Any]) -> None:
    """Badly shaped tetrahedra (under SLIVER_FLOOR) get Netgen's optimiser; kept only when the worst one is better."""
    worst = _worst_tet4(gmsh)
    if worst is None or worst >= SLIVER_FLOOR:
        return
    try:
        gmsh.model.mesh.optimize("Netgen")
    except Exception as exc:      # noqa: BLE001 - the mesh as it was
        result["notes"].append(f"the shape pass did not run: {exc}")
        return
    after = _worst_tet4(gmsh)
    result["notes"].append(f"worst element shape {worst:.3g} was improved by gmsh's Netgen pass to {after:.3g}"
                           if after is not None and after > worst else
                           f"worst element shape {worst:.3g}; gmsh's Netgen pass could not improve it")


#: the engineer's shape passes (op "optimise"), by the name it gives them -> gmsh's own optimiser and what it does
OPTIMISERS = {
    "netgen": ("Netgen", "Netgen's optimiser: moves nodes and swaps edges to lift the worst shapes"),
    "relocate": ("Relocate3D", "gmsh's node relocation: moves inside nodes to better shapes"),
    "untangle": ("UntangleMeshGeometry", "gmsh's untangler: frees folded elements"),
    "gmsh": ("", "gmsh's own tetrahedron optimiser"),
}


def _worst_linear(gmsh) -> float | None:
    vals = []
    for etype in (4, 5, 6, 7):
        tags, _n = gmsh.model.mesh.getElementsByType(etype)
        if len(tags):
            vals.append(float(min(gmsh.model.mesh.getElementQualities(list(tags), "minSICN"))))
    return min(vals) if vals else None


def _optimise(gmsh, controls: list[dict[str, Any]], result: dict[str, Any]) -> None:
    """The shape passes the engineer asked for on the linear mesh, in order, each one said with the worst shape
    before and after it (a pass that makes the worst shape worse is still said, never hidden)."""
    for c in controls:
        if c.get("op") != "optimise" or str(c.get("method") or "") not in OPTIMISERS:
            continue
        name, words = OPTIMISERS[str(c["method"])]
        passes = max(1, min(int(c.get("passes") or 1), 5))
        before = _worst_linear(gmsh)
        try:
            gmsh.model.mesh.optimize(name, niter=passes)
        except Exception as exc:      # noqa: BLE001 - the mesh as it was, said
            result["applied"].append({"id": c.get("id"), "op": "optimise", "done": False,
                                      "note": f"{words} did not run: {exc}"})
            continue
        after = _worst_linear(gmsh)
        result["applied"].append({"id": c.get("id"), "op": "optimise", "done": True,
                                  "note": f"{words}, {passes} pass(es): worst shape {before:.3g} -> {after:.3g}"
                                  if before is not None and after is not None else words})


def _compounds(gmsh, controls: list[dict[str, Any]], result: dict[str, Any]) -> None:
    """Faces meshed as one (op "mesh_faces_as_one"): the mesher lays one surface mesh over them, so a sliver face
    between them no longer forces tiny elements along its edges. The CAD is unchanged."""
    for c in controls:
        if c.get("op") != "mesh_faces_as_one":
            continue
        tags = [int(str(f)[1:]) for f in c.get("faces") or [] if str(f).startswith("F") and str(f)[1:].isdigit()]
        try:
            gmsh.model.mesh.setCompound(2, tags)
            result["applied"].append({"id": c.get("id"), "op": "mesh_faces_as_one", "done": True,
                                      "note": "faces " + ", ".join(f"F{t}" for t in tags) + " meshed as one"})
        except Exception as exc:      # noqa: BLE001
            result["applied"].append({"id": c.get("id"), "op": "mesh_faces_as_one", "done": False,
                                      "note": f"gmsh could not mesh them as one: {exc}"})


def _worst_tet10(gmsh) -> float | None:
    """The worst minSICN over the 10-node tetrahedra (None when there are none)."""
    tags, _n = gmsh.model.mesh.getElementsByType(11)
    if not len(tags):
        return None
    return float(min(gmsh.model.mesh.getElementQualities(list(tags), "minSICN")))


def _build(job: dict[str, Any]) -> None:
    import gmsh
    import numpy as np

    from meshpipeline.engineer import gmsh_facts as GF
    from meshpipeline.engineer.gmsh_sizes import Sizer, set_background

    out = Path(job["out"])
    controls = list(job.get("controls") or [])
    scene = json.loads(Path(job["scene"]).read_text(encoding="utf-8"))
    result: dict[str, Any] = {"ok": False, "engine": "gmsh", "applied": [], "notes": [], "error": ""}
    t0 = time.monotonic()
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 1)
    gmsh.option.setNumber("General.NumThreads", int(job.get("threads") or 2))
    try:
        GF.load(gmsh, job["cad"], float(job.get("unit_to_mm") or 1.0))
        sizer = Sizer(gmsh, scene)
        field = sizer.run(controls)
        result["applied"] += sizer.applied
        result["automatic_refinement"] = getattr(sizer, "auto_rows", [])
        set_background(gmsh, field)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        gmsh.option.setNumber("Mesh.Algorithm3D", 1)
        gmsh.option.setNumber("Mesh.Optimize", 1)
        # curved (second order) elements: the elastic + optimisation pass that untangles midside nodes moved
        # onto the CAD
        gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)
        order = _elements(gmsh, controls, result["applied"])
        _compounds(gmsh, controls, result)
        straight = any(c.get("op") == "optimise" and c.get("method") == "straight_midsides" for c in controls)
        for c in controls:
            if c.get("op") in ("layers", "flow"):
                result["applied"].append({"id": c.get("id"), "op": c["op"], "done": False,
                                          "note": "an FEA solid mesh has no boundary layers or flow; they are for "
                                                  "CFD"})
        target = next((int(c["elements"]) for c in reversed(controls) if c.get("op") == "count_target"), None)
        factor = 1.0
        tries: list[tuple[float, int]] = []
        for _i in range(COUNT_TRIES if target else 1):
            gmsh.option.setNumber("Mesh.MeshSizeFactor", factor)
            gmsh.model.mesh.clear()
            gmsh.model.mesh.generate(3)
            n = sum(len(t) for t in gmsh.model.mesh.getElements(3)[1])
            tries.append((factor, n))
            if not target or n == 0 or abs(n / target - 1.0) <= COUNT_TOLERANCE:
                break
            factor *= (n / target) ** (1.0 / 3.0)
        if target and tries:
            best_f, best_n = min(tries, key=lambda fn: abs(fn[1] / target - 1.0))
            if best_f != tries[-1][0]:
                gmsh.option.setNumber("Mesh.MeshSizeFactor", best_f)
                gmsh.model.mesh.clear()
                gmsh.model.mesh.generate(3)
            c = next(c for c in reversed(controls) if c.get("op") == "count_target")
            result["applied"].append({"id": c.get("id"), "op": "count_target", "done": True,
                                      "note": f"every size scaled by {best_f:.3g} to reach {best_n:,} elements "
                                              f"(asked {target:,}; counts are never exact)"})
            result["size_factor"] = round(best_f, 4)
        _mend_slivers(gmsh, result)
        _optimise(gmsh, controls, result)
        if order >= 2 and straight:
            # the engineer chose straight midside nodes: every quadratic element keeps its linear shape
            gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
            gmsh.model.mesh.setOrder(2)
            c = next(c for c in controls if c.get("op") == "optimise" and c.get("method") == "straight_midsides")
            result["applied"].append({"id": c.get("id"), "op": "optimise", "done": True,
                                      "note": "quadratic elements with straight midside nodes (each keeps its "
                                              "linear shape; curved faces are a little less true)"})
        elif order >= 2:
            gmsh.model.mesh.setOrder(2)
            worst = _worst_tet10(gmsh)
            if worst is not None and worst <= 0.0:
                # curving onto the CAD folded some elements even after the untangling pass: the midside nodes stay
                # straight (a valid quadratic mesh, a little less true to the curved faces), said so
                gmsh.model.mesh.setOrder(1)
                gmsh.option.setNumber("Mesh.SecondOrderLinear", 1)
                gmsh.model.mesh.setOrder(2)
                result["notes"].append("curving the quadratic elements onto the CAD folded some of them, so their "
                                       "midside nodes were kept straight")
            elif worst is not None and worst < SLIVER_FLOOR:
                lin = _worst_linear(gmsh)
                result["notes"].append(f"curving the quadratic elements onto the CAD left the worst shape at "
                                       f"{worst:.3g} (under the {SLIVER_FLOOR:g} floor); look_bad_elements shows "
                                       "where. Straight midside nodes (optimise straight_midsides) would keep each "
                                       "element's linear shape" + (f" ({lin:.3g} at worst)" if lin is not None
                                                                   else ""))
        facts, arrays = GF.mesh_facts(gmsh)
        facts["order"] = order
        result["elements"] = int(facts["elements"])
        if facts["elements"] == 0:
            raise RuntimeError("gmsh made no volume elements")
        gmsh.write(str(out / "mesh.msh"))
        try:
            gmsh.write(str(out / "mesh.inp"))
        except Exception as exc:      # noqa: BLE001 - the .msh is the mesh; the deck is a convenience
            result["notes"].append(f"no Abaqus deck: {exc}")
        np.savez_compressed(out / "mesh_facts.npz", **arrays)
        write_json(out / "mesh_facts.json", facts)
        result.update(ok=True, mesh_path=str(out / "mesh.msh"), facts_path=str(out / "mesh_facts.json"),
                      arrays_path=str(out / "mesh_facts.npz"))
    except Exception as exc:      # noqa: BLE001 - one bad build is reported, never fatal to the run
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        result["seconds"] = round(time.monotonic() - t0, 2)
        write_json(out / "result.json", result)
        gmsh.finalize()


def main(argv: list[str]) -> int:
    verb, job_path = argv[1], argv[2]
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    Path(job["out"]).mkdir(parents=True, exist_ok=True)
    if verb == "scene":
        _scene(job)
    elif verb == "build":
        _build(job)
    else:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
