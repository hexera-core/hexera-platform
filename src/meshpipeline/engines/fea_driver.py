# Responsibility: Build an FEA mesh for one builder attempt: measure the staged solid, ask the AI once for its judgement calls (engines/fea_ai: checked, made exact by the rules), compute the plan, check its element count before meshing, run the engine adapter, and pull the lever ladder when a measured check fails.
# Boundaries: repeatable. It authors nothing a model could get wrong - the model only picks from declared choices, through the AI decision cache, and no answer means the rules' own plan - and it publishes nothing itself (what the user reads comes through finalize and the manifest).
# Collaborates with: agents/builder/invoke.py (calls drive through EngineSpec.build_driver_for), engines/fea_plan.py, engines/fea_size_field.py, engines/fea_ladder.py, engines/gmsh/fea_adapter.py (run in the mesh runner), contracts/decision_record.py (every decision cited), engines/preflight.py (the stop before meshing).
"""THE FEA DRIVER (FEA build step 4).

One attempt:

1. measure the staged solid (cad/fea_measure on geometry.step, the metre B-rep every gmsh run
   meshes), so Face_k in the plan is Face_k in the mesh and in the deck;
2. PLAN-fea-17: an assembly (several bodies) is staged as its parts, fused where they are bonded or
   side by side where they only touch, every face named Part_k_Face_j;
3. compute the plan (engines/fea_plan.py) and its element estimate;
4. PLAN-fea-8: over the detail level, stop BEFORE meshing, with the options (a pre-flight
   refusal: no mesher is started, no time is spent);
5. mesh it (the engine adapter, in the mesh runner), then read the measured checks;
6. a check failed: the next lever of the fixed ladder (engines/fea_ladder.py), at most
   MAX_PASSES passes in the one attempt;
7. LAD-fea-5: the best pass is delivered.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import shutil
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from meshpipeline.cad import surface_model as _surface_model
from meshpipeline.engines import bucket_files as BF
from meshpipeline.engines import fea_ai as FA
from meshpipeline.engines import fea_ladder as L
from meshpipeline.engines import fea_local_rework as FLR
from meshpipeline.engines import fea_part_sizes as PS
from meshpipeline.engines import fea_plan as P
from meshpipeline.engines import fea_times as TIMES
from meshpipeline.engines import shell_machine as SMACH
from meshpipeline.engines import shell_progress as PROG

if TYPE_CHECKING:
    from meshpipeline.agents.builder.driver_run import BuilderDriverRun
    from meshpipeline.contracts.event_stream import ExecutionEventPublisher

logger = logging.getLogger(__name__)

ENGINE = "gmsh"
#: Failure markers this driver ends an attempt with.
NO_SOURCE = "fea_source_missing"
BUILD_FAILED = "fea_build_failed"
#: The mesher ran past its guard clock: our infrastructure, not the part (no lever is pulled).
GUARD_TRIP = "fea_guard_trip"
#: The marker of a mesh built but too big for the worker to collect (kept in the exchange).
TOO_BIG = "fea_too_big_for_worker"
#: RUN-4: the marker, and the gate, of a pass OUR side never ran (its machine could not be started,
#: its result never came back): ours, never the part's - no lever is pulled.
NOT_RUN = "fea_not_run"
NOT_RUN_GATE = "fea_dispatch"
#: The gate a guard trip is reported under (ours, never the part's).
GUARD_GATE = "fea_guard"
#: MESH-2: the gate a mesh that failed AT a flagged CAD spot is reported under.
CAD_DEFECT_GATE = "fea_cad_defect"
#: The plan measures every wall of a part up to this many surface triangles (the geometry check
#: stops at cad/fea_measure.MAX_RAY_TRIANGLES for speed; the plan cannot hold an unmeasured wall).
MAX_RAY_TRIANGLES = 5_000_000
#: What the remote mesher receives besides the plan: the solid and the facts the deck reads.
PAYLOAD = (*P.STAGED_SOLIDS, "cad_face_names.json", P.PLAN_FILE, "gmsh_spec.json", "assembly.brep", "assembly.json",
           # LAD-fea-11: the parts an earlier pass meshed, kept for this one
           "fea_kept_parts.msh", "fea_kept_parts.json",
           # VER-mark18: the marks of the notes (engines/mark_rework.FILE), for a mark asking better quality
           "mark_asks.json",
           # PLAN-fea-34 / MESH-mmg-1: the user's requirements read from the notes (engines/mesh_requirements.FILE).
           # The mesh job's adapter reads them to measure each asked-for limit and to aim the MMG pass; without
           # this file in the payload neither happened on the cloud mesher (dev-areen 11 Nov, job a8cc1718:
           # no limit rows, MMG with no targets), though both did in a run on one machine
           "mesh_requirements.json",
           # NOTE-36 / NOTE-spec25: the promises checked before meshing (engines/promises.FILE). The mesh job's
           # adapter settles each one's outcome on the report's rows (fea_adapter._promises_kept); without this file
           # in the payload a promise met differently or not met before meshing had NO row on the cloud mesher
           # (dev-areen 11 Dec, job f7e474b9: "hex mesh" handed to tetrahedra ended "Of the 1 thing you asked for:
           # 1 met"), though it did in a run on one machine. Absent on a run that promised nothing
           "promises.json",
           # a returned STEP's mesh-size hints, staged for these exact bytes (engines/gmsh/staged_hints.HINTS_FILE);
           # absent on every run without them, so the payload is what it was
           "mesh_hints.json")
#: LAD-fea-11's files (engines/gmsh/fea_adapter.KEEP_MSH / KEEP_JSON)
KEPT_FILES = ("fea_kept_parts.msh", "fea_kept_parts.json")
#: Where each pass's deliverables are kept until the best one is chosen.
PASS_FOLDER = "_fea_pass_{n}"  # noqa: S105 - a folder name, not a secret
#: every file a pass writes that the delivery reads: the solver files ride with their mesh, so the
#: pass restored is restored whole (a later, worse pass never leaves its .bdf / .cdb behind)
DELIVERABLES = ("mesh.inp", "mesh.bdf", "mesh.cdb", "mesh.msh", "quality.json", P.PLAN_FILE, "gmsh_spec.json")
#: The zones alone past this many elements are past the limit: the histogram stops counting.
STOP_ELEMENTS = 1.5 * P.ELEMENT_LIMIT


# #
# measure and plan (in the worker, pure but for the reading of the staged solid)
# #

def _staging_note(ws: Path) -> dict | None:
    """TIME-22: what the staging said of itself when its clock ran out (engines/gmsh/gmsh_runner.STAGE_NOTE_FILE)."""
    from meshpipeline.engines.gmsh.gmsh_runner import STAGE_NOTE_FILE

    try:
        note = json.loads((ws / STAGE_NOTE_FILE).read_text())
    except (OSError, ValueError):
        return None
    return note if isinstance(note, dict) and note.get("words") else None


def staged_solid(ws: Path) -> Path | None:
    """PLAN-fea-15: the staged solid the FEA path reads - gmsh's own B-rep file when the staging
    wrote one, else the STEP; None when neither is there."""
    return next((ws / n for n in P.STAGED_SOLIDS if (ws / n).exists()), None)


#: SHMESH-140: the box is read in a forked child of its own (when this process has no gmsh running). gmsh's STL bounds
#: mesh the part with OpenCASCADE's parallel mesher, which starts OpenCASCADE's thread pool in the process; a process
#: forked after that has the pool but not its threads, and gmsh's quad mesher waited on them forever in every forked
#: child (a plain plate: 150 s a try, then today's mesh). Read in a child, the pool dies with it
BOX_FORKED = True
BOX_FORK_S = 120.0


def _metre_box(step: Path) -> tuple[list[float], float]:
    """The staged solid's box in metres, as gmsh reads it (the reader every gmsh run uses)."""
    import gmsh

    if BOX_FORKED and hasattr(os, "fork") and not gmsh.isInitialized():
        from meshpipeline.engines.gmsh import shell_quadqs as sqq

        try:
            box, diag = sqq._forked(lambda: _metre_box_here(step), BOX_FORK_S)
            return [float(x) for x in box], float(diag)
        except Exception as exc:  # noqa: BLE001 - read here then, as before
            logger.info("the staged box was read here: its forked read failed (%s)", type(exc).__name__)
    return _metre_box_here(step)


def _metre_box_here(step: Path) -> tuple[list[float], float]:
    """_metre_box in this process."""
    import gmsh

    mine = not gmsh.isInitialized()
    if mine:
        gmsh.initialize(interruptible=False)
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.option.setNumber("Geometry.OCCBoundsUseStl", 1)
        gmsh.model.add("fea_box")
        gmsh.model.occ.importShapes(str(step))
        gmsh.model.occ.synchronize()
        box = list(gmsh.model.getBoundingBox(-1, -1))
        gmsh.model.remove()
    finally:
        if mine:
            gmsh.finalize()
    diag = math.dist(box[:3], box[3:])
    return box, diag


#: MESH-8 FOR A SINGLE PART: the skins its staged solid was opened without, and each face's CAD origin (the
#: workspace file the mesher reads to name every face for the CAD face it came from)
SKINS_FILE = "skins.json"
#: the staged solid as the CAD drew it, kept beside the opened one
CAD_SOLID = "geometry_cad.brep"


def open_single_skins(ws: Path) -> dict | None:
    """MESH-8 FOR A SINGLE PART: a part whose staged solid has skins of no thickness (cad/zero_skins - a pocket
    or hole cut exactly to a wall, its floor left lying on that wall) is staged again with each skin left out and
    its outline opened through the face it lay on, as an assembly's parts are (cad/fea_assembly.stage). Writes the
    opened solid as geometry.brep (the drawn one kept as CAD_SOLID) and SKINS_FILE: {"origin": the CAD face of
    each face of the opened solid, "faces": the CAD's face count, "skins": [{"part", "faces", "on", "pairs"}]}.
    None when there is nothing to open (no skin, several bodies, a file not read); {"note"} when the opened copy was
    not sound - the part is then meshed as drawn, said. Never raises."""
    import shutil

    from OCP.BRepTools import BRepTools

    from meshpipeline.cad import fea_assembly as A
    from meshpipeline.cad import zero_skins as Z
    from meshpipeline.cad.scout import read_cad

    try:
        if (ws / SKINS_FILE).exists() and (ws / CAD_SOLID).exists():
            # ALREADY OPENED (this workspace driven again): the staged solid is the opened one; its record stands
            return json.loads((ws / SKINS_FILE).read_text())
        staged = staged_solid(ws)
        if staged is None:
            return None
        parts = A.solids(read_cad(staged))
        if len(parts) != 1:
            return None
        opened = Z.open_skins(parts[0])
        if opened.note:
            return {"note": opened.note}
        if not opened.skins:
            return None
        n = len(Z._faces(parts[0]))
        if staged.suffix == ".brep":
            shutil.copyfile(staged, ws / CAD_SOLID)
        else:
            BRepTools.Write_s(parts[0], str(ws / CAD_SOLID))
        BRepTools.Write_s(opened.solid, str(ws / "geometry.brep"))
        pairs = [A.skin_pair(f"Face_{k.skin}", f"Face_{k.on}") for k in opened.skins]
        info = {"origin": [int(o) for o in opened.origin], "faces": n,
                "skins": [{"part": "The part", "faces": [p["face"] for p in pairs],
                           "on": sorted({p["on"] for p in pairs}, key=lambda f: int(f.rsplit("_", 1)[-1])),
                           "pairs": pairs}]}
        (ws / SKINS_FILE).write_text(json.dumps(info, indent=1))
        return info
    except Exception as exc:  # noqa: BLE001 - meshed as drawn, as before MESH-8 reached single parts
        logger.warning("fea driver: a single part's skins were not opened (%s: %s)", type(exc).__name__, exc)
        return {"note": f"its skins could not be opened ({type(exc).__name__})"}


def named_as_cad(record: dict, surface, info: dict) -> dict:
    """The measurement of an opened single part (open_single_skins) said in the CAD's own face names: each face
    Face_k of the opened solid renamed to the CAD face it came from, every skin face kept as a face of the part
    (kind "skin", the face it lies on) so the CAD's face count stands, and the skins recorded. Returns the record."""
    from meshpipeline.cad import fea_assembly as A

    origin = [int(o) for o in info.get("origin") or []]
    names = [f"Face_{o}" for o in origin]
    out = A.rename_record(record, names)
    out["face_names"] = record.get("face_names") or "Face_k"
    if len(surface.names) == len(names):
        surface.names = list(names)
    faces = dict(out.get("faces") or {})
    for sk in info.get("skins") or []:
        for pr in sk.get("pairs") or []:
            faces[str(pr["face"])] = {"kind": "skin", "skin_on": pr.get("on"), "words": pr.get("words")}
    out["faces"] = faces
    out["skins"] = list(info.get("skins") or [])
    out.setdefault("notes", [])
    out["notes"] = [*out["notes"], *A.skin_notes(out["skins"])]
    return out


def _faces_in(shape) -> int:
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape

    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, m)
    return m.Extent()


def _encloses(solid, diag: float) -> bool:
    """SHELL-15k: whether a solid made from a closed shell encloses a volume at all (more than cad/validity's
    ZERO_VOLUME_RATIO of the file's size cubed). A face written twice sews into a closed pocket of no volume: no
    solid, and the file is still the surface it is (SURF-9 leaves the second copy out)."""
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps

    from meshpipeline.cad.validity import ZERO_VOLUME_RATIO

    g = GProp_GProps()
    BRepGProp.VolumeProperties_s(solid, g)
    return abs(float(g.Mass())) > ZERO_VOLUME_RATIO * diag ** 3


def _plain_solids(shape, tol: float, diag: float) -> tuple[Any, int, int]:
    """MESH-1 as it always was: the file's shells sewn within `tol`, each closed one made a solid. Returns (the
    compound of those solids, how many, how many faces they hold)."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Compound

    from meshpipeline.cad.validity_brep import _sew

    sewn = _sew(shape, tol) or shape
    comp = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(comp)
    made = 0
    ex = TopExp_Explorer(sewn, TopAbs_SHELL)
    while ex.More():
        shell = TopoDS.Shell_s(ex.Current())
        ex.Next()
        if not BRep_Tool.IsClosed_s(shell):
            continue
        mk = BRepBuilderAPI_MakeSolid(shell)
        if mk.IsDone() and _encloses(mk.Solid(), diag):
            b.Add(comp, mk.Solid())
            made += 1
    for shell in _lone_closed_faces(sewn):
        # MESH-1d: a face that closes on itself (a whole sphere or torus, its only edges its seam and its poles) is a
        # closed shell of one face - the sewing hands it back as a face, never as a shell
        mk = BRepBuilderAPI_MakeSolid(shell)
        if mk.IsDone() and _encloses(mk.Solid(), diag):
            b.Add(comp, mk.Solid())
            made += 1
    return comp, made, _faces_in(comp) if made else 0


#: MESH-1d: ONE READING OF "THE FACES CLOSE" for both routes. A face no shell holds whose every edge is its own seam or
#: a pole (a whole sphere, a torus, a closed B-spline body written as one face) closes on itself: MESH-1 reads it as the
#: closed shell of one face it is, as SURF-1's measure (no free edge) already did. Before, the sewing handed such faces
#: back loose, MESH-1 found no shell and called the file open, and the surface run then refused it as closed - the part
#: fell between the two routes (30 balls in one IGES: no mesh)
LONE_CLOSED_FACE_RULE = "MESH-1d"


#: MESH-1e: WHETHER THE FACES CLOSE IS READ IN MILLIMETRES TOO. The stage writes the file in metres; the surface route
#: reads it in millimetres (SURF-15). OpenCASCADE's sewing keeps fixed absolute precisions, so the same faces can sew
#: open in metres and closed in millimetres: a 79 mm circuit board with its parts (1,567 faces) left 8 free edges in
#: metres - MESH-1 called it open - and none in millimetres - the surface run refused it as closed. When the metre
#: reading makes no solid that holds the file, the faces are sewn again in millimetres, as the surface route sews them;
#: the solids that reading makes (scaled back to metres) are the staged solid when they hold more faces.
MM_READING_RULE = "MESH-1e"


def _scaled(shape, factor: float):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    from OCP.gp import gp_Pnt, gp_Trsf

    t = gp_Trsf()
    t.SetScale(gp_Pnt(0.0, 0.0, 0.0), float(factor))
    return BRepBuilderAPI_Transform(shape, t, True).Shape()


def _plain_solids_in_mm(step: Path, shape, diag: float) -> tuple[Any, int, int] | None:
    """MESH-1e: _plain_solids on the faces in millimetres, its solids scaled back to the staged unit. None when the
    staged file is already in millimetres, or the reading fails or makes no solid."""
    try:
        mm = staged_mm_per_unit(step)
        if abs(mm - 1.0) < 1e-9 or mm <= 0:
            return None
        comp, made, held = _plain_solids(_scaled(shape, mm), _sew_tolerance() * diag * mm, diag * mm)
        return (_scaled(comp, 1.0 / mm), made, held) if made else None
    except Exception as exc:  # noqa: BLE001 - the metre reading stands
        logger.info("fea driver: the faces were not read in millimetres (%s)", type(exc).__name__)
        return None


def _sew_tolerance() -> float:
    from meshpipeline.cad.validity_brep import SEW_TOLERANCE

    return float(SEW_TOLERANCE)


def _lone_closed_faces(sewn) -> list:
    """MESH-1d: each face of `sewn` that no shell holds and that closes on itself, as a shell of that one face."""
    from OCP.BRep import BRep_Builder, BRep_Tool
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS, TopoDS_Shell

    out = []
    ex = TopExp_Explorer(sewn, TopAbs_FACE, TopAbs_SHELL)
    while ex.More():
        face = TopoDS.Face_s(ex.Current())
        ex.Next()
        edges = TopExp_Explorer(face, TopAbs_EDGE)
        some, closes = False, True
        while edges.More():
            e = TopoDS.Edge_s(edges.Current())
            edges.Next()
            some = True
            if not (BRep_Tool.Degenerated_s(e) or BRep_Tool.IsClosed_s(e, face)):
                closes = False
                break
        if not (some and closes):
            continue
        shell = TopoDS_Shell()
        b = BRep_Builder()
        b.MakeShell(shell)
        b.Add(shell, face)
        shell.Closed(True)
        out.append(shell)
    return out


def _solidified(shape, diag: float, seen: dict | None = None) -> tuple[Any, int, int] | None:
    """SHELL-15j: the file's loose faces read as the solids they bound THE WAY THE MID-SURFACE EXTRACTION READS THEM
    (cad/midsurface.solidify, SHELL-15): a surface written in another form (an IGES file's surface of revolution or
    B-spline) re-made as the plane, cylinder, cone, sphere or torus it is, the sewing tolerance measured from the
    faces' own gaps, bodies that touch kept apart, a sealed cavity put into its body, every solid checked valid.
    Returns (the compound of those solids, how many, how many faces they hold); None when it makes none or fails.
    TIME-10: its volume maker stops at SOLIDIFY_LIMIT_S (`seen` is then told "solidify_unfinished": None)."""
    from OCP.BRep import BRep_Builder
    from OCP.BRepCheck import BRepCheck_Analyzer
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS_Compound

    from meshpipeline.cad import midsurface as ms

    try:
        read_as, _notes = ms.solidify(shape, 1.0, volumes_limit_s=SOLIDIFY_LIMIT_S)
        comp = TopoDS_Compound()
        b = BRep_Builder()
        b.MakeCompound(comp)
        made = 0
        ex = TopExp_Explorer(read_as, TopAbs_SOLID)
        while ex.More():
            solid = ex.Current()
            ex.Next()
            if not BRepCheck_Analyzer(solid).IsValid():
                return None
            if not _encloses(solid, diag):
                continue
            b.Add(comp, solid)
            made += 1
        return (comp, made, _faces_in(comp)) if made else None
    except ms.VolumesStopped:
        # TIME-10: the volume maker ran past its limit - the plain sewing stands, and the run says so
        logger.warning("fea driver: the loose faces' volume maker ran past %.0f s and was stopped", SOLIDIFY_LIMIT_S)
        if seen is not None:
            seen["solidify_unfinished"] = SOLIDIFY_LIMIT_S
        return None
    except Exception as exc:  # noqa: BLE001 - the plain sewing stands
        logger.warning("fea driver: the loose faces were not read as the extraction reads them (%s)",
                       type(exc).__name__)
        return None


#: TIME-10 (rulebook 77): THE VOLUME MAKER OF THE SECOND READING OF A FILE'S LOOSE FACES (_solidified, through
#: cad/midsurface._volumes_of) RUNS IN A PROCESS OF ITS OWN AND STOPS AT THIS MANY SECONDS; the plain stitch's reading
#: then stands, and the run says so. Unbounded it ran 930 s on a public 1,423-face IGES assembly and then failed, while
#: the plain stitch had already closed every face into 2 solids in 1.5 s. 3 times the slowest second reading measured
#: that made a solid (104 s, a public impeller)
SOLIDIFY_LIMIT_S = 300.0
SOLIDIFY_RULE = "TIME-10"


def solidify_unfinished_words(limit_s: float = SOLIDIFY_LIMIT_S) -> str:
    """TIME-10's one line for the user."""
    return (f"Joining your file's faces the slower, finer way did not finish in {limit_s / 60:g} minutes, so they "
            "were joined by plain stitching alone. The mesh goes ahead.")


#: MESH-1b: the share of the file's face area the solids read from its shells must hold to stand for the file (the
#: rest is an allowance for faces a solid reading re-makes - an IGES cylinder's two halves made one)
SOLIDS_HOLD_SHARE = _surface_model.CLOSED_HOLD_SHARE        # SURF-19: the surface route reads the same share


def _held_share(shape, comp) -> float:
    """MESH-1b: the share of `shape`'s face area that the solids `comp` hold (1.0 for a file of no area)."""
    from meshpipeline.cad.midsurface import _area

    whole = float(_area(shape))
    return 1.0 if whole <= 0 else min(1.0, float(_area(comp)) / whole)


RULE_FILE_ORDER = "MESH-1g"


def in_file_order(shape, comp, diag: float):
    """MESH-1g: THE SOLIDS MADE FROM A FILE'S CLOSED FACES KEEP THE FILE'S FACE ORDER. Face k of the run (its sizes, its
    named group, the delivered mesh) is face k the user saw and picked on the model at intake, which is numbered from
    the file as staged. Sewing hands the faces back in its own order: on a 69-face IGES pipe joint 62 faces changed
    number, so "0.5 mm on the 5 faces I picked" was looked up under the same five numbers on other faces (11 Dec).
    Each made face is tied to the file's face of the same area and centre; when every one is tied, one to one, the
    shells are rebuilt with their faces in the file's order (the same faces, edges and orientations - nothing is
    re-made). Anything else - a face merged, split or dropped, a placed shell, a check that fails - returns `comp`
    as it was. Never raises."""
    try:
        from OCP.BRep import BRep_Builder
        from OCP.BRepCheck import BRepCheck_Analyzer
        from OCP.BRepGProp import BRepGProp
        from OCP.GProp import GProp_GProps
        from OCP.TopAbs import TopAbs_FACE, TopAbs_SHELL, TopAbs_SOLID
        from OCP.TopExp import TopExp
        from OCP.TopoDS import TopoDS, TopoDS_Compound, TopoDS_Iterator, TopoDS_Shell, TopoDS_Solid
        from OCP.TopTools import TopTools_IndexedMapOfShape

        def faces_of(s):
            m = TopTools_IndexedMapOfShape()
            TopExp.MapShapes_s(s, TopAbs_FACE, m)
            return m

        def sig(f):
            g = GProp_GProps()
            BRepGProp.SurfaceProperties_s(f, g)
            c = g.CentreOfMass()
            return abs(float(g.Mass())), (c.X(), c.Y(), c.Z())

        old_map, new_map = faces_of(shape), faces_of(comp)
        n = new_map.Extent()
        if n < 2 or n != old_map.Extent():
            return comp
        old = [sig(TopoDS.Face_s(old_map.FindKey(i))) for i in range(1, n + 1)]
        origin: list[int] = []
        for j in range(1, n + 1):
            a, c = sig(TopoDS.Face_s(new_map.FindKey(j)))
            near = [(math.dist(c, oc), i) for i, (oa, oc) in enumerate(old)
                    if abs(oa - a) <= FILE_ORDER_AREA * max(a, oa) and math.dist(c, oc) <= FILE_ORDER_CENTRE * diag]
            if not near:
                return comp
            origin.append(min(near)[1])
        if len(set(origin)) != n or origin == list(range(n)):
            return comp                       # not one to one, or already in the file's order

        def kids(s):
            it, out = TopoDS_Iterator(s, False, False), []
            while it.More():
                out.append(it.Value())
                it.Next()
            return out

        def first(s) -> int:
            return min(origin[new_map.FindIndex(f) - 1] for f in kids_faces(s))

        def kids_faces(s):
            m = faces_of(s)
            return [m.FindKey(i) for i in range(1, m.Extent() + 1)]

        b = BRep_Builder()
        out = TopoDS_Compound()
        b.MakeCompound(out)
        tops = kids(comp) if comp.ShapeType().name.endswith("COMPOUND") else [comp]
        if any(not t.Location().IsIdentity() for t in tops):
            return comp
        for top in sorted(tops, key=first):
            if top.ShapeType() != TopAbs_SOLID:
                return comp
            solid = TopoDS_Solid()
            b.MakeSolid(solid)
            for sh in kids(top):
                if sh.ShapeType() != TopAbs_SHELL or not sh.Location().IsIdentity():
                    return comp
                fs = kids(sh)
                if any(f.ShapeType() != TopAbs_FACE or not new_map.Contains(f) for f in fs):
                    return comp
                shell = TopoDS_Shell()
                b.MakeShell(shell)
                for f in sorted(fs, key=lambda f: origin[new_map.FindIndex(f) - 1]):
                    b.Add(shell, f)
                shell.Closed(sh.Closed())
                shell.Orientation(sh.Orientation())
                b.Add(solid, shell)
            solid.Orientation(top.Orientation())
            b.Add(out, solid)
        # the same solids, only listed in another order: every face still there once, in the file's order, and as
        # sound as the ones sewn
        got = faces_of(out)
        if got.Extent() != n or [origin[new_map.FindIndex(got.FindKey(i)) - 1] for i in range(1, n + 1)] != list(range(n)):
            return comp
        if BRepCheck_Analyzer(comp).IsValid() and not BRepCheck_Analyzer(out).IsValid():
            return comp
        va, vb = GProp_GProps(), GProp_GProps()
        BRepGProp.VolumeProperties_s(comp, va)
        BRepGProp.VolumeProperties_s(out, vb)
        if abs(float(va.Mass()) - float(vb.Mass())) > 1e-9 * max(abs(float(va.Mass())), 1e-300):
            return comp
        logger.info("%s: %d faces of the solids made from the file's faces put back in the file's order",
                    RULE_FILE_ORDER, sum(1 for k, o in enumerate(origin) if k != o))
        return out
    except Exception:  # noqa: BLE001 - the solids as sewn
        logger.warning("%s: the file's face order was not restored", RULE_FILE_ORDER, exc_info=True)
        return comp


#: a made face is the file's face when its area is within this share and its centre within this share of the diagonal
FILE_ORDER_AREA = 0.01
FILE_ORDER_CENTRE = 0.002


def solids_from_shells(ws: Path, seen: dict | None = None) -> int:
    """MESH-1: A FILE OF FACES THAT CLOSE is read as the solid it bounds: a STEP or IGES written as closed
    shells with no solid entity (aircraft and keel surfaces, 24 Oct gate) - the shells are made solids,
    sewn first only within the clean check's own tight tolerance (cad/validity_brep), nothing else
    touched. SHELL-15j: the same faces are also read the way the mid-surface extraction reads loose faces
    (_solidified), and that reading is the staged solid when it puts at least as many of the file's faces into
    solids - so an IGES copy's staged solid is its STEP's, for the solid mesh and the shell alike. Writes
    geometry.brep and returns how many solids it made (0: nothing to do, or no shell closes - the part is then
    meshed, or refused, as it stands). `seen` (when given) is told "open": True for a file with no solid none of
    whose shells closes - a surface for engines/surface_run to read (SURF-1). MESH-1b: solids that hold less than
    SOLIDS_HOLD_SHARE of the file's face area are no reading of the file - it is the surface it is ("open", and
    "partial" says what closed)."""
    from OCP.BRepTools import BRepTools
    from OCP.TopAbs import TopAbs_SOLID
    from OCP.TopExp import TopExp_Explorer

    from meshpipeline.cad.scout import read_cad
    from meshpipeline.cad.validity_brep import SEW_TOLERANCE, _bbox

    step = staged_solid(ws)
    if step is None:
        return 0
    shape = read_cad(step)
    if TopExp_Explorer(shape, TopAbs_SOLID).More():
        return 0
    lo, hi = _bbox(shape)
    if lo is None:
        return 0
    diag = float(math.dist(tuple(lo), tuple(hi)))
    comp, made, held = _plain_solids(shape, SEW_TOLERANCE * diag, diag)
    read_as = _solidified(shape, diag, seen)
    if read_as is not None and read_as[2] >= held:
        comp, made, held = read_as
    if not made or _held_share(shape, comp) < SOLIDS_HOLD_SHARE:
        # MESH-1e: the faces read again in millimetres - the unit the surface route reads them in (SURF-15) - so the
        # two routes never read the same faces two ways
        in_mm = _plain_solids_in_mm(step, shape, diag)
        if in_mm is not None and in_mm[2] > held:
            comp, made, held = in_mm
            if seen is not None:
                seen["read_in_mm"] = made
    if made and (share := _held_share(shape, comp)) < SOLIDS_HOLD_SHARE:
        # MESH-1b: the solids stand for the FILE only when they hold its faces. A sheet with a few faces that happen
        # to close (two beads' pockets on a stamped panel: 8 of its 73 faces) is the surface it is - reading the
        # pockets as the part dropped the rest of it without a word, and a fragment was delivered as "passed"
        if seen is not None:
            seen["partial"] = {"solids": made, "faces_held": held, "faces": _faces_in(shape),
                               "area_share": round(share, 4)}
        made = 0
    if made:
        comp = in_file_order(shape, comp, diag)
        BRepTools.Write_s(comp, str(ws / "geometry.brep"))
        from meshpipeline.engines.shell_delivery import write_kept

        # MESH-1c: the staged file now holds this share of the upload - a shell made on it is measured against the
        # upload, so a reading that dropped faces is never a quiet pass
        write_kept(ws, ws / "geometry.brep", _held_share(shape, comp))
        if seen is not None:
            seen["closed"] = made          # SURF-14: the solids came from the file's closed surfaces
    elif seen is not None:
        seen["open"] = True
    return made


#: a measurement made with its suspect checks left for later: the workspace -> (its cache key, healed)
_PENDING: dict[str, tuple[str, bool]] = {}


def measure_staged(ws: Path, *, suspects: bool = True) -> tuple[dict, Any, float]:
    """(the measurement record in mm, its labelled surface in mm, the part's diagonal in m). `suspects` off: the
    suspected-defect checks are left for check_staged_suspects (the run says them as their own step); a record
    measured before already has them."""
    from meshpipeline.cad.fea_measure import measure_cad_surface
    from meshpipeline.cad.scout import read_cad

    step = staged_solid(ws) or ws / "geometry.step"
    _box, diag_m = _metre_box(step)
    shape = read_cad(step)
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    b = Bnd_Box()
    # THE TIGHT BOX: OpenCASCADE's plain box is padded by the shapes' tolerances, about 6% of an 8 mm
    # nut - every length of a small part's record (walls, radii, the cusps' places) came out short
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    x0, y0, z0, x1, y1, z1 = b.Get()
    diag_read = math.dist((x0, y0, z0), (x1, y1, z1))
    if diag_read <= 0 or diag_m <= 0:
        raise ValueError("the staged solid has no size")
    # the staged STEP is in metres whatever unit its header names: the scale is read off the two
    # readers' boxes, so the record is millimetres either way - and a unit is a power of ten, so the
    # ratio is snapped to one (the two boxes never agree to the last digit)
    ratio = 1000.0 * diag_m / diag_read
    mm_per_unit = 10.0 ** round(math.log10(ratio)) if ratio > 0 else ratio
    # THE SAME SOLID, MEASURED BEFORE (cad/fea_measure_cache, keyed on the staged file's digest): its record is
    # read back and only the surface the plan sizes on is tessellated again - no walls ray-traced, no Boolean
    # checks run a second time (a landing gear's plan spent 1054 s of its 1090 s measurement on those)
    from meshpipeline.cad import fea_measure_cache as MC

    cache_key = MC.key_for(step, mm_per_unit=mm_per_unit, max_ray_triangles=MAX_RAY_TRIANGLES)
    kept = MC.load(cache_key)
    if kept is not None:
        surface = _surface_again(shape, mm_per_unit, healed=bool(kept.get("healed")))
        if surface is not None:
            logger.info("fea driver: the staged solid was measured before - its record reused")
            return kept["record"], surface, diag_m
    healed = False
    try:
        record, surface = measure_cad_surface(shape, mm_per_unit=mm_per_unit, max_ray_triangles=MAX_RAY_TRIANGLES)
    except Exception as exc:  # noqa: BLE001 - healed and measured again; a second failure is the part's
        # PLAN-fea-15: A SHAPE THE MEASURE CANNOT READ is healed (OpenCASCADE's ShapeFix: wires,
        # edges, faces, shells) and measured again, so the part still gets a plan
        from OCP.ShapeFix import ShapeFix_Shape

        logger.warning("fea driver: the staged solid could not be measured as read (%s) - healing it", exc)
        fix = ShapeFix_Shape(shape)
        fix.Perform()
        record, surface = measure_cad_surface(fix.Shape(), mm_per_unit=mm_per_unit,
                                              max_ray_triangles=MAX_RAY_TRIANGLES)
        record.setdefault("notes", []).append(f"the CAD was healed before it was measured ({exc})")
        healed = True
    if not suspects:
        _PENDING[str(ws)] = (cache_key, healed)
        return record, surface, diag_m
    _suspects_into(record, shape)
    MC.save(cache_key, {"record": record, "healed": healed})
    return record, surface, diag_m


