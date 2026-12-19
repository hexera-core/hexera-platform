# Responsibility: Hold the measured quality limits a delivered mesh is judged against, per engine and purpose, and turn a mesh's measured numbers into the inputs of the verdict rule (docs/RULES.md VER-1..4).
# Owns: the production-limit table (VER-2), the gating rows read from each engine's criteria (VER-1), and the one function that reads a manifest's quality record into verdict inputs.
# Boundaries: pure over the manifest and plain facts. It measures nothing and decides nothing itself: contracts/decision_record.verdict decides from the inputs built here, and nothing a review said is ever an input.
# Collaborates with: engines/<engine>/criteria.py (the gating rows), engines/quality_criteria (evaluates them), engines/passage_flow (the resolution floor), contracts/decision_record (the verdict rule), application/final_result (calls inputs_for at the end of a run).
"""THE MEASURED LIMITS A DELIVERED MESH IS JUDGED AGAINST.

Two kinds of row:

* GATING rows (VER-1) are each engine's own criteria (engines/<engine>/criteria.py) marked gating.
  The executor already refuses a mesh that fails one; they are read again here so the verdict can
  be re-derived from the numbers alone.
* PRODUCTION limits (VER-2) are the table below. A valid mesh that misses one is delivered with
  concerns, and each miss is listed as measured vs limit. Every row names its source.

A row applies to the engines it lists and, when it names topologies, only to those flows. A row
whose number was not measured is listed as unmeasured and decides nothing. No row may name a
file, a part or a model: limits are general, or they are not limits.
"""
from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from meshpipeline.contracts import quality_limits as _QL
from meshpipeline.engines.size_smoothness import WALL_FRONT_LIMIT as _SIZE_FRONT_LIMIT

#: LAD-cfd-tmp5: layer_census.CORE_JUMP_WARN, stated here as a number so this table imports nothing heavy (a test
#: holds the two equal)
_CORE_JUMP_WARN = 5.0

#: the OpenFOAM-family engines that report checkMesh's non-orthogonality and skew on a hex mesh
_OPENFOAM_HEX = ("snappy", "cfmesh", "snappy_multiregion")
#: the engines that build one connected fluid region (a second region is a disconnected one)
_ONE_REGION = ("snappy", "cfmesh", "gmsh", "vmtk", "bodyfit")
#: the engines whose internal meshes the resolution floor measures (engines/passage_flow)
_PASSAGE_MEASURED = ("snappy", "cfmesh", "gmsh", "vmtk", "netgen")
#: every flow engine
_ALL = ("snappy", "cfmesh", "snappy_multiregion", "snapgrid", "gmsh", "vmtk", "netgen", "bodyfit")
_CFD = ("external", "internal")

_CHECKMESH = "https://doc.cfd.direct/openfoam/user-guide-v12/mesh-description (checkMesh warns above 70 degrees)"
#: VER-2's one non-orthogonality bar for every flow mesh (degrees; VER-new2: one number, contracts/quality_limits) and
#: its row's label
NON_ORTHO_LIMIT = _QL.NON_ORTHO_LIMIT
NON_ORTHO_LABEL = "Worst face non-orthogonality"
#: past this a solver's non-orthogonal correction no longer holds the solution (the row's words say so)
NON_ORTHO_SOLVER_CEILING = _QL.NON_ORTHO_SOLVER_CEILING
#: every flow engine whose mesh is a finite-volume mesh judged by checkMesh's measure, gmsh aside (it also builds FEA
#: meshes, so its row names the flows)
_FLOW_FV = ("snappy", "cfmesh", "snappy_multiregion", "netgen", "vmtk", "bodyfit", "snapgrid")
#: VER-26's flow meshers: every finite-volume flow engine but the snap-grid engine, whose electronics grids step their
#: cells at thin layers by design (its limit is stated once, in engines/size_smoothness)
_FLOW_SMOOTH = ("snappy", "cfmesh", "snappy_multiregion", "netgen", "vmtk", "bodyfit")
#: the keys the engines record their count of faces past 70 degrees under (checkMesh's "severely non-orthogonal")
_OVER_70_KEYS = ("severe_non_ortho_faces", "non_ortho_faces_over_70", "nonortho_over_70")


@dataclass(frozen=True)
class Limit:
    """One production limit (VER-2): `key` measured `op` `limit`, on these engines and flows."""
    key: str
    label: str
    op: str
    limit: Any
    engines: tuple[str, ...]
    #: the flow topologies it applies to; () = every one
    topologies: tuple[str, ...] = ()
    #: applies only when the approved plan builds prism layers
    needs_layers: bool = False
    source: str = ""

    def applies(self, engine: str, topology: str, layers_planned: bool) -> bool:
        if engine not in self.engines:
            return False
        if self.topologies and topology not in self.topologies:
            return False
        return layers_planned or not self.needs_layers


