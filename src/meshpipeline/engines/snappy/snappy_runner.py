# Responsibility: Drive a snappyHexMesh run end to end: background mesh, feature extraction, snap, layers, finalize.
# Owns: the stage sequence and the runtime surface other layers reach through this module.
# Boundaries: stage order is load-bearing - layers are meaningless before a successful snap.
from __future__ import annotations

import json
import logging
import math
import re
from collections.abc import Mapping
from pathlib import Path

from meshpipeline.cad.cad_tessellate import (  # noqa: F401
    tessellate_internal,
    tessellate_to_stl,
)

# The internal-flow staging of a triangle surface (any upload that is not a CAD solid): the same
# record tessellate_internal returns, from the staged metre surface and the confirmed openings.
from meshpipeline.cad.internal_surface import stage_internal_surface  # noqa: F401
from meshpipeline.cad.stl_io import (  # noqa: F401
    _write_solid,
    drop_degenerate,
    inspect_stl,
    mirror_y,
    read_stl_solids,
    read_stl_triangles,
)

# Shared, engine-agnostic helpers imported from their canonical homes (not from
# cfmesh_runner - these were never cfMesh-specific). Re-exported (F401) so the
# snappy engine adapter in engines.runtime can getattr them off this module.
from meshpipeline.contracts.mesh_limits import NON_ORTHO_LIMIT as _NON_ORTHO_BAR
from meshpipeline.engines.domain_extent_gate import (
    extent_gate_for_request as check_domain_extents,  # noqa: F401  (engine-adapter seam; cross-engine-neutral case-level gate)
)
from meshpipeline.engines.ground_contact import GroundContact, measure_contact
from meshpipeline.engines.ground_plane import (
    DEFAULT_FLOOR,
    VERTICAL_AXIS,
    from_up_frame,
    ground_patch_name,
    is_ground,
    to_up_frame,
)
from meshpipeline.engines.manifest import (  # noqa: F401
    _patch_face_counts,
    write_manifest,
)
from meshpipeline.engines.snappy.finalize import finalize  # noqa: F401  (engine-adapter seam)
from meshpipeline.engines.snappy.foam_exec import (  # noqa: F401
    _DEFAULT_BASHRC,
    _foam_env,
    check_mesh,
    export_volume_vtk,
    scan_case_dicts,
)

# The native phase. Authoring decides what to mesh; `native` runs the mesher and reports
# facts. Re-exported names below are the engine's runtime surface, resolved through the
# bundle adapter.
from meshpipeline.engines.snappy.native import (  # noqa: F401
    _foam_version,
    _run_snappy_local,
    _snappy_result,
    run_snappy,
)
from meshpipeline.engines.snappy.solvability import check_solvability  # noqa: F401  (engine-adapter seam)

# The snappyHexMesh mechanics this engine shares with snappy_multiregion. Both are CALLED
# here - `_write_case_skeleton` by the case renderers, `parse_layer_coverage` by the local
# run - so neither is a re-export; each engine's `finalize` probes the latter by attribute.
# `parse_layer_coverage` is part of this engine's DECLARED RUNTIME SURFACE, not a
# convenience: `finalize` asks `hasattr(runner, "parse_layer_coverage")` to decide
# whether this engine can report near-wall layer coverage - capability by declaration,
# never an engine-name check. The bundle adapter resolves attributes off this module, so
# the name has to be here even though the native phase is what calls it.
from meshpipeline.engines.snappy_hexmesh import (  # noqa: F401
    _write_case_skeleton,
    off_grid_point,
    parse_layer_coverage,
)
from meshpipeline.engines.wake_region import WakeRequest, plan_wake
from meshpipeline.render.review_artifacts import (  # noqa: F401
    build_review_msh,
)

logger = logging.getLogger(__name__)

#: The wake's refinement boxes are named <_WAKE_BOX><tier> in the dictionary's geometry.
_WAKE_BOX = "wakeTier"
#: PLAN-cfd-7: the refinement box round the body (engines/wake_region.plan_near_body)
_NEAR_BOX = "nearBody"
#: The workspace record of the wake a pass authored (read into the manifest by finalize).
WAKE_FACT = "wake_refinement.json"

_HDR = ("FoamFile{{ version 2.0; format ascii; class {cls}; object {obj}; }}\n")


# #
# case skeleton  (boilerplate snappy needs; the AI never authors these)
# #
def _feature_extract_dict(surf_file: str, feature_angle: float) -> str:
    return (_HDR.format(cls="dictionary", obj="surfaceFeatureExtractDict")
            + f"{surf_file}\n{{ extractionMethod extractFromSurface;\n"
            f"  extractFromSurfaceCoeffs {{ includedAngle {feature_angle:g}; }}\n"
            "  writeObj yes; }\n")


#: meshQualityControls minVol as OpenFOAM's tutorials set it - an ABSOLUTE volume, m^3.
MIN_VOL_HISTORICAL = 1e-13
#: How far under the thinnest legitimate layer cell's face pyramid minVol sits: far enough that no
#: real cell trips it, while an inverted (negative) or collapsed one still does.
MIN_VOL_MARGIN = 1e-3


#: addLayersControls layerTerminationAngle: -180 asks snappyHexMesh to TRY every point and let its
#: own mesh-quality checks decide. Left unset it defaults to half the featureAngle (65 degrees
#: here), and before the first layer iteration snappy then stops extrusion at every point where a
#: partly extruded face meets its neighbour at under 65 degrees - 27 170 points on a Camaro, 27 258
#: on the Supra, 10 240 on an F1 front wing. Those points never reach a quality check, so their
#: layers are lost whether or not the cells would have been good. Measured on the jobs' own snapped
#: meshes (production image): Camaro 2.32 -> 2.44 mean layers of 3, F1 wing 2.36 -> 2.53, Supra
#: 1.83 -> 1.91, with the same maximum non-orthogonality and skewness.
LAYER_TERMINATION_ANGLE = -180


def balanced_quality() -> tuple[str, int, int, float, str]:
    """The "balanced" quality bars, split by STAGE: (minTetQuality, relaxed maxNonOrtho,
    nRelaxedIter, maxThicknessToMedialRatio, the extra relaxed entry).

    snappyHexMesh reads one meshQualityControls for castellation, snap and layers, and a
    `relaxed` sub-set the layer stage switches to after nRelaxedIter iterations - the snap never
    uses it. "balanced" used to switch the tet check off everywhere (minTetQuality -1e30) to keep
    layers. That also let the SNAP leave a cell or two turned inside out on a full-size car: the
    Camaro (job 406c002b, and every replay of it in the lab on the production image) came out of
    each pass with 1-2 wrongly oriented wall faces, checkMesh called the mesh invalid, and three
    rounds of cutting layers - whole thin-feature classes, then the spots themselves - never
    removed them, because no layer made them. A pass with the tet check on throughout was valid,
    but its layers fell to 1.92 of 3.

    So the bars are split: the snap keeps the tet check (1e-13, the "strict" value), and the layer
    stage uses the relaxed set from its first iteration (nRelaxedIter 0) with the tet check off
    there only. Measured (production image, product path): Camaro valid on the first pass, 2.39 of
    3 layers (was invalid three times); F1 wing 2.53 (2.52 with the old bars), skewed faces 34 -> 27.

    THE LAYER STAGE'S NON-ORTHOGONALITY IS THE LIMIT THE MESH IS HELD TO (LAYER_MAX_NON_ORTHO). The
    snap keeps 65; the layer stage used 65 too, stricter than the 70 the verdict holds a snappy mesh
    to (engines/verdict_limits, VER-2). The Camaro on shared dev (2 Nov): 88% of its layer cells were
    in place after the first layer iteration, and the 65 bar took back 4,726 faces' worth at the
    car's concave corners - wheel rims, the grille - ending at 79.7% coverage, under the 80% limit,
    on a mesh whose cells passed every other limit. The layer bar is checked on the layer cells as
    they are added, and the finished mesh reads a little past it (65 delivered 66.35 on the product
    path; 70 delivered 70.11, past the limit) - so the bar sits LAYER_NON_ORTHO_MARGIN under the
    limit. Layer-only replays on the job's snapped mesh: 65 -> 79.72%, 67 -> 80.96%, 68 -> 81.48%,
    70 -> 82.29% of the layer cells."""
    return "1e-13", LAYER_MAX_NON_ORTHO, 0, 0.5, " minTetQuality -1e30;"


#: The "balanced" layer stage's maxNonOrtho: the production limit the verdict holds a snappy mesh to
#: (engines/verdict_limits PRODUCTION_LIMITS, max_non_ortho <= 70) less LAYER_NON_ORTHO_MARGIN - not
#: the snap's stricter 65, which only throws away layers the delivery would have kept, and not the
#: limit itself, which the finished mesh reads just past.
LAYER_NON_ORTHO_MARGIN = 2
LAYER_MAX_NON_ORTHO = int(_NON_ORTHO_BAR) - LAYER_NON_ORTHO_MARGIN     # VER-2's one bar (contracts/mesh_limits)


def layer_min_vol(finest_cell_m: float, *, n_layers: int, min_thickness_rel: float) -> float:
    """meshQualityControls minVol for a mesh whose finest wall cell is finest_cell_m.

    minVol is the one quality bar snappyHexMesh reads in absolute units: a face whose pyramid to
    a cell centre holds less than minVol cubic metres is "illegal" and its prism layers are
    taken back. The tutorials' 1e-13 suits metre-scale cells. A wall cell of 0.2 mm with five
    layers has layer cells of a few 1e-13 m^3 - every one of them illegal: the SAE notchback lost
    182 357 faces' worth of layers in the first check (52 % coverage on a smooth car body), the
    128 mm Supra 2.2 million (15 %), with no other bar breached. So the bar is set from the mesh's
    own scale: MIN_VOL_MARGIN of the face pyramid of the thinnest layer cell snappy may keep (the
    stack thinned to minThickness, split across the layers, on the finest cell), never above the
    historical 1e-13 - a body whose cells are big enough for it keeps exactly that."""
    h = float(finest_cell_m)
    if not (math.isfinite(h) and h > 0.0):
        return MIN_VOL_HISTORICAL
    if int(n_layers) <= 0:
        # no layers: the thinnest legitimate cell is the finest wall cell itself, so the bar sits
        # under that and no lower - castellation and snapping keep their full positive-volume check
        thinnest = 0.5 * h
    else:
        thinnest = max(float(min_thickness_rel), 1e-3) * h / int(n_layers) * 0.5
    pyramid = h * h * thinnest / 6.0
    return max(1e-30, min(MIN_VOL_HISTORICAL, MIN_VOL_MARGIN * pyramid))


# #
# surface prep  (snappy variant - triSurface + skeleton; AI writes the dicts)
# #
def prepare_surface(workspace, *, geometry_file: str,
                    domain_min=None, domain_max=None, wall_patch: str = "body",
                    farfield_patch: str = "farfield", feature_angle: float = 30.0,
                    mirror_y_half: bool = False, reference_length_m: float | None = None,
                    region_labeler=None, body_walls: list | None = None,
                    symmetry_faces: list | None = None,
                    bashrc: str = _DEFAULT_BASHRC) -> dict:
    ws = Path(workspace)
    body_stl = ws / geometry_file
    if body_stl.suffix.lower() != ".stl":
        raise ValueError(f"input must be a surface STL, got '{body_stl.suffix}' "
                         f"(export STL from CAD upstream - OpenFOAM has no CAD import)")
    # REGIONS the input already distinguishes. read_stl_triangles returns every triangle with the
    # solid boundaries dissolved, which is the right read for a body meshed as one wall and the
    # wrong one for a surface whose parts are named: the names are gone before snappyHexMesh, which
    # can carry them, is ever asked. Read solids first; the DECLARATION decides what they become
    # (declared_boundary.stage_regions): one declared body wall makes them one wall under its
    # name, several keep each part under the declared wall it matches. Writing the file's own
    # spellings instead produced patches no approved name matched, and a full run that ended on
    # "zero faces".
    from meshpipeline.engines.declared_boundary import stage_regions
    solids = {n: drop_degenerate(v) for n, v in read_stl_solids(body_stl).items()}
    regions = {n: v for n, v in solids.items() if v} if len(solids) > 1 else {}
    regions = stage_regions(regions, list(body_walls) if body_walls else [wall_patch])
    body = drop_degenerate(read_stl_triangles(body_stl))
    if mirror_y_half:
        body = body + mirror_y(body)
        regions = {n: v + mirror_y(v) for n, v in regions.items()}
    # SYNTHETIC CLASS REGIONS (thin-feature layer policy). Only a MONOLITHIC wall may be split:
    # named CAD solids are the user's own patches and keep their names untouched. The labeller
    # returns one region name per triangle; the class that keeps the declared wall name is what
    # keeps the patch contract satisfied. A labeller that yields a single group changes nothing.
    if region_labeler is not None and not regions:
        _labels = region_labeler(body)
        _groups: dict[str, list] = {}
        for _lab, _tri in zip(_labels, body):
            _groups.setdefault(str(_lab), []).append(_tri)
        if len(_groups) > 1:
            _wall_key = re.sub(r"[^A-Za-z0-9_]", "_", wall_patch) or "body"
            _order = ([_wall_key] if _wall_key in _groups else []) \
                + sorted(k for k in _groups if k != _wall_key)
            regions = {k: _groups[k] for k in _order}
    bb_min = [min(v[i] for t in body for v in t) for i in range(3)]
    bb_max = [max(v[i] for t in body for v in t) for i in range(3)]

    surf_name = re.sub(r"[^A-Za-z0-9_]", "_", wall_patch) or "body"
    surf_file = f"{surf_name}.stl"
    tri = ws / "constant" / "triSurface"
    tri.mkdir(parents=True, exist_ok=True)
    with (tri / surf_file).open("w") as fh:
        if regions:
            # ONE file, several named solids: the form snappyHexMesh reads region-wise. Written in
            # the source's own order so the patches come back in the order the CAD declared them,
            # each under the name stage_regions settled (already mesh-safe).
            for name, tris in regions.items():
                _write_solid(fh, name, tris)
        else:
            _write_solid(fh, surf_name, body)

    _write_case_skeleton(ws)
    (ws / "system" / "surfaceFeatureExtractDict").write_text(
        _feature_extract_dict(surf_file, feature_angle))

    if domain_min is not None and domain_max is not None:
        # Parity with cfMesh's geom_box.json so the A1 domain-extent gate measures the
        # box the Builder REQUESTED, not snappy's refined mesh bounds.
        # The ruler travels WITH the box it sized. The margins are in body-lengths, but the
        # user's request is in THEIR unit (a chord, a MAC); judging the one with the other
        # rejected a correct CRM domain twice - "requested 20c, mesh has 3.2c" where 3.2
        # body-lengths WAS 20 MAC. Null means the user quoted no reference, and the gate falls
        # back to the body length - the old behaviour exactly.
        # The symmetry planes travel with the box too (symmetry_box_faces): the extent gate reads
        # them to know which faces lie on the body by design and owe no margin.
        (ws / "geom_box.json").write_text(json.dumps({
            "domain_min": [float(v) for v in domain_min],
            "domain_max": [float(v) for v in domain_max],
            "reference_length_m": (float(reference_length_m)
                                   if reference_length_m else None),
            "symmetry_faces": list(symmetry_faces or []),
        }))

    return {"surface_file": f"constant/triSurface/{surf_file}",
            "surface_name": surf_name, "feature_file": f"{surf_name}.eMesh",
            "surface_regions": list(regions),
            "body_bbox": [bb_min, bb_max]}


# #
def surface_capture_reference(workspace, patch_types: dict | None = None):
    ws = Path(workspace)
    # the BODY's wall: the ground plane is a flat box face, and measuring it against the CAD
    # would report the floor's distance from the car as the car's surface error
    wall = next((n for n, t in (patch_types or {}).items()
                 if t == "wall" and not is_ground(n, t)), None)
    if not wall:
        return None
    vtps = sorted(ws.glob(f"VTK/*/boundary/{wall}.vtp"))
    ref = ws / "input.stl"
    return (vtps[0], ref) if vtps and ref.exists() else None


# DECLARED reviewer-surface hooks (consumed by the shared finalize instead of engine-name
# branches): snappy stages the BODY as a named triSurface (constant/triSurface/<wall>.stl) -
# internal flow has several (wall/inlet/outlet), external one - while the far-field / symmetry
# patches live only in the blockMesh boundary, not the triSurface.
review_surface_is_body_only = True   # → finalize also declares the mesh's blockMesh patches


def review_geometry_stls(workspace, internal_flow: bool = False) -> list:
    ws = Path(workspace)
    tri = sorted((ws / "constant" / "triSurface").glob("*.stl"))
    if internal_flow:
        return tri
    return [tri[0]] if tri else [ws / "geom.stl"]


# #
# run the snappy sequence  (dispatched to Cloud Run - no local fallback)
# #