def _suspects_into(record: dict, shape) -> None:
    """MESH-1: WHERE THE CAD MAY BE BROKEN, measured on this very solid (detect only, never a stop): the mesh is
    tried; a valid one is delivered with a note, and only a failure AT that spot is the CAD's. Each check is
    time-boxed (cad/suspect_defects); what it did not check in its time is said (`suspects_unchecked`)."""
    try:
        from meshpipeline.cad import suspect_defects as SD
        found, unchecked = SD.find_bounded(shape, record)
        record["suspects"] = found
        if unchecked:
            record["suspects_unchecked"] = unchecked
            record.setdefault("notes", []).append(SD.unchecked_words(unchecked))
    except Exception as exc:  # noqa: BLE001 - no suspects measured is no suspects
        logger.warning("fea driver: suspected defects not measured (%s)", type(exc).__name__)
        record.setdefault("suspects", [])


def check_staged_suspects(ws: Path, record: dict) -> dict:
    """measure_staged's suspected-defect checks, for a record measured with `suspects` off (its own step in the
    run): the staged solid read again, checked, and the whole record kept for the next measurement. A record that
    already has them is returned as it is."""
    if "suspects" in record:
        return record
    from meshpipeline.cad import fea_measure_cache as MC
    from meshpipeline.cad.scout import read_cad

    pending = _PENDING.pop(str(ws), None)
    try:
        _suspects_into(record, read_cad(staged_solid(ws) or ws / "geometry.step"))
        if pending is not None:
            key, healed = pending
            MC.save(key, {"record": record, "healed": healed})
    except Exception as exc:  # noqa: BLE001 - no suspects measured is no suspects
        logger.warning("fea driver: suspected defects not measured (%s)", type(exc).__name__)
        record.setdefault("suspects", [])
    return record


def staged_mm_per_unit(step: Path) -> float:
    """The staged solid's millimetres per unit as OpenCASCADE reads it - measure_staged's own reading (the two
    readers' boxes, the ratio snapped to a power of ten) - for the shell run (SHSTAGE-6)."""
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib

    from meshpipeline.cad.scout import read_cad

    _box, diag_m = _metre_box(step)
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(read_cad(step), b, False, False)
    x0, y0, z0, x1, y1, z1 = b.Get()
    diag_read = math.dist((x0, y0, z0), (x1, y1, z1))
    if diag_read <= 0 or diag_m <= 0:
        raise ValueError("the staged solid has no size")
    ratio = 1000.0 * diag_m / diag_read
    return 10.0 ** round(math.log10(ratio))


#: SHSTAGE-6: THE SHELL RUN's time limit, seconds (the extraction takes up to about ten minutes on the biggest
#: corpus parts, the shell mesh up to about nine) - and never more than half of what the attempt has left, so
#: the solid mesh beside it keeps its time. SHMESH-21e: its USUAL stop - a shell mesh priced longer moves it out
#: to that mesh's own limit, up to the cap (shell_run_limits)
SHELL_RUN_LIMIT_S = 2400
SHELL_GATE = "fea_shell"


def shell_run_limits(run) -> tuple[float, float]:
    """SHSTAGE-6 / SHMESH-21e: (the shell run's usual stop, its hard cap), seconds. The usual stop is
    SHELL_RUN_LIMIT_S, at most half of what the attempt has left (at least 120 s); the cap - how far a shell mesh
    priced longer (SHMESH-21e) may move it - is the machine's wall (ceiling_for), at most half of what the attempt
    has left: the solid mesh delivered when no shell is made keeps the other half. Never under the usual stop."""
    limit, cap = float(SHELL_RUN_LIMIT_S), ceiling_for(run)
    left = attempt_left_s(run)
    if left is not None:
        limit = max(120.0, min(limit, 0.5 * left))
        cap = min(cap, 0.5 * left)
    return limit, max(limit, cap)


def shell_env() -> dict[str, str]:
    """SHMESH-31g/21e: the environment a shell or surface run's own process gets - this process's, forwarded whole
    (shell_adapter.run_following adds that run's two stops). SHMESH-new2: with its hash order pinned
    (engines/determinism.PYTHON_HASH_SEED) while determinism is on - left to Python, each run's process walked its sets
    of names in another order, and the satellite look-alike's bottom plate came out 75% or 94% bricks run to run."""
    from meshpipeline.engines import determinism as D

    env = dict(os.environ)
    if D.MESH_DETERMINISTIC:
        env["PYTHONHASHSEED"] = str(D.PYTHON_HASH_SEED)
    return env


MIXED_GATE = "fea_mixed"


def tell_mesh_as(ws: Path, state, *, job_id: str) -> str:
    """A shell the user asked for that is meshed as a solid before any shell run (state fea_mesh_as_why: a triangle
    file, application/shell_check.confirmed_choice) is said where the run's result words go - the result's "From
    your notes" line and the mesh design's notes row (contracts/user_notes remarks) - and cited. "" when none."""
    why = str((state or {}).get("fea_mesh_as_why") or "").strip()
    if not why or mesh_as_of(state) != "solid":
        return ""
    from meshpipeline.contracts.user_notes import record_remark

    record_remark(ws, why, by=SHELL_GATE)
    _cite(job_id, [{"stage": SHELL_GATE, "decided": "meshed as a solid", "value": None, "rule": "SHSTAGE-5",
                    "inputs": {"asked": "shell"}, "words": why}])
    return why


def keep_spec(ws: Path, state) -> bool:
    """NOTE-spec1: the run's model spec (state model_spec) written into the workspace for the shell run and the deck
    writer; nothing when it says nothing. Never raises."""
    from meshpipeline.contracts import model_spec as SPEC
    spec = (state or {}).get("model_spec")
    try:
        if mesh_as_of(state) != "solid":
            # VER-any2: a body a change turned to hex or a shell keeps the size said, else the delivered mesh's
            from meshpipeline.application import change_spec as CS
            spec = CS.sized(ws, state, spec)
        kept = SPEC.write(ws, spec)
        told = solid_route_told(spec, mesh_as_of(state))
        if kept and told:
            from meshpipeline.contracts.user_notes import record_remark
            record_remark(ws, "From your model: " + " ".join(told), by="model_spec", whole=True)
        return kept
    except Exception as exc:  # noqa: BLE001 - the run as before, said in the log
        logger.warning("fea driver: the model spec was not kept in the workspace (%s)", type(exc).__name__)
        return False


def solid_route_told(spec, kind: str) -> list[str]:
    """NOTE-spec2: what a solid run cannot do of the user's model, said as the next best it does (the shell route says
    its own, engines/body_treatment): a body to leave out is meshed with the rest."""
    from meshpipeline.contracts import model_spec as SPEC
    if kind != "solid" or not spec:
        return []
    t = SPEC.treatments(spec)
    names = {k: str((v or {}).get("name") or k) for k, v in (spec.get("bodies") or {}).items()}
    out = []
    # (a hex asked goes to the model route, engines/model_route: mesh_as_of)
    gone = [names.get(k, k) for k, v in t.items() if v == "leave_out"]
    if gone:
        out.append(f"{', '.join(gone)} could not be left out of a solid mesh: {'it is' if len(gone) == 1 else 'they are'}"
                   " meshed with the rest.")
    return out


def spec_sizes(part_sizes: dict | None, state, *, one_part: bool = False) -> dict | None:
    """NOTE-spec1: the element sizes the model spec gives a body or a picked face, added to the parts reading as sized
    entries (a body by its id, a face as an area of its own) - the spec's own, so they stand before a size the notes'
    reading gave the same place (the panel is where the user saw and set them). None or the reading as it was when the
    spec sizes nothing."""
    from meshpipeline.contracts import model_spec as SPEC
    spec = (state or {}).get("model_spec")
    # NOTE-34: on one part, a body size read from words sent with a pick is the pick's, never the whole part's
    bodies, told = PS.spec_body_sizes(spec, (state or {}).get("user_notes") or [], one_part=one_part)
    faces = SPEC.face_sizes(spec)
    if not bodies and not faces:
        if told and isinstance(part_sizes, dict) and part_sizes.get("status") == "used":
            return {**part_sizes, "dropped": [*(part_sizes.get("dropped") or []), *told]}
        return part_sizes
    got = dict(part_sizes or {})
    if told:
        got["dropped"] = [*(got.get("dropped") or []), *told]
    entries = [{"parts": [pid], "ask": "size", "min_mm": float(v), "max_mm": float(v), "rest_parts": [],
                "quote": f"{float(v):g} mm (Your model)"} for pid, v in bodies.items()]
    features = dict(got.get("features") or {})
    held = {(str(f), float(e["min_mm"])) for e in got.get("entries") or [] for f in e.get("picked") or []
            if e.get("min_mm") is not None and e.get("min_mm") == e.get("max_mm")}
    for k, (fid, v) in enumerate(sorted(faces.items()), start=1):
        if (str(fid), float(v)) in held:
            continue                     # NOTE-31: sized by the pick's own entry (cad/part_words.with_picks)
        area = f"Spec_Face_{k}"
        features[area] = [fid]
        entries.append({"parts": [area], "ask": "size", "min_mm": float(v), "max_mm": float(v), "rest_parts": [],
                        "quote": f"{float(v):g} mm on {fid} (Your model)"})
    taken = {p for e in entries for p in e["parts"]}
    kept = [e for e in got.get("entries") or [] if not (set(e.get("parts") or []) & taken)]
    got.update(status="used", entries=[*entries, *kept], features=features)
    return got


def spec_faces_once(part_sizes: dict | None) -> dict | None:
    """NOTE-31: a picked face sized by the pick's own entry (cad/part_words.with_picks) is not sized a second time as
    the model spec's face at the same size - one ask, one entry, said once ("the 5 faces you picked", not that and
    "your part" five times). A spec face at another size, or one no pick holds, stays."""
    if not isinstance(part_sizes, dict):
        return part_sizes
    entries = list(part_sizes.get("entries") or [])
    held = {(str(f), float(e["min_mm"])) for e in entries for f in e.get("picked") or []
            if e.get("min_mm") is not None and e.get("min_mm") == e.get("max_mm")}
    if not held:
        return part_sizes
    features = dict(part_sizes.get("features") or {})
    kept = []
    for e in entries:
        parts = [str(p) for p in e.get("parts") or []]
        if (len(parts) == 1 and parts[0].startswith("Spec_Face_") and e.get("min_mm") is not None
                and e.get("min_mm") == e.get("max_mm")):
            faces = [str(f) for f in features.get(parts[0]) or []]
            if faces and all((f, float(e["min_mm"])) in held for f in faces):
                features.pop(parts[0], None)
                continue
        kept.append(e)
    if len(kept) == len(entries):
        return part_sizes
    return {**part_sizes, "entries": kept, "features": features}


def mesh_as_of(state) -> str:
    """SHSTAGE-5: "shell" when the user's words asked for a shell (settled at Proceed), "mixed" from a confirmation
    stored before shell + solid left the stage (MIXED-4), else "solid" (state fea_mesh_as)."""
    from meshpipeline.engines import model_route as MR
    if MR.wanted((state or {}).get("model_spec")) and not (state or {}).get(MR.TO_SOLID_KEY):
        # NOTE-spec4: a model with bolts, supports, loads or a hex body is built in the shell run's process
        # (engines/shell_run.run hands it to engines/model_route), whatever its bodies' treatments
        return "shell"
    got = str((state or {}).get("fea_mesh_as") or "").strip().lower()
    return got if got in ("shell", "mixed") else "solid"


async def read_requirements(ws: Path, state, *, job_id: str, run=None, publish=None,
                            told: tuple[str, ...] = (), say: bool = True) -> dict:
    """NOTE-7..9: THE MESH REQUIREMENTS IN THE USER'S NOTES (engines/mesh_requirements), read once per run and
    checked: sizes for the whole mesh, the element kind, quality limits. The reading is cited, told to the user
    before any mesh is made (one short line each, and what was not applied), and kept in the workspace for the
    shell and mixed runs (their own processes). With no words nothing is asked of the model, nothing is cited,
    said or written: the run is exactly the run it always was. `told`: the fields this run says itself, with their
    outcome (the element count the plan aims at, PLAN-fea-27), left out of the lines said here. `say` False: read and
    kept, said later (say_requirements). Returns the reading's section."""
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import meshing_standard as MS

    # STD-1..3: the notes merged with the team's meshing standard (settings < notes, field by field); with no
    # standard this is the notes' own reading, exactly as before
    read = await MS.decide(state or {}, route="fea", job_id=job_id, run=run, enabled=FA.FEA_AI, wait_s=ai_wait_s(run))
    sec = requirements_section(read, state)
    MR.write(ws, sec)
    # VER-mark18: the marks of this run's notes kept for the mesher (a mark asking better quality is worked there)
    try:
        from meshpipeline.engines import mark_rework as MRW
        MRW.write_asks(ws, (state or {}).get("user_notes") or [], None, sec.get("requirements"))
    except Exception:  # noqa: BLE001 - a mark not kept is answered as not done after the mesh, never the run's end
        logger.warning("the marks were not kept for the mesher", exc_info=True)
    if MR.strictness_unnamed(sec):
        # NOTE-14: a note on how strict the limits are that names none the user set: one fixed plain line on the
        # result, never a model's sentence (A6: "Treated the flexible note as guidance; all geometry remains present")
        from meshpipeline.contracts.user_notes import record_remark
        record_remark(ws, MR.NO_LIMIT_WORDS, by=MR.STRICTNESS_REMARK)
    for k, w in enumerate(MR.unsized_words((sec or {}).get("requirements") if (sec or {}).get("status") == "used"
                                           else None)):
        # VER-mark19: a mark whose own ask is no size kept every size - said, once per mark
        from meshpipeline.contracts.user_notes import record_remark
        record_remark(ws, w, by=f"{MR.MARK_UNSIZED}:{k}")
    if read.get("status") == "none" and read.get("standard_not_applied"):
        # STD-5: a saved standard written for other meshes (flow; shell on a solid run, solid on a shell run),
        # applied in nothing here: told, the run as with no standard
        MS.told_not_applied(ws, str(read["standard_not_applied"]))
        if say and publish is not None:
            from meshpipeline.contracts import narration as _N
            await _N.asay(publish, str(read["standard_not_applied"]), op_id="fea:notes:standard")
    if sec.get("status") == "none":
        return sec
    entries = ([*MR.decisions(read, stage="fea_ai"), *MS.decisions(read, stage="fea_ai")]
               if read.get("status") != "none" else [])
    _cite(job_id, [*entries, *MS.stage_decisions(sec, stage_name="fea_ai")])
    if say:
        await say_requirements(sec, publish, told=told)
    return sec


def plan_step_ai(state) -> str | None:
    """NOTE-26: the AI's answer made when the plan step costed the words as they stand (the reading the user saw,
    state part_matches, its `ai_args`); with nothing typed, the one the stage card's count was planned with
    (application/plan_cost.STAND_FILE, kept beside the stage's plans - state fea_plans_object - for the team standard
    this run carries), so the card's count is the run's; or None. Checked again on the run's part (fea_ai.decide)."""
    got = ((state or {}).get("part_matches") or {}).get("ai_args")
    if isinstance(got, str) and got.strip():
        return str(got)
    from meshpipeline.contracts.user_notes import own_notes
    plans = str((state or {}).get("fea_plans_object") or "")
    if own_notes((state or {}).get("user_notes") or []) or "/" not in plans:
        return None
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        from meshpipeline.engines import meshing_standard as MS
        from meshpipeline.engines.fea_plan_options import STAND_FILE
        kept = json.loads(get_object_store().get_bytes(object_key=plans.rsplit("/", 1)[0] + "/" + STAND_FILE))
        if not isinstance(kept, dict) or kept.get("standard") != MS.snapshot_key(MS.standard_of(state)):
            return None
        args = kept.get("ai_args")
        return str(args) if isinstance(args, str) and args.strip() else None
    except Exception:  # noqa: BLE001 - none kept: the run asks its AI step itself
        return None


def requirements_section(read: dict, state) -> dict:
    """The notes' reading merged with the team's standard (meshing_standard.decide) as the run applies it - the one
    copy, read by the run (read_requirements) and by the plan step's cost (application/plan_cost, NOTE-26)."""
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines import meshing_standard as MS
    from meshpipeline.engines import notes_acted as NA

    # STD-4: a shell's elements picked on the stage (Quads | Triangles) are the last word on that one field; no
    # pick (the control left where it started, or a solid run): the section as read, the same object
    sec = MS.stage(read, (state or {}).get(MS.STAGE_KEY)) if mesh_as_of(state) != "solid" else read
    # NOTE-15: what the notes say that the product acted on outside the reading (the engine they name, the kind of
    # mesh, the unit) is never told or counted as not applied
    sec = NA.apply(sec, MR.notes_text(state or {}), NA.facts_of(state))
    # VER-any4: an ask of a change the model spec carries out (hex, a shell, left out...) is told by its own line, never
    # also "not applied" by the notes' reader
    from meshpipeline.application import change_spec as CS
    sec = CS.absorb(sec, state)
    # NOTE-xx: the count the chat said is the one the result judges (and the one element_target plans with)
    sec = MR.with_typed_count(sec, state, cells=False) or sec
    # NOTE-new1: the kind of mesh built, so an ask it never takes is said "Not for this mesh", never as applied
    return {**sec, MR.HERE_KEY: mesh_as_of(state)} if sec.get("status") not in (None, "none") else sec


async def say_requirements(sec: dict, publish, *, told: tuple[str, ...] = ()) -> None:
    """NOTE-7..9: the reading's lines, said once before any mesh is made (read_requirements says them itself unless
    the run says them later, once it knows which fields it tells on its own)."""
    from meshpipeline.contracts import narration as _N
    from meshpipeline.engines import mesh_requirements as MR

    if sec.get("status") == "none":
        return
    for i, line in enumerate(MR.live_words(sec, told_elsewhere=told)):
        await _N.asay(publish, line, op_id=f"fea:notes:{i}", quoted=MR.live_quotes(line))


def tell_count(ws: Path, line: str) -> None:
    """PLAN-fea-27's count line kept for the result ("From your notes: you asked for about 800k elements; planned
    ..."): THE line on the user's count. The AI's own remark on the notes goes with it - it said the same count in its
    words (a real run, 16 Nov) - as the shell's asked-against-delivered line replaces it (SHMESH-26). No line: nothing
    changes."""
    from meshpipeline.contracts.user_notes import drop_remark, record_remark
    if not line:
        return
    drop_remark(ws, by="fea_ai")
    record_remark(ws, line, by="fea_target")


def staged_words(name: str | None, *, healed: bool) -> str:
    """PLAN-fea-15 in the user's words: a part healed before it was measured is said. The staged file's name is ours
    (geometry.brep), never the user's file: it stays the record's value, not a line on the page."""
    return "The part was healed before it was measured." if healed else ""


async def shell_pass(ws: Path, state, *, job_id: str, run=None, target: dict | None = None) -> dict | None:
    """SHSTAGE-6: when the user's words asked for a shell, the staged solid's shell mesh and its solver files
    (engines/shell_run, in a process of its own) - delivered as THE result by drive() (SHSTAGE-7, no solid beside
    it); a shell that cannot be made is said, and a solid mesh is delivered instead. None when Solid was settled.
    MIXED-5: when Auto settled Mixed, the same in engines/mixed_run (thin walls shell, thick regions solid, joined).
    `target`: the element count the user asked for (element_target) - the shell's sizes follow it as the solid's do
    (SHMESH-23)."""
    kind = mesh_as_of(state)
    if kind == "solid":
        return None
    # NOTE-36 / NOTE-40: each body's treatment recorded to be judged on the delivered mesh; the other promises
    # recorded "not checked on this route", never skipped
    from meshpipeline.engines import promises as PK
    PK.check_shell(ws, state, route=kind)
    import subprocess
    import sys

    from meshpipeline.engines import mixed_run, shell_run

    mod = mixed_run if kind == "mixed" else shell_run

    from meshpipeline.engines.gmsh import shell_adapter as sa

    step = staged_solid(ws)
    limit, cap = shell_run_limits(run)
    kept = await asyncio.to_thread(fetch_kept_shell, ws, state, step)
    if kind == "shell":
        # AILOOP-11: the job and its owner, for the AI fix loop's decision record (written only while it is on)
        from meshpipeline.engines import shell_ai_fix
        shell_ai_fix.hand_over(ws, job_id=job_id, owner=str((state or {}).get("user_id") or ""))
    try:
        argv = [sys.executable, "-m", mod.__name__, str(ws), str(step), "staged"]
        if kind == "shell" and target and int(target.get("elements") or 0) > 0:
            argv.append(json.dumps({k: target[k] for k in ("elements", "mode", "low", "high") if k in target}))
        # (SHMESH-31g: the shell mesh is told when this run is stopped, so it starts no pass that cannot finish;
        # SHMESH-21e: a shell mesh priced longer moves this run's stop out to its own limit, never past `cap`; made
        # on the mesh machine when one is bound, engines/shell_machine)
        proc, _allowed = await asyncio.to_thread(SMACH.run, argv, base_s=limit, cap_s=cap, folder=ws,
                                                 env=shell_env())
        rec = mod.read(ws)
        if not rec:
            rec = {"made": False, "why": f"the {kind} run stopped (exit {proc.returncode})"}
    except subprocess.TimeoutExpired as exc:
        rec = {"made": False, "why": sa.run_stopped_words(float(exc.timeout or limit), ws)}
    except Exception as exc:  # noqa: BLE001 - the solid mesh is still delivered
        rec = {"made": False, "why": f"it could not be started ({type(exc).__name__})"}
    await asyncio.to_thread(keep_shell, ws, kept)
    if not rec.get("words"):
        rec["words"] = mod.words(rec)
        (ws / mod.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    if rec.get("made") and PK.settle_shell(ws, (state or {}).get("model_spec"), rec):
        # NOTE-40: each part's treatment judged on the delivered mesh, among the run's requirement rows
        (ws / mod.RECORD).write_text(json.dumps(rec, indent=1, sort_keys=True, default=float))
    from meshpipeline.engines import model_route as _handed
    if not rec.get("made") and not rec.get(_handed.TO_SOLID_KEY):
        # a shell asked for that could not be made is said where the run's result words go, never only in the record
        # (NOTE-spec25: a hex model handed to the solid route is said once, as the result's first line -
        # engines/shell_run.asked_not_made - and by its own row of the asks)
        from meshpipeline.contracts.user_notes import record_remark

        record_remark(ws, rec["words"], by=SHELL_GATE)
    if kind == "mixed":
        c = rec.get("counts") or {}
        _cite(job_id, [{"stage": MIXED_GATE, "decided": "mixed mesh" if rec.get("made") else "no mixed mesh",
                        "value": (int(c.get("shell_elements") or 0) + int(c.get("solid_elements") or 0)) or None,
                        "rule": "MIXED-5",
                        "inputs": {k: rec.get(k) for k in ("thin_share", "too_thick", "regions", "seconds", "why")},
                        "words": rec["words"]}])
        return rec
    _cite(job_id, [{"stage": SHELL_GATE, "decided": "shell mesh" if rec.get("made") else "no shell mesh",
                    "value": rec.get("elements"), "rule": "SHSTAGE-6",
                    "inputs": {k: rec.get(k) for k in ("bodies", "open_edges", "solid_bodies", "walls_mm", "seconds",
                                                         "why", "target")},
                    "words": rec["words"]}])
    return rec


def _surface_again(shape, mm_per_unit: float, *, healed: bool):
    """The labelled surface measure_cad_surface measured `shape` on (healed first when it was), tessellated
    again; None when it cannot be (the solid is then measured as before)."""
    from meshpipeline.cad.fea_measure import _brep_surface

    try:
        if healed:
            from OCP.ShapeFix import ShapeFix_Shape

            fix = ShapeFix_Shape(shape)
            fix.Perform()
            shape = fix.Shape()
        return _brep_surface(shape, float(mm_per_unit))[0]
    except Exception as exc:  # noqa: BLE001 - measured as before
        logger.info("fea driver: the kept measurement's surface could not be made again (%s)", type(exc).__name__)
        return None


def _suspect_faces(record: dict) -> set[str]:
    return {str(f) for s in record.get("suspects") or [] for f in s.get("faces") or []}


def defect_at_failure(record: dict, passes: list[dict]) -> dict | None:
    """MESH-2: the failure is the CAD's when the faces the mesher failed on are the faces a check
    flagged (gmsh's own error names them, or the invalid elements lie on them); None otherwise."""
    flagged = _suspect_faces(record)
    if not flagged:
        return None
    import re

    hit = sorted({str(f) for p in passes for f in p.get("bad_faces") or []} & flagged,
                 key=lambda n: [int(x) if x.isdigit() else x for x in re.split(r"(\d+)", n)])
    if not hit:
        return None
    sus = [s for s in record.get("suspects") or [] if set(s.get("faces") or []) & set(hit)]
    if record.get("assembly_plan"):
        # AN ASSEMBLY: parts passing into each other are what the tie is for (PLAN-fea-17), never a CAD
        # repair. Only ONE PART that is itself broken - two measures agree, on that one solid - is the
        # CAD's (fc_glass_frames, 25 Oct: one pair of frame members passing into each other ended as a
        # stop after 4 fused passes and 170 min)
        sus = [s for s in sus if s.get("confirmed") and int(s.get("body") or 0) > 0]
        if not sus:
            return None
        hit = [f for f in hit if any(f in (s.get("faces") or []) for s in sus)]
    return {"faces": hit, "suspects": sus, "confirmed": any(s.get("confirmed") for s in sus)}


def crossing_located(record: dict, state: dict | None) -> dict | None:
    """LAD-fea-16: faces of the CAD already located as crossing each other, before meshing - the geometry
    check's self-overlap confirmed by its two independent measures (cad/suspect_defects), or the repair
    inspection's self-intersection (pipeline/repair_inspect, cad/repair). None when neither found one."""
    faces = sorted({str(f) for s in record.get("suspects") or []
                    if s.get("kind") == "self_overlap" and s.get("confirmed") for f in s.get("faces") or []})
    report = (((state or {}).get("repair_report") or {}).get("report") or {})
    crossing = sum(int(d.get("count") or 1) for d in report.get("defects") or []
                   if str(d.get("code")) == "self_intersection")
    if not faces and not crossing:
        return None
    return {"faces": faces, "repair_self_intersections": crossing,
            "by": " and ".join(w for w, on in (("the geometry check", bool(faces)),
                                              ("the repair inspection", bool(crossing))) if on)}


def crossing_words(found: dict, n: int) -> str:
    where = f" ({', '.join(found['faces'][:6])}{', ...' if len(found['faces']) > 6 else ''})" if found["faces"] else ""
    return (f"Pass {n}'s fill failed, and {found['by']} had already found faces of the CAD crossing each other{where}. "
            "Another gmsh algorithm cannot mend a crossing in the CAD, so the part goes straight to fTetWild, which "
            "meshes through it (LAD-fea-16, LAD-fea-9).")


def suspect_note(record: dict) -> str:
    """The note a delivered mesh carries when a check flagged a spot (MESH-1)."""
    from meshpipeline.cad import suspect_defects as SD
    sus = record.get("suspects") or []
    if not sus:
        return ""
    seen, said = set(), []
    for s in sus:
        key = (s.get("kind"), tuple(sorted(s.get("faces") or [])))
        if key not in seen:
            seen.add(key)
            said.append(SD.words(s))
    return (" ".join(said[:3]) + " The mesh was built and is valid; if your solver misbehaves there, check that "
            "spot in your CAD.")


def connection_of(state) -> str:
    """How an assembly's parts are joined, as the user answered on the stage (state fea_connection):
    bonded unless they said contact."""
    from meshpipeline.cad.fea_assembly import BONDED, CONTACT

    said = str((state or {}).get("fea_connection") or "").strip().lower()
    return CONTACT if said == CONTACT else BONDED


def gap_joins_of(state) -> bool:
    """PLAN-fea-18: whether parts across a small gap are joined (state fea_gap_joins), on unless the
    user switched it off on the stage."""
    said = (state or {}).get("fea_gap_joins")
    return True if said is None else bool(said)


def pairs_of(state) -> dict:
    """PLAN-fea-19/20: the user's choices for single pairs (state fea_pairs, by pair key), checked;
    empty when the stage set none - every pair then follows the rule."""
    from meshpipeline.cad import fea_pairs as FP

    return FP.clean_overrides((state or {}).get("fea_pairs") or {})


def kept_shell_prefix(state, step: Path) -> str:
    """SHELL CACHE: where this owner's extraction of this part is kept (cad/shell_cache remote_prefix: the folder of
    the part's faces, in millimetres - the stage's check keeps its own there too); "" without an owner or a cache."""
    from meshpipeline.cad import shell_cache as SC
    from meshpipeline.cad.scout import read_cad

    owner = str((state or {}).get("user_id") or "")
    if not owner or SC.cache_dir() is None:
        return ""
    return SC.remote_prefix(owner, SC.fingerprint(read_cad(Path(step)), staged_mm_per_unit(Path(step))))


def fetch_kept_shell(ws: Path, state, step: Path) -> str:
    """SHELL CACHE: the owner's kept extraction of this part (the stage's check's, or a run's before) copied into the
    run's folder (cad/shell_cache SEED_FOLDER), where the shell run - here or on the mesh machine - reuses it when its
    key is the run's own (the same faces, settings and code). Returns where it is kept ("" when nowhere); never
    raises."""
    from meshpipeline.cad import shell_cache as SC

    try:
        prefix = kept_shell_prefix(state, step)
        if prefix:
            from meshpipeline.contracts.object_storage import get_object_store

            SC.fetch_remote(get_object_store(), prefix, Path(ws) / SC.SEED_FOLDER)
        return prefix
    except Exception as exc:  # noqa: BLE001 - not looked for: the run extracts it itself, as before
        logger.info("shell: the kept extraction was not looked for (%s)", type(exc).__name__)
        return ""


def keep_shell(ws: Path, prefix: str) -> bool:
    """SHELL CACHE: the run's own extraction kept where fetch_kept_shell looks (cad/shell_cache keep_remote: only one
    finished, never decided by a clock, not a reuse). Never raises."""
    if not prefix:
        return False
    from meshpipeline.cad import shell_cache as SC
    from meshpipeline.engines import mixed_run, shell_run

    try:
        from meshpipeline.contracts.object_storage import get_object_store

        store = get_object_store()
    except Exception as exc:  # noqa: BLE001 - not kept: the next run extracts it again
        logger.info("shell: the extraction was not kept (%s)", type(exc).__name__)
        return False
    return any(SC.keep_remote(store, prefix, Path(ws) / folder) for folder in (shell_run.FOLDER, mixed_run.FOLDER))


def kept_plans(state) -> dict | None:
    """PLAN-fea-22: the plans the stage made for this part (engines/fea_plan_options.PLANS_FILE), read from where the
    check kept them (state fea_plans_object); None when there are none or they cannot be read."""
    key = str((state or {}).get("fea_plans_object") or "")
    if not key:
        return None
    import tempfile
    try:
        from meshpipeline.contracts.object_storage import get_object_store
        with tempfile.TemporaryDirectory(prefix="fea_plans_") as tmp:
            dest = Path(tmp) / "plans.json"
            get_object_store().download_file(object_key=key, destination=dest)
            got = json.loads(dest.read_text())
    except Exception:  # noqa: BLE001 - none kept is the run planning it itself
        return None
    return got if isinstance(got, dict) else None


async def _deliver_local(ws: Path, record: dict, done: Mapping, *, job_id: str, run, state=None):
    """VER-mark24: the run's mesh is the delivered one changed at the marks (engines/fea_local_rework wrote its files):
    said, the marks' rows and the change lines measured on those files (VER-mark21), delivered."""
    kept = bool(done.get("kept"))
    _cite(job_id, [{"stage": "fea_local", "decided": "kept as delivered" if kept else "changed at the marks",
                    "value": done.get("elements"), "rule": FLR.RULE_QUALITY if kept else FLR.RULE,
                    "inputs": {"marks": done.get("rows")},
                    "words": ("Nothing better could be made at the marks, so the delivered mesh was kept as it was."
                              if kept else
                              "The change was made at the marks only; every other element is the delivered mesh's.")}])
    (ws / "fea_passes.json").write_text(json.dumps({"passes": [], "delivered": "local", "local": done.get("rows")},
                                                   indent=1, default=float))
    built_remark(ws, record)
    # VER-any4: a change's words that could not be read into the model are said (none set anything here: VER-any3)
    from meshpipeline.application import change_spec as _CS
    _CS.tell(ws, state)
    # each changed mark's row from the tool's measurement on the files written, over the plan's row said before
    FLR.replace_rows(ws, done)
    # the rest is the delivered mesh, element for element: said so, with the count replaced, once
    try:
        plan = json.loads((ws / P.PLAN_FILE).read_text())
    except (OSError, ValueError):
        plan = {}
    FLR.say_local(ws, done, plan if isinstance(plan, dict) else {})
    TIMES.write(ws)
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=True, exhausted=False, failure_marker="")
    return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome


def carried_choices(ws: Path, state: Mapping | None, ai: dict, record: Mapping) -> dict:
    """AI-fea-10: on a change run (notes with `change_of`), the previous job's AI zone and feature choices kept over this
    run's answer (fea_ai.carried), read from its delivered plan (mark_measure.previous_plan); `ai` as it was on any
    other run or when the previous plan cannot be read. Never raises."""
    from meshpipeline.engines import mark_measure as MM
    job = MM.change_job_of(state)
    if not job:
        return ai
    try:
        prev = MM.previous_plan(ws, job)
        if not prev:
            logger.info("fea ai: the plan of %s (the mesh the change was asked on) was not read - this run's own "
                        "choices", job)
            return ai
        zone_ids = {str(z.get("id")) for z in P.zones(record) if z.get("id")}
        zone_ids |= {g for g in (FA.band_of(z) for z in P.zones(record) if z.get("id")) if g}   # AI-fea-11
        feats = {str(k) for k in (((prev.get("ai") or {}).get("decision") or {}).get("features") or {})}
        return FA.carried(ai, prev.get("ai"), zone_ids=zone_ids, feature_ids=feats)
    except Exception:  # noqa: BLE001 - nothing carried: this run's own choices
        logger.info("fea ai: the previous choices of %s were not carried", job, exc_info=True)
        return ai


def marked_notes(state: Mapping | None) -> bool:
    """Whether the run's notes carry a mark (a spot or a face marked on a delivered mesh, application/change_request)."""
    return any(isinstance(n, Mapping) and n.get("mark") for n in (state or {}).get("user_notes") or [])


