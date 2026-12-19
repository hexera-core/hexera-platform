# Responsibility: The FEA solid route on gmsh for the engineer: scene facts of the CAD, and a build that carries the engineer's commands out as gmsh's own controls, then measures the mesh.
# Owns: the child program (`python -m meshpipeline.engineer.routes.gmsh_fea scene|build <job.json>`) and its parent runner.
# Boundaries: no decision of what to mesh; a command it cannot carry out comes back as not done, with gmsh's words.
# Collaborates with: engineer/gmsh_facts.py, engineer/gmsh_sizes.py, engineer/routes/base.py, engineer/session.py.
from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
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
    #: how the part was read (engineer/part_input.PartInput.job: the reading, the check's box to compare with), told
    #: to the scene child; None = the file as it is
    part: dict[str, Any] | None = None
    #: gives the file to open, asked for once and only when something opens the part (engineer/part_input._again)
    open_part: Callable[[], str] | None = None

    def __init__(self, cad_path: str | Path, unit_to_mm: float = 1.0, threads: int = 2):
        self._cad = str(cad_path)
        self.k = float(unit_to_mm)
        self.threads = int(threads)

    @property
    def cad(self) -> str:
        """The file a child imports."""
        if self.open_part is not None:
            get, self.open_part = self.open_part, None
            self._cad = str(get())
        return self._cad

    @staticmethod
    def floor_lines() -> list[dict[str, Any]]:
        """The product's quality lines for an FEA solid, as checklist lines. THE SHAPE LIMIT (#1130, 16 Dec): the
        corner scaled Jacobian at least FEA_SCALED_JACOBIAN_LIMIT, the figure the build's facts (gmsh_facts, `fea`),
        the worst-element list and the panel read. It is a line to work toward and to report: elements under it are
        "past the limit", never a refusal. Only an invalid (inverted) element fails a mesh
        (engines/gmsh/gmsh_runner.quality_shortfalls)."""
        from meshpipeline.engineer.gmsh_facts import SHAPE_FLOOR
        return [{"id": "floor", "says": f"every element's scaled Jacobian at least {SHAPE_FLOOR:g} (its corner shape, "
                                        "1 is ideal)",
                 "measure": {"what": "min_quality"}, "at_least": SHAPE_FLOOR},
                {"id": "valid", "says": "no inverted elements", "measure": {"what": "inverted"}, "at_most": 0}]

    def defaults(self, scene) -> dict[str, Any]:
        """What gmsh does with anything left unset, told to the engineer before it decides."""
        from meshpipeline.engineer import gmsh_sizes as GS
        return {"element_order": {"value": DEFAULT_ORDER, "words": "quadratic (10-node tetrahedra) unless set "
                                  "linear"},
                "automatic_refinement": {"on": True, "points_per_circle": GS.POINTS_PER_CIRCLE,
                                         "elements_through_thickness": GS.THROUGH_THICKNESS},
                "volume_mesher": "hxt",
                "shape_pass": "none unless set (set_optimise: netgen, relocate, untangle, gmsh, mmg); the build "
                              "says the worst linear shape before any pass"}

    def scene(self, run_dir: Path) -> Path:
        job = {"cad": self.cad, "unit_to_mm": self.k, "out": str(run_dir / "scene"),
               **({"part": dict(self.part)} if self.part else {})}
        write_json(run_dir / "scene" / "job.json", job)
        code, _s, tail = run_child(MODULE, ["scene", str(run_dir / "scene" / "job.json")],
                                   log=run_dir / "scene" / "scene.log", watch=run_dir / "scene")
        out = run_dir / "scene" / "scene.json"
        if code != 0 or not out.exists():
            raise RuntimeError(f"the part could not be read: {tail}")
        return out

    def build(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], *,
              stall_s: float = STALL_S) -> BuildResult:
        r = self._build_once(run_dir, build_id, controls, stall_s=stall_s)
        merge = next((c for c in reversed(controls) if c.get("op") == "small_features" and c.get("merge", True)), None)
        if r.ok or merge is None or r.facts_path:
            return r
        # MERGES THAT CRASH OR HANG THE MESHER (live job 0402ab09, 18 Dec: faces under 1 mm merged on a valve housing;
        # gmsh died on one merged surface in two runs and hung on another in a third): local fix, never fatal - built
        # again once with every face as drawn, said
        out = run_dir / "builds" / build_id
        if (out / "build.log").exists():
            (out / "build.log").replace(out / "build_merged.log")
        plain = [dict(c, merge=False) if c is merge else c for c in controls]
        again = self._build_once(run_dir, build_id, plain, stall_s=stall_s)
        said = (f"gmsh did not finish meshing the merged tiny faces ({str(r.error).split(':')[0][:120]}), so the build was made "
                "again with every face as drawn (no faces merged)")
        rows = [dict(a) for a in (again.applied or [])]
        row = next((a for a in rows if a.get("op") == "small_features" and a.get("id") == merge.get("id")), None)
        if row is None:
            rows.append({"id": merge.get("id"), "op": "small_features", "done": False, "note": said})
        else:
            row["note"] = f"{row.get('note') or ''}; {said}".lstrip("; ")
            row["merged"] = False
        again.applied = rows
        again.notes = [*(again.notes or []), said]
        again.seconds = round(float(again.seconds or 0.0) + float(r.seconds or 0.0), 1)
        res_path = out / "result.json"
        if res_path.exists():  # the build's own record says it too
            res = json.loads(res_path.read_text(encoding="utf-8"))
            res.update({"applied": rows, "notes": again.notes})
            write_json(res_path, res)
        return again

    def _build_once(self, run_dir: Path, build_id: str, controls: list[dict[str, Any]], *,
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
        facts, arrays = GF.scene_facts(gmsh, surface=bool(loaded.get("surface")))
        part = dict(job.get("part") or {})
        loaded.update({k: v for k, v in part.items() if k != "check_box_mm"})
        if part.get("check_box_mm"):
            # THE SIZES AGREE WITH THE CHECK'S (17 Dec): the part's box as read here against the box the geometry
            # check measured; a difference is said in the facts Opus reads
            from meshpipeline.engineer.part_input import agreement
            got = agreement(facts.get("box_mm"), part["check_box_mm"])
            if got is not None:
                loaded["check"] = got
        facts["loaded"] = loaded
        np.savez_compressed(out / "scene.npz", **arrays)
        write_json(out / "scene.json", facts)
    finally:
        gmsh.finalize()


#: C (16 Dec): an FEA mesh is quadratic unless the engineer asks for linear (the product's own default)
DEFAULT_ORDER = 2
#: MESH-9's own limit in words (engines/gmsh/fea_tiny.TINY_SHARE of the element size)
TINY_SHARE_WORDS = "0.5% of the element size"
#: the volume meshers by the engineer's name -> gmsh's Mesh.Algorithm3D
VOLUME_MESHERS = {"delaunay": 1, "frontal": 4, "hxt": 10}
#: gmsh's tetrahedra come out coarser than its size field (a thick block's median element size - each element's mean
#: edge, the product's measure - was 1.31x the size asked with Delaunay, 1.26x frontal, 1.35x HXT). The faces land at
#: their sizes, so only the volume is meshed this much finer, by Mesh.Algorithm3D: with these a 100 x 40 x 40 mm block
#: and a holed 80 x 40 x 10 mm bracket at 2-4 mm measured 0.99-1.02x (Delaunay, orders 1 and 2) and 0.99-1.02x (HXT)
#: of the size asked (18-19 Dec lab, two rounds, this route). Frontal does not settle: up to 1.33 the block stays
#: 1.09-1.15x, at 1.35 it jumps to 0.73x, so 1.33 is kept and its rows say the coarser size measured.
TET_EDGE_PER_FIELD = {1: 1.37, 4: 1.33, 10: 1.455}
#: hexahedra made by splitting every tetrahedron (and every surface triangle) come out at this share of the size
#: asked (0.39-0.42 on the block and the bracket), so the whole mesh is asked this much coarser (then 0.99-1.06x on
#: the block; the bracket's holes pull it finer, as its row says)
SPLIT_EDGE_PER_FIELD = 0.39


def _elements(gmsh, controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> int:
    order = DEFAULT_ORDER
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


#: a linear mesh with an element under this shape (minSICN) is said with the shape pass that can lift it - run only
#: when the engineer asks (it moves sizes away from the ones asked; the product's own FEA floor: engines/gmsh/driver.SICN_FLOOR)
SLIVER_FLOOR = 0.1


def _worst_tet4(gmsh) -> float | None:
    tags, _n = gmsh.model.mesh.getElementsByType(4)
    if not len(tags):
        return None
    return float(min(gmsh.model.mesh.getElementQualities(list(tags), "minSICN")))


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


def _volume_mesher(gmsh, controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> str:
    """The volume mesher the engineer chose (the last one set), set on gmsh. "" = gmsh's default (Delaunay)."""
    c = next((c for c in reversed(controls) if c.get("op") == "volume_mesher"), None)
    if c is None:
        return ""
    name = str(c.get("algorithm") or "")
    if name not in VOLUME_MESHERS:
        applied.append({"id": c.get("id"), "op": "volume_mesher", "done": False,
                        "note": f"{name or 'that'} is not a volume mesher here (" + ", ".join(VOLUME_MESHERS)
                                + "); gmsh's Delaunay filled the volume"})
        return ""
    gmsh.option.setNumber("Mesh.Algorithm3D", VOLUME_MESHERS.get(name, 1))
    applied.append({"id": c.get("id"), "op": "volume_mesher", "done": True,
                    "note": {"delaunay": "gmsh's Delaunay filled the volume", "frontal": "gmsh's Frontal mesher "
                             "filled the volume", "hxt": "gmsh's HXT (parallel Delaunay) filled the volume"}
                    .get(name, name)})
    return name


def _optimise(gmsh, controls: list[dict[str, Any]], result: dict[str, Any]) -> None:
    """The shape passes the engineer asked for on the linear mesh, in order, each one said with the worst shape
    before and after it (a pass that makes the worst shape worse is still said, never hidden)."""
    for c in controls:
        if c.get("op") == "optimise" and str(c.get("method") or "") in ("mmg", "mend"):
            _own_pass(gmsh, c, result)
            continue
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


#: a tiny-feature clean-up's growth away from a short edge (the product's plan growth)
SMALL_GROWTH = 1.3


def _small_features(gmsh, controls: list[dict[str, Any]], sizer: Any, field: int | None,
                    applied: list[dict[str, Any]]) -> dict[str, Any]:
    """The tiny-feature clean-up the engineer set (the last one): MESH-9's merges (a face far narrower than the
    elements meshed with a neighbour, a chain of tiny edges meshed through) and MESH-24's short edges sized at their
    own length, both read at the smallest part size. Returns the merges (for the surface stage and the naming)."""
    c = next((c for c in reversed(controls) if c.get("op") == "small_features"), None)
    if c is None:
        return {}
    from meshpipeline.engines.gmsh import fea_short as SHORT
    from meshpipeline.engines.gmsh import fea_tiny as TINY

    h = min((float(b) for b, _ in sizer.base.values()), default=sizer._owner_base())
    merges: dict[str, Any] = {}
    said = []
    changed = 0
    try:
        if c.get("merge", True):
            asked = float(c["width_mm"]) if c.get("width_mm") else None
            merges = TINY.plan_merges(gmsh, TINY.cfd_plan(h), width=asked, explain=True)
            TINY.apply(gmsh, merges)
            changed += len(merges.get("faces") or {}) + len(merges.get("chains") or [])
            said.append(f"{len(merges.get('faces') or {})} tiny face(s) meshed with a neighbour, "
                        f"{len(merges.get('chains') or [])} chain(s) of tiny edges meshed through")
            if asked is not None:
                said.append(_merge_words(asked, merges))
            elif not merges.get("faces"):
                said.append(_none_merged(merges))
        if c.get("size", True):
            skip = {int(x) for ch in merges.get("chains") or [] for x in ch}
            short = SHORT.plan_short(gmsh, {"base_size_m": h, "zones": [], "growth": SMALL_GROWTH}, skip=skip,
                                     skip_faces={int(s) for s in merges.get("faces") or {}})
            ids, _bounds = SHORT.fields(gmsh, short, h, SMALL_GROWTH)
            for i in ids:
                # beyond its reach a short edge's field says nothing (the part sizes stand there)
                gmsh.model.mesh.field.setNumber(i, "StopAtDistMax", 1)
            if ids:
                both = gmsh.model.mesh.field.add("Min")
                gmsh.model.mesh.field.setNumbers(both, "FieldsList", ([field] if field is not None else []) + ids)
                gmsh.model.mesh.field.setAsBackgroundMesh(both)
            rows = short.get("edges") or []
            changed += len(rows)
            said.append(f"{sum(1 for r in rows if int(r['dim']) == 1)} short edge(s) and "
                        f"{sum(1 for r in rows if int(r['dim']) == 2)} narrow face(s) given elements of their own "
                        "size" + (f" ({short['left']} left as drawn by the element budget)" if short.get("left")
                                  else ""))
    except Exception as exc:      # noqa: BLE001 - the faces as drawn, said
        applied.append({"id": c.get("id"), "op": "small_features", "done": False,
                        "note": f"the small-feature clean-up did not run ({str(exc)[:200]}); every face as drawn"})
        return {}
    # NOTHING CHANGED IS NOT "DONE" (clean-out E1, 18 Dec: "0 tiny face(s) meshed" was done: True on the live job)
    applied.append({"id": c.get("id"), "op": "small_features", "done": changed > 0,
                    "note": ("" if changed else "not applied: nothing on this part was small enough to change; ")
                            + f"small features read against {h:.3g} mm elements: " + "; ".join(said)
                            + ("" if changed else "; set_small_features width_mm merges faces under a width you "
                               "choose, and set_mesh_faces_as_one meshes chosen touching faces as one")})
    return merges


def _structured(gmsh, controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Structured faces / parts (op "structured"): gmsh's transfinite + recombine on those it can take (a face with 3
    or 4 corners, a part with 5 or 6 sides). Returns what was asked, for the check after the mesh is made."""
    asked = []
    for c in controls:
        if c.get("op") != "structured":
            continue
        tags = [(2, int(str(f)[1:])) for f in c.get("faces") or [] if str(f)[1:].isdigit()]
        tags += [(3, int(str(p)[1:])) for p in c.get("parts") or [] if str(p)[1:].isdigit()]
        # only what can take it is set: gmsh would otherwise make every 4-cornered face of a part that cannot
        # quadrilaterals (faces nobody asked for, met by pyramids)
        off = [dt for dt in tags if not _can_be_structured(gmsh, *dt)]
        tags = [dt for dt in tags if dt not in off]
        if off:
            applied.append({"id": c.get("id"), "op": "structured", "done": False,
                            "note": "not structured (a face needs 3-4 corners and no holes, a part 5-6 such faces; "
                                    "split it, or keep it tetrahedra): "
                                    + ", ".join(f"{'F' if d == 2 else 'P'}{t}" for d, t in off)})
        if not tags:
            continue
        try:
            gmsh.model.mesh.setTransfiniteAutomatic(tags, recombine=True)
        except Exception as exc:      # noqa: BLE001 - the mesh unstructured there, said
            applied.append({"id": c.get("id"), "op": "structured", "done": False,
                            "note": f"gmsh could not set them structured: {str(exc)[:200]}"})
            continue
        asked.append({"c": c, "tags": tags})
    return asked


def _can_be_structured(gmsh, dim: int, tag: int) -> bool:
    """Whether gmsh's transfinite meshing can take this face (one loop of 3-4 curves) or part (5-6 such faces)."""
    def face_ok(s: int) -> bool:
        try:
            loops = gmsh.model.occ.getCurveLoops(s)[0]
        except Exception:      # noqa: BLE001 - an older gmsh: judged by its curves alone
            loops = [0]
        curves = gmsh.model.getBoundary([(2, s)], combined=False, oriented=False)
        return len(loops) == 1 and 3 <= len(curves) <= 4
    try:
        if dim == 2:
            return face_ok(tag)
        faces = [abs(t) for _d, t in gmsh.model.getBoundary([(3, tag)], combined=False, oriented=False)]
        return 5 <= len(faces) <= 6 and all(face_ok(s) for s in faces)
    except Exception:      # noqa: BLE001 - not known: not set
        return False


def _structured_built(gmsh, asked: list[dict[str, Any]], applied: list[dict[str, Any]]) -> None:
    """Which of the asked faces / parts came out structured (quadrilaterals / hexahedra on them)."""
    for a in asked:
        took, left = [], []
        for d, t in a["tags"]:
            types = [int(x) for x in gmsh.model.mesh.getElements(d, t)[0]]
            want = (3, 10, 16) if d == 2 else (5, 12, 17)
            (took if any(x in want for x in types) else left).append(f"{'F' if d == 2 else 'P'}{t}")
        note = ("structured: " + ", ".join(took)) if took else "none came out structured"
        if left:
            note += "; gmsh left these unstructured: " + ", ".join(left)
        if any(d == 2 for d, _t in a["tags"]) and took:
            note += (". A quadrilateral face meets the tetrahedra through pyramids, and the tetrahedra beside them "
                     "usually hold the worst shapes (plate lab: worst 0.27 -> 0.03); structured faces suit a part "
                     "that is structured throughout")
        applied.append({"id": a["c"].get("id"), "op": "structured", "done": bool(took), "note": note})


def _own_pass(gmsh, c: dict[str, Any], result: dict[str, Any]) -> None:
    """The product's own shape passes on the straight tetrahedra: MMG3D (remeshes inside each part round the worst
    elements, the surface kept) or the local mend (moves and reconnects nodes only round the elements past the
    limits). Said with the worst shape before and after; a pass that cannot run leaves the mesh as it was."""
    method = str(c.get("method"))
    vols = [int(t) for _d, t in gmsh.model.getEntities(3)]
    before = _worst_linear(gmsh)
    try:
        if method == "mmg":
            from meshpipeline.engines import fea_mmg as MMG

            rec = MMG.improve(gmsh, vols, enabled=True)
            if not rec.get("ran"):
                result["applied"].append({"id": c.get("id"), "op": "optimise", "done": False,
                                          "note": f"MMG3D did not run: {rec.get('why')}"})
                return
            words = f"MMG3D remeshed inside {rec.get('kept', 0)} of {len(vols)} part(s) (kept where it was better)"
        else:
            from meshpipeline.engineer.gmsh_facts import SHAPE_FLOOR
            from meshpipeline.engines import fea_mend as MEND

            # THE MEND AIMS AT THE FLOOR THE ENGINEER WORKS TO (17 Dec, a 255-face IGES: 25 elements under the corner
            # scaled Jacobian 0.1 stayed, because the mend aimed only at the aspect and dihedral limits): the corner
            # scaled Jacobian floor is one of its targets too
            recs = MEND.mend_shapes_model(gmsh, vols, targets=[
                {"id": "floor", "figure": "scaled_jacobian", "op": ">=", "target": float(SHAPE_FLOOR)}])
            fixed = sum(int(r.get("mended") or 0) + int(r.get("moved_inside") or 0) + int(r.get("moved_on_cad") or 0)
                        for r in recs)
            words = (f"the local mend changed {fixed:,} node(s) or element(s) round the worst shapes"
                     if recs else "the local mend found no element past the shape limits")
    except Exception as exc:      # noqa: BLE001 - the mesh as it was, said
        result["applied"].append({"id": c.get("id"), "op": "optimise", "done": False,
                                  "note": f"{method} did not run: {str(exc)[:200]}"})
        return
    after = _worst_linear(gmsh)
    result["applied"].append({"id": c.get("id"), "op": "optimise", "done": True,
                              "note": f"{words}: worst shape {before:.3g} -> {after:.3g}"
                              if before is not None and after is not None else words})


def _compounds(gmsh, controls: list[dict[str, Any]], result: dict[str, Any]) -> None:
    """Faces meshed as one (op "mesh_faces_as_one"): the mesher lays one surface mesh over them, so a sliver face
    between them no longer forces tiny elements along its edges. The CAD is unchanged."""
    for c in controls:
        if c.get("op") != "mesh_faces_as_one":
            continue
        tags = [int(str(f)[1:]) for f in c.get("faces") or [] if str(f).startswith("F") and str(f)[1:].isdigit()]
        apart = _apart(gmsh, tags)
        if apart:
            # NOT APPLIED UNLESS THEY TOUCH (clean-out E4, 18 Dec): faces with no edge in common cannot carry one
            # surface mesh; gmsh took them without a word and the row said "meshed as one"
            result["applied"].append({"id": c.get("id"), "op": "mesh_faces_as_one", "done": False,
                                      "note": "not applied: " + apart + "; each face was meshed on its own"})
            continue
        try:
            gmsh.model.mesh.setCompound(2, tags)
            result["applied"].append({"id": c.get("id"), "op": "mesh_faces_as_one", "done": True,
                                      "note": "faces " + ", ".join(f"F{t}" for t in tags) + " meshed as one"})
        except Exception as exc:      # noqa: BLE001
            result["applied"].append({"id": c.get("id"), "op": "mesh_faces_as_one", "done": False,
                                      "note": f"gmsh could not mesh them as one: {exc}"})


def _apart(gmsh, tags: list[int]) -> str:
    """Why these faces cannot be meshed as one, or "": fewer than two, a face not in the part, or faces that do not
    all join through edges they share."""
    have = {t for _d, t in gmsh.model.getEntities(2)}
    missing = [t for t in tags if t not in have]
    if missing:
        return "the part has no face " + ", ".join(f"F{t}" for t in missing)
    if len(set(tags)) < 2:
        return "it takes two or more faces"
    edges = {t: {abs(e) for _d, e in gmsh.model.getBoundary([(2, t)], oriented=False)} for t in set(tags)}
    seen, todo = set(), [tags[0]]
    while todo:
        t = todo.pop()
        if t in seen:
            continue
        seen.add(t)
        todo += [u for u in edges if u not in seen and edges[u] & edges[t]]
    alone = sorted(set(tags) - seen)
    if alone:
        return ", ".join(f"F{t}" for t in alone) + " share no edge with " + ", ".join(f"F{t}" for t in sorted(seen))
    return ""


def _plain(controls: list[dict[str, Any]]) -> str:
    """The commands that make a mesh from the CAD (every rework left out, ids left out), to compare two builds."""
    return json.dumps([{k: v for k, v in c.items() if k != "id"} for c in controls if c.get("op") != "rework"],
                      sort_keys=True)


def _rework(gmsh, job: dict[str, Any], out: Path, controls: list[dict[str, Any]], scene: dict[str, Any],
            result: dict[str, Any]) -> bool:
    """Mark and send back: the reworks on their base build's mesh (the last rework's base), each one area changed
    with the product's region tools and every element outside it kept as it was. Always True: the mesh was made
    here, or the base cannot be reworked and the build fails with the reason (clean-out E5, 18 Dec: it quietly
    became a full remesh) - Opus chooses then: a full rebuild without the rework, or a rework on another build."""
    import numpy as np

    from meshpipeline.engineer import gmsh_facts as GF
    from meshpipeline.engines.gmsh import fea_region_tools as RT
    from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh

    reworks = [c for c in controls if c.get("op") == "rework"]
    base = str(reworks[-1].get("base") or "")
    bdir = out.parent / base

    def refuse(why: str) -> bool:
        for c in reworks:
            result["applied"].append({"id": c.get("id"), "op": "rework", "done": False, "note": why})
        result["error"] = (f"the rework could not run: {why}. Nothing was built. Drop the rework for a full rebuild "
                           "from the CAD, or rework another build")
        return True
    try:
        base_job = json.loads((bdir / "job.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return refuse(f"there is no build {base} to rework")
    if _plain(base_job.get("controls") or []) != _plain(controls):
        return refuse(f"the commands changed since {base} (a rework keeps every other command as it was)")
    k = float(job.get("unit_to_mm") or 1.0)
    gmsh.model.add("rework_base")
    try:
        gmsh.merge(str(bdir / "mesh.msh"))
        mesh = from_gmsh(gmsh, [int(t) for _d, t in gmsh.model.getEntities(3)], by_tag=True)
    except Exception as exc:      # noqa: BLE001 - not a mesh the tools take (hexahedra): said, nothing built
        return refuse(f"the region tools work on tetrahedra; {base} could not be read for them ({str(exc)[:160]})")
    finally:
        gmsh.model.remove()
    from meshpipeline.engines.gmsh.abaqus_deck import non_tet
    if non_tet(mesh):
        return refuse(f"{base} holds hexahedra, prisms or pyramids and the region tools rework tetrahedra only "
                      "(a size on those faces refines them in a full rebuild)")
    mesh.xyz = np.asarray(mesh.xyz, dtype=float) * 1e-3          # the tools work in metres
    cad = RT.Cad(job["cad"], scale=k * 1e-3)
    try:
        for c in reworks:
            if str(c.get("base")) != base:
                result["applied"].append({"id": c.get("id"), "op": "rework", "done": False,
                                          "note": f"reworks {c.get('base')}, not {base} (one base per build)"})
                continue
            w = c.get("where") or {}
            try:
                if w.get("faces"):
                    region = RT.region_from_faces(mesh, [int(str(f)[1:]) for f in w["faces"]])
                    where = ", ".join(map(str, w["faces"]))
                elif w.get("box"):
                    b = [float(v) * 1e-3 for v in w["box"]]
                    region = RT.region_from_box(mesh, b[:3], b[3:])
                    where = "the box " + ", ".join(f"{float(v):g}" for v in w["box"]) + " mm"
                else:
                    region = RT.region_from_ball(mesh, [float(v) * 1e-3 for v in w["point"]],
                                                 float(w["radius_mm"]) * 1e-3)
                    where = (f"{float(w['radius_mm']):g} mm round (" + ", ".join(f"{float(v):g}" for v in w["point"])
                             + ")")
                got = RT.apply_tool(mesh, cad, str(c.get("tool")), {**(c.get("args") or {}), "region": region})
            except Exception as exc:  # noqa: BLE001 - an area the tools cannot rework stays as it was; never fatal
                result["applied"].append({"id": c.get("id"), "op": "rework", "done": False,
                                          "note": f"{c.get('tool')} could not rework that area ({type(exc).__name__}: "
                                                  f"{str(exc)[:160]}); it is as it was in {base}"})
                continue
            if got.ok:
                mesh = got.mesh
            n = len(region.elements)
            result["applied"].append({"id": c.get("id"), "op": "rework", "done": bool(got.ok),
                                      "note": f"{c.get('tool')} on {where} ({n:,} elements of {base}): "
                                              + (got.note or got.status)
                                              + ("" if got.ok else "; that area is as it was in " + base)})
        RT.write_msh(mesh, cad, out / "mesh_m.msh", keep_model=True)
        gmsh.model.mesh.affineTransform([1e3, 0, 0, 0, 0, 1e3, 0, 0, 0, 0, 1e3, 0])
        facts, arrays = GF.mesh_facts(gmsh, fea=True)
        facts["order"] = 2 if np.asarray(mesh.elements).shape[1] == 10 else 1
        walls = GF.through_wall(scene, facts.get("faces") or {})
        if walls:
            facts["through_wall"] = walls
        _joints(gmsh, controls, facts, result)
        gmsh.option.setNumber("Mesh.SaveAll", 1)
        gmsh.write(str(out / "mesh.msh"))
    finally:
        cad.close()
        (out / "mesh_m.msh").unlink(missing_ok=True)
    result["applied"].append({"id": None, "op": "rework", "done": True,
                              "note": f"every other command is as in {base}: its mesh outside the reworked areas is "
                                      "unchanged"})
    result["elements"] = int(facts["elements"])
    np.savez_compressed(out / "mesh_facts.npz", **arrays)
    write_json(out / "mesh_facts.json", facts)
    result.update(ok=True, mesh_path=str(out / "mesh.msh"), facts_path=str(out / "mesh_facts.json"),
                  arrays_path=str(out / "mesh_facts.npz"), reworked=base)
    return True


def _none_merged(merges: dict[str, Any]) -> str:
    """Why MESH-9 merged no face at its own limit: the narrowest face against that limit, or the faces kept and why."""
    kept, nar = merges.get("kept") or [], merges.get("narrowest")
    if kept:
        return "no face merged: " + ", ".join(f"F{r['face']} ({r['width_m']:.3g} mm, {r['why']})" for r in kept[:12])
    if nar:
        return (f"no face merged: the narrowest face, F{nar['face']}, is {nar['width_m']:.3g} mm wide, and a face merges "
                f"only under {TINY_SHARE_WORDS} ({float(merges.get('limit_m') or 0.0):.3g} mm here, less where the "
                "elements are finer)")
    return "no face merged: the part has no face to measure"


def _merge_words(asked: float, merges: dict[str, Any]) -> str:
    """What the engineer's own width did (MESH-9 with width_mm): each face narrower merged into which, each kept as
    drawn and why, or that no face is that narrow."""
    rows, kept = merges.get("rows") or [], merges.get("kept") or []
    if not rows and not kept:
        return (f"no face is narrower than {asked:.3g} mm, so none was merged (a face that only narrows to a point at "
                "one end is not narrow: see the cusp notes)")
    out = []
    if rows:
        out.append(f"faces narrower than {asked:.3g} mm merged: " + ", ".join(
            f"F{r['face']} ({r['width_m']:.3g} mm) into F{r['into']}" for r in rows[:12]))
    if kept:
        out.append("kept as drawn: " + ", ".join(f"F{r['face']} ({r['width_m']:.3g} mm, {r['why']})" for r in kept[:12]))
    return "; ".join(out)


def _cusps(gmsh, loaded: dict[str, Any], merges: dict[str, Any]) -> list[dict[str, Any]]:
    """CUSP-1 (18 Dec): the cusps at split lines (engines/gmsh/fea_cusp), on a CAD part gmsh meshes itself; never a
    face or curve a tiny-face merge already meshes as one."""
    if loaded.get("surface"):
        return []
    from meshpipeline.engines.gmsh import fea_cusp as CUSP
    from meshpipeline.engines.gmsh import fea_tiny as TINY

    own = TINY.members(merges) if TINY.active(merges) else []
    return CUSP.plan(gmsh, skip_faces=[t for d, t in own if d == 2], skip_curves=[t for d, t in own if d == 1])


#: why a size can miss by more than 5% with these meshers (measured 19 Dec, gfea_modes sweep): hexahedra made by
#: splitting tetrahedra came out 0.80-1.06 times the size; frontal Delaunay does not settle on thick parts (1.09-1.15)
SPLIT_WHY = "hexahedra made by splitting tetrahedra land only within about 20% of the size asked"
FRONTAL_WHY = "the frontal volume mesher lands only within about 15% of the size asked on thick parts"


def _off_why(gmsh) -> str:
    """The mesher's own spread around the size asked, said on a size row that misses it."""
    if int(gmsh.option.getNumber("Mesh.SubdivisionAlgorithm")) == 2:
        return SPLIT_WHY
    return FRONTAL_WHY if int(gmsh.option.getNumber("Mesh.Algorithm3D")) == 4 else ""


def _landing(gmsh) -> tuple[float, float]:
    """(whole-mesh factor, volume factor) that make the sizes asked land (TET_EDGE_PER_FIELD, SPLIT_EDGE_PER_FIELD);
    a structured (transfinite) volume takes its counts from its edges and is not changed by either."""
    if int(gmsh.option.getNumber("Mesh.SubdivisionAlgorithm")) == 2:
        return 1.0 / SPLIT_EDGE_PER_FIELD, 1.0
    return 1.0, 1.0 / TET_EDGE_PER_FIELD.get(int(gmsh.option.getNumber("Mesh.Algorithm3D")), 1.37)


def _volume(gmsh, volume_factor: float) -> None:
    """The volume, meshed volume_factor times the size field (the faces already meshed at it)."""
    if abs(volume_factor - 1.0) < 1e-9:
        gmsh.model.mesh.generate(3)
        return
    gmsh.model.mesh.generate(2)
    f0 = float(gmsh.option.getNumber("Mesh.MeshSizeFactor"))
    gmsh.option.setNumber("Mesh.MeshSizeFactor", f0 * volume_factor)
    try:
        gmsh.model.mesh.generate(3)
    finally:
        gmsh.option.setNumber("Mesh.MeshSizeFactor", f0)


def _generate(gmsh, merges: dict[str, Any], cusps: list[dict[str, Any]] | None = None,
              volume_factor: float = 1.0, notes: list[str] | None = None) -> list[dict[str, Any]]:
    """The mesh (_generate_tets); hexahedra by splitting are split after it, every one valid (engineer/split_hex:
    gmsh's own split put new nodes across a hole's seam and folded hexahedra there). `notes`: the build's notes, for
    what the split kept straight. Returns the cusps closed."""
    if int(gmsh.option.getNumber("Mesh.SubdivisionAlgorithm")) != 2:
        return _generate_tets(gmsh, merges, cusps, volume_factor)
    gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 0)
    try:
        done = _generate_tets(gmsh, merges, cusps, volume_factor)
    finally:
        gmsh.option.setNumber("Mesh.SubdivisionAlgorithm", 2)
    try:
        from meshpipeline.engineer import split_hex as SPLIT
        said = SPLIT.words(SPLIT.split(gmsh, SLIVER_FLOOR))
    except Exception as exc:  # noqa: BLE001 - LOCAL FIX, NEVER FATAL: gmsh's own split, as it was
        print(f"split_hex failed, gmsh's split instead: {exc}", file=sys.stderr)
        if not len(gmsh.model.mesh.getElementsByType(5)[0]):
            gmsh.model.mesh.refine()
        said = ""
    if said and notes is not None:
        notes.append(said)
    return done


def _generate_tets(gmsh, merges: dict[str, Any], cusps: list[dict[str, Any]] | None = None,
                   volume_factor: float = 1.0) -> list[dict[str, Any]]:
    """The mesh: with tiny faces merged, the surfaces first and their nodes put back on the CAD (MESH-9); with cusps
    at split lines, the curves first and each split line aligned with its other edge, then the surfaces and the
    cusps closed (CUSP-1); then the volume. Returns the cusps closed. A mesh the cusps break is made again as drawn
    (each cusp says why), never a failed build."""
    tiny = bool(merges and (merges.get("faces") or merges.get("chains")))
    if cusps:
        from meshpipeline.engines.gmsh import fea_cusp as CUSP

        try:
            gmsh.model.mesh.generate(1)
            CUSP.align(gmsh, cusps)
            gmsh.model.mesh.generate(2)
            if tiny:
                _settle(gmsh, merges)
            done = CUSP.close(gmsh, cusps)
            _volume(gmsh, volume_factor)
            return done
        except Exception as exc:      # noqa: BLE001 - the cusps as drawn, said; the part is meshed without them
            for c in cusps:
                c["left"] = f"meshing through it failed ({str(exc)[:120]}), so the part was meshed as drawn"
            gmsh.model.mesh.clear()
    if tiny:
        gmsh.model.mesh.generate(2)
        _settle(gmsh, merges)
    _volume(gmsh, volume_factor)
    return []


def _settle(gmsh, merges: dict[str, Any]) -> None:
    from meshpipeline.engines.gmsh import fea_tiny as TINY

    TINY.settle_nodes(gmsh, merges)


def _joints(gmsh, controls: list[dict[str, Any]], facts: dict[str, Any], result: dict[str, Any]) -> None:
    """An assembly's joints on the built mesh (engines/fea_engineer_joints.facts): every pair of parts that meets, how
    it is joined, the joints as the solver files will write them and the open-joint check, in the facts; each
    set_joints command's row says what it did, and with none the default (bonded where the parts touch) is said.
    Never fatal: joints that cannot be read are said, and the mesh stands."""
    cmds = [c for c in controls if c.get("op") == "joints"]
    vols = [int(t) for _d, t in gmsh.model.getEntities(3)]
    if len(vols) < 2:
        for c in cmds:
            result["applied"].append({"id": c.get("id"), "op": "joints", "done": False,
                                      "note": "this part is one solid: there is nothing to join"})
        return
    from meshpipeline.engines import fea_engineer_joints as J
    from meshpipeline.engines.gmsh.abaqus_deck import from_gmsh, non_tet

    done = False
    try:
        mesh = from_gmsh(gmsh, vols, by_tag=True)
        if non_tet(mesh):
            block = {"parts": len(vols), "words": "the parts hold hexahedra, prisms or pyramids: the solver files are "
                                                  "one mesh (the parts share their nodes where they touch, each part "
                                                  "an element set); contact and ties are written for tetrahedra only"}
        else:
            block = J.facts(mesh, controls, mm_per_unit=1.0)
            done = True
    except Exception as exc:      # noqa: BLE001 - the mesh stands; the joints unread are said
        block = {"parts": len(vols), "error": f"{type(exc).__name__}: {str(exc)[:200]}",
                 "words": f"the joints could not be read on this mesh ({type(exc).__name__}: {str(exc)[:160]}); the "
                          "solver files share nodes where the parts touch"}
    facts["joints"] = block
    opened = list(block.get("open") or [])
    for c in cmds:
        mine = [str(r.get("words")) for r in block.get("pairs") or [] if r.get("by") == c.get("id")]
        if mine:
            note = "; ".join(mine[:6]) + (f"; and {len(mine) - 6} more pairs (look_record lists them)"
                                          if len(mine) > 6 else "")
        elif done:
            note = ("none of the pairs it names touch or face each other within the gap, or a later joints command "
                    "covers them, so it joined nothing")
        else:
            note = str(block.get("words"))
        if opened:
            note += "; " + "; ".join(opened)
        result["applied"].append({"id": c.get("id"), "op": "joints", "done": done and bool(mine), "note": note})
    if not cmds:
        result["notes"].append(f"{len(vols)} parts: {block.get('words')}" + ("; " + "; ".join(opened) if opened
                                                                              else ""))


def _limits(controls: list[dict[str, Any]], facts: dict[str, Any], applied: list[dict[str, Any]]) -> None:
    """set_quality_limits on an FEA solid mesh (clean-out E2, 18 Dec: it got no row): each limit measured on the
    built mesh and said met or not; a CFD face measure is said to be one. Done = every measured limit met."""
    c = next((c for c in reversed(controls) if c.get("op") == "quality_limits"), None)
    if c is None:
        return
    shape, q, g = facts.get("shape") or {}, facts.get("quality") or {}, facts.get("growth") or {}
    words, measured, met = [], {}, []
    for key, got, what, most in (("min_quality", q.get("min"), "worst element shape (scaled Jacobian)", False),
                                 ("max_aspect_ratio", shape.get("max_aspect"), "largest aspect ratio", True),
                                 ("max_growth", g.get("max"), "largest size ratio of two neighbours", True)):
        if c.get(key) is None:
            continue
        want = float(c[key])
        if got is None:
            words.append(f"{what}: could not be measured on this mesh")
            met.append(False)
            continue
        ok = float(got) <= want if most else float(got) >= want
        measured[key] = got
        met.append(ok)
        words.append(f"{what} {got:g}, asked {'at most' if most else 'at least'} {want:g}: "
                     + ("met" if ok else "not met"))
    for key, what in (("max_non_ortho", "non-orthogonality"), ("max_skewness", "skewness")):
        if c.get(key) is not None:
            words.append(f"{what} is a flow-mesh (CFD) face measure, not measured on an FEA solid; min_quality is "
                         "the shape limit here")
    if c.get("min_quality") is not None and measured.get("min_quality") is not None \
            and float(measured["min_quality"]) < float(c["min_quality"]):
        words.append("the route meshes to its own floor and takes no shape target: set_optimise (netgen, mend) or a "
                     "local size at the bad spots lifts the worst shape")
    applied.append({"id": c.get("id"), "op": "quality_limits", "done": bool(met) and all(met),
                    "measured": measured, "note": "; ".join(words)})


def _rest_rowed(controls: list[dict[str, Any]], applied: list[dict[str, Any]]) -> None:
    """EVERY COMMAND GETS A ROW (clean-out E2, 18 Dec: set_domain and set_ground were set and never heard of): one
    the FEA route has no setting for is said, never dropped."""
    rowed = {r.get("id") for r in applied}
    for c in controls:
        if c.get("id") in rowed or c.get("op") == "engine":
            continue
        op = str(c.get("op"))
        note = ("an FEA solid mesh has no far-field box or ground; they are for external CFD"
                if op in ("domain", "ground") else
                f"the FEA route has no setting for {op.replace('_', ' ')}; nothing changed for it")
        applied.append({"id": c.get("id"), "op": op, "done": False, "note": note})


def _worst_tet10(gmsh) -> float | None:
    """The worst minSICN over the quadratic elements: 10-node tetrahedra and 20- or 27-node hexahedra (a split mesh at
    order 2), None when there are none."""
    worst = None
    for kind in (11, 17, 12):
        tags, _n = gmsh.model.mesh.getElementsByType(kind)
        if len(tags):
            w = float(min(gmsh.model.mesh.getElementQualities(list(tags), "minSICN")))
            worst = w if worst is None else min(worst, w)
    return worst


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
        if any(c.get("op") == "rework" for c in controls) and _rework(gmsh, job, out, controls, scene, result):
            return
        def setup(into: dict[str, Any]) -> tuple[Any, ...]:
            loaded = GF.load(gmsh, job["cad"], float(job.get("unit_to_mm") or 1.0))
            sizer = Sizer(gmsh, scene)
            field = sizer.run(controls)
            into["applied"] += sizer.applied
            into["automatic_refinement"] = getattr(sizer, "auto_rows", [])
            set_background(gmsh, field)
            if loaded.get("surface"):
                # A PART READ FROM TRIANGLES (17 Dec): gmsh cannot tell inside from outside a volume of triangles
                # before it is meshed, so "this size inside the part" reaches none of its faces (they meshed
                # unbounded, and a long face never finished): the largest size asked caps every size instead
                asked = [float(c["size_mm"]) for c in controls if isinstance(c.get("size_mm"), int | float)]
                gmsh.option.setNumber("Mesh.MeshSizeMax", max([float(sizer._owner_base()), *asked]))
            gmsh.option.setNumber("Mesh.Algorithm", 6)
            gmsh.option.setNumber("Mesh.Algorithm3D", 1)
            gmsh.option.setNumber("Mesh.Optimize", 1)
            # curved (second order) elements: the elastic + optimisation pass that untangles midside nodes moved
            # onto the CAD
            gmsh.option.setNumber("Mesh.HighOrderOptimize", 2)
            # quadratic hexahedra, prisms and pyramids as the solvers take them (20, 15 and 13 nodes, no face or
            # centre nodes); a quadratic tetrahedron has 10 nodes either way
            gmsh.option.setNumber("Mesh.SecondOrderIncomplete", 1)
            order = _elements(gmsh, controls, into["applied"])
            mesher = _volume_mesher(gmsh, controls, into["applied"])
            _compounds(gmsh, controls, into)
            merges = _small_features(gmsh, controls, sizer, field, into["applied"])
            structured = _structured(gmsh, controls, into["applied"])
            cusps = _cusps(gmsh, loaded, merges)
            return loaded, sizer, field, order, mesher, merges, structured, cusps

        loaded, sizer, field, order, mesher, merges, structured, cusps = setup(result)
        cusp_rows = list(cusps)
        whole_f, volume_f = _landing(gmsh)

        def fresh_mesh(tried: bool) -> tuple[Any, ...]:
            # A PART READ FROM TRIANGLES (17 Dec): its faces stand on the triangles read, and clearing the mesh wipes
            # them (gmsh then looped for ever on a solid read from a volume .msh): every try after the first reads
            # the part again, with the same commands (their rows already said once)
            if not loaded.get("surface"):
                gmsh.model.mesh.clear()
                return loaded, sizer, field, order, mesher, merges, structured, cusps
            if not tried:
                return loaded, sizer, field, order, mesher, merges, structured, cusps
            gmsh.clear()
            return setup({"applied": [], "notes": []})
        straight = any(c.get("op") == "optimise" and c.get("method") == "straight_midsides" for c in controls)
        for c in controls:
            if c.get("op") == "exports":
                from meshpipeline.engineer.controls import EXPORTS_BUILT
                fm = [str(f).lower() for f in c.get("formats") or []]
                built = [f for f in fm if f in EXPORTS_BUILT]
                later = {"k": "LS-DYNA .k", "med": "MED", "cgns": "CGNS"}
                not_yet = [later.get(f, f) for f in fm if f not in EXPORTS_BUILT]
                result["applied"].append({
                    "id": c.get("id"), "op": "exports", "done": not not_yet,
                    "note": "; ".join(([", ".join(f"mesh.{f}" for f in built) + " written with the delivery"]
                                       if built else [])
                                      + ([", ".join(not_yet) + " not built yet (later); the .inp, .bdf, .cdb and "
                                          ".msh are written"] if not_yet else []))})
            if c.get("op") == "group":
                what = ", ".join(map(str, c.get("faces") or c.get("parts") or []))
                result["applied"].append({"id": c.get("id"), "op": "group", "done": True,
                                          "note": f"{what} named {c.get('name')!r} in the solver files ("
                                                  + ("a surface and node set" if c.get("faces") else "an element set")
                                                  + " in each)"})
            if c.get("op") in ("layers", "flow"):
                result["applied"].append({"id": c.get("id"), "op": c["op"], "done": False,
                                          "note": "an FEA solid mesh has no boundary layers or flow; they are for "
                                                  "CFD"})
        target = next((int(c["elements"]) for c in reversed(controls) if c.get("op") == "count_target"), None)
        factor = 1.0
        tries: list[tuple[float, int]] = []
        cusps_done: list[dict[str, Any]] = []
        tried = False
        for _i in range(COUNT_TRIES if target else 1):
            gmsh.option.setNumber("Mesh.MeshSizeFactor", factor * whole_f)
            loaded, sizer, field, order, mesher, merges, structured, cusps = fresh_mesh(tried)
            tried = True
            cusps_done = _generate(gmsh, merges, cusps, volume_f, result["notes"])
            n = sum(len(t) for t in gmsh.model.mesh.getElements(3)[1])
            tries.append((factor, n))
            if not target or n == 0 or abs(n / target - 1.0) <= COUNT_TOLERANCE:
                break
            factor *= (n / target) ** (1.0 / 3.0)
        if target and tries:
            best_f, best_n = min(tries, key=lambda fn: abs(fn[1] / target - 1.0))
            if best_f != tries[-1][0]:
                gmsh.option.setNumber("Mesh.MeshSizeFactor", best_f * whole_f)
                loaded, sizer, field, order, mesher, merges, structured, cusps = fresh_mesh(True)
                cusps_done = _generate(gmsh, merges, cusps, volume_f, result["notes"])
            c = next(c for c in reversed(controls) if c.get("op") == "count_target")
            result["applied"].append({"id": c.get("id"), "op": "count_target", "done": True,
                                      "note": f"every size scaled by {best_f:.3g} to reach {best_n:,} elements "
                                              f"(asked {target:,}; counts are never exact)"})
            result["size_factor"] = round(best_f, 4)
        # NO SHAPE PASS UNASKED (the audit, 16 Dec): the worst linear shape is said; a pass is the engineer's
        worst = _worst_tet4(gmsh)
        if worst is not None:
            result["worst_linear_shape"] = round(worst, 4)
            if worst < SLIVER_FLOOR:
                result["notes"].append(f"worst element shape {worst:.3g} before any shape pass (set_optimise "
                                       "netgen can lift it, moving nodes off the sizes asked)")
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
        if merges:
            from meshpipeline.engines.gmsh import fea_tiny as TINY

            if order >= 2:
                TINY.curve_midsides(gmsh, merges)
            TINY.fold_in(gmsh, merges)
        if cusp_rows:
            from meshpipeline.engines.gmsh import fea_cusp as CUSP

            if cusps_done and order >= 2 and not gmsh.option.getNumber("Mesh.SecondOrderLinear"):
                CUSP.curve_midsides(gmsh, cusps_done)
            rec = CUSP.record(cusp_rows, cusps_done)
            result["cusps"] = rec
            said = CUSP.words(rec)
            if said:
                result["notes"].append(said)
        _structured_built(gmsh, structured, result["applied"])
        facts, arrays = GF.mesh_facts(gmsh, fea=True)
        facts["order"] = order
        from meshpipeline.engineer.size_rows import solid_rows
        solid_rows(controls, result["applied"], facts, arrays["C"], arrays["H"], arrays["O"],
                   scale=float(result.get("size_factor") or 1.0), automatic=bool(getattr(sizer, "auto_rows", None)),
                   why_off=_off_why(gmsh))
        walls = GF.through_wall(scene, facts.get("faces") or {})
        if walls:
            facts["through_wall"] = walls
        _joints(gmsh, controls, facts, result)
        _limits(controls, facts, result["applied"])
        _rest_rowed(controls, result["applied"])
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


#: THE CAD'S OWN LINE ON A CUT (16 Dec): a tessellation fine enough to stand beside a flow mesh's first layer - the
#: scene's light one (diag / 30, 16 points round a circle) sat 0.08 mm off a 0.6 mm trailing edge, inside its layers
FINE_DIVISIONS, FINE_POINTS_PER_CIRCLE = 400, 90


def _fine(job: dict[str, Any]) -> None:
    """The part's fine tessellation (cad_fine.npz: nodes mm, triangles), for the red CAD line on a cut."""
    import gmsh
    import numpy as np

    from meshpipeline.engineer import gmsh_facts as GF

    out = Path(job["out"])
    gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 1)
    try:
        GF.load(gmsh, job["cad"], float(job.get("unit_to_mm") or 1.0))
        b = gmsh.model.getBoundingBox(-1, -1)
        diag = float(np.linalg.norm(np.subtract(b[3:], b[:3]))) or 1.0
        gmsh.option.setNumber("Mesh.MeshSizeMax", diag / FINE_DIVISIONS)
        gmsh.option.setNumber("Mesh.MeshSizeMin", diag / 1e5)
        gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", FINE_POINTS_PER_CIRCLE)
        gmsh.option.setNumber("Mesh.Algorithm", 6)
        try:
            gmsh.model.mesh.generate(2)
        except Exception:  # noqa: BLE001 - a face gmsh will not size by curvature (a cone's apex): plain sizes
            gmsh.model.mesh.clear()
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
            gmsh.option.setNumber("Mesh.MeshSizeMax", diag / (2 * FINE_DIVISIONS))
            gmsh.option.setNumber("Mesh.Algorithm", 1)
            gmsh.model.mesh.generate(2)
        tags, xyz, _ = gmsh.model.mesh.getNodes()
        index = np.full(int(tags.max()) + 1, -1, dtype=np.int64)
        index[tags.astype(np.int64)] = np.arange(len(tags))
        _t, nodes = gmsh.model.mesh.getElementsByType(2)
        T = index[np.asarray(nodes, dtype=np.int64).reshape(-1, 3)]
        np.savez_compressed(out / "cad_fine.npz", X=xyz.reshape(-1, 3), T=T)
    finally:
        gmsh.finalize()


def main(argv: list[str]) -> int:
    verb, job_path = argv[1], argv[2]
    job = json.loads(Path(job_path).read_text(encoding="utf-8"))
    Path(job["out"]).mkdir(parents=True, exist_ok=True)
    if verb == "scene":
        _scene(job)
    elif verb == "build":
        _build(job)
    elif verb == "fine":
        _fine(job)
    else:
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
