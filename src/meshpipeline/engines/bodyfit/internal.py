# Responsibility: Run the CAD-fitted route on an INTERNAL flow for one Builder attempt, with no model in the loop: stage the fluid the product's way, build it as one closed CAD solid, plan its cells and layers from the measured passages, run the native mesh - or step aside in plain words so the standard meshers run.
# Owns: the internal attempt's order (staging, fluid solid, plan, mesh), its step-aside sentence and marker, bodyfit_staging.json and the internal bodyfit_spec.json.
# Boundaries: deterministic; the openings are the shared staging's (cad/internal_surface, engines/port_binding), the solid fluid_solid.py's, the sizing internal_plan.py's, the stack plan.py's, the mesh internal_run.py's (in the mesh image). Engine-local copies of what Netgen's staging does (no cross-bundle import).
# Collaborates with: engines/bodyfit/driver.py (hands an internal flow here), engines/bodyfit/fluid_solid.py, engines/bodyfit/internal_plan.py, engines/bodyfit/internal_run.py, engines/region_check.record_port_openings (the port-area gate's record).
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np

from meshpipeline.contracts import one_click as OC

if TYPE_CHECKING:
    from meshpipeline.agents.builder.driver_run import BuilderDriverRun
    from meshpipeline.contracts.event_stream import ExecutionEventPublisher

logger = logging.getLogger(__name__)

#: failure markers an internal attempt ends with
STEPPED_ASIDE = "bodyfit_stepped_aside"
STAGING_REFUSED = "bodyfit_staging_refused"
BUILD_FAILED = "bodyfit_build_failed"
STAGED_DIR = "_internal_stls"
FLUID_BOUNDARY = "fluid_boundary.stl"
STAGING_FACT = "bodyfit_staging.json"
OUTCOME_FILE = "bodyfit_outcome.json"
#: CFDREQ-909: the result's remark that says the wall was resolved where wall functions were accepted
SWITCH_REMARK = "bodyfit_wall_switch"
#: INT-tmp44: the result's remark that says which clearances were closed over or left under-resolved
CLEARANCE_REMARK = "bodyfit_clearances"
#: INS-50's planned-work bound: a part with more B-rep faces than this is not closed (threaded parts in the lab took
#: up to 30 minutes in MakerVolume); its process runs under its progress watch (INT-tmp48), no clock
MAX_FACES = 6000
#: what the remote mesher receives on an internal flow
PAYLOAD = ("bodyfit_spec.json", "bodyfit_cad.json", "bodyfit_fluid.json", "bodyfit_fluid.brep", "bodyfit_size.txt",
           "fluid_boundary.stl", "bodyfit_staging.json", "port_openings.json", "system", "request.txt",
           "patches_contract.txt", "engine_params.json", "flow_topology", "input_kind", "purpose", "input.stl",
           # INS-54 / CFDREQ-57: an inside-wrapped wall's part faces and its report
           "passage_wall.stl", "inside_wrap_report.json",
           # INT-tmp41: the fluid region's sanity record, read by the manifest for the verdict
           "bodyfit_region.json")
#: INT-tmp7: an internal step-aside's reason is the run's reason, not the empty case's "polyMesh is incomplete"
RULE_ASIDE_RECORD = "INT-tmp7"
#: INT-tmp15: a staging that failed, or a CAD fluid the CAD kernel could not build, is meshed as a triangle wall
#: (INT-tmp1) before the hex core steps aside or wraps
RULE_TRIANGLE_FALLBACK = "INT-tmp15"
#: INT-tmp16: spaces with no inlet and outlet of their own are told and left out, the fed ones meshed
RULE_SPACES_LEFT = "INT-tmp16"
#: INT-tmp27: THE INSIDE WRAP ARBITRATES a CAD fluid whose volume disagreed with the staged wall's: the CAD kernel's
#: solid (kept aside, fluid_solid.HELD_BREP) is meshed when the wrap's fluid is within KERNEL_WRAP_AGREE of it - two
#: builds from the part agree, the staged wall was the one in the wrong - or when the wrap built nothing
RULE_HELD_FLUID = "INT-tmp27"
KERNEL_WRAP_AGREE = (0.8, 1.25)
HELD_DIR = "_held_staging"
#: the files the staging writes (and the inside wrap writes over), kept while the wrap arbitrates
_STAGING_FILES = (STAGING_FACT, FLUID_BOUNDARY, "port_openings.json")
#: INT-tmp45: THE WAY FORWARD each place that ends the internal run says - one plain sentence and its one click
#: (contracts/one_click), kept in the stop's record, where the engine ladder makes it the run's one offer. The leak
#: question's is leak_close.LEAK_WAY; the delivered mesh's region problem's is region_sanity.REGION_WAY.
STOP_WAYS: dict[str, dict] = {
    # a marked opening the geometry refuses to bind (the staging's BindError)
    "openings": OC.way("and I will show your part again, so you can check where each opening is marked"),
    # the staging could not close the fluid in from the part's surface and its openings (InternalSurfaceError)
    "staging": OC.way("and I will show your part again to check its openings, or fix the part in your CAD and "
                      "upload it again"),
    # INS-54: no way leads from the inlet to an outlet inside the part (part_closed)
    "part_closed": OC.way("and I will show your part again; if a wall inside the part closes the way, open it in "
                          "your CAD and upload the part again", before="If an opening is marked in the wrong place"),
    # the staged wall's passages: an opening into nothing a mesh can fill
    "into_nothing": OC.way("and I will show your part again, so you can place that opening on a face the fluid "
                           "reaches"),
    # INT-tmp16: no separate space joins an inlet to an outlet
    "two_fluids": OC.way("and I will show your part again, so you can give each passage its own inlet and outlet"),
    # INT-tmp47: the staged fluid's point lies in the part's material
    "seed_in_metal": OC.way("and I will show your part again, so you can mark each opening where the flow goes in "
                            "and out"),
}
#: INT-tmp47: THE FLUID'S OWN POINT IS NEVER IN THE PART'S METAL. Before the plan, the staged fluid's interior point (the
#: staging's, or the inside wrap's inlet seed) is classified against the CAD solids (the kernel's classifier, within
#: SEED_METAL_TOL of the part's size) - or, for a triangle file, by its winding number about the part's own surface over
#: inside.SEED_METAL_WINDING. In metal, what would be meshed is the part, not the flow: the run says so in one sentence
#: with the one click back to the openings, and meshes nothing. A fact, never a clock. A fluid-domain upload is the
#: fluid itself and is not judged.
RULE_SEED_METAL = "INT-tmp47"
SEED_METAL_TOL = 1e-7
SEED_METAL_WORDS = ("Hex core stepped aside: the space it would mesh starts inside your part's metal, not where the "
                    "flow goes, so it would mesh the part itself.")


def seed_in_metal(ws: Path, rec: dict, state) -> list[float] | None:
    """INT-tmp47: the staged fluid's interior point (millimetres) when it lies inside the part's material, else None
    (also when it cannot be judged: no point, a fluid domain, no part to read)."""
    p = rec.get("interior_point")
    if not p or len(p) != 3 or rec.get("fluid_domain") or str((state or {}).get("input_kind") or "") == "fluid-domain":
        return None
    pt = np.asarray([float(v) for v in p], float)
    try:
        from meshpipeline.engines.bodyfit.staging import CAD_RECORD, read_cad_record
        if (Path(ws) / CAD_RECORD).exists():
            from OCP.Bnd import Bnd_Box
            from OCP.BRepBndLib import BRepBndLib
            from OCP.BRepClass3d import BRepClass3d_SolidClassifier
            from OCP.gp import gp_Pnt
            from OCP.TopAbs import TopAbs_IN

            from meshpipeline.engines.bodyfit import fluid_solid as FS
            cad = read_cad_record(ws)
            shape = FS.read_shape(Path(ws) / cad["file"], float(cad.get("to_metres") or 1.0))
            bb = Bnd_Box()
            BRepBndLib.Add_s(shape, bb)
            diag = float(np.linalg.norm(np.array(bb.CornerMax().Coord()) - np.array(bb.CornerMin().Coord())))
            for s in FS._explore(shape, "solid"):
                cl = BRepClass3d_SolidClassifier(s)
                cl.Perform(gp_Pnt(*[float(v) for v in pt]), SEED_METAL_TOL * (diag or 1.0))
                if cl.State() == TopAbs_IN:
                    return [round(float(v) * 1000.0, 3) for v in pt]
            return None
        skin = Path(ws) / "input.stl"
        if not skin.exists():
            return None
        from meshpipeline.cad.alpha_wrap.inside import material_test
        from meshpipeline.cad.stl_io import read_stl_triangles
        T = np.asarray(read_stl_triangles(skin), float).reshape(-1, 3, 3)
        if bool(material_test(T)(pt[None])[0]):
            return [round(float(v) * 1000.0, 3) for v in pt]
    except Exception:  # noqa: BLE001 - not judged: the run goes on as before
        logger.info("bodyfit internal (%s): the fluid's point was not judged", RULE_SEED_METAL, exc_info=True)
    return None
RULE_STOP_WAYS = OC.RULE


def hold_staging(ws: Path) -> Path:
    """INT-tmp27: the shared staging's files copied aside before the inside wrap writes over them."""
    import shutil
    d = Path(ws) / HELD_DIR
    shutil.rmtree(d, ignore_errors=True)
    d.mkdir(parents=True)
    for name in _STAGING_FILES:
        if (Path(ws) / name).is_file():
            shutil.copy2(Path(ws) / name, d / name)
    if (Path(ws) / STAGED_DIR).is_dir():
        shutil.copytree(Path(ws) / STAGED_DIR, d / STAGED_DIR)
    return d


def kernel_and_wrap_agree(kernel_m3, wrap_m3) -> bool:
    """INT-tmp27: the CAD kernel's fluid and the inside wrap's are the same space (volumes within KERNEL_WRAP_AGREE)."""
    try:
        k, w = float(kernel_m3 or 0.0), float(wrap_m3 or 0.0)
    except (TypeError, ValueError):
        return False
    return k > 0.0 and w > 0.0 and KERNEL_WRAP_AGREE[0] <= k / w <= KERNEL_WRAP_AGREE[1]


def spaces_count(fluid: dict) -> int:
    """INT-tmp27: how many separate passages a fluid record holds (its spaces, else its volumes, else one)."""
    try:
        return len(fluid.get("spaces") or []) or int(fluid.get("volumes") or 1)
    except (TypeError, ValueError):
        return 1


#: INT-tmp16 (where): the inlet's space under this share of the largest space's volume is a pocket, not the passage
SMALL_SPACE_SHARE = 0.05


def _cm3(v_m3: float) -> str:
    v = float(v_m3) * 1e6
    return f"{v:.2g}" if v < 10 else f"{v:,.0f}"


def inlet_space_where(spaces: list[dict], inlet: str) -> tuple[str, dict]:
    """INT-tmp16 (where): the space the inlet opens into, in one plain sentence - its volume and a point in it
    (millimetres) - and, when it is under SMALL_SPACE_SHARE of the largest space, that it is a small pocket the inlet
    may be marked on by mistake. ('', {}) when the spaces carry no volume (the wording stays as it was)."""
    import numpy as np
    try:
        vols = [float(sp.get("volume_m3") or 0.0) for sp in spaces]
    except (TypeError, ValueError):
        return "", {}
    k = next((i for i, sp in enumerate(spaces) if inlet in (sp.get("openings") or [])), None)
    if k is None or not vols[k] > 0.0:
        return "", {}
    facts: dict = {"inlet_space_cm3": round(vols[k] * 1e6, 4)}
    words = f"The space {inlet} opens into holds about {_cm3(vols[k])} cm3"
    pt = spaces[k].get("point")
    try:
        p = np.asarray(pt, float).reshape(3) * 1000.0
        if np.isfinite(p).all():
            facts["inlet_space_at_mm"] = [round(float(v), 1) for v in p]
            words += " near (" + ", ".join(f"{float(v):.0f}" for v in p) + ") mm"
    except (TypeError, ValueError):
        pass
    big = max(vols)
    if big > 0.0 and vols[k] < SMALL_SPACE_SHARE * big:
        facts["largest_space_cm3"] = round(big * 1e6, 4)
        words += (f", far less than the largest space inside your part ({_cm3(big)} cm3), so {inlet} may be marked "
                  "on a face that does not open into the passage")
    return words, facts