# #
# deterministic dict RENDERER
# #
# The builder picks STRATEGY (domain size, layer count, optional level tweaks); this writes
# VALID, budget-clamped, leak-resistant blockMeshDict + snappyHexMeshDict. The model never
# hand-writes snappy syntax - which was the failure mode (broken braces, level-11 explosions,
# locationInMesh inside the body). It therefore CANNOT emit a malformed dict, exceed the cell
# budget, or mis-place the carve point. All sizing derives from the measured geometry, so this
# generalises across parts with no per-geometry constants.
# The six hex faces of the blockMesh box, keyed by (axis, side) - the vertex ordering matches
# the V[] list built in render_snappy_case. One of these becomes the symmetryPlane for a
# half-model, and the z-min one the ground wall under a body on the ground; the rest stay
# farfield.
_BOX_FACES: dict[tuple[int, str], str] = {
    (0, "min"): "(0 4 7 3)", (0, "max"): "(1 2 6 5)",   # x-min / x-max
    (1, "min"): "(0 1 5 4)", (1, "max"): "(2 3 7 6)",   # y-min / y-max
    (2, "min"): "(0 3 2 1)", (2, "max"): "(4 5 6 7)",   # z-min / z-max
}
_ALL_BOX_FACES = ["(0 3 2 1)", "(4 5 6 7)", "(0 1 5 4)", "(2 3 7 6)", "(1 2 6 5)", "(0 4 7 3)"]


def detect_symmetry_plane(analysis: dict, sym_name: str, *, tol_frac: float = 0.005,
                          min_cap_frac: float = 0.005,
                          flow_axis: str | None = None) -> dict | None:
    if not sym_name:
        return None
    bmin, bmax = analysis["bbox_min"], analysis["bbox_max"]
    tol = tol_frac * (float(analysis["L"]) or 1.0)
    caps = analysis.get("axis_caps")
    # A bounding box that merely TOUCHES zero is not a cut plane. A NACA 0012 sitting at
    # x = 0.0011 with L = 2 passes abs(lo) < tol on the X axis and was declared a half-model cut
    # on its own leading edge - which clamped the domain to x >= 0 and left the case with no
    # upstream far field at all. The mesh came out geometrically clean and aerodynamically
    # useless. A real cut face is FLAT and carries area, so require the end cap to exist.
    def _has_cap(ax: int, side: str) -> bool:
        if not caps:
            return True                    # no measurement available - preserve prior behaviour
        return float(caps[ax].get(side, 0.0)) >= min_cap_frac

    # A half model is cut ALONG the flow, never across it: the declared flow axis is not a
    # candidate. A car whose flat rear base sits on x = 0 would otherwise be "cut" on its own
    # base - found first, because x is tried first - and meshed with no wake.
    _fa = str(flow_axis or "").strip().lower()[-1:]
    skip = {"x": 0, "y": 1, "z": 2}.get(_fa)
    for ax in range(3):
        if ax == skip:
            continue
        lo, hi = float(bmin[ax]), float(bmax[ax])
        # The plane is laid ON the cut face - the flat cap at the bounding-box plane - not at an
        # idealised 0: a cut a hair off zero (tessellation, a CAD export) is then neither clipped
        # by the box nor separated from its plane by a sliver of fluid.
        if abs(lo) < tol < hi and _has_cap(ax, "min"):    # sits on the plane at 0, extends positive
            return {"axis": ax, "pos": lo, "side": "min", "name": sym_name}
        if abs(hi) < tol and lo < -tol and _has_cap(ax, "max"):  # on the plane at 0, extends negative
            return {"axis": ax, "pos": hi, "side": "max", "name": sym_name}
    return None                            # straddles the centreline - no half-model plane


def detect_slab_symmetry(analysis: dict, lo_name: str, hi_name: str, *,
                         min_cap_frac: float = 0.002) -> dict | None:
    """The 2.5D case: an extruded section with a symmetry patch on EACH spanwise end.

    detect_symmetry_plane above answers a different question - "is this half a body, cut on a
    plane?" - and can only ever name ONE face. A wing section swept along its span is not a half
    model: it is a whole body whose two end caps are both symmetry boundaries. Asking for that
    used to silently produce a mesh with the second patch empty, which the manifest contract
    then rejected after the mesh had already been paid for.

    The signal is the flat end caps measured in analysis["axis_caps"]: an extrusion has real
    surface area lying ON both bbox planes of its sweep axis, normals along that axis. A curved
    closed body has neither cap, and a half-model has exactly one - so requiring BOTH separates
    this case from the one above without guessing from the bounding box.
    """
    caps = analysis.get("axis_caps")
    if not caps or not lo_name or not hi_name:
        return None
    best, best_score = None, 0.0
    for ax in range(3):
        lo_f, hi_f = float(caps[ax].get("min", 0.0)), float(caps[ax].get("max", 0.0))
        # Weight by how EQUAL the two caps are. A swept section ends in two identical faces;
        # anything else that happens to present flat area at both bbox planes does not, so this
        # separates the real sweep axis from a coincidence without needing a second measurement.
        balance = 1.0 - abs(lo_f - hi_f) / max(lo_f, hi_f, 1e-30)
        score = min(lo_f, hi_f) * balance
        if lo_f >= min_cap_frac and hi_f >= min_cap_frac and score > best_score:
            best, best_score = ax, score
    if best is None:
        return None
    return {"slab": True, "axis": best,
            "pos_lo": float(analysis["bbox_min"][best]),
            "pos_hi": float(analysis["bbox_max"][best]),
            "lo_name": lo_name, "hi_name": hi_name,
            "cap_frac": best_score}


def symmetry_box_faces(symmetry: dict | None) -> list[dict]:
    """The box faces a detected symmetry claims, as [{patch, axis, side}] - the engine-neutral
    record the extent gate reads (before meshing) and the manifest carries (after): ONE face for
    a half model, the cut; BOTH ends of the sweep axis for a slab. These faces lie on the body by
    design, so no far-field margin is owed on them."""
    if not symmetry:
        return []
    ax = "xyz"[int(symmetry["axis"])]
    if symmetry.get("slab"):
        return [{"patch": str(symmetry["lo_name"]), "axis": ax, "side": "min"},
                {"patch": str(symmetry["hi_name"]), "axis": ax, "side": "max"}]
    return [{"patch": str(symmetry["name"]), "axis": ax, "side": str(symmetry["side"])}]


def _extent_of(analysis: dict) -> list[float]:
    ext = analysis.get("extent")
    if ext:
        return [float(v) for v in ext]
    lo, hi = analysis["bbox_min"], analysis["bbox_max"]
    return [float(hi[i]) - float(lo[i]) for i in range(3)]


def axis_roles(analysis: dict, symmetry: dict | None = None) -> tuple[int, int, int] | None:
    """(streamwise, vertical, spanwise) axis indices, or None when they cannot be told apart.

    The margins below are named for a body's flow directions, but were applied by fixed index -
    axis 0 up/down, axis 1 side, axis 2 vert. That is a guess about how the CAD happens to be
    oriented. A NACA 0012 exported with chord on X, THICKNESS on Y and span on Z gets the
    "side" margin applied to its vertical direction and the "vert" margin applied to its span,
    where the slab clamp then discards it: a 20-chord brief produced 2 chords of clearance above
    and below the aerofoil. The mesh is clean and the lift computed on it is wrong, which is the
    expensive kind of wrong.

    Only answerable when the spanwise axis is known independently - which is exactly what a
    declared symmetry gives us. Without it, return None and leave the historical mapping alone
    rather than guess: for a bare body, the thinnest axis is as likely to be a wing's thickness
    as its span.
    """
    if not symmetry:
        return None
    span = int(symmetry["axis"])
    # bbox is the authority; "extent" is a convenience analyze_surface happens to publish and not
    # every caller carries it. Deriving keeps this readable from any analysis that can describe a
    # box at all, which is the only thing it needs to answer the question.
    ext = _extent_of(analysis)
    rest = [i for i in range(3) if i != span]
    # Of the two non-span axes, the longer is the streamwise one - chord exceeds thickness on any
    # body worth wrapping in a far field.
    stream = max(rest, key=lambda i: float(ext[i]))
    vert = rest[0] if rest[1] == stream else rest[1]
    return stream, vert, span


def _lay_floor(dmin: list, bmin, contact: GroundContact | None = None, *,
               dmax: list | None = None, bmax=None, floor: tuple[int, str] = DEFAULT_FLOOR) -> None:
    """A body ON THE GROUND stands on the box's floor: the z-min face moves up to the body's
    lowest point, with no gap under it. A clearance would leave a sliver of fluid under the body
    that no mesher resolves; the other margins are untouched.

    Where the floor sits is the contact's call (engines/ground_contact.py). A body resting on a
    flat face keeps the floor at its lowest point, the way the OpenFOAM windAroundBuildings case
    stands its buildings on the ground. A body that meets the floor at points or along lines -
    wheels, a rounded nose - has the floor raised a measured few millimetres into it, so the
    contact is a small flat patch instead of a wedge of fluid that closes to nothing. Without a
    measured contact the floor goes at the lowest point, as it always has.

    The floor is the box face under the body for the up axis the user confirmed (INS-9,
    ground_plane.floor_of): z-min on a +z-up file, y-min on +y up, y-max on -y up. The contact
    is measured in that up frame, so its heights read along the up axis."""
    ax, side = int(floor[0]), floor[1]
    if side == "min":
        dmin[ax] = float(contact.floor_z) if contact is not None else float(bmin[ax])
    else:
        if dmax is None or bmax is None:
            raise ValueError("a floor on the max side of the box needs the box's max")
        dmax[ax] = -float(contact.floor_z) if contact is not None else float(bmax[ax])


#: The feature-edge file the renderer writes for the line where a raised floor cuts the body.
#: The hyphen keeps it apart from every surfaceFeatureExtract output, whose names are the wall
#: patch's, which never carry one.
CONTACT_LINE_FILE = "ground-contact.eMesh"


def _contact_line_emesh(contact: GroundContact) -> str:
    """The contact line as an OpenFOAM featureEdgeMesh: the points, then the edges joining them -
    the same form surfaceFeatureExtract writes, so snappyHexMesh reads it as a feature file."""
    pts = "".join(f"({x:.9g} {y:.9g} {z:.9g})\n" for x, y, z in contact.line_points)
    edges = "".join(f"({a} {b})\n" for a, b in contact.line_edges)
    return (_HDR.format(cls="featureEdgeMesh", obj=CONTACT_LINE_FILE)
            + f"{len(contact.line_points)}\n(\n{pts})\n{len(contact.line_edges)}\n(\n{edges})\n")


def measure_ground_contact(workspace, geometry_file: str = "input.stl",
                           floor: tuple[int, str] = DEFAULT_FLOOR) -> GroundContact:
    """How the staged body meets the ground: read its triangles and measure (metres in, as
    every surface staged into a workspace is). Measured with the up axis as z (INS-9): its
    heights are along the up axis, and its contact line is given back in the file's frame."""
    import dataclasses

    tris = read_stl_triangles(Path(workspace) / geometry_file)
    if tuple(floor) == DEFAULT_FLOOR:
        return measure_contact(tris)
    c = measure_contact(to_up_frame(tris, floor))
    if not c.line_points:
        return c
    pts = tuple((float(p[0]), float(p[1]), float(p[2])) for p in from_up_frame(c.line_points, floor))
    return dataclasses.replace(c, line_points=pts)


def domain_from_strategy(analysis: dict, strategy: dict | None = None,
                         symmetry: dict | None = None,
                         flow_axis: str | None = None,
                         ruler_m: float | None = None,
                         ground: bool = False,
                         contact: GroundContact | None = None,
                         floor: tuple[int, str] = DEFAULT_FLOOR,
                         frontal_m2=None, blockage: dict | None = None) -> tuple[list, list]:
    """The far-field box. `frontal_m2`: the body's projected areas along x, y, z (far_field.projected_areas) - with
    it the box's cross-section is widened until the body blocks at most 3% of it (PLAN-cfd-6), the planned margins
    kept as the minimum, the record put in `blockage`; None: the box as the margins give it."""
    dmin, dmax, i_s, ref = _domain_box(analysis, strategy, symmetry, flow_axis, ruler_m, ground, contact, floor)
    if frontal_m2 is not None:
        from meshpipeline.engines.far_field import grow_for_blockage
        fixed: set = set()
        if symmetry and symmetry.get("slab"):
            fixed |= {(int(symmetry["axis"]), "min"), (int(symmetry["axis"]), "max")}
        elif symmetry:
            fixed.add((int(symmetry["axis"]), str(symmetry["side"])))
        if ground:
            fixed.add((int(floor[0]), str(floor[1])))
        try:
            rec = grow_for_blockage(dmin, dmax, i_s, float(frontal_m2[i_s]), fixed=fixed, ruler_m=ref)
        except (TypeError, ValueError, IndexError):
            rec = None
        if rec is not None:
            logger.info("far field: widened %.4g m on each open side for blockage %.3g -> %.3g",
                        rec["grown_m"], rec["blockage_before"], rec["blockage"])
            if blockage is not None:
                blockage.update(rec)
    return dmin, dmax


def _domain_box(analysis: dict, strategy, symmetry, flow_axis, ruler_m, ground, contact,
                floor) -> tuple[list, list, int, float]:
    """(domain_min, domain_max, the streamwise axis, the ruler the margins multiply) - the box the margins give."""
    bmin, bmax, L = analysis["bbox_min"], analysis["bbox_max"], analysis["L"]
    if ground and flow_axis and flow_axis.strip().lower()[-1:] == "xyz"[int(floor[0])]:
        raise ValueError(f"a ground plane lies across {'xyz'[int(floor[0])]}, so the flow cannot "
                         f"travel along {flow_axis} as well")
    m = (strategy or {}).get("domain_margin") or {}
    from meshpipeline.engines.snappy.planner import plan_float
    m = m if isinstance(m, dict) else {}
    up, dn = plan_float(m, "up", 2.0), plan_float(m, "down", 4.0)
    side, vert = plan_float(m, "side", 2.0), plan_float(m, "vert", 2.0)
    # THE RULER the margins multiply. When the approved intent carries a reference length -
    # the unit the user quoted the far-field in, and the unit the extent gate judges the
    # delivered box in - the margins are multiples of THAT, so the number in the request is
    # the number in the plan is the number the judge measures. Sized in streamwise extent
    # and judged in the reference length, a rotor (hub thickness an eighth of the diameter
    # it was quoted in) came out at 0.5-0.6 of every margin asked and seven blocked at
    # domain_extent on every attempt. Without a stated ruler the streamwise extent - a
    # wing's chord - stays the unit the planner is briefed in, exactly as before.
    ruler = float(ruler_m or (strategy or {}).get("reference_length_m") or 0.0) or None
    if ruler:
        L = ruler

    if flow_axis:
        # The user DECLARED the flow direction - the wake room goes downwind of it, whatever
        # the CAD's orientation. Run 12 shipped a +Y-flow part with 16L of wake room on X and
        # 6.67L on Y because this function assumed X; a declaration now binds the box.
        ax = flow_axis.strip().lower()
        sign, letter = (ax[0], ax[1]) if ax[0] in "+-" else ("+", ax[0])
        i_s = {"x": 0, "y": 1, "z": 2}[letter]
        rest = [j for j in range(3) if j != i_s]
        ref = ruler or float((analysis.get("extent") or
                              [bmax[k] - bmin[k] for k in range(3)])[i_s]) or L
        dmin, dmax = list(bmin), list(bmax)
        lo_m, hi_m = (up, dn) if sign == "+" else (dn, up)
        dmin[i_s], dmax[i_s] = bmin[i_s] - lo_m * ref, bmax[i_s] + hi_m * ref
        dmin[rest[0]], dmax[rest[0]] = bmin[rest[0]] - side * ref, bmax[rest[0]] + side * ref
        dmin[rest[1]], dmax[rest[1]] = bmin[rest[1]] - vert * ref, bmax[rest[1]] + vert * ref
        if symmetry and symmetry.get("slab"):
            axx = symmetry["axis"]
            dmin[axx], dmax[axx] = symmetry["pos_lo"], symmetry["pos_hi"]
        elif symmetry:
            axx = symmetry["axis"]
            if symmetry["side"] == "min":
                dmin[axx] = symmetry["pos"]
            else:
                dmax[axx] = symmetry["pos"]
        if ground:
            _lay_floor(dmin, bmin, contact, dmax=dmax, bmax=bmax, floor=floor)
        return dmin, dmax, i_s, float(ref)

    roles = axis_roles(analysis, symmetry)
    i_s, ref = 0, float(L)
    if roles is None:
        dmin = [bmin[0] - up * L, bmin[1] - side * L, bmin[2] - vert * L]
        dmax = [bmax[0] + dn * L, bmax[1] + side * L, bmax[2] + vert * L]
    else:
        # REFERENCE LENGTH is the STREAMWISE extent, not the largest bbox dimension. Far-field
        # distances are quoted in chords by every text and every reviewer, and the planner is
        # briefed in "body-lengths L" meaning exactly that. With L = max(extent), a 2 m span on a
        # 1 m chord silently doubled every margin: a 20-chord brief became 40 chords upstream and
        # 60 downstream - paid for in background cells - while the direction that actually needed
        # the room got the smallest multiplier.
        i_s, i_v, i_p = roles
        # A brief cannot bind a model. The planner is told which direction each key names, and it
        # still emitted vert=0 while reasoning "vert: 0 (spanwise, no padding)" - it had the key
        # meaning the span. That put the far-field boundary flat on the aerofoil's suction and
        # pressure surfaces: 809k cells, 29,657 of them skewed, and a lift number that would have
        # been meaningless had anything downstream accepted it. SPANWISE may legitimately be zero
        # for a slab; the direction a lifting body develops its pressure field in may not.
        _VERT_FLOOR = 2.0
        if vert < _VERT_FLOOR:
            logger.warning("domain_margin vert=%.3g is below the %.3g-body-length floor for external "
                           "flow - raising it. A zero here puts the far-field on the body's own "
                           "surface; only the SPANWISE margin may be zero.", vert, _VERT_FLOOR)
            vert = _VERT_FLOOR
        ref = ruler or float(_extent_of(analysis)[i_s]) or L
        dmin, dmax = list(bmin), list(bmax)
        dmin[i_s], dmax[i_s] = bmin[i_s] - up * ref,   bmax[i_s] + dn * ref
        dmin[i_v], dmax[i_v] = bmin[i_v] - vert * ref, bmax[i_v] + vert * ref
        dmin[i_p], dmax[i_p] = bmin[i_p] - side * ref, bmax[i_p] + side * ref
    if symmetry and symmetry.get("slab"):
        # Both ends of the sweep axis ARE the domain: a 2.5D slab is not padded spanwise, or the
        # symmetry planes would sit out in the far field with fluid between them and the body.
        ax = symmetry["axis"]
        dmin[ax], dmax[ax] = symmetry["pos_lo"], symmetry["pos_hi"]
    elif symmetry:
        ax = symmetry["axis"]
        if symmetry["side"] == "min":
            dmin[ax] = symmetry["pos"]
        else:
            dmax[ax] = symmetry["pos"]
    if ground:
        _lay_floor(dmin, bmin, contact, dmax=dmax, bmax=bmax, floor=floor)
    return dmin, dmax, i_s, float(ref)