def requirement_sizes(record: dict, asked: dict | None, part_sizes: dict | None,
                      diag_m: float, *, measure=None) -> tuple[dict, dict, dict | None]:
    """THE SIZES THE USER'S REQUIREMENTS SET, as the run applies them - the one copy, read by the run (drive) and by the
    plan step's cost (requirements_cost): the sizes part by part and area by area from the parts reading (AI-fea-9,
    PLAN-fea-29/32), a size for the WHOLE mesh on every part the user did not size (PLAN-fea-33), and a part or area
    asked "finer" or "coarser" with no number sized from the rules' own sizes (PLAN-fea-36). Returns (the sizes, the
    entries PLAN-fea-36 sized, each with what came of it - for the why record, fea_part_sizes.finer_outcomes and
    .settled - and the controls the notes set (NOTE-13) or None). Changes nothing it is given."""
    from meshpipeline.engines import mesh_requirements as MR

    asked = asked or {}
    sizes = PS.sizes_of(part_sizes)
    # PLAN-fea-36: a whole part asked "finer" or "coarser" with no number is sized once the plan's own sizes are known
    scaled = {k: v for k, v in sizes.items() if "scale" in v}
    sizes = {k: v for k, v in sizes.items() if "scale" not in v}
    if asked.get("status") == "used":
        # VER-mark20: a whole-mesh change steps every size; the reader's halving of the part alone, from the same
        # words, is dropped
        scaled = PS.without_whole_change(scaled, MR.requirements_of(asked))
    if asked.get("status") != "none":
        # PLAN-fea-33: a size the notes ask for the WHOLE mesh, held like the sizes per part (on every part the
        # user did not size themselves)
        from meshpipeline.engines import fea_requirements as FR
        sizes = FR.whole_sizes(sizes, MR.requirements_of(asked), FR.part_ids(P.zones(record)),
                               base_m=P.base_size(diag_m))
    controls = None
    if asked.get("status") == "used":
        from meshpipeline.engines import control_appliers as CA
        if CA.asked(MR.requirements_of(asked)):
            controls = MR.requirements_of(asked)
    if scaled:
        # VER-mark23: a change on a delivered mesh is sized from what that mesh measured there (`measure`: the run's)
        scaled = PS.with_measured(scaled, measure)
        scaled = PS.resolve_scales(scaled, P.zones(record), base_m=P.base_size(diag_m), whole=sizes)
        sizes = {**sizes, **{k: v for k, v in scaled.items() if not v.get("kept")}}
        # an area asked finer that keeps the rules' sizes (PLAN-fea-36) holds its zones against its part's size only
        # when that part has one (a size for the whole mesh, or its own): with none, the rules' sizes stand as they are
        sizes.update({k: v for k, v in scaled.items()
                      if v.get("kept") and PS.part_of_faces(v.get("faces") or []) in sizes})
    return sizes, scaled, controls


def requirement_inputs(record: dict, asked: dict | None, part_sizes: dict | None, surface, diag_m: float, *,
                       picks: bool = True, state: dict | None = None, ws: Path | None = None) -> dict:
    """WHAT THE PLANNER IS GIVEN FROM THE USER'S REQUIREMENTS - the one copy, used by the run (drive, before its first
    planning) and by the plan step's cost (fea_plan_options.requirements_plan, NOTE-26), so the count said in the
    chat and the count the run plans come from the same inputs: the parts reading with the faces picked on the model
    (NOTE-17, `picks`: not yet applied), the sizes (requirement_sizes), and what rides with the record into every plan
    - the controls the notes and the team's standard set (NOTE-13: a growth rate, elements through the walls) and the
    places asked finer that this rule sizes (PLAN-fea-36). Changes nothing it is given. Returns {"part_sizes",
    "sizes", "scaled", "controls", "finer", "record": the record the planner is given}."""
    from meshpipeline.engines import control_appliers as CA
    from meshpipeline.engines import mesh_requirements as MR

    # VER-mark19: a mark asking better shapes, layers or a look sizes nothing, whatever the parts reader made of its words
    part_sizes = PS.without_unsized_marks(part_sizes, (state or {}).get("user_notes") or [])
    # NOTE-31: words sent with faces picked never size a whole part, whatever the parts reader made of them
    part_sizes = PS.without_picked_words(part_sizes, (state or {}).get("user_notes") or [],
                                         MR.requirements_of(asked or {}))
    if picks:
        # VER-18: the run's state carries the marks of a second look; the plan step's cost has none
        from meshpipeline.engines.marked_spots import with_marks
        part_sizes = PS.with_picks(part_sizes, with_marks(MR.requirements_of(asked or {}), state), surface)
        part_sizes = spec_faces_once(part_sizes)
    measure = None
    if ws is not None:
        # VER-mark23: the run measures the delivered mesh a change was asked on; the plan step's cost does not (no ws)
        from meshpipeline.engines import mark_measure as MM

        def measure(job: str, faces: list[str], spot):
            return MM.size_at(MM.previous_mesh(Path(ws), job), faces, spot)
    sizes, scaled, controls = requirement_sizes(record, asked, part_sizes, diag_m, measure=measure)
    finer = PS.finer_outcomes(scaled)
    rec = dict(record)
    if controls is not None:
        rec[CA.RECORD_KEY] = controls
    if finer:
        rec[FA.SETTLED_KEY] = PS.settled(scaled)
    edges = edges_asked(part_sizes, surface)
    if edges:
        rec[P.EDGES_KEY] = edges
    return {"part_sizes": part_sizes, "sizes": sizes, "scaled": scaled, "controls": controls, "finer": finer,
            "record": rec, "edges": edges}


def edges_asked(part_sizes: Mapping | None, surface) -> dict | None:
    """NOTE-xx: "finer at the edges" as the planner takes it - {"pairs": the faces meeting at each sharp edge of the
    parts named, "scale", "quote", "edges": how many} - or None (no such ask, or no sharp edge)."""
    asks = PS.edge_asks(part_sizes)
    if not asks:
        return None
    a = asks[-1]                                    # the latest ask wins, as every ask of the notes
    parts = {str(p) for p in a["parts"]}
    names = [str(n) for n in getattr(surface, "names", None) or []]
    # (an assembly's faces are Part_k_Face_j: only the parts named; a single part's are all its own)
    mine = {n for n in names if n.rpartition("_Face_")[0] in parts} if any("_Face_" in n for n in names) else None
    pairs = P.sharp_edges(surface, mine)
    if not pairs:
        return None
    return {"pairs": pairs, "scale": float(a["scale"]), "quote": a["quote"], "edges": len(pairs)}


def size_choice(state, record: dict, surface, diag_m: float, *, levers, ceiling_s, ai, kept: dict | None,
                key: str, target: dict | None = None, sizes: dict | None = None,
                correction: float | None = None) -> tuple[dict, dict]:
    """PLAN-fea-22, SETTLED BEFORE THE RUN - IT NEVER WAITS (Areen, 28 Oct): the plan of the mesh the user picked on
    the stage; with nothing picked (the stage had not sized it yet, or no answer came), the RECOMMENDED one, decided
    here from the run's own plans by the stage's own rule (fea_plan_options.decide) and said. The stage's kept plans
    are reused when they were made for this staged solid and this code, and the AI changed nothing in them. Returns
    (the plan, the why record's entry)."""
    from meshpipeline.engines import fea_plan_options as PO

    pick = str((state or {}).get("fea_plan_choice") or "").strip().lower()
    if (target and not target.get("unread")) or sizes:
        # PLAN-fea-27/29: THE USER'S OWN COUNT OR SIZES SET THE MESH - the stage's two sizes were made without them,
        # so neither is offered or reused; a pick made on the stage is set aside, and said
        plan = choose_plan(record, surface, diag_m, levers=levers, ceiling_s=ceiling_s, ai=ai, target=target,
                           sizes=sizes, correction=correction)
        if pick not in (PO.FULL, PO.QUICKER):
            return plan, {}
        asked = "element sizes" if sizes else "element count"
        return plan, {"stage": "fea_plan", "decided": "size choice", "value": "yours", "rule": "PLAN-fea-22",
                      "inputs": {"picked": True, "set_aside": pick, "by": "sizes" if sizes else "count"},
                      "words": f"The {asked} you asked for sets the mesh, so the size picked on the stage is not used."}
    unchanged, applied = _ai_changes_nothing(record, ai, diag_m)
    # NOTE-13: the stage made its plans before the notes were written, so a control the notes set (elements through
    # the walls, a growth rate) is in neither - they are planned again here, where make_plan applies it (job
    # 5656805e reused the stage's plan and meshed 2 through the walls for "5 elements through the thickness")
    from meshpipeline.engines import control_appliers as CA
    reuse = kept if (unchanged and not levers and not CA.asked(record.get(CA.RECORD_KEY))) else None

    def plan_of(which: str, guard: bool = True) -> dict:
        got = PO.kept_plan(reuse, key, which)
        # RUN-18: the stage's full row is the full-accuracy mesh as it is (so it can be picked); unpicked, a kept plan
        # past the size built without asking is planned again under it
        if got is not None and (not guard or int((got.get("estimate") or {}).get("elements") or 0) <= ask_above()):
            if _used(ai) is not None:
                got = {**got, "ai": {**(ai or {}), "applied": applied}}      # said, though it changed no size
            return _restate(record, got)
        cap = PO.standard_elements() if which == PO.QUICKER else None
        return choose_plan(record, surface, diag_m, levers=levers, ceiling_s=ceiling_s, ai=ai, cap=cap, guard=guard)

    reused = bool(PO.kept_plan(reuse, key, PO.FULL) or PO.kept_plan(reuse, key, PO.QUICKER))
    if pick in (PO.FULL, PO.QUICKER):
        # RUN-18: the full-accuracy mesh PICKED on the stage, its size shown there, is the user's answer - not held
        plan = plan_of(pick, guard=pick != PO.FULL)
        words = ("You picked the quicker mesh: it is sized to the standard machine, the low-stress zones coarsened "
                 "first." if pick == PO.QUICKER else "You picked the full-accuracy mesh: every zone at its full-accuracy size.")
        entry = {"stage": "fea_plan", "decided": "size choice", "value": pick, "rule": "PLAN-fea-22",
                 "inputs": {"picked": True, "reused_stage_plan": reused}, "words": words}
        return plan, entry
    full = plan_of(PO.FULL)
    out, qplan = PO.decide(record, full, lambda: plan_of(PO.QUICKER))
    if not out["choice"]:
        return full, {}
    rec = out["recommended"]
    plan = qplan if (rec == PO.QUICKER and qplan is not None) else full
    words = (f"No size was picked before the run started, so the run took the recommended mesh, the "
             f"{'quicker' if rec == PO.QUICKER else 'full-accuracy'} one: {out['why']}")
    entry = {"stage": "fea_plan", "decided": "size choice", "value": rec, "rule": "PLAN-fea-22",
             "inputs": {"picked": False, "recommended": rec, "reused_stage_plan": reused,
                        "full_elements": out["full"]["elements"],
                        "quicker_elements": (out["quicker"] or {}).get("elements")},
             "words": words}
    return plan, entry


def _ai_changes_nothing(record: dict, ai: dict | None, diag_m: float) -> tuple[bool, list[dict]]:
    """Whether the AI's decision leaves the plan exactly as the rules make it (no zone size or reach changed, no
    budget, no micro detail kept) - the stage planned without it, so only then are its plans this run's. Returns
    (unchanged, the AI's rows as the rules applied them)."""
    used = _used(ai)
    if used is None:
        return True, []
    plain = P.zones(record)
    zl, applied = FA.apply_zones(plain, used, record, diag_m=diag_m)
    same = (element_target(None, ai) is None and not FA.refines(used)
            and [(z.get("id"), z.get("size_m"), z.get("reach_m")) for z in zl]
            == [(z.get("id"), z.get("size_m"), z.get("reach_m")) for z in plain])
    return same, applied


def plan_cap_of(state) -> int | None:
    """PLAN-fea-22: the element cap the user's size choice puts on the plan (state fea_plan_choice): the standard
    mesh job's when they picked the quicker mesh, else None - the full-rules mesh, on the machine it needs."""
    from meshpipeline.engines import fea_plan_options as PO
    said = str((state or {}).get("fea_plan_choice") or "").strip().lower()
    return PO.standard_elements() if said == PO.QUICKER else None


def prepare_assembly(ws: Path, record: dict, surface, *, connection: str, source_path: str = "",
                     gap_joins: bool = True, pairs: dict | None = None) -> dict:
    """PLAN-fea-17: an assembly's record for the plan, and its staged file for the mesher. Every
    face is renamed Part_k_Face_j (on the record and on the surface the size field reads), each part
    gets its own base size, and the parts are staged as the connection asks (cad/fea_assembly.stage).
    Returns the record (the same dict, renamed in place)."""
    import numpy as np

    from meshpipeline.cad import fea_assembly as A
    from meshpipeline.cad.scout import read_cad

    staged = staged_solid(ws) or ws / "geometry.step"
    shape = read_cad(staged)
    parts = A.solids(shape)
    names: list[str] = [""] * len(parts)
    notes: list[str] = []
    if source_path and Path(source_path).exists():
        try:
            names = A.match_body_names(A.read_body_names(source_path), parts)
        except Exception as exc:  # noqa: BLE001 - a courtesy: every part is still Part_k
            logger.info("fea driver: the CAD's part names were not read (%s)", exc)
    global_names = A.global_face_names(shape)
    renamed = A.rename_record(record, global_names)
    record.clear()
    record.update(renamed)
    if len(surface.names) == len(global_names):
        surface.names = list(global_names)
    sidecar = A.stage(shape, connection, ws, names=names, gap_joins=gap_joins, pairs=pairs)
    # each part's own size, read off the measured surface (millimetres): its faces' triangles
    bases = []
    for p in range(1, len(parts) + 1):
        faces = [n for n in record.get("faces") or {} if A.part_of_face(n) == p]
        labels = [k for k, n in enumerate(surface.names) if A.part_of_face(n) == p]
        tri = surface.tris[np.isin(surface.label, labels)] if labels else np.zeros((0, 3), dtype=np.int64)
        if not len(tri) or not faces:
            continue
        pts = surface.xyz[np.unique(tri)]
        diag = own_diag(pts)
        bases.append({"n": p, "id": A.part_id(p), "name": names[p - 1] if p - 1 < len(names) else "",
                      "diag_mm": round(diag, 6), "faces": sorted(faces, key=lambda f: int(f.rsplit("_", 1)[-1]))})
    record["part_bases"] = bases
    # MESH-8: the zero-thickness skins each part is meshed without (absent when there is none)
    skins = [sk for sk in sidecar.get("skins") or [] if sk.get("faces")]
    record["assembly_plan"] = {**({"skins": skins} if skins else {}), "staged": A.STAGED, "sidecar": A.SIDECAR, "connection": connection,
                               "mode": sidecar["mode"], "parts": sidecar["parts"], "pairs": len(sidecar["pairs"]),
                               "interfaces": len(sidecar["interfaces"]), "notes": notes + list(sidecar["notes"]),
                               # TIED FROM THE START: too many parts pass into each other to fuse (TIE_FIRST_PIECES)
                               "tie_first": sidecar.get("tie_first"),
                               # WHERE THE PARTS MEET, for the AI's joint suggestion (engines/fea_ai AI-fea-7)
                               "pair_list": [{"pair": i.get("id"), "kind": i.get("kind"), "parts": i.get("parts"),
                                              "area_mm2": i.get("area_mm2"), "at_mm": i.get("at_mm")}
                                             for i in sidecar["interfaces"]],
                               # PLAN-fea-19/20: every pair's type and every overlap's owner, with the reason
                               "joints": list(sidecar.get("joints") or []),
                               "joint_counts": dict(sidecar.get("joint_counts") or {})}
    if sidecar.get("joins"):
        # PLAN-fea-18: how the joints were found, the small-gap joints, and the faces no gap sizing
        # should read (the gap a joint joins, a skin of no thickness)
        record["assembly_plan"]["joins"] = sidecar["joins"]
    if sidecar.get("join"):
        # PLAN-fea-35: which parts were fused together, each fuse's limit and time, and what was tied instead
        record["assembly_plan"]["join"] = sidecar["join"]
    return record


def own_diag(pts) -> float:
    """PLAN-fea-17: a part's size as the diagonal of its OWN box (along its principal directions), so two copies of a
    part placed or turned differently get the same base size - the box along x, y and z made a blade turned 120
    degrees 5% smaller than its twin."""
    import numpy as np

    p = np.asarray(pts, dtype=float).reshape(-1, 3)
    if len(p) < 2:
        return 0.0
    q = p - p.mean(axis=0)
    axes = np.linalg.svd(q, full_matrices=False)[2]
    r = q @ axes.T
    return float(np.linalg.norm(r.max(axis=0) - r.min(axis=0)))


def join_decision(join: dict, asm: dict | None = None) -> dict:
    """PLAN-fea-35's why-record entry: the groups fused, each fuse's limit and time, and the pairs tied instead."""
    from meshpipeline.cad import assembly_join as AJ

    lost = [list(u) for u in join.get("unfused") or []]
    groups = join.get("groups") or []
    fused = sum(1 for g in groups if g.get("outcome") == AJ.FUSED)
    said = AJ.words(join)
    words = said[0] if said else (
        f"The parts were joined where they touch: {len(groups)} group(s) of touching parts, each fused on its own"
        f" ({fused} within its time limit), {join.get('parts', 0) - sum(len(g.get('parts') or []) for g in groups)}"
        " part(s) touching no other left as they are.")
    return {"stage": "fea_plan", "decided": "parts joined", "rule": AJ.RULE, "value": len(lost),
            "inputs": {"groups": groups, "pairs": join.get("pairs") or [], "regroups": join.get("regroups") or [],
                       "unfused": lost, "touch": join.get("touch") or {}, "limits": join.get("limits") or {},
                       "seconds": join.get("seconds"), "mode": (asm or {}).get("mode")},
            "words": words}


def skin_words(skins: list[dict]) -> list[str]:
    from meshpipeline.cad.fea_assembly import skin_notes
    return skin_notes(skins)


def open_pairs_decision(ws: Path) -> list[dict]:
    """PLAN-fea-21's why-record entry for the delivered mesh: how many bonded pairs meshed apart were
    checked and which are OPEN (no mesh node within the reach on a face) - [] for a single part or a
    mesh with no tied pair."""
    from meshpipeline.cad import fea_pairs as FP

    try:
        q = json.loads((ws / "quality.json").read_text())
    except (OSError, ValueError):
        return []
    asm = ((q.get("fea") or {}).get("assembly") or {}) if isinstance(q, dict) else {}
    checked = asm.get("bonded_check") or {}
    if not checked.get("checked") and not asm.get("open_bonded"):
        return []
    opened = [o for o in asm.get("open_bonded") or [] if isinstance(o, dict)]
    return [{"stage": "fea_check", "decided": "open bonded pairs", "value": len(opened), "rule": FP.OPEN_RULE,
             "inputs": {"checked": checked.get("checked"), "closed": checked.get("closed"),
                        "open": [o.get("pair") or o.get("name") for o in opened]},
             "words": ("; ".join(FP.open_words(o) for o in opened[:6]) if opened
                       else f"Every one of the {checked.get('checked')} tied bonded pair(s) has mesh nodes within its "
                            "reach on every face.")}]


def restage_tied(ws: Path, record: dict) -> dict:
    """PLAN-fea-17's way on for a bonded assembly no pass could mesh as one: the same parts staged
    apart and tied where they touch (cad/fea_assembly.stage, tie); the record's assembly says so."""
    from meshpipeline.cad import fea_assembly as A
    from meshpipeline.cad.scout import read_cad

    shape = read_cad(staged_solid(ws) or ws / "geometry.step")
    try:
        names = [str(p.get("name") or "") for p in json.loads((ws / A.SIDECAR).read_text()).get("parts") or []]
    except (OSError, ValueError):
        names = []
    try:
        before = json.loads((ws / A.SIDECAR).read_text())
    except (OSError, ValueError):
        before = {}
    sidecar = A.stage(shape, A.BONDED, ws, names=names, tie=True, gap_joins=before.get("gap_joins", True) is not False,
                      pairs=before.get("pair_choices") or None)
    plan = dict(record.get("assembly_plan") or {})
    plan.update(mode=sidecar["mode"], pairs=len(sidecar["pairs"]), notes=list(sidecar["notes"]),
                joints=list(sidecar.get("joints") or []), joint_counts=dict(sidecar.get("joint_counts") or {}))
    record["assembly_plan"] = plan
    return record


#: PLAN-fea-8: A COUNT THAT RAN OUT OF CUBES while still under the limit is counted again with four times the
#: cubes, up to this many; still short there, its floor under the limit is taken as fitting (engines/fea_plan.
#: finish: a plan short of its machine steps up when it runs, RUN-3). A plan that fits is never coarsened for a
#: count that merely stopped short (the corpus sweep of 27 Oct: 18 plans coarsened so; job
#: bf863215's 6.19M-element plan cut to 3.83M with its bolt fillets at 3 elements per quarter-turn, not 6).
MAX_CUBES_CEILING = 12_000_000


def walls_of(record: dict) -> dict[str, float]:
    """PLAN-fea-31: every face's measured wall in metres (the wall most of it agrees on, else its median)."""
    out: dict[str, float] = {}
    for name, row in (record.get("faces") or {}).items():
        row = row or {}
        t = row.get("thickness_wall_mm") or row.get("thickness_median_mm") or row.get("thickness_min_mm")
        if t is None:
            continue
        try:
            v = float(t)
        except (TypeError, ValueError):
            continue
        if math.isfinite(v) and v > 0:
            out[str(name)] = v * 1e-3
    return out


def shell_fallback_floor(ws: Path, record: dict) -> float | None:
    """fea_plan SHELL_FALLBACK_KEY: the shell route's floor (engines/shell_plan FLOOR_WALLS of the plates' wall), in
    metres, for the solid made when an asked-for shell was not: the thinnest shell wall the extraction read, else the
    thinnest wall a real share of the part's area has (FALLBACK_WALL_SHARE: slivers, tiny faces and small rounds are
    next to no area; a thin pocket floor is much of it - the median FACE's wall read 6.8 mm on milled 6 mm plates
    with 2 mm pocket floors, and set those floors aside); None when neither is known."""
    from meshpipeline.cad import midsurface as ms
    from meshpipeline.engines import shell_run
    from meshpipeline.engines.shell_plan import FLOOR_WALLS

    walls: list[float] = []
    try:
        shell = json.loads((ws / shell_run.FOLDER / ms.RECORD_FILE).read_text())
        walls = [float(p["thickness_mm"]) * 1e-3 for p in shell.get("pairs") or []
                 if p.get("shell") and float(p.get("thickness_mm") or 0.0) > 0]
    except (OSError, ValueError, TypeError, KeyError):
        walls = []
    if walls:
        return FLOOR_WALLS * min(walls)
    walls_m = walls_of(record)
    rows = record.get("faces") or {}
    weighted = sorted((t, float((rows.get(n) or {}).get("area_mm2") or 0.0)) for n, t in walls_m.items())
    total = sum(a for _t, a in weighted)
    if total <= 0:
        measured = sorted(walls_m.values())
        return FLOOR_WALLS * measured[len(measured) // 2] if measured else None
    seen = 0.0
    for t, a in weighted:
        seen += a
        if seen >= FALLBACK_WALL_SHARE * total:
            return FLOOR_WALLS * t
    return FLOOR_WALLS * weighted[-1][0]


#: the share of the measured area under the wall the solid fallback's floor is read from (shell_fallback_floor)
FALLBACK_WALL_SHARE = 0.1


def _histogram(surface, zone_list: list[dict], levers: list[dict], diag_m: float, *, limit: float | None = None,
               recount: bool = True, scale: float = 1.0, walls: dict[str, float] | None = None,
               base_m: float | None = None, fits_only: bool = False):
    """The zones' volume histogram (engines/fea_size_field). With `limit`, it is counted to 1.5 times it
    (never less than STOP_ELEMENTS), and a count that ran out of cubes under the limit is counted again
    with more (MAX_CUBES_CEILING). `scale`: PLAN-fea-27's factor on the base size. `fits_only` (TIME-12): the
    caller reads only whether the plan fits, so the count stops as soon as the zones alone pass LIMIT_AIM of
    the limit - past it the plan cannot fit (the estimate is never less than the zones' own count), and a plan
    that fits never reaches that stop, so its histogram is the same to the bit."""
    from meshpipeline.engines import fea_size_field as SF

    field = SF.SizeField(surface, zone_list, growth=L.growth(levers), scale_to_m=1e-3, walls=walls)
    coarsest = float(base_m) if base_m else P.base_size(diag_m, scale)
    stop = STOP_ELEMENTS if limit is None else max(STOP_ELEMENTS, 1.5 * float(limit))
    if fits_only and limit is not None:
        stop = P.LIMIT_AIM * float(limit)
    cubes = SF.MAX_CUBES
    while True:
        hist = field.histogram(coarsest=coarsest, per_h3=P.PER_H3, stop_elements=stop, max_cubes=cubes)
        if hist.complete or hist.stopped != "cubes" or limit is None or not recount or cubes >= MAX_CUBES_CEILING:
            return hist
        if P.elements(hist, coarsest, P.PER_H3) > P.LIMIT_AIM * float(limit):
            return hist                     # past the limit already: counting further changes nothing
        cubes = min(MAX_CUBES_CEILING, 4 * cubes)


def make_plan(record: dict, surface, diag_m: float, *, levers: list[dict] | None = None,
              limit: int = P.ELEMENT_LIMIT, zone_floor_m: float | None = None, hist=None,
              through: float | None = None, ai: dict | None = None,
              zone_floors: dict[str, float] | None = None, recount: bool = True,
              scale: float | None = None, beyond: float | None = None, sizes: dict | None = None,
              fits_only: bool = False, eased: float | None = None) -> dict:
    """The plan for this part, with the ladder's levers applied: the zones the rules ask for, the
    coarsest base the part allows, the estimate against `limit`. `zone_floor_m`: PLAN-fea-8's
    coarsening (the finest zones floored, never past their validity minimums); `hist`: the zones'
    histogram when the caller already has it; `ai`: the AI's checked decision (engines/fea_ai), made
    exact by the rules before any coarsening. `zone_floors`: PLAN-fea-8's coarsening kind by kind (zone
    kind -> floor), the low-stress zones first (COARSEN_ORDER). `scale`: PLAN-fea-27's one factor on
    every size (the base and every zone, the minimums re-applied) for the user's element count; beyond:
    PLAN-fea-30's factor past those minimums, as far as valid elements allow. sizes: PLAN-fea-29's sizes the
    user asked for, part by part (engines/fea_part_sizes.per_part), held before any count moves the rest.
    fits_only: the caller reads only whether it fits (TIME-12, _histogram): a plan that does not fit may stop
    counting early, and its estimate is then a floor."""
    levers = list(levers or [])
    zone_list, applied = FA.apply_zones(P.zones(record, tighten=L.tightened(levers)), _used(ai), record,
                                        diag_m=diag_m)
    fallback = record.get(P.SHELL_FALLBACK_KEY) or {}
    aside: list[dict] = []
    if fallback.get("floor_m"):
        # a shell asked for and not made: the solid is sized with the shell's own floor (SHELL_FALLBACK_KEY)
        zone_list, aside = P.fallback_floor(zone_list, float(fallback["floor_m"]))
    s, u = float(scale or 1.0), float(beyond or 1.0)
    # NOTE-13: THE CONTROLS the user's words set (contracts/mesh_controls), applied at this one seam by the
    # registry's appliers (the measurement record carries the set into every plan of the run)
    from meshpipeline.engines import control_appliers as CA
    growth = L.growth(levers)
    if sizes:
        zone_list = P.user_sized(zone_list, sizes)
    # AFTER the sizes: a count the notes ask (elements through the walls) is the more exact ask, and it wins over a
    # size range - the saved meshing standard's "shortest edge over 0.5 x the global size" held a 1 mm wall's
    # elements at 5 mm, so the 5 through it the notes asked became 0.2 (job 4b1ee697)
    knobs: dict = {"zones": zone_list, "growth": growth, "gentle": growth < P.GROWTH}
    # AI-fea-12: a count asked for one place that the AI set there (an edge band, a thin run) is not also set on
    # every wall
    controls = CA.apply("fea_solid", record.get(CA.RECORD_KEY), knobs,
                        placed=FA.placed_controls(applied, CA.asked(record.get(CA.RECORD_KEY))))
    zone_list, growth = knobs["zones"], float(knobs["growth"])
    # NOTE-xx: "finer at the edges" - a zone along every sharp edge, at the one step of the part's own size (the
    # user's base when their sizes set one); relative, so under a count it moves with the count
    edges = P.edge_zones(record.get(P.EDGES_KEY), P.user_base(sizes or {}) or P.base_size(diag_m), zone_list)
    if edges:
        zone_list = [*zone_list, *edges]
    if s != 1.0 or u != 1.0:
        zone_list = P.scaled(zone_list, s, u)
    if eased and eased != 1.0:
        zone_list = P.eased(zone_list, float(eased))
    base_m = P.base_size(diag_m, s, u)
    ub = P.user_base(sizes or {})
    if ub:
        base_m = ub if not record.get("part_bases") else max(base_m, ub)
    for kind, f in sorted((zone_floors or {}).items()):
        zone_list = P.floored(zone_list, float(f), through or P.KEEP_THROUGH, kinds=(kind,))
    if zone_floor_m:
        zone_list = P.floored(zone_list, float(zone_floor_m), through or P.KEEP_THROUGH)
    if sizes:
        # FEAREQ-new1: a longest edge typed is a hard cap - no size of the plan over what keeps every edge under it,
        # whatever the count or a coarsening asks
        from meshpipeline.engines import fea_requirements as FR
        zone_list, base_m = FR.capped(zone_list, base_m, FR.plan_cap_m(sizes))
    if hist is None:
        hist = _histogram(surface, zone_list, levers, diag_m, limit=limit, recount=recount, scale=s,
                          walls=walls_of(record), base_m=base_m, fits_only=fits_only)
    plan = P.finish(record, zone_list, hist, diag_m=diag_m, limit=limit, levers=levers, growth=growth,
                    scale=s, beyond=u, base_m=base_m)
    if controls:
        plan["controls"] = controls
    if fallback.get("floor_m"):
        said = P.fallback_words(aside, float(fallback["floor_m"]))
        plan[P.SHELL_FALLBACK_KEY] = {"floor_m": float(fallback["floor_m"]), "set_aside": len(aside),
                                      "why": str(fallback.get("why") or ""), "words": said}
        if said:
            plan["words"] = [said, *(plan.get("words") or [])]
    if eased and eased != 1.0:
        plan["eased"] = round(float(eased), 4)           # NOTE-xx: the user's no-number places, eased for the count
    if sizes:
        plan["user_sizes"] = {k: dict(v) for k, v in sorted(sizes.items())}
    if zone_floors:
        plan["zone_floors_m"] = {k: float(v) for k, v in sorted(zone_floors.items())}
    if zone_floor_m:
        plan["zone_floor_m"] = float(zone_floor_m)
    if zone_floor_m or zone_floors:
        plan["resolution_short"] = P.shortfalls(zone_list)
    plan["mesh"] = L.mesh_settings(levers)
    if record.get("skins"):
        plan["skins"] = list(record["skins"])           # MESH-8, a single part's (an assembly's ride in plan["assembly"])
    if ai:
        plan["ai"] = {**ai, "applied": applied}
        _with_ai(plan)
    # WHAT THE RESULT SCREEN SHOWS (engines/fea_results.py): every face, and every hot spot where it is
    plan["faces"] = [{"name": n, "kind": (r or {}).get("kind"), "area_mm2": (r or {}).get("area_mm2"),
                       "thickness_min_mm": (r or {}).get("thickness_min_mm")}
                      for n, r in sorted((record.get("faces") or {}).items(), key=lambda kv: P._face_order(kv[0]))]
    plan["hot_spots"] = [{k: h.get(k) for k in ("id", "type", "shape", "faces", "radius_mm", "angle_deg",
                                                "length_mm", "depth_mm", "local_thickness_mm", "capped")
                           if h.get(k) is not None}
                          | {"at_m": [round(float(c) * 1e-3, 9) for c in (h.get("at_mm") or [])]}
                          for h in record.get("hot_spots") or []]
    plan["measure"] = {"faces": len(record.get("faces") or {}), "counts": record.get("counts") or {},
                       "thinnest_wall_mm": (record.get("thickness") or {}).get("min_mm"),
                       "bodies": record.get("bodies"), "notes": list(record.get("notes") or [])}
    return plan


#: PLAN-fea-8's coarsening search: the zone floor doubles from the finest zone this many times at
#: most, then one step back where that still fits.
FLOOR_STEPS = 14
#: PLAN-fea-8: THE ORDER A PLAN OVER ITS LIMIT IS COARSENED IN, kind by kind - the low-stress bulk first,
#: the stress raisers last (27 Oct): rounds (sized for their shape only), capped sharp corners (their
#: stress never settles), walls and the parts' own sizes, then holes, fillets and notches.
COARSEN_ORDER: tuple[tuple[str, ...], ...] = (("round", "relief"), ("corner",), ("wall", "wall_spot", "taper", "part"),
                                              ("hole", "fillet", "notch", "junction", "section", "blend"))


def _group_floors(zone_list: list[dict], floors_done: dict[str, float], group) -> list[float]:
    """PLAN-fea-8's floors for `group`'s zones (the others as `floors_done` floors them): each twice the last, from
    the group's finest zone, while it still changes a zone's size - the last is the group at its validity minimums."""
    base = [dict(z) for z in zone_list]
    for kind, f in sorted(floors_done.items()):
        base = P.floored(base, f, kinds=(kind,))
    floor = min(float(z["size_m"]) for z in base if z["kind"] in group)
    floors: list[float] = []
    last: list[float] | None = None
    for _ in range(FLOOR_STEPS):
        floor *= 2.0
        got = [float(z["size_m"]) for z in P.floored(base, floor, kinds=group)]
        if got == last:
            break
        last = got
        floors.append(floor)
    return floors


def could_fit(record: dict, surface, diag_m: float, *, cap: int, levers: list[dict] | None = None,
              ai: dict | None = None, sizes: dict | None = None) -> bool:
    """PLAN-fea-22 / TIME-12: whether a plan under `cap` can fit at all - every kind coarsened to its validity
    minimums, the plan PLAN-fea-8's coarsening ends on when no kind fits (choose_plan), counted only as far as it
    takes to tell (fits_only). False: choose_plan under `cap` would end at the minimums, still over - the quicker
    mesh would not be offered, so it need not be planned. (Exact as far as a coarser floor never counts more
    elements than a finer one: the coarsening's own search reads the counts so too.)"""
    levers = list(levers or [])
    if FA.refines(_used(ai)):
        ai = FA.without_refines(ai or {})       # AI-fea-5, as choose_plan coarsens
    zone_list, _ = FA.apply_zones(P.zones(record, tighten=L.tightened(levers)), _used(ai), record, diag_m=diag_m)
    if sizes:
        zone_list = P.user_sized(zone_list, sizes)
    floors_done: dict[str, float] = {}
    for group in COARSEN_ORDER:
        if not any(z["kind"] in group for z in zone_list):
            continue
        floors = _group_floors(zone_list, floors_done, group)
        if floors:
            floors_done = {**floors_done, **dict.fromkeys(group, floors[-1])}
    plan = make_plan(record, surface, diag_m, levers=levers, limit=int(cap), ai=ai, sizes=sizes, recount=False,
                     zone_floors=floors_done or None, fits_only=True)
    return bool(plan["fits"])


def _coarsen_group(record: dict, surface, diag_m: float, *, levers: list[dict], limit: int, ai, group,
                   zone_list: list[dict], floors_done: dict[str, float], sizes: dict | None = None):
    """One step of PLAN-fea-8's coarsening: the first floor for `group`'s zones (the others as `floors_done`
    already floors them) under which the plan fits, found by halving the list of floors - each twice the
    last, from the group's finest zone, while it still changes a zone's size - then one step back where
    that still fits. Returns (the plan, the floors now in force, whether it fits), or None when no floor
    changes the group."""
    def floors_with(f: float) -> dict[str, float]:
        return {**floors_done, **dict.fromkeys(group, f)}

    floors = _group_floors(zone_list, floors_done, group)
    if not floors:
        return None
    tried: dict[int, dict] = {}

    def at(k: int) -> dict:
        if k not in tried:
            tried[k] = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes, recount=False,
                                 zone_floors=floors_with(floors[k]), fits_only=True)
        return tried[k]

    if not at(len(floors) - 1)["fits"]:
        # this kind at its validity minimums is not enough: kept there, and the next kind is coarsened
        return at(len(floors) - 1), floors_with(floors[-1]), False
    lo, hi = 0, len(floors) - 1                       # floors[hi] fits; find the first that does
    while lo < hi:
        mid = (lo + hi) // 2
        if at(mid)["fits"]:
            hi = mid
        else:
            lo = mid + 1
    best, f = at(hi), floors[hi]
    finer = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes, zone_floors=floors_with(0.75 * f),
                      recount=False, fits_only=True)
    if finer["fits"]:
        best, f = finer, 0.75 * f
    return best, floors_with(f), True