def unfed_spaces(fluid: dict, rec: dict) -> dict | None:
    """INT-tmp16 on the staged wall's and the inside wrap's passages (as fluid_solid does on the CAD kernel's spaces):
    the fluid is separate spaces and NONE holds an inlet and an outlet, so no flow passes and no mesh of it can be a
    flow case (each piece misses an inflow or an outflow). The step-aside's facts - the shared two_fluids words, its
    problem for the stage and the one click back to the openings - or None when a space is fed (INT-tmp16 meshes it)."""
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    spaces = [sp for sp in fluid.get("spaces") or [] if isinstance(sp, dict)]
    if len(spaces) < 2 or any(not isinstance(sp.get("openings"), list) for sp in spaces):
        return None                         # one space, or a space whose openings were not read: not judged
    roles = {str(k): str(v) for k, v in (rec.get("roles") or {}).items()}
    held = [sorted(str(n) for n in sp.get("openings") or []) for sp in spaces]
    if any({"inlet", "outlet"} <= {roles.get(n, "") for n in names} for names in held):
        return None
    inlets = sorted(n for n, r in roles.items() if r == "inlet")
    if not inlets:
        return None
    inlet = inlets[0]
    with_inlet = next((set(names) for names in held if inlet in names), {inlet})
    cut_off = sorted(n for n, r in roles.items() if r == "outlet" and n not in with_inlet)
    kw = {"inlet": inlet, "outlets": " or ".join(cut_off) or "the other openings", "n": len(spaces),
          "groups": "; ".join(" + ".join(names) or "no opening" for names in held)}
    why = FS.why_words("two_fluids", **kw)
    where, where_facts = inlet_space_where(spaces, inlet)
    words = FS.aside_words("two_fluids", **kw)
    problem_words = why[:1].upper() + why[1:] + "."
    if where:
        # INT-tmp16 (where): the space the inlet opens into, its size and place - the stage shows it, the user sees
        # at once whether the inlet is marked on the passage or on a pocket beside it
        words = f"{FS.ASIDE_LEAD}{why}. {where}. {FS.ASIDE_TAIL}"
        problem_words = f"{problem_words} {where}."
    return {"code": "two_fluids", "words": words,
            "problem": FS.problem_of("two_fluids", problem_words,
                                     {"inlet": inlet, "not_reached": cut_off, "spaces": held, **where_facts}),
            "choices": [dict(c) for c in STOP_WAYS["two_fluids"]["choices"]],
            OC.WAY_KEY: dict(STOP_WAYS["two_fluids"])}


def take_held(ws: Path, held: Path, kernel: dict, wrap_m3: float | None,
              wrap_rec: dict | None = None) -> tuple[dict, dict]:
    """INT-tmp27: the CAD kernel's held solid made the fluid (its record written ok, with what it was weighed
    against). The staging the run reads (the plan's wall points, the fidelity gate's reference) is the inside wrap's
    when it built one - the same space, within a wall cell of the CAD - its record no longer marked a wrapped wall;
    the staged wall the kernel disagreed with is never read again. With no wrap, the staging is put back as it was.
    (staging record, fluid record)."""
    import shutil

    from meshpipeline.engines.bodyfit import fluid_solid as FS
    ws = Path(ws)
    if wrap_rec is None:
        for name in _STAGING_FILES:
            if (held / name).is_file():
                shutil.copy2(held / name, ws / name)
        if (held / STAGED_DIR).is_dir():
            shutil.rmtree(ws / STAGED_DIR, ignore_errors=True)
            shutil.copytree(held / STAGED_DIR, ws / STAGED_DIR)
    else:
        rec = {k: v for k, v in wrap_rec.items() if k not in ("source", "passage_wall", "inside_wrap")}
        rec.update(source="cad_fluid", staged_by=RULE_HELD_FLUID, wall_bounds_fluid=True)
        (ws / STAGING_FACT).write_text(json.dumps(rec, indent=1, default=str))
    shutil.rmtree(held, ignore_errors=True)
    (ws / "passage_wall.stl").unlink(missing_ok=True)          # the wrap's, read only for a wrapped wall
    rep = ws / "inside_wrap_report.json"
    if rep.exists():
        rep.replace(ws / "inside_wrap_report_arbiter.json")    # kept as the record of the weighing
    (ws / FS.HELD_BREP).replace(ws / FS.BREP_FILE)
    fl = {k: v for k, v in kernel.items() if k not in ("code", "words", "rule_aside", "problem", "held_brep")}
    fl.update(ok=True, rule_held=RULE_HELD_FLUID, wrap_volume_m3=wrap_m3,
              notes=[*(kernel.get("notes") or []),
                     f"the staged wall's volume ({float(kernel.get('staged_volume_m3') or 0.0) * 1e6:.3g} cm3) disagreed; "
                     + (f"the inside wrap's ({float(wrap_m3) * 1e6:.3g} cm3) agrees with the CAD's own fluid "
                        f"({float(kernel.get('volume_m3') or 0.0) * 1e6:.3g} cm3), which is meshed"
                        if wrap_m3 else "the inside wrap built nothing, so the CAD's own fluid is meshed")])
    (ws / FS.RECORD_FILE).write_text(json.dumps(fl, indent=1, default=float))
    rec_ = json.loads((ws / STAGING_FACT).read_text())
    write_solid_boundary(ws, str(rec_.get("wall_name") or "wall"))
    return rec_, fl


def solid_face_cap(face, caps: list[dict], diag: float) -> str | None:
    """INT-tmp49: which opening a face of the fluid solid (metres) is - None: the wall - by the mesh's own test
    (internal_mesh.cap_of_face): its centre on a recorded cap face's, never larger than that face, its rim inside that
    face's rim box. A wall face whose centre merely coincides with a cap's (a lid round an outlet mouth, in its plane)
    stays wall."""
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit.internal_mesh import MM, cap_of_face
    c = MM * np.asarray(FS._centroid(face), float)
    return cap_of_face(c, lambda: MM * MM * FS._area(face), caps, MM * (1e-4 * diag + 1e-6),
                       box_mm=lambda: [MM * v for v in FS.rim_box(FS.face_rim(face))])


def write_solid_boundary(ws: Path, wall_name: str) -> bool:
    """INT-tmp27: the fluid boundary the run is checked against (fluid_boundary.stl, beside the run and in the staging's
    folder) written from the CAD kernel's solid itself - its faces by patch, each cap under its opening's name - so the
    mesh of that solid is held to the solid's own faces, never to a wall built another way (the lab: the wrap's,
    rounded at the inner corners, read 23% of an exact mesh as off by more than a cell). False, files unchanged, when
    the solid cannot be read."""
    try:
        from OCP.BRep import BRep_Builder, BRep_Tool
        from OCP.BRepTools import BRepTools
        from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopLoc import TopLoc_Location
        from OCP.TopoDS import TopoDS, TopoDS_Shape

        from meshpipeline.cad.occ_box import incremental_mesh
        from meshpipeline.cad.stl_io import _write_solid
        fl = json.loads((ws / "bodyfit_fluid.json").read_text())
        caps = [c for c in fl.get("caps") or [] if isinstance(c, dict)]
        bb = np.asarray(fl.get("bbox_m") or [], float)
        shape = TopoDS_Shape()
        if bb.size != 6 or not BRepTools.Read_s(shape, str(ws / "bodyfit_fluid.brep"), BRep_Builder()):
            return False
        diag = float(np.linalg.norm(bb[3:] - bb[:3]))
        incremental_mesh(shape, SOLID_FIELD_DEFLECTION * diag, 0.3)
        by: dict[str, list] = {wall_name: []}
        ex = TopExp_Explorer(shape, TopAbs_FACE)
        while ex.More():
            face = TopoDS.Face_s(ex.Current())
            ex.Next()
            name = solid_face_cap(face, caps, diag) or wall_name
            loc = TopLoc_Location()
            tri = BRep_Tool.Triangulation_s(face, loc)
            if tri is None:
                continue
            tr = loc.Transformation()
            pts = [tri.Node(k).Transformed(tr) for k in range(1, tri.NbNodes() + 1)]
            rev = face.Orientation() == TopAbs_REVERSED
            for k in range(1, tri.NbTriangles() + 1):
                a, b, cc = tri.Triangle(k).Get()
                idx = (a, cc, b) if rev else (a, b, cc)
                by.setdefault(name, []).append(tuple((pts[i - 1].X(), pts[i - 1].Y(), pts[i - 1].Z()) for i in idx))
        if not by[wall_name]:
            return False
        for path in (ws / FLUID_BOUNDARY, ws / STAGED_DIR / FLUID_BOUNDARY):
            if path == ws / FLUID_BOUNDARY or path.exists():
                with open(path, "w", encoding="utf-8") as fh:
                    for n in [wall_name, *sorted(k for k in by if k != wall_name)]:
                        if by[n]:
                            _write_solid(fh, n, by[n])
        return True
    except Exception:  # noqa: BLE001 - the staged boundary stands, as before
        logger.warning("bodyfit internal (%s): the solid's own boundary was not written", RULE_HELD_FLUID,
                       exc_info=True)
        return False


#: INT-tmp21: THE STAGING HOLDS NO CLOCK (INT-tmp48). The CAD kernel's fluid build, the triangle wall and the inside
#: wrap each run to their end while they make progress, and give way (to the next way the staging plans) only on a
#: stall or a crawl, said in plain words - never on a share of the job's time
RULE_STAGING_CLOCK = "INT-tmp21"


#: c07 (10 Dec): said when the user named the hex core on a flow inside a part, where it builds no cube core yet
NO_CUBES_INSIDE = ("You asked for the hex core. Inside a part it does not build a cube core yet, so this mesh is "
                   "wall-layer prisms with tetrahedra filling the middle.")
NO_CUBES_REMARK = "bodyfit_no_cubes_inside"


def engine_named(state) -> bool:
    """Whether the engine may NOT be switched on its own (the user named the hex core): nothing else meshes after it.
    False when it cannot be read."""
    try:
        from meshpipeline.pipeline.engine_fallback import may_switch_on_its_own
        return not may_switch_on_its_own(state or {})
    except Exception:  # noqa: BLE001 - who picked the engine unknown: as if another may follow
        return False


def aside_said(words: str, state) -> str:
    """INT-tmp7: the step-aside sentence, closed for who runs next: when the engine may not be switched on its own
    (the user named the hex core) nothing else meshes, so it never says the standard mesher builds the mesh instead."""
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    named = engine_named(state)
    cut = words.rfind(" The standard mesher")
    if named and cut > 0:
        return words[: cut + 1] + FS.PINNED_TAIL
    return words


def write_aside_record(ws: Path, code: str, words: str, way=None) -> None:
    """INT-tmp7: the step-aside written as the run's refusal (the external step-aside's record, driver.py), so the
    executor reads the hex core's own words instead of judging an empty case. Cause NOT_BUILT, deterministic: the
    ladder moves on exactly as before, and running it again is never offered as the fix. A step-aside with a way
    forward (INT-tmp45) keeps it in the facts: when the run ends on it, that way is the run's one offer."""
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    checked = OC.way_of(way) if way is not None else None
    reason = words
    if reason.startswith(FS.ASIDE_LEAD):
        reason = reason[len(FS.ASIDE_LEAD):]
    for tail in (" The standard mesher", " " + FS.PINNED_TAIL):
        if tail in reason:
            reason = reason[: reason.rfind(tail)].strip()
    try:
        from meshpipeline.contracts.failure_cause import FailureCause
        from meshpipeline.engines.preflight import PreflightRefusal
        PreflightRefusal(gate="finalize", cause=FailureCause.NOT_BUILT.value,
                         builder_text=f"[BODYFIT_STEPPED_ASIDE] {words}",
                         facts={"engine": "hex core", "stepped_aside": True, "code": code,
                                "reason": reason.rstrip(". ")[:600], "deterministic": True, "meshers_started": 0,
                                "rule": RULE_ASIDE_RECORD,
                                **({OC.WAY_KEY: checked} if checked else {})}).write(ws)
    except Exception:  # noqa: BLE001 - the record is a courtesy to the reader; the ladder moves on without it
        logger.debug("bodyfit internal: step-aside record not written", exc_info=True)