#: The background box's budget: total cells before refinement, and a per-axis sanity bound.
BG_CELL_BUDGET = 600_000
BG_MAX_DIV = 256
#: blockMesh sanity minimum per axis. A thin slab's span axis sits on it, finer than the rest.
BG_MIN_DIV = 12


def background_grid(ext, base: float, *, budget: int = BG_CELL_BUDGET,
                    max_div: int = BG_MAX_DIV, min_div: int = BG_MIN_DIV) -> tuple[list[int], int]:
    """Divisions of the background box, with CUBIC cells, and how many doublings that took.

    The cell starts at the recommender's base cell and doubles until the whole box fits the
    budget; every axis gets the same cell. Returns (divisions, k): the cell is base * 2**k on
    every axis (to the rounding of a whole number of cells, or finer on an axis held at
    min_div), and k is the number of levels the surface must be bumped by to keep the wall cell
    the recommender intended.

    Cubic matters for the wall. The old fit trimmed the LONGEST axis until the box fitted, which
    walks every far-field box towards the same count on each axis: a 2 x 5 x 1.5 m car box came
    out 82 x 82 x 82, cells 3.3 times longer along the flow than up, every refinement level
    copying that shape down to the body (job 9548829e). snappyHexMesh sizes a cell, a layer and
    its warped-face test from ONE edge length per level - the shortest - so on such cells the
    relative layer stack is sized for the short edge, the long faces read as warped and lose their
    layers, and snapped cells cut across their long edge come out highly non-orthogonal."""
    base = float(base)
    if not (math.isfinite(base) and base > 0.0):
        raise ValueError(f"background_grid needs a positive base cell, got {base!r}")
    e = [max(float(v), 0.0) for v in ext]
    div = [min_div] * 3
    for k in range(64):
        h = base * (2.0 ** k)
        div = [max(int(min_div), int(round(v / h))) for v in e]
        if (max(div) <= max_div and div[0] * div[1] * div[2] <= budget) or \
                all(d <= min_div for d in div):
            return div, k
    return div, 63


#: The castellated mesh of an external body, per unit of what drives it, fitted on eight finished
#: lab runs on main (castellated cells built / estimated, millions: SAE notchback 1.19 / 1.34,
#: Windsor 1.12 / 1.42, Ahmed 1.01 / 1.45, ONERA M6 0.89 / 1.14, bluff cylinder 0.77 / 1.04,
#: Toyota Supra 2.43 / 2.30, F1 front wing 1.12 / 0.70, CRM high-lift 0.93 / 0.65 - within about
#: 45 %, high on smooth bulky bodies and low on many-element ones): the surface and feature
#: refinement leave about this many surface-level cells per surface-level cell of wall area ...
CAST_SURFACE_CELLS = 5.5
#: ... and the two distance bands come out about this many times the cells of their own volume
#: on one side of the wall.
CAST_BAND_GRADING = 2.0


def castellated_estimate(*, area: float | None, divisions, base_cell: float, surface_level: int,
                         near: tuple[float, int], far: tuple[float, int], face_factor: float = 1.0) -> float | None:
    """The cells snappyHexMesh's castellation reaches for an external body before any extra
    region (the count maxGlobalCells is checked against): the background, the wall's surface
    refinement and its two distance bands. None when the wall area is unknown.
    CFDREQ-51: `face_factor` - how many times area / wall cell^2 the wall's faces come to (the feature band's price,
    RUN-12, or a stopped pass's measure, RUN-8) - scales the surface refinement too: the lab's no-band snappy meshes
    built 1.0-2.1 times the priced faces and 0.6-1.5 times the castellated cells estimated without it."""
    try:
        a = float(area)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if not (math.isfinite(a) and a > 0.0 and base_cell > 0.0):
        return None
    (d0, l0), (d1, l1) = near, far
    h_s = base_cell / 2.0 ** int(surface_level)
    h_0 = base_cell / 2.0 ** int(l0)
    h_1 = base_cell / 2.0 ** int(l1)
    background = float(math.prod(int(v) for v in divisions))
    surface = CAST_SURFACE_CELLS * max(1.0, float(face_factor or 1.0)) * a / h_s ** 2
    bands = a * (float(d0) / h_0 ** 3 + max(0.0, float(d1) - float(d0)) / h_1 ** 3)
    return background + surface + CAST_BAND_GRADING * bands


#: THE LAYER CELLS a budget must leave room for. maxGlobalCells bounds the CASTELLATED mesh only;
#: the layer stage then adds about one cell per wall face per layer. On a bulky body that is a third
#: on top (final/castellated 1.32 at the median of 70 lab runs); on a large thin plate, whose
#: castellated mesh is mostly wall cells, it is many times over (propeller rig A2: 2.0M castellated,
#: 2.2M wall faces, 5 layers -> 13.0M). So the final count is estimated as the castellated count
#: times (1 + layers x the share of it that touches the wall), the share read from the plan's own
#: numbers: wall faces about area / wall cell^2, against castellated_estimate.
def final_estimate(*, castellated: float | None, budget: int, area: float | None, wall_cell: float,
                   n_layers: int, face_factor: float = 1.0) -> float | None:
    """The cells the finished mesh comes to: the castellated mesh (castellated_estimate, held to
    the budget snappyHexMesh stops refining at) and its layers. None when it cannot be estimated.
    `face_factor`: how many times area / wall cell^2 the wall's faces really are, when a stopped pass
    of this case has measured it (size_brake.learned_face_factor); 1 before any pass has."""
    try:
        a = float(area)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if castellated is None or castellated <= 0 or not (a > 0.0) or wall_cell <= 0.0:
        return None
    built = min(float(castellated), float(budget))
    wall_share = min(1.0, max(1.0, float(face_factor or 1.0)) * (a / wall_cell ** 2) / float(castellated))
    return built * (1.0 + max(0, int(n_layers)) * wall_share)


#: snappyHexMesh's buffer of cells of each level between two levels (the dicts' nCellsBetweenLevels): the width
#: of the feature band the wall's faces are priced with (engines/snappy/wall_price, RUN-12).
NCELLS_BETWEEN_LEVELS = 3


#: The castellation budget is never cut under this share of the plan's: snappyHexMesh stops refining
#: at maxGlobalCells, and a budget cut far enough stops it before the surface reaches the level that
#: seals the body (lab, 25 Oct: A1/A2 cut to ~0.1M castellated cells came back with no body faces).
CASTELLATION_FLOOR_SHARE = 0.25


def castellation_budget(budget: int, final: float | None, *, margin: float,
                        floor: int = 200_000) -> int:
    """maxGlobalCells for a plan whose finished mesh is estimated at `final`: the plan's budget, or
    - when the estimate passes `margin` times it - the budget cut so the castellated mesh AND its
    layers land inside it, never under CASTELLATION_FLOOR_SHARE of the plan (nor `floor`)."""
    if final is None or final <= margin * float(budget):
        return int(budget)
    least = max(int(floor), int(CASTELLATION_FLOOR_SHARE * float(budget)))
    return max(least, int(float(budget) * float(budget) / float(final)))


def planned_cells_on_record(workspace) -> int | None:
    """EngineSpec.planned_cells_on_record for snappyHexMesh: the cells the case written in
    `workspace` was planned at, from the record render_snappy_case wrote beside it
    (size_brake.PLAN_CELLS_FILE, `plan_cells` - the finished mesh's cells, layers and the gap
    boxes included). None when the case carries no record: nothing is estimated from the dicts."""
    from meshpipeline.engines.size_brake import PLAN_CELLS_FILE
    try:
        rec = json.loads((Path(workspace) / PLAN_CELLS_FILE).read_text())
    except (OSError, ValueError, TypeError):
        return None
    v = rec.get("plan_cells") if isinstance(rec, dict) else None
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def _user_background(ask, ext, base, div, deficit):
    from meshpipeline.engines import cfd_requirements as CR
    return CR.snappy_background(ask, ext, base, div, deficit)


def _user_levels(ask, base_actual, **kw):
    from meshpipeline.engines import cfd_requirements as CR
    return CR.snappy_levels(ask, base_actual, **kw)


def _user_wake(ask, wake, *, wall_cell):
    from meshpipeline.engines import cfd_requirements as CR
    return CR.snappy_wake(ask, wake, wall_cell=wall_cell)


def _user_budget_for_sizes(ask, max_cells, estimate):
    from meshpipeline.engines import cfd_requirements as CR
    return CR.budget_for_sizes(ask, max_cells, estimate)