#: THE PRODUCTION LIMITS (VER-2), per engine and purpose.
PRODUCTION_LIMITS: tuple[Limit, ...] = (
    # ONE BAR FOR EVERY FLOW MESH (VER-2): the worst face non-orthogonality at most 70 degrees, whoever built it - the
    # hex meshers, Netgen's and VMTK's tetrahedra with prisms (VMTK reads it off its own record, measured as checkMesh
    # measures it: engines/vmtk/vmtk_runner.check_mesh), the CAD-fitted mesher, the snap-grid engine, and gmsh on a
    # flow (its FEA meshes are judged by the FEA rows). The CAD-fitted mesher had no row: a grounded part delivered at
    # 86.6 degrees (462 faces past 70) read as a measured pass (combined-branch smoke, 1 Dec); gmsh's was 85.
    Limit("max_non_ortho", NON_ORTHO_LABEL, "<=", NON_ORTHO_LIMIT, _FLOW_FV, source=_CHECKMESH),
    Limit("max_non_ortho", NON_ORTHO_LABEL, "<=", NON_ORTHO_LIMIT, ("gmsh",), topologies=_CFD,
          source=_CHECKMESH + "; gmsh on a flow (its own gating bar stays 85: engines/gmsh/criteria.py)"),
    Limit("skew_fraction", "Share of skewed faces", "<=", 5e-4, ("snappy", "cfmesh"),
          source="checkMesh's skewness bars (maxInternalSkewness 4, maxBoundarySkewness 20) as a "
                 "share of all faces (engines/snappy/criteria.py): a production limit on a sound "
                 "mesh, never a validity bar (LAD-cfd-3); cfMesh often does not report it"),
    Limit("layer_coverage_pct", "Wall covered by prism layers (percent)", ">=", 80.0,
          ("snappy", "cfmesh", "snappy_multiregion", "vmtk", "netgen"), needs_layers=True,
          source="Hexera lab history: under 80% coverage, wall shear and y+ are unreliable on a "
                 "material share of the wall"),
    Limit("layers_short", "Prism layers built short of the layers asked for", "<=", 0,
          ("cfmesh",), needs_layers=True,
          source="engines/layer_census.py (layers in the meshDict vs the layers the request asked)"),
    Limit("regions", "Connected cell regions", "<=", 1, _ONE_REGION,
          source="checkMesh's region count: a second region is cut off from the flow"),
    Limit("passage_cells_across", "Cells across the narrowest passage (5th percentile)", ">=",
          None, _PASSAGE_MEASURED, topologies=("internal",),
          source="engines/passage_flow.judge_resolution (the floor the gate uses; narrow side "
                 "passages it set aside are listed here)"),
    Limit("requirement_near_misses", "Stated requirements met", "<=", 0, _ALL,
          source="the executor's measured requirement checks (requirement_caveats)"),
    Limit("size_concerns", "A believable size for what it is", "<=", 0, _ALL,
          source="contracts/unit_plausibility (the delivered body's size against what it is)"),
    # VER-26: HOW EVENLY THE CELL SIZE CHANGES, for every flow mesher (engines/size_smoothness): the share of the wall's
    # area by a size jump across flat wall that no feature of the part calls for. Angle and skewness never see it: a
    # cfMesh elbow whose wall was a patchwork of fine and coarse slabs, borders stair-stepped across flat faces, read
    # "passed" (dev-areen, 1 Dec)
    Limit("size_smoothness", "Wall where the cell size jumps in patches, with no feature of the part to call for it (share of its area)", "<=",
          _SIZE_FRONT_LIMIT, _FLOW_SMOOTH,
          source="docs/RULES.md VER-26 (engines/size_smoothness.py: wall faces 1.6x apart in size on flat wall, no "
                 "face turned 30 degrees nor the rim within 8 cells; board meshes 0-1.4%, a box-refined patchwork "
                 "13.4%)"),
    Limit("size_smoothness", "Wall where the cell size jumps in patches, with no feature of the part to call for it (share of its area)", "<=",
          _SIZE_FRONT_LIMIT, ("gmsh",), topologies=_CFD,
          source="docs/RULES.md VER-26 (engines/size_smoothness.py); gmsh on a flow"),
    # LAD-cfd-tmp5: THE JUMP FROM THE WALL LAYERS TO THE CELLS OVER THEM, held to the product's own warning (layer_census
    # .CORE_JUMP_WARN): the reducer pipe with 5 layers from 0.05 mm typed read "Passed" and "Quality looks good" beside
    # its own "a jump over 5 times can spoil the flow" at 13 times (user walk, 4 Dec, s10)
    Limit("layer_to_core_jump", "Cells just above the wall layers, times the last layer's height (middle value)", "<=",
          _CORE_JUMP_WARN, ("bodyfit",), needs_layers=True,
          source="engines/layer_census.core_jump (the cell over each whole stack's last layer, by its height; the "
                 "CFD board's last-layer-to-core band starts at 0.3 by volume, about 5 by height)"),
    Limit("cad_fidelity_concerns", "Follows the CAD it was built from (measures missed)", "<=", 0,
          ("snappy", "cfmesh", "gmsh"), topologies=_CFD,
          source="engines/cad_fidelity.py (wall within a cell of the CAD, the CAD reached, the "
                 "volume and each opening against the CAD; a mesh that is not the part is "
                 "refused by its gate, VER-4)"),
)


def _num(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v)


def _layers_short(quality: Mapping) -> float | None:
    asked, built = _num(quality.get("layers_requested")), _num(quality.get("layers_in_meshdict"))
    if asked is None or built is None:
        return None
    return max(0.0, asked - built)


def _passage(quality: Mapping) -> tuple[float | None, float | None]:
    """(cells across the narrowest passage the flow must use, the floor) - the resolution floor's
    own reading. Where it set narrow side passages aside, their figure is the one measured here."""
    from meshpipeline.engines.passage_flow import judge_resolution
    v = judge_resolution(dict(quality))
    if v.scope == "unmeasured":
        return None, v.floor
    if v.scope == "main" and v.side:
        raw = v.side.get("cells_across")
        side = _num(raw.get("p05")) if isinstance(raw, Mapping) else None
        return (side if side is not None else v.cells_across), v.floor
    return v.cells_across, v.floor


def non_ortho_words(quality: Mapping, measured: Any, limit: Any) -> str:
    """VER-2's non-orthogonality row, said in the row's own form with what the number alone leaves out: how many
    faces are past the limit and, past NON_ORTHO_SOLVER_CEILING, that a solver's correction no longer holds there.
    "" when the worst face meets the limit, was not measured, or there is nothing to add (no count, under the
    ceiling: the generic row says it)."""
    worst, lim = _num(measured), _num(limit)
    if worst is None or lim is None or worst <= lim:
        return ""
    count = next((int(v) for v in (_num(quality.get(k)) for k in _OVER_70_KEYS) if v is not None), None)
    past = worst > NON_ORTHO_SOLVER_CEILING
    if not count and not past:
        return ""
    said = f"{NON_ORTHO_LABEL}: measured {worst:.1f}, limit at most {lim:.0f}"
    if count:
        said += f" ({count:,} face{'s' if count != 1 else ''} past it)"
    if past:
        said += (f" - past {NON_ORTHO_SOLVER_CEILING:.0f} degrees a solver's non-orthogonal correction no longer holds "
                 "the solution there")
    return said


def wall_treatment(quality: Mapping) -> str:
    """The wall treatment the delivered mesh was built for ("resolved", "functions", or ""), read off
    the y+ row of its requirements record (CFDREQ-13's wording: "a resolved wall: ...", "wall
    functions: ...")."""
    req = quality.get("requirements")
    rows = req.get("rows") if isinstance(req, Mapping) else None
    for r in rows or ():
        # CFDREQ-new13: a typed first layer's row states the wall it really makes (cfd_requirements._typed_first_row)
        if (isinstance(r, Mapping) and r.get("field") == "layers:first_height"
                and r.get("treatment") in ("resolved", "functions")):
            return str(r["treatment"])
    for r in rows or ():
        if not isinstance(r, Mapping) or r.get("field") != "layers:y_plus":
            continue
        text =f"{r.get('delivered') or ''} {r.get('asked') or ''}".lower()
        # (a row the reading wrote says "y+ estimate of about 1"; older saved rows said "y+ about 1")
        if "resolved wall" in text or re.search(r"y\+ (estimate of )?about 1(?![\d.])", text):
            return "resolved"
        if "wall functions" in text:
            return "functions"
    return ""