def complexity(record: dict) -> str:
    """The part's complexity class, for its fill rate (PLAN-fea-13): measured, never guessed - the
    CAD faces, the hot spots and the micro details. Complex geometry builds slower per element than
    simple geometry of the same element count (Areen, 21 Oct)."""
    faces = len(record.get("faces") or {})
    spots = len(record.get("hot_spots") or [])
    micro = len(record.get("micro") or [])
    if faces > COMPLEX_FACES or spots > COMPLEX_SPOTS or micro:
        return "complex"
    if faces <= SIMPLE_FACES and spots <= SIMPLE_SPOTS:
        return "simple"
    return "moderate"


def fill_rate(record: dict) -> tuple[float, str]:
    """(elements per second of one native pass at the slow end of the part's class, the class)."""
    cls = complexity(record)
    return FILL_RATES[cls], cls


def memory_elements(memory_gib: float | None = None) -> int:
    """PLAN-fea-16: the most elements the mesher's peak memory, with MEMORY_MARGIN to spare, fits in
    `memory_gib` - by the measured model peak = MEMORY_BASE_MB + BYTES_PER_ELEMENT x elements."""
    gib = MESH_JOB_MEMORY_GIB if memory_gib is None else float(memory_gib)
    room_mb = gib * 1024.0 / MEMORY_MARGIN - MEMORY_BASE_MB
    return max(0, int(room_mb * 1024.0 * 1024.0 / BYTES_PER_ELEMENT))


def _ceiling_gib() -> float:
    from meshpipeline.contracts import mesh_machine as MM
    return MM.ceiling_gib()


def element_limit(record: dict, ceiling_s: float | None = None) -> tuple[int, str]:
    """PLAN-fea-8's limit for this part, and why: what the LARGEST machine allowed holds (RUN-1, Areen
    24 Oct: a bigger machine replaces shrinking a mesh to fit - the plan is sized by the accuracy rules,
    and only a plan past the largest machine is coarsened, the last resort). NEVER LESS FOR TIME
    (PLAN-fea-13): `ceiling_s` is kept for the callers' signature and decides nothing."""
    from meshpipeline.contracts import mesh_machine as MM
    limit = memory_elements(MM.ceiling_gib())
    return limit, (f"what the largest machine allowed holds ({MM.CEILING.name}, {MM.CEILING.memory_gib:g} GiB; "
                   f"{BYTES_PER_ELEMENT:g} bytes an element, with {MEMORY_MARGIN:g} times to spare)")


#: WHAT THE MESH JOB WRITES BESIDE THE MESHER, per element: the solver files (about 1,600 bytes) and
#: their archive (about 700), measured on the lab VMs (adapters/mesh_execution/cloud_run_client's FEA
#: result sizes). Cloud Run keeps them in memory; a VM keeps them on disk.
WORKSPACE_BYTES_PER_ELEMENT = 2300.0


def memory_need(elements: float) -> tuple[float, float]:
    """(the mesher's peak in GiB, with MEMORY_MARGIN; the workspace's files in GiB) for a plan of
    `elements` (PLAN-fea-16's measured model)."""
    n = max(0.0, float(elements))
    process = MEMORY_MARGIN * (MEMORY_BASE_MB * 1024.0 * 1024.0 + BYTES_PER_ELEMENT * n) / 1024.0 ** 3
    return process, WORKSPACE_BYTES_PER_ELEMENT * n / 1024.0 ** 3


def limit_facts() -> dict:
    """PLAN-fea-16's numbers, for the why record."""
    return {"memory_gib": MESH_JOB_MEMORY_GIB, "bytes_per_element": BYTES_PER_ELEMENT,
            "base_mb": MEMORY_BASE_MB, "margin": MEMORY_MARGIN, "memory_elements": memory_elements(),
            "ceiling_elements": memory_elements(_ceiling_gib())}


def _used(ai: dict | None) -> dict | None:
    """The AI's decision when it is in use (engines/fea_ai: status "used"), else None."""
    return (ai or {}).get("decision") if (ai or {}).get("status") == "used" else None


def _with_ai(plan: dict) -> dict:
    """The AI's words and why-record entries after the rules' own (AI-fea-n)."""
    ai = plan.get("ai")
    if ai:
        plan["words"] = [*(plan.get("words") or []), *FA.words(ai, plan)]
        plan["decisions"] = [*(plan.get("decisions") or []), *FA.decisions(ai)]
    return plan


def settings_count(asked: dict | None) -> dict | None:
    """STD-1: the team's saved element count, the default count of every run - the merged set's count rows that came
    from the settings (a count in the run's notes takes them out, engines/meshing_standard.merge): {"elements",
    "mode": "about" | "at_most" | "at_least" | "range", "low"/"high", "source": "settings"}; None with none."""
    from meshpipeline.engines import mesh_requirements as MR
    req = MR.requirements_of(asked) or {}
    rows = [r for r in req.get("rows") or [] if str(r.get("field") or "").startswith("cells:")
            and r.get("from") == "settings"]
    if not rows:
        return None
    cells = req.get("cells") or {}
    got = {str(r["field"]).split(":", 1)[1]: int(cells.get(str(r["field"]).split(":", 1)[1]) or 0) for r in rows}
    got = {k: v for k, v in got.items() if v > 0}
    quote = str(rows[0].get("quote") or "")
    if got.get("target"):
        return {"elements": got["target"], "mode": "about", "quote": quote, "source": "settings"}
    if got.get("floor") and got.get("ceiling"):
        lo, hi = got["floor"], got["ceiling"]
        return {"elements": int(round((lo * hi) ** 0.5)), "mode": "range", "low": lo, "high": hi, "quote": quote,
                "source": "settings"}
    for what, mode in (("ceiling", "at_most"), ("floor", "at_least")):
        if got.get(what):
            return {"elements": got[what], "mode": mode, "quote": quote, "source": "settings"}
    return None


def typed_count(state: Mapping | None) -> dict | None:
    """NOTE-xx: the element count the user's own words state for the whole mesh, read in code (agents/intake/plan_talk
    .count_asks, the same reading the plan step's checklist row and reply carry): the newest of their notes that
    states one, as element_target's record ({"elements", "mode", "quote", "source": "notes"}); None with none."""
    from meshpipeline.agents.intake import plan_talk as PT
    from meshpipeline.contracts.user_notes import own_notes
    for n in reversed(own_notes((state or {}).get("user_notes") or [])):
        for c in PT.count_asks(str(n.get("text") or ""), n.get("counts_before") or ()):
            return {"elements": int(c["value"]), "mode": {"ceiling": "at_most", "floor": "at_least"}.get(
                str(c["what"]), "about"), "quote": str(n.get("text") or "")[:200], "source": "notes"}
    return None


def element_target(state: dict | None, ai: dict | None, asked: dict | None = None) -> dict | None:
    """AI-fea-4 / PLAN-fea-27: the element count the user named, as the AI read it from their words and the
    rules checked it (engines/fea_ai._target): {"elements", "mode", "low"/"high" for a range, "source": "ai"};
    None when it named none. The AI alone reads the notes (a saved decision answers for it when it is down,
    AI-fea-6). When the AI gave no answer and the user left notes, {"unread": True}: the plan is the rules'
    own and the words say a count in the notes was not applied this run. STD-1: with no count from the notes,
    the team's saved count (settings_count of the merged set `asked`) - the notes' count always wins."""
    typed = typed_count(state)
    if typed:
        # NOTE-xx: THE COUNT THE CHAT SAID IS THE COUNT THE RUN PLANS - read in code from the user's own words (NOTE-24,
        # the checklist's row and the reply's number); the AI's reading only where the code reads none ("half a
        # million" is read in code too; a range is the AI's). A typed count never waits on, or is lost to, a model
        return typed
    d = _used(ai)
    team = settings_count(asked)
    if d is None:
        if team:
            return team
        return {"unread": True} if (state or {}).get("user_notes") else None
    n = int(d.get("target_elements") or d.get("budget_elements") or 0)
    if not n:
        return team
    mode = str(d.get("target_mode") or "about")
    out: dict = {"elements": n, "mode": mode, "quote": "", "source": "ai"}
    if mode == "range":
        out.update(low=int(d["target_min"]), high=int(d["target_max"]))
    return out


#: PLAN-fea-27: a count that falls slower than s^-FLAT_SLOPE as the factor grows is held by the minimums
FLAT_SLOPE = 0.3


def _gap(n: float, t: float) -> float:
    """How far an estimate is from the count, as a log ratio (0 = on it)."""
    return abs(math.log(max(float(n), 1.0) / max(float(t), 1.0)))


def _solve(at, lo: float, hi: float, n_lo: float, n_hi: float, aim: float, hit, steps: int) -> list:
    """PLAN-fea-27/30's search on ONE factor x whose count falls as x grows, with f(lo) = n_lo over the aim and
    f(hi) = n_hi under it: the line through the bracket's ends (log count against log x), kept inside the bracket
    (its geometric middle when the line leaves it or is flat), until an estimate is a hit or the steps run out.
    Returns [(x, count, plan)] tried."""
    tried: list = []
    side = [0, 0]                   # how many steps in a row moved the low end, the high end
    for _ in range(steps):
        if hi / lo < 1.0 + 1e-3:
            break
        ln_lo, ln_hi = math.log(max(n_lo, 1.0)), math.log(max(n_hi, 1.0))
        slope = (ln_hi - ln_lo) / (math.log(hi) - math.log(lo))
        x = math.exp(math.log(lo) + (math.log(aim) - ln_lo) / slope) if slope < -1e-6 else math.sqrt(lo * hi)
        if not (lo * (1 + 1e-6) < x < hi * (1 - 1e-6)) or max(side) >= 2:
            # the line keeps landing on one side (a count far from straight in log-log): halve the bracket
            x = math.sqrt(lo * hi)
            side = [0, 0]
        plan = at(x)
        n = float(plan["estimate"]["elements"])
        tried.append((x, n, plan))
        if hit(n):
            break
        if n > aim:
            lo, n_lo = x, n
            side = [side[0] + 1, 0]
        else:
            hi, n_hi = x, n
            side = [0, side[1] + 1]
    return tried


def _full_scale(zone_list: list[dict]) -> float:
    """PLAN-fea-27: the factor past which no zone moves (each at its accuracy minimum) - the base reaches its
    fifth of the part at 2."""
    out = TARGET_FULL
    for z in zone_list:
        cap = P.scale_cap(z)
        if cap is not None and not z.get("user") and float(z["size_m"]) > 0:
            out = max(out, cap[0] / float(z["size_m"]))
    return min(out, 1.0 / P.SCALE_MIN) * (1.0 + 1e-6)


def beyond_full(zone_list: list[dict], base_m: float, diag_m: float) -> float:
    """PLAN-fea-30: the second factor past which nothing moves - every zone at its validity limit (a curve at 3 per
    quarter-turn, a part's own base at a third of the part) or, with no such limit (a wall), at a third of the whole
    part, and the base at a third of the part. The search runs all the way there: only validity stops a count."""
    top = float(diag_m) / P.VALID_DIVISIONS
    out = top / float(base_m) if base_m else 1.0
    for z in zone_list:
        if z.get("user") or float(z.get("size_m") or 0.0) <= 0.0:
            continue
        vc = P.valid_cap(z)
        out = max(out, min(vc[0] if vc else top, top) / float(z["size_m"]))
    return max(1.0, out) * (1.0 + 1e-6)


#: PLAN-fea-27: the base reaches PLAN-fea-28's fifth at twice its tenth
TARGET_FULL = P.MIN_DIVISIONS / P.TARGET_MIN_DIVISIONS


#: NOTE-xx: the most the places asked finer with no number are eased for a count (their one step is a half: at 1.9
#: times that they are still a little finer than the mesh beside them)
EASE_MAX = 1.9


def target_plan(record: dict, surface, diag_m: float, *, levers: list[dict], ai: dict | None, target: dict,
                limit: int, rules: dict, sizes: dict | None = None, correction: float | None = None) -> dict:
    """PLAN-fea-27/30: the plan sized to the user's element count. `rules` is the rules' own plan (its estimate
    N0). Over the count, in this order, each solved on the REAL estimate (the size field's histogram):
      1. ONE factor s on every size - the base (to a fifth of the part) and every zone - inside the accuracy
         minimums (2 through every wall, 4 per quarter-turn of every curve, the corner cap);
      2. still over: a second factor past those minimums, as far as valid elements allow (PLAN-fea-30: 3 per
         quarter-turn of every curve, 3 elements across every part) - the minimums crossed are named;
      3. still over at the validity limits: that plan, the lowest this part can go, and said so.
    Under the count, s < 1: finer, never past the largest machine (the count is aimed at LIMIT_AIM of `limit` at
    most). The count only ever moves the sizes the user did not set (PLAN-fea-29: their sizes per part come
    first). The factors are monotone in the count, so a smaller count never plans more. `correction`: built over
    planned on a pass already built of this count (PLAN-fea-31's re-aim) - the estimates are read times it. Returns
    the plan with its `target` record."""
    asked = int(target["elements"])
    mode = str(target.get("mode") or "about")
    # the most the largest machine holds, with the solve's own tolerance to spare (an estimate near it still fits)
    cap = int(P.LIMIT_AIM * float(limit) / (1.0 + P.TARGET_TOLERANCE))
    aim: float = min(asked, cap)
    if mode == "range":
        # A RANGE: aimed at its middle, and any estimate inside it is a hit (the solve stops there)
        low, high = int(target["low"]), int(target["high"])
        ok_lo, ok_hi = float(min(low, cap)), float(min(high, int(P.LIMIT_AIM * float(limit))))
        if ok_lo >= ok_hi:
            ok_lo, ok_hi = aim / (1.0 + P.TARGET_TOLERANCE), aim * (1.0 + P.TARGET_TOLERANCE)
    else:
        ok_lo, ok_hi = aim / (1.0 + P.TARGET_TOLERANCE), aim * (1.0 + P.TARGET_TOLERANCE)

    k = float(correction or 1.0)

    def hit(n: float) -> bool:
        return ok_lo <= n * k <= ok_hi

    def miss(n: float) -> float:
        """How far outside what counts as a hit (0 inside)."""
        return 0.0 if hit(n) else min(_gap(n * k, ok_lo), _gap(n * k, ok_hi))

    n0 = float(rules["estimate"]["elements"])
    rec = {"asked": asked, "mode": mode, "source": target.get("source"), "quote": target.get("quote") or "",
           "aim": aim, "machine": aim < asked or (mode == "range" and int(target["low"]) > cap),
           "rules_elements": int(n0), "rules_base_m": rules["base_size_m"],
           # (a place asked finer with no number moves with the count: only a size the user typed comes first)
           **({"sizes_first": True} if any(not P.relative(v) for v in (sizes or {}).values()) else {}),
           **({"from_settings": True} if any(v.get("whole") and v.get("from") == "settings"
                                              for v in (sizes or {}).values()) else {}),
           **({"correction": round(k, 4)} if k != 1.0 else {}),
           **{k: target[k] for k in ("low", "high") if target.get(k)}}
    if ((mode == "at_most" and n0 * k <= asked) or (mode == "at_least" and n0 * k >= asked)
            or (mode == "range" and int(target["low"]) <= n0 * k <= int(target["high"]) and rules["fits"])):
        rules["target"] = {**rec, "scale": 1.0, "kept_rules": True, "steps": 0}
        return rules

    def at(s: float, u: float = 1.0) -> dict:
        return make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, scale=s, beyond=u, sizes=sizes)

    tried: list[tuple[float, float, float, dict]] = [(1.0, 1.0, n0, rules)]       # (s, u, count, plan)
    lowest = False
    aim = aim / k                                   # the estimate that builds the count (PLAN-fea-31's re-aim)
    eased_ok = False
    if not hit(n0) and n0 > aim and any(z.get("relative") for z in rules.get("zones") or []):
        # NOTE-xx: 0. OVER THE COUNT ONLY BECAUSE OF THE PLACES ASKED FINER WITH NO NUMBER (the edges, an area): those
        # places give first, the automatic refinement and the base keep the sizes they have with nothing typed - a
        # typed ask never makes the part's own refinement coarser unless the count is under what that alone needs
        # (3 Dec: "fine around the edges, about 500k" on a part whose plan with nothing typed was about 213k took
        # every hot spot 17% coarser to pay for the edges)
        def at_eased(f: float) -> dict:
            return make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes, eased=f)

        p_e = at_eased(EASE_MAX)
        n_e = float(p_e["estimate"]["elements"])
        tried.append((1.0, 1.0, n_e, p_e))
        if hit(n_e) or n_e <= aim:
            eased_ok = True
            if not hit(n_e):
                tried += [(1.0, 1.0, n, p) for _x, n, p in _solve(at_eased, 1.0, EASE_MAX, n0, n_e, aim, hit,
                                                                   P.TARGET_STEPS)]
    if eased_ok:
        pass
    elif not hit(n0) and n0 < aim:
        # FINER: s under 1, down to SCALE_MIN
        p_min = at(P.SCALE_MIN)
        n_min = float(p_min["estimate"]["elements"])
        tried.append((P.SCALE_MIN, 1.0, n_min, p_min))
        if n_min > aim and not hit(n_min):
            tried += [(x, 1.0, n, p) for x, n, p in _solve(at, P.SCALE_MIN, 1.0, n_min, n0, aim, hit, P.TARGET_STEPS)]
    elif not hit(n0):
        # 1. COARSER INSIDE THE ACCURACY MINIMUMS
        zs = FA.apply_zones(P.zones(record, tighten=L.tightened(levers)), _used(ai), record, diag_m=diag_m)[0]
        if sizes:
            zs = P.user_sized(zs, sizes)
        s_full = _full_scale(zs)
        p_a = at(s_full)
        n_a = float(p_a["estimate"]["elements"])
        tried.append((s_full, 1.0, n_a, p_a))
        if not hit(n_a) and n_a < aim:
            tried += [(x, 1.0, n, p) for x, n, p in _solve(at, 1.0, s_full, n0, n_a, aim, hit, P.TARGET_STEPS)]
        elif not hit(n_a):
            # 2. PAST THE ACCURACY MINIMUMS, to the validity limits
            base_a = P.base_size(diag_m, s_full)
            u_full = beyond_full(p_a.get("zones") or [], base_a, diag_m)
            if u_full > 1.0 + 1e-3:
                p_b = at(s_full, u_full)
                n_b = float(p_b["estimate"]["elements"])
                tried.append((s_full, u_full, n_b, p_b))
                if not hit(n_b) and n_b < aim:
                    tried += [(s_full, x, n, p) for x, n, p in _solve(lambda u: at(s_full, u), 1.0, u_full, n_a, n_b,
                                                                      aim, hit, P.TARGET_STEPS)]
                elif not hit(n_b):
                    lowest = True              # 3. even at the validity limits: the lowest this part can go
            else:
                lowest = True
    fitting = [x for x in tried if x[3]["fits"]] or tried
    if lowest:
        s, u, n, best = max(fitting, key=lambda x: (x[1], x[0]))
    else:
        s, u, n, best = min(fitting, key=lambda x: (miss(x[2]), _gap(x[2], aim), x[0], x[1]))
    rec["aim"] = int(round(aim * k))
    zs = best.get("zones") or []
    best["target"] = {**rec, "scale": round(float(s), 4), "beyond": round(float(u), 4), "steps": len(tried) - 1,
                      "hit": hit(n), "lowest": bool(lowest and not hit(n)),
                      "held_by_minimums": False,
                      **({"eased": best["eased"]} if best.get("eased") else {}),
                      "crossed": sorted({str(z["crossed"]) for z in zs if z.get("crossed") and not z.get("user")}),
                      "base_capped": bool(s > 1.0 and u <= 1.0 and P.base_size(diag_m, s) < P.base_size(diag_m) * s * (1 - 1e-9)),
                      "tried": [[round(x[0], 4), round(x[1], 4), int(x[2])] for x in tried]}
    return best


def choose_plan(record: dict, surface, diag_m: float, *, levers: list[dict] | None = None,
                ceiling_s: float | None = None, ai: dict | None = None, target: dict | None = None,
                sizes: dict | None = None, correction: float | None = None, cap: int | None = None,
                guard: bool = True) -> dict:
    """_choose_plan, its passes sharing the counting processes and the surface distances (TIME-12)."""
    from meshpipeline.engines import fea_size_field as SF

    with SF.sizing():
        return _choose_plan(record, surface, diag_m, levers=levers, ceiling_s=ceiling_s, ai=ai, target=target,
                            sizes=sizes, correction=correction, cap=cap, guard=guard)


#: RUN-18 FOR FEA (Areen, 30 Nov: "the part decides, build up to 20 M without asking, ask first above"): the gate a
#: plan's pre-flight stop is said under when even the coarsest valid plan needs more than that
ASK_GATE = "fea_plan"


def ask_above() -> int:
    """RUN-18: the elements an FEA mesh is built to with no question (settings/policy.CELL_BUILD_WITHOUT_ASKING, the
    one number every route shares)."""
    from meshpipeline.engines.cell_need import build_without_asking
    return int(build_without_asking())


def _millions(n: float) -> str:
    m = float(n) / 1e6
    return f"{m:.0f} million" if m >= 10 else f"{m:.1f} million"


def held_words(needed: int, built: int, limit: int) -> str:
    """RUN-18's line for a plan held under the size built without asking: what the full mesh needs, what is built, the
    way to go finer."""
    return (f"The full-accuracy mesh needs about {_millions(needed)} elements, more than the {_millions(limit)} built "
            f"without asking, so this mesh is about {_millions(built)}. To build the full one, type an element count "
            "or pick the full-accuracy mesh.")


def ask_words(needed: int, limit: int) -> str:
    """RUN-18's question when even the coarsest valid plan is past the size built without asking: nothing is meshed."""
    return (f"This part needs about {_millions(needed)} elements even at the coarsest sizes that keep every element "
            f"valid. That is more than the {_millions(limit)} built without asking, so nothing was meshed. To go "
            "ahead, type an element count, or a coarser element size for the whole part.")


def _choose_plan(record: dict, surface, diag_m: float, *, levers: list[dict] | None = None,
                 ceiling_s: float | None = None, ai: dict | None = None, target: dict | None = None,
                 sizes: dict | None = None, correction: float | None = None, cap: int | None = None,
                 guard: bool = True) -> dict:
    """PLAN-fea-8, NEVER A STOP BEFORE MESHING (Areen, 21 Oct): the rules' own plan when it fits under
    the limit; else the finest zones coarsened until it fits, never past what keeps elements valid,
    what that leaves short named (resolution_short); else - every zone at its validity minimum and
    still over - meshed so anyway. The returned plan always meshes.
    `target`: the element count the user named (element_target): PLAN-fea-27 scales the whole plan to it,
    both ways, inside the minimums and the largest machine; only a scaled plan that still does not fit the
    machine goes on to PLAN-fea-8's coarsening, as any plan over its limit does.
    `guard` (RUN-18): with no count or sizes typed and no cap, the plan is held to ask_above() - the next-best plan
    under it by the same coarsening, said (`held`); when even every zone at its validity minimum is past it, the plan
    carries `ask` and the run asks instead of meshing. Off only for the full-accuracy mesh the user picked (and the
    stage's own full row, which shows that mesh's size so it can be picked)."""
    levers = list(levers or [])
    limit, why = element_limit(record, ceiling_s)
    if cap is not None and int(cap) < limit:
        # PLAN-fea-22: THE QUICKER MESH THE USER PICKED - sized to the standard mesh job, the low-stress zones
        # coarsened first (COARSEN_ORDER)
        limit, why = int(cap), (f"the quicker mesh you picked: what the standard machine holds "
                                f"({MESH_JOB_MEMORY_GIB:g} GiB)")
    held = 0
    user_led = bool(target and not target.get("unread")) or bool(sizes)
    if guard and cap is None and not user_led and ask_above() < limit:
        # RUN-18: THE PART DECIDES UP TO THE SIZE BUILT WITHOUT ASKING - past it, the next-best plan under it (the
        # low-stress zones coarsened first, COARSEN_ORDER), said; a count or sizes the user typed win over it
        held = ask_above()
        limit, why = held, f"the {_millions(held)} elements built without asking"
    set_aside: list[str] = []
    if target and not target.get("unread"):
        # NOTE-xx: a whole part asked finer or coarser with no number is the count's to size - the count says how fine
        # the whole part is ("make it fine, about 300k" is one ask): its band would hold every zone and the count
        # could move none of them (3 Dec: 500k asked, about 30k planned)
        kept_sizes, set_aside = P.relative_whole(sizes)
        sizes = kept_sizes or None
    plan = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes)
    missed: dict | None = None
    # AI-fea-4: the AI gave no answer and the user left notes - a count in them is not applied, and said
    unread = bool(target and target.get("unread"))
    if unread:
        target = None
    if target:
        scaled_plan = target_plan(record, surface, diag_m, levers=levers, ai=ai, target=target, limit=limit,
                                  rules=plan, sizes=sizes, correction=correction)
        if set_aside:
            scaled_plan["target"]["count_sets_how_fine"] = set_aside
        if scaled_plan["fits"]:
            scaled_plan["limit"].update(why=why, memory=limit_facts())
            return _restate(record, scaled_plan)
        missed = {k: v for k, v in scaled_plan["target"].items() if k != "tried"}
        plan = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes)
    if not plan["fits"] and FA.refines(_used(ai)):
        # AI-fea-5: THE AI'S REFINEMENTS NEVER COST THE RULES' OWN ZONES. Over the limit, they are
        # left out first (its other choices stand) - the limit's coarsening is only ever for what
        # the rules themselves need (lab, 24 Oct: three parts the rules meshed whole came back with
        # walls short of 2 elements because a refinement had pushed the plan over the limit)
        ai = FA.without_refines(ai or {})
        plan = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes)
    zone_list, _ = FA.apply_zones(P.zones(record, tighten=L.tightened(levers)), _used(ai), record, diag_m=diag_m)
    if sizes:
        zone_list = P.user_sized(zone_list, sizes)
    plan["limit"].update(why=why, memory=limit_facts())
    if missed:
        plan["target_missed"] = missed
    if unread:
        plan["target_unread"] = True
    if plan["fits"]:
        return _restate(record, plan)
    needed = int(plan["estimate"]["elements"])
    said = f"about {needed:,} elements" if plan.get("histogram_complete", True) else f"more than {needed:,} elements"
    # PLAN-fea-8, THE LOW-STRESS BULK FIRST (27 Oct): the zones are coarsened kind by kind in COARSEN_ORDER -
    # rounds kept only for their shape, then the capped corners (whose stress never settles), then the walls
    # and the parts' own sizes - and each kind only as far as it must; the stress raisers (fillets, holes,
    # notches) only when everything before them is at its validity minimum and the plan is still over
    floors_done: dict[str, float] = {}
    best = plan
    fitted = False
    kept: list[str] = []
    for n_group, group in enumerate(COARSEN_ORDER):
        sel = [z for z in zone_list if z["kind"] in group]
        if not sel:
            continue
        found = _coarsen_group(record, surface, diag_m, levers=levers, limit=limit, ai=ai, group=group,
                               zone_list=zone_list, floors_done=floors_done, sizes=sizes)
        if found is None:
            continue
        best, floors_done, fitted = found
        if fitted:
            kept = sorted({k for g in COARSEN_ORDER[n_group + 1:] for k in g
                           if any(z["kind"] == k for z in zone_list)})
            # GIVE BACK: the kinds coarsened to their minimums before this one fitted are refined again as
            # far as the plan still fits, the latest first (the stress raisers' floor, once found, stands)
            for back in reversed(COARSEN_ORDER[:n_group]):
                if not any(k in floors_done for k in back):
                    continue
                others = {k: v for k, v in floors_done.items() if k not in back}
                whole = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes, zone_floors=others,
                                  recount=False, fits_only=True)
                if whole["fits"]:
                    best, floors_done = whole, others          # this kind needs no coarsening at all
                    continue
                again = _coarsen_group(record, surface, diag_m, levers=levers, limit=limit, ai=ai, group=back,
                                       zone_list=zone_list, floors_done=others, sizes=sizes)
                if again is not None and again[2]:
                    best, floors_done = again[0], again[1]
            break
    at_minimums = not fitted and not best["fits"]
    if at_minimums:
        # EVEN AT THEIR VALIDITY MINIMUMS the zones need more than the limit: meshed so anyway - the
        # least resolution that keeps every element valid - and said
        best["fits"] = True
    floor = max(floors_done.values()) if floors_done else 0.0
    if floors_done and not best.get("histogram_complete", True):
        # THE CHOSEN PLAN, COUNTED IN FULL ONCE (the search compared the candidates on the plain count)
        fits = best["fits"]
        best = make_plan(record, surface, diag_m, levers=levers, limit=limit, ai=ai, sizes=sizes, zone_floors=floors_done)
        best["fits"] = best["fits"] or fits or at_minimums
    best["limit"].update(why=why, memory=limit_facts())
    best["coarsened"] = {"needed": needed, "needed_words": said, "zone_floor_m": floor, "at_minimums": at_minimums,
                         # what was coarsened, kind by kind, and what kept the sizes its rules ask for
                         "floors_m": {k: float(v) for k, v in sorted(floors_done.items())}, "kept": kept,
                         # PLAN-fea-16: even the least valid mesh may not fit in the job's memory - meshed anyway
                         # past even the largest machine allowed: meshed anyway, said (RUN-2)
                         "over_memory": bool(at_minimums and int(best["estimate"]["elements"])
                                             > memory_elements(_ceiling_gib()))}
    if missed:
        best["target_missed"] = missed
    if unread:
        best["target_unread"] = True
    if held:
        built = int(best["estimate"]["elements"])
        best["held"] = {"rule": "RUN-18", "limit": held, "needed": needed, "elements": built,
                        "words": held_words(needed, built, held)}
        if at_minimums:
            # EVEN THE COARSEST VALID PLAN IS PAST IT: never a silent huge run - the run asks (drive)
            best["ask"] = {"rule": "RUN-18", "limit": held, "elements": built, "words": ask_words(built, held)}
    return _restate(record, best)


#: PLAN-fea-31: a built count further than this share from the "about" count asked is re-aimed once - inside the
#: band it is judged by (mesh_requirements.COUNT_BAND, NOTE-new6), so a pass near the band's edge gets a second go;
#: "at most" / "at least" are re-aimed whenever they are missed at all
REAIM_SHARE = 0.10
#: PLAN-fea-31: the share of the measured built-over-planned (in log) the rebuild corrects by
REAIM_DAMP = 0.6


def closer_of_reaimed(passes: list[dict], asked) -> None:
    """PLAN-fea-31: after a re-aim, of the valid passes the one whose built count is closer to what was asked is
    delivered (the other is marked `off_count`, which LAD-fea-5 ranks after) - a re-aim never delivers a worse miss."""
    if not asked or not any(f.get("off_count") for f in passes):
        return
    valid = [f for f in passes if f.get("valid") and f.get("cells")]
    if len(valid) < 2:
        return
    best = min(valid, key=lambda f: _gap(float(f["cells"]), float(asked)))
    for f in valid:
        f["off_count"] = f is not best


def reaim_factor(plan: dict, facts: dict) -> float | None:
    """PLAN-fea-31: built over planned when a VALID pass of a plan sized to the user's count built a count off what
    they asked by more than REAIM_SHARE and another plan can move it (not the lowest valid plan, not the most the
    machine holds, not the rules' own plan kept); else None."""
    t = plan.get("target") or {}
    cells, est = int(facts.get("cells") or 0), int((plan.get("estimate") or {}).get("elements") or 0)
    if not t or not facts.get("valid") or not cells or not est or t.get("kept_rules") or t.get("lowest"):
        return None
    asked = float(t["asked"])
    mode = t.get("mode")
    if mode == "range":
        off = not (float(t["low"]) <= cells <= float(t["high"]))
    elif mode == "at_most":
        off = cells > asked          # NOTE-new6: a cap is met only at or under it
    elif mode == "at_least":
        off = cells < asked
    else:
        off = abs(cells / asked - 1.0) > REAIM_SHARE
    if not off or (t.get("machine") and cells < asked):
        return None
    # 0.6 OF THE MEASURED RATIO (in log): built over planned moves with the plan itself (a coarser plan reads a little
    # differently), and the full ratio overshot as often as it landed (corpus sweep, 6 Nov: -16% then +17%)
    return (cells / est) ** REAIM_DAMP