def render_snappy_case(workspace, *, surface_name: str, feature_file: str, analysis: dict,
                       recommendation: dict, domain_min, domain_max,
                       strategy: dict | None = None, dimensionality: str = "3D",
                       symmetry: dict | None = None,
                       surface_regions: list | None = None,
                       layer_counts: dict | None = None,
                       layer_overrides: dict | None = None,
                       ground: str | None = None,
                       farfield: str = "farfield",
                       class_regions: bool = True,
                       outside_points: list | None = None,
                       wake: WakeRequest | None = None,
                       contact: GroundContact | None = None,
                       gap_field: tuple | None = None,
                       part_sizes: dict | None = None,
                       ground_floor: tuple[int, str] = DEFAULT_FLOOR,
                       requirements=None) -> dict:
    ws = Path(workspace)
    strategy = strategy or {}
    rec = recommendation
    base = rec["base_cell"]
    # CFDREQ-1..7: THE USER'S REQUIREMENTS from their notes (engines/cfd_requirements.Ask, the driver reads it). None:
    # every line below writes exactly the case it always has
    _ask = requirements
    if (dimensionality or "3D").upper() == "2D":
        # UPSTREAM TRUTH: snappyHexMesh is a 3D mesher. The former pseudo-2D workflow
        # (thin slab + extrudeMesh collapse) was removed - real 2D Cartesian meshing is
        # cfMesh cartesian2DMesh. Admission rejects snappy+2D; this guard is the backstop.
        raise ValueError("snappyHexMesh is a 3D engine in this system - 2D was removed; "
                         "use cfmesh (cartesian2DMesh) for 2D Cartesian meshes")

    domain_min, domain_max = list(domain_min), list(domain_max)
    ext = [float(domain_max[i] - domain_min[i]) for i in range(3)]

    # coarse background grid over the WHOLE domain (snappy refines down); clamp so a large
    # far-field box never explodes the background cell count.
    #
    # The clamp used to be a flat per-axis cap of 80, which spent the budget in the wrong
    # currency. Background cells grow LINEARLY with div; the `deficit` compensation below grows
    # the refinement level, and cells grow EXPONENTIALLY with level (8x per level in 3D). On a
    # 20-chord far field the flat cap forced base_actual = 1.025 m against an intended 0.0833 m -
    # 12x coarse - which bought a 37k-cell background and paid for it with FOUR extra refinement
    # levels. That is a ~4000x multiplier on the wall shell to save 500k background cells, and it
    # OOM-killed snappy at both 8 GiB and 16 GiB.
    #
    # So budget the background directly - with CUBIC cells (background_grid): the same cell on
    # every axis, coarsened in whole doublings until the box fits the budget.
    div, deficit = background_grid(ext, base)
    if _ask is not None and (_ask.global_m or _ask.max_m or _ask.wall_m):
        div, deficit = _user_background(_ask, ext, base, div, deficit)

    # DOMAIN-DECOUPLED RESOLUTION. A refinement LEVEL is relative to the background base cell,
    # but the budget (needed so a large far-field doesn't explode the background) makes the
    # ACTUAL base cell coarser than the recommender assumed. Uncompensated, a big domain
    # silently coarsens the wall until cells are larger than the feature (the aircraft failure:
    # 0.125 m cells on a 0.05 m wing). Every level is bumped by the DEFICIT - the number of
    # whole doublings background_grid took - so the ABSOLUTE wall cell the recommender intended
    # is held regardless of domain size, on every axis alike. deficit=0 when the budget doesn't
    # bite (small domains - e.g. an airfoil - are unchanged). snappy's maxGlobalCells is the hard
    # budget backstop and the distance bands are already in absolute units, so this cannot
    # explode the count - the fine cells stay a thin shell on the wall.
    base_actual = max(ext[i] / max(div[i], 1) for i in range(3))
    _HARD_MAX_LEVEL = 10

    # levels - the surface level is FLOORED at the body-sealing level the recommender computed
    # (going coarser leaks the carve → 0 wall faces) and CEILINGed at the budget-afford level
    # (going finer explodes the count). The strategy may move WITHIN [floor, afford], never below.
    # Each level is shifted up by `deficit` to undo the clamp's coarsening (see above).
    floor = min(_HARD_MAX_LEVEL, int(rec["surface_level"][0]) + deficit)
    if _ask is not None:
        floor = max(0, floor)
    ceil_ = min(_HARD_MAX_LEVEL, max(floor, int(rec.get("afford_level", floor)) + deficit))
    from meshpipeline.engines.snappy.planner import plan_float, plan_int
    so = strategy.get("surface_level")
    lvl = floor if not so else max(floor, min(plan_int(strategy, "surface_level", floor - deficit)
                                              + deficit, ceil_))
    smin = smax = lvl
    flevel = plan_int(strategy, "feature_level", int(rec["feature_level"]))
    flevel = min(_HARD_MAX_LEVEL, max(smax, min(flevel, int(rec["feature_level"])) + deficit))
    bands = rec["distance_bands"]
    if _ask is not None:
        # CFDREQ-2: the size at the walls (or the body's own size in a note), and the smallest cell - as levels
        # on the background cell really used; the body-sealing level is never undercut (validity)
        _HARD_MAX_LEVEL, smin, smax, flevel = _user_levels(
            _ask, base_actual, floor=floor, level=smax, flevel=flevel, regions=surface_regions or [],
            part_levels=bool(part_sizes and (part_sizes.get("reading") or {}).get("status") == "used"))
        wake = _user_wake(_ask, wake, wall_cell=base_actual / 2 ** smax)
    _wake_level = smax
    if _ask is not None:
        # CFDREQ-17: in wall-function mode the wall's cells and the first layer are chosen together - the wall is
        # coarsened (never past the sealing floor, nor under 100 cells along the body) until the y+ 50 first layer
        # fits under its cells; the wake keeps the wall's planned level
        from meshpipeline.engines import cfd_requirements as _CRw
        _lv_wf = _CRw.wall_function_level(_ask, base_actual, level=smax, floor=floor)
        if _lv_wf < smax:
            logger.info("render_snappy_case: wall level %d -> %d so the wall-function first layer fits (%s)",
                        smax, _lv_wf, _ask.wall_level_note)
            smax = _lv_wf
            smin = min(smin, smax)
            flevel = max(flevel, smax)
    if deficit:
        logger.info("render_snappy_case: clamp deficit=%d → levels bumped (base_assumed=%.4g "
                    "base_actual=%.4g surf=%d feat=%d) to hold absolute wall resolution",
                    deficit, base, base_actual, smax, flevel)
    ang = rec["resolve_feature_angle"]
    max_cells = int(strategy.get("max_cells", 8_000_000))

    # THE CONTACT LINE of a body the raised floor cuts (engines/ground_contact.py). The cut only
    # helps if the mesh resolves it: on the Ahmed variant a floor raised 8 mm under 9 mm wall
    # cells left ground faces skewed to 8.5 along the cut nose, and the same floor with the cells
    # on the contact line refined to the depth of the cut meshed clean. So the line where body
    # and floor meet becomes a feature edge of its own - refined until its cells are no larger
    # than the cut is deep (never below the wall level, at most two levels above it), and
    # snapped to, so the patch's rim is crisp. A seated or free body writes none of it.
    _contact_feature = ""
    _contact_file = ws / "constant" / "triSurface" / CONTACT_LINE_FILE
    if ground and contact is not None and contact.line_edges and contact.penetration_m > 0:
        clevel = int(math.ceil(math.log2(max(base_actual / contact.penetration_m, 1.0)) - 1e-9))
        clevel = min(_HARD_MAX_LEVEL, smax + 2, max(smax, clevel))
        _contact_file.parent.mkdir(parents=True, exist_ok=True)
        _contact_file.write_text(_contact_line_emesh(contact))
        _contact_feature = f' {{ file "{CONTACT_LINE_FILE}"; level {clevel}; }}'
    elif _contact_file.exists():
        _contact_file.unlink()              # a re-plan without a cut leaves no stale line behind

    def vf(p) -> str:
        return f"({p[0]:.6g} {p[1]:.6g} {p[2]:.6g})"

    # locationInMesh - a far-field corner, GUARANTEED in the fluid (body is centred with margin).
    loc = [domain_min[i] + 0.02 * ext[i] for i in range(3)]

    # SEALED SPACES (engines/sealed_cavities.py). A point inside each space the far field reaches
    # only through gaps too narrow to mesh is a place the mesh must NOT reach: snappyHexMesh walks
    # the leak path from locationInMesh to it and closes the narrow gap on that path with a wall
    # face, instead of meshing the whole inside through a slit. With no points the dict is
    # exactly what it has always been.
    _pts = [p for p in (outside_points or []) if p is not None and len(p) == 3]
    _outside = (f"\n  locationsOutsideMesh ({' '.join(vf(p) for p in _pts)}); useLeakClosure true;"
                if _pts else "")

    V = [(domain_min[0], domain_min[1], domain_min[2]), (domain_max[0], domain_min[1], domain_min[2]),
         (domain_max[0], domain_max[1], domain_min[2]), (domain_min[0], domain_max[1], domain_min[2]),
         (domain_min[0], domain_min[1], domain_max[2]), (domain_max[0], domain_min[1], domain_max[2]),
         (domain_max[0], domain_max[1], domain_max[2]), (domain_min[0], domain_max[1], domain_max[2])]
    # THE BOX'S FACES and the patch each becomes. Every face is far field until a declaration
    # claims it: a 2.5D slab's two sweep ends (both symmetryPlanes - emitting only one left the
    # second declared patch with zero faces), a half-model's cut (one symmetryPlane), and the floor
    # under a body on the ground (a wall, under the name the user declared). Unclaimed faces stay
    # one far-field patch, in the order the all-farfield box has always listed them, under the
    # name the user DECLARED for the far field - written as `farfield` whatever they called it, a
    # far field named "far_field" or "freestream" came back with zero faces after the whole run.
    _claims: list[tuple[str, str, str]] = []
    if symmetry and symmetry.get("slab"):
        _claims += [(symmetry["lo_name"], "symmetryPlane", _BOX_FACES[(symmetry["axis"], "min")]),
                    (symmetry["hi_name"], "symmetryPlane", _BOX_FACES[(symmetry["axis"], "max")])]
    elif symmetry:
        _claims.append((symmetry["name"], "symmetryPlane",
                        _BOX_FACES[(symmetry["axis"], symmetry["side"])]))
    if ground:
        _floor = _BOX_FACES[(int(ground_floor[0]), ground_floor[1])]     # INS-9: under the confirmed up axis
        if any(face == _floor for _, _, face in _claims):
            raise ValueError(f"the ground plane '{ground}' and a symmetry plane both claim the "
                             f"box's {'xyz'[int(ground_floor[0])]}-{ground_floor[1]} face")
        _claims.append((ground, "wall", _floor))
    _ff = "".join(f for f in _ALL_BOX_FACES if f not in {face for _, _, face in _claims})
    _boundary = ("boundary (" + " ".join(
        [f"{farfield or 'farfield'} {{ type patch; faces ({_ff}); }}"]
        + [f"{name} {{ type {kind}; faces ({face}); }}" for name, kind, face in _claims]) + ");")
    (ws / "system" / "blockMeshDict").write_text(
        _HDR.format(cls="dictionary", obj="blockMeshDict")
        + "scale 1; vertices (" + "".join(vf(p) for p in V)
        + f");\nblocks (hex (0 1 2 3 4 5 6 7) ({div[0]} {div[1]} {div[2]}) simpleGrading (1 1 1)); edges ();\n"
        + _boundary + "\nmergePatchPairs ();\n")


    # layers - survival settings baked in (nRelaxedIter + relaxed quality + tet veto off), so
    # layers don't roll back to 0% on sharp edges. The builder only chooses count/thickness.
    # The thin-feature layer policy may LOCALLY override the count per class region
    # (layer_counts) and relax the termination knobs (layer_overrides); with neither given the
    # authored dict is byte-identical to the historical one - pinned by regression test.
    n_layers = max(0, plan_int(strategy, "n_layers", 3))
    last_rel = plan_float(strategy, "last_layer_rel", 0.35)
    if last_rel <= 0.0:
        last_rel = 0.35
    layer_counts = {str(k): max(0, int(v)) for k, v in (layer_counts or {}).items()}

    def _n_for(patch: str) -> int:
        return layer_counts.get(patch, n_layers)
    _min_thick = float((layer_overrides or {}).get("min_thickness_rel", 0.05))
    (b0d, b0l), (b1d, b1l) = bands
    near_band_level = min(int(b0l) + deficit, smax + 2)   # bumped with the surface (see deficit above)
    if _ask is not None:
        near_band_level = max(smax, min(near_band_level, _HARD_MAX_LEVEL))

    # quality vs coverage: "balanced" buys layer coverage with relaxed cell quality (some
    # high-skew cells); "strict" enforces a real tet quality + tighter relaxed bounds so
    # checkMesh passes (skew < 4), trading a few % coverage. The builder flips this on high skew.
    # "balanced" splits the bars by STAGE (balanced_quality): the snap keeps the tet check, the
    # layers alone get it relaxed.
    if strategy.get("quality") == "strict":
        min_tet, relaxed_no, n_relaxed, medial = "1e-13", 65, 6, 0.3
        relaxed_tet = ""
    else:
        min_tet, relaxed_no, n_relaxed, medial, relaxed_tet = balanced_quality()
    _med_override = (layer_overrides or {}).get("max_thickness_to_medial")
    if _med_override is not None:
        medial = float(_med_override)
    # REGION-WISE DECLARATION. Named solids in the surface become named patches: snappyHexMesh
    # emits <surface>_<region> for each, so the layer entry becomes a pattern covering them all.
    # With no regions every fragment is empty and the dict is exactly what it has always been.
    _names = [str(r) for r in (surface_regions or []) if str(r).strip()]
    _geo_regions = (" regions { " + " ".join(f"{r} {{ name {r}; }}" for r in _names) + " }"
                    if _names else "")
    # PLAN-cfd-4: THE SIZES THE USER ASKED FOR, PART BY PART (engines/snappy/part_levels): a part that is its own
    # region gets its own level, finer or coarser; a part merged into a wall with others is refined near its own
    # surface (a distance region on its own file). None: the dict is exactly what it has always been.
    _part_lv: dict = {"regions": {}, "refine": {}, "words": []}
    if part_sizes and (part_sizes.get("reading") or {}).get("status") == "used":
        from meshpipeline.engines.snappy import part_levels as PL
        _part_lv = PL.plan(part_sizes.get("reading"), part_sizes.get("by_id") or {}, base_m=float(base_actual),
                           smin=int(smin), smax=int(smax), regions=_names)
    _lv_of = {r: _part_lv["regions"].get(r, (smin, smax)) for r in _names}
    if _ask is not None:
        _lv_of.update({r: v for r, v in getattr(_ask, "region_levels", {}).items() if r in _lv_of})
    _ref_regions = (" regions { "
                    + " ".join(f"{r} {{ level ({_lv_of[r][0]} {_lv_of[r][1]}); patchInfo {{ type wall; }} }}"
                               for r in _names) + " }"
                    if _names else "")
    # CFDREQ-64: BOUNDARY LAYERS TYPED WITH FACES PICKED - the wall's triangles on those faces become regions of their
    # own, so each takes its own count; the split surface is a file of its own (triSurface/layers_here: the review
    # surface and the feature edges stay the uncut wall's), folded back into its wall after meshing (createPatchDict)
    _lh_split = None
    _geo_file = ""
    if _ask is not None:
        from meshpipeline.engines import cfd_layers_here as _LH
        _lh_split = _LH.split_surface(_ask, ws, ws / "constant" / "triSurface" / f"{surface_name}.stl", surface_name,
                                      _names, box=(analysis["bbox_min"], analysis["bbox_max"]))
        if _lh_split is not None:
            _base_lv, _base_n = dict(_lv_of), {r: _n_for(r) for r in (_names or [surface_name])}
            _names = list(_lh_split.names)
            _geo_file = f' file "{_lh_split.file}";'
            _geo_regions = " regions { " + " ".join(f"{r} {{ name {r}; }}" for r in _names) + " }"
            _lv_of = {r: _base_lv.get(_lh_split.source.get(r, r), (smin, smax)) for r in _names}
            _ref_regions = (" regions { " + " ".join(
                f"{r} {{ level ({_lv_of[r][0]} {_lv_of[r][1]}); patchInfo {{ type wall; }} }}" for r in _names) + " }")
            layer_counts.update(_LH.counts(_ask, _lh_split, _base_n, default=n_layers))
    _part_geom = _part_refine = ""
    for _pname, _plevel in _part_lv["refine"].items():
        from meshpipeline.engines.snappy import part_levels as PL
        _pf = f"partref_{PL.safe(_pname)}"
        if not (ws / "constant" / "triSurface" / f"{_pf}.stl").exists():
            continue
        _band = PL.BAND_CELLS * float(base_actual) / 2 ** int(_plevel)
        _part_geom += f" {_pf}.stl {{ type triSurfaceMesh; name {_pf}; }}"
        _part_refine += f" {_pf} {{ mode distance; levels (({_band:.6g} {int(_plevel)})); }}"
    # CFDREQ-34: a size typed with faces picked on the body - each picked place's own surface refines the cells
    # within a few of its cells (a distance refinement: never a patch, the body's layers stay as planned)
    _picked_lv: list[int] = []
    if _ask is not None:
        from meshpipeline.engines import cfd_requirements as _CRp
        # the wall's own cell is the near band's (CFDREQ-36 prices the picked face against the wall as built)
        for _pk in _CRp.snappy_picked(_ask, ws, base_m=base_actual, wall_level=int(max(smax, near_band_level)),
                                      hard_max=_HARD_MAX_LEVEL, box=(analysis["bbox_min"], analysis["bbox_max"]),
                                      layers=max([n_layers, *layer_counts.values()])):
            _part_geom += f" {_pk['file']} {{ type triSurfaceMesh; name {_pk['name']}; }}"
            _part_refine += f" {_pk['name']} {{ mode distance; levels (({_pk['distance_m']:.6g} {_pk['level']})); }}"
            _picked_lv.append(int(_pk["level"]))
    # ONE ENTRY PER REGION, by the patch's real name. snappyHexMesh names a region patch after the
    # region itself, not <surface>_<region>: a pattern built on the surface name matches nothing,
    # and OpenFOAM says so in the log and then adds no layers at all - a wall-resolved case would
    # come back silently without its boundary layer.
    _layers = (" ".join(f"{r} {{ nSurfaceLayers {_n_for(r)}; }}" for r in _names)
               if _names else f"{surface_name} {{ nSurfaceLayers {_n_for(surface_name)}; }}")
    # addLayers reflects what is actually REQUESTED somewhere: a policy that zeroes every
    # region's count must not leave the layer stage running against an all-zero table.
    _any_layers = (any(_n_for(r) > 0 for r in _names) if _names
                   else _n_for(surface_name) > 0)
    # minVol from the mesh's own finest wall cell (layer_min_vol): the feature/near-band level
    _finest = (min(ext[i] / max(div[i], 1) for i in range(3))
               / (2 ** max(smax, flevel, near_band_level, *_picked_lv)))
    _min_vol = layer_min_vol(_finest, n_layers=max([n_layers, *layer_counts.values()]),
                             min_thickness_rel=_min_thick)
    # CFDREQ-51: THE WALL'S FACES AS THE CASE WILL REFINE THEM, PRICED BEFORE ANY PLAN USES THEM - the face factor
    # (a stopped pass's measured one, RUN-8, else the feature band's price, RUN-12) on the castellated wall cells
    # and the layers alike, for every estimate below (the wake's, the gaps', the thin parts' base, the need)
    _face_learned = max(1.0, float(strategy.get("_wall_face_factor") or 1.0))
    _face_priced, _feat_len = 1.0, 0.0
    if _face_learned <= 1.0:
        from meshpipeline.engines.snappy import wall_price as _wp
        _face_priced, _feat_len = _wp.priced_face_factor(
            ws / "constant" / "triSurface" / f"{surface_name}.stl", area=analysis.get("surface_area"),
            wall_cell=base_actual / (2 ** smax), surface_level=smax, feature_level=flevel,
            included_angle=_wp.included_angle_of(ws), n_between=NCELLS_BETWEEN_LEVELS)
    _face_k = max(_face_learned, _face_priced)

    def _body_cast() -> float | None:
        return castellated_estimate(area=analysis.get("surface_area"), divisions=div, base_cell=base_actual,
                                    surface_level=smax, near=(b0d, near_band_level), far=(b1d, max(1, smin - 1)),
                                    face_factor=_face_k)
    # THE WAKE (engines/wake_region.py). Graded boxes behind the body, along the flow, each one
    # level coarser and longer than the one inside it, sized on the background cell the mesher
    # really uses and held to a share of this run's cell budget. Without them the cells behind
    # the body coarsened straight back to the background a few wall cells downstream, and a
    # review that asked for a resolved wake could never be answered by a rebuild (job 679ae2a9).
    # No request (an internal case, a caller that owns no flow) authors the historical dict.
    _wake = None
    _wake_raise = 0.0                    # RUN-18: the cells the near wake and the near-body box raised the budget by
    from meshpipeline.engines import cell_need as _CN
    if wake is not None:
        _wake = plan_wake(body_min=analysis["bbox_min"], body_max=analysis["bbox_max"],
                          domain_min=domain_min, domain_max=domain_max,
                          flow_axis=wake.flow_axis, base_cell=base_actual, surface_level=_wake_level,
                          budget_cells=max_cells, knobs=wake.knobs, ruler_m=wake.ruler_m,
                          grounded=bool(ground), floor=ground_floor,
                          # what the body itself costs, so the wake never starves the wall's
                          # refinement of the budget snappyHexMesh stops refining at
                          body_cells=_body_cast())
        logger.info("render_snappy_case: %s", _wake.summary())
    # PLAN-cfd-7: BESIDE THE BODY, a box at 50 cells per wake length; it and a protected near wake past the wake's
    # share are paid for - the budget raised by what they cost, within one job's limit, never past a count of the user's
    _near = None
    _near_geom = _near_refine = ""
    if _wake is not None and _wake.scale_m > 0:
        from meshpipeline.engines.wake_region import plan_near_body
        _near = plan_near_body(body_min=analysis["bbox_min"], body_max=analysis["bbox_max"], domain_min=domain_min,
                               domain_max=domain_max, scale_m=_wake.scale_m, base_cell=base_actual,
                               surface_level=_wake_level)
        if _near is not None:
            _near_geom = f" {_NEAR_BOX} {{ type searchableBox; min {vf(_near.box_min)}; max {vf(_near.box_max)}; }}"
            _near_refine = f" {_NEAR_BOX} {{ mode inside; levels ((1e15 {_near.level})); }}"
            logger.info("render_snappy_case: near-body box at level %d (cells %.3g mm, about %.2g M)",
                        _near.level, _near.cell_m * 1e3, _near.cells / 1e6)
        _extra = (_wake.raised if _wake.near else 0.0) + (_near.cells if _near is not None else 0.0)
        if _extra > 0 and not (_ask is not None and _ask.user_budget()):
            # RUN-18: within the user's count, else the size built without asking
            _lim = int(strategy.get("_cell_limit") or _CN.job_limit(_ask))
            _was_cells = max_cells
            max_cells = int(min(float(_lim), float(max_cells) + _extra))
            _wake_raise = float(max_cells - _was_cells)
            if max_cells > _was_cells:
                logger.info("render_snappy_case: cell budget %d -> %d for the near wake and the near-body box",
                            _was_cells, max_cells)
    _wake_tiers = list(_wake.tiers) if _wake is not None else []
    _wake_geom = "".join(
        f" {_WAKE_BOX}{k} {{ type searchableBox; min {vf(t.box_min)}; max {vf(t.box_max)}; }}"
        for k, t in enumerate(_wake_tiers))
    _wake_refine = "".join(f" {_WAKE_BOX}{k} {{ mode inside; levels ((1e15 {t.level})); }}"
                           for k, t in enumerate(_wake_tiers))
    # THE GAPS BETWEEN THE BODY'S PARTS (engines/gap_sizing; cad/shape_traits.body_gap_field):
    # a wheel and its arch, a flap and its slot get the rule's 13 cells across, boxed there only,
    # with snappy's cell ceiling raised to what they cost - within the compute limit. External
    # flow has no floor gate to refuse a mesh, so over the limit the gaps get as many as it holds,
    # and the run says so. No field (one body, or none read) authors the historical dict.
    if _ask is not None:
        # CFDREQ-3: a budget of ours gives way to the user's sizes (up to the largest machine); theirs stands
        max_cells = _user_budget_for_sizes(_ask, max_cells, final_estimate(
            castellated=_body_cast(),
            budget=10 ** 12, area=analysis.get("surface_area"), wall_cell=base_actual / (2 ** smax),
            n_layers=max([n_layers, *layer_counts.values()]) if _any_layers else 0, face_factor=_face_k))
    _gap = None
    _gap_geom = _gap_refine = ""
    _planned_cells = max_cells          # the plan's budget before the gap boxes price themselves in
    if gap_field is not None:
        _gap, max_cells = _plan_body_gaps(
            gap_field, wall_cell=base_actual / (2 ** smax), budget=max_cells,
            base_cells=_body_cast(),
            n_layers=max([n_layers, *layer_counts.values()]) if _any_layers else 0,
            wall_area=analysis.get("surface_area"),
            # CFDREQ-3: within the user's own count when they set one (engines/snappy/drivers._plan_limit)
            limit=strategy.get("_cell_limit"))
        for k, b in enumerate(_gap.regions if _gap is not None else []):
            _lvl = min(_HARD_MAX_LEVEL, smax + int(b.get("level_bump", 1)))
            _gap_geom += (f" {_GAP_BOX}{k} {{ type searchableBox; min {vf(b['min'])}; "
                          f"max {vf(b['max'])}; }}")
            _gap_refine += f" {_GAP_BOX}{k} {{ mode inside; levels ((1e15 {_lvl})); }}"

    # CFDREQ-43/44: THE BODY'S THIN PARTS (a wing, a fin, a trailing edge) get cells of their own size, in a band round
    # their own faces - about 4 across each region's own thickness, within what one job builds (engines/thin_body). A
    # size the user typed wins: their levels stand, and the thin parts' cells across are said
    _thin_geom = _thin_refine = _thin_note = ""
    _thin_plan = None                    # CFDREQ-48 reads the plan's kept bands when the layers are written
    _band_split: dict = {}               # CFDREQ-48 split mode: {band patch: area m2}
    from meshpipeline.engines import thin_body as _TB
    from meshpipeline.engines.workspace_facts import read_flow_topology as _flow_of
    _wall_stl = ws / "constant" / "triSurface" / f"{surface_name}.stl"
    # RUN-19: a need record left by an earlier pass never speaks for this one
    (ws / _CN.FILE).unlink(missing_ok=True)
    if (_flow_of(ws) or "external") != "internal" and _wall_stl.exists():
        if _TB.sizes_typed(_ask):
            _thin_note = _TB.typed_words(_ask, base_actual / (2 ** smax), _wall_stl)
        else:
            # RUN-18: the thin parts grow the plan up to the user's count, else the size built without asking
            _t_lim = int(strategy.get("_cell_limit") or _CN.job_limit(_ask))
            _t_lay = max([n_layers, *layer_counts.values()]) if _any_layers else 0
            # CFDREQ-51: the base as the case will build it - the wall's faces at their priced factor, castellated
            # and layered (the lab's 12 bodies: 0.63-1.15 of what they built, was 0.70-1.57; the aircraft of 30 Nov
            # planned 1.26 M and built about 3.3 M) - and on a re-plan never under what the attempt before built
            _t_base = final_estimate(
                castellated=_body_cast(),
                budget=10 ** 12, area=analysis.get("surface_area"), wall_cell=base_actual / (2 ** smax),
                n_layers=_t_lay, face_factor=_face_k) or float(_planned_cells)
            _t_used = _TB.retry_base(ws, float(_t_base) + _wake_raise + float(max(0, max_cells - _planned_cells)))
            # held to THIS PASS's budget (the planner's, cut on a coarser retry), not the job's limit alone: a retry
            # re-planned smaller gets a smaller thin plan (pass 3 of a drone rebuilt the same 3.37 M-cell plan)
            # CFDREQ-46: the attempt after one whose wall missed the thin parts while their plan was held back plans
            # them at their full rule, within the one-job limit
            _t_full = _TB.full_rule_asked(ws, "snappy")
            # RUN-18: THE FULL RULE IN THE FIRST PLAN - the thin parts get all the room the limit leaves over the base,
            # so a part that needs its thin parts at the rule gets them on attempt 1; only a pass re-planned coarser
            # (a timeout, the size brake: its budget cut under the plan's first) keeps the pass's own share
            _t_cut = int(strategy.get("_plan_cells") or 0) > int(_planned_cells) > 0
            _thin = _TB.for_stl(_wall_stl, wall_cell=base_actual / (2 ** smax),
                                budget_cells=(_TB.thin_budget(_t_used, min(float(_planned_cells), float(_t_lim)),
                                                              float(_t_lim))
                                              if _t_cut and not _t_full else _TB.full_budget(_t_used, float(_t_lim))),
                                n_layers=_t_lay,
                                cost_scale=_TB.SNAPPY_BAND_SCALE)   # CFDREQ-49: snappyHexMesh's bands, as measured
            if _thin is not None:
                _thin_plan = _thin
                _thin_geom, _thin_refine = _TB.snappy_regions(_thin, wall_level=smax, max_level=_HARD_MAX_LEVEL,
                                                              base_cell=base_actual,
                                                              tri_dir=ws / "constant" / "triSurface" / "refine")
                if _thin.kept:
                    max_cells = int(min(float(_t_lim), float(max_cells) + _thin.cells))
                _thin_note = _thin.note(base_cells=_t_used, limit=_t_lim)
                _thin.write(ws, engine="snappy", wall_level=smax, base_cells=int(_t_used), limit=int(_t_lim),
                            full_rule=bool(_t_full))
                # RUN-18: what this part needs, said plainly; held under it, the plan's note says what and what to type
                _thin_note = _CN.write_need(ws, base_cells=_t_used, thin=_thin, limit=_t_lim,
                                            theirs=_CN.user_count(_ask) is not None) or _thin_note
                from meshpipeline.engines import cfd_requirements as _CRb
                if (_CRb.BAND_FIT_MODE == "split" and _thin.kept and not _names and _any_layers
                        and not _CRb.band_fit_off(_ask)):
                    # CFDREQ-48 split mode: the bands become patches of their own (folded back after meshing) so
                    # their layers are sized on their own cells and the plain wall keeps its stack as planned
                    _band_split = _TB.split_wall_bands(_thin, _wall_stl, surface_name,
                                                       feature_dict=ws / "system" / "surfaceFeatureExtractDict")
                    if _band_split:
                        _names = [surface_name, *_band_split]
                        _geo_regions = " regions { " + " ".join(f"{r} {{ name {r}; }}" for r in _names) + " }"
                        _lv_of = dict.fromkeys(_names, (smin, smax))
                        _ref_regions = (" regions { " + " ".join(
                            f"{r} {{ level ({_lv_of[r][0]} {_lv_of[r][1]}); patchInfo {{ type wall; }} }}"
                            for r in _names) + " }")
                        _layers = " ".join(f"{r} {{ nSurfaceLayers {_n_for(r)}; }}" for r in _names)
            else:
                # RUN-19: no thin parts - the plan's need is its base, carried to the delivered record all the same
                _CN.write_need(ws, base_cells=_t_used, thin=None, limit=_t_lim,
                               theirs=_CN.user_count(_ask) is not None)
    if not _thin_note:
        (ws / _TB.FILE).unlink(missing_ok=True)

    # THE LAYERS COUNT TOO (final_estimate): a plan whose finished mesh, layers and all, would pass
    # the size brake's margin gets a castellation budget that leaves room for them - decided here,
    # before the mesher runs, instead of stopped by the brake after hours of it
    from meshpipeline.engines.size_brake import SIZE_BRAKE_MARGIN
    # the wall's faces as a stopped pass of this case measured them (RUN-8, size_brake.learned_face_factor) - and,
    # before any pass has, as the case will refine them (RUN-12): the area at the surface level plus the feature
    # edges' band at the feature level (engines/snappy/wall_price; priced above, _face_k, CFDREQ-51). The learned
    # count, when there is one, decides
    _cast_est = _body_cast()
    _n_lay_est = max([n_layers, *layer_counts.values()]) if _any_layers else 0
    _final = final_estimate(
        castellated=_cast_est,
        budget=max_cells, area=analysis.get("surface_area"), wall_cell=base_actual / (2 ** smax),
        n_layers=_n_lay_est, face_factor=_face_k)
    # THE BODY'S OWN MESH, PRICED BEFORE IT RUNS (rulebook 75). The wall sits at the coarsest level
    # that seals the body (`floor`, above) unless the plan asked finer: no budget makes it coarser. A
    # budget under what that mesh comes to with its layers only cut snappy's refinement short of
    # sealing it, and the size brake then threw the pass away and re-planned a smaller budget that
    # could not change the body either: the RM5 surge flap (8.1 M cells with its layers at the floor
    # against a 4 M plan) ran four passes of 20-107 minutes to the 4-hour cap and delivered nothing
    # (the CFD board's failure hunt, 21 Nov). So a body at its floor is planned at what it needs -
    # within one job's limit, else at the limit with its castellation kept whole (a sound mesh over
    # it is delivered as it is, LAD-cfd-4) - and the brake measures the run against that need.
    _size_note = ""
    _need = final_estimate(castellated=_cast_est, budget=10 ** 12, area=analysis.get("surface_area"),
                           wall_cell=base_actual / (2 ** smax), n_layers=_n_lay_est, face_factor=_face_k)
    _at_floor = smax <= floor
    # ... whatever else the notes ask: only a COUNT the user set stands against it (CFDREQ-3). Held to
    # "no requirements at all", a wall-function or y+ request (RM5's "OK" mode) turned the pricing off
    _their_count = _ask is not None and bool(_ask.user_budget())
    if _need is not None and _at_floor and _need > SIZE_BRAKE_MARGIN * max_cells and not _their_count:
        _hard = int(strategy.get("_cell_limit") or _CN.job_limit(_ask))     # RUN-18
        _was = max_cells
        max_cells = int(min(max(float(max_cells), _need), float(_hard)))
        _final = final_estimate(castellated=_cast_est, budget=max_cells, area=analysis.get("surface_area"),
                                wall_cell=base_actual / (2 ** smax), n_layers=_n_lay_est, face_factor=_face_k)
        _size_note = (f"the body meshed at the coarsest wall cells that seal it ({base_actual / 2 ** smax * 1e3:.3g} mm) "
                      f"comes to about {_need / 1e6:.3g} M cells with its layers, more than the {_was / 1e6:.3g} M "
                      f"planned: it is meshed at that"
                      + (f" (over the {_hard / 1e6:.3g} M one job builds: delivered as it is)" if _need > _hard else ""))
        logger.warning("render_snappy_case: %s", _size_note)
    cast_cells = castellation_budget(max_cells, _final, margin=SIZE_BRAKE_MARGIN)
    if _size_note and _cast_est:
        # never cut short of the body's own castellated mesh: a cut stopped short of sealing it leaves
        # the run no wall at all (RM5: 211,680 cells, no wall faces)
        cast_cells = max(cast_cells, int(min(float(_cast_est), float(max_cells))))
    # the PLAN's budget, beside the case: what the size brake measures the run against
    from meshpipeline.engines.size_brake import PLAN_CELLS_FILE
    (ws / PLAN_CELLS_FILE).parent.mkdir(parents=True, exist_ok=True)
    # the PLAN's own budget - the planner's, kept through every re-plan of the pass (the driver
    # carries it as _plan_cells): the brake measures every pass against what was asked for, never
    # against a budget a previous trip already cut
    #
    # ... PLUS WHAT THE GAP BOXES WERE PRICED AT (RUN-8). The boxes above raise snappy's own ceiling
    # to pay for 13 cells across every gap between the body's parts - cells the plan asks for on
    # purpose. Measured against the planner's budget alone, the brake read that paid-for mesh as a
    # runaway: a slotted wing (JAXA JSM narrow gap: a 2M plan raised to 6.44M for its gaps) was
    # stopped at 4.97M castellated cells, "2.5 times its budget", though it meshed production-grade
    # at 6.24M without the brake - and no re-plan could shrink it (the boxes price themselves back
    # in), so no mesh came out at all. A plan the boxes did not raise keeps exactly its old record.
    _plan_rec: dict = {"plan_cells": int(strategy.get("_plan_cells") or _planned_cells)}
    if _ask is not None and (_ask.user_budget() or getattr(_ask, "raised", False)):
        # CFDREQ-3: the budget the user's count or sizes set is the plan the brake measures against
        _plan_rec["plan_cells"] = int(_planned_cells)
    if max_cells > _planned_cells and not (_size_note and _gap is None):
        _gap_cells = int(max_cells - _planned_cells)
        _plan_rec = {"plan_cells": _plan_rec["plan_cells"] + _gap_cells,
                     "planned_cells": _plan_rec["plan_cells"], "gap_cells": _gap_cells}
    if _size_note and _need:
        # the brake measures the run against what the body at its floor needs: it stops a run that
        # runs away from its own plan, never one doing what the plan priced
        _plan_rec = {**_plan_rec, "plan_cells": max(int(_plan_rec["plan_cells"]), int(_need)),
                     "body_needs": int(_need)}
    # what the plan priced the wall's layers on, so a pass the brake stops can be read against it
    try:
        _wf = float(analysis.get("surface_area") or 0.0) / (base_actual / (2 ** smax)) ** 2
    except (TypeError, ValueError, ZeroDivisionError):
        _wf = 0.0
    if _wf > 0 and _n_lay_est > 0:
        _plan_rec = {**_plan_rec, "wall_faces_est": int(_wf), "layers_est": int(_n_lay_est),
                     **({"wall_face_factor": round(_face_k, 3)} if _face_k > 1.0 else {}),
                     **({"wall_faces_priced": int(_wf * _face_priced), "feature_length_m": round(_feat_len, 3)}
                        if _face_priced > 1.0 else {})}
    if cast_cells != max_cells and _final:
        logger.info("render_snappy_case: the finished mesh is estimated at %.3g cells with its layers, "
                    "%.1f times the %d budget - castellation budget %d", _final, _final / max_cells,
                    max_cells, cast_cells)

    _shm = (
        _HDR.format(cls="dictionary", obj="snappyHexMeshDict") + f"""
castellatedMesh true; snap true; addLayers {'true' if _any_layers else 'false'};
geometry {{ {surface_name}.stl {{ type triSurfaceMesh;{_geo_file} name {surface_name};{_geo_regions} }}{_wake_geom}{_near_geom}{_gap_geom}{_thin_geom}{_part_geom} }}
castellatedMeshControls {{ maxLocalCells {cast_cells}; maxGlobalCells {cast_cells}; minRefinementCells 10;
  maxLoadUnbalance 0.10; nCellsBetweenLevels {NCELLS_BETWEEN_LEVELS}; features ( {{ file "{feature_file}"; level {flevel}; }}{_contact_feature} );
  refinementSurfaces {{ {surface_name} {{ level ({smin} {smax});{_ref_regions} }} }} resolveFeatureAngle {ang:.0f};
  refinementRegions {{ {surface_name} {{ mode distance; levels (({b0d:.6g} {near_band_level}) ({b1d:.6g} {max(1, smin - 1)})); }}{_wake_refine}{_near_refine}{_gap_refine}{_thin_refine}{_part_refine} }}
  locationInMesh {vf(loc)}; allowFreeStandingZoneFaces true;{_outside} }}
snapControls {{ nSmoothPatch 3; tolerance 2.0; nSolveIter 50; nRelaxIter 8; nFeatureSnapIter 15;
  implicitFeatureSnap false; explicitFeatureSnap true; multiRegionFeatureSnap false; }}
addLayersControls {{ relativeSizes true; layers {{ {_layers} }}
  expansionRatio 1.2; finalLayerThickness {last_rel:g}; minThickness {_min_thick:g}; nGrow 0; featureAngle 130;
  slipFeatureAngle 30; nRelaxIter 8; nSmoothSurfaceNormals 2; nSmoothNormals 3; nSmoothThickness 10;
  maxFaceThicknessRatio 0.5; maxThicknessToMedialRatio {medial}; minMedialAxisAngle 90;
  layerTerminationAngle {LAYER_TERMINATION_ANGLE};
  nBufferCellsNoExtrude 0; nLayerIter 50; nRelaxedIter {n_relaxed}; }}
meshQualityControls {{ maxNonOrtho 65; maxBoundarySkewness 20; maxInternalSkewness 4; maxConcave 80;
  minVol {_min_vol:.3g}; minTetQuality {min_tet}; minArea -1; minTwist 0.02; minDeterminant 0.001;
  minFaceWeight 0.02; minVolRatio 0.01; minTriangleTwist -1; nSmoothScale 4; errorReduction 0.75;
  relaxed {{ maxNonOrtho {relaxed_no}; maxInternalSkewness 4;{relaxed_tet} }} }}
mergeTolerance 1e-6; debug 0;
""")
    if _ask is not None:
        from meshpipeline.engines import cfd_requirements as CR
        # THE RESOLVED WALL'S STACK ROUND A BODY TOO (CFDREQ-9's bridge, rulebook 75): a y+ 1 first layer
        # far thinner than the wall cells gets the layers that carry it out to them, as the internal case
        # always did. Without it the plan's 5 layers of 0.034 mm under ~5 mm wall cells made a 0.25 mm
        # stack whose last layer was 1/70 of the cell it met; snappyHexMesh threw the layers away on most
        # of the wall (the CFD board: 13 resolved bodies with layers on 0-44% of the wall, y+ <= 1 on
        # 0-9%; ahmed_variant_007 13%, a wind-tunnel juncture model 0%)
        _body_cell = base_actual / (2 ** smax)
        # CFDREQ-33 amended (rulebook 113): the stack in metres first; written on each face's own cells only on the
        # attempt after that one's layer-stack refusal (gate_facts.relative_stack_next)
        from meshpipeline.engines.gate_facts import relative_stack_next
        _shm = CR.snappy_dict(_ask, _shm, wall_cell_m=_body_cell, relative_ok=True,  # CFDREQ-33
                              relative_now=relative_stack_next(ws),
                              bridge=_layer_bridge_room(ws / "constant" / "triSurface" / f"{surface_name}.stl",
                                                        _body_cell, max_cells,
                                                        narrowest_gap_m=(_gap.record().get("narrowest_m")
                                                                         if _gap is not None and _gap.spots
                                                                         else None)),
                              band=True)
        if _band_split:
            # CFDREQ-48 split mode: each band patch gets a stack in metres sized on its own cells
            _shm = CR.fit_band_patches(
                _ask, _shm, wall_cell_m=_body_cell,
                band_cells={n: _body_cell / 2.0 ** int(n.rsplit(_TB.BAND_SPLIT_PREFIX, 1)[1]) for n in _band_split},
                wall_area_m2=float(analysis.get("surface_area") or 0.0), band_areas=_band_split)
        elif _thin_plan is not None and _thin_plan.kept:
            # CFDREQ-48: the layers fit the thin bands' cells - a first layer the band cells cannot hold, on a real
            # share of the wall, makes the stack relative to the plain wall cell from this attempt on
            _shm = CR.fit_stack_to_bands(
                _ask, _shm, wall_cell_m=_body_cell,
                bands=[(_body_cell / 2.0 ** r.bump, r.area_m2) for r in _thin_plan.kept],
                wall_area_m2=float(analysis.get("surface_area") or 0.0))
        if _lh_split is not None:
            # CFDREQ-64: each picked region's count as decided, after snappy_dict rewrote the wall's (a y+ stack); an
            # ask with no number takes the wall's count as it now is; "only" leaves the rest bare
            _lh_counts = _LH.resolve_defaults(_ask, _lh_split, {r: layer_counts.get(r, n_layers) for r in _names}, _shm)
            _shm = _LH.snappy_counts(_shm, {r: c for r, c in _lh_counts.items()
                                            if r in _lh_split.source or c == 0})
            _LH.told(_ask, _lh_split, {r: int(_LH.layers_of(_shm, r) or 0) for r in _names}, ws)
        _band = (getattr(_ask, "fallback", None) or {}).get("band")
        if _band and _band.get("cells"):
            # CFDREQ-23: the laminar wall's near-wall band is cells the plan asks for on purpose - the brake
            # measures the run against the plan with them
            _plan_rec = {**_plan_rec, "plan_cells": int(_plan_rec["plan_cells"]) + int(_band["cells"]),
                         "laminar_band_cells": int(_band["cells"])}
        _ask.write(ws)
    # written once the requirements have priced their own cells (CFDREQ-23's band) into it
    (ws / PLAN_CELLS_FILE).write_text(json.dumps(_plan_rec))
    (ws / "system" / "snappyHexMeshDict").write_text(_shm)
    # SYNTHETIC CLASS REGIONS ARE A MESHING DEVICE, NOT A DELIVERABLE. The layer policy splits
    # a monolithic wall into <wall>_thin / <wall>_razor so each class can carry its own layer
    # count, and snappyHexMesh makes every region its own PATCH. The user declared exactly one
    # wall, and the patch contract refuses extras - five corpus rotors were rejected at
    # patch_contract with a perfectly good mesh whose boundary read body / body_thin / body_razor.
    # So the split lives only as long as the layers need it: after snappyHexMesh, createPatch
    # folds the class patches back into the declared wall, and the mesh that reaches the
    # manifest carries the boundary the user signed. Real CAD-named solids are never merged -
    # they are the user's own patches.
    # Only the layer policy's OWN split is folded back: a user who declared walls "car" and
    # "car_thin" on a multi-part surface meant two patches, and merging them would drop one.
    _synthetic = ([r for r in _names if r in (f"{surface_name}_thin", f"{surface_name}_razor",
                                              f"{surface_name}_repair")]
                  if class_regions else []) + [r for r in _names if r in _band_split]   # CFDREQ-48 split mode
    _cp = ws / "system" / "createPatchDict"
    if _lh_split is not None:
        # CFDREQ-64: the picked regions folded back into the wall they were cut from (a class region's: the declared
        # wall), with the layer policy's own class regions
        _folds: dict[str, list[str]] = {surface_name: [surface_name, *_synthetic]} if _synthetic else {}
        for _t, _ps in _LH.fold_patches(
                _lh_split, lambda r: surface_name if (r == surface_name or r in _synthetic) else r).items():
            _have = _folds.setdefault(_t, [])
            _have += [q for q in _ps if q not in _have]
        _folds = {t: [q for q in ps if q in _names] for t, ps in _folds.items()}
        _LH.write_create_patch(ws, {t: ps for t, ps in _folds.items() if ps},
                               _HDR.format(cls="dictionary", obj="createPatchDict"))
        _synthetic = [*_synthetic, *_lh_split.picked]
    elif _synthetic:
        _cp.write_text(
            _HDR.format(cls="dictionary", obj="createPatchDict")
            + "pointSync false;\n"
            + f"patches ( {{ name {surface_name}; patchInfo {{ type wall; }} constructFrom patches; "
            + f"patches ({surface_name} {' '.join(_synthetic)}); }} );\n")
    elif _cp.exists():
        _cp.unlink()                      # a re-plan without a split leaves no stale merge behind
    out = {"divisions": div, "surface_level": [smin, smax], "feature_level": flevel,
           "location_in_mesh": [round(x, 4) for x in loc], "max_cells": max_cells,
           "n_layers": n_layers, "domain_min": [round(x, 3) for x in domain_min],
           "domain_max": [round(x, 3) for x in domain_max]}
    if cast_cells != max_cells:
        # recorded only when the layers changed the castellation budget: a plan within its budget
        # keeps exactly the summary it always had
        out["estimated_final_cells"] = int(_final) if _final else None
        out["castellation_budget"] = cast_cells
    if layer_counts:
        out["layer_counts"] = dict(layer_counts)
    if _ask is not None:
        out["requirements_lines"] = _ask.lines()
    if _synthetic:
        out["merged_regions"] = list(_synthetic)
    if ground:
        _floor_rec: dict = {"patch": ground,
                            "floor_z": round(float(domain_min[VERTICAL_AXIS]), 6)}
        _fax, _fside = int(ground_floor[0]), ground_floor[1]
        out["ground_floor"] = {"axis": _fax, "side": _fside,
                               "at": round(float((domain_min if _fside == "min" else domain_max)[_fax]), 6)}
        if contact is not None:
            _floor_rec.update({"contact": contact.kind,
                               "penetration_m": round(float(contact.penetration_m), 6),
                               "contact_angle_deg": float(contact.contact_angle_deg)})
        if _contact_feature:
            _floor_rec["contact_line_level"] = clevel
        out["ground"] = _floor_rec
    if _pts:
        out["sealed_points"] = [[round(float(v), 6) for v in p] for p in _pts]
    # the honest record of the wake this pass authored, beside the case (finalize puts it in the
    # manifest); a pass without one leaves no stale record behind
    _wr = ws / WAKE_FACT
    if _wake is not None:
        _wrec = _wake.record()
        if _near is not None:
            _wrec["near_body"] = _near.record()
        out["wake"] = _wrec
        out["wake_note"] = _wake.summary()
        _wr.write_text(json.dumps(out["wake"]))
    elif _wr.exists():
        _wr.unlink()
    if _gap is not None and _gap.spots:
        out["gap_plan"] = _gap.record()
        out["gap_note"] = _gap.words(base_actual / (2 ** smax), auto=True)
        _gap.write(ws)
    if _size_note:
        out["size_note"] = _size_note[0].upper() + _size_note[1:]
    if _thin_note:
        out["thin_note"] = _thin_note
    if _part_lv["regions"] or _part_lv["refine"] or _part_lv["words"]:
        # PLAN-cfd-4: the parts the notes sized, and how (the driver says it and records it)
        out["part_levels"] = {"regions": {k: list(v) for k, v in _part_lv["regions"].items()},
                              "refine": dict(_part_lv["refine"]), "words": list(_part_lv["words"])}
    return out