def _prepared(state, ws: Path):
    """The source's coordinate state, as the builder's staging read it (None when it cannot be read)."""
    try:
        from meshpipeline.cad.staging import staged_surface
        from meshpipeline.pipeline.geometry_state import materialized
        geometry = materialized(state)
        return staged_surface(geometry, ws / "input.stl").consumed if geometry is not None else None
    except Exception:  # noqa: BLE001 - the surface staging needs none
        logger.debug("bodyfit internal: no coordinate state", exc_info=True)
        return None


def stage(ws: Path, state, geometry_path: str) -> dict:
    """The shared internal staging, as snappyHexMesh and cfMesh read a CAD part (cad/internal_surface.stage_internal:
    the B-rep path - its declared ports' mouth caps, every other opening sealed - and, where the B-rep cannot separate
    the fluid, the solid's own surface with the confirmed openings): every patch under its declared name, the openings
    for the port gate, a point inside the fluid. Raises what the staging raises (a BindError or InternalSurfaceError is
    the user's to settle). (Netgen's copy goes straight to the surface way for a part; on the lab's parts that refused
    openings the B-rep path closes - 140625.)"""
    from meshpipeline.cad.internal_surface import stage_internal
    from meshpipeline.engines.port_binding import declaration_targets
    patches = [p for p in (state.get("intake_patches") or []) if isinstance(p, dict)]
    input_kind = str(state.get("input_kind") or "").strip()
    t = stage_internal(geometry_path, ws, prepared=_prepared(state, ws), intake_patches=patches,
                       input_kind=input_kind, out_name=STAGED_DIR, declared_ports=declaration_targets(patches))
    return finish_staging(ws, state, t)


def finish_staging(ws: Path, state, t: dict) -> dict:
    """The staged record bound to the declaration, written as the hex core reads it (fluid_boundary.stl, the port
    gate's openings, bodyfit_staging.json) - for the shared staging's record or the inside wrap's (INS-54)."""
    from meshpipeline.engines.region_check import record_port_openings
    patches = [p for p in (state.get("intake_patches") or []) if isinstance(p, dict)]
    input_kind = str(state.get("input_kind") or "").strip()
    fluid_domain = input_kind == "fluid-domain"
    bore = not fluid_domain
    from meshpipeline.cad.alpha_wrap.inside_stage import bind_or_wrap
    t, wall_name, note = bind_or_wrap(t, patches, bore=bore)       # INS-54 at the binding
    _write_boundary(ws / FLUID_BOUNDARY, t, wall_name)
    from meshpipeline.cad.internal_surface import bound_patches
    # INT-tmp28: less any opening left as wall (at the staging or the binding)
    record_port_openings(ws, t["openings"], bore=bore, intake_patches=bound_patches(ws, patches))
    roles = {str(p.get("name")): str(p.get("type") or "") for p in patches}
    keep = {k: t.get(k) for k in ("openings", "interior_point", "bbox_min", "bbox_max", "wall_bounds_fluid",
                                  "sealed", "source", "passage_wall", "inside_wrap")}
    keep.update(wall_name=wall_name, binding_note=note, fluid_domain=fluid_domain,
                roles={k: roles.get(k, "outlet") for k in (t.get("openings") or {})},
                stls={("wall" if k == wall_name else k): _relative(Path(v), ws)
                      for k, v in (t.get("stls") or {}).items()})
    (ws / STAGING_FACT).write_text(json.dumps(keep, indent=1, default=str))
    return keep


def _relative(p: Path, ws: Path) -> str:
    try:
        return p.resolve().relative_to(ws.resolve()).as_posix()
    except ValueError:
        return str(p)


def _write_boundary(path: Path, t: dict, wall_name: str) -> None:
    """ONE ASCII STL, every patch a named solid (the wall with any folded opening, then each opening)."""
    from meshpipeline.cad.stl_io import _write_solid, read_stl_triangles
    stls = dict(t.get("stls") or {})
    wall = list(read_stl_triangles(Path(stls.pop(wall_name))))
    for p in (t.get("folded_stls") or {}).values():
        wall += list(read_stl_triangles(Path(p)))
    with open(path, "w", encoding="utf-8") as fh:
        _write_solid(fh, wall_name, wall)
        for name in sorted(stls):
            tris = list(read_stl_triangles(Path(stls[name])))
            if tris:
                _write_solid(fh, name, tris)


def _abs(ws: Path, p: str) -> Path:
    q = Path(p)
    return q if q.is_absolute() else ws / q


def space_files(plan: dict) -> list[str]:
    """INS-53: the solid (or, INT-tmp2, the triangle wall) of each separate space the plan meshes one by one
    (internal_run.run_spaces)."""
    return [str(sp.get("brep") or sp.get("stl")) for sp in plan.get("spaces") or []
            if isinstance(sp, dict) and (sp.get("brep") or sp.get("stl"))]


def centre_body_openings(rec: dict) -> list[str]:
    """INT-tmp47: the staged openings that are a ring round a centre body standing in their bore (a fan's hub): the
    staging measured flat faces of the part inside the opening's bore ("filled")."""
    return [n for n, o in (rec.get("openings") or {}).items()
            if isinstance(o, dict) and float(((o.get("opening") or {}).get("filled")) or 0.0) > 0.0]


def fluid_job(ws: Path, rec: dict) -> dict:
    """INS-50's job: the staged CAD, its metre factor, each declared opening's lid (rim, centre, outward normal)."""
    from meshpipeline.cad.stl_io import read_stl_triangles
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit.staging import read_cad_record
    cad = read_cad_record(ws)
    ports = []
    rings = set(centre_body_openings(rec))
    for name, o in (rec.get("openings") or {}).items():
        lid = np.asarray(read_stl_triangles(_abs(ws, rec["stls"][name])), float).reshape(-1, 3, 3) \
            if name in (rec.get("stls") or {}) else np.zeros((0, 3, 3))
        c, n, a = lid_frame(lid, rec.get("interior_point"))
        if o.get("normal"):
            n = [float(v) for v in o["normal"]]           # the surface staging's own: out of the fluid
        ports.append({"name": name, "role": (rec.get("roles") or {}).get(name, "outlet"),
                      "centroid": c if c is not None else [float(v) for v in o["centroid"]], "normal": n,
                      "area": a or float(o.get("area") or 0.0), "kind": o.get("kind"), "rim": FS.rim_of(lid).tolist(),
                      # INT-tmp49: the staged lid itself - a fluid domain's face is the opening's only on it
                      "lid": lid.tolist(),
                      # INT-tmp47: a lid cut round a centre body standing in the bore (a ring, not a disc)
                      **({"centre_body": True} if name in rings else {})})
    tris = _boundary_triangles(ws)
    # the staged boundary bounds the fluid only when it was staged from the fluid's side (the B-rep path stages a hollow
    # part's metal skin, whose volume is the metal's)
    vol = closed_volume(tris) if len(tris) and rec.get("wall_bounds_fluid") else None
    from meshpipeline.engines.workspace_facts import read_leak_closing
    return {"cad": str(ws / cad["file"]), "scale": float(cad.get("to_metres") or 1.0), "ports": ports,
            "fluid_domain": bool(rec.get("fluid_domain")), "interior_point": rec.get("interior_point"),
            "staged_volume_m3": vol, "max_faces": MAX_FACES, "parallel": True,
            # INS-53: the leak size the user confirmed (INS-8), so a leak's offer reads against it
            "close_leaks_m": read_leak_closing(ws)}


def _lid(ws: Path, rec: dict, name: str) -> np.ndarray:
    from meshpipeline.cad.stl_io import read_stl_triangles
    p = (rec.get("stls") or {}).get(name)
    return np.asarray(read_stl_triangles(_abs(ws, p)), float).reshape(-1, 3, 3) if p else np.zeros((0, 3, 3))


def lid_frame(lid: np.ndarray, interior) -> tuple[list | None, list, float]:
    """A staged lid's (centroid, unit normal out of the fluid, area): area-weighted over its triangles, the normal
    turned away from the staging's interior point (the B-rep staging records no normal)."""
    t = np.asarray(lid, float).reshape(-1, 3, 3)
    if not len(t):
        return None, [0.0, 0.0, 1.0], 0.0
    cr = np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0])
    area = 0.5 * np.linalg.norm(cr, axis=1)
    A = float(area.sum()) or 1.0
    c = (t.mean(axis=1) * area[:, None]).sum(axis=0) / A
    # the lid's normal by its triangles' own windings may be mixed: the plane's normal from the rim points instead
    P = t.reshape(-1, 3)
    _u, _s, vt = np.linalg.svd(P - P.mean(axis=0), full_matrices=False)
    n = vt[2] / (np.linalg.norm(vt[2]) or 1.0)
    if float(np.dot(cr.sum(axis=0), n)) < 0 and interior is None:
        n = -n
    if interior is not None and float(np.dot(c - np.asarray(interior, float), n)) < 0:
        n = -n
    return c.tolist(), n.tolist(), float(area.sum())


def _boundary_triangles(ws: Path) -> np.ndarray:
    from meshpipeline.cad.stl_io import read_stl_solids
    solids = read_stl_solids(ws / FLUID_BOUNDARY)
    arrs = [np.asarray(v, float).reshape(-1, 3, 3) for v in solids.values() if len(v)]
    return np.concatenate(arrs) if arrs else np.zeros((0, 3, 3))


#: CFDREQ-61: the fluid solid is tessellated for its passage field at this share of its diagonal
SOLID_FIELD_DEFLECTION = 1.5e-4


def solid_passage_field(ws: Path) -> tuple[np.ndarray, np.ndarray] | None:
    """CFDREQ-61: the passage field read on the FLUID SOLID's own tessellation (bodyfit_fluid.brep): every face wound
    out of the fluid as the B-rep orients it (no vote), the caps at the openings left out (a chord through an opening
    reads no passage), edges halved to the staged field's spacing. (points, radius); None when it cannot be read."""
    got = _solid_wall_triangles(ws)
    if got is None:
        return None
    try:
        from meshpipeline.engines import passage as PA
        from meshpipeline.engines.radius_field import local_radius
        p0, f0, diag = got
        pts, faces = PA.at_field_spacing(p0, f0, diag)
        r = local_radius(pts, faces, None, diag * 1e-5, diag / 2.0, oriented=True, read_sharp_edges=True)
        return pts, np.asarray(r, float)
    except Exception:  # noqa: BLE001 - the staged field alone, as before
        logger.debug("bodyfit internal: the fluid solid's passage field was not read", exc_info=True)
        return None


def solid_sharp_edges(ws: Path) -> tuple[np.ndarray, np.ndarray] | None:
    """PLAN-cfd-907: the wetted wall's sharp edges read on the fluid solid's own faces (internal_plan.sharp_edges on
    its tessellation, the caps left out so an opening's rim is no edge) - the staged wall misses most of them (lab,
    3 Dec: 12 mm on the 32 mm tee against the 650 mm its surface stage meshed finer, 224 of 1,188 mm on the exhaust).
    None when the solid cannot be read."""
    got = _solid_wall_triangles(ws)
    if got is None:
        return None
    from meshpipeline.engines.bodyfit import internal_plan as IP
    try:
        return IP.sharp_edges(got[0], got[1])
    except Exception:  # noqa: BLE001 - the staged wall's edges, as before
        logger.debug("bodyfit internal: the fluid solid's sharp edges were not read", exc_info=True)
        return None