def coverage_words(quality: Mapping, measured: Any, limit: Any) -> str:
    """THE PARTIAL WALL TREATMENT, SAID PLAINLY (rulebook 75): when the layers do not cover the wall, the
    line names the treatment the wall was built for, how much of the wall it reached, and what the first
    cell is where the layers did not grow - the wall's own cell. "" when coverage meets the limit or the
    treatment is not known (the generic row stands)."""
    if quality.get("layer_coverage_basis") == "first_cell_unmeasured":
        # RUN-19: a wall-function wall whose first cells were not measured - said, never judged on the layer count
        from meshpipeline.engines.cfd_requirements import unmeasured_words
        said = unmeasured_words(quality)
        return said[0].upper() + said[1:] if said else ""
    try:
        got, lim = float(measured), float(limit)
    except (TypeError, ValueError):
        return ""
    if quality.get("layer_coverage_basis") == "first_cell":
        # CFDREQ-52: a wall-function ask is judged on the first cell - said met or not, with the thin parts apart
        from meshpipeline.engines.cfd_requirements import treated_words
        said = treated_words(quality)
        if said:
            return (f"Wall functions need the first cell at the height asked: the wall is treated on {got:.0f}% "
                    f"(we aim for at least {lim:.0f}%) - " + said)
    if got >= lim:
        return ""
    tall = _by_height(quality, got, lim)
    if tall:
        return tall
    cut = _cut_stacks(quality, got)
    if cut:
        return cut
    kind = wall_treatment(quality)
    if not kind:
        return ""
    sd = quality.get("surface_deviation")
    cell = _num(sd.get("cell_size_m")) if isinstance(sd, Mapping) else None
    where = (f"; elsewhere the first cell is the wall's own cell, about {cell * 1e3:.3g} mm"
             if cell else "; elsewhere the first cell is the wall's own cell")
    if kind == "resolved":
        return (f"The resolved wall (y+ estimate of about 1) has its layers on {got:.0f}% of the wall{where}, so y+ "
                f"there is well above 1 (we aim for layers on at least {lim:.0f}%)")
    return (f"The wall-function layers are on {got:.0f}% of the wall{where}, where y+ is set by that cell "
            f"instead (we aim for layers on at least {lim:.0f}%)")


def _by_height(quality: Mapping, got: float, lim: float) -> str:
    """CFDREQ-14, SAID: the coverage counted at the planned first layer height (engines/layer_census), with the
    wall's first cell as built. "" when the coverage was not counted by height."""
    if quality.get("layer_coverage_basis") != "height":
        return ""
    plan, first = _num(quality.get("layer_first_planned_m")), _num(quality.get("layer_first_cell_m"))
    if not plan:
        return ""
    kind = wall_treatment(quality)
    what = ("The resolved wall (y+ estimate of about 1)" if kind == "resolved" else
            "The wall-function layers" if kind else "The wall's layers")
    said = f"{what} were planned with a first layer {plan * 1e3:.3g} mm high; layers that thin stand on {got:.0f}% " \
           "of the wall"
    shape = _num(quality.get("layer_coverage_shape_pct"))
    if shape is not None and shape >= got + 10.0:
        said += f" (cells shaped like layers line {shape:.0f}%, but thicker than planned)"
    if first:
        said += f", and the wall's first cell is {first * 1e3:.3g} mm (median)"
        if first > 1.5 * plan:
            said += f", {first / plan:.3g} times the plan, so y+ there is that many times higher"
    return said + f" (we aim for layers on at least {lim:.0f}%)"


#: Faces that kept an extrusion this many points past the layer cells kept read as stacks cut short, not as walls
#: without layers
CUT_STACK_GAP = 20.0


def _cut_stacks(quality: Mapping, cells_pct: float) -> str:
    """THE STACK CUT SHORT, SAID AS THAT (rulebook 75): snappyHexMesh kept an extrusion on most wall faces but
    only a few of the layers asked - a rotor extruded on 88% of its faces kept 5.4 of 19 layers (28% of the layer
    cells), so its first cell was about 12 times the planned height. "" when the faces and the cells agree."""
    faces = _num(quality.get("layer_faces_extruded_pct"))
    if faces is None or faces < cells_pct + CUT_STACK_GAP:
        return ""
    per = quality.get("per_patch_layers")
    rows = [v for v in per.values() if isinstance(v, Mapping)] if isinstance(per, Mapping) else []
    kept: list[tuple[float, float]] = []
    for v in rows:
        k, t = _num(v.get("layers")), _num(v.get("target"))
        if k is not None and t:
            kept.append((k, t))
    count = (f", but only {min(k for k, _ in kept):.1f} of the {max(t for _, t in kept):.0f} layers asked on "
             "average" if kept else ", but only part of the layers asked")
    return (f"The layers grew on {faces:.0f}% of the wall faces{count} ({cells_pct:.0f}% of the layer cells): "
            "the stacks were cut short, and the mesher thickened the layers it kept, so the first cell is thicker "
            "than planned there")


#: VER-13: separate passages side by side are held to their own count of regions; openings left unmeshed are told
SIDE_BY_SIDE_RULE = "VER-13"
#: VER-24: every opening the user confirmed is a boundary of the delivered mesh (a patch with faces), else no pass
OPENINGS_MESHED_RULE = "VER-24"
#: VER-25: a mesh built on a staged wall that does not match the part's own faces is no pass
WALL_MATCHES_PART_RULE = "VER-25"
#: VER-25: the staged inside and the fluid built from the part's own faces are the same space within this share
STAGED_FLUID_BAND = 0.05
#: VER-25: the engines whose internal mesh is built on the fluid from the part's own faces, not on the staged wall
CAD_FLUID_ENGINES = ("bodyfit",)


def staged_fluid_off(quality: Mapping) -> float | None:
    """VER-25: how far the staged inside's volume is off the fluid built from the part's own faces, as a share of the
    latter (+ larger, - smaller); None unless both were measured."""
    c, s = _num(quality.get("cad_fluid_volume_m3")), _num(quality.get("staged_fluid_volume_m3"))
    if c is None or s is None or c <= 0.0 or s <= 0.0:
        return None
    return (s - c) / c


def wall_matches_row(quality: Mapping, engine: str) -> dict | None:
    """VER-25: the row holding the mesh's wall to the part's own faces, on an internal flow with both volumes; a mesh
    built on the staged wall more than STAGED_FLUID_BAND off the CAD's fluid misses it (139975 on the CFD board: a
    tube's 0.5 mm metal staged as fluid, 757 mm3 against 588, and today's product passed it)."""
    off = staged_fluid_off(quality)
    if off is None:
        return None
    on_cad = str(engine or "") in CAD_FLUID_ENGINES
    c, s = float(quality["cad_fluid_volume_m3"]), float(quality["staged_fluid_volume_m3"])
    row = {"key": "wall_matches_part", "op": "<=", "limit": round(STAGED_FLUID_BAND * 100.0, 1),
           "measured": 0.0 if on_cad else round(abs(off) * 100.0, 1),
           "label": "The mesh's wall is the part's own faces (staged inside against the CAD's fluid, %)",
           "source": "docs/RULES.md VER-25", "rule": WALL_MATCHES_PART_RULE}
    if abs(off) > STAGED_FLUID_BAND:
        if on_cad:
            row["said"] = (f"The staged inside differs from the fluid built from your part's own faces by about "
                           f"{abs(off) * 100.0:.0f}%; this mesh was built on the part's own faces")
        elif s > c:
            row["said"] = ("The wall this mesh was built on does not match the part's own faces: about "
                           f"{(s - c) / s * 100.0:.0f}% of its volume is the part's material")
        else:
            row["said"] = ("The wall this mesh was built on does not match the part's own faces: about "
                           f"{(c - s) / c * 100.0:.0f}% of the part's fluid is missing from it")
    return row