#: The searchable boxes round the gaps between a body's parts (render_snappy_case).
_GAP_BOX = "gapZone"


def _plan_body_gaps(field, *, wall_cell: float, budget: int, base_cells: float | None,
                    n_layers: int = 0, wall_area: float | None = None, limit: int | None = None):
    """(gap plan, the cell ceiling to mesh with) for the gaps between an external body's parts
    (engines/gap_sizing.plan_gaps on the body gap field): the boxes put 13 across every gap the
    wall cell leaves short, the ceiling rises to what they cost within the compute limit (`limit`:
    the user's own count when they set one, CFDREQ-3; else RUN-18's size built without asking),
    and over it the gaps get as many as the limit holds. The wall layers snappy adds after
    refinement are priced too - `n_layers` per wall face on the body's `wall_area`, and on each
    gap's finer wall - so the ceiling leaves room for them under the limit, as the internal plan
    does. (None, budget) when the plan cannot be made."""
    import numpy as np

    from meshpipeline.engines import gap_sizing as GS
    from meshpipeline.engines.cell_need import job_limit as _job_limit
    from meshpipeline.engines.passage import narrow_passage_regions
    try:
        pts, half, areas = field
        layers = max(0, int(n_layers))
        a = np.asarray(areas, dtype=float) if areas is not None else None
        try:
            wall = float(wall_area) if wall_area is not None else 0.0
        except (TypeError, ValueError):
            wall = 0.0
        after = (layers * wall / wall_cell ** 2
                 if layers and wall > 0.0 and wall_cell > 0.0 else 0.0)

        def at(t: float) -> list:
            boxes = list(narrow_passage_regions(pts, half, cell_m=wall_cell, areas=areas,
                                                target=t, detect=GS.GAP_CELLS_ACROSS,
                                                budget_cells=None) or [])
            if layers and a is not None:
                for b in boxes:
                    ids = b.get("point_ids")
                    if ids is not None and len(ids):
                        c = float(wall_cell) / (2 ** int(b.get("level_bump", 1)))
                        b["layer_cells"] = (layers * float(a[ids].sum())
                                            * (1.0 / c ** 2 - 1.0 / wall_cell ** 2))
            return boxes
        plan = GS.plan_gaps(at, cell_m=wall_cell, budget=int(budget),
                            limit=int(limit or _job_limit()), base_cells=base_cells,
                            accept_fewer=True, whole_box=True, base_after=after)
    except Exception:  # noqa: BLE001 - a plan we cannot make leaves the case as planned
        logger.warning("render_snappy_case: the body-gap plan failed - meshing as planned",
                       exc_info=True)
        return None, int(budget)
    return plan, max(int(budget), int(plan.budget) if plan.regions else int(budget))