def _places(state, plan: Mapping) -> list[dict]:
    """NOTE-30: the places the notes ask finer by their shape, against this plan's zones ([] with none)."""
    from meshpipeline.engines import fea_place_words as FW
    from meshpipeline.engines import mesh_requirements as MR
    try:
        return FW.placed(MR.notes_text(state or {}), plan.get("zones"))
    except Exception:  # noqa: BLE001 - a line of words never stops a run
        logger.debug("fea driver: places in the notes not read", exc_info=True)
        return []


def _requirements_of(plan: dict) -> dict | None:
    """The notes' requirement set the plan carries (NOTE-7), or None."""
    from meshpipeline.engines import mesh_requirements as MR
    return MR.requirements_of(plan.get("requirements"))


def _restate(record: dict, plan: dict) -> dict:
    """The plan's words and decisions again, now that it says what was coarsened."""
    if plan.get("requirements"):
        # FEAW-new1: linear elements typed or saved - the solid is built of 4-node tetrahedra (every pass restates)
        from meshpipeline.engines import mesh_requirements as MR
        plan = P.with_order(plan, MR.requirements_of(plan["requirements"]))
    plan["words"] = P.words(record, plan)
    note = suspect_note(record)
    if note:
        # MESH-1: the spot a check flagged, said beside the mesh (meshed anyway)
        plan["words"] = [*plan["words"], note]
    plan["decisions"] = P.decisions(record, plan)
    plan = _with_ai(plan)
    # NOTE-30: the places the notes asked finer by their shape - found (and the size held there) or said not found
    from meshpipeline.engines import fea_place_words as FW
    plan["words"] = [*plan["words"], *FW.words(plan.get("places"))]
    # AI-fea-9: how the sizes in the notes were tied to the parts, and what was not applied
    plan["words"] = [*plan["words"], *PS.told(plan.get("part_sizes"), _requirements_of(plan))]
    if plan.get("requirements"):
        # NOTE-7, 8: what was read from the notes for the whole mesh, and what was not applied
        from meshpipeline.engines import mesh_requirements as MR
        plan["words"] = [*plan["words"], *MR.words(plan["requirements"])]
    if plan.get("by_choice_failed"):
        plan["words"] = [*plan["words"], BY_CHOICE_WORDS[str(plan["by_choice_failed"])]]
    said = (plan.get("ask") or plan.get("held") or {}).get("words")
    if said:
        plan["words"] = [*plan["words"], said]           # RUN-18: held under the size built without asking, or asked
    return plan


#: PLAN-fea-29/30: what is said when the plan the user's choices made could not be built valid
BY_CHOICE_WORDS = {
    "sizes": ("The sizes you asked for could not be built as a valid mesh on any pass, so this mesh is the rules' "
              "own plan instead; your sizes were not applied."),
    "count": ("The element count you asked for could not be built as a valid mesh on any pass, so this mesh is the "
              "rules' own plan instead; your count was not applied."),
}


def built_remark(ws: Path, record: dict | None = None) -> None:
    """PLAN-fea-27: the result's "From your notes" line says what was asked, planned AND built (the delivered
    pass's count), and whether the count was reached; the sizes per part too (PLAN-fea-29). The delivered plan's
    words say the built count as well (a plan at the lowest valid sizes that built under the count is not said to
    have missed it)."""
    from meshpipeline.contracts.user_notes import record_remark
    _quality_mark_rows(ws)
    try:
        plan = json.loads((ws / P.PLAN_FILE).read_text())
        cells = int(json.loads((ws / "quality.json").read_text()).get("cells") or 0)
    except (OSError, ValueError, TypeError):
        return
    if plan.get("target") and cells and record is not None:
        plan["target"]["built"] = cells
        try:
            write_plan(ws, _restate(record, plan))
        except Exception:  # noqa: BLE001 - the words are a courtesy; the delivered mesh stands
            logger.warning("fea driver: the plan's words were not restated with the built count", exc_info=True)
    line = P.target_remark(plan, built=cells or None)
    if plan.get("by_choice_failed") == "count":
        line = BY_CHOICE_WORDS["count"]
    tell_count(ws, line)
    if plan.get("user_sizes") or (plan.get("part_sizes") or {}).get("status") not in (None, "none"):
        # a place asked finer (PLAN-fea-36) has its own line already (fea_finer:<id>, said before meshing)
        own = {str(r.get("words")) for r in plan.get("finer") or []}
        # VER-mark21: a step of the whole mesh (VER-mark16) is said once, as measured (_measured_changes) - never as the
        # plan's band ("meshed at 13.8 mm, nothing finer than 1.4 mm - finer than you asked only where ...")
        stepped = ("You asked for finer overall", "You asked for coarser overall")
        said = ([w for w in P.user_words(plan, measured_asks(ws)) if w not in own and not str(w).startswith(stepped)][:1]
                or PS.told(plan.get("part_sizes"), _requirements_of(plan))[:1])
        if plan.get("by_choice_failed") == "sizes":
            said = [BY_CHOICE_WORDS["sizes"]]
        elif any(isinstance(v, dict) and v.get("rule") == "VER-mark16" for v in (plan.get("user_sizes") or {}).values()):
            # VER-mark24: "finer overall" on a delivered mesh is said once, measured (_measured_changes) - the reading's
            # own line with its planned size ("Built: about 1.31 mm") beside it gave one change two sizes (c1, 10 Dec)
            from meshpipeline.contracts.user_notes import drop_remark
            drop_remark(ws, by="fea_part_sizes")
            said = []
        elif said and any(v.get("whole") and v.get("set_m") for v in (plan.get("user_sizes") or {}).values()):
            # FEAREQ-new3: after meshing, the size typed for the whole mesh is said with the size measured - the
            # number its row is judged on (fea_requirements.typical_size)
            try:
                fea_q = json.loads((ws / "quality.json").read_text()).get("fea") or {}
                got = float(fea_q.get("typical_size_mm") or 0.0)
            except (OSError, ValueError, TypeError, AttributeError):
                fea_q, got = {}, 0.0
            if got > 0:
                from meshpipeline.engines.fea_requirements import REFINED_WORDS
                where = f" away from {REFINED_WORDS}" if fea_q.get("typical_size_away") else ""
                said = [f"{said[0]} Built: about {got:.3g} mm{where}."]
        if said:
            # STD-2: a size for the whole mesh the team's standard set is said as the standard's
            from meshpipeline.engines.meshing_standard import size_remark
            record_remark(ws, size_remark(plan.get("requirements"), said[0]), by="fea_part_sizes")
    try:
        delivered = json.loads((ws / "quality.json").read_text()).get("requirements")
    except (OSError, ValueError):
        delivered = None
    if delivered or (plan.get("requirements") or {}).get("status") == "used":
        # PLAN-fea-34 / NOTE-8: asked against delivered, and what was not applied, in the result's "From your
        # notes" line
        from meshpipeline.engines import mesh_requirements as MR
        from meshpipeline.engines.fea_requirements import summary as asked_summary
        from meshpipeline.engines.meshing_standard import remark as led
        record_remark(ws, MR.closing(led(plan.get("requirements"),
                                         asked_summary(delivered, list(MR.not_applied_words(plan.get("requirements"))))),
                                     delivered),
                      by="mesh_requirements", whole=True)
        # VER-mark12 / VER-mark13: each mark's ask once, in the mark's own row of the result (a spot asked finer or a
        # size is held inside the spot on a solid; coarser is made on the whole face, and said)
        from meshpipeline.engines.mark_rework import add_results
        add_results(ws, _measured_marks(ws, plan, MR.mark_rows(delivered, spot_kinds=("size",))))
    _measured_changes(ws, plan)


def measured_asks(ws: Path) -> dict[str, tuple[float, bool | None]]:
    """NOTE-55: each size asked on an area (picked faces, a feature) as the built mesh's check measured it - area id ->
    (mm on its faces, met) - so the "From your notes" line says the same number as the ask's row. {} before a check."""
    try:
        rows = (json.loads((ws / "quality.json").read_text()).get("requirements") or {}).get("rows") or []
    except (OSError, ValueError, AttributeError):
        return {}
    got = {str(r["area"]): (float(r["measured"]), r.get("met")) for r in rows
           if isinstance(r, dict) and r.get("area") and isinstance(r.get("measured"), (int, float))
           and not r.get("at_spot")}
    # NOTE-55: the size asked for the whole mesh, as its own row measured it ("meshed at 5 mm, and nothing in them
    # finer than 1.83 mm" beside the row's "about 2.93 mm, finer than the 5 mm asked": dev, 11 Dec, job 19ec1c38)
    whole = next((r for r in rows if isinstance(r, dict) and r.get("field") == "global"
                  and isinstance(r.get("measured"), (int, float))), None)
    if whole is not None:
        got[P.MEASURED_WHOLE] = (float(whole["measured"]), whole.get("met"))
    return got


def _measured_marks(ws: Path, plan: dict, rows: list[dict]) -> list[dict]:
    """VER-mark21: a change's mark rows judged on the two meshes (engines/mark_measure). Never raises."""
    try:
        from meshpipeline.engines import mark_measure as MM
        job = MM.change_job(plan, ws)
        return MM.mark_rows(ws, rows, plan, MM.previous_mesh(ws, job)) if job and rows else rows
    except Exception:  # noqa: BLE001 - the rows as they were; nothing is claimed beyond them
        logger.warning("the marks' rows were not measured against the last mesh", exc_info=True)
        return rows


def _measured_changes(ws: Path, plan: dict) -> None:
    """VER-mark21: every line that says what a change on a delivered mesh did, said as measured - before on the job it
    was asked on, after on this mesh - replacing the plan's own numbers (said before meshing). Never raises."""
    try:
        from meshpipeline.contracts.user_notes import drop_remark, record_remark
        from meshpipeline.engines import mark_measure as MM
        job = MM.change_job(plan, ws)
        if not job:
            return
        prev = MM.previous_mesh(ws, job)
        # the marks' rows were measured just before (built_remark): a line falls back on their numbers, so the closing
        # message never says "not measured" of a face its row measured
        for key, words in MM.finer_lines(ws, plan, prev, MM.known_pairs(ws, plan)):
            drop_remark(ws, by=key)
            record_remark(ws, words, by=key)
        whole = MM.whole_line(ws, plan, prev)
        if whole:
            record_remark(ws, whole, by="whole_change")
        else:
            # VER-mark23: what moved AWAY from the marks, measured - never "nothing changed elsewhere" unmeasured
            ew = MM.elsewhere(ws, plan, prev, _marked_faces(ws, plan))
            MM.write_elsewhere(ws, ew)
            record_remark(ws, ew["said"], by="elsewhere")
        # VER-mark24: a change's result says each thing once, as measured: the AI steps' own readings (said before
        # meshing, in their words - "Face_2 ... no feature ID can be assigned", "the static stress raisers", a third
        # size for the same change) step aside for the measured lines
        for by in AI_REMARKS:
            drop_remark(ws, by=by)
    except Exception:  # noqa: BLE001 - the delivered mesh stands; the plan's numbers are never said unmeasured
        logger.warning("the change was not measured against the last mesh", exc_info=True)
        from meshpipeline.contracts.user_notes import drop_remark
        for r in plan.get("finer") or []:
            if isinstance(r, dict) and r.get("change"):
                drop_remark(ws, by=f"fea_finer:{r['id']}")


#: VER-mark24: the remarks the AI steps keep (record_remark's `by`), set aside on a change run once it is measured
AI_REMARKS = ("fea_ai", "builder")


def _marked_faces(ws: Path, plan: dict) -> set[str]:
    """The faces this change's marks are on (the plan's changed places, its marked rows, the marks kept in the
    workspace): the rest of the part is "elsewhere"."""
    from meshpipeline.engines import mark_measure as MM
    from meshpipeline.engines.mark_rework import read_asks
    out = {str(f) for r in plan.get("finer") or [] if isinstance(r, dict) and r.get("change") for f in r.get("faces") or []}
    out |= {str(f) for e in MM._local(plan) if e.get("mark") for f in e.get("faces") or []}
    out |= {str(f) for a in read_asks(ws) for f in a.get("faces") or []}
    return out


def _quality_mark_rows(ws: Path) -> None:
    """VER-mark18: each mark asking better quality, its row from the mesher's record (quality.json). Never raises."""
    try:
        q = json.loads((ws / "quality.json").read_text())
        if q.get("fea_mark_quality"):
            from meshpipeline.engines.gmsh import fea_mark_quality as FMQ
            from meshpipeline.engines.mark_rework import add_results
            add_results(ws, FMQ.rows(q["fea_mark_quality"]))
    except (OSError, ValueError, TypeError):
        pass


#: PLAN-fea-13: THE FILL RATE BY COMPLEXITY - elements per second of one native gmsh pass, at the
#: slow end of each class, measured on the FEA lab VMs (8 vCPU, the mesh job's 16 GiB, gmsh on one
#: thread). MEASURED 22 Oct on 12 lab parts of 68k-1.3M elements, after the deck writers matched
#: every CAD face in one pass (they had sorted the whole mesh once per face: a 446-face sprocket
#: built at 165 a second, now 1,539): the slowest of each class was simple 1,779, moderate 1,243,
#: complex 1,539 elements a second. Each rate sits under its class's slowest with margin.
FILL_RATES: dict[str, float] = {"simple": 1500.0, "moderate": 1100.0, "complex": 1000.0}
#: PLAN-fea-22: WHAT A RUN USUALLY TAKES - elements per second of the WHOLE run (check, plan, mesher, decks), the
#: median of the single-pass runs of each class on the lab (28 Oct, 21 runs of 2-16M elements at the size of the
#: machine their plan names: simple 1,650, moderate 2,490, complex 1,929), said beside the slow rate's upper end. A
#: pass the ladder repeats takes longer; the stage says so.
FEA_USUAL_FILL_RATES: dict[str, float] = {"simple": 1650.0, "moderate": 2400.0, "complex": 1900.0}
#: RUN-10: THE RATES ABOVE ARE AN 8-THREAD MACHINE'S (the lab VMs, the Cloud Run job). The time the plan step shows for
#: a machine with more threads is shorter by WHAT WAS MEASURED (26 Nov, the owner's part, ~775,000 second-order
#: tetrahedra, real n2-highmem / c2d VMs; feabench_lab/BENCH.md): only the HXT fill's share scales (180 s at 8 threads,
#: 106 at 16 = 1.7x, 83 at 32 = 2.2x); measure+plan, surfaces, improving, curving and check+write do not. The estimate
#: is one rate for the whole run (no per-stage split), so the WHOLE-RUN ratios are used: 1.2x at 16 threads, 1.3x at 32
#: (426 -> 354 -> 331 s; with typed sizes 491 -> 434 -> 415 s), between them on a log scale, and never past 32 threads
#: (MESH-25's cap, engines/determinism.MAX_GMSH_THREADS: 64 measured slower). Only the SHOWN time: a pass's own budget
#: (LAD-fea-15) stays at the 8-thread rate, so no pass is ever cut sooner on an estimated speed-up.
FILL_RATE_CPUS = 8
#: threads -> the whole run's speed against FILL_RATE_CPUS threads (measured)
WHOLE_RUN_SPEEDUP: tuple[tuple[int, float], ...] = ((8, 1.0), (16, 1.2), (32, 1.3))


def speedup_on(threads: int) -> float:
    """The whole run's measured speed-up on `threads` against FILL_RATE_CPUS (WHOLE_RUN_SPEEDUP; 1 at or below it)."""
    import math

    from meshpipeline.engines.determinism import MAX_GMSH_THREADS
    t = max(1, min(int(threads), MAX_GMSH_THREADS))
    pts = WHOLE_RUN_SPEEDUP
    if t <= pts[0][0]:
        return pts[0][1]
    for (a, fa), (b, fb) in zip(pts, pts[1:]):
        if t <= b:
            return fa + (fb - fa) * (math.log2(t) - math.log2(a)) / (math.log2(b) - math.log2(a))
    return pts[-1][1]


def rate_on(rate: float, machine: dict | None) -> float:
    """A fill rate measured on FILL_RATE_CPUS threads, on the threads of `machine` (a mesh_machine decision)."""
    from meshpipeline.contracts import mesh_machine as MM
    return float(rate) * speedup_on(MM.cpus_of(machine))
#: the class boundaries (CAD faces, hot spots); any micro detail makes a part complex
SIMPLE_FACES, SIMPLE_SPOTS = 40, 20
COMPLEX_FACES, COMPLEX_SPOTS = 200, 100
#: PLAN-fea-16: THE MEMORY LIMIT. The mesh job's memory (deploy/gcp MESH_MEMORY: 32 GiB on dev and
#: prod, the Cloud Run most at 8 vCPU) and the mesher's peak, MEASURED on the lab VMs (22 Oct, the
#: gmsh driver's own VmHWM): 450 MB with nothing meshed, and 4.65 KB an element at 2.87M elements
#: (13.3 GB) and 5.04 KB at 2.71M (13.5 GB) - the tetrahedra, their curved midside nodes, the quality
#: arrays and the three solver files at once. BYTES_PER_ELEMENT is the worst of those, rounded up;
#: MEMORY_MARGIN covers the parts the lab did not see. With 32 GiB that is about 5.3M elements.
MESH_JOB_MEMORY_GIB = 32.0
MEMORY_BASE_MB = 450.0
BYTES_PER_ELEMENT = 5100.0
MEMORY_MARGIN = 1.25
#: PLAN-fea-13: NO GUESSED TIME LIMIT (Areen, 24 Oct). The mesher runs until it is done, and is
#: stopped only when it has shown NO SIGN OF LIFE for the stall window (engines/gmsh/gmsh_runner
#: FEA_STALL_WINDOW_S: no new output, no new step, no CPU burned - sandbox/liveness), or at the hard
#: ceiling of the machine it runs on.
#: THE CLOUD RUN JOB'S WALL: Cloud Run stops every run of the mesh job at its task timeout (deploy/gcp
#: MESH_TIMEOUT_SECONDS), a platform limit no setting here removes; less JOB_MARGIN_S for the hand-back.
#: A plan planned to pass it runs on a VM from the start, and a pass that meets it still working runs
#: again on a VM (RUN-5, contracts/mesh_machine.for_time / off_the_wall).
MESH_JOB_LIMIT_S = 14_400
JOB_MARGIN_S = 600
#: A VM HAS NO WALL. Its ceiling is only the backstop for a mesher that keeps printing but never
#: finishes; the stall watch is what stops a stuck one. Under the worker task's own 24-hour limit
#: (the run_simulation task's soft_time_limit, 86,400 s), with room to collect the result.
VM_CEILING_S = 20 * 3600
#: what an attempt keeps back after the last pass (the deck's writers, the hand-back)
ATTEMPT_RESERVE_S = 300


def ceiling_for(run=None, machine: dict | None = None) -> float:
    """PLAN-fea-13's hard ceiling for one pass: the wall of the machine it runs on - the Cloud Run
    job's limit less its margin, or VM_CEILING_S on a VM (RUN-5). NEVER what the attempt or the
    pipeline has left: a pass still making progress is not stopped by a clock (dev-areen 25 Oct: a
    pass cut at "the hard limit of 110 minutes", its retry given 1 minute). The pipeline's deadline
    moves on while the mesher makes progress (application/pipeline_budget.progress_extension), and
    the stall watch stops a stuck one. `run` is kept for the callers' signature and decides nothing."""
    if (machine or {}).get("where") == "gce":
        return float(VM_CEILING_S)
    return float(MESH_JOB_LIMIT_S - JOB_MARGIN_S)


def attempt_left_s(run) -> float | None:
    """What the attempt's own budget has left (its deadline, less ATTEMPT_RESERVE_S); None without one."""
    deadline = getattr(run, "deadline_s", None)
    started = getattr(run, "_started", None)
    if deadline and started is not None:
        return float(deadline) - (time.monotonic() - float(started)) - ATTEMPT_RESERVE_S
    return None


#: what an AI question keeps back of the attempt's time for the meshing still to come
AI_RESERVE_S = 900.0


def ai_wait_s(run) -> float:
    """The most an AI question may wait (engines/fea_ai): what the attempt has left after the
    meshing it still has to do - never past the attempt or the Cloud Run wall, whatever the model
    does. (A model answer is waited for; a mesher making progress is not cut - see ceiling_for.)"""
    left = attempt_left_s(run)
    base = ceiling_for(run) if left is None else max(60.0, min(ceiling_for(run), left))
    return max(0.0, base - AI_RESERVE_S)


def planned_seconds(plan: dict, rate: float | None = None) -> float | None:
    """The pass's planned time: its elements at the part's slow fill rate (PLAN-fea-13)."""
    amount = float((plan.get("estimate") or {}).get("elements") or 0)
    rate = rate if rate is not None else min(FILL_RATES.values())
    return amount / rate if rate and amount > 0 else None


def planned_work(plan: dict, *, rate: float | None = None, cls: str = "", ceiling_s: float) -> dict:
    """The pass's planned work, and how it is watched (PLAN-fea-13): the planned time at the part's
    slow fill rate is FOR THE RECORD ONLY - the mesher is stopped only after the stall window with no
    progress, or at `ceiling_s` (the wall of the machine it runs on: ceiling_for)."""
    from meshpipeline.engines.gmsh.gmsh_runner import stall_window

    amount = float((plan.get("estimate") or {}).get("elements") or 0)
    rate = rate if rate is not None else min(FILL_RATES.values())
    planned_s = amount / rate if rate and amount > 0 else None
    return {"where": "fea.gmsh", "unit": "elements", "amount": amount or None, "rate": rate, "class": cls,
            "planned_s": planned_s, "ceiling_s": int(ceiling_s), "stall_window_s": int(stall_window())}


#: LAD-fea-15: A PASS'S BUDGET IS SIZED FROM ITS ESTIMATE - this many times its planned time at the part's
#: slow fill rate (PLAN-fea-13), never under BUDGET_FLOOR_S, never over the machine's wall. Calibrated on the
#: corpus (docs/RULES.md LAD-fea-15): on this code, the slowest pass that built a mesh took under 3 times its
#: planned time at the fastest rate (1,500 a second), so no such pass is cut by it. A pass past it is the part's
#: slowness, not ours: the ladder goes on (a 20-hour wall let one surface grind for hours, 1 Nov).
BUDGET_FACTOR = 5.0
BUDGET_FLOOR_S = 3600.0


def pass_work(plan: dict, *, rate: float, cls: str, machine: dict | None) -> dict:
    """planned_work with LAD-fea-15's budget as its ceiling: `budget` is True when the budget, not the
    machine's wall, is what stops the pass."""
    wall = ceiling_for(None, machine)
    planned = planned_seconds(plan, rate)
    budget = min(wall, max(BUDGET_FLOOR_S, BUDGET_FACTOR * planned)) if planned else wall
    work = planned_work(plan, rate=rate, cls=cls, ceiling_s=budget)
    work["budget"] = bool(budget < wall)
    work["wall_s"] = int(wall)
    return work


def note_budget(ws: Path, work: dict) -> None:
    """LAD-fea-15's budget into the workspace, for the mesher's machine (gmsh_runner.FillBudget): it
    stops a pass still filling past its budget, never one already filled. The mesher's own clock is the
    machine's wall (work['wall_s']). The payload is noted again so the file travels with the pass."""
    from meshpipeline.contracts.mesh_execution import note_native_payload
    from meshpipeline.engines.gmsh.gmsh_runner import BUDGET_FILE
    f = ws / BUDGET_FILE
    if work.get("budget"):
        f.write_text(json.dumps({"budget_s": int(work["ceiling_s"]), "rule": "LAD-fea-15"}))
    else:
        f.unlink(missing_ok=True)
    note_native_payload(ws, [p for p in (*PAYLOAD, BUDGET_FILE) if (ws / p).exists()])


def budget_words(work: dict, n: int, surface: int | None) -> str:
    where = f", meshing surface {surface}" if surface is not None else ""
    return (f"Pass {n} was still working{where} when the {int(work['ceiling_s']) // 60} minutes its size allows ran "
            "out, so it was stopped and the next way to mesh it is tried (LAD-fea-15).")


def watchdog_words(trip: dict) -> str:
    """What the watchdog saw, in plain words, for the why record and the refusal."""
    seen = trip.get("watchdog") or {}
    ran = int(round(float(seen.get("seconds") or 0) / 60.0))
    if trip.get("stalled"):
        quiet = int(round(float(seen.get("silence_at_stop_s") or trip.get("stall_window_s") or 0) / 60.0))
        return (f"the mesher made no progress for {quiet} minutes (no new output, no new step, no CPU "
                f"in use) after "
                f"{ran} minutes of work on pass {trip.get('pass')}, so it was stopped as stuck")
    return (f"the mesher was still working when it reached the hard limit of "
            f"{int(round(float(trip.get('ceiling_s') or 0) / 60.0))} minutes on pass {trip.get('pass')}")


def write_plan(ws: Path, plan: dict) -> None:
    (ws / P.PLAN_FILE).write_text(json.dumps(plan, indent=1, sort_keys=True))
    # the re-runnable record the deliverable has always carried, in the AI spec's own words
    (ws / "gmsh_spec.json").write_text(json.dumps({
        "element_order": int(plan["element"]["order"]),
        "size": {"mode": "absolute", "value": plan["base_size_m"]},
        "optimize": True}, indent=1))


# #
# the attempt
# #

def _cite(job_id: str, entries: list[dict]) -> None:
    from meshpipeline.contracts import decision_record as dr

    for e in entries:
        dr.cite(job_id, stage=str(e.get("stage")), decided=str(e.get("decided")), value=e.get("value"),
                rule=str(e.get("rule")), inputs=e.get("inputs") or {}, alternatives=e.get("alternatives") or (),
                source=str(e.get("source") or dr.SOURCE_RULE), words=str(e.get("words") or ""))


async def _narrate_pass(publish, *, n: int, first: bool, plan: dict, levers: list[dict], machine: dict,
                        budget_s: int, job_id: str = "", ws: Path | None = None, reason: str = "",
                        of: int | None = None) -> None:
    """Say a pass out loud before it meshes: on the first pass the plan's own decisions (their
    words, through the leak guard), on a later one why it runs again (the lever's words); the whole
    design as one receipt (contracts/mesh_design); then the machine it runs on, and the mesh start
    the run line counts from."""
    from meshpipeline.contracts import mesh_design
    from meshpipeline.contracts import narration as N

    if first:
        for i, line in enumerate(N.plan_lines(plan.get("decisions"))):
            await N.asay(publish, line, op_id=f"fea:plan:{n}:{i}")
    else:
        # a new attempt in the run box ("Attempt 2"), with why and what this pass does differently
        # ...the reason the pass record gives (fea_ladder.retry_reason), and the most passes this build may make
        await N.atry(publish, N.retry_line(n, levers[-1] if levers else None, reason), n=n, of=of,
                     op_id=f"fea:retry:{n}")
    await mesh_design.apublish(publish, job_id=job_id, workspace=ws, attempt=n,
                               planned=(int((plan.get("estimate") or {}).get("elements") or 0), "elements"))
    await N.astep(publish, "machine", N.machine_words(machine), op_id=f"fea:machine:{n}")
    meshing = getattr(publish, "ameshing", None)
    if meshing is not None:
        await meshing(ENGINE, budget_s, None, op_id=f"meshing:fea:{n}")


async def _relayed_mesh(publish, ws: Path, *, seq: int, timeout, of: int | None = None):
    """One run of the mesher, with its stage reports (the remote beacon, read by the mesh client)
    relayed to the run's live line while it runs - in the words contracts/narration gives them."""
    from meshpipeline.contracts import mesh_progress
    from meshpipeline.engines.live_estimate import planned_live_count
    from meshpipeline.engines.runtime import get_engine

    # THE NOUN IS THE ENGINE'S OWN (EngineSpec.counted_as): this path delivers an FEA deck, whose
    # count is in ELEMENTS - said whether or not the plan has an estimate to count them against.
    _unit = planned_live_count(ENGINE, ws)[1]
    # RUN-11: a mesher run begins (its own steps follow in the run's step log)
    TIMES.log(ws, "pass", "a mesher run")
    sink = None if publish is None or getattr(publish, "amesh_stage", None) is None else \
        mesh_progress.publishing_sink(publish, asyncio.get_running_loop(),
                                      op_prefix=mesh_progress.stage_op_prefix(ws, seq),
                                      of=of, unit=_unit)
    with mesh_progress.relaying(sink):
        return await asyncio.to_thread(get_engine(ENGINE).run_cartesian_mesh, ws, timeout=timeout)


def _refuse(ws: Path, *, cause: str, text: str, gate: str = "fea_plan", **facts) -> None:
    from meshpipeline.engines.preflight import PreflightRefusal

    base = {"engine": "gmsh", "deterministic": True}
    if gate == "fea_plan":
        base["before_meshing"] = True
    PreflightRefusal(gate=gate, cause=cause, builder_text=f"[{gate.upper()}] {text}",
                     facts={**base, **facts}).write(ws)


#: The gate an exhausted ladder is reported under (the FEA quality floor it could not meet).
QUALITY_GATE = "fea_quality"


def ladder_facts(ws: Path, passes: list[dict], levers: list[dict]) -> dict:
    """What the user's sentence and the retry policy read when the ladder ran out: that it is
    deterministic and exhausted, how many passes and which levers, and where the worst elements
    are (millimetres) with how many sit under the floor."""
    q = _read_quality(ws)
    fq = (q.get("fea") or {}).get("quality") or {}
    where = (fq.get("worst_at_m") or {}).get("scaled_jacobian")
    facts: dict = {"fea": True, "ladder_exhausted": True, "passes": len(passes),
                   "out_of_memory": bool(passes and passes[-1].get("out_of_memory")),
                   "estimate": int((passes[-1].get("estimate") or 0) if passes else 0),
                   "levers": [lv["lever"] for lv in levers],
                   "under_floor": int(q.get("elements_under_floor") or 0),
                   "elements": int(q.get("cells") or 0),
                   # NO PASS BUILT A MESH (the fill refused the surface meshes): said as that, with the
                   # surfaces it named - never as badly shaped elements (car_vs_pole, 24 Oct)
                   "built_none": bool(passes) and not any(p.get("built") for p in passes)}
    named = sorted({int(t) for p in passes for t in p.get("bad_surfaces") or []})
    if named:
        facts["bad_surfaces"] = named
    if isinstance(where, list) and len(where) == 3:
        facts["worst_at_mm"] = [round(float(v) * 1000.0, 1) for v in where]
    if (q.get("bad_spread_mm")) is not None:
        facts["spread_mm"] = q["bad_spread_mm"]
    return facts


def _killed(result: dict) -> bool:
    """The mesher was killed by the kernel (SIGKILL: its machine's memory limit) - said as the signal, or
    as exit 137 / -9 when the container reports it so."""
    return (str(result.get("signal") or "") == "SIGKILL" or "killed by SIGKILL" in str(result.get("log_tail") or "")
            or result.get("rc") in (137, -9))


def _out_of_memory(result: dict) -> bool:
    """Killed for memory, with nothing built."""
    return bool(_killed(result) and result.get("rc") not in (0, 4))


def memory_measured(result: dict, plan: dict) -> dict | None:
    """PLAN-fea-16: the pass's measured mesher peak against the model ({peak_gib, elements, bytes_per_element,
    model_bytes_per_element, margin, predicted_gib}); None when the pass measured none."""
    peak = _peak_gib(result)
    q = result.get("remote_quality") or result.get("quality") or {}
    try:
        cells = int((q or {}).get("cells") or 0)
    except (TypeError, ValueError):
        cells = 0
    if not peak or cells <= 0:
        return None
    per = max(0.0, (peak * 1024.0 - MEMORY_BASE_MB) * 1024.0 * 1024.0 / cells)
    return {"peak_gib": round(peak, 2), "elements": cells, "bytes_per_element": round(per),
            "model_bytes_per_element": BYTES_PER_ELEMENT, "margin": MEMORY_MARGIN,
            "planned_elements": int((plan.get("estimate") or {}).get("elements") or 0),
            "predicted_gib": round(memory_need(float(cells))[0], 2)}


def _peak_gib(result: dict) -> float | None:
    """The mesher's peak memory when the run measured one (quality.json's peak_rss_mb), in GiB."""
    q = result.get("remote_quality") or result.get("quality") or {}
    try:
        mb = float((q or {}).get("peak_rss_mb") or 0.0)
    except (TypeError, ValueError):
        return None
    return mb / 1024.0 if mb > 0 else None


#: What a failed fill of FUSED parts says (gmsh's own words): the fused boundary is not one clean solid.
FUSED_FILL_ERRORS = ("PLC Error", "intersect", "overlapping facets", "BRep contains more volumes",
                     "Invalid boundary mesh",
                     # the fused faces' own edges do not close (kart_chassis, 25 Oct: two passes of 450 s
                     # each, "The 1D mesh seems not to be forming a closed loop", before the tie passed)
                     "not to be forming a closed loop")


def _fused_fill_failed(result: dict, facts: dict) -> bool:
    """The fill failed on the fused parts' own boundary (nothing built): a volume left empty, or a
    boundary that crosses itself - not a matter of sizes or algorithm."""
    log = str(result.get("log_tail") or "")
    if facts.get("built"):
        return False
    if _one_part_faces(facts.get("bad_faces") or []):
        # THE FILL NAMED FACES OF ONE PART ONLY (libredrive_pulley_housing, 25 Oct: two tangent faces of the
        # housing, "overlapping facets", no joint near): the part's own surface mesh, which the tie would
        # mesh the same way - the ladder's levers (MeshAdapt there, LAD-fea-6) come first
        return False
    return _empty_volumes_named(log) or any(w in log for w in FUSED_FILL_ERRORS)


def _one_part_faces(names: list) -> bool:
    """Every face named is one part's own (Part_k_Face_j, the same k)."""
    from meshpipeline.cad.fea_assembly import part_of_face

    parts = {part_of_face(str(n)) for n in names}
    return len(parts) == 1 and None not in parts


#: The share of an invalid fused pass's bad surfaces that must be fused interfaces for the tie to come
#: at once: the bad elements are where the parts were joined, not in the parts.
FUSED_BAD_SHARE = 0.5