#: INT-tmp41: a fluid region that is plainly not the part's inside is delivered, never passed clean
REGION_INSIDE_RULE = "INT-tmp41"


def region_inside_row(quality: Mapping) -> dict | None:
    """INT-tmp41: the row holding the fluid meshed to the part's inside (engines/bodyfit/region_sanity), present only
    when the region's check found a problem: it misses, said in the check's own words, with its one-click way back."""
    codes = quality.get("region_not_inside")
    if not isinstance(codes, (list, tuple)) or not codes:
        return None
    said = [str(w).rstrip(".") + "." for w in quality.get("region_not_inside_words") or () if str(w)]
    row = {"key": "region_is_inside", "op": "empty", "limit": [], "measured": _plain(list(codes)),
           "label": "The fluid meshed is the space inside your part", "source": "docs/RULES.md INT-tmp41",
           "rule": REGION_INSIDE_RULE}
    if said:
        row["said"] = " ".join(said)
    choices = [c for c in quality.get("region_choices") or () if isinstance(c, Mapping)]
    if choices:
        row["choices"] = [dict(c) for c in choices]
    return row


def openings_not_reached(quality: Mapping, patch_face_counts: Mapping | None, told: Sequence[str] = ()) -> list[str]:
    """VER-24: the confirmed openings (the staging's measured openings, quality "port_openings_m2") with no face in the
    delivered mesh, those already told as unmeshed (VER-13, INS-40) aside. [] when either record is missing."""
    ports = quality.get("port_openings_m2")
    if not isinstance(ports, Mapping) or not isinstance(patch_face_counts, Mapping):
        return []
    skip = {str(n) for n in told or ()}
    return sorted(str(n) for n in ports if str(n) not in skip and int(patch_face_counts.get(n) or 0) <= 0)


def _side_by_side(quality: Mapping) -> int:
    """VER-13: how many separate passages the mesh was meshed as, side by side (engines/manifest records it from the
    case's passages record); 1 when it is one passage or not recorded."""
    n = _num(quality.get("passages_side_by_side"))
    return int(n) if n is not None and n >= 1 else 1


def _cad_fidelity_concerns(quality: Mapping) -> int | None:
    """How many of the CAD fidelity measures missed their bar (engines/cad_fidelity.py); None when
    the check did not run or could not measure."""
    from meshpipeline.engines.cad_fidelity import CONCERN, REBUILD, RECORD_KEY, UNMEASURED
    rec = quality.get(RECORD_KEY)
    if not isinstance(rec, Mapping) or rec.get("verdict") in (None, UNMEASURED):
        return None
    verdicts = rec.get("verdicts")
    if not isinstance(verdicts, Mapping):
        return None
    return sum(1 for v in verdicts.values() if v in (CONCERN, REBUILD))


def _measured(key: str, quality: Mapping, facts: Mapping) -> Any:
    if key == "layers_short":
        return _layers_short(quality)
    if key == "cad_fidelity_concerns":
        return _cad_fidelity_concerns(quality)
    if key in ("requirement_near_misses", "size_concerns"):
        return facts.get(key)
    if key == "size_smoothness":
        from meshpipeline.engines.size_smoothness import front_share
        return front_share(quality)
    if key == "layer_to_core_jump":
        rec = quality.get(key)
        return _num(rec.get("median")) if isinstance(rec, Mapping) else None
    return quality.get(key)


def limits_for(engine: str, topology: str, *, layers_planned: bool) -> tuple[Limit, ...]:
    """The production limits that apply to this engine and flow."""
    rows = [lim for lim in PRODUCTION_LIMITS if lim.applies(engine, topology, layers_planned)]
    return tuple(rows)


def production_limit(key: str, engine: str, topology: str = "", *, layers_planned: bool = False) -> Any:
    """The number the verdict holds `engine`'s mesh to on `key` (the first PRODUCTION_LIMITS row that applies), or
    None when no row does. The one place a mesher reads the verdict's own bar from, so the two never part
    (LAD-cfd-15: the cfMesh rescue fires at the verdict's max_non_ortho)."""
    return next((lim.limit for lim in limits_for(engine, topology, layers_planned=layers_planned)
                 if lim.key == key), None)


def _declared_advisory(engine: str) -> list[dict]:
    """The advisory rows an engine's own criteria declare as lists that must be empty (the
    snap-grid engine's thin-layer and resolution shortfalls): production limits as declared. The
    numeric advisory rows are not read: their limits are the table's, stated once."""
    from meshpipeline.engines.quality_criteria import criteria_for
    try:
        crit = criteria_for(engine)
    except Exception:  # noqa: BLE001 - an unknown engine declares nothing
        return []
    return [{"key": c.key, "label": c.label, "op": c.op, "limit": c.threshold,
             "source": f"engines/{engine}/criteria.py"}
            for c in crit if not c.gating and c.op == "empty"]


def gating_rows(engine: str, manifest: Mapping) -> list[dict]:
    """The engine's own gating criteria, measured on the manifest (VER-1). The build-time rows
    (exit code, time-out) describe a process that has exited; the executor judged them."""
    from meshpipeline.engines.quality_criteria import (
        BUILD_TIME_KEYS,
        criteria_for,
        measurements_from_manifest,
    )
    try:
        crit = criteria_for(engine)
        measured = measurements_from_manifest(dict(manifest))
    except Exception:  # noqa: BLE001 - an engine that cannot be read leaves validity to the gates
        return []
    # NODE-1 (clean-out batch 1, commit 2): EVERY MESH, FEA OR FLOW, IS HELD TO VALIDITY ONLY. An engine's quality
    # rows (gmsh's shape floor and non-orthogonality, VMTK's sliver floor, the multi-region skew share) are notes on a
    # delivered mesh (demoted_rows), never a gate - PLAN-fea-8 / NODE-4 did this for FEA alone, so a valid flow mesh
    # still failed on a row an FEA mesh only noted (inventory A4, A5, A12, A13). A signed shape row gates only at 0
    # (an inverted or zero-volume element); its own floor is a note.
    rows = []
    for c in crit:
        if not c.gating or c.key in BUILD_TIME_KEYS:
            continue
        if c.key in VALIDITY_ROWS:
            rows.append({"key": c.key, "label": c.label, "op": c.op, "limit": c.threshold,
                         "measured": measured.get(c.key)})
        elif c.key in SIGNED_ROWS:
            rows.append({"key": c.key, "label": f"{c.label} above zero (no inverted element)", "op": ">",
                         "limit": 0.0, "measured": measured.get(c.key)})
    from meshpipeline.contracts.mesh_purpose import is_fea_mesh
    if not is_fea_mesh(manifest.get("quality")) and measured.get("max_non_ortho") is not None:
        # LAD-cfd-11: on a flow mesh, non-orthogonality the solver will not run is validity (solver-unsafe); the
        # engine's own lower bar stays a note (demoted_rows)
        from meshpipeline.pipeline.engine_fallback import SOLVER_HARD_NON_ORTHO
        rows.append({"key": "solver_safe_non_ortho", "label": "worst face non-orthogonality the solver can run",
                     "op": "<=", "limit": SOLVER_HARD_NON_ORTHO, "measured": measured.get("max_non_ortho")})
    return rows