def configure_mesh(workspace, *, geometry_file: str, strategy: dict, wall_patch: str,
                   contract_patches: list, args: dict, cell_budget: int,
                   surface=None) -> dict:
    from meshpipeline.cad.analysis import analyze_surface, recommend_refinement
    from meshpipeline.cad.prepared_surface import require_metre_surface
    from meshpipeline.engines.declared_boundary import body_walls, farfield_name
    measured = require_metre_surface(surface, workspace, geometry_file)
    analysis = analyze_surface(measured)
    rec = recommend_refinement(analysis, max_cells=int(strategy.get("max_cells", 8_000_000)))
    # a declared ground plane is the box's floor, laid by the domain whichever path authors it -
    # and where it sits is the body's contact's call, the same on both paths
    ground = ground_patch_name(contract_patches)
    contact = measure_contact(read_stl_triangles(Path(measured.path))) if ground else None
    # the far field and the body walls under the names the user approved - never the model's args
    farfield = farfield_name(contract_patches)
    if args.get("domain_min") and args.get("domain_max"):
        dmin, dmax = list(args["domain_min"]), list(args["domain_max"])
        if ground:
            _lay_floor(dmin, analysis["bbox_min"], contact)
    else:
        dmin, dmax = domain_from_strategy(analysis, strategy, ground=bool(ground),
                                          contact=contact)
    prep = prepare_surface(
        workspace, geometry_file=geometry_file, domain_min=dmin, domain_max=dmax,
        wall_patch=wall_patch, farfield_patch=farfield,
        feature_angle=float(args.get("feature_angle", 150)),
        body_walls=body_walls(contract_patches) or None)
    summary = render_snappy_case(
        workspace, surface_name=prep["surface_name"], feature_file=prep["feature_file"],
        analysis=analysis, recommendation=rec, domain_min=dmin, domain_max=dmax,
        strategy=strategy, dimensionality=args.get("dimensionality", "3D"), ground=ground,
        surface_regions=prep.get("surface_regions") or None, farfield=farfield,
        class_regions=False,
        # no flow axis reaches this tool: the wake goes where the box has the most room behind
        # the body, which is downstream by every margin this function sizes
        wake=WakeRequest(knobs=strategy.get("wake"),
                         ruler_m=strategy.get("reference_length_m")),
        contact=contact)
    return {"success": True, "wrote": ["system/blockMeshDict", "system/snappyHexMeshDict"],
            **summary,
            "next": "Dicts written (valid + clamped to the budget). Call run_mesh NOW to build "
                    "the mesh. Reconfigure ONLY in response to a concrete run_mesh failure."}


# #
# INTERNAL-FLOW surface prep + renderer  (inverted topology: mesh the CAVITY)
# #
def prepare_surface_internal(workspace, *, surfaces_src: dict, feature_angle: float = 30.0,
                             bashrc: str = _DEFAULT_BASHRC) -> dict:
    ws = Path(workspace)
    tri = ws / "constant" / "triSurface"
    tri.mkdir(parents=True, exist_ok=True)
    names, feats, body = {}, {}, ""
    for patch, src in surfaces_src.items():
        paths = list(src) if isinstance(src, (list, tuple)) else [src]
        tris = []
        for one in paths:
            tris.extend(drop_degenerate(read_stl_triangles(Path(one))))
        if not tris:
            raise ValueError(f"internal surface '{patch}' tessellated to zero triangles")
        name = re.sub(r"[^A-Za-z0-9_]", "_", patch) or patch
        with (tri / f"{name}.stl").open("w") as fh:
            _write_solid(fh, name, tris)
        names[patch] = name
        feats[patch] = f"{name}.eMesh"
        body += (f'{name}.stl {{ extractionMethod extractFromSurface; '
                 f'extractFromSurfaceCoeffs {{ includedAngle {feature_angle:g}; }} '
                 f'writeObj yes; }}\n')
    _write_case_skeleton(ws)
    (ws / "system" / "surfaceFeatureExtractDict").write_text(
        _HDR.format(cls="dictionary", obj="surfaceFeatureExtractDict") + body)
    return {"names": names, "features": feats}