def _fused_joints_invalid(q: dict) -> bool:
    """A FUSED BONDED PASS THAT CAME BACK INVALID AT THE JOINTS (kart_roll_cage, 24 Oct: welded tubes
    overlapping at every joint - 1,495 s and then an AI-lever retry of 3,700 s, both with inverted
    elements on the fused interfaces, before the tie passed in 2.4 min): most of its bad surfaces are
    fused interfaces, so no other setting of the same fused mesh will do, and the tie comes now."""
    bad = list(q.get("fea_bad_surfaces") or [])
    on = list(q.get("fea_bad_interface") or [])
    return bool(bad and on and len(on) >= FUSED_BAD_SHARE * len(bad))


def _keep_pass_log(ws: Path, n: int) -> None:
    """Every pass keeps its own gmsh log, its quality record and its failure note in its pass folder - not
    only the last (where a pass went wrong is read afterwards, pass by pass)."""
    d = ws / PASS_FOLDER.format(n=n)
    d.mkdir(exist_ok=True)
    for name in ("gmshfea.log", "quality.json", "fea_failure.json"):
        if (ws / name).exists():
            shutil.copy2(ws / name, d / name)


def _empty_volumes_named(log: str) -> bool:
    from meshpipeline.engines.gmsh.fea_adapter import EMPTY_VOLUMES
    return EMPTY_VOLUMES in log


def ladder_words(passes: list[dict], levers: list[dict]) -> str:
    """The builder-facing line for an exhausted ladder (the user's sentence is failure_cause's)."""
    tried = ", ".join(lv["lever"] for lv in levers) or "no lever"
    if passes and passes[-1].get("out_of_memory"):
        # LAD-fea-7
        return (f"the mesher ran out of memory building about {int(passes[-1].get('estimate') or 0):,} elements "
                f"({len(passes)} pass(es); levers {tried}) - this plan needs more memory than the mesh job has; "
                "another attempt on the same machine runs out the same way.")
    if passes and not any(p.get("built") for p in passes):
        named = sorted({int(t) for p in passes for t in p.get("bad_surfaces") or []})
        return (f"no pass of the FEA plan built a mesh - the fill could not start ({len(passes)} pass(es); levers "
                f"{tried}; surfaces it named {named or 'none'}). The plan is deterministic: another attempt "
                "fails the same way." + _rung_said(passes))
    readings = [float(p["min_sicn"]) for p in passes if p.get("min_sicn") is not None]
    worst = min(readings) if readings else None
    return (f"no pass of the FEA plan built a valid mesh - a degenerate or inverted element ({len(passes)} "
            f"pass(es); levers {tried}; best worst element {worst}). The plan is deterministic: another attempt "
            "builds the same mesh." + _rung_said(passes))


def _rung_said(passes: list[dict]) -> str:
    """LAD-fea-9 in the exhausted ladder's line: what the last rung (fTetWild) said when it failed too."""
    rung = [p for p in passes if p.get("engine") == "ftetwild"]
    if not rung:
        return ""
    return f" fTetWild (the last rung) built no valid mesh either: {rung[-1].get('rung_error') or 'no mesh'}."


def _read_quality(ws: Path) -> dict:
    try:
        return json.loads((ws / "quality.json").read_text())
    except (OSError, ValueError):
        return {}


#: The pass files linked rather than copied: the mesh and its solver files, which no step writes into
#: once made - a later pass clears them (unlinks) before it meshes, and its result lands by replacing
#: names (sandbox/safe_extract moves over). The records beside them (the plan, the quality) are
#: rewritten in place by the next pass, so those are always copied.
LINKED = ("mesh.inp", "mesh.bdf", "mesh.cdb", "mesh.msh")


def _same_file(src: Path, dest: Path) -> None:
    """`dest` becomes `src`'s content: a hard link for the mesh files (no bytes copied - a 34 M-element
    pass is about 37 GB of them, and the worker's disk then holds a pass and its copy once), else a
    copy."""
    dest.unlink(missing_ok=True)
    if src.name in LINKED:
        try:
            os.link(src, dest)
            return
        except OSError:
            pass
    shutil.copy2(src, dest)


def _keep_pass(ws: Path, n: int) -> None:
    d = ws / PASS_FOLDER.format(n=n)
    d.mkdir(exist_ok=True)
    # with the record of what this pass kept in the bucket and its stand-ins (RUN-7): a pass
    # restored later delivers its own kept files, never the last pass's
    for name in DELIVERABLES + BF.STAND_INS:
        if (ws / name).exists():
            _same_file(ws / name, d / name)


def _restore_pass(ws: Path, n: int) -> None:
    d = ws / PASS_FOLDER.format(n=n)
    for name in DELIVERABLES + BF.STAND_INS:
        if (d / name).exists():
            _same_file(d / name, ws / name)
        else:
            (ws / name).unlink(missing_ok=True)      # the delivered pass did not write it


def _pass_kept(ws: Path, n: int) -> bool:
    """Whether pass `n`'s mesh is in its pass folder: its deck there, or named in the folder's own record of the
    files that stay in the bucket (RUN-7). A folder with only the pass's log and quality (_keep_pass_log) is not."""
    return BF.present(ws / PASS_FOLDER.format(n=n), "mesh.inp")


def _deliver_pass(ws: Path, best: int, passes: list[dict], job_id: str) -> int:
    """The workspace becomes the chosen pass's; returns the pass it then holds. A PASS WHOSE MESH WAS NEVER KEPT
    IS NEVER RESTORED FROM ITS FOLDER - that folder holds its log at most, and restoring from it deletes every
    deliverable in hand (job d03f1bf6, 10 Nov: a refinement pass whose decks stayed in the bucket was read as
    having made no mesh, so it was not kept; chosen as the better pass, its restore removed the record of the
    kept decks and the run ended "the mesher stopped before it finished writing the mesh"). Such a pass is
    delivered from the workspace while that is still its own (no pass ran after it); else the best valid pass
    that WAS kept is delivered instead; the decision record says which. Only when no valid pass's mesh is held
    anywhere is the workspace cleared as before, so no other pass's mesh goes out under this pass's name."""
    if _pass_kept(ws, best):
        _restore_pass(ws, best)
        return best
    held = [{**p, "deliverable": True} for p in passes if p["valid"] and _pass_kept(ws, int(p["pass"]))]
    in_hand = int(passes[-1]["pass"]) == best and BF.present(ws, "mesh.inp")
    other = None if in_hand else L.best_pass(held)[0]
    delivered = best
    if in_hand:
        how = "the workspace still holds it (no pass ran after it), so it is delivered from there"
    elif other is not None:
        delivered = other
        how = f"pass {delivered}, the best pass that was kept, is delivered instead"
        for p in passes:
            if int(p["pass"]) == best:
                p.update(deliverable=False, not_kept=True)
            elif int(p["pass"]) == delivered:
                p.pop("deliverable", None)
        _restore_pass(ws, delivered)
    else:
        how = "no other valid pass was kept either, so there is no mesh to deliver"
        _restore_pass(ws, best)
    logger.warning("fea driver: pass %s was chosen but its mesh was not kept in its pass folder: %s - job_id=%s",
                   best, how, job_id)
    _cite(job_id, [{"stage": "fea_ladder", "decided": "delivered pass not kept", "value": delivered,
                    "rule": "LAD-fea-5",
                    "inputs": {"pass": best, "delivered": delivered, "kept": sorted(int(p["pass"]) for p in held)},
                    "words": f"Pass {best} was chosen, but its mesh was not kept in its pass folder: {how}."}])
    return delivered


def _read_failure(ws: Path) -> dict:
    try:
        return json.loads((ws / "fea_failure.json").read_text())
    except (OSError, ValueError):
        return {}


def _drop_kept(ws: Path) -> None:
    """LAD-fea-11: no pass reads parts kept under another staging or plan series."""
    for name in KEPT_FILES:
        (ws / name).unlink(missing_ok=True)


def _kept_after(ws: Path, n: int, job_id: str) -> dict | None:
    """LAD-fea-11: what the pass just run kept - the parts it filled while others failed - for the passes after
    it (they mesh only the parts that failed, and keep the rest as they are); None when it kept nothing."""
    from meshpipeline.engines.gmsh.fea_adapter import KEEP_JSON, KEEP_RULE

    try:
        meta = json.loads((ws / KEEP_JSON).read_text())
    except (OSError, ValueError):
        return None
    if not meta.get("kept_volumes"):
        return None
    failed = list(meta.get("failed_parts") or [])
    _cite(job_id, [{"stage": "fea_ladder", "decided": "keep the parts that meshed", "value": len(meta["kept_volumes"]),
                    "rule": KEEP_RULE, "inputs": {"pass": n, "failed_parts": failed[:20],
                                                  "kept_parts": len(meta.get("kept_parts") or [])},
                    "words": (f"Pass {n} meshed {len(meta['kept_volumes'])} part volume(s) and could not fill "
                              f"{', '.join(failed[:6]) or 'some'}; the next passes mesh only "
                              f"{'that part' if len(failed) == 1 else 'those parts'} and keep the rest as they are.")}])
    return {"rule": KEEP_RULE, "from_pass": int(n)}


def _not_kept(ws: Path, bodies: int) -> list[int] | None:
    """LAD-fea-11: the parts (k of Part_k, 1..bodies) the latest kept file does not keep - those that still
    failed and those the last gmsh pass's fill never reached (it stops at its first failure); None when there
    is no kept file."""
    from meshpipeline.engines.gmsh.fea_adapter import KEEP_JSON

    try:
        meta = json.loads((ws / KEEP_JSON).read_text())
    except (OSError, ValueError):
        return None
    kept: set[int] = set()
    for p in meta.get("kept_parts") or []:
        try:
            kept.add(int(str(p).rsplit("_", 1)[-1]))
        except ValueError:
            continue
    return [k for k in range(1, int(bodies) + 1) if k not in kept]


def _clear_outputs(ws: Path) -> None:
    for name in ("mesh.inp", "mesh.bdf", "mesh.cdb", "mesh.msh", "quality.json", "fea_failure.json"):
        (ws / name).unlink(missing_ok=True)
    BF.clear(ws)            # the last pass's record of kept files and its stand-ins (RUN-7)


def _fell_back(ws: Path, job_id: str, n: int, machine: dict, result) -> dict:
    """RUN-10: the machine a pass REALLY ran on. A VM that could not be started for a plan that fits the Cloud Run
    mesh job ran there instead (adapters/mesh_execution, mesh_machine.fallback): its decision becomes the pass's, in
    the workspace and the why record, so what follows (RUN-5's move off the job's wall, the record) reads where it
    ran. So too the speed machine's own rung (the next fast VM). Any other result leaves the machine as it was."""
    from meshpipeline.contracts import mesh_machine as MM
    ran = (result or {}).get("ran_on") if isinstance(result, dict) else None
    if (not isinstance(ran, dict) or ran.get("why") not in ("vm_unavailable", "speed_fallback")
            or machine.get("where") != "gce" or ran.get("machine") == machine.get("machine")):
        return machine
    MM.write(ws, ran)
    _cite(job_id, [{"stage": "fea_machine", "decided": "fell back", "value": ran.get("machine") or "cloud_run",
                    "rule": "RUN-10",
                    "inputs": {"pass": n, "from": machine.get("machine")}, "words": str(ran.get("words") or "")}])
    return dict(ran)


async def _native(ws: Path, machine: dict, work: dict, job_id: str, n: int, run,
                  publish=None, of: int | None = None, *, escalate: bool = True) -> tuple[dict, dict, dict]:
    """One native pass on `machine`: RUN-3 (out of memory: one machine up) and RUN-5 (still working at
    the Cloud Run wall: a VM) as every pass - but a pass that need not escalate (`escalate` False: LAD-fea-13's
    refinement, a mesh already in hand) ends where it stops. Returns (the result, the machine it ran on, its work).
    `of`: the elements THIS pass's plan estimates, for the live line's "N of about M" - the plan's
    own number or nothing."""
    from meshpipeline.contracts import mesh_machine as MM

    while True:
        result = await _relayed_mesh(publish, ws, seq=900 + n, timeout=work["ceiling_s"], of=of)
        machine = _fell_back(ws, job_id, n, machine, result)
        if not escalate:
            return result, machine, work
        if _out_of_memory(result):
            moved, rule, decided = MM.step_up(machine, measured_gib=_peak_gib(result)), "RUN-3", "step up"
        elif result.get("timed_out") and not result.get("stalled") and not work.get("budget"):
            # (a pass its own budget stopped - LAD-fea-18's rung - is not moved: it would only grind on elsewhere)
            moved, rule, decided = MM.off_the_wall(machine), "RUN-5", "off the wall"
        else:
            return result, machine, work
        if moved is None:
            return result, machine, work
        machine = moved
        MM.write(ws, machine)
        work = {**work, "ceiling_s": int(min(ceiling_for(run, machine), work.get("budget_ceiling_s") or math.inf))}
        _cite(job_id, [{"stage": "fea_machine", "decided": decided, "value": machine["machine"], "rule": rule,
                        "inputs": {"pass": n, "from": machine.get("stepped_from"), "need_gib": machine["need_gib"]},
                        "words": machine["words"]}])
        _clear_outputs(ws)


def not_run(result: dict) -> bool:
    """RUN-4: the pass never ran on OUR side - the mesh job or its VM could not be started (a refused
    permission, a quota), the run was given up, or its result never came back. The FEA mesher has no
    exit code of its own for this (contracts/mesh_execution.RC_INFRASTRUCTURE), so it is never read as
    the part's verdict: no lever is pulled, and the attempt ends as ours (job bf863215, 26 Oct: five
    passes and the last rung each refused 'HTTP 403' by the VM route, then told as the CAD's fault)."""
    from meshpipeline.contracts.mesh_execution import RC_INFRASTRUCTURE
    # a mesh BUILT but too big for this worker to collect is its own outcome (TOO_BIG: the result is kept)
    return (isinstance(result, dict) and result.get("rc") == RC_INFRASTRUCTURE and not result.get("timed_out")
            and not result.get("too_big_for_worker"))


def not_run_words(unrun: dict) -> str:
    """What a pass our side never ran says, for the why record and the refusal."""
    where = unrun.get("machine") or "the mesh job"
    return (f"pass {unrun.get('pass')} could not be run on {where} on our side "
            f"({unrun.get('error') or 'no reason given'})")


def _rung_error(result: dict) -> str:
    """What the rung's pass said when it failed: the adapter's own fTetWild line, else the log's last line."""
    tail = [ln.strip() for ln in str(result.get("log_tail") or "").splitlines() if ln.strip()]
    said = [ln for ln in tail if "fTetWild could not" in ln or "fTetWild is not installed" in ln] or tail
    return (said[-1] if said else f"exit {result.get('rc')}")[:400]


async def _last_rung(ws: Path, record: dict, diag_m: float, first_plan: dict, passes: list[dict], *,
                     job_id: str, run, publish=None, crossing: dict | None = None,
                     kept: dict | None = None) -> tuple[dict, list[dict]]:
    """LAD-fea-9: at most fea_tetwild.MAX_RUNG_PASSES passes - an assembly's parts the failed passes
    named first, then every part - each on the plan the last round of gmsh passes started from (the other
    parts meshed as that pass meshed them), plus fTetWild's settings (engines/fea_tetwild.params).
    Returns (the record, the rung's passes)."""
    import copy

    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.contracts.mesh_execution import note_native_pass
    from meshpipeline.engines import fea_tetwild as TW

    if (record.get("assembly_plan") or {}).get("mode") == "bonded":
        # the rung meshes a part on its own: a fused assembly is staged apart and tied first (PLAN-fea-17)
        record = await asyncio.to_thread(restage_tied, ws, record)
        kept = None
    if kept is None:
        _drop_kept(ws)
    gm = [p for p in passes if p.get("engine") != TW.ENGINE]
    ran: list[dict] = []
    for rung in range(1, TW.MAX_RUNG_PASSES + 1):
        parts = TW.rung_parts(record, gm, rung)
        if rung == 1 and kept is not None and int(record.get("bodies") or 1) > 1:
            # LAD-fea-11: every part not kept goes to fTetWild, each with its own settings - the parts that STILL
            # failed, and the parts the last gmsh pass never reached (gmsh has had its passes: tried again here, one
            # that fails would send every part to fTetWild on the whole assembly's settings, the kept ones too). A
            # part a later gmsh pass did fill is kept as gmsh filled it
            rest = _not_kept(ws, int(record.get("bodies") or 1))
            parts = rest if rest else parts
        n = len(passes) + len(ran) + 1
        plan = copy.deepcopy(first_plan)
        if record.get("assembly_plan"):
            plan["assembly"] = dict(record["assembly_plan"])          # as staged now (PLAN-fea-17)
        # LAD-fea-17: the rung's own sizes (the envelope from the real walls - never a crossing face's reading)
        settings = TW.params(plan, record, diag_m, parts, crossing=crossing)
        # RUN-6: gmsh's model for the parts gmsh holds, fTetWild's own measured model for the parts it builds
        elements = float((plan.get("estimate") or {}).get("elements") or 0)
        process_gib, files_gib = memory_need(elements)
        machine = TW.rung_machine(elements, process_gib, files_gib, margin=MEMORY_MARGIN)
        # LAD-fea-18: THE RUNG'S TIME, sized from the part (its estimate at fTetWild's measured rate on the
        # machine's cores), within the machine's wall; the pass's own backstop a margin past it
        timed = TW.rung_budget(elements, cpus=int(machine.get("cpus") or TW.CLOUD_RUN_CPUS),
                               wall_s=ceiling_for(run, machine))
        settings["budget_s"] = timed["budget_s"]
        plan["mesh"] = {**(plan.get("mesh") or {}), "engine": TW.ENGINE, "ftetwild": settings,
                        # LAD-fea-11: the other parts as an earlier pass meshed them (its first rung pass)
                        **({"keep": kept} if kept is not None and rung == 1 else {})}
        said = L.rung_words(parts, rung, crossing=crossing)
        plan["words"] = [*(plan.get("words") or []), said]
        _cite(job_id, [{"stage": "fea_ladder", "decided": "last rung", "value": TW.ENGINE, "rule": "LAD-fea-9",
                        "inputs": {"pass": n, "rung": rung, "parts": parts, "per_part": settings["per_part"],
                                   "version": settings["version"], "threads": settings["threads"]},
                        "words": said}])
        _cite(job_id, [{"stage": "fea_ladder", "decided": "rung sizes", "value": TW.SIZE_RULE, "rule": TW.SIZE_RULE,
                        "inputs": {"pass": n, "per_part": settings["per_part"], "basis": settings["basis"]},
                        "words": TW.size_words(settings)}])
        _cite(job_id, [{"stage": "fea_time", "decided": "rung budget", "value": timed["budget_s"],
                        "rule": TW.TIME_RULE, "inputs": {"pass": n, **timed}, "words": TW.budget_words(timed)}])
        write_plan(ws, plan)
        run.note_authoring()
        _clear_outputs(ws)
        note_native_pass(ws, n)
        # LAD-fea-18 times the rung (fTetWild's own budget, the pass's ceiling): no gmsh pass's LAD-fea-15 fill
        # budget is left in the workspace to stop it
        note_budget(ws, {})
        _cite(job_id, [{"stage": "fea_machine", "decided": machine["where"], "value": machine["machine"],
                        "rule": TW.MEMORY_RULE, "inputs": {"pass": n, **machine["ftetwild"]},
                        "words": machine["words"]}])
        MM.write(ws, machine)
        work = planned_work(plan, ceiling_s=min(ceiling_for(run, machine), timed["ceiling_s"]))
        work.update(budget=timed["ceiling_s"] < ceiling_for(run, machine), budget_ceiling_s=timed["ceiling_s"])
        await run.fence("start native mesh")
        t0 = time.monotonic()
        from meshpipeline.contracts import narration as _N
        # the reason the last pass was thrown away (fea_ladder.retry_reason), else the plain fact
        _why = _N.reason_words(str(((ran or passes or [{}])[-1]).get("retry_reason") or ""))
        await _N.atry(publish, f"{_why or 'The first way could not meet every check'} · trying again a different way",
                      n=n, of=len(passes) + TW.MAX_RUNG_PASSES, op_id=f"fea:rung:{n}")
        await _N.astep(publish, "machine", _N.machine_words(machine), op_id=f"fea:rung:machine:{n}")
        result, machine, work = await _native(ws, machine, work, job_id, n, run, publish=publish,
                                              of=int(elements) or None)
        await run.fence("accept native mesh output")
        q = _read_quality(ws) if result.get("rc") in (0, 4) else {}
        made = bool(q) and BF.present(ws, "mesh.inp")
        run.note_native_run(produced_usable_mesh=made and result.get("rc") == 0)
        facts = {**L.pass_facts(n, result.get("rc"), q, plan, log=str(result.get("log_tail") or ""),
                                killed=_killed(result)),
                 "native_s": round(time.monotonic() - t0, 1), "engine": TW.ENGINE, "rung": rung, "parts": parts,
                 "ran_on": {k: machine.get(k) for k in ("where", "machine", "memory_gib", "why")}}
        if result.get("timed_out"):
            facts["timed_out"] = True
        if not facts["valid"]:
            facts["rung_error"] = _rung_error(result)
        if not_run(result):
            # RUN-4: our side never ran it - no further rung pass would run either
            facts["not_run"] = True
            ran.append(facts)
            break
        ran.append(facts)
        if facts.get("valid") and facts.get("mended"):
            # LAD-fea-19: mended in place, not thrown away - one line under the attempt's steps
            await _N.amended(publish, facts["mended"], op_id=f"fea:mended:{n}")
        _keep_pass_log(ws, n)
        _cite(job_id, [{"stage": "fea_ladder", "decided": "last rung pass", "value": bool(facts["valid"]),
                        "rule": "LAD-fea-9", "inputs": {"pass": n, "rung": rung, "cells": facts["cells"],
                                                        "min_sicn": facts["min_sicn"],
                                                        "error": facts.get("rung_error")},
                        "words": (f"fTetWild built a valid mesh on pass {n}." if facts["valid"] else
                                  f"fTetWild's pass {n} built no valid mesh ({facts.get('rung_error')}).")}])
        if made:
            _keep_pass(ws, n)
        # LAD-fea-18: a rung pass out of its time is not followed by another (it would only spend more)
        if (facts["valid"] or parts is None or result.get("timed_out")
                or TW.OUT_OF_TIME in str(facts.get("rung_error") or "")):
            break
    last = ran[-1] if ran else None
    if last is not None and last["valid"] and last["short"] and not first_plan.get("coarsened"):
        # LAD-fea-13: THE RUNG'S MESH IS SHORT OF A RULE (a wall under 2 elements, a hot spot under its count) and no
        # pass is left for LAD-fea-3: one pass more, on the parts whose zones fell short only, those zones 20%
        # finer and held through fTetWild's sizing grid; every other part's run is the one before. The better of
        # the two is delivered, the rung's own when the refinement is no better (or runs out of memory or time)
        refined = await _rung_refine(ws, record, diag_m, first_plan, passes, ran, last, job_id=job_id, run=run,
                                     kept=kept if last.get("rung") == 1 else None, publish=publish,
                                     crossing=crossing)
        if refined is not None:
            ran.append(refined)
    if not any(f["valid"] for f in ran) and gm and (ws / PASS_FOLDER.format(n=gm[-1]["pass"])).exists():
        # the rung built nothing valid either: the workspace is the last gmsh pass's again, as it was
        # before the rung, so the exhausted ladder is told from that pass's measures
        _restore_pass(ws, int(gm[-1]["pass"]))
    return record, ran


#: LAD-fea-13: the refinement after the rung takes at most this many times the rung's own pass, never less than
#: the floor - a mesh is already in hand (g_c0109: a 20-minute part ran past 2 hours refined, 10-micron walls)
REFINE_TIME_SHARE = 2.0
REFINE_TIME_FLOOR_S = 600.0


async def _rung_refine(ws: Path, record: dict, diag_m: float, first_plan: dict, passes: list[dict],
                       ran: list[dict], last: dict, *, job_id: str, run, kept: dict | None = None,
                       publish=None, crossing: dict | None = None) -> dict | None:
    """LAD-fea-13: one refinement pass after the rung's valid but short pass `last`. None when no short zone is on
    a part fTetWild meshed (a gmsh part's zone is not this pass's to change)."""
    import copy

    from meshpipeline.contracts import mesh_machine as MM
    from meshpipeline.contracts.mesh_execution import note_native_pass
    from meshpipeline.engines import fea_tetwild as TW

    parts = last.get("parts")
    q_last = _read_quality(ws)
    walls = (((q_last.get("fea") or {}).get("rules") or {}).get("through_wall") or {}).get("short") or []
    targets = TW.refine_targets(first_plan, list(last["short"]), list(walls), parts)
    if not targets["ftetwild"] and not targets["gmsh"]:
        return None
    n = len(passes) + len(ran) + 1
    plan = copy.deepcopy(first_plan)
    if record.get("assembly_plan"):
        plan["assembly"] = dict(record["assembly_plan"])
    # gmsh's parts made finer the LAD-fea-3 way: their own short zone entries in the plan
    plan["zones"] = TW.tighten_zones(list(plan.get("zones") or []), targets["gmsh"], L.TIGHTEN)
    # LAD-fea-17: the rung's own sizes, as the rung pass had them (never a crossing face's reading)
    settings = TW.params(plan, record, diag_m, parts, crossing=crossing)
    settings["refine"] = {"rule": TW.REFINE_RULE, "factor": L.TIGHTEN, "parts": targets["ftetwild"],
                          "gmsh_parts": targets["gmsh"], "after_pass": last["pass"]}
    again = sorted(int(k.split("_")[1]) for k in targets["gmsh"])
    plan["mesh"] = {**(plan.get("mesh") or {}), "engine": TW.ENGINE, "ftetwild": settings,
                    # LAD-fea-11: the gmsh parts as the rung's first pass had them - but the ones made finer here
                    **({"keep": {**kept, "remesh_parts": again}} if kept is not None else {})}
    every = {**targets["ftetwild"], **targets["gmsh"]}
    zones = sorted({z for zs in every.values() for z in zs})
    said = (f"The last rung's mesh (pass {last['pass']}) fell short of {len(set(last['short']))} zone rule(s) and no "
            f"pass was left to make them finer, so one more pass re-meshes {', '.join(sorted(every))} only, with "
            f"{', '.join(zones[:8])}{', ...' if len(zones) > 8 else ''} {int(round((1 - L.TIGHTEN) * 100))}% finer (on "
            "fTetWild's parts, held through its sizing grid); the better of the two is delivered (LAD-fea-13).")
    plan["words"] = [*(plan.get("words") or []), said]
    _cite(job_id, [{"stage": "fea_ladder", "decided": "rung refinement", "value": TW.ENGINE, "rule": TW.REFINE_RULE,
                    "inputs": {"pass": n, "after_pass": last["pass"], "short": sorted(set(last["short"])),
                               "through_wall_min": last.get("through_wall_min"), "parts": targets},
                    "words": said}])
    write_plan(ws, plan)
    run.note_authoring()
    _clear_outputs(ws)
    note_native_pass(ws, n)
    # LAD-fea-13 times the refinement (below): no gmsh pass's LAD-fea-15 fill budget is left in the workspace
    note_budget(ws, {})
    # RUN-6: the refined parts hold more elements than before - the rung's measured mesh, doubled, at the least
    elements = max(float((plan.get("estimate") or {}).get("elements") or 0), 2.0 * float(last.get("cells") or 0))
    process_gib, files_gib = memory_need(elements)
    machine = TW.rung_machine(elements, process_gib, files_gib, margin=MEMORY_MARGIN)
    MM.write(ws, machine)
    # a mesh is in hand: the refinement may take at most REFINE_TIME_SHARE times the rung's own pass (never less
    # than REFINE_TIME_FLOOR_S), on its machine, and ends there - never a bigger machine, never longer
    budget = max(REFINE_TIME_FLOOR_S, REFINE_TIME_SHARE * float(last.get("native_s") or 0.0))
    budget = min(ceiling_for(run, machine), budget)
    # LAD-fea-18 inside it: fTetWild is asked to finish the mesh it has before the refinement's time is spent
    settings["budget_s"] = TW.rung_budget(elements, cpus=int(machine.get("cpus") or TW.CLOUD_RUN_CPUS),
                                          wall_s=budget)["budget_s"]
    write_plan(ws, plan)
    work = planned_work(plan, ceiling_s=budget)
    await run.fence("start native mesh")
    t0 = time.monotonic()
    result, machine, work = await _native(ws, machine, work, job_id, n, run, publish=publish, escalate=False)
    await run.fence("accept native mesh output")
    q = _read_quality(ws) if result.get("rc") in (0, 4) else {}
    # as every pass: a big deck that stayed in the bucket is this pass's deck all the same (RUN-7)
    made = bool(q) and BF.present(ws, "mesh.inp")
    run.note_native_run(produced_usable_mesh=made and result.get("rc") == 0)
    facts = {**L.pass_facts(n, result.get("rc"), q, plan, log=str(result.get("log_tail") or ""), killed=_killed(result)),
             "budget_s": round(budget, 1),
             "native_s": round(time.monotonic() - t0, 1), "engine": TW.ENGINE, "rung": last.get("rung"),
             "parts": parts, "refine": {"after_pass": last["pass"], "parts": targets},
             "ran_on": {k: machine.get(k) for k in ("where", "machine", "memory_gib", "why")}}
    if result.get("timed_out"):
        facts["timed_out"] = True
    if not facts["valid"]:
        facts["rung_error"] = ("the refinement ran past its time budget" if result.get("timed_out")
                               else _rung_error(result))
    better = L.refined_better(facts, last)
    # the better of the two is the one delivered (LAD-fea-5 alone would weigh the worst element first)
    if better:
        last["deliverable"] = False
    else:
        facts["deliverable"] = False
    if made:
        _keep_pass(ws, n)
    _keep_pass_log(ws, n)
    _cite(job_id, [{"stage": "fea_ladder", "decided": "rung refinement kept", "value": better,
                    "rule": TW.REFINE_RULE,
                    "inputs": {"pass": n, "valid": facts["valid"], "short": sorted(set(facts["short"])),
                               "through_wall_min": facts.get("through_wall_min"),
                               "before": {"pass": last["pass"], "short": sorted(set(last["short"])),
                                          "through_wall_min": last.get("through_wall_min")},
                               "error": facts.get("rung_error")},
                    "words": (f"The refinement pass {n} is better than pass {last['pass']} and is delivered." if better
                              else f"The refinement pass {n} is no better than pass {last['pass']}"
                              + (f" ({facts.get('rung_error')})" if not facts["valid"] else "")
                              + f", so pass {last['pass']} is delivered, its short walls named.")}])
    return facts


class _NoCount(Exception):
    """surface_asks: no element count to ask for (no words, or no staged file)."""


async def surface_asks(ws: Path, state, *, job_id: str, run=None, publish=None) -> tuple[dict | None, dict | None]:
    """SURF-11: WHAT THE USER'S WORDS ASK OF A SURFACE FILE'S MESH, read by the same readers the solid route uses,
    so a count or a size written in the notes reaches a surface file as it reaches a solid: (the element count,
    PLAN-fea-27 / SHMESH-23 - the FEA plan's AI step shown the file with no zones, its answer checked by the same
    rules; the notes' mesh requirements, NOTE-7..9 - read by this module's read_requirements and left in the
    workspace for the surface run, SURF-7). The count is asked only when the user left words to read
    (cad/part_words.wanted): a run without words asks no model for it. The requirements are read on every run, as
    before SURF-11 (Glue 1): a team's meshing standard (STD-2) reaches a surface file with no notes, and with neither
    the reading is "none" with no model asked. Never raises (but a fenced worker's stale publish): no answer is no
    count."""
    from meshpipeline.cad.part_words import wanted
    from meshpipeline.contracts.event_stream import StaleExecutionPublish

    target = None
    try:
        staged = staged_solid(ws) if wanted(state or {}) else None
        if staged is None:
            raise _NoCount
        _box, diag_m = await asyncio.to_thread(_metre_box, staged)
        ai = await FA.decide({"faces": {}, "bodies": 1}, state or {}, [], diag_m=diag_m, limit=element_limit({})[0],
                             job_id=job_id, run=run, wait_s=ai_wait_s(run))
        target = element_target(state, ai)
        if target and target.get("elements"):
            _cite(job_id, [{"stage": "fea_ai", "decided": "element count", "value": int(target["elements"]),
                            "rule": "SURF-11", "inputs": {k: target.get(k) for k in ("mode", "low", "high")},
                            "words": f"The notes ask for {int(target['elements']):,} elements: the shell's sizes "
                                     "follow that count."}])
    except StaleExecutionPublish:
        raise
    except _NoCount:
        target = None
    except Exception as exc:  # noqa: BLE001 - no count read is the rules' own sizes
        logger.warning("fea driver: the element count was not read for the surface file (%s)", type(exc).__name__)
        target = None
    # NOTE-7..9 / SURF-7: the notes' mesh requirements, read once, BEFORE the surface is meshed (a file that turns
    # out not to be a surface carries the same reading on)
    asked = await read_requirements(ws, state, job_id=job_id, run=run, publish=publish)
    if not (target and target.get("elements")):
        # STD-1: the team's saved count, when the notes named none
        target = settings_count(asked)
    return (target if target and target.get("elements") else None), asked