def _solid_wall_triangles(ws: Path) -> tuple[np.ndarray, np.ndarray, float] | None:
    """The fluid solid's wall faces tessellated (the caps at its openings left out), wound out of the fluid as the
    B-rep orients them, coincident points merged: (points, triangles, the solid's diagonal); None when unreadable."""
    try:
        import pyvista as pv
        from OCP.BRep import BRep_Builder, BRep_Tool
        from OCP.BRepTools import BRepTools
        from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopLoc import TopLoc_Location
        from OCP.TopoDS import TopoDS, TopoDS_Shape
        fl = json.loads((ws / "bodyfit_fluid.json").read_text())
        caps = [c for c in fl.get("caps") or [] if isinstance(c, dict)]
        bb = np.asarray(fl.get("bbox_m") or [], float)
        shape = TopoDS_Shape()
        if bb.size != 6 or not BRepTools.Read_s(shape, str(ws / "bodyfit_fluid.brep"), BRep_Builder()):
            return None
        diag = float(np.linalg.norm(bb[3:] - bb[:3]))
        from meshpipeline.cad.occ_box import incremental_mesh
        incremental_mesh(shape, SOLID_FIELD_DEFLECTION * diag, 0.3)
        P: list = []
        F: list = []
        ex = TopExp_Explorer(shape, TopAbs_FACE)
        while ex.More():
            face = TopoDS.Face_s(ex.Current())
            ex.Next()
            if caps and solid_face_cap(face, caps, diag) is not None:
                continue
            loc = TopLoc_Location()
            tri = BRep_Tool.Triangulation_s(face, loc)
            if tri is None:
                continue
            tr = loc.Transformation()
            base = len(P)
            for k in range(1, tri.NbNodes() + 1):
                q = tri.Node(k).Transformed(tr)
                P.append((q.X(), q.Y(), q.Z()))
            rev = face.Orientation() == TopAbs_REVERSED
            for k in range(1, tri.NbTriangles() + 1):
                a, b, cc = tri.Triangle(k).Get()
                F.append([base + a - 1, base + cc - 1, base + b - 1] if rev
                         else [base + a - 1, base + b - 1, base + cc - 1])
        if len(F) < 4:
            return None
        m = pv.PolyData(np.asarray(P, float), np.hstack([np.full((len(F), 1), 3), np.asarray(F)]).ravel()).clean()
        return np.asarray(m.points, float), np.asarray(m.faces).reshape(-1, 4)[:, 1:], diag
    except Exception:  # noqa: BLE001 - the staged field alone, as before
        logger.debug("bodyfit internal: the fluid solid's wall was not tessellated", exc_info=True)
        return None


def solid_wall_area(ws: Path) -> float | None:
    """PLAN-cfd-907: the wetted wall's area - the fluid solid's faces (bodyfit_fluid.brep) without the caps at its
    openings, square metres; None when it cannot be read."""
    try:
        from OCP.BRep import BRep_Builder
        from OCP.BRepGProp import BRepGProp
        from OCP.BRepTools import BRepTools
        from OCP.GProp import GProp_GProps
        from OCP.TopAbs import TopAbs_FACE
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS, TopoDS_Shape
        fl = json.loads((ws / "bodyfit_fluid.json").read_text())
        caps = [c for c in fl.get("caps") or [] if isinstance(c, dict)]
        bb = np.asarray(fl.get("bbox_m") or [], float)
        shape = TopoDS_Shape()
        if bb.size != 6 or not BRepTools.Read_s(shape, str(ws / "bodyfit_fluid.brep"), BRep_Builder()):
            return None
        diag = float(np.linalg.norm(bb[3:] - bb[:3]))
        total = 0.0
        ex = TopExp_Explorer(shape, TopAbs_FACE)
        while ex.More():
            face = TopoDS.Face_s(ex.Current())
            ex.Next()
            if caps and solid_face_cap(face, caps, diag) is not None:
                continue
            g = GProp_GProps()
            BRepGProp.SurfaceProperties_s(face, g)
            total += float(g.Mass())
        return total if total > 0.0 else None
    except Exception:  # noqa: BLE001 - the staged wall's own area, as before
        logger.debug("bodyfit internal: the fluid solid's wall area was not read", exc_info=True)
        return None


def plan_field(pts, radius, solid) -> tuple[np.ndarray, str]:
    """CFDREQ-61: the passage radius each wall point is sized from - the FLUID SOLID's reading at the nearest of its
    points when it was read (the geometry the mesh is built from and the resolution gate measures), else the staged
    wall's. Against the reading on delivered meshes (wound as meshed) the staged wall agreed within a factor 1.5 on
    1% (136432) and 29% (123852) of the wall area - it read 123852's 12.2 mm side tubes as its 70 mm outlet and put
    3.8 mm 'passages' where the mesh has none - and the fluid solid's on 95% and 91%. (radius, which field)."""
    r = np.asarray(radius, float)
    if solid is None or not len(solid[0]) or not len(r):
        return r, "staged wall"
    from scipy.spatial import cKDTree
    rs = np.asarray(solid[1], float)[cKDTree(np.asarray(solid[0], float)).query(np.asarray(pts, float))[1]]
    return rs, "fluid solid"