# #
# THE NEAR-WALL BAND of an internal case: every cell within its depth of the wall is refined one
# level past the wall's surface level, so the wall's own cells are HALF the planned wall cell.
# #

#: The band's depth by default: eight wall cells, or 2% of the part's longest side if deeper.
NEAR_BAND_WALL_CELLS = 8.0
NEAR_BAND_EXTENT_FRACTION = 0.02
#: The share of the run's cell budget the band may spend. The narrow-passage and thin-feature
#: boxes are each held to half the budget too (drivers.py); what the band costs is estimated by
#: near_band_cost, and a band over its share is made shallower - or dropped - before the mesher
#: runs, not cut off by maxGlobalCells part way through a refinement level.
NEAR_BAND_BUDGET_SHARE = 0.5


def default_near_band_depth(wall_cell: float, bbox_min, bbox_max) -> float:
    """The band depth render_internal_case uses when no other is given (metres)."""
    maxext = max(float(bbox_max[i]) - float(bbox_min[i]) for i in range(3))
    return max(NEAR_BAND_WALL_CELLS * float(wall_cell), NEAR_BAND_EXTENT_FRACTION * maxext)


def near_band_cost(depth: float, *, wall_cell: float, areas, radius, n_layers: int) -> float:
    """Cells a near-wall band `depth` deep adds over a mesh without one.

    - The fluid within `depth` of the wall is cut into cells half the wall cell, eight for one:
      seven more per wall cell of volume. Per point of the wall (its area `areas`, the local
      passage half-width `radius`) that volume is a tube's: area x min(depth, r) x
      (1 - min(depth, r) / 2r), which is the whole passage, area x r / 2, once the band is as
      deep as the passage is wide.
    - The wall's own faces become a quarter the size, so every prism layer on them costs four
      faces' worth of cells for one: 3 x n_layers more per wall face. Any band at all costs this.
    """
    import numpy as np
    a = np.asarray(areas, dtype=float)
    r = np.maximum(np.asarray(radius, dtype=float), 1e-12)
    h = float(wall_cell)
    if depth <= 0.0 or h <= 0.0 or not len(a):
        return 0.0
    d = np.minimum(float(depth), r)
    volume = float((a * d * (1.0 - d / (2.0 * r))).sum())
    return 7.0 * volume / h ** 3 + 3.0 * max(0, int(n_layers)) * float(a.sum()) / h ** 2


def plan_near_band(*, wall_cell: float, default_depth: float, budget_cells: float, areas, radius,
                   n_layers: int, hard_cells: float | None = None,
                   share: float = NEAR_BAND_BUDGET_SHARE) -> tuple[float, str]:
    """(depth, note): the near-wall band an internal case can afford.

    THE BAND IS A BAND, NOT A FILL. Eight wall cells (or 2% of the part) deep, one level past the
    wall: in a round pipe sized at 24 cells across its bore that is the outer two thirds of the
    radius. In a passage no wider than the band - an annulus, a slot, a long thin branch - it is
    the WHOLE passage, eight cells for every one planned: annular_001's 13.2 mm gap, 820 mm long,
    came to ~30 M cells, and the 5 prism layers on its quartered wall faces to ~12 M more, against
    a 2 M budget. So the band's cost (near_band_cost) is held to `share` of the budget:
    - within it, the band is the default, as before;
    - over it, the band is made shallower, to the depth that fits - but never under one wall
      cell: the wall's own cells, which decide its cells across, are the band's at any depth;
    - and when even that one wall cell of band would cost more than `share` of the HARD limit
      (`hard_cells`) - the layers on the finer wall faces alone can be - there is no band, and the
      wall is meshed at its planned cell. Every passage still gets its cells across from the
      wall cell, and a passage too narrow for it is refined locally (drivers._narrow_passage_boxes).
    """
    h = float(wall_cell)
    allowance = float(share) * float(budget_cells)
    hard = float(share) * float(hard_cells) if hard_cells else allowance
    if h <= 0.0 or default_depth <= 0.0:
        return 0.0, ""

    def cost(d: float) -> float:
        return near_band_cost(d, wall_cell=h, areas=areas, radius=radius, n_layers=n_layers)

    full = cost(default_depth)
    if full <= allowance:
        return float(default_depth), ""
    one = cost(min(h, float(default_depth)))
    if one > max(hard, allowance):
        return 0.0, (f"no near-wall band: one wall cell of it would cost about {one / 1e6:.2g} M "
                     f"cells, over the {max(hard, allowance) / 1e6:.2g} M it may spend")
    if h >= default_depth:
        return float(default_depth), ""
    if one > allowance:
        return h, (f"near-wall band held to one wall cell ({h * 1000:.3g} mm, from "
                   f"{default_depth * 1000:.3g} mm): the full band would cost about "
                   f"{full / 1e6:.2g} M cells, over the {allowance / 1e6:.2g} M it may spend")
    lo, hi = h, float(default_depth)
    for _ in range(40):
        mid = 0.5 * (lo + hi)
        if cost(mid) <= allowance:
            lo = mid
        else:
            hi = mid
    return lo, (f"near-wall band held to {lo * 1000:.3g} mm deep (from {default_depth * 1000:.3g} "
                f"mm): the full band would cost about {full / 1e6:.2g} M cells, over the "
                f"{allowance / 1e6:.2g} M it may spend")


#: Minimum castellation cells across a port opening (PLAN-cfd-2, engines/resolution_policy).
#: Below ~4 the octree can seal the opening entirely (the corpus's biggest failure cluster - 21
#: episodes died at the manifest gate with a zero-face port); 6 left margin for snapping to eat
#: one each side, and still lost vessel outlets of 4 of a branching model's 9 (census bucket 1b,
#: 2026-10-23). 8 carries a velocity profile through the opening.
from meshpipeline.engines.resolution_policy import PORT_CELLS_ACROSS as PORT_MIN_CELLS_ACROSS  # noqa: E402


def _port_levels(*, base_cell: float, default_level: int, smin: int,
                 port_sizes: dict[str, float] | None,
                 sealed_before: frozenset[str] | set[str] = frozenset(),
                 hard_max: int = 10) -> dict[str, int]:
    """Per-port refinement levels sized from EACH port's own opening diameter.

    The base cell is sized from the inlet bore, so a part whose other ports are much
    smaller gets port cells bigger than those openings - castellation then seals them.
    Each port's level is raised until its local cell (base_cell / 2^level) puts at least
    PORT_MIN_CELLS_ACROSS cells across ITS diameter. A port that still sealed on the
    previous attempt in this workspace gets one level more. Clamped to smin+4 so a
    pinhole cannot detonate the cell budget - the clamp is logged as unmet need.
    """
    ceiling = min(hard_max, smin + 4)
    out: dict[str, int] = {}
    for key, dia in (port_sizes or {}).items():
        lvl = default_level
        if dia and dia > 0:
            needed = math.ceil(math.log2(max(base_cell * PORT_MIN_CELLS_ACROSS / dia, 1.0)))
            lvl = max(default_level, needed)
        if key in sealed_before:
            lvl += 1
        clamped = max(1, min(ceiling, lvl))
        if clamped < lvl:
            logger.warning("_port_levels: port '%s' (Ø%.2g m) needs level %d but is clamped "
                           "to %d - the opening may still be under-resolved", key, dia, lvl, clamped)
        out[key] = clamped
    return out


# the seed is placed off the background grid by the rule both snappy engines share
_off_grid = off_grid_point


#: CFDREQ-9: the share of the pass's cell budget a bridged layer stack may add on top of the plan's own layers
LAYER_BRIDGE_ROOM = 0.5


def _wetted_area(tri, cap_stls) -> float | None:
    """CFDREQ-9: the area of the staged wall the FLUID touches (m2). A hollow part is staged for a carve: its whole
    metal skin - bore, outer skin, end rings, flanges - is 'wall', and snappyHexMesh puts faces on the bore alone.
    engines/passage.cavity_skin (the test cfMesh's bore staging already uses) keeps the pieces with the cavity on one
    side. None when no piece is kept (a fluid domain's wall is the fluid's own boundary: all of it is wetted) or the
    test cannot run."""
    try:
        import numpy as np
        import pyvista as pv

        from meshpipeline.engines.passage import _triangles, cavity_skin
        caps = [pv.read(str(p)) for p in cap_stls if Path(p).exists()]
        if not caps:
            return None
        pts = tri.reshape(-1, 3)
        raw = np.arange(len(pts), dtype=np.int64).reshape(-1, 3)
        p, f = _triangles(pv.PolyData(pts, np.hstack([np.full((len(raw), 1), 3, dtype=np.int64), raw]).ravel()))
        kp, kf = cavity_skin(p, f, caps)
        if kf is f or len(kf) == 0 or len(kf) >= len(f):
            return None
        t = np.asarray(kp, dtype=float)[np.asarray(kf, dtype=np.int64)]
        return 0.5 * float(np.linalg.norm(np.cross(t[:, 1] - t[:, 0], t[:, 2] - t[:, 0]), axis=1).sum())
    except Exception:  # noqa: BLE001 - the whole wall's area stands: fewer layers, never more
        logger.warning("render_internal_case: the wetted wall was not read - its whole area is used", exc_info=True)
        return None


class _LayerBridge(Mapping):
    """CFDREQ-9's {"faces", "room"}, the faces read only when a bridge is asked for (the wetted test casts rays)."""

    def __init__(self, area_of, layer_cell: float, room: float, stack_cap: float | None = None):
        self._area_of, self._cell, self._room, self._faces = area_of, float(layer_cell), float(room), None
        self._cap = stack_cap

    def __getitem__(self, key):
        if key == "room":
            return self._room
        if key == "stack_cap":
            return self._cap
        if key == "faces":
            if self._faces is None:
                self._faces = self._area_of() / (self._cell * self._cell)
            return self._faces
        raise KeyError(key)

    def __iter__(self):
        return iter(("faces", "room", "stack_cap"))

    def __len__(self) -> int:
        return 3


def _narrowest_planned_gap(ws: Path) -> float | None:
    """The narrowest gap the case's gap plan found (engines/gap_sizing's record beside the case), or None."""
    from meshpipeline.engines.gap_sizing import read_record
    rec = read_record(ws) or {}
    v = rec.get("narrowest_m")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def stack_cap(layer_cell: float, narrowest_gap_m: float | None) -> float:
    """CFDREQ-9, THE STACK'S CEILING (rulebook 75): a resolved wall's stack no thicker than the cells it grows into,
    nor than STACK_GAP_SHARE of the narrowest gap the plan found - past either, snappyHexMesh cuts the stack where the
    surface curves or the gap is narrow and thickens the first layer to keep what is left."""
    from meshpipeline.engines.cfd_requirements import STACK_GAP_SHARE
    cap = float(layer_cell)
    if narrowest_gap_m and narrowest_gap_m > 0:
        cap = min(cap, STACK_GAP_SHARE * float(narrowest_gap_m))
    return cap


def _layer_bridge_room(wall_stl: Path, layer_cell: float, max_cells: int,
                       cap_stls: list[Path] | None = None, narrowest_gap_m: float | None = None) -> Mapping | None:
    """CFDREQ-9: what a first layer far thinner than the wall cells may spend on more layers - the WETTED wall's
    faces at `layer_cell` (its area over the cell's: the outer skin of a hollow part gets no cell, s_duct_004's whole
    skin read 2.5 times the 101,205 faces snappy made and held a y+ 1 ask at 15 layers) and half the pass's budget as
    room. None (the plan's count kept) when the wall cannot be read."""
    try:
        import numpy as np
        tri = np.asarray(read_stl_triangles(wall_stl), dtype=float)
        if tri.ndim != 3 or len(tri) == 0 or layer_cell <= 0:
            return None
        whole = 0.5 * float(np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1).sum())

        def area() -> float:
            wet = _wetted_area(tri, cap_stls or [])
            return min(whole, wet) if wet else whole
        return _LayerBridge(area, layer_cell, LAYER_BRIDGE_ROOM * float(max_cells),
                            stack_cap(layer_cell, narrowest_gap_m))
    except Exception:  # noqa: BLE001 - no bridge is the plan's own layer count, never a lost pass
        logger.warning("render_internal_case: the wall's area was not read - the plan's layer count stands",
                       exc_info=True)
        return None