async def _deliver_surface(ws: Path, rec: dict, *, job_id: str, run, target: dict | None = None,
                           asked: dict | None = None):
    """SURF-3: a surface file's shell delivered as THE result (as SHSTAGE-7 delivers a said shell); one that could not
    be made is the run's plain reason - the file holds no solid to mesh instead. SURF-11: the user's count and the
    notes' requirements are told as asked against delivered, as for a mid-surface shell."""
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.engines import shell_delivery as SD
    from meshpipeline.engines import surface_run as SR

    if rec.get("made") and await asyncio.to_thread(lambda: SD.deliver(ws, rec, target=target)):
        from meshpipeline.contracts.user_notes import record_remark
        from meshpipeline.engines.shell_plan import count_words

        counted = count_words(rec.get("target"))
        if counted:
            record_remark(ws, counted, by="fea_target")
        if asked and asked.get("status") == "used":
            # SHMESH-26 / NOTE-8 on a surface file: asked against delivered, and what was not applied (SURF-7)
            from meshpipeline.engines import mesh_requirements as MR
            from meshpipeline.engines.meshing_standard import remark as led
            from meshpipeline.engines.shell_requirements import summary as asked_summary
            said = MR.closing(led(asked, asked_summary(rec.get("requirements"), list(MR.not_applied_words(asked)))),
                              rec.get("requirements"))
            if said:
                record_remark(ws, said, by="mesh_requirements", whole=True)
            # VER-mark12 / VER-mark13: each mark's ask in the mark's own row (a shell sizes the whole face, and says so)
            from meshpipeline.engines.mark_rework import add_results
            add_results(ws, MR.mark_rows(rec.get("requirements")))
        _cite(job_id, [{"stage": SR.GATE, "decided": "shell delivered", "value": rec.get("elements"),
                        "rule": "SURF-3", "inputs": {"solid_made": False},
                        "words": "The shell on the surface is the delivered mesh: the file holds no solid to mesh."}])
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=True, exhausted=False, failure_marker="")
        return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome
    why = str(rec.get("words") or SR.words(rec))
    _refuse(ws, cause=FailureCause.NOT_BUILT.value, text=why, gate=SR.GATE,
            reason=str(rec.get("why") or "the shell mesh of the surface could not be made"))
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=False, failure_marker=BUILD_FAILED)
    return False, BUILD_FAILED, outcome


#: NODE-2: the state key that marks a run already handed to the solid engineer after a shell-route stop (never twice)
SOLID_INSTEAD = "fea_solid_instead"


def solid_instead_words(why: str) -> str:
    """NODE-2's line when the shell route stops before meshing: what stopped it, and that the part is meshed as one
    solid by Opus instead - the next best, said (never a dead end)."""
    return (f"The shell mesh could not be planned: {why}. So Opus meshes the part as a solid instead, and the result "
            "says how it went. To try the shell again, tell me what to change first.")


async def solid_instead(ws: Path, state, *, why: str, job_id: str, publish, run, source_path: str = ""):
    """NODE-2 (no dead end): the shell or shell + solid route stopped before meshing (the part or its walls could not
    be measured, the assembly could not be staged) - the AI mesh engineer meshes the staged part as a solid instead,
    said. None when it cannot (already handed once, or no staged solid): the caller's stop stands."""
    if (state or {}).get(SOLID_INSTEAD) or staged_solid(ws) is None:
        return None
    from meshpipeline.contracts import narration as _N
    from meshpipeline.contracts.user_notes import record_remark
    from meshpipeline.engines import fea_engineer as FE
    words = solid_instead_words(why)
    _cite(job_id, [{"stage": "fea_plan", "decided": "meshed as a solid instead", "rule": "NODE-2", "value": "solid",
                    "inputs": {"why": why, "asked": mesh_as_of(state)}, "words": words}])
    try:
        record_remark(ws, words, by=SOLID_INSTEAD, whole=True)
        await _N.asay(publish, words, op_id="fea:solid_instead")
    except Exception:  # noqa: BLE001 - the words are a courtesy; the hand-over is the out
        logger.warning("fea driver: the solid-instead line was not said - job_id=%s", job_id, exc_info=True)
    return await FE.drive(ws, {**(state or {}), "fea_mesh_as": "solid", SOLID_INSTEAD: why}, job_id=job_id,
                          publish=publish, run=run, source_path=source_path)