def demoted_rows(engine: str, manifest: Mapping) -> list[dict]:
    """NODE-1: an engine's gating criteria that are not validity - said as note rows of the verdict (a miss is
    "delivered with notes"), with the engine's own bar and source."""
    from meshpipeline.engines.quality_criteria import BUILD_TIME_KEYS, criteria_for, measurements_from_manifest
    try:
        crit = criteria_for(engine)
        measured = measurements_from_manifest(dict(manifest))
    except Exception:  # noqa: BLE001 - an engine that cannot be read declares nothing
        return []
    return [{"key": c.key, "label": c.label, "op": c.op, "limit": c.threshold, "measured": _plain(measured.get(c.key)),
             "source": f"engines/{engine}/criteria.py", "rule": "NODE-1"}
            for c in crit if c.gating and c.key not in BUILD_TIME_KEYS and c.key not in VALIDITY_ROWS]


#: NODE-1: the gating rows that are validity - broken cells, no body wall, a lost region, a non-conformal interface,
#: an empty mesh. Every other gating criterion is a note (demoted_rows). Same set as pipeline/engine_fallback's
#: VALIDITY_CHECKS, which judges the executor's refusals by it.
VALIDITY_ROWS = frozenset({"fatal", "inverted", "fea_inverted", "wall_faces", "regions_missing", "interface_ok",
                           "cells"})
#: Shape rows that gate only at 0 (an inverted or zero-volume element); their floors above 0 are notes.
SIGNED_ROWS = frozenset({"min_sicn", "sicn", "min_quality", "min_scaled_jacobian"})
#: Gating rows an FEA mesh does not gate on (NODE-4). Since NODE-1 no mesh gates on them, FEA or flow.
FEA_NOTE_ONLY = ("elements_under_floor", "max_non_ortho")


def inputs_for(*, engine: str, topology: str, manifest: Mapping | None, valid: bool,
               failed_gate: str = "", layers_planned: bool = False,
               requirement_near_misses: int = 0, size_concerns: int = 0,
               notes: Sequence[Any] = ()) -> dict:
    """The verdict rule's inputs (contracts/decision_record.verdict) for one delivered mesh: every
    row with its measured number, its limit and its source. Same numbers in, same inputs out."""
    mf = manifest if isinstance(manifest, Mapping) else {}
    raw = mf.get("quality")
    quality: Mapping = raw if isinstance(raw, Mapping) else {}
    facts = {"requirement_near_misses": int(requirement_near_misses or 0),
             "size_concerns": int(size_concerns or 0)}
    limits: list[dict] = []
    for lim in limits_for(engine, topology, layers_planned=layers_planned):
        label = lim.label
        if lim.key == "passage_cells_across":
            measured, floor = _passage(quality)
            limit: Any = floor
        else:
            measured, limit = _measured(lim.key, quality, facts), lim.limit
        side = _side_by_side(quality) if lim.key == "regions" else 1
        if side > 1:
            # VER-13: separate passages meshed side by side are separate flow volumes by the CAD's own truth (INS-39
            # read which opening is in which); the limit is the passages the plan meshed, never one
            limit = side
            label = f"{lim.label} (the plan meshed {side} separate passages side by side)"
        rule = {"rule": SIDE_BY_SIDE_RULE} if side > 1 else {}
        row = {"key": lim.key, "label": label, "op": lim.op, "limit": limit,
               "measured": _plain(measured), "source": lim.source, **rule}
        if lim.key == "max_non_ortho":
            said = non_ortho_words(quality, measured, limit)
            if said:
                row["said"] = said
        _got, _lim = _num(measured), _num(limit)
        if lim.key == "size_smoothness" and _got is not None and _lim is not None and _got > _lim:
            from meshpipeline.engines.size_smoothness import words as _smooth_words
            row["said"] = _smooth_words(_got, _lim)
            row["rule"] = "VER-26"
        if lim.key == "layer_coverage_pct":
            if quality.get("layer_coverage_basis") in ("first_cell", "first_cell_unmeasured"):
                row["label"] = "Wall with its first cell at the height asked, or smaller where the part is thin (percent)"
            said = coverage_words(quality, measured, limit)
            if said:
                row["said"] = said
        if side > 1 and _num(measured) is not None and _num(measured) == side:
            row["said"] = (f"The part has {side} separate flow volumes that do not connect in the CAD; each is "
                           f"meshed, side by side, one cell region per volume ({side} regions)")
        limits.append(row)
    told = quality.get("openings_not_meshed")
    # INT-tmp9: openings the problems-to-fix record carries are said there, not here (still told for VER-24 below)
    carried = set(quality.get("openings_as_problems") or ())
    if isinstance(told, (list, tuple)) and [n for n in told if n not in carried]:
        # VER-13: the openings the staging left unmeshed (INS-40: a cavity no inlet opens into) are told on the
        # verdict, never silently met - a concern in the words the user was told before meshing
        said = " ".join(str(w)[0].upper() + str(w)[1:] + "." for w in quality.get("openings_not_meshed_words") or ()
                        if str(w) and not any(f"'{n}' you placed" in str(w) for n in carried))
        limits.append({"key": "openings_not_meshed", "op": "empty", "limit": [],
                       "measured": _plain([n for n in told if n not in carried]),
                       # INT-tmp9: also an opening that matches no opening of the part, left as wall
                       "label": "Openings you placed that were not meshed (each told why)",
                       "source": "docs/RULES.md INS-40 (cad/fluid_passages.plan_passages)",
                       "rule": SIDE_BY_SIDE_RULE,
                       **({"said": said} if said else {})})
    if topology == "internal" and isinstance(quality.get("port_openings_m2"), Mapping):
        # VER-24: an opening the user confirmed that the delivered mesh has no face on is a wrong mesh, never a pass
        # (on the CFD board today's product passed 157703, 178387, 178388, 184526 and 186986 with one gone)
        missing = openings_not_reached(quality, mf.get("patch_face_counts"),
                                       told if isinstance(told, (list, tuple)) else ())
        row = {"key": "openings_reached", "op": "empty", "limit": [], "measured": missing,
               "label": "Every opening you confirmed is a boundary of the mesh",
               "source": "docs/RULES.md VER-24", "rule": OPENINGS_MESHED_RULE}
        if missing:
            names = " and ".join(missing)
            row["said"] = (f"The fluid does not reach {names}: the mesh has no face there, so no flow can enter or "
                           f"leave through {'them' if len(missing) > 1 else 'it'}")
        limits.append(row)
    if topology == "internal":
        wall_row = wall_matches_row(quality, engine)
        if wall_row is not None:
            limits.append(wall_row)
        region_row = region_inside_row(quality)
        if region_row is not None:
            limits.insert(0, region_row)      # INT-tmp41: the first thing the delivered mesh says
    for row in _declared_advisory(engine):
        limits.append({**row, "measured": _plain(quality.get(row["key"]))})
    limits.extend(fea_limits(quality))
    from meshpipeline.contracts.mesh_purpose import is_fea_mesh
    if not is_fea_mesh(quality):
        # NODE-1: the engine's quality rows that no longer gate a flow mesh are said here, as notes (an FEA mesh says
        # its own in fea_limits)
        have = {str(r.get("key")) for r in limits}
        limits.extend(r for r in demoted_rows(engine, mf) if r["key"] not in have)
    if not is_fea_mesh(quality):
        # CFDREQ-6: a flow mesh's rows for the user's own requirements (engines/cfd_requirements), notes like every
        # other row here - a missed one is "delivered with notes", never a blocker; none with no requirement
        from meshpipeline.engines.mesh_requirements import asked_rows
        limits.extend(asked_rows(quality, source="your notes (engines/cfd_requirements.py)"))
    return {"engine": engine, "topology": topology, "valid": bool(valid),
            "failed_gate": str(failed_gate or ""), "layers_planned": bool(layers_planned),
            "gating": gating_rows(engine, mf) if valid else [],
            "limits": limits,
            # what the AI reviewer wrote, for the record only: never read by the verdict
            "review_notes": len(list(notes or ()))}