def render_internal_case(workspace, *, names: dict, features: dict, interior_point,
                         bbox_min, bbox_max, base_cell: float, surface_level: int,
                         feature_level: int, n_layers: int, last_layer_rel: float = 0.3,
                         max_cells: int = 8_000_000, quality: str = "balanced",
                         wall_key: str = "wall", port_sizes: dict[str, float] | None = None,
                         sealed_before: frozenset[str] | set[str] = frozenset(),
                         thin_regions: list | None = None,
                         near_band_depth: float | None = None,
                         distance_regions: list | None = None,
                         requirements=None) -> dict:
    ws = Path(workspace)
    _ask = requirements          # CFDREQ-1..7 (engines/cfd_requirements.Ask); None: the case it always wrote
    ext = [float(bbox_max[i] - bbox_min[i]) for i in range(3)]
    maxext = max(ext)
    pad = max(2.0 * base_cell, 0.03 * maxext)
    dmin = [bbox_min[i] - pad for i in range(3)]
    dmax = [bbox_max[i] + pad for i in range(3)]
    dext = [dmax[i] - dmin[i] for i in range(3)]

    # CUBIC background cells, at most 120 a side (background_grid): a pipe ten bores long used to
    # be clamped on its axis alone - cells twice as long as they were wide, all the way down to
    # the wall. Domain-decoupled resolution: every doubling the clamp takes is one level the wall
    # gets back, so the ABSOLUTE wall cell size is held (same rationale as render_snappy_case).
    div, deficit = background_grid(dext, base_cell, budget=120 ** 3, max_div=120, min_div=8)
    base_actual = max(dext[i] / max(div[i], 1) for i in range(3))
    # THE OTHER DIRECTION, which was missing and detonated the internal cluster: when the
    # min-8 division clamp makes the background FINER than base_cell (a high planner
    # surface_level inflates base_cell = wall_cell * 2^level far past the domain), keeping
    # the planned level over-refines every band by the same factor. The autopsied
    # mini_housing ended with EVERY cell at level 8: the whole budget burned before the
    # fluid volume was covered, and the ports farthest from the seed simply never got
    # cells - the true mechanism behind the zero-face-port cluster. Rounding to nearest
    # holds the ABSOLUTE wall cell closest to the planner's intent.
    surplus = max(0, int(round(math.log2(max(max(base_cell, 1e-30) / max(base_actual, 1e-30),
                                             1.0)))))
    _HARD_MAX_LEVEL = 10

    smin = smax = max(1, min(_HARD_MAX_LEVEL, int(surface_level) + deficit - surplus))
    flevel = min(_HARD_MAX_LEVEL, max(smax, int(feature_level) + deficit - surplus))
    port_level = max(1, smin - 1)                 # ports resolved, one below the wall
    # ... except where a port's OWN opening is too small for that: each port's level is
    # sized from its own diameter so castellation cannot seal it. Sized against the
    # background cell the mesher will ACTUALLY use, not the pre-clamp intent.
    port_lvls = _port_levels(base_cell=base_actual, default_level=port_level, smin=smin,
                             port_sizes=port_sizes, sealed_before=sealed_before,
                             hard_max=_HARD_MAX_LEVEL)
    if _ask is not None:
        from meshpipeline.engines import cfd_requirements as CR
        port_lvls = CR.snappy_port_levels(_ask, port_lvls, names, wall_key, base_m=base_actual,
                                          hard_max=_HARD_MAX_LEVEL, roles=CR.port_roles(ws))
    # The near-wall band exists to give the wall a few FINE cells of depth. Scaling it by
    # base_cell made it 3 base cells deep - with an inflated base_cell that was most of
    # the domain at max level (the same detonation). Scale by the actual WALL cell.
    wall_cell_actual = base_actual / (2 ** smin)
    # ... unless the caller sized it for the passage and the budget (plan_near_band): a band
    # deeper than the passage is wide fills it, and 0 means no band at all - the wall at its level
    near_dist = (default_near_band_depth(wall_cell_actual, bbox_min, bbox_max)
                 if near_band_depth is None else max(0.0, float(near_band_depth)))
    near_level = min(_HARD_MAX_LEVEL, smax + 1) if near_dist > 0.0 else smax
    near_region = (f"{names[wall_key]} {{ mode distance; levels (({near_dist:.6g} {near_level})); }} "
                   if near_dist > 0.0 else "")
    max_cells = int(max_cells)
    n_layers = max(0, int(n_layers))
    last_rel = float(last_layer_rel)
    if deficit or surplus:
        logger.info("render_internal_case: clamp correction deficit=%d surplus=%d "
                    "(base_cell=%.4g base_actual=%.4g) → surf=%d feat=%d wall_cell=%.4g",
                    deficit, surplus, base_cell, base_actual, smax, flevel, wall_cell_actual)

    def vf(p) -> str:
        return f"({p[0]:.6g} {p[1]:.6g} {p[2]:.6g})"

    V = [(dmin[0], dmin[1], dmin[2]), (dmax[0], dmin[1], dmin[2]),
         (dmax[0], dmax[1], dmin[2]), (dmin[0], dmax[1], dmin[2]),
         (dmin[0], dmin[1], dmax[2]), (dmax[0], dmin[1], dmax[2]),
         (dmax[0], dmax[1], dmax[2]), (dmin[0], dmax[1], dmax[2])]
    (ws / "system" / "blockMeshDict").write_text(
        _HDR.format(cls="dictionary", obj="blockMeshDict")
        + "scale 1; vertices (" + "".join(vf(p) for p in V)
        + f");\nblocks (hex (0 1 2 3 4 5 6 7) ({div[0]} {div[1]} {div[2]}) simpleGrading (1 1 1)); edges ();\n"
        "boundary (outer { type patch; faces "
        "((0 3 2 1)(4 5 6 7)(0 1 5 4)(2 3 7 6)(1 2 6 5)(0 4 7 3)); });\nmergePatchPairs ();\n")

    # THE SEED OFF THE GRID. A part symmetric about a plane has its seed on that plane, and the
    # background box, built round the part, is symmetric about it too: the plane is a cell face
    # whenever the cell count across it is even, and a face of every refined cell whenever it
    # is odd. snappyHexMesh cannot then say which cell holds locationInMesh ("is not inside the
    # mesh or on a face or edge") and stops before it carves - every attempt on the centred
    # tee_wye_018_fluid did, and the untouched background box read back as an exterior leak.
    # The point the mesher gets is the centre of the finest cell (_HARD_MAX_LEVEL) holding the
    # seed, on the box as written: strictly inside one cell at every level, and never more
    # than half a finest cell from the seed.
    location = _off_grid(interior_point, [float(f"{v:.6g}") for v in dmin],
                         [float(f"{v:.6g}") for v in dmax], div, _HARD_MAX_LEVEL)

    # THE SEED BUBBLE. locationInMesh decides which region survives; interior cells far
    # from any surface stay at the BACKGROUND size, and a background cell containing the
    # seed can physically straddle a nearby port disc or wall (the autopsied leak: seed
    # 15 mm from an outlet disc, interior cells ~170 mm - the kept region flooded out
    # around the disc, the `outer` box patch survived into the final mesh, and every
    # submerged port ended with zero faces). A small refinement sphere around the seed
    # guarantees its cell is wall-cell-sized and unambiguously inside.
    seed_r = 16.0 * wall_cell_actual
    geom = ("".join(f"{names[p]}.stl {{ type triSurfaceMesh; name {names[p]}; }} "
                    for p in names)
            + f"seedZone {{ type searchableSphere; centre ({' '.join(f'{v:.6g}' for v in interior_point)}); "
              f"radius {seed_r:.6g}; }} ")
    # THIN FEATURES. A plate thinner than the wall cell is never captured by castellation
    # (the orifice class: a 3 mm disc inside a 106 mm pipe). Refining globally to reach it
    # would detonate the budget, so each MEASURED thin region gets its own box, refined
    # locally to put cells across the plate.
    _thin = list(thin_regions or [])
    thin_refine = ""
    for _i, _tr in enumerate(_thin):
        _lvl = min(_HARD_MAX_LEVEL, smin + int(_tr.get("level_bump", 1)))
        _lo, _hi = _tr["min"], _tr["max"]
        geom += (f"thinZone{_i} {{ type searchableBox; "
                 f"min ({_lo[0]:.6g} {_lo[1]:.6g} {_lo[2]:.6g}); "
                 f"max ({_hi[0]:.6g} {_hi[1]:.6g} {_hi[2]:.6g}); }} ")
        thin_refine += f"thinZone{_i} {{ mode inside; levels ((1e15 {_lvl})); }} "
    # NARROW SPOTS BY DISTANCE (engines/gap_sizing): each level's narrow wall, as its own
    # refinement surface, refines the cells within a passage width of it - the passage, on both
    # sides of the wall, not a box round it. Never a refinementSurface, so never a patch.
    _dist = list(distance_regions or [])
    for _dr in _dist:
        _lvl = min(_HARD_MAX_LEVEL, smin + int(_dr.get("level_bump", 1)))
        geom += (f"{_dr['name']} {{ type triSurfaceMesh; file \"{_dr['file']}\"; "
                 f"name {_dr['name']}; }} ")
        thin_refine += (f"{_dr['name']} {{ mode distance; "
                        f"levels (({float(_dr['distance_m']):.6g} {_lvl})); }} ")
    # CFDREQ-34: a size typed with faces picked on the model - each picked place's own surface (picked_<n>.stl)
    # refines the cells within a few of its cells; a distance refinement, so never a patch and the wall's layers stay
    _picked: list[dict] = []
    _layer_bridge = None
    if _ask is not None:
        from meshpipeline.engines import cfd_requirements as _CRp
        # CFDREQ-9 / CFDREQ-36: the layer bridge snappy_dict sizes the y+ stack with below, read once - the picked
        # face is priced with the stack the dict will write (the elbow: 16 layers, not the plan's 3)
        _layer_bridge = _layer_bridge_room(ws / "constant" / "triSurface" / f"{names[wall_key]}.stl",
                                           base_actual / (2 ** near_level), max_cells,
                                           [ws / "constant" / "triSurface" / f"{n}.stl"
                                            for k, n in names.items() if k != wall_key],
                                           narrowest_gap_m=_narrowest_planned_gap(ws))
        _stack = _CRp.snappy_layers_written(_ask, n_layers, wall_cell_m=base_actual / (2 ** near_level),
                                            bridge=_layer_bridge, last_rel=last_rel)
        # the wall's own cell is the near band's (CFDREQ-36 prices the picked face against the wall as built)
        _picked = _CRp.snappy_picked(_ask, ws, base_m=base_actual, wall_level=int(max(smax, near_level)),
                                     hard_max=_HARD_MAX_LEVEL, box=(bbox_min, bbox_max), layers=_stack)
    for _pk in _picked:
        geom += f"{_pk['name']} {{ type triSurfaceMesh; file \"{_pk['file']}\"; name {_pk['name']}; }} "
        thin_refine += f"{_pk['name']} {{ mode distance; levels (({_pk['distance_m']:.6g} {_pk['level']})); }} "
    # a small port's rim must be feature-snapped at least as finely as its surface is
    # refined, or snapping re-opens the very cells the refinement just won
    feat_entries = "".join(
        f'{{ file "{features[p]}"; level {max(flevel, port_lvls.get(p, 0))}; }} '
        for p in names)
    wall = names[wall_key]
    refine_surfs = (f"{wall} {{ level ({smin} {smax}); patchInfo {{ type wall; }} }} "
                    + "".join(f"{names[p]} {{ level ({port_lvls.get(p, port_level)} "
                              f"{port_lvls.get(p, port_level)}); "
                              f"patchInfo {{ type patch; }} }} "
                              for p in names if p != wall_key))
    # CFDREQ-64: BOUNDARY LAYERS TYPED WITH FACES PICKED - the wall's triangles on those faces become regions of their
    # own (a split surface under triSurface/layers_here), each with its own count, folded back into the wall after
    from meshpipeline.engines import cfd_layers_here as _LH
    _lh_split = None
    _wall_layers = f"{wall} {{ nSurfaceLayers {n_layers}; }}"
    _any_lay = n_layers > 0
    _lh_n: dict = {}
    if _ask is not None:
        _lh_split = _LH.split_surface(_ask, ws, ws / "constant" / "triSurface" / f"{wall}.stl", wall, None,
                                      box=(bbox_min, bbox_max))
        if _lh_split is not None:
            _lh_n = _LH.counts(_ask, _lh_split, {wall: n_layers}, default=n_layers)
            _regs = " ".join(f"{r} {{ name {r}; }}" for r in _lh_split.names)
            geom = geom.replace(f"{wall}.stl {{ type triSurfaceMesh; name {wall}; }} ",
                                f'{wall}.stl {{ type triSurfaceMesh; file "{_lh_split.file}"; name {wall}; '
                                f"regions {{ {_regs} }} }} ", 1)
            _rlv = " ".join(f"{r} {{ level ({smin} {smax}); patchInfo {{ type wall; }} }}" for r in _lh_split.names)
            refine_surfs = refine_surfs.replace(f"{wall} {{ level ({smin} {smax}); patchInfo {{ type wall; }} }} ",
                                                f"{wall} {{ level ({smin} {smax}); patchInfo {{ type wall; }} "
                                                f"regions {{ {_rlv} }} }} ", 1)
            _wall_layers = " ".join(f"{r} {{ nSurfaceLayers {_lh_n.get(r, n_layers)}; }}" for r in _lh_split.names)
            _any_lay = any(int(v) > 0 for v in _lh_n.values())
    # volume refinement near each SMALL port: surface levels alone act at the surface, but
    # the cells that decide whether the opening survives castellation live in a band around
    # it - refine within a few port-cells of any port raised above the default level
    port_regions = ""
    for p in names:
        if p == wall_key:
            continue
        lvl = port_lvls.get(p, port_level)
        if lvl > port_level:
            band = max(4.0 * base_actual / (2 ** lvl), 0.5 * float((port_sizes or {}).get(p) or 0))
            port_regions += (f"{names[p]} {{ mode distance; "
                             f"levels (({band:.6g} {lvl})); }} ")

    if quality == "strict":
        min_tet, relaxed_no, n_relaxed, medial = "1e-13", 65, 6, 0.3
        relaxed_tet = ""
    else:
        min_tet, relaxed_no, n_relaxed, medial, relaxed_tet = balanced_quality()
    # minVol from the finest wall cell this case refines to (layer_min_vol): a passage a few
    # millimetres across has layer cells far below the tutorials' absolute 1e-13 m^3
    _top = max([smax, flevel, near_level, *port_lvls.values(),
                *(min(_HARD_MAX_LEVEL, smin + int(r.get("level_bump", 1)))
                  for r in [*_thin, *_dist]), *(int(_pk["level"]) for _pk in _picked)])
    _min_vol = layer_min_vol(min(dext[i] / max(div[i], 1) for i in range(3)) / (2 ** _top),
                             n_layers=n_layers, min_thickness_rel=0.05)
    _shm = (
        _HDR.format(cls="dictionary", obj="snappyHexMeshDict") + f"""
castellatedMesh true; snap true; addLayers {'true' if _any_lay else 'false'};
geometry {{ {geom} }}
castellatedMeshControls {{ maxLocalCells {max_cells}; maxGlobalCells {max_cells}; minRefinementCells 10;
  maxLoadUnbalance 0.10; nCellsBetweenLevels 3; features ( {feat_entries} );
  refinementSurfaces {{ {refine_surfs} }} resolveFeatureAngle 30;
  refinementRegions {{ {near_region}{port_regions}{thin_refine}seedZone {{ mode inside; levels ((1e15 {smin})); }} }}
  locationInMesh ({location[0]:.12g} {location[1]:.12g} {location[2]:.12g}); allowFreeStandingZoneFaces true; }}
snapControls {{ nSmoothPatch 3; tolerance 2.0; nSolveIter 50; nRelaxIter 8; nFeatureSnapIter 15;
  implicitFeatureSnap false; explicitFeatureSnap true; multiRegionFeatureSnap false; }}
addLayersControls {{ relativeSizes true; layers {{ {_wall_layers} }}
  expansionRatio 1.2; finalLayerThickness {last_rel:g}; minThickness 0.05; nGrow 0; featureAngle 130;
  slipFeatureAngle 30; nRelaxIter 8; nSmoothSurfaceNormals 2; nSmoothNormals 3; nSmoothThickness 10;
  maxFaceThicknessRatio 0.5; maxThicknessToMedialRatio {medial}; minMedialAxisAngle 90;
  layerTerminationAngle {LAYER_TERMINATION_ANGLE};
  nBufferCellsNoExtrude 0; nLayerIter 50; nRelaxedIter {n_relaxed}; }}
meshQualityControls {{ maxNonOrtho 65; maxBoundarySkewness 20; maxInternalSkewness 4; maxConcave 80;
  minVol {_min_vol:.3g}; minTetQuality {min_tet}; minArea -1; minTwist 0.02; minDeterminant 0.001;
  minFaceWeight 0.02; minVolRatio 0.01; minTriangleTwist -1; nSmoothScale 4; errorReduction 0.75;
  relaxed {{ maxNonOrtho {relaxed_no}; maxInternalSkewness 4;{relaxed_tet} }} }}
mergeTolerance 1e-6; debug 0;
""")
    if _ask is not None:
        from meshpipeline.engines import cfd_requirements as CR
        # the cells the layers grow into: the near-wall band's, one level finer than the wall's, where there is one
        _layer_cell = base_actual / (2 ** near_level)
        # the same bridge the picked face was priced with (CFDREQ-36: one source for the stack)
        _shm = CR.snappy_dict(_ask, _shm, wall_cell_m=_layer_cell, bridge=_layer_bridge)
        if _lh_split is not None:
            # CFDREQ-64: each picked region's count as decided, after snappy_dict rewrote the wall's
            _lh_n = _LH.resolve_defaults(_ask, _lh_split, _lh_n, _shm)
            _shm = _LH.snappy_counts(_shm, {r: c for r, c in _lh_n.items() if r in _lh_split.source or c == 0})
            _LH.told(_ask, _lh_split, {r: int(_LH.layers_of(_shm, r) or 0) for r in _lh_split.names}, ws)
        _ask.write(ws)
    (ws / "system" / "snappyHexMeshDict").write_text(_shm)
    _cp = ws / "system" / "createPatchDict"
    if _lh_split is not None:
        # CFDREQ-64: the picked regions folded back into the wall after meshing (engines/snappy/native runs it)
        _LH.write_create_patch(ws, _LH.fold_patches(_lh_split), _HDR.format(cls="dictionary", obj="createPatchDict"))
    elif _cp.exists() and _LH.SUFFIX in _cp.read_text(errors="replace"):
        _cp.unlink()                      # a re-plan without the split leaves no stale fold behind
    # WHERE THE CELLS WILL GO (engines/snappy/cell_record, rulebook 75): every refinement this dict
    # asks for, with its level and the rule behind it; the mesher's log says what each level cost
    from meshpipeline.engines.snappy import cell_record as CRec

    def _cell(lv: int) -> float:
        return base_actual / (2 ** lv)
    _plan = [CRec.entry("wall", smin, "cells across the bore (the plan's cells_across_diameter)",
                        cell_m=_cell(smin)),
             CRec.entry("seed bubble", smin, "INS-4", cell_m=_cell(smin)),
             CRec.entry("feature edges", flevel, "feature edges (includedAngle 30)", cell_m=_cell(flevel))]
    if near_dist > 0.0:
        _plan.append(CRec.entry("near-wall band", near_level, "near-wall band (8 wall cells deep)",
                                cell_m=_cell(near_level)))
    for p in names:
        if p != wall_key:
            _lv = port_lvls.get(p, port_level)
            _plan.append(CRec.entry(f"opening {names[p]}", _lv, "PLAN-cfd-2", cell_m=_cell(_lv)))
    for _r in [*_thin, *_dist]:
        _lv = min(_HARD_MAX_LEVEL, smin + int(_r.get("level_bump", 1)))
        _thin_plate = "thinnest_m" in _r
        _plan.append(CRec.entry("thin plates" if _thin_plate else "narrow passages", _lv,
                                "thin-feature probe" if _thin_plate else "PLAN-cfd-1", cell_m=_cell(_lv)))
    CRec.write_plan(ws, _plan, base_cell_m=base_actual, n_layers=n_layers, max_cells=max_cells)
    return {"divisions": div, "surface_level": [smin, smax], "feature_level": flevel,
            "near_band_m": round(near_dist, 6), "near_band_level": near_level,
            "location_in_mesh": [round(x, 9) for x in location], "max_cells": max_cells,
            "n_layers": n_layers, "domain_min": [round(x, 4) for x in dmin],
            "domain_max": [round(x, 4) for x in dmax], "patches": list(names.values()),
            "port_levels": {names[p]: port_lvls[p] for p in port_lvls if p in names},
            "narrow_surfaces": [{"name": d["name"], "distance_m": round(float(d["distance_m"]), 7),
                                 "level": min(_HARD_MAX_LEVEL, smin + int(d.get("level_bump", 1)))}
                                for d in _dist],
            "thin_regions": [{"level": min(_HARD_MAX_LEVEL,
                                           smin + int(r.get("level_bump", 1))),
                              "thinnest_m": r.get("thinnest_m"),
                              "n_triangles": r.get("n_triangles")} for r in _thin]}