def closed_volume(tris: np.ndarray) -> float:
    a, b, c = tris[:, 0], tris[:, 1], tris[:, 2]
    return float(abs(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)


#: INT-tmp48: the CAD kernel's fluid build is watched as a CAD surface step (progress_watch "cad_surface": the longest
#: healthy quiet of a CAD join was measured at 4,040 s); its tokens are its log's lines and its record appearing
FLUID_KIND = "cad_surface"
FLUID_PLAIN = "building of the fluid from your CAD"


def build_fluid(ws: Path, job: dict) -> dict:
    """INS-50 in its own process under its progress watch (INT-tmp48: stopped only on a stall or a crawl, then the
    staging's next way runs and the user is told); the record (bodyfit_fluid.json)."""
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.watched_step import run_step, stop_words, stopped_kind
    from meshpipeline.sandbox.safe_exec import scrubbed_subprocess_env
    (ws / FS.JOB_FILE).write_text(json.dumps(job, default=float))
    (ws / FS.RECORD_FILE).unlink(missing_ok=True)
    try:
        run_step([sys.executable, "-u", "-m", "meshpipeline.engines.bodyfit.fluid_solid", str(ws)], FLUID_KIND,
                 cwd=ws, env=scrubbed_subprocess_env({}), log_path=ws / "log.bodyfit_fluid", log_mode="w",
                 outputs=[ws / FS.RECORD_FILE], plain=FLUID_PLAIN)
    except subprocess.TimeoutExpired as exc:
        then = "so the fluid is built another way"
        rec = {"ok": False, "code": "stalled" if not getattr(exc, "out_of_memory", False) else "memory",
               "words": stop_words(exc, then=then), "stopped": stopped_kind(exc) or "stall",
               "rule_aside": FS.RULE_ASIDE, "rule_stop": "INT-tmp48"}
        facts = getattr(getattr(exc, "record", None), "facts", lambda **_k: None)(then=then)
        if facts:
            rec["watch"] = facts
        (ws / FS.RECORD_FILE).write_text(json.dumps(rec))
        return rec
    try:
        return json.loads((ws / FS.RECORD_FILE).read_text())
    except (OSError, ValueError):
        rec = {"ok": False, "code": "occ_failed", "words": FS.aside_words("occ_failed"), "rule_aside": FS.RULE_ASIDE}
        (ws / FS.RECORD_FILE).write_text(json.dumps(rec))
        return rec


#: CFDREQ-61: a wall point is wetted when it lies within this share of the fluid's diagonal of the fluid solid's
#: faces (the tessellation is made half of it fine): the B-rep staging's wall is a hollow part's whole metal skin, its
#: outside too, and counted in the plan it made 131564's estimate 6 times the mesh (3.9 M planned, 0.61 M made) so the
#: budget hold coarsened every passage under the rule
WET_TOL = 4e-4


def wetted(ws: Path, pts: np.ndarray) -> np.ndarray | None:
    """CFDREQ-61: which staged wall points lie on the fluid solid's faces (bodyfit_fluid.brep) - None when it cannot
    be read (every point is then counted)."""
    try:
        from OCP.Bnd import Bnd_Box
        from OCP.BRep import BRep_Builder
        from OCP.BRepBndLib import BRepBndLib
        from OCP.BRepTools import BRepTools
        from OCP.TopoDS import TopoDS_Shape
        from scipy.spatial import cKDTree

        from meshpipeline.cad.cad_tessellate import _triangles_of
        from meshpipeline.cad.inside_space import _surface_distance
        shape = TopoDS_Shape()
        if not BRepTools.Read_s(shape, str(ws / "bodyfit_fluid.brep"), BRep_Builder()):
            return None
        bb = Bnd_Box()
        BRepBndLib.Add_s(shape, bb)
        diag = float(np.linalg.norm(np.array(bb.CornerMax().Coord()) - np.array(bb.CornerMin().Coord())))
        from meshpipeline.cad.occ_box import incremental_mesh
        incremental_mesh(shape, 0.5 * WET_TOL * diag, 0.3)
        T = np.asarray(_triangles_of(shape), float).reshape(-1, 3, 3)
        if not len(T):
            return None
        d = _surface_distance(np.asarray(pts, float), T, cKDTree(T.mean(axis=1)), k=8)
        wet = d <= WET_TOL * diag
        return wet if wet.any() else None
    except Exception:  # noqa: BLE001 - every point counted, as before
        logger.debug("bodyfit internal: wetted wall not read", exc_info=True)
        return None


def plan_case(ws: Path, state, rec: dict, fluid: dict) -> dict | None:
    """CFDREQ-60/61: the internal plan from the staged passage field; bodyfit_spec.json (flow "internal"). On a wall
    the inside wrap built (INS-54) there is no fluid solid: every wall point is planned, its passages read on the part's
    own faces (CFDREQ-57, in staged_passage_field). On a triangle file's staged wall (INT-tmp1) likewise: no fluid
    solid, every staged wall point planned."""
    from meshpipeline.engines.bodyfit import triangle_wall as TW
    inside_wrap = rec.get("source") == "inside_wrap"
    # INT-tmp1: a triangle file has no CAD record; its staged wall is meshed as the wrap's is
    triangles = not inside_wrap and bool(fluid.get("triangle_wall"))
    wrapped = inside_wrap or triangles
    from meshpipeline.engines import mesh_requirements as MR
    from meshpipeline.engines.bodyfit import internal_plan as IP
    from meshpipeline.engines.bodyfit import plan as P
    from meshpipeline.engines.passage import staged_passage_field
    srcs = {k: str(_abs(ws, v)) for k, v in (rec.get("stls") or {}).items()}
    # INT-tmp47: a ring opening's port centre lies on the centre body's axis, inside its metal, so the wall is turned by
    # the staging's own point in the flow (CFDREQ-58's fluid map, as snappy reads it), not by the port centres
    seed = rec.get("interior_point") if not wrapped and centre_body_openings(rec) else None
    field = staged_passage_field(rec, srcs, "wall", state.get("intake_patches") or [], read_sharp_edges=True,
                                 fluid_seed=seed)
    if field is None:
        return None
    pts, faces, radius = field
    # CFDREQ-61: only the wetted wall is planned (the staged wall of a hollow part is its whole metal skin)
    wet = None if wrapped else wetted(ws, pts)
    if wet is not None:
        keep = wet[np.asarray(faces)].all(axis=1)
        if keep.any():
            logger.info("bodyfit internal plan: %d of %d wall points on the fluid", int(wet.sum()), len(wet))
            faces = np.asarray(faces)[keep]
            used = np.unique(faces)
            remap = np.full(len(pts), -1, dtype=np.int64)
            remap[used] = np.arange(len(used))
            pts, radius, faces = np.asarray(pts)[used], np.asarray(radius)[used], remap[faces]
    # CFDREQ-61: the passage field read on the fluid solid itself (plan_field)
    r_staged = np.asarray(radius, float)
    solid = None if wrapped else solid_passage_field(ws)
    radius, field_of = plan_field(pts, r_staged, solid)
    # CFDREQ-911: the fluid solid's wall the staged points miss gets size points of its own
    extra = None
    if solid is not None and len(solid[0]):
        miss = IP.uncovered(pts, solid[0])
        if len(miss):
            extra = (np.asarray(solid[0], float)[miss], np.asarray(solid[1], float)[miss])
            logger.info("bodyfit internal plan: %d of %d fluid-wall points beyond the plan's points sized too",
                        len(miss), len(solid[0]))
    if inside_wrap:
        field_of = "part's own inside faces (the wall the inside wrap built)"
    elif triangles:
        field_of = "staged wall of your triangle file"
    logger.info("bodyfit internal plan: passage field from the %s (radius median %.3g mm, 5th %.3g; the staged wall "
                "read %.3g, %.3g)", field_of, 1e3 * float(np.median(radius)), 1e3 * float(np.percentile(radius, 5)),
                1e3 * float(np.median(r_staged)), 1e3 * float(np.percentile(r_staged, 5)))
    tris = _boundary_triangles(ws)
    openings = rec.get("openings") or {}
    # each opening's area is its staged LID's (the mouth the flow crosses): the B-rep record's own area is the port
    # face's, a metal end ring on a bored part (the 40.9 mm bend read 18.6 mm from its ring)
    lid_area = {n: lid_frame(_lid(ws, rec, n), None)[2] for n in openings}
    area_of = {n: (lid_area.get(n) or float(o.get("flow_area") or o.get("area") or 0.0)) for n, o in openings.items()}
    diam = [IP.hydraulic_diameter(a) for a in area_of.values() if a > 0.0]
    wall_area = float(0.5 * np.linalg.norm(np.cross(pts[faces[:, 1]] - pts[faces[:, 0]],
                                                    pts[faces[:, 2]] - pts[faces[:, 0]]), axis=1).sum())
    # PLAN-cfd-907: the estimate counts the wall the route meshes - the fluid solid's wetted area (the staged points
    # kept on it covered 0.38-0.42 of it on the lab's tee, reducer and exhaust) and the sharp edges' finer bands
    solid_area = None if wrapped else solid_wall_area(ws)
    if solid_area is not None and solid_area > wall_area:
        logger.info("bodyfit internal plan: wetted wall %.4g m2 (the staged points cover %.4g)", solid_area, wall_area)
        wall_area = float(solid_area)
    edges = None if wrapped else solid_sharp_edges(ws)
    if edges is None:
        edges = IP.sharp_edges(pts, faces)
    logger.info("bodyfit internal plan: %.4g m of sharp edges priced", float(np.sum(edges[1])) if len(edges[1]) else 0.0)
    ask = None
    if (ws / MR.FILE).exists():
        from meshpipeline.engines import cfd_requirements as CR
        ask = CR.Ask.of(ws, "bodyfit")
    n_guess = int(ask.n_layers) if ask is not None and ask.n_layers is not None else P.DEFAULT_LAYERS
    wall_m = None
    if ask is not None and ask.wall_m is not None:
        wall_m = float(ask.wall_m)
        ask.done("near_wall", f"wall cells of {P._mm(wall_m)} on every wall")
    elif ask is not None and ask.global_m is not None:
        wall_m = float(ask.global_m)
        ask.done("global", f"cells of {P._mm(wall_m)} on every wall")
    min_m = float(ask.min_m) if ask is not None and ask.min_m is not None else None
    max_m = float(ask.max_m) if ask is not None and ask.max_m is not None else None
    # INT-tmp26: the part decides, up to the cells built without asking (the external plan's aim), or the user's count;
    # INT-tmp42: never a clock - the job's time left and the staging's time size nothing (the same plan whatever time
    # passed before it)
    from meshpipeline.contracts import mesh_machine as MM
    typed = ask is not None and (getattr(ask, "target", None) is not None or getattr(ask, "ceiling", None) is not None)
    budget = P.cell_aim() if ask is None else int(ask.budget(P.cell_aim(), hard=int(MM.ceiling_cells())))
    limit = budget
    vol = float(fluid.get("volume_m3") or closed_volume(tris))
    roles = rec.get("roles") or {}
    inlet = next((n for n, r in roles.items() if r == "inlet"), None)
    d_in = IP.hydraulic_diameter(float(area_of.get(inlet) or 0.0)) if inlet else 0.0
    ruler = d_in if d_in > 0.0 else (max(diam) if diam else 2.0 * float(np.median(radius)))
    # CFDREQ-new4: the user's "about N" cells is aimed at both ways (finer than our rules too), on this route's estimate
    aim = ask.count_aim() if ask is not None else None
    # INT-tmp44: on the inside wrap's wall the gaps narrower than the wrap seals (twice its size) are closed over
    sealed_m = None
    if inside_wrap:
        alpha_mm = float((rec.get("inside_wrap") or {}).get("alpha_mm") or 0.0)
        sealed_m = 2.0 * alpha_mm * 1e-3 if alpha_mm > 0.0 else None

    def plan_for(cap: float) -> tuple[float, dict, dict]:
        """(cells across, sizes, stack) with the thickest first layer `cap` of the wall cell."""
        across = IP.CELLS_ACROSS
        if ask is not None and d_in > 0.0:
            # CFDREQ-18: with wall functions the cells across the bore come down so the first layer fits under the
            # wall triangles (never under 13 across) - the same rule as snappyHexMesh's and cfMesh's, on this cap
            from meshpipeline.engines import cfd_requirements as CR
            across = float(CR.wall_function_bore_cells(ask, bore_D=d_in, cells_across=int(IP.CELLS_ACROSS),
                                                       cap_rel=cap))

        def sized(layers: int) -> dict:
            return IP.make_sizes(points=pts, faces=faces, radius=radius, port_diameters=diam, volume_m3=vol,
                                 wall_area_m2=wall_area, layers=layers, cell_limit=int(limit),
                                 soft_budget=int(limit), wall_m=wall_m, min_m=min_m, max_m=max_m, cells_across=across,
                                 sharp=edges, extra=extra, target=aim, sealed_m=sealed_m)
        s = sized(n_guess)
        lay = P.layer_plan(ask, float(s["h_typ_m"]), ruler, "the inlet's hydraulic diameter",
                           cap_rel=cap, top_rel=IP.TOP_FIT_REL)
        if int(lay["layers"]) != n_guess:
            # CFDREQ-61's budget holds the cells the stack really makes (a resolved wall carries 10-15 layers, not the
            # 5 guessed): sized again with the planned count, the stack planned again on the new wall cell
            s = sized(int(lay["layers"]))
            lay = P.layer_plan(ask, float(s["h_typ_m"]), ruler, "the inlet's hydraulic diameter",
                               cap_rel=cap, top_rel=IP.TOP_FIT_REL)
        return across, s, lay
    # CFDREQ-915: the thickest first layer is the one the builder's flat-top rule keeps, so the y+ said is the y+ built
    across, s, lay = plan_for(min(IP.TET_FIRST_CAP_REL, IP.TOP_FIT_REL))
    thin_first = ""
    if IP.wall_switch_words(ask, lay):
        # ...unless that alone would turn accepted wall functions into a resolved wall: then the plan stays as before
        # (the exhaust: resolved, 2.8 times the cells and worse cells than before) and says the first cell it builds
        old = plan_for(IP.TET_FIRST_CAP_REL)
        if not IP.wall_switch_words(ask, old[2]):
            across, s, lay = old
            thin_first = IP.thin_first_words(ask, lay, float(s["h_typ_m"]))
    logger.info("bodyfit internal plan: inlet %s, bore %.4g m, cells across aimed %s (asked: %s, treatment %s, y+ %s)",
                inlet, d_in, across, ask is not None, getattr(ask, "treatment", None), getattr(ask, "y_plus", None))
    if ask is not None and min_m is not None:
        ask.done("min_edge", f"no cell edge aimed under {P._mm(min_m)}")
    if ask is not None and max_m is not None:
        ask.done("max_edge", f"no cell edge aimed over {P._mm(max_m)}")
    if ask is not None and ask.wall_level_note:
        s["notes"].append(str(ask.wall_level_note))
    # CFDREQ-909: wall functions accepted but no room for a y+ 30 cell: the resolved wall is said in plain words, on the
    # y+ row (the result's list) and as its own remark, with the stack as planned
    switch = IP.wall_switch_words(ask, lay)
    if switch and ask is not None and ask.rid("layers:y_plus"):
        ask.done("layers:y_plus", f"{switch[:-1]} - {lay['words']}", first_m=float(f"{float(lay['first_m']):.4g}"),
                 layers=int(lay["layers"]), treatment="resolved")
    if thin_first and ask is not None and ask.rid("layers:y_plus"):
        # (the result's row says the first layer MEASURED - median and spread - and only this way out beside it)
        ask.nearest("layers:y_plus", f"{lay['words']}; {thin_first}", first_m=float(f"{float(lay['first_m']):.4g}"),
                    layers=int(lay["layers"]), treatment="functions", way_out=IP.THIN_FIRST_WAY_OUT)
    if extra is not None and s.get("extra_sizes") is not None:
        n_files = IP.write_sizes(ws / IP.SIZE_FILE, np.vstack([pts, extra[0]]),
                                 np.concatenate([s["sizes"], s["extra_sizes"]]), np.concatenate([radius, extra[1]]))
    else:
        n_files = IP.write_sizes(ws / IP.SIZE_FILE, pts, s["sizes"], radius)
    est = int(s["estimated_cells"])
    need = int(s.get("needed_cells") or est)
    try:
        # INT-tmp26 / RUN-18: what the part needs, the size it was built to, and what to type when it was held
        from meshpipeline.engines import cell_need as CN
        CN.write_need(ws, base_cells=need, thin=None, limit=float(budget), theirs=typed)
    except Exception:  # noqa: BLE001 - a record, never a reason to stop the plan
        logger.debug("bodyfit internal plan: cell need not written", exc_info=True)
    if ask is not None:
        ask.count_planned(est, str(s.get("count_why") or ""))
    logger.info("bodyfit internal plan numbers: %s", json.dumps({
        "estimated_cells": est, "volume_cells": int(s.get("volume_cells") or 0),
        "wall_triangles": int(s.get("wall_triangles") or 0), "layers": int(lay["layers"]),
        "floor_mm": round(float(s["floor_m"]) * 1e3, 4), "cells_across": s["cells_across"]}))
    plan = {"flow": "internal", "rule_size": IP.RULE_SIZE, "rule_layers": IP.RULE_LAYERS, "rule_routes": "LAD-cfd-25",
            "wall_name": rec.get("wall_name") or "wall", "ports": [{"name": n, "role": roles.get(n, "outlet")}
                                                                  for n in openings],
            "interior_point": rec.get("interior_point"), "size_file": IP.SIZE_FILE, "size_points": n_files,
            "cells_across": s["cells_across"], "wall_m": float(s["h_typ_m"]), "h_narrow_m": float(s["h_narrow_m"]),
            "h_max_m": float(s["h_max_m"]), "min_m": float(s["floor_m"]), "max_m": float(s["ceiling_m"]),
            "ruler_m": ruler, "volume_m3": vol, "wall_area_m2": wall_area, "layers": int(lay["layers"]),
            "first_m": float(lay["first_m"]), "layer_growth": float(lay["growth"]),
            "layer_treatment": lay["treatment"], "layer_words": lay["words"], "estimated_cells": est,
            **({"wall_switch_words": switch, "rule_switch": IP.RULE_SWITCH} if switch else {}),
            **({"thin_first_words": thin_first, "rule_top_fit": IP.RULE_TOP_FIT} if thin_first else {}),
            # INT-tmp44: the clearances far narrower than the main passage, and what the plan did with them
            **({"clearances": s["clearances"]} if s.get("clearances") else {}),
            "budget": int(budget), "cell_limit": int(limit), "size_notes": s["notes"],
            "needed_cells": need, "rule_ceiling": IP.RULE_CEILING,
            "min_typed": min_m is not None,
            "bore_m": d_in, "cells_across_aim": across, "wall_triangles": int(s.get("wall_triangles") or 0),
            # CFDREQ-61's growth law the mesher sizes the fill by, and the tetrahedra it makes under it
            "size_growth": float(s.get("size_growth") or IP.SIZE_GROWTH), "volume_cells": int(s.get("volume_cells") or 0),
            "asked": ask is not None,
            # INS-54: the wall is the inside wrap's (internal_mesh.surface_from_wrap reads fluid_boundary.stl)
            **({"inside_wrap": {"rule": "INS-54", **(rec.get("inside_wrap") or {})}} if inside_wrap else {}),
            # INT-tmp1: the wall is a triangle file's staged surface (surface_from_wrap, its edges kept at RIDGE_DEG)
            **({"triangle_wall": {"rule": TW.RULE_TRIANGLE_FILE, "ridge_deg": TW.RIDGE_DEG}} if triangles else {}),
            # INT-tmp2: the triangle wall's passages, as read (which were meshed, which told)
            **({"passages": rec["passages"]} if rec.get("passages") else {}),
            # the external plan's keys the shared runner's record reads
            "far_m": float(s["ceiling_m"])}
    if ask is not None:
        from meshpipeline.engines import cfd_requirements as CR
        for e in ask.local:
            if e.get("faces"):
                continue                                   # VER-mark7: on the picked faces (mark_sizing, below)
            ask.not_here(e["id"], "this mesher sizes every wall from its own passage; it has no setting for one "
                                  "named place")
        # VER-mark7: finer, coarser or a size on the faces picked on the model - the wall meshed again there
        from meshpipeline.engines.bodyfit import mark_sizing as MKS
        try:
            box_pts = np.asarray(pts, float).reshape(-1, 3)
            marks = MKS.plan_marks(ask, ws, [box_pts.min(0).tolist(), box_pts.max(0).tolist()],
                                   float(s["h_typ_m"]))
        except Exception:  # noqa: BLE001 - a picked place that cannot be planned is told, never a failed run
            logger.warning("bodyfit internal: the picked places were not planned", exc_info=True)
            marks = []
        if marks:
            plan[MKS.PLAN_KEY] = marks
        ask.write(ws)
        CR.say_sync(ws, ask.lines())
    from meshpipeline.contracts.user_notes import drop_remark, record_remark
    # (a lowered first layer is said in the plan and on the y+ row, measured there - never a third time as a remark)
    if switch:
        record_remark(ws, switch, by=SWITCH_REMARK)
    else:
        drop_remark(ws, by=SWITCH_REMARK)
    # INT-tmp44: the clearances closed over or left under-resolved are said on the result, with their numbers
    said_c = str((s.get("clearances") or {}).get("words") or "")
    if said_c:
        record_remark(ws, said_c[:1].upper() + said_c[1:] + ".", by=CLEARANCE_REMARK)
    else:
        drop_remark(ws, by=CLEARANCE_REMARK)
    # c07 (10 Dec): the user named the hex core, and inside a part it builds no cube core yet - said plainly, once
    from meshpipeline.engines.bodyfit import hexcore as HX_I
    if engine_named(state) and not HX_I.internal_cubes_on(plan):
        record_remark(ws, NO_CUBES_INSIDE, by=NO_CUBES_REMARK)
    else:
        drop_remark(ws, by=NO_CUBES_REMARK)
    # VER-mark10 built: a thinner first layer asked at a mark - the layers rebuilt there (mark_sizing.layer_marks)
    from meshpipeline.engines.bodyfit import mark_sizing as MKS_L
    lay_marks = MKS_L.layer_marks(ws, plan.get("first_m"))
    if lay_marks:
        plan["layer_marks"] = lay_marks
    return P.write_spec(ws, plan)


#: CFDREQ-910: the result's remark that warns of a large jump from the last layer to the cells over it
CORE_JUMP_REMARK = "bodyfit_core_jump"


async def say_core_jump(ws: Path, result: dict, publish) -> None:
    """CFDREQ-910: the measured jump's warning (layer_census.core_jump), in the run box and kept for the result; an
    earlier attempt's warning is taken back when this mesh has none."""
    from meshpipeline.contracts.user_notes import drop_remark, record_remark
    from meshpipeline.engines.bodyfit.driver import _tell
    q = result.get("quality") if isinstance(result.get("quality"), dict) else {}
    words = str(((q or {}).get("layer_to_core_jump") or {}).get("words") or "")
    if not words:
        drop_remark(ws, by=CORE_JUMP_REMARK)
        return
    record_remark(ws, words, by=CORE_JUMP_REMARK)
    await _tell(publish, words, "bodyfit:core-jump")


async def tell_local_fixes(ws: Path, result: dict, publish) -> None:
    """INT-tmp17: what the mesher fixed in one place and said in its record, told on the delivered mesh -
    the small closed pieces dropped off a triangle wall (internal_mesh.drop_small_pieces) and the separate spaces left
    without a mesh while the others were meshed (internal_run.run_spaces; their openings recorded as left out, the
    INT-tmp9 way, so the gates and the verdict hold the mesh to the spaces meshed)."""
    from meshpipeline.engines.bodyfit.driver import _tell
    rep = result.get("bodyfit") or {}
    surfs = [rep.get("surface") or {}, *[(sp or {}).get("surface") or {} for sp in rep.get("spaces") or []]]
    for s in surfs:
        said = str((s.get("pieces_dropped") or {}).get("words") or "")
        if said:
            await _tell(publish, said[:1].upper() + said[1:] + ".", "bodyfit:pieces-dropped")
        said = str((s.get("put_back_skipped") or {}).get("words") or "")
        if said:
            # PUT-2: the wall meshed as the remesher laid it (internal_mesh._not_put_back)
            await _tell(publish, said[:1].upper() + said[1:] + ".", "bodyfit:wall-not-put-back")
    gone = rep.get("spaces_not_meshed") or []
    if gone:
        from meshpipeline.cad.internal_surface import leave_as_wall
        told = {}
        for sp in gone:
            said = str(sp.get("words") or "")
            await _tell(publish, said[:1].upper() + said[1:] + ".", "bodyfit:space-not-meshed")
            told.update({str(n): said for n in sp.get("openings") or []})
        leave_as_wall(ws, told)


def _wrapped_fluid(ws: Path) -> dict:
    """INS-54: the fluid record of a wall the inside wrap built (its volume, from the wrap's report)."""
    from meshpipeline.cad.alpha_wrap.inside_stage import read_report
    rep_ = read_report(ws) or {}
    vol = float(rep_.get("volume_mm3") or 0.0) * 1e-9
    return {"ok": bool(rep_.get("built")), "volume_m3": vol or None, "inside_wrap": True}


#: INT-tmp36: A TRIANGLE WALL WHOSE PASSAGES REFUSE IS NOT THE RUN'S END WHILE THE INSIDE WRAP IS UNTRIED. The staged
#: wall meshed in the CAD fluid's place (INT-tmp15) or a triangle file's (INT-tmp1) is read for its passages (INT-tmp2);
#: in the lab its inlet's lid stood on its own, joined to no wall, so no passage held the inlet, INT-tmp3 could not
#: leave it out, and the run ended there - the inside wrap, which lids the openings where they were marked, never ran
RULE_WRAP_AFTER_PASSAGES = "INT-tmp36"
WRAP_AFTER_PASSAGES_WHY = "an opening of the wall staged from your part opened into nothing the mesh can fill"


def wrap_not_tried(ws: Path) -> bool:
    """INT-tmp36: whether the inside wrap has not run in this workspace (no report of it: built, refused or failed)."""
    from meshpipeline.cad.alpha_wrap.inside_stage import read_report
    return read_report(ws) is None


def _inside_wrap_staging(ws: Path, state, why: str) -> dict | None:
    """INS-54 when the CAD fluid fails after the staging closed: the inside wrap's record, bound and written as the
    hex core reads it (finish_staging); None when it does not apply or failed for reasons of ours. Raises the wrap's
    InternalSurfaceError when it refused for a reason the user has to settle."""
    from meshpipeline.cad.alpha_wrap.inside_stage import stage_by_inside_wrap
    from meshpipeline.cad.internal_surface import bound_patches
    # INT-tmp9: the openings the staging bound, never one it left as wall
    patches = bound_patches(ws, [p for p in (state.get("intake_patches") or []) if isinstance(p, dict)])
    t = stage_by_inside_wrap(ws, ws / STAGED_DIR, intake_patches=patches,
                             input_kind=str(state.get("input_kind") or "").strip(), why=why)
    return None if t is None else finish_staging(ws, state, t)


def triangle_wall_staging(ws: Path, state, rec: dict | None) -> tuple[dict, dict] | None:
    """INT-tmp15: the staged wall meshed the INT-tmp1 way (a triangle wall, no CAD fluid solid): the shared staging's
    own record when its wall bounds the fluid, else the run's metre surface (input.stl) staged the surface way - the
    fluid's side of a thick wall closed at the openings, as Netgen stages a CAD part. (record, fluid record), or None
    when no such wall can be staged (the caller's next way stands)."""
    from meshpipeline.engines.bodyfit import triangle_wall as TW
    if rec is None or not rec.get("wall_bounds_fluid") or not (ws / FLUID_BOUNDARY).exists():
        if not (ws / "input.stl").exists():
            return None
        try:
            rec = stage(ws, state, str(ws / "input.stl"))
        except Exception as exc:  # noqa: BLE001 - no triangle wall: the next way stands
            logger.info("bodyfit internal (%s): the surface staging did not close (%s: %s)", RULE_TRIANGLE_FALLBACK,
                        type(exc).__name__, str(exc)[:200])
            return None
    if sum(1 for r in (rec.get("roles") or {}).values() if r in ("inlet", "outlet")) < 2:
        return None                                  # no inlet and outlet left on it: not the fluid to mesh
    if rec.get("source") == "inside_wrap":
        return rec, _wrapped_fluid(ws)
    return rec, {**TW.staged_fluid(ws), "fallback": RULE_TRIANGLE_FALLBACK}


def leave_out_openings(ws: Path, state, rec: dict, told: dict[str, str]) -> dict:
    """INT-tmp16: openings on a space that is not meshed, left as wall the INT-tmp9 way (internal_surface.leave_as_wall:
    the gates, the verdict and every later reading leave them out) and gone from the staging record: their lids folded
    into the wall, the port gate's record and bodyfit_staging.json written again."""
    from meshpipeline.cad.internal_surface import leave_as_wall
    from meshpipeline.cad.stl_io import read_stl_triangles, write_stl_binary
    from meshpipeline.engines.region_check import record_port_openings
    if not told:
        return rec
    leave_as_wall(ws, told)
    gone = set(told)
    stls = dict(rec.get("stls") or {})
    if "wall" in stls and any(n in stls for n in gone):
        tris = [np.asarray(read_stl_triangles(_abs(ws, stls[n])), float).reshape(-1, 3, 3)
                for n in ["wall", *sorted(n for n in gone if n in stls)]]
        folded = _abs(ws, stls["wall"]).with_name("wall_with_left_out.stl")
        write_stl_binary(folded, np.concatenate(tris))
        stls["wall"] = _relative(folded, ws)
    out = {**rec, "stls": {k: v for k, v in stls.items() if k not in gone},
           "openings": {k: v for k, v in (rec.get("openings") or {}).items() if k not in gone},
           "roles": {k: v for k, v in (rec.get("roles") or {}).items() if k not in gone}}
    # the one-file boundary: each left-out lid joins the wall solid (which keeps any blind face folded into it)
    from meshpipeline.cad.stl_io import _write_solid, read_stl_solids
    solids = read_stl_solids(ws / FLUID_BOUNDARY)
    wall_name = str(rec.get("wall_name") or "wall")
    wall_t = list(solids.get(wall_name) or [])
    for n in sorted(gone):
        wall_t += list(solids.get(n) or [])
    with open(ws / FLUID_BOUNDARY, "w", encoding="utf-8") as fh:
        _write_solid(fh, wall_name, wall_t)
        for n in sorted(solids):
            if n != wall_name and n not in gone and len(solids[n]):
                _write_solid(fh, n, list(solids[n]))
    patches = [p for p in (state.get("intake_patches") or []) if isinstance(p, dict)
               and str(p.get("name") or "") not in gone]
    record_port_openings(ws, out["openings"], bore=not out.get("fluid_domain"), intake_patches=patches)
    (ws / STAGING_FACT).write_text(json.dumps(out, indent=1, default=str))
    return out


async def drive(workspace, state, *, job_id: str, publish: ExecutionEventPublisher,
                run: BuilderDriverRun, source_path: str = ""):
    from meshpipeline.contracts.mesh_execution import note_native_pass, note_native_payload
    from meshpipeline.contracts.native_time import run_off_the_wall
    from meshpipeline.engines.bodyfit import fluid_solid as FS
    from meshpipeline.engines.bodyfit import internal_plan as IP
    from meshpipeline.engines.bodyfit.driver import _tell
    from meshpipeline.engines.bodyfit.staging import CAD_RECORD
    from meshpipeline.engines.runtime import get_engine
    ws = Path(workspace)
    state = state or {}

    async def stop(marker: str):
        await run.fence("deliver builder outcome")
        outcome = run.outcome(produced_deliverable=False, failure_marker=marker)
        return False, marker, outcome

    async def aside(code: str, words: str, facts: dict | None = None):
        # INS-51: said once, plainly; no staging refusal is recorded, so the next engine runs (SW-2)
        words = aside_said(words, state)
        logger.warning("bodyfit internal: stepped aside (%s) - job_id=%s: %s", code, job_id, words)
        if (facts or {}).get("problem"):
            # INS-53: the problem the stage shows, on the run's log too (the record of why, kept with every run)
            logger.warning("bodyfit internal: problem %s", json.dumps((facts or {})["problem"], default=str))
        await _tell(publish, words, "bodyfit:aside")
        (ws / OUTCOME_FILE).write_text(json.dumps({"stepped_aside": code, "words": words, **(facts or {})},
                                                  default=str))
        try:
            from meshpipeline.contracts import decision_record as dr
            dr.cite(job_id, stage="builder", decided="hex core steps aside", value=code,
                    rule=FS.RULE_ASIDE, inputs=facts or {}, alternatives=["the standard meshers"], words=words)
        except Exception:  # noqa: BLE001 - a record never changes the build
            logger.debug("bodyfit internal: decision record not kept", exc_info=True)
        write_aside_record(ws, code, words, (facts or {}).get(OC.WAY_KEY))
        run.note_native_run(produced_usable_mesh=False)
        return await stop(STEPPED_ASIDE)

    geometry_path = source_path or ""
    # INT-tmp1: a triangle file (no CAD record, the staged metre surface input.stl) is staged the shared way and its
    # staged wall meshed; with neither there is nothing to mesh
    tri_file = not (ws / CAD_RECORD).exists()
    if tri_file and not (ws / "input.stl").exists():
        return await aside("not_cad", FS.aside_words("not_cad"))
    patches_ = [p for p in (state.get("intake_patches") or []) if isinstance(p, dict)]

    async def passages_of(rec_: dict, fluid_: dict) -> tuple[dict, dict, str]:
        """INT-tmp2: a triangle wall's separate passages (the shared reading, INS-40): (record, fluid, refusal)."""
        from meshpipeline.engines.bodyfit import triangle_wall as TW
        if rec_.get("source") != "inside_wrap" and not fluid_.get("triangle_wall"):
            return rec_, fluid_, ""
        from meshpipeline.cad.internal_surface import bound_patches
        got_ = await asyncio.to_thread(TW.split_passages, ws, rec_, bound_patches(ws, patches_))
        for line in got_.get("told") or []:
            await _tell(publish, str(line)[:1].upper() + str(line)[1:] + ".", "bodyfit:passages")
        if got_.get("spaces"):
            fluid_ = {**fluid_, "spaces": got_["spaces"]}
        if got_.get("volume_m3"):
            fluid_ = {**fluid_, "volume_m3": float(got_["volume_m3"])}       # the passages meshed, not the told
        return got_["rec"], fluid_, str(got_.get("refusal") or "")
    from meshpipeline.engines.bodyfit import leak_close as LC
    fallback: dict | None = None        # INT-tmp15: the triangle wall the hex core meshes instead, when it does
    try:
        # INT-tmp13: a leak by a hole no wider than its wall cell is closed and staged again once; a wider one asks
        rec = await LC.staged(ws, state, publish, lambda: stage(ws, state, geometry_path or str(ws / "input.stl")))
    except Exception as exc:  # noqa: BLE001 - sorted below
        from meshpipeline.cad.internal_surface import InternalSurfaceError, record_staging_stop
        from meshpipeline.engines.port_binding import BindError
        if isinstance(exc, LC.LeakAsked):
            return await stop(STAGING_REFUSED)              # INT-tmp13: recorded with its two choices
        if isinstance(exc, (BindError, InternalSurfaceError)):
            # INS-44, as every internal engine; INT-tmp45: with its way forward
            way = STOP_WAYS["openings" if isinstance(exc, BindError) else "staging"]
            record_staging_stop(ws, "hex core", str(exc), way=way)
            return await stop(STAGING_REFUSED)
        logger.warning("bodyfit internal: staging failed (%s: %s) - job_id=%s", type(exc).__name__, exc, job_id)
        # INT-tmp15: the part's own surface staged the surface way and meshed as a triangle wall, before stepping aside
        got_tw = None if tri_file else await asyncio.to_thread(triangle_wall_staging, ws, state, None)
        if got_tw is None:
            return await aside("staging_failed", FS.aside_words("occ_failed"),
                               {"error": f"{type(exc).__name__}: {exc}"[:300]})
        rec, fallback = got_tw
        await _tell(publish, "Your CAD's faces could not be staged as drawn, so the hex core meshes the closed wall "
                             "staged from your part's surface instead.", "bodyfit:triangle-wall")
    from meshpipeline.cad.internal_surface import openings_left_as_wall
    for said in openings_left_as_wall(ws).values():
        # INT-tmp9: an opening that matches nothing was left as wall; the rest of the part is meshed
        await _tell(publish, said[:1].upper() + said[1:] + ".", "bodyfit:opening-left-as-wall")
    if sum(1 for r in (rec.get("roles") or {}).values() if r in ("inlet", "outlet")) < 2:
        why = FS.why_words("too_few_ports")
        return await aside("too_few_ports", FS.aside_words("too_few_ports"),
                           {"problem": FS.problem_of("too_few_ports", why[:1].upper() + why[1:] + ".")})
    if rec.get("source") == "inside_wrap":
        # INS-54: the staging could not close the fluid and the inside wrap built its wall: no CAD fluid solid
        fluid = _wrapped_fluid(ws)
    elif fallback is not None:
        fluid = fallback                    # INT-tmp15: the staging failed; its triangle wall is meshed
    elif tri_file:
        # INT-tmp1: a triangle file's staged wall, meshed as drawn (no CAD fluid solid to build)
        from meshpipeline.engines.bodyfit import triangle_wall as TW
        fluid = TW.staged_fluid(ws)
    else:
        job = await asyncio.to_thread(fluid_job, ws, rec)
        # INT-tmp21 / INT-tmp48: the CAD kernel's try runs while it progresses; on a stall the ways after it (the
        # triangle wall, then the inside wrap) take over, said plainly
        fluid = await asyncio.to_thread(build_fluid, ws, job)
    _prob = fluid.get("problem") or {}
    if not fluid.get("ok") and _prob.get("users_to_settle") and str(fluid.get("code")) in ("two_fluids",):
        # the CAD kernel read the part's spaces apart and NO space holds an inlet and an outlet (INT-tmp16: a fed
        # space is meshed and the rest told, in fluid_solid): the wrap would read the same, so the hex core steps aside
        return await aside(str(fluid.get("code")), str(fluid.get("words") or FS.aside_words("occ_failed")),
                           {k: fluid.get(k) for k in ("faces", "volumes", "seconds", "notes", "problem")})
    if fluid.get("ok") and fluid.get("spaces_left_out"):
        # INT-tmp16: the spaces with no inlet and outlet of their own are told and left out (their openings as wall)
        told = {}
        for sp in fluid["spaces_left_out"]:
            said = str(sp.get("words") or "")
            await _tell(publish, said[:1].upper() + said[1:] + ".", "bodyfit:space-left-out")
            told.update({str(n): said for n in sp.get("openings") or []})
        rec = await asyncio.to_thread(leave_out_openings, ws, state, rec, told)
        if fluid.get("interior_point"):
            rec = {**rec, "interior_point": fluid["interior_point"]}
    held: Path | None = None
    kernel: dict = {}
    held_split: tuple[dict, dict, str] | None = None     # INT-tmp27: the wrap's passages, when read to weigh it
    if not fluid.get("ok") and str(fluid.get("code")) == "volume_off" and fluid.get("held_brep") \
            and (ws / FS.HELD_BREP).exists() and not fluid.get("spaces_left_out"):
        # INT-tmp27: the CAD kernel built a sound fluid the staged wall disagrees with - the staged wall is the one in
        # doubt, so it is not meshed (INT-tmp15 skipped); the inside wrap arbitrates
        held, kernel = await asyncio.to_thread(hold_staging, ws), dict(fluid)
    if not fluid.get("ok") and not tri_file and held is None:
        # INT-tmp15: BEFORE THE WRAP, the staged wall the INT-tmp1 way - the staging closed the fluid where the CAD
        # kernel could not build it from the faces (a rim no CAD lid spans, which the staging capped)
        why_k = str((fluid.get("problem") or {}).get("words") or "").strip().rstrip(".") or \
            str(fluid.get("words") or "").removeprefix(FS.ASIDE_LEAD).split(". The standard mesher")[0]
        from meshpipeline.cad.internal_surface import openings_left_as_wall
        k_code, told_before = fluid.get("code"), set(openings_left_as_wall(ws))
        got_tw = await asyncio.to_thread(triangle_wall_staging, ws, state, rec)
        if got_tw is not None:
            rec, fluid = got_tw
            fluid = {**fluid, "cad_kernel": {"code": k_code, "why": why_k}}
            lead = (why_k[:1].lower() + why_k[1:]) if why_k else "the CAD kernel could not build it"
            await _tell(publish, f"The fluid could not be built from your CAD's own faces ({lead}), so the hex core "
                                 "meshes the closed wall the staging made from your part instead.",
                        "bodyfit:triangle-wall")
            for name, said in openings_left_as_wall(ws).items():
                if name not in told_before:
                    await _tell(publish, said[:1].upper() + said[1:] + ".", "bodyfit:opening-left-as-wall")
    if not fluid.get("ok"):
        # INS-54: the CAD kernel could not build the fluid from the part's faces - the inside wrap builds its wall
        # from the part's own surface and the confirmed openings, and the hex core meshes that
        words = str(fluid.get("words") or FS.aside_words("occ_failed"))
        # the CAD kernel's own reason, with its part's numbers (its problem's words; the bare template never)
        why = str((fluid.get("problem") or {}).get("words") or "").strip().rstrip(".")
        if not why:
            why = words.removeprefix("Hex core stepped aside: ").split(". The standard mesher")[0]
        try:
            got = await LC.staged(ws, state, publish,     # INT-tmp13, as at the staging above
                                  lambda: _inside_wrap_staging(ws, state, f"the CAD kernel could not build it ({why})"))
        except Exception as exc:  # noqa: BLE001 - the wrap's own refusal (the user's to settle) is said instead
            from meshpipeline.cad.internal_surface import InternalSurfaceError
            if isinstance(exc, LC.LeakAsked):
                return await stop(STAGING_REFUSED)          # INT-tmp13: recorded with its two choices
            if isinstance(exc, InternalSurfaceError):
                from meshpipeline.cad.alpha_wrap.inside_stage import part_closed
                if part_closed(ws):
                    # INS-54: no way from the inlet to an outlet - a fact about the part: the run ends on it, said
                    from meshpipeline.cad.internal_surface import record_staging_stop
                    record_staging_stop(ws, "hex core", str(exc), way=STOP_WAYS["part_closed"])
                    await _tell(publish, str(exc), "bodyfit:part-closed")
                    return await stop(STAGING_REFUSED)
                return await aside("inside_wrap_refused", f"Hex core stepped aside: {exc} The standard mesher tries "
                                   "the part as it was staged.", {"problem": fluid.get("problem")})
            got = None
        if got is None and held is not None:
            # INT-tmp27: no wrap to weigh it against - the CAD kernel's sound fluid is meshed rather than nothing
            rec, fluid = await asyncio.to_thread(take_held, ws, held, kernel, None)
        elif got is None:
            # INS-53: the problem the stage shows (where it leaks, which inlet does not reach which outlet, which
            # opening could not be capped, which bodies overlap) goes with the step-aside sentence
            return await aside(str(fluid.get("code") or "occ_failed"), words,
                               {k: fluid.get(k) for k in ("faces", "volumes", "seconds", "notes", "problem")})
        else:
            rec = got
            fluid = _wrapped_fluid(ws)
            if held is not None and kernel_and_wrap_agree(kernel.get("volume_m3"), fluid.get("volume_m3")):
                # INT-tmp27: the same space by volume AND by its separate passages - where the wrap keeps apart what
                # the kernel's solid joins (a gap narrower than the wrap's reach: the lab, 0.1 mm at 1 cell across,
                # 1.7x the time), the wrap is meshed
                split = await passages_of(rec, fluid)
                if split[2] or spaces_count(split[1]) != spaces_count(kernel):
                    logger.info("bodyfit internal (%s): the wrap keeps %s space(s) apart where the CAD kernel has %s; "
                                "the wrap is meshed - job_id=%s", RULE_HELD_FLUID, spaces_count(split[1]),
                                spaces_count(kernel), job_id)
                    held_split = split
            if held is not None and held_split is None \
                    and kernel_and_wrap_agree(kernel.get("volume_m3"), fluid.get("volume_m3")):
                # INT-tmp27: the wrap and the CAD kernel built the same space: the kernel's solid (the CAD's own faces)
                rec, fluid = await asyncio.to_thread(take_held, ws, held, kernel, fluid.get("volume_m3"), rec)
                logger.info("bodyfit internal (%s): the CAD's own fluid is meshed - job_id=%s: %s", RULE_HELD_FLUID,
                            job_id, fluid["notes"][-1])
            else:
                from meshpipeline.cad.alpha_wrap.inside_stage import read_report
                for said in ((read_report(ws) or {}).get("left_out") or {}).values():
                    # INT-tmp19: an opening the wrap could not get into, left as wall; the rest is meshed
                    await _tell(publish, str(said)[:1].upper() + str(said)[1:] + ".", "bodyfit:opening-left-as-wall")
    if held is not None and held.exists():
        import shutil
        shutil.rmtree(held, ignore_errors=True)
    rec, fluid, refused = held_split if held_split is not None else await passages_of(rec, fluid)
    if refused and fluid.get("triangle_wall") and rec.get("source") != "inside_wrap" and wrap_not_tried(ws):
        # INT-tmp36: the staged wall meshed in the CAD fluid's place (INT-tmp15, INT-tmp1) reads an opening into
        # nothing: the inside wrap - the next way - builds the wall from the openings as marked before the run ends
        try:
            got_w = await LC.staged(ws, state, publish, lambda: _inside_wrap_staging(ws, state, WRAP_AFTER_PASSAGES_WHY))
        except Exception as exc:  # noqa: BLE001 - the wrap's own stop: the passage refusal below stands
            if isinstance(exc, LC.LeakAsked):
                return await stop(STAGING_REFUSED)          # INT-tmp13: recorded with its two choices
            logger.info("bodyfit internal (%s): the inside wrap did not settle it (%s: %s)", RULE_WRAP_AFTER_PASSAGES,
                        type(exc).__name__, str(exc)[:200])
            got_w = None
        if got_w:
            rec_w, fluid_w, refused_w = await passages_of(got_w, _wrapped_fluid(ws))
            if not refused_w:
                logger.info("bodyfit internal (%s): the inside wrap's wall is meshed instead - job_id=%s",
                            RULE_WRAP_AFTER_PASSAGES, job_id)
                await _tell(publish, "An opening of the wall staged from your part opened into nothing the mesh can "
                                     "fill, so the hex core meshes the wall built by wrapping your part's inside from "
                                     "the openings you marked instead.", "bodyfit:inside-wrap")
                rec, fluid, refused = rec_w, fluid_w, ""
    if refused:
        # the shared staging's own stop (an opening into nothing a mesh can fill), as every internal engine says it
        from meshpipeline.cad.internal_surface import record_staging_stop
        record_staging_stop(ws, "hex core", refused, way=STOP_WAYS["into_nothing"])
        await _tell(publish, refused[:1].upper() + refused[1:], "bodyfit:passages")
        return await stop(STAGING_REFUSED)
    unfed = unfed_spaces(fluid, rec)
    if unfed is not None:
        # INT-tmp16, on the staged wall's and the wrap's passages: no space joins an inlet to an outlet - said now,
        # with the way back to the openings, not after meshing pieces no flow case can be made of
        return await aside(unfed["code"], unfed["words"], {k: unfed[k] for k in ("problem", "choices", OC.WAY_KEY)})
    metal_at = await asyncio.to_thread(seed_in_metal, ws, rec, state)
    if metal_at is not None:
        # INT-tmp47: the ring binding and the wrap's seed search have had their go; the fluid still starts in the
        # part's metal - nothing is meshed, said in one sentence with the click back to the openings
        way = STOP_WAYS["seed_in_metal"]
        return await aside("seed_in_metal", SEED_METAL_WORDS,
                           {"problem": FS.problem_of("seed_in_metal", SEED_METAL_WORDS.removeprefix(FS.ASIDE_LEAD),
                                                     {"at_mm": metal_at, "rule": RULE_SEED_METAL}),
                            "choices": [dict(c) for c in way["choices"]], OC.WAY_KEY: dict(way)})
    from meshpipeline.engines.bodyfit import region_sanity as RS
    # INT-tmp41: the fluid region built, read against the part's inside - a token region is meshed, never passed clean
    region = await asyncio.to_thread(RS.check, ws, state, rec, fluid)
    plan = await asyncio.to_thread(plan_case, ws, state, rec, fluid)
    if plan is None:
        return await aside("no_field", FS.aside_words("seed_outside"))
    from meshpipeline.engines.bodyfit import plan as P
    # INT-tmp42 / INT-tmp48: no clock is written into the plan - its routes run while they progress
    plan = P.write_spec(ws, {**plan, "routes_alone": engine_named(state)})
    if fluid.get("spaces"):
        # INS-53 / LAD-cfd-25: separate spaces, each with its own inlet and outlet - meshed one by one, side by side
        plan = P.write_spec(ws, {**plan, "spaces": fluid["spaces"]})
    words = IP.plan_words(plan)
    logger.info("%s job_id=%s", words, job_id)
    if plan.get("wall_switch_words"):
        # CFDREQ-909: the run box says the resolved wall before the mesh is built
        await _tell(publish, str(plan["wall_switch_words"]), "bodyfit:wall-resolved")
    try:
        from meshpipeline.contracts import decision_record as dr
        dr.cite(job_id, stage="builder", decided="the hex core plan (inside)", value=words, rule=IP.RULE_SIZE,
                inputs={k: plan.get(k) for k in ("cells_across", "h_narrow_m", "h_max_m", "layers", "first_m",
                                                 "estimated_cells", "budget")},
                alternatives=["route A", "route B"], words=words)
    except Exception:  # noqa: BLE001 - a record never changes the build
        logger.debug("bodyfit internal: decision record not kept", exc_info=True)
    run.note_authoring()
    note_native_pass(ws, 1)
    # VER-mark26: the marks' asks go with the case - the step beside the mesher meets and measures them there
    from meshpipeline.engines.mark_rework import payload as mark_payload
    note_native_payload(ws, [m for m in [*PAYLOAD, *space_files(plan)] if (ws / m).exists()] + mark_payload(ws))
    await run.fence("start native mesh")
    from meshpipeline.contracts import mesh_design
    await mesh_design.apublish(publish, job_id=job_id, workspace=ws,
                               planned=(int(plan.get("estimated_cells") or 0), "cells"), attempt=1,
                               extra=P.design_facts(plan))
    meshing = getattr(publish, "ameshing", None)
    if meshing is not None:
        await meshing("bodyfit", 0, None, op_id="meshing:bodyfit:1")
    engine = get_engine("bodyfit")
    from meshpipeline.contracts import mesh_progress
    # ITS STEPS, LIVE (contracts/mesh_progress.relayed): the wall, the layers, the fill, as the mesher notes them
    with mesh_progress.relayed(publish, ws, 1, of=int(plan.get("estimated_cells") or 0) or None, unit="cells"):
        result = await asyncio.to_thread(
            run_off_the_wall, ws, lambda cap: engine.run_cartesian_mesh(ws, timeout=cap),
            engine="bodyfit", job_id=job_id)
    await run.fence("accept native mesh output")
    ok = result.get("rc") == 0
    surf = (result.get("bodyfit") or {}).get("surface") or {}
    # INS-54b: the CAD faces' wall WAS made but no route filled it with a single cell (b001_022, a fan: HXT, Delaunay
    # and the frontal filler all made nothing on it) - the same one try of the inside wrap's wall, never the end
    tried = [r for r in (result.get("bodyfit") or {}).get("routes") or [] if isinstance(r, dict)]
    unfilled = bool(surf.get("ok")) and bool(tried) and not any(int(r.get("cells") or 0) for r in tried)
    if not ok and rec.get("source") != "inside_wrap" and surf and (not surf.get("ok") or unfilled):
        # INS-54, ONE TRY: the CAD fluid was built but its faces could not be meshed (gmsh "Impossible to mesh periodic
        # surface" on closed faces: 145189, 147264's finer wall) - the inside wrap's wall is triangles remeshed by mmgs,
        # so gmsh never meshes those CAD faces; the hex core meshes that before it steps aside
        why_s = ("no route filled the wall" if unfilled
                 else " ".join(str(surf.get("why") or "the surface step stopped").split())[:200])
        logger.warning("bodyfit internal: the fluid's CAD faces could not be meshed (%s) - trying the inside wrap's "
                       "wall (INS-54) - job_id=%s", why_s, job_id)
        try:
            got = await asyncio.to_thread(_inside_wrap_staging, ws, state,
                                          "the wall built from your CAD's fluid faces could not be filled with cells"
                                          if unfilled else "the faces of the fluid built from your CAD could not be "
                                                           "meshed")
        except Exception:  # noqa: BLE001 - no wrap: the failure below stands as it was
            logger.info("bodyfit internal: the inside wrap did not build the wall", exc_info=True)
            got = None
        plan2 = None
        if got:
            got, fluid2, refused2 = await passages_of(got, _wrapped_fluid(ws))
            if not refused2 and unfed_spaces(fluid2, got) is not None:
                refused2 = "no space joins an inlet to an outlet"         # INT-tmp16: no flow case to mesh
            plan2 = None if refused2 else await asyncio.to_thread(plan_case, ws, state, got, fluid2)
            if plan2 is not None:
                region = await asyncio.to_thread(RS.check, ws, state, got, fluid2)      # INT-tmp41, on this region
            if plan2 is not None and fluid2.get("spaces"):
                plan2 = P.write_spec(ws, {**plan2, "spaces": fluid2["spaces"]})
            elif plan2 is not None:
                plan2 = P.write_spec(ws, {k: v for k, v in plan2.items() if k != "spaces"})
        if plan2 is not None:
            plan2 = P.write_spec(ws, {**plan2, "routes_alone": engine_named(state)})
            note_native_payload(ws, [m for m in [*PAYLOAD, *space_files(plan2)] if (ws / m).exists()]
                                + mark_payload(ws))
            await _tell(publish, ("The wall built from the fluid's own faces could not be filled with cells"
                                  if unfilled else "The fluid's own faces could not be meshed")
                        + ", so the hex core meshes the wall built by wrapping your part's inside instead.",
                        "bodyfit:inside-wrap")
            with mesh_progress.relayed(publish, ws, 2, of=int(plan2.get("estimated_cells") or 0) or None,
                                       unit="cells"):
                result = await asyncio.to_thread(
                    run_off_the_wall, ws, lambda cap: engine.run_cartesian_mesh(ws, timeout=cap),
                    engine="bodyfit", job_id=job_id)
            await run.fence("accept native mesh output")
            ok = result.get("rc") == 0
            logger.info("bodyfit internal: the inside wrap's wall (after the CAD faces failed): %s",
                        "delivered" if ok else "no mesh either")
    if ok:
        await tell_local_fixes(ws, result, publish)
        if region.get("words"):
            # INT-tmp41: delivered, with the problem said first (the verdict's first row holds it: never a clean pass)
            await _tell(publish, str(region["words"]), "bodyfit:region")
    run.note_native_run(produced_usable_mesh=ok)
    if ok:
        pick = (result.get("bodyfit") or {}).get("pick") or {}
        (ws / OUTCOME_FILE).write_text(json.dumps(pick, default=str))
        logger.info("bodyfit internal: delivered route %s - %s", pick.get("route"), pick.get("why"))
        if pick.get("route") == "iB":
            await _tell(publish, "The hex core mesh: " + str(pick.get("why")) + ".", "bodyfit:route")
        await say_core_jump(ws, result, publish)
    else:
        tail = str(result.get("log_tail") or "").strip().splitlines()
        logger.warning("bodyfit internal: the mesher failed - job_id=%s rc=%s: %s", job_id, result.get("rc"),
                       tail[-1] if tail else "")
        for r in ((result.get("bodyfit") or {}).get("routes") or []):
            # each route's own end, for the record (which route stopped where)
            logger.warning("bodyfit internal: route %s - %s", r.get("route"), {k: r.get(k) for k in (
                "why", "mesh_ok", "fatal", "failed_checks", "severe_non_ortho_faces", "layer_area_full_pct", "cells",
                "snappy_rc", "seconds") if r.get(k) not in (None, [], "")})
    await run.fence("deliver builder outcome")
    outcome = run.outcome(produced_deliverable=ok, exhausted=not ok, failure_marker="" if ok else BUILD_FAILED)
    return outcome.produced_deliverable, (outcome.terminal_value or BUILD_FAILED), outcome


__all__ = ["BUILD_FAILED", "MAX_FACES", "PAYLOAD", "STAGING_REFUSED", "STEPPED_ASIDE",
           "build_fluid", "closed_volume", "drive", "fluid_job", "plan_case", "plan_field",
           "solid_passage_field", "stage"]