#: The FEA plan's own rule row (VER-2): every hot spot met its count on the mesh (the walls are
#: gating, engines/gmsh/gates.py).
FEA_RULES_ROW = ("fea_rules_short", "Mesh zones short of the FEA plan's rules", "<=", 0,
                 "engines/fea_checks.py (elements per quarter-turn and through the wall at each hot spot)")


def through_wall_planned(fea: Mapping | None) -> tuple[float, float, str]:
    """(elements planned through every wall, the fewest the mesh may read - planned, read to within 10% - and why it
    is that number in words): the count the notes asked (NOTE-13, quality.fea.through_wall_asked); else, where a size
    the user typed holds the walls coarser (PLAN-fea-45, quality.fea.through_wall_held), the count that size gives
    at the thinnest wall; else PLAN-fea-3's 2. One source for the verdict's row, the result's wall line and the
    report's header."""
    from meshpipeline.engines.fea_checks import TOLERANCE
    asked = (fea or {}).get("through_wall_asked")
    if isinstance(asked, (int, float)) and not isinstance(asked, bool) and asked >= 1:
        return int(asked), float(f"{int(asked) * TOLERANCE:.4g}"), ", as your notes ask"
    held = through_wall_held(fea)
    if held:
        n = float(held["through"])
        return n, float(f"{n * TOLERANCE:.4g}"), f", at the {float(held['size_mm']):.3g} mm you asked"
    return 2, float(f"{2 * TOLERANCE:.4g}"), ""


def through_wall_held(fea: Mapping | None) -> dict | None:
    """PLAN-fea-45: the walls the user's typed size holds under the rule's count (engines/fea_plan.held_walls, kept as
    quality.fea.through_wall_held by the FEA adapter); None when none is held or a count was asked."""
    held = (fea or {}).get("through_wall_held")
    if not isinstance(held, Mapping) or (fea or {}).get("through_wall_asked") is not None:
        return None
    try:
        return dict(held) if float(held["through"]) > 0 and float(held["size_mm"]) > 0 else None
    except (KeyError, TypeError, ValueError):
        return None


def through_wall_built(fea: Mapping | None) -> dict:
    """CHAT-N6: the thinnest wall as the delivered mesh measured it - {"through", "thickness_mm"?, "face"?, "fewer"?}
    (engines/fea_checks.measure's through_wall: its `least` row and `fewer` count; a record from before them reads its
    place from the short walls' row with that count). {} when nothing was measured. Pure."""
    f = fea if isinstance(fea, Mapping) else {}
    tw = (f.get("rules") or {}).get("through_wall") if isinstance(f.get("rules"), Mapping) else None
    tw = tw if isinstance(tw, Mapping) else {}
    got = f.get("through_wall_min", tw.get("min"))
    if not isinstance(got, (int, float)) or isinstance(got, bool):
        return {}
    out: dict = {"through": float(got)}
    least = tw.get("least") if isinstance(tw.get("least"), Mapping) else None
    if least is None:
        least = next((w for w in tw.get("short") or () if isinstance(w, Mapping)
                      and isinstance(w.get("elements"), (int, float)) and abs(float(w["elements"]) - got) <= 0.015),
                     None)
    for k in ("thickness_mm", "face"):
        if least and least.get(k) not in (None, ""):
            out[k] = least[k]
    if isinstance(tw.get("fewer"), int) and not isinstance(tw.get("fewer"), bool):
        out["fewer"] = int(tw["fewer"])
    return out


def limit_num(v: Any) -> str:
    """A limit as every screen writes it (ui/js/workspace/plot/format.num): under 1 at least two decimals ("0.10",
    "0.05"), never rounded ("0.707" stays); "20 M" and "30 k" for big ones, never "20000000"."""
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        return str(v)
    a = abs(float(v))
    if a >= 1e4:
        unit, div = ("M", 1e6) if a >= 1e6 else ("k", 1e3)
        text = f"{float(v) / div:.{0 if a >= (1e7 if unit == 'M' else 1e5) else 1}f}"
        return (text.rstrip("0").rstrip(".") if "." in text else text) + f" {unit}"
    if a >= 100 and float(v).is_integer():
        return f"{int(v):,}"
    text = f"{float(v):g}"
    if a and a < 1 and "e" not in text:
        decimals = len(text.split(".")[1]) if "." in text else 0
        text = f"{float(v):.{max(2, decimals)}f}"
    return text