async def drive(workspace, state, *, job_id: str, publish: ExecutionEventPublisher,
                run: BuilderDriverRun, source_path: str = ""):
    from meshpipeline.contracts.failure_cause import FailureCause
    from meshpipeline.contracts.mesh_execution import note_native_pass, note_native_payload

    ws = Path(workspace)
    # RUN-11: where the run's time goes, step by step (engines/fea_times)
    TIMES.start(ws)
    # NOTE-spec1: the model spec in the workspace - the shell run (its own process) and the deck writer read this copy;
    # with nothing said, nothing is written (NOTE-9)
    keep_spec(ws, state)
    # VER-any7 / VER-any8: a mark's "even" becomes the size measured round it, a shell's "smooth" better shapes there -
    # before anything reads the marks
    from meshpipeline.application import mark_intent as _MI
    _MI.resolve(ws, state, route="solid" if mesh_as_of(state) == "solid" else "shell")
    if staged_solid(ws) is None:
        # FEA FROM A TRIANGLE FILE (cad/triangle_solid, 18 Dec): its faceted solid, when it closes
        from meshpipeline.cad import triangle_solid as TS
        await asyncio.to_thread(TS.stage, ws)
    if staged_solid(ws) is None:
        logger.warning("fea driver: no staged solid in %s - job_id=%s", ws, job_id)
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, failure_marker=NO_SOURCE)
        return False, NO_SOURCE, outcome

    # PLAN-fea-22: what the stage's kept plans must have been made for (read before anything restages the solid)
    from meshpipeline.engines import fea_plan_options as PO
    try:
        plans_key = PO.plans_key(ws, connection=connection_of(state), gap_joins=gap_joins_of(state))
    except Exception:  # noqa: BLE001 - no key is planning it here
        plans_key = ""
    stage_plans = await asyncio.to_thread(kept_plans, state) if plans_key else None

    staging_note = _staging_note(ws)
    if staging_note:
        # TIME-22: the staging's clock ran out after the geometry was read in full - said, and the run goes ahead
        _cite(job_id, [{"stage": "fea_plan", "decided": "preview drawn the quicker way",
                        "rule": staging_note.get("rule"), "value": staging_note.get("wall_s"),
                        "inputs": {"kept": staging_note.get("kept")}, "words": staging_note.get("words")}])
    seen: dict = {}
    try:
        made = await asyncio.to_thread(solids_from_shells, ws, seen)
        if seen.get("solidify_unfinished"):
            _cite(job_id, [{"stage": "fea_plan", "decided": "faces joined by plain stitching", "rule": SOLIDIFY_RULE,
                            "value": seen["solidify_unfinished"], "inputs": {"limit_s": SOLIDIFY_LIMIT_S},
                            "words": solidify_unfinished_words()}])
        if made:
            _cite(job_id, [{"stage": "fea_plan", "decided": "closed shells read as solids", "value": made,
                            "rule": "MESH-1", "inputs": {"solids": made},
                            "words": f"The file's {made} closed shell(s) were read as the solid(s) they bound."}])
        elif seen.get("partial"):
            part = seen["partial"]
            _cite(job_id, [{"stage": "fea_plan", "decided": "closed shells not read as the part", "rule": "MESH-1b",
                            "value": part.get("area_share"), "inputs": part,
                            "words": (f"{part.get('faces_held')} of the file's {part.get('faces')} faces close into "
                                      f"solids, {100 * float(part.get('area_share') or 0):.0f}% of its area: they are "
                                      "not the part, so the file is meshed as the surface it is.")}])
    except Exception as exc:  # noqa: BLE001 - the part is meshed, or refused, as it stands
        logger.warning("fea driver: closed shells not read as solids (%s)", type(exc).__name__)
    asked: dict | None = None
    if seen.get("open"):
        # SURF-3: A FILE THAT IS A SURFACE, NOT A SOLID (no solid, its faces do not close: cad/surface_model) is
        # meshed as a shell on the surface as given, and that shell is the result - there is no solid to measure,
        # plan or fall back to. Any other file with no solid carries on exactly as before.
        from meshpipeline.engines import surface_run as SR

        # SURF-11: the user's count and the notes' mesh requirements, read as the solid route reads them
        target, asked = await surface_asks(ws, state, job_id=job_id, run=run, publish=publish)
        # (the surface run's steps and its mesh so far, seen while it works: engines/shell_progress)
        async with PROG.watched(ws, publish, job_id=job_id, budget_s=SR.run_limits(attempt_left_s(run))[0],
                                machine=SMACH.machine_words()):
            surfaced = await SR.surface_pass(ws, state, job_id=job_id, run=run, cite=_cite,
                                             left_s=attempt_left_s(run), target=target, env=shell_env())
        if surfaced is not None:
            return await _deliver_surface(ws, surfaced, job_id=job_id, run=run, target=target, asked=asked)
    elif seen.get("closed"):
        # SURF-14: closed shells read as solids (MESH-1), a shell asked for, and the solid they bound has no wall a
        # shell could stand for: the surfaces are the part's skin, meshed as a surface part. Else as before.
        from meshpipeline.engines import surface_run as SR

        skin_told: dict = {}
        skin = SR.said_shell(state) and await asyncio.to_thread(SR.closed_skin_check, ws, skin_told)
        if skin_told.get("unfinished"):
            _cite(job_id, [{"stage": SR.GATE, "decided": "closed skin not checked", "rule": SOLIDIFY_RULE,
                            "value": skin_told["unfinished"], "inputs": {"limit_s": SR.CLOSED_SKIN_LIMIT_S},
                            "words": SR.CLOSED_SKIN_UNFINISHED}])
        if skin:
            target, asked = await surface_asks(ws, state, job_id=job_id, run=run, publish=publish)
            async with PROG.watched(ws, publish, job_id=job_id, budget_s=SR.run_limits(attempt_left_s(run))[0],
                                    machine=SMACH.machine_words()):
                surfaced = await SR.surface_pass(ws, state, job_id=job_id, run=run, cite=_cite,
                                                 left_s=attempt_left_s(run), target=target, closed_skin=True,
                                                 env=shell_env())
            if surfaced is not None:
                _cite(job_id, [{"stage": SR.GATE, "decided": "closed skin meshed as the skin", "rule": "SURF-14",
                                "value": (surfaced.get("surface") or {}).get("thickness_mm"),
                                "inputs": {"solids": seen.get("closed")}, "words": SR.closed_skin_words(surfaced)}])
                return await _deliver_surface(ws, surfaced, job_id=job_id, run=run, target=target, asked=asked)
    # MESH-8 FOR A SINGLE PART: its skins left out, its faces still named for the CAD faces they came from
    skins = await asyncio.to_thread(open_single_skins, ws)
    from meshpipeline.contracts import narration as _N
    await _N.astep(publish, "measure", "Measuring your part", op_id="fea:measure")
    try:
        record, surface, diag_m = await asyncio.to_thread(measure_staged, ws, suspects=False)
        if "suspects" not in record:
            # MESH-1's checks for broken CAD, as their own step (each time-boxed, cad/suspect_defects)
            await _N.astep(publish, "check", "Checking for defects", op_id="fea:defects")
            record = await asyncio.to_thread(check_staged_suspects, ws, record)
            if record.get("suspects_unchecked"):
                from meshpipeline.cad import suspect_defects as SDF

                _cite(job_id, [{"stage": "fea_plan", "decided": "defect checks not finished", "rule": "MESH-1",
                                "value": len(record["suspects_unchecked"]),
                                "inputs": {"unchecked": record["suspects_unchecked"],
                                           "limits": {"crossing_s": SDF.CROSSING_S,
                                                      "boolean_floor_s": SDF.BOOLEAN_FLOOR_S,
                                                      "boolean_per_face_s": SDF.BOOLEAN_S_PER_FACE,
                                                      "boolean_cap_s": SDF.BOOLEAN_CAP_S}},
                                "words": SDF.unchecked_words(record["suspects_unchecked"])}])
        if skins and skins.get("origin"):
            record = named_as_cad(record, surface, skins)
    except Exception as exc:  # noqa: BLE001 - recorded as the attempt's reason
        logger.exception("fea driver: the staged solid could not be measured - job_id=%s", job_id)
        got = await solid_instead(ws, state, why=f"the part could not be measured ({type(exc).__name__})",
                                  job_id=job_id, publish=publish, run=run, source_path=source_path)
        if got is not None:
            return got
        _refuse(ws, cause=FailureCause.NOT_BUILT.value, text=f"the part could not be measured ({exc})",
                reason=f"the part could not be measured ({type(exc).__name__})")
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, failure_marker=BUILD_FAILED)
        return False, BUILD_FAILED, outcome

    TIMES.log(ws, "planning", "planning the element sizes")
    if skins and skins.get("origin"):
        _cite(job_id, [{"stage": "fea_plan", "decided": "skins left out", "rule": "MESH-8",
                        "value": sum(len(sk["faces"]) for sk in skins["skins"]), "inputs": {"skins": skins["skins"]},
                        "words": " ".join(skin_words(skins["skins"]))}])
    elif skins and skins.get("note"):
        _cite(job_id, [{"stage": "fea_plan", "decided": "skins kept", "rule": "MESH-8", "value": 0,
                        "inputs": {"note": skins["note"]},
                        "words": f"The part has skins of no thickness, but {skins['note']}: it is meshed as drawn."}])
    staged = staged_solid(ws)
    healed = any("healed" in str(n) for n in record.get("notes") or [])
    _cite(job_id, [{"stage": "fea_plan", "decided": "staged solid", "value": staged.name if staged else None,
                    "rule": "PLAN-fea-15", "inputs": {"healed": healed},
                    "words": staged_words(staged.name if staged else None, healed=healed)}])
    if int(record.get("bodies") or 1) > 1:
        # PLAN-fea-17: AN ASSEMBLY - its parts staged as the user said they are joined (bonded by
        # default), every face Part_k_Face_j, each part sized by its own rules
        connection = connection_of(state)
        # PLAN-fea-35: the parts joined where they touch (each fuse time-boxed), said as its own step
        await _N.astep(publish, "measure", "Joining the parts", op_id="fea:join")
        try:
            record = await asyncio.to_thread(prepare_assembly, ws, record, surface, connection=connection,
                                             source_path=source_path, gap_joins=gap_joins_of(state),
                                             pairs=pairs_of(state))
        except Exception as exc:  # noqa: BLE001 - recorded as the attempt's reason
            logger.exception("fea driver: the assembly could not be staged - job_id=%s", job_id)
            got = await solid_instead(ws, state, why=f"the assembly could not be staged ({type(exc).__name__})",
                                      job_id=job_id, publish=publish, run=run, source_path=source_path)
            if got is not None:
                return got
            _refuse(ws, cause=FailureCause.NOT_BUILT.value, text=f"the assembly could not be staged ({exc})",
                    reason=f"the assembly could not be staged ({type(exc).__name__})")
            await run.fence("deliver builder outcome")
            outcome = run.outcome(produced_deliverable=False, failure_marker=BUILD_FAILED)
            return False, BUILD_FAILED, outcome
        asm = record.get("assembly_plan") or {}
        apart = P.apart_words(asm)
        if apart:
            # PLAN-fea-17: no part touches another - said as its own line, plainly, before any mesh is made
            await _N.asay(publish, apart, op_id="fea:join:apart")
        if asm.get("join"):
            _cite(job_id, [join_decision(asm["join"], asm)])
            from meshpipeline.cad import assembly_join as AJ

            named = {int(str(p.get("id", "")).rsplit("_", 1)[-1]): str(p.get("name") or "")
                     for p in asm.get("parts") or [] if str(p.get("id", "")).startswith("Part_")}
            line = AJ.say_words(asm["join"], lambda p: named.get(p, ""))
            if line:
                await _N.asay(publish, line, op_id="fea:join:tied")
        joins = asm.get("joins") or {}
        if joins:
            _cite(job_id, [{"stage": "fea_plan", "decided": "joints", "value": joins.get("found_by"),
                            "rule": "PLAN-fea-18",
                            "inputs": {"findings": len(joins.get("findings") or []), "gaps": joins.get("gaps"),
                                       "skins": joins.get("skins"), "gap_joins": gap_joins_of(state)},
                            "words": " ".join(str(n) for n in joins.get("notes") or [])
                            or "Where the parts meet was measured on their surfaces."}])
        if asm.get("skins"):
            _cite(job_id, [{"stage": "fea_plan", "decided": "skins left out", "rule": "MESH-8",
                            "value": sum(len(sk["faces"]) for sk in asm["skins"]),
                            "inputs": {"skins": asm["skins"]},
                            "words": " ".join(skin_words(asm["skins"]))}])
        _cite(job_id, [{"stage": "fea_plan", "decided": "assembly", "value": asm.get("mode"),
                        "rule": "PLAN-fea-17",
                        "inputs": {"bodies": record.get("bodies"), "connection": connection,
                                   "pairs": asm.get("pairs"), "interfaces": asm.get("interfaces"),
                                   "tie_first": asm.get("tie_first")},
                        "words": " ".join(P.assembly_words(asm)[:2])}])
        # PLAN-fea-19/20: each pair's type and each overlap's owner, with its reason
        from meshpipeline.cad import fea_pairs as FP

        _cite(job_id, FP.decisions(list(asm.get("joints") or []), connection=connection,
                                   gap_joins=gap_joins_of(state)))
    if not record.get("faces") or not any("thickness_min_mm" in (r or {}) for r in record["faces"].values()):
        # PLAN-fea-3 cannot be planned on walls nobody measured: stop before meshing rather than
        # deliver a mesh whose walls were never held to the rule
        why = "the part's walls could not be measured, so the elements through them cannot be planned"
        got = await solid_instead(ws, state, why=why, job_id=job_id, publish=publish, run=run,
                                  source_path=source_path)
        if got is not None:
            return got
        _refuse(ws, cause=FailureCause.NOT_BUILT.value, text=why, reason=why)
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, failure_marker=BUILD_FAILED)
        return False, BUILD_FAILED, outcome

    # AI GOVERNS, RULES GUARANTEE (engines/fea_ai): the judgement calls for this part and the user's
    # words, asked once and checked; the rules make them exact. No answer: the rules' own plan. (The
    # limit it is shown is the fixed one, never the clock's, so the same part asks the same question
    # and the decision cache answers it the same way.)
    # NOTE-7..9: the mesh requirements the notes ask for (a global size, edge lengths, quality limits, the element
    # kind, the controls), read once BEFORE the AI step, so the AI is told which asks the rules apply and report
    # themselves (fea_ai.rules_asks) - it called "5 elements through the thickness" guidance the rules then met (job
    # fea0162, round 3); the shell and mixed runs read them from the workspace, the solid plan takes the sizes below
    say_later = asked is None
    if asked is None:
        asked = await read_requirements(ws, state, job_id=job_id, run=run, publish=publish, say=False)
    from meshpipeline.engines import mesh_requirements as _MR
    # NOTE-26: the decision the AI made when the plan step costed these same words rides with the reading the user
    # saw (application/part_matches.for_run); checked on this part, it is this run's - so the count told then is
    # the count planned now
    ai = await FA.decide(record, FA.with_rules_asks(state or {}, asked), P.zones(record),
                         diag_m=diag_m, limit=element_limit(record)[0], job_id=job_id, run=run,
                         wait_s=ai_wait_s(run), kept=plan_step_ai(state))
    # AI-fea-10: a change on a delivered mesh keeps the AI's choices that mesh was built with (the holes it refined
    # stay refined); what the person asked is applied by the rules on top
    ai = carried_choices(ws, state, ai, record)
    # what the AI did with the user's notes, kept for the result's "From your notes" line
    # - only when the rules decided none of the notes' asks (NOTE-13; a strictness is theirs too, NOTE-14): beside the
    # rules' own lines a model's sentence could only say them again, or wrongly (A6, round 12)
    # VER-mark21: nor when the notes carry marks - each mark's row says what was done there, measured; the model's
    # sentence is never checked ("Applied the request for better quality on the selected faces" beside a quality row
    # that was not done, c4 replayed on the real plan decision, 10 Dec)
    if ((ai.get("decision") or {}).get("notes_remark") and _MR.ai_remark_kept_for(asked, skip=_MR.COUNT_FIELDS)
            and not marked_notes(state)):
        from meshpipeline.contracts.user_notes import record_remark, says_internal_ids
        # VER-mark24: a reading that names the CAD's ids is not shown ("Face_2 ... no feature ID can be assigned")
        if not says_internal_ids(ai["decision"]["notes_remark"]):
            record_remark(ws, ai["decision"]["notes_remark"], by="fea_ai")
    # PLAN-fea-27: an element count the user named, as the AI read it from their notes (AI-fea-4); else the team's
    # saved count (STD-1)
    target = element_target(state, ai, asked)
    if say_later:
        # the solid plan says the user's count itself, with what was planned (PLAN-fea-27): not said twice
        await say_requirements(asked, publish,
                               told=_MR.COUNT_FIELDS if target and mesh_as_of(state) == "solid" else ())
    # SHSTAGE-6: MESH AS: SHELL - the shell mesh and its solver files first, from the staged solid as read (the
    # assembly staging above never rewrites it). SHMESH-23: once the user's element count is read, so the shell's
    # sizes follow it as the solid's do.
    read_early = None
    tell_mesh_as(ws, state, job_id=job_id)
    if mesh_as_of(state) == "shell":
        from meshpipeline.engines import mesh_requirements as MR
        from meshpipeline.engines import shell_places as SP
        from meshpipeline.engines.marked_spots import with_marks as _with_marks
        if SP.wanted(_with_marks(MR.requirements_of(asked), state)):
            # SHMESH-52: a size the notes ask in ONE named place reaches the shell: which parts and areas the words
            # mean (AI-fea-9's reading, NOTE-4/6) is read before the shell, once - the solid plan below reuses it.
            # Nothing asked in one place: nothing is read here and the run is the run it always was
            read_early = await PS.decide(ws, record, surface, state or {}, job_id=job_id, run=run,
                                         wait_s=ai_wait_s(run))
            # NOTE-17: a size typed with faces picked on the model sizes those faces (re-checked on this surface)
            # VER-18: a spot marked for a second look is made finer there, as a picked area
            read_early = PS.without_picked_words(
                PS.without_unsized_marks(read_early, (state or {}).get("user_notes") or []),
                (state or {}).get("user_notes") or [], MR.requirements_of(asked))
            read_early = PS.with_picks(read_early, _with_marks(MR.requirements_of(asked), state), surface)
            if read_early.get("status") != "none":
                _cite(job_id, PS.decisions(read_early))
            # SHMESH-52b: a hole-like or picked face keeps its triangles, so a face the shell makes an edge of is sized
            # on that edge
            SP.write(ws, SP.with_shapes(SP.from_reading(read_early), surface))
    # VER-shmark1..3: a change asked by marks on a finished shell - the marks kept for the shell run, and the finished
    # run's own shell files fetched beside them (the local route's mesh, the kept plan, the size measured at each mark)
    from meshpipeline.application import change_spec as _CS
    from meshpipeline.engines import shell_mark as SM
    kept_marks = SM.write_marks(ws, (state or {}).get("user_notes") or [], whole=_CS.whole_why(state))
    if kept_marks and kept_marks.get("job"):
        await asyncio.to_thread(SM.fetch_parent, ws, str(kept_marks["job"]))
    # (the shell run's steps and its mesh so far, seen while it works: engines/shell_progress)
    async with PROG.watched(ws, publish, job_id=job_id, budget_s=shell_run_limits(run)[0],
                            machine=SMACH.machine_words()):
        shelled = await shell_pass(ws, state, job_id=job_id, run=run, target=target)
    if shelled and shelled.get("places"):
        from meshpipeline.engines import shell_places as SP
        _cite(job_id, [{"stage": SHELL_GATE, "decided": "sizes in named places", "rule": SP.RULE,
                        "value": sum(1 for p in shelled["places"].get("places") or []
                                  if p.get("faces") or p.get("edges")),
                        "inputs": {"places": [{k: p.get(k) for k in ("id", "name", "ask", "min_mm", "max_mm",
                                                                      "faces", "set_mm", "why")}
                                              for p in shelled["places"].get("places") or []]},
                        "words": "Each size your notes ask in one named place is set on the shell faces of that "
                                 "part or area; what is not on the shell is said."}])
    if mesh_as_of(state) == "shell" and shelled and shelled.get("made"):
        # SHSTAGE-7: THE SHELL IS THE RESULT - no solid tet mesh beside it (one element through a 1 mm wall is poor
        # and reads as the shell extruded); a shell that could not be made falls through to the solid, said
        from meshpipeline.engines import shell_delivery as SD
        from meshpipeline.engines.shell_plan import count_words

        if await asyncio.to_thread(SD.deliver, ws, shelled, target=target):
            # the solid AI's remark speaks of the SOLID plan, which is not made: never a line of a shell's result (a
            # shell run with nothing typed was told "the requested shell element formulation is outside these
            # solid-mesh controls", round 4, L1)
            from meshpipeline.contracts.user_notes import drop_remark as _drop_ai
            _drop_ai(ws, by="fea_ai")
            # SHMESH-new1: the shell's design as built (made in the shell's own process, so cited here), for the
            # design receipt: its size, elements across a face, rings round holes, the element, the wall
            _cite(job_id, [{"stage": "fea_plan", "decided": str(d.get("decided")), "value": d.get("value"),
                            "rule": str(d.get("rule") or "SHMESH-new1"), "words": str(d.get("words") or "")}
                           for d in shelled.get("design") or [] if isinstance(d, dict) and d.get("words")])
            counted = count_words(shelled.get("target"))
            if counted:
                from meshpipeline.contracts.user_notes import record_remark
                record_remark(ws, counted, by="fea_target")
            if asked.get("status") == "used":
                # SHMESH-26 / NOTE-8: asked against delivered, and what was not applied, in the result's "From your
                # notes" line
                from meshpipeline.contracts.user_notes import drop_remark, record_remark
                from meshpipeline.engines import mesh_requirements as MR
                from meshpipeline.engines.meshing_standard import remark as led
                from meshpipeline.engines.shell_requirements import summary as asked_summary
                _left = list(MR.not_applied_words(asked))
                if shelled.get("model_route"):
                    # NOTE-spec18: an ask the model applied (a hex body) is never also told "could not be applied"
                    from meshpipeline.engines.model_route import not_taken as _not_taken
                    _left = _not_taken(_left, (state or {}).get("model_spec"))
                notes_line = MR.closing(led(asked, asked_summary(shelled.get("requirements"), _left)),
                                        shelled.get("requirements"))
                if notes_line:
                    # the AI's own remark (above) says what it did with the notes for the SOLID plan, which is not
                    # made: beside the shell's asked-against-delivered line it told the user of a solid mesh
                    drop_remark(ws, by="fea_ai")
                    record_remark(ws, notes_line, by="mesh_requirements", whole=True)
                # VER-mark12 / VER-mark13: each mark's ask in the mark's own row (a shell sizes the whole face, said)
                from meshpipeline.engines.mark_rework import add_results
                # VER-shmark4: with the sizes measured at each mark before and after, and how much else changed
                add_results(ws, SM.rows_with_facts(MR.mark_rows(shelled.get("requirements"),
                                                                spot_kinds=("finer", "coarser", "size")),
                                                   shelled.get("mark_change")))
            # VER-any4: each thing the change's words set in the model, said with what was built
            _CS.tell(ws, state)
            _cite(job_id, [{"stage": SHELL_GATE, "decided": "shell delivered", "value": shelled.get("elements"),
                            "rule": "SHSTAGE-7", "inputs": {"solid_made": False},
                            "words": "The shell is the delivered mesh: no solid mesh is made beside it."}])
            await run.fence("deliver builder outcome")
            outcome = run.outcome(produced_deliverable=True, exhausted=False, failure_marker="")
            return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome
    from meshpipeline.engines import model_route as _MRT
    if shelled is not None and not shelled.get("made") and shelled.get(_MRT.TO_SOLID_KEY):
        # NOTE-spec21: a hex model no brick could be made of is meshed by THIS route with the user's whole plan (the
        # whole size, the sizes on picked faces, the count, the wall and curve rules, every promise judged on the
        # delivered mesh) - from here the run is a solid run, never "a shell asked and not made"
        state = {**(state or {}), _MRT.TO_SOLID_KEY: True}
        if isinstance(asked, dict) and asked.get(_MR.HERE_KEY):
            asked = {**asked, _MR.HERE_KEY: "solid"}
            _MR.write(ws, asked)
        _cite(job_id, [{"stage": SHELL_GATE, "decided": "meshed as a solid", "value": None,
                        "rule": _MRT.RULE_TO_SOLID, "inputs": {"asked": "hex", "detail": _MRT.raw_detail(ws).get("bodies")},
                        "words": str(shelled.get("why") or "")}])
    elif mesh_as_of(state) == "shell" and shelled is not None and not shelled.get("made"):
        # a shell asked for and not made: the solid delivered instead is sized with the shell's own floor, so its
        # slivers, tiny edges and small rounds set no size (fea_plan SHELL_FALLBACK_KEY), said in the plan's words
        floor_m = shell_fallback_floor(ws, record)
        if floor_m:
            record[P.SHELL_FALLBACK_KEY] = {"floor_m": float(floor_m), "why": str(shelled.get("why") or "")}
    # AI-fea-9 / PLAN-fea-29: the element sizes the user asked for, part by part, tied to the parts by the vision
    # model from the parts' facts and pictures, checked by the rules; nothing applied when it cannot be read
    part_sizes = (read_early if read_early is not None else
                  await PS.decide(ws, record, surface, state or {}, job_id=job_id, run=run, wait_s=ai_wait_s(run)))
    # NOTE-spec1: the sizes the model spec gives a body or a picked face hold there, as a sized part or area does
    from meshpipeline.engines.fea_requirements import part_ids as _part_ids
    part_sizes = spec_sizes(part_sizes, state, one_part=len(_part_ids(P.zones(record))) <= 1)
    # THE PLANNER'S INPUTS FROM THE REQUIREMENTS, as the plan step's cost takes them (requirement_inputs, NOTE-26).
    # NOTE-17: a size typed with faces picked on the model sizes those faces (re-checked on this surface) - here
    # unless the shell's early reading applied them. VER-18: a spot marked for a second look is made finer there,
    # as a picked area (engines/marked_spots), by the same call
    given = requirement_inputs(record, asked, part_sizes, surface, diag_m, picks=read_early is None, state=state,
                               ws=ws)
    part_sizes = given["part_sizes"]
    if read_early is None and part_sizes.get("status") != "none":
        _cite(job_id, PS.decisions(part_sizes))
    sizes, scaled, controls = given["sizes"], given["scaled"], given["controls"]
    # NOTE-35/36: what the user was told was set, checked against what the planner is handed - mended or said
    from meshpipeline.engines import promises as PK
    sizes = await PK.keep_solid(ws, state, asked, part_sizes, sizes, record, surface, diag_m, publish=publish)
    if controls is not None:
        # NOTE-13: the controls the notes set ride with the record into every plan of the run (make_plan's one seam)
        from meshpipeline.engines import control_appliers as CA
        record[CA.RECORD_KEY] = given["record"][CA.RECORD_KEY]
    if given.get("edges"):
        # NOTE-xx: the sharp edges asked finer ride with the record into every plan of the run (make_plan)
        record[P.EDGES_KEY] = given["edges"]
        _cite(job_id, [{"stage": "fea_plan", "decided": "edges asked finer", "value": given["edges"]["edges"],
                        "rule": "NOTE-xx", "inputs": {"scale": given["edges"]["scale"],
                                                      "quote": given["edges"]["quote"]},
                        "words": "The edges the notes ask finer: a size along every sharp edge, half the part's own "
                                 "size; under an element count it moves with the count."}])
    finer = given["finer"]
    if scaled:
        _cite(job_id, [{"stage": "fea_plan", "decided": "parts asked finer or coarser", "value": len(scaled),
                        "rule": "PLAN-fea-36", "inputs": {k: {key: v[key] for key in ("scale", "min_m", "max_m",
                                                                                        "target_m", "there_m", "kept")
                                                              if key in v} for k, v in scaled.items()},
                        "words": "Each part asked finer or coarser with no number: its own size halved or doubled; a "
                                 "place asked finer: half the size of the mesh round it, and what the rules already "
                                 "make that fine keeps its size."}])
    if finer:
        # PLAN-fea-36 / AI-fea-1: the places asked finer are this rule's to size - the AI's refinements there are not
        # applied (every plan of the run reads this from the record, fea_ai.apply_zones), and each is told at
        # "Designing the mesh" and in the result's "From your notes" line
        record[FA.SETTLED_KEY] = PS.settled(scaled)
        from meshpipeline.contracts.user_notes import drop_remark, record_remark
        if any(r.get("settled_by") for r in FA.apply_zones(P.zones(record), _used(ai), record, diag_m=diag_m)[1]):
            drop_remark(ws, by="fea_ai")            # its remark spoke of refinements that are not made
        for r in finer:
            record_remark(ws, r["words"], by=f"fea_finer:{r['id']}")
    # A COUNT OR SIZES THE USER ASKED FOR NEVER FAIL THE RUN: when no pass builds a valid mesh of the plan their
    # choices made, the rules' own plan is meshed instead, and said (PLAN-fea-29)
    by_choice_failed = ""
    # PLAN-fea-31: the count the user asked for is checked on the BUILT mesh; off by more than REAIM_SHARE, the plan
    # is solved again once with the measured built-over-planned and built again
    correction: float | None = None
    reaim = False
    cap_refit = False            # FEAREQ-new1: a pass over the longest edge typed is rebuilt once
    levers: list[dict] = []
    passes: list[dict] = []
    crossing_found: dict | None = None
    tripped: dict | None = None
    too_big: dict | None = None
    unrun: dict | None = None
    rate, cls = fill_rate(record)
    chosen: dict = {}
    first_plan: dict = {}
    n0 = 0
    kept: dict | None = None
    while True:
        for n in range(n0 + 1, n0 + L.MAX_PASSES + 1):
            if n == n0 + 1:
                # a later pass is a new attempt, said with its reason as it starts (_narrate_pass)
                await _N.astep(publish, "plan", "Planning the mesh", op_id=f"fea:planning:{n}")
            if n == n0 + 1:
                # PLAN-fea-8: the rules' own plan, coarsened to fit under the limit when it must - never a
                # stop before meshing
                # PLAN-fea-22: the size the user picked on the stage, else the recommended one - never a wait. A
                # count or sizes the user named win over it (PLAN-fea-27/29); the stage's plans are reused only on
                # the first planning (a restart re-plans: a tied restage, a re-aim, the rules' own plan)
                plan, said = await asyncio.to_thread(size_choice, state, record, surface, diag_m, levers=levers,
                                                     ceiling_s=ceiling_for(run), ai=ai,
                                                     kept=stage_plans if n0 == 0 else None, key=plans_key,
                                                     target=target, sizes=sizes or None, correction=correction)
                if said:
                    _cite(job_id, [said])
                    # said in the plan's own words too: the result screen and the report show them
                    plan["words"] = [*(plan.get("words") or []), said["words"]]
                    plan["size_choice"] = said["inputs"] | {"value": said["value"]}
                plan["part_sizes"] = part_sizes
                plan["places"] = _places(state, plan)
                if finer:
                    plan["finer"] = finer            # PLAN-fea-36: what came of each place asked finer
                if asked.get("status") != "none":
                    plan["requirements"] = asked
                if by_choice_failed:
                    plan["by_choice_failed"] = by_choice_failed
                plan = _restate(record, plan)
                plan = PK.held_reach(ws, plan)            # NOTE-36: a fine zone holds the size asked only so deep
                if plan.get("ask"):
                    # RUN-18: EVEN THE COARSEST VALID PLAN IS PAST THE SIZE BUILT WITHOUT ASKING - never a silent huge
                    # run: stopped before meshing, with the question (a count or sizes typed answer it)
                    write_plan(ws, plan)
                    _cite(job_id, [{"stage": "fea_plan", "decided": "ask first", "value": plan["ask"]["elements"],
                                    "rule": "RUN-18", "inputs": {"limit": plan["ask"]["limit"]},
                                    "words": plan["ask"]["words"]}])
                    _refuse(ws, cause=FailureCause.NOT_BUILT.value, text=plan["ask"]["words"],
                            ask=plan["ask"]["words"], elements=plan["ask"]["elements"], limit=plan["ask"]["limit"])
                    await run.fence("deliver builder outcome")
                    outcome = run.outcome(produced_deliverable=False, failure_marker=BUILD_FAILED)
                    return False, BUILD_FAILED, outcome
                chosen = {"limit": plan["limit"], "zone_floor_m": plan.get("zone_floor_m"),
                          "zone_floors": plan.get("zone_floors_m"), "coarsened": plan.get("coarsened"),
                          # PLAN-fea-27: every later pass keeps the factor the user's count gave
                          "scale": plan.get("scale"), "beyond": plan.get("beyond"), "target": plan.get("target"),
                          "sizes": sizes or None, "by_choice_failed": by_choice_failed,
                          "target_missed": plan.get("target_missed"), "target_unread": plan.get("target_unread"),
                          "held": plan.get("held")}
                first_plan = plan
                # PLAN-fea-27: what was done with the count the notes named, for the result's line (and the design's)
                tell_count(ws, P.target_remark(plan))
                # every later pass plans with the decision the first one kept (refinements left out
                # when they would not fit stay out)
                if plan.get("ai"):
                    ai = {k: v for k, v in plan["ai"].items() if k != "applied"}
            else:
                floor_m = chosen["zone_floor_m"]
                if L.coarse_factor(levers) < 1.0:
                    # LAD-fea-4: the built mesh was over the limit - the finest zones coarser, from the
                    # floor already in force (or the finest zone), never past their validity minimums
                    sized = first_plan.get("zones") if chosen.get("scale") else P.zones(record)
                    start = floor_m or min([float(z["size_m"]) for z in sized or []] or [diag_m / P.MIN_DIVISIONS])
                    floor_m = start / L.coarse_factor(levers)
                plan = await asyncio.to_thread(make_plan, record, surface, diag_m, levers=levers,
                                               limit=int(chosen["limit"]["elements"]), zone_floor_m=floor_m, ai=ai,
                                               zone_floors=chosen.get("zone_floors"), scale=chosen.get("scale"),
                                               beyond=chosen.get("beyond"), sizes=chosen.get("sizes"))
                plan["limit"] = chosen["limit"]
                plan["part_sizes"] = part_sizes
                plan["places"] = _places(state, plan)
                if finer:
                    plan["finer"] = finer
                if asked.get("status") != "none":
                    plan["requirements"] = asked
                if chosen.get("by_choice_failed"):
                    plan["by_choice_failed"] = chosen["by_choice_failed"]
                for key in ("target", "target_missed", "target_unread", "held"):
                    if chosen.get(key):
                        plan[key] = chosen[key]
                if chosen.get("coarsened"):
                    plan["coarsened"] = chosen["coarsened"]
                    plan["fits"] = True
                plan = _restate(record, plan)
                plan = PK.held_reach(ws, plan)            # NOTE-36: a fine zone holds the size asked only so deep
            if n == n0 + 1:
                _cite(job_id, plan["decisions"])
            if kept is not None:
                # LAD-fea-11: only the parts that failed are meshed; the rest as the pass before kept them
                plan["mesh"] = {**(plan.get("mesh") or {}), "keep": kept}
            else:
                _drop_kept(ws)
            write_plan(ws, plan)
            run.note_authoring()
            if n == 1 and (FLR.enabled() or FLR.always_local(FLR.local_asks(state))) and FLR.local_asks(state):
                # VER-mark24 (FEA_LOCAL_REWORK=on): a change asked at marks is made THERE on the delivered mesh, every
                # other element as it was; nothing made locally re-meshes the part as before
                _clear_outputs(ws)
                done = await asyncio.to_thread(FLR.rework, ws, state, plan)
                if done:
                    return await _deliver_local(ws, record, done, job_id=job_id, run=run, state=state)
                whole = FLR.whole_said(ws)
                if whole:
                    # VER-mark27: the area asked is most of the part - the whole part is re-meshed, said so
                    _cite(job_id, [{"stage": "fea_local", "decided": "whole part re-meshed", "value": None,
                                    "rule": FLR.RULE_WHOLE, "words": whole}])
            _clear_outputs(ws)
            note_native_pass(ws, n)
            note_native_payload(ws, [p for p in PAYLOAD if (ws / p).exists()])
            # WHERE IT RUNS (RUN-1..3): the Cloud Run mesh job when the plan fits it, else a VM sized to
            # fit - decided now, from the memory model, so a big plan never wastes a first run
            from meshpipeline.contracts import mesh_machine as MM
            process_gib, files_gib = memory_need(float((plan.get("estimate") or {}).get("elements") or 0))
            machine = MM.choose(process_gib=process_gib, workspace_gib=files_gib, why="memory model")
            _cite(job_id, [{"stage": "fea_machine", "decided": machine["where"], "value": machine["machine"],
                            "rule": "RUN-2" if machine.get("over_ceiling") else "RUN-1", "inputs": {k: machine[k] for k in ("need_gib", "process_gib",
                                                                                 "workspace_gib", "memory_gib")}
                            | {"pass": n}, "words": machine["words"]}])
            # RUN-5: AND BY TIME - a plan planned to pass the Cloud Run job's wall runs on a VM from the
            # start, so it is never stopped by a limit it would only meet because of where it ran; RUN-10: AND FOR
            # SPEED - a big plan runs on more cores (mesh_machine.SPEED_ELEMENTS / SPEED_MACHINE_NAME)
            planned_n = float((plan.get("estimate") or {}).get("elements") or 0)
            timed = MM.for_time(machine, planned_s=planned_seconds(plan, rate), wall_s=ceiling_for(run),
                                elements=planned_n)
            if timed is not machine:
                machine = timed
                _cite(job_id, [{"stage": "fea_machine", "decided": "gce", "value": machine["machine"],
                                "rule": "RUN-10" if machine.get("why") == "speed" else "RUN-5",
                                "inputs": {"pass": n, "planned_s": planned_seconds(plan, rate),
                                           "wall_s": ceiling_for(run), "elements": int(planned_n),
                                           "cpus": MM.cpus_of(machine)},
                                "words": machine["words"]}])
            MM.write(ws, machine)
            # PLAN-fea-13 / LAD-fea-15: watched for progress, and given the time its estimate allows (BUDGET_FACTOR
            # times its planned time, at least BUDGET_FLOOR_S, at most the machine's wall)
            work = pass_work(plan, rate=rate, cls=cls, machine=machine)
            _cite(job_id, [{"stage": "fea_time", "decided": "watchdog", "value": work["stall_window_s"],
                            "rule": "PLAN-fea-13",
                            "inputs": {k: work[k] for k in ("amount", "rate", "class", "planned_s", "ceiling_s",
                                                             "stall_window_s")} | {"pass": n},
                            "words": (f"Pass {n}: about {int(work['amount'] or 0):,} elements. It is stopped if it makes "
                                      f"no progress for {work['stall_window_s'] // 60} minutes, or after "
                                      f"{work['ceiling_s'] // 60} minutes"
                                      + (" - the time its size allows; past that the next way to mesh it is tried."
                                         if work.get("budget") else ", the hard limit of the machine."))}])
            await run.fence("start native mesh")
            # THE LIVE LINE (contracts/narration): what was decided and why, where it runs, and the
            # mesher's own stages as it reports them. This path used to say nothing here, so a run
            # meshing for an hour on a VM still read "Planning the mesh..." on the page.
            await _narrate_pass(publish, n=n, first=n == n0 + 1, plan=plan, levers=levers,
                                machine=machine, budget_s=int(work["ceiling_s"]), job_id=job_id, ws=ws,
                                reason=str((passes[-1] if passes else {}).get("retry_reason") or ""),
                                of=n0 + L.MAX_PASSES)
            native_t0 = time.monotonic()
            runs_here = 0
            while True:
                runs_here += 1
                note_budget(ws, work)
                result = await _relayed_mesh(publish, ws, seq=n * 10 + runs_here,
                                             timeout=work.get("wall_s") or work["ceiling_s"],
                                             of=int((plan.get("estimate") or {}).get("elements") or 0) or None)
                machine = _fell_back(ws, job_id, n, machine, result)
                if _out_of_memory(result):
                    # RUN-3: OUT OF MEMORY -> THE SAME PLAN ONE MACHINE UP (no lever, no coarsening, no
                    # re-plan), sized from the peak seen when there is one, up to the largest machine
                    moved, rule, decided = MM.step_up(machine, measured_gib=_peak_gib(result)), "RUN-3", "step up"
                elif result.get("timed_out") and not result.get("stalled") and not result.get("budget_spent"):
                    # RUN-5: STILL WORKING AT THE CLOUD RUN WALL -> THE SAME PLAN ON A VM, which has no
                    # wall (nothing coarsened, no lever); on a VM already there is nowhere to move. A pass
                    # stopped by its own budget (LAD-fea-15) is not moved: it would only grind on elsewhere
                    moved, rule, decided = MM.off_the_wall(machine), "RUN-5", "off the wall"
                else:
                    break
                if moved is None:
                    break
                machine = moved
                MM.write(ws, machine)
                work = pass_work(plan, rate=rate, cls=cls, machine=machine)
                _cite(job_id, [{"stage": "fea_machine", "decided": decided, "value": machine["machine"],
                                "rule": rule, "inputs": {"pass": n, "from": machine.get("stepped_from"),
                                                         "need_gib": machine["need_gib"]},
                                "words": machine["words"]}])
                _clear_outputs(ws)
            native_s = round(time.monotonic() - native_t0, 1)
            measured = memory_measured(result, plan)
            if measured:
                # PLAN-fea-16: THE MARGIN IS LEARNED FROM MEASURED PEAKS - every pass records its mesher's peak per
                # element against the model's, the evidence the cautious margin is revisited on (Areen, 28 Oct)
                _cite(job_id, [{"stage": "fea_machine", "decided": "memory measured", "value": measured["peak_gib"],
                                "rule": "PLAN-fea-16", "inputs": {"pass": n, **measured},
                                "words": (f"The mesher's peak was {measured['peak_gib']:.1f} GiB, "
                                          f"{measured['bytes_per_element']:,.0f} bytes an element "
                                          f"(the model plans {BYTES_PER_ELEMENT:,.0f}, with {MEMORY_MARGIN:g} times "
                                          "to spare).")}])
            await run.fence("accept native mesh output")
            if not_run(result):
                # RUN-4: OUR SIDE NEVER RAN THIS PASS (its machine could not be started, its result never
                # came back): not the part's verdict - no lever, no smaller plan; the attempt ends as ours
                run.note_native_run(produced_usable_mesh=False)
                unrun = {"pass": n, "error": _rung_error(result), "machine": machine.get("machine"),
                         "where": machine.get("where")}
                passes.append({**L.pass_facts(n, result.get("rc"), {}, plan), "native_s": native_s, "not_run": True,
                               "ran_on": {k: machine.get(k) for k in ("where", "machine", "memory_gib", "why")}})
                _cite(job_id, [{"stage": "fea_machine", "decided": "not run", "value": machine.get("where"),
                                "rule": "RUN-4", "inputs": unrun, "words": not_run_words(unrun).capitalize() + "."}])
                break
            # LAD-fea-15: THE PASS'S OWN BUDGET RAN OUT (the time its estimate allows, not the machine's wall):
            # the part's slowness, not ours - the pass is a fill that failed, and the ladder goes on (a surface
            # stage that ran over: LAD-fea-8 first; then the other 3D algorithm; at the end the last rung)
            spent = bool(result.get("budget_spent"))
            stuck_on = (L.stalled_surface(str(result.get("log_tail") or ""))
                        if result.get("stalled") or spent else None)
            stall_lever = L.surface_stall_lever(stuck_on, levers, n=n) if stuck_on is not None else None
            if spent:
                _cite(job_id, [{"stage": "fea_time", "decided": "budget spent", "value": work["ceiling_s"],
                                "rule": "LAD-fea-15", "inputs": {"pass": n, "planned_s": work.get("planned_s"),
                                                                 "budget_s": work["ceiling_s"], "surface": stuck_on},
                                "words": budget_words(work, n, stuck_on)}])
            if result.get("timed_out") and stall_lever is not None:
                # LAD-fea-8: A SURFACE STAGE THAT STALLED is the part's, not ours - gmsh's own switch to
                # MeshAdapt on one face ran past the watchdog - so the next pass meshes the surfaces without it
                run.note_native_run(produced_usable_mesh=False)
                passes.append({**L.pass_facts(n, result.get("rc"), {}, plan, log=str(result.get("log_tail") or "")),
                               "native_s": native_s, "stalled_surface": stuck_on,
                               "ran_on": {k: machine.get(k) for k in ("where", "machine", "memory_gib", "why")}})
                _cite(job_id, [{"stage": "fea_ladder", "decided": "lever", "value": stall_lever["lever"],
                                "rule": stall_lever["lever"], "inputs": stall_lever["inputs"],
                                "words": stall_lever["words"]}])
                levers.append(stall_lever)
                continue
            if result.get("spinning"):
                # LAD-fea-14: A 3D REFINEMENT THAT SPINS is the part's, not ours - gmsh kept inserting
                # points and rejecting nearly all of them - so the pass is a fill that failed: no mesh
                # came back, and the ladder goes on as after any failed fill (LAD-fea-2: Delaunay first next)
                from meshpipeline.engines.gmsh.gmsh_runner import spin_words
                refine = (result.get("watchdog") or {}).get("refine") or {}
                _cite(job_id, [{"stage": "fea_ladder", "decided": "spinning", "value": refine.get("iterations"),
                                "rule": "LAD-fea-14", "inputs": {"pass": n, **refine},
                                "words": (spin_words((refine.get("iterations"), refine.get("kept"),
                                                      refine.get("rejected"))).capitalize()
                                          + f", so pass {n} was stopped as a fill that failed.")}])
            elif spent:
                # LAD-fea-15: read on as a fill that failed (no mesh came back): the ladder's levers, then the rung
                pass
            elif result.get("timed_out"):
                # A GUARD TRIP is our infrastructure, never the part's: it pulls no lever and changes no
                # plan. The attempt ends here; the run's own retry takes it again (D3: replayed once)
                run.note_native_run(produced_usable_mesh=False)
                tripped = {**work, "pass": n, "stalled": bool(result.get("stalled")),
                           "watchdog": result.get("watchdog") or {}}
                _cite(job_id, [{"stage": "fea_time", "decided": "stalled" if tripped["stalled"] else "ceiling",
                                "value": (tripped["watchdog"] or {}).get("seconds"), "rule": "PLAN-fea-13",
                                "inputs": {"pass": n, **(tripped["watchdog"] or {})},
                                "words": watchdog_words(tripped).capitalize() + "."}])
                break
            if result.get("too_big_for_worker"):
                # BUILT, BUT TOO BIG FOR THIS WORKER'S DISK (adapters/mesh_execution/cloud_run_client.
                # worker_room): ours, never the part's - no lever, no smaller plan; the result is kept
                run.note_native_run(produced_usable_mesh=False)
                too_big = {**result["too_big_for_worker"], "pass": n}
                break
            q = _read_quality(ws) if result.get("rc") in (0, 4) else {}
            made = bool(q) and BF.present(ws, "mesh.inp")
            run.note_native_run(produced_usable_mesh=made and result.get("rc") == 0)
            # LAD-fea-7: killed by the job's memory limit (the kernel's SIGKILL on the mesher)
            killed = _killed(result)
            passes.append({**L.pass_facts(n, result.get("rc"), q, plan, log=str(result.get("log_tail") or ""),
                                          killed=killed), "native_s": native_s,
                           # RUN-4: where it ran, and why
                           "ran_on": {k: machine.get(k) for k in ("where", "machine", "memory_gib", "why")}})
            if not passes[-1].get("valid"):
                # LAD-fea-8 riding along: the faces gmsh switched to MeshAdapt by itself in this failed pass
                try:
                    switched = L.switched_surfaces((ws / "gmshfea.log").read_text(errors="replace"))
                except OSError:
                    switched = []
                if switched:
                    passes[-1]["switched"] = switched
            elif passes[-1].get("mended"):
                # LAD-fea-19: mended in place, not thrown away - one line under the attempt's steps
                await _N.amended(publish, passes[-1]["mended"], op_id=f"fea:mended:{n}")
            _keep_pass_log(ws, n)
            if made:
                _keep_pass(ws, n)
            else:
                # WHERE IT FAILED, as the adapter wrote it beside the mesh (never lost under a traceback)
                said = _read_failure(ws)
                if said:
                    passes[-1]["bad_faces"] = passes[-1].get("bad_faces") or said.get("bad_faces") or []
                    passes[-1]["bad_surfaces"] = passes[-1].get("bad_surfaces") or said.get("bad_surfaces") or []
                # LAD-fea-11: the parts this pass did fill are kept for the passes after it
                kept = _kept_after(ws, n, job_id) or kept
            if ((record.get("assembly_plan") or {}).get("mode") == "bonded" and not passes[-1].get("valid")
                    and (_fused_fill_failed(result, passes[-1]) if not made else _fused_joints_invalid(q))):
                # PLAN-fea-17 AT ONCE: the fill could not build the FUSED bonded parts (a volume left
                # empty, or the fused boundary crossing itself where parts pass into each other) - no
                # other 3D algorithm fixes the geometry, so the parts go straight to being meshed apart
                # and tied (fc_computer_desk: "BRep contains more volumes than there really are";
                # fc_folding_chair, 24 Oct: "PLC Error: A segment and a facet intersect", then 67 min
                # of passes that could only fail the same way)
                _cite(job_id, [{"stage": "fea_ladder", "decided": "tie now", "value": "fused fill failed",
                                "rule": "PLAN-fea-17", "inputs": {"pass": n},
                                "words": "The fused parts could not be filled as one, so the parts are tied now."}])
                break
            k_built = reaim_factor(plan, passes[-1]) if correction is None else None
            if k_built is not None:
                # PLAN-fea-31: the mesh is valid but its count is off what the user asked by more than REAIM_SHARE -
                # the plan is solved again with the measured built-over-planned, and built again (once)
                passes[-1]["off_count"] = True
                correction, reaim = k_built, True
                _cite(job_id, [{"stage": "fea_plan", "decided": "re-aimed on the built count", "value": round(k_built, 4),
                                "rule": "PLAN-fea-31",
                                "inputs": {"asked": (plan.get("target") or {}).get("asked"), "pass": n,
                                           "planned": plan["estimate"]["elements"], "built": passes[-1]["cells"]},
                                "words": (f"Pass {n} built {passes[-1]['cells']:,} elements where about "
                                          f"{plan['estimate']['elements']:,} were planned, off the count you asked for; "
                                          "the plan is solved again with that measured and built again.")}])
                break
            from meshpipeline.engines.fea_requirements import refit_cap
            refit = (refit_cap(chosen.get("sizes"), passes[-1].get("longest_mm"))
                     if passes[-1].get("valid") and passes[-1].get("over_cap") and not cap_refit else None)
            if refit is not None:
                # FEAREQ-new1: THE LONGEST EDGE TYPED IS A HARD CAP, checked on the BUILT mesh - a valid pass with an
                # edge over it is built once more with its sizes cut by the measured overshoot
                cap_refit, sizes, reaim = True, refit, True
                _cite(job_id, [{"stage": "fea_plan", "decided": "rebuilt under the longest edge asked",
                                "value": max(float(v.get("refit") or 0.0) for v in refit.values()), "rule": "FEAREQ-new1",
                                "inputs": {"pass": n, "over": passes[-1]["over_cap"],
                                           "longest_mm": passes[-1]["longest_mm"]},
                                "words": (f"Pass {n} built {passes[-1]['over_cap']:,} elements with an edge over the "
                                          f"longest you asked for (the longest {float(passes[-1]['longest_mm']):.3g} mm), "
                                          "so it is built again with smaller elements.")}])
                break
            found = crossing_located(record, state) if not passes[-1].get("built") else None
            if found and not passes[-1].get("out_of_memory") and L.lever_options(passes[-1], levers, plan):
                # LAD-fea-16: A FILL THAT FAILED ON A PART WHOSE CAD FACES CROSS - located before meshing - is not
                # sent round gmsh's algorithm swaps (job bc3d4271, 1 Nov: 29 minutes, then every face on MeshAdapt);
                # the ladder ends here and the last rung meshes it (LAD-fea-9; a bonded assembly is tied first)
                crossing_found = found
                _cite(job_id, [{"stage": "fea_ladder", "decided": "crossing faces", "value": "last rung",
                                "rule": "LAD-fea-16", "inputs": {"pass": n, **found},
                                "words": crossing_words(found, n)}])
                break
            # AI-fea-8: the AI may pick among the levers this failure allows; the ladder's own first else
            lever, picked = await FA.choose_lever(L.lever_options(passes[-1], levers, plan), passes[-1], ai=ai,
                                                  state=state or {}, job_id=job_id, run=run,
                                                  wait_s=ai_wait_s(run))
            if picked:
                from meshpipeline.contracts.decision_record import SOURCE_AI_LEVER

                _cite(job_id, [{"stage": "fea_ai", "decided": "lever choice", "value": picked.get("picked"),
                                "rule": "AI-fea-8", "inputs": picked,
                                "source": SOURCE_AI_LEVER if picked.get("status") == "used" else "rule",
                                "words": (f"The AI picked {picked.get('picked')}: {picked.get('reason')}"
                                          if picked.get("status") == "used" else
                                          f"The AI's lever was not used ({picked.get('note')}); the ladder's own.")}])
            if lever is None:
                if passes[-1].get("out_of_memory"):
                    _cite(job_id, [{"stage": "fea_ladder", "decided": "no lever", "value": "out of memory",
                                    "rule": "LAD-fea-7", "inputs": {"pass": n, "estimate": passes[-1].get("estimate"),
                                                                    "machine": machine.get("machine")},
                                    "words": ("The mesher ran out of memory on the largest machine allowed; no lever "
                                              "builds this plan in less, so no retry.")}])
                break
            _cite(job_id, [{"stage": "fea_ladder", "decided": "lever", "value": lever["lever"], "rule": lever["lever"],
                            "inputs": lever.get("inputs") or {}, "words": lever["words"]}])
            levers.append(lever)

        if (tripped is None and too_big is None and unrun is None and passes and not any(f["valid"] for f in passes)
                and not passes[-1].get("out_of_memory")
                and (record.get("assembly_plan") or {}).get("mode") == "bonded"):
            # PLAN-fea-17: A BONDED ASSEMBLY THE MESHER COULD NOT BUILD AS ONE (the fused parts left
            # slivers it cannot fill): the parts are meshed apart and tied where they meet - still
            # bonded, never a stop. Not after a memory kill: that ends the attempt (LAD-fea-7)
            record = await asyncio.to_thread(restage_tied, ws, record)
            kept = None
            _drop_kept(ws)
            _cite(job_id, [{"stage": "fea_ladder", "decided": "tied", "value": "tie", "rule": "PLAN-fea-17",
                            "inputs": {"passes": len(passes)},
                            "words": ("No pass built the bonded parts as one mesh, so each part is meshed on its "
                                      "own and tied where they meet.")}])
            n0, levers = len(passes), []
            continue
        if reaim:
            reaim = False
            n0, levers = len(passes), []
            continue
        oom_bigger = bool(passes and passes[-1].get("out_of_memory")
                          and (sizes or int((first_plan.get("target") or {}).get("rules_elements") or 0)
                               >= int((first_plan.get("estimate") or {}).get("elements") or 0)))
        if (tripped is None and too_big is None and unrun is None and passes and first_plan
                and not any(f["valid"] for f in passes) and not by_choice_failed and not oom_bigger
                and crossing_found is None and (sizes or L.by_choice(first_plan))):
            # PLAN-fea-29/30: THE USER'S CHOICES NEVER FAIL THE RUN. No pass built a valid mesh of the plan their
            # count or sizes made: the rules' own plan is meshed instead, and said. Not when the fill failed on CAD faces
            # found crossing (LAD-fea-16): that is the part's geometry, not the user's choice, and goes to the last rung
            by_choice_failed = ("sizes" if sizes else "count")
            _cite(job_id, [{"stage": "fea_ladder", "decided": "the rules' own plan", "value": by_choice_failed,
                            "rule": "PLAN-fea-30", "inputs": {"passes": len(passes)},
                            "words": ("No pass built a valid mesh of the plan your " + ("sizes" if sizes else "element count")
                                      + " made, so the rules' own plan is meshed instead.")}])
            target, sizes = None, {}
            if finer:
                # PLAN-fea-36: a place asked finer is no longer sized as told - its line goes with the plan
                from meshpipeline.contracts.user_notes import drop_remark as _drop_finer
                for r in finer:
                    _drop_finer(ws, by=f"fea_finer:{r['id']}")
                finer = []
            n0, levers = len(passes), []
            continue
        break

    if (tripped is None and too_big is None and unrun is None and passes and first_plan
            and not any(f["valid"] for f in passes) and not passes[-1].get("out_of_memory")):
        # LAD-fea-9, THE LAST RUNG: every gmsh option is spent (Delaunay, HXT, MeshAdapt on the surfaces
        # that failed, and for an assembly the tie) and no pass is valid - fTetWild meshes the part(s)
        # still without one, the other parts as the tie meshed them. Never for our infrastructure (a
        # guard trip, a worker too small) or a plan out of memory on the largest machine (LAD-fea-7)
        record, ran = await _last_rung(ws, record, diag_m, first_plan, passes, job_id=job_id, run=run,
                                       publish=publish, crossing=crossing_found, kept=kept)
        passes.extend(ran)
        if ran and ran[-1].get("not_run") and not any(f["valid"] for f in ran):
            last = ran[-1]
            unrun = {"pass": last["pass"], "error": last.get("rung_error"),
                     "machine": (last.get("ran_on") or {}).get("machine"), "where": (last.get("ran_on") or {}).get("where")}
            _cite(job_id, [{"stage": "fea_machine", "decided": "not run", "value": unrun["where"], "rule": "RUN-4",
                            "inputs": unrun, "words": not_run_words(unrun).capitalize() + "."}])
    if unrun is not None and not any(f["valid"] for f in passes):
        (ws / "fea_passes.json").write_text(json.dumps({"passes": passes, "delivered": None, "levers": levers,
                                                        "not_run": unrun}, indent=1))
        logger.error("fea driver: %s - job_id=%s", not_run_words(unrun), job_id)
        # told as OURS (run_infrastructure: the run may be taken again), never as the part's geometry
        _refuse(ws, cause=FailureCause.RUN_INFRASTRUCTURE.value, gate=NOT_RUN_GATE, text=not_run_words(unrun),
                deterministic=False, ours=True, not_run=unrun)
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, exhausted=False, failure_marker=NOT_RUN)
        return False, NOT_RUN, outcome
    if too_big is not None and not any(f["valid"] for f in passes):
        (ws / "fea_passes.json").write_text(json.dumps({"passes": passes, "delivered": None, "levers": levers,
                                                        "too_big_for_worker": too_big}, indent=1))
        _refuse(ws, cause=FailureCause.RUN_INFRASTRUCTURE.value, gate=GUARD_GATE,
                text=(f"the mesh was built, but collecting it needs about {too_big['need_bytes'] / 1e9:.1f} GB "
                      f"and this worker has {too_big['free_bytes'] / 1e9:.1f} GB free"),
                deterministic=False, ours=True, result_uncollected=True, too_big_for_worker=too_big)
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, exhausted=False, failure_marker=TOO_BIG)
        return False, TOO_BIG, outcome
    if tripped is not None and not any(f["valid"] for f in passes):
        (ws / "fea_passes.json").write_text(json.dumps({"passes": passes, "delivered": None, "levers": levers,
                                                        "guard_trip": tripped}, indent=1))
        logger.warning("fea driver: %s - job_id=%s", watchdog_words(tripped), job_id)
        # told as OURS (run_infrastructure: the run may be taken again), never as the part's detail
        # level. REBASE NOTE (#259): becomes determinism.note_guard_trip, which the graph replays once
        _refuse(ws, cause=FailureCause.RUN_INFRASTRUCTURE.value, gate=GUARD_GATE, text=watchdog_words(tripped),
                deterministic=False, ours=True, guard_trip=tripped)
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, exhausted=False, failure_marker=GUARD_TRIP)
        return False, GUARD_TRIP, outcome
    TIMES.log(ws, "delivering", "checking and delivering the mesh")
    closer_of_reaimed(passes, (first_plan.get("target") or {}).get("asked"))
    best, rule = L.best_pass(passes)
    _cite(job_id, [{"stage": "fea_ladder", "decided": "delivered pass", "value": best, "rule": "LAD-fea-5",
                    "inputs": {"passes": passes, "deciding": rule},
                    "words": (f"Pass {best} of {len(passes)} delivered." if best else "No pass built a valid mesh.")}])
    ok = best is not None
    if best is not None:
        best = _deliver_pass(ws, best, passes, job_id)
        _cite(job_id, open_pairs_decision(ws))
        built_remark(ws, record)
        # VER-any4: each thing the change's words set in the model, said with what was built
        from meshpipeline.application import change_spec as _CS
        _CS.tell(ws, state)
    (ws / "fea_passes.json").write_text(json.dumps({"passes": passes, "delivered": best, "levers": levers}, indent=1))
    if not ok and passes:
        # THE LADDER RAN OUT on a mesh it built: every pass this plan allows was tried, so the same
        # part at the same level builds the same mesh again. Said as the FEA's own outcome; the
        # executor still judges the mesh on disk, and this record tells the retry policy (and the
        # user's sentence) that another attempt on this engine cannot change it (job ab20566f
        # spent a second identical 14-minute attempt)
        defect = defect_at_failure(record, passes)
        if defect is not None:
            # MESH-2: THE MESH FAILED WHERE A CHECK FLAGGED THE CAD - the one case the user is told the
            # part needs CAD repair, with the faces named (detect only: nothing was healed)
            _cite(job_id, [{"stage": "fea_ladder", "decided": "cad defect", "value": defect["faces"],
                            "rule": "MESH-2", "inputs": defect,
                            "words": "The mesh failed at the faces a check had flagged: the CAD needs repair there."}])
            _refuse(ws, cause=FailureCause.MESH_QUALITY.value, gate=CAD_DEFECT_GATE,
                    text=f"the mesh failed at {', '.join(defect['faces'][:6])}, where the geometry check flagged a "
                         "possible CAD defect", cad_defect=defect, **ladder_facts(ws, passes, levers))
        else:
            _refuse(ws, cause=FailureCause.MESH_QUALITY.value, gate=QUALITY_GATE,
                    text=ladder_words(passes, levers), **ladder_facts(ws, passes, levers))
    # RUN-11: the run's times into its record (fea_times.json, read into the result and the report), and one line in
    # the closing message when one step took most of the run
    run_times = TIMES.write(ws)
    if ok and TIMES.most_words(run_times):
        from meshpipeline.contracts.user_notes import record_remark
        record_remark(ws, TIMES.most_words(run_times), by="fea_times")
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=ok, exhausted=not ok, failure_marker="" if ok else BUILD_FAILED)
    return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome


def applies(state) -> bool:
    """Whether this run is the FEA driver's: a structural purpose, a 3D solid, and no face the user
    named with a role (version 1 names every face Face_k for the user's own solver; a named
    support or load still goes through the builder loop, which maps the words onto faces). A 2D
    plane-stress case keeps the builder loop."""
    s = state or {}
    if str(s.get("purpose") or "").strip() != "structural":
        return False
    if str(s.get("dimensionality") or "").strip().upper() == "2D" and mesh_as_of(s) != "shell":
        # (a shell asked for in words like "2D elements" is still this driver's: SHSTAGE-1)
        return False
    return not any(isinstance(p, dict) and str(p.get("name") or "").strip() for p in s.get("intake_patches") or [])


def driver_for(state):
    """engines/gmsh/spec's run driver (EngineSpec.build_driver_for), or None. A solid (not a shell or shell + solid)
    is meshed by the AI mesh engineer (engines/fea_engineer); this driver keeps the shell and shell + solid routes."""
    if not applies(state):
        return None
    from meshpipeline.engines import fea_engineer as FE
    return FE.drive if mesh_as_of(state) == "solid" else drive


__all__ = ["SOLID_INSTEAD", "solid_instead", "solid_instead_words", "rate_on", "FILL_RATE_CPUS", "WHOLE_RUN_SPEEDUP", "speedup_on", "shell_run_limits", "shell_env", "FEA_USUAL_FILL_RATES", "kept_plans", "memory_measured", "size_choice", "MIXED_GATE", "SHELL_RUN_LIMIT_S", "mesh_as_of", "tell_mesh_as", "shell_pass", "connection_of", "element_target", "target_plan", "prepare_assembly", "restage_tied", "BYTES_PER_ELEMENT", "MESH_JOB_MEMORY_GIB", "limit_facts", "memory_elements", "FILL_RATES", "FLOOR_STEPS", "WORKSPACE_BYTES_PER_ELEMENT", "memory_need", "MESH_JOB_LIMIT_S", "VM_CEILING_S", "attempt_left_s", "ceiling_for", "planned_seconds", "choose_plan",
           "complexity", "element_limit", "fill_rate", "watchdog_words", "BUILD_FAILED", "GUARD_TRIP", "NO_SOURCE", "QUALITY_GATE", "applies", "drive",
           "driver_for", "SOLIDIFY_LIMIT_S", "SOLIDIFY_RULE", "solidify_unfinished_words",
           "NOT_RUN", "NOT_RUN_GATE", "not_run", "not_run_words", "ladder_facts", "ladder_words", "make_plan", "measure_staged", "planned_work", "write_plan"]