def fea_limits(quality: Mapping) -> list[dict]:
    """THE FEA ROWS (VER-2), for every FEA mesh whichever route built it (NODE-4,
    contracts/mesh_purpose.is_fea_mesh): the element quality limits - the strictest of the version-1 solvers
    (engines/fea_quality.LIMITS) - and, for a mesh built from an FEA plan, the plan's rules as met on the mesh.
    Every row is a note (a caveat on a delivered mesh), never a gate. Engine-neutral: any engine's FEA adapter
    reports the same keys."""
    from meshpipeline.contracts.mesh_purpose import is_fea_mesh
    if not is_fea_mesh(quality):
        return []
    fea = quality.get("fea") if isinstance(quality.get("fea"), Mapping) else {}
    planned_mesh = bool((fea or {}).get("plan"))
    if (fea or {}).get("shell"):
        # A DELIVERED SHELL: the shell's own rows (engines/shell_delivery), never a solid's walls or SICN
        from meshpipeline.engines.shell_delivery import limits as shell_limits
        return shell_limits(quality)
    from meshpipeline.engines.fea_quality import limits_for
    from meshpipeline.engines.mesh_requirements import asked_rows
    order = quality.get("element_order")
    fea_rows = limits_for(int(order) if isinstance(order, (int, float)) and not isinstance(order, bool) else 1)
    fea_m: Mapping = fea if isinstance(fea, Mapping) else {}
    # ONE LIST OF NOTES (22 Oct): the rows the result screen shows are exactly the rows the job's
    # verdict reads - the elements past the shape limit and the elements through the thinnest wall first, as
    # the screen lists them (a job said "Review: passed" while its screen said "with notes")
    from meshpipeline.engines.gmsh.gates import FEA_WALL_FLOOR
    planned, wall_floor, wall_why = through_wall_planned(fea_m)
    # THE SHAPE LIMIT (#1130, 16 Dec): the corner scaled Jacobian, one limit for 4- and 10-node tets (`shape_limit`;
    # an older quality.json says it as `sicn_floor`)
    shape_limit = quality.get("shape_limit") if quality.get("shape_limit") is not None else quality.get("sicn_floor")
    rows = [{"key": "elements_under_floor", "op": "==", "limit": 0,
             "label": f"Elements past the shape limit (scaled Jacobian {limit_num(float(shape_limit or 0.1))})",
             "measured": _plain(quality.get("elements_under_floor")),
             "source": "contracts/quality_limits.FEA_SCALED_JACOBIAN_LIMIT (the corner scaled Jacobian, #1130)"}]
    if planned_mesh or fea_m.get("through_wall_min") is not None:
        # the walls are judged where they were planned or measured; a mesh with neither gets no "not measured" row
        rows.append({"key": "through_wall_min", "op": ">=", "limit": wall_floor if wall_why else FEA_WALL_FLOOR,
                     "label": f"Elements through the thinnest wall ({planned} planned{wall_why}; read to within 10%)",
                     "measured": _plain(fea_m.get("through_wall_min")),
                     "source": "docs/RULES.md PLAN-fea-3 (engines/fea_checks.py)"})
    held = through_wall_held(fea_m)
    if held:
        # PLAN-fea-45: the walls held under 2 through by the size the user typed - judged above on what that size
        # gives, and TOLD here as a note (never a silent pass: Areen, 11 Dec - the size holds, warned)
        # CHAT-N6: said ONCE, from the mesh measured (the thinnest wall's own count, thickness and face), never the
        # plan's 0.76 through the 1.52 mm wall as if measured
        from meshpipeline.engines.fea_plan import held_walls_built_words
        said = held_walls_built_words(held, through_wall_built(fea_m))
        rows.append({"key": "through_wall_held", "op": "empty", "limit": [], "measured": [said],
                     "label": "Thin walls", "said": f"Thin walls: {said}",
                     "source": "docs/RULES.md PLAN-fea-45 (engines/fea_plan.held_walls)"})
    rows += [{"key": k, "label": lab, "op": op, "limit": lim, "measured": _plain(quality.get(k)),
              "source": src} for k, lab, op, lim, src in (*fea_rows, *((FEA_RULES_ROW,) if planned_mesh else ()))]
    coarse = fea_m.get("coarsened") if isinstance(fea_m.get("coarsened"), Mapping) else None
    if coarse:
        # PLAN-fea-8: the rules needed more than the element limit, so the finest zones were made
        # coarser to fit; what that leaves short is named, as a note (Areen, 21 Oct)
        rows.append({"key": "fea_resolution_short", "op": "empty", "limit": [],
                     "measured": [str(x) for x in fea_m.get("resolution_short") or []],
                     "label": (f"The rules need {coarse.get('needed_words') or 'more elements'}, more than the element "
                               "limit allows - the finest zones were made coarser to fit; short of the rules where named"),
                     "source": "docs/RULES.md PLAN-fea-8 (engines/fea_driver.choose_plan)"})
    raw_aside = quality.get("fea_set_aside")
    aside: Mapping = raw_aside if isinstance(raw_aside, Mapping) else {}
    if aside.get("elements") and aside.get("places_mm") and aside.get("cusp_elements", 1):
        # PLAN-fea-10: the elements set aside at a cusp are delivered with a CONCERN that names each
        # place (Areen's decision, 21 Oct): never silently, never as a pass
        places = [f"({', '.join(f'{float(v):g}' for v in p)}) mm" for p in aside.get("places_mm") or []]
        n_cusp = int(aside.get('cusp_elements') or aside['elements'])
        rows.append({"key": "fea_cusps", "op": "empty", "limit": [], "measured": places,
                     "label": (f"{n_cusp} element{'' if n_cusp == 1 else 's'} at a sharp point in the CAD, set aside from the quality "
                               "floor - the material runs to nothing here, so stress at this point is not meaningful; "
                               "round it off in CAD for a clean mesh"),
                     "source": "docs/RULES.md PLAN-fea-10 (cad/fea_measure.cad_cusps)"})
    micro = [m for m in aside.get("micro") or [] if isinstance(m, Mapping)]
    if aside.get("micro_elements") and micro:
        # PLAN-fea-12: each micro detail named, and that stress right at it is not resolved (Areen,
        # 21 Oct: on a gear that is the contact stress at the tooth tips, and the note says so)
        places = [f"({', '.join(f'{float(v):g}' for v in m.get('at_mm') or [])}) mm, a {m.get('kind')} "
                  f"{float(m.get('size_mm') or 0.0):.3g} mm across" for m in micro]
        rows.append({"key": "fea_micro_details", "op": "empty", "limit": [], "measured": places,
                     "label": (f"{int(aside['micro_elements'])} element(s) on CAD details far smaller than the mesh, set "
                               "aside from the quality floor - the mesh cannot follow these details, so stress right at "
                               "them is not resolved (on a gear, the contact stress at the tooth tips is not resolved); "
                               "remove or enlarge them in CAD for a clean mesh"),
                     "source": "docs/RULES.md PLAN-fea-12 (cad/fea_measure.cad_micro)"})
    raw_asm = fea_m.get("assembly")
    asm_q: Mapping = raw_asm if isinstance(raw_asm, Mapping) else {}
    raw_check = asm_q.get("bonded_check")
    check: Mapping = raw_check if isinstance(raw_check, Mapping) else {}
    if check.get("checked") or asm_q.get("open_bonded") or ("checked" in check and check.get("checked") is None):
        # PLAN-fea-21: A BONDED PAIR THAT IS OPEN - a face with no mesh node within the solver's reach of
        # the other part - is not joined there: a concern naming the pair and the way on, never a clean
        # pass; a check that could not run is not measured, never taken as closed
        from meshpipeline.cad.fea_pairs import open_words

        opened = [o for o in asm_q.get("open_bonded") or [] if isinstance(o, Mapping)]
        rows.append({"key": "fea_open_bonded_pairs", "op": "empty", "limit": [],
                     "measured": None if check.get("checked") is None and not opened else [open_words(o) for o in opened],
                     "label": ("Bonded pairs left open - a face with no mesh node within the solver's reach of the other "
                               "part, so the pair is not joined there"),
                     "source": "docs/RULES.md PLAN-fea-21 (engines/fea_assembly_deck.open_joints)"})
    walls = [w for w in ((_m_(fea_m.get("rules")).get("through_wall") or {}).get("short") or []) if isinstance(w, Mapping)]
    if walls:
        # LAD-fea-13: every wall short of its elements through, named - its face, how thick, how many elements
        # through it against the rule's (a refinement after the last rung that could not bring it up says so here)
        named = [f"{w.get('face')} ({w.get('zone')}): {float(w.get('elements') or 0.0):.3g} element(s) through a "
                 f"{float(w.get('thickness_mm') or 0.0):.3g} mm wall, {float(w.get('needed') or 2.0):g} needed"
                 for w in walls]
        rows.append({"key": "fea_walls_short", "op": "empty", "limit": [], "measured": named,
                     "label": (f"{len(walls)} wall(s) with fewer elements through them than the plan's rule - stress "
                               "through those walls is less exact; a finer mesh there, or a thicker wall in CAD, "
                               "meets it"),
                     "source": "docs/RULES.md PLAN-fea-3 / LAD-fea-13 (engines/fea_checks.py)"})
    slivers = aside.get("ftetwild_slivers")
    if isinstance(slivers, Mapping) and slivers.get("elements"):
        # LAD-fea-12: the last rung's slivers on the surface, each named - part, face, SICN, place - and NEVER a
        # clean pass: the row is always missed (one entry per sliver, never empty), so the verdict is "with
        # concerns" (VER-2). A bad element hidden from the user is worse than a failure (coordinator, 27 Oct)
        named = [f"{x.get('part')} {x.get('face')}, SICN {float(x.get('sicn') or 0.0):.2g}, at "
                 f"({', '.join(f'{float(v):g}' for v in x.get('at_mm') or [])}) mm"
                 for x in slivers.get("slivers") or [] if isinstance(x, Mapping)]
        named += ["(unnamed)"] * max(0, int(slivers["elements"]) - len(named))
        rows.append({"key": "fea_ftetwild_slivers", "op": "empty", "limit": [], "measured": named,
                     "label": (f"{int(slivers['elements'])} near-flat element(s) left by the last-resort mesher "
                               f"(fTetWild) on the surface, SICN under {5e-5:g}, set aside from the quality floor - "
                               "a solver accepts them (none is inverted), but stress right at them is not resolved; "
                               "they sit at CAD details far smaller than the mesh - remove or enlarge those details "
                               "in CAD for a clean mesh"),
                     "source": "docs/RULES.md LAD-fea-12 (engines/fea_tetwild.mesh_into)"})
    # PLAN-fea-34: the user's own requirements (read from their notes), each measured as the elements outside what
    # was asked - notes like every other row here, never a blocker; none with no requirement
    rows.extend(asked_rows(quality, source="your notes (engines/fea_requirements.py)"))
    return rows


def _m_(v: Any) -> Mapping:
    return v if isinstance(v, Mapping) else {}


def _plain(v: Any) -> Any:
    """A measured value as plain JSON (lists of strings, numbers, None)."""
    if isinstance(v, (list, tuple)):
        return [str(x) for x in v]
    if isinstance(v, Mapping):
        return {str(k): _plain(x) for k, x in v.items()}
    return v


def miss_name(row: Mapping) -> str:
    """A missed limit's short name for a headline: the user's own ask for a row of theirs ("longest element edge under
    3 mm", the "You asked: " lead dropped), else the row's label."""
    label = str(row.get("label") or row.get("key") or "").strip()
    head, sep, tail = label.partition(": ")
    if sep and (head == "You asked" or head.startswith("Your ") or head == "Chosen on the stage"):
        return tail.strip()
    return label


def missed_headline(rows: Sequence[Mapping]) -> str:
    """VER-new3: THE HEADLINE OF A VALID MESH WITH A LIMIT MISSED NAMES THE MISS - "Delivered with 1 limit not met
    (longest element edge under 3 mm)" - never "Passed" over a list the user has to read to find it. "" with none."""
    names = [n for n in (miss_name(r) for r in rows) if n]
    if not names:
        return ""
    k = len(names)
    shown = "; ".join(names[:2]) + (f"; and {k - 2} more" if k > 2 else "")
    return f"Delivered with {k} limit{'' if k == 1 else 's'} not met ({shown})"


def words(row: Mapping) -> str:
    """One missed limit in plain words: 'Worst face non-orthogonality: 74.2, limit at most 70'. A row that
    carries its own line (`said`: a requirement from the user's notes, asked against delivered) says that."""
    if row.get("said"):
        return str(row["said"])
    if row.get("op") == "empty":
        # RESULT-1: a list row names what was found - a place is said as a place, never as a 'measured' value
        # against 'limit none' (the FEA cusp of 3 Dec read "measured (99.12, 15, -75) mm, limit none")
        raw = row.get("measured")
        found = [str(x) for x in raw[:6]] if isinstance(raw, (list, tuple)) else ([str(raw)] if raw else [])
        if not found:
            return str(row.get("label") or "")
        if all(x.startswith("(") and " mm" in x for x in found):
            return f"{row.get('label')}. At {'; '.join(found)}"
        return f"{row.get('label')}: {', '.join(found)}"
    op = {"<=": "at most", ">=": "at least", "<": "under", ">": "over", "==": "exactly"}.get(
        str(row.get("op") or ""), str(row.get("op") or ""))
    measured = row.get("measured")
    if isinstance(measured, float):
        measured = f"{measured:.4g}"
    elif isinstance(measured, list):
        measured = ", ".join(measured[:6]) or "none"
    limit = row.get("limit")
    limit_text = "" if row.get("op") == "empty" else f" {limit_num(limit)}"
    return f"{row.get('label')}: measured {measured}, limit {op}{limit_text}"


__all__ = ["CAD_FLUID_ENGINES", "FEA_RULES_ROW", "OPENINGS_MESHED_RULE", "PRODUCTION_LIMITS", "REGION_INSIDE_RULE",
           "STAGED_FLUID_BAND", "WALL_MATCHES_PART_RULE", "Limit", "coverage_words", "fea_limits", "gating_rows",
           "inputs_for", "limit_num", "limits_for", "miss_name", "missed_headline", "openings_not_reached", "production_limit",
           "region_inside_row", "staged_fluid_off", "wall_matches_row", "wall_treatment", "words"]
