# Responsibility: Draw the pictures the CRS verifier judges "still the same part" on: for each repaired defect site a
#                 before/after close-up pair framed on the site with ONE camera for both sides, and ~6 whole-part
#                 views before and after.
# Owns: `render_sites`, the `SiteRenders` result and its parts (`RepairedSite`, `Camera`, `SitePair`, `WholeView`).
# Boundaries: pictures only - it judges nothing and calls no model. Every OCCT and vtk call runs in
#             `bounded_child`'s fresh interpreter under a wall (the same path as `investigator_tools.render_region`,
#             which draws the proposer's site views): BRepMesh holds the GIL and vtk leaks a GL context per call, so
#             neither runs in the caller's process.
"""Targeted before/after renders of repaired defect sites (CRS v5 plan 2026-12-02, section 4).

INTERFACE::

    from meshpipeline.cad.repair_v4.site_renders import RepairedSite, render_sites

    renders = render_sites("in.step", "out.step", [
        RepairedSite("S1", defect_class="sliver", op="remove_face", bbox=(0, 0, 0, 2, 2, 1)),
        RepairedSite("S2", defect_class="proximity", op="defeature", faces_before=(41, 42)),
    ], budget_s=120)
    renders.ok, renders.error          # False + a reason when nothing could be drawn in the budget
    for pair in renders.sites:         # SitePair: .site, .before_png, .after_png (PNG bytes), .camera, .frame_bbox
        ...
    for view in renders.whole:         # WholeView: .name, .before_png, .after_png, .camera
        ...
    images = renders.model_images()    # labelled `model_route.ModelImage`s, ready for `metered_call(images=...)`

THE SITE. A `RepairedSite` names where the repair happened by a `bbox` (mm, in the INPUT's frame: xmin, ymin, zmin,
xmax, ymax, zmax), by face ids, or both. Face ids are 1-based indices into `TopExp.MapShapes(shape, FACE)` of the
shape as the v4 workspace reads it (`xcaf_io.read`: the compound of the STEP's free shapes) - i.e. a workspace
StableId "F41" is face 41. `faces_before` index the input, `faces_after` the output. The frame is the union of the
bbox and every named face's box (from both sides), so the pair shows the whole region whatever the op moved. Named
faces are drawn in orange on their side; the frame's box is outlined in red on BOTH sides, so the eye can line the
two pictures up. A site with neither a bbox nor a face that exists is listed in `skipped_sites`, not drawn.

THE CAMERA. One `Camera` per site, used for both pictures: it looks at the frame's centre from outside the part
(along the direction from the part's centre to the site, tilted towards an isometric view) at a distance that fits
the frame plus `MARGIN`, never closer than `MIN_FRAME_SHARE` of the part's diagonal. The whole-part views
(`WHOLE_VIEWS`) frame the union of the input's and output's boxes, also identical on both sides.

THE LIMIT. Everything runs in one bounded child with `budget_s` (default `DEFAULT_BUDGET_S`); past it the child is
killed and the result is `ok=False` with no pictures - a render is evidence, never a reason to hang a delivery.
At most `MAX_SITES` sites are drawn (the rest go to `skipped_sites`). `.step`/`.stp` paths are read through
`xcaf_io`; `.brep` paths (a workspace's own B-rep) are read directly.
"""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from meshpipeline.cad.repair_v4.model_route import ImageDetail

logger = logging.getLogger(__name__)

#: site close-ups and whole views, px (square). 768 px fits one high-detail image in ~1.5k tokens.
SITE_PX = 768
WHOLE_PX = 640
#: the default wall for the whole job (both reads, both tessellations, every picture)
DEFAULT_BUDGET_S = 120.0
#: the most sites drawn in one call
MAX_SITES = 16
#: the frame is drawn this much larger than the site's box, and never smaller than this share of the part diagonal
MARGIN = 1.6
MIN_FRAME_SHARE = 0.04
#: the camera's vertical field of view, degrees
VIEW_ANGLE_DEG = 30.0
#: display tessellation: chord as a share of the part diagonal, and the angular deflection (rad). OpenCascade's own
#: display mesh - not a mesher.
CHORD_SHARE = 0.004
ANGLE_RAD = 0.35
#: whole-part views: name -> direction the camera looks FROM (towards the part's centre)
WHOLE_VIEWS: dict[str, tuple[float, float, float]] = {
    "iso_front_right": (1.0, -1.0, 0.8),
    "iso_back_left": (-1.0, 1.0, 0.8),
    "iso_below": (1.0, 1.0, -0.8),
    "top": (0.0, 0.0, 1.0),
    "front": (0.0, -1.0, 0.0),
    "right": (1.0, 0.0, 0.0),
}

BASE_COLOUR = "#b0bec5"
EDGE_COLOUR = "#37474f"
SITE_COLOUR = "#ff8c00"
FRAME_COLOUR = "#d32f2f"

Box = tuple[float, float, float, float, float, float]


@dataclass(frozen=True)
class RepairedSite:
    """One repaired defect site: what it was, what was done, and where (see the module docstring)."""

    site_id: str
    defect_class: str
    op: str
    bbox: Box | None = None
    faces_before: tuple[int, ...] = ()
    faces_after: tuple[int, ...] = ()

    def to_json(self) -> dict:
        return {"site_id": self.site_id, "defect_class": self.defect_class, "op": self.op,
                "bbox": list(self.bbox) if self.bbox is not None else None,
                "faces_before": [int(f) for f in self.faces_before],
                "faces_after": [int(f) for f in self.faces_after]}


@dataclass(frozen=True)
class Camera:
    position: tuple[float, float, float]
    focal_point: tuple[float, float, float]
    up: tuple[float, float, float]
    view_angle_deg: float = VIEW_ANGLE_DEG

    @classmethod
    def from_json(cls, d: dict) -> Camera:
        return cls(tuple(d["position"]), tuple(d["focal_point"]), tuple(d["up"]),
                   float(d.get("view_angle_deg", VIEW_ANGLE_DEG)))


@dataclass(frozen=True)
class SitePair:
    site: RepairedSite
    before_png: bytes | None
    after_png: bytes | None
    camera: Camera
    frame_bbox: Box


@dataclass(frozen=True)
class WholeView:
    name: str
    before_png: bytes | None
    after_png: bytes | None
    camera: Camera


@dataclass(frozen=True)
class SiteRenders:
    """What `render_sites` drew. `ok` is False only when nothing could be drawn (unreadable input, the wall)."""

    sites: tuple[SitePair, ...] = ()
    whole: tuple[WholeView, ...] = ()
    skipped_sites: tuple[str, ...] = ()
    seconds: float = 0.0
    ok: bool = True
    error: str | None = None
    diagonal_mm: float = 0.0
    extra: dict = field(default_factory=dict)

    def model_images(self, *, whole: bool = True, detail: ImageDetail = "high") -> list:
        """Every drawn picture as a labelled `model_route.ModelImage`, sites first (before then after per site),
        then the whole views. A side that failed to draw is left out."""
        from meshpipeline.cad.repair_v4.model_route import ModelImage

        out: list = []
        for pair in self.sites:
            s = pair.site
            for side, png in (("before", pair.before_png), ("after", pair.after_png)):
                if png:
                    out.append(ModelImage(png, detail, f"site {s.site_id} ({s.defect_class}, op {s.op}), {side} "
                                                       f"the repair, close-up"))
        if whole:
            for view in self.whole:
                for side, png in (("before", view.before_png), ("after", view.after_png)):
                    if png:
                        out.append(ModelImage(png, "low" if detail == "low" else "auto",
                                              f"whole part, {view.name} view, {side} the repair"))
        return out


def render_sites(input_path: str | Path, output_path: str | Path, sites: Sequence[RepairedSite], *,
                 budget_s: float = DEFAULT_BUDGET_S, site_px: int = SITE_PX, whole_px: int = WHOLE_PX,
                 whole_views: bool = True) -> SiteRenders:
    """Before/after close-ups of each site and the whole-part views (see the module docstring). NEVER RAISES."""
    from meshpipeline.cad.repair import bounded_child

    started = time.monotonic()
    chosen = list(sites)[:MAX_SITES]
    over = tuple(s.site_id for s in list(sites)[MAX_SITES:])
    views = WHOLE_VIEWS if whole_views else {}
    try:
        raw = bounded_child.run(_site_render_kernel,
                                (str(Path(input_path).resolve()), str(Path(output_path).resolve()), [s.to_json() for s in chosen],
                                 {k: list(v) for k, v in views.items()}, [int(site_px), int(whole_px)]),
                                float(budget_s))
    except Exception as exc:  # noqa: BLE001 - a render is evidence; failure is a result
        raw = None
        logger.info("site renders: child failed (%s: %s)", type(exc).__name__, exc)
    seconds = time.monotonic() - started
    if not isinstance(raw, dict):
        return SiteRenders(skipped_sites=tuple(s.site_id for s in chosen) + over, seconds=seconds, ok=False,
                           error=f"no render within {budget_s:.0f} s (timed out, or the input could not be read)")
    if raw.get("error"):
        return SiteRenders(skipped_sites=tuple(s.site_id for s in chosen) + over, seconds=seconds, ok=False,
                           error=str(raw["error"]))
    by_id = {s.site_id: s for s in chosen}
    pairs = tuple(SitePair(by_id[r["site_id"]], _png(r.get("before")), _png(r.get("after")),
                           Camera.from_json(r["camera"]), tuple(r["frame_bbox"]))
                  for r in raw.get("sites", []))
    whole = tuple(WholeView(r["name"], _png(r.get("before")), _png(r.get("after")), Camera.from_json(r["camera"]))
                  for r in raw.get("whole", []))
    return SiteRenders(sites=pairs, whole=whole, skipped_sites=tuple(raw.get("skipped", [])) + over,
                       seconds=seconds, ok=True, diagonal_mm=float(raw.get("diagonal", 0.0)),
                       extra={"child_seconds": raw.get("seconds", {})})


def _png(value: Any) -> bytes | None:
    return value if isinstance(value, bytes) and value.startswith(b"\x89PNG") else None


# --- pure camera geometry (unit-tested without a kernel) -------------------------------------------------------------


def _norm(v: Sequence[float]) -> tuple[float, float, float]:
    n = math.sqrt(sum(c * c for c in v))
    return (0.0, 0.0, 0.0) if n < 1e-12 else (v[0] / n, v[1] / n, v[2] / n)


def _up_for(direction: Sequence[float]) -> tuple[float, float, float]:
    """A world axis not along the view direction: z, else y."""
    return (0.0, 1.0, 0.0) if abs(_norm(direction)[2]) > 0.9 else (0.0, 0.0, 1.0)


def union_box(boxes: Sequence[Box | None]) -> Box | None:
    real = [b for b in boxes if b is not None]
    if not real:
        return None
    return (min(b[0] for b in real), min(b[1] for b in real), min(b[2] for b in real),
            max(b[3] for b in real), max(b[4] for b in real), max(b[5] for b in real))


def box_diagonal(box: Box) -> float:
    return math.dist(box[:3], box[3:])


def fit_camera(frame: Box, direction: Sequence[float], *, view_angle_deg: float = VIEW_ANGLE_DEG,
               margin: float = MARGIN, min_radius: float = 0.0) -> Camera:
    """A camera looking at `frame`'s centre from `direction`, far enough that the frame's bounding sphere, times
    `margin`, fills the view."""
    centre = tuple((frame[i] + frame[i + 3]) / 2 for i in range(3))
    radius = max(box_diagonal(frame) / 2 * margin, min_radius, 1e-6)
    distance = radius / math.sin(math.radians(view_angle_deg) / 2)
    d = _norm(direction)
    if d == (0.0, 0.0, 0.0):
        d = _norm((1.0, -1.0, 0.8))
    position = tuple(centre[i] + d[i] * distance for i in range(3))
    return Camera(position, centre, _up_for(d), view_angle_deg)  # type: ignore[arg-type]


def site_camera(frame: Box, part: Box) -> Camera:
    """The close-up camera for a site: from outside the part, towards the site, tilted to an isometric view."""
    part_centre = [(part[i] + part[i + 3]) / 2 for i in range(3)]
    site_centre = [(frame[i] + frame[i + 3]) / 2 for i in range(3)]
    away = _norm([site_centre[i] - part_centre[i] for i in range(3)])
    iso = _norm((1.0, -1.0, 0.8))
    direction = _norm([away[i] + 0.5 * iso[i] for i in range(3)])
    return fit_camera(frame, direction, min_radius=box_diagonal(part) * MIN_FRAME_SHARE)


# --- the kernel: RUNS IN THE BOUNDED CHILD ONLY ----------------------------------------------------------------------


def _read(path: str) -> Any:
    from meshpipeline.cad.repair_v4 import kernel_calls  # noqa: F401 - first: it wires the kernel modules
    from meshpipeline.cad.repair_v4.ws_kernel import read_brep

    if path.lower().endswith((".brep", ".brp")):
        return read_brep(path)
    import tempfile

    from meshpipeline.cad.repair_v4 import xcaf_io

    with tempfile.TemporaryDirectory(prefix="site-render-") as tmp:
        doc = xcaf_io.read(path, brep_out=str(Path(tmp) / "shape.brep"))
        return read_brep(doc.shape_brep)


def _tessellate(shape: Any, chord: float) -> tuple[Any, list[Box | None], Box | None]:
    """(a pyvista surface with a per-cell `face` id (1-based), each face's box from its triangulation, the box)."""
    import numpy as np
    import pyvista as pv
    from OCP.BRep import BRep_Tool
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    from OCP.TopTools import TopTools_IndexedMapOfShape

    from meshpipeline.cad.occ_box import incremental_mesh

    incremental_mesh(shape, chord, ANGLE_RAD, relative=False, parallel=True)
    faces = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape, TopAbs_FACE, faces)
    blocks, tris, ids = [], [], []
    boxes: list[Box | None] = [None] * (faces.Extent() + 1)
    base = 0
    for i in range(1, faces.Extent() + 1):
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation_s(TopoDS.Face_s(faces.FindKey(i)), loc)
        if tri is None or tri.NbTriangles() == 0:
            continue
        trsf = loc.Transformation()
        pts = np.array([(p.X(), p.Y(), p.Z()) for p in
                        (tri.Node(k).Transformed(trsf) for k in range(1, tri.NbNodes() + 1))], dtype=float)
        t = np.array([tri.Triangle(k).Get() for k in range(1, tri.NbTriangles() + 1)], dtype=np.int64) - 1 + base
        blocks.append(pts)
        tris.append(t)
        ids.append(np.full(len(t), i, dtype=np.int64))
        lo, hi = pts.min(axis=0), pts.max(axis=0)
        boxes[i] = (float(lo[0]), float(lo[1]), float(lo[2]), float(hi[0]), float(hi[1]), float(hi[2]))
        base += len(pts)
    if not tris:
        return None, boxes, None
    xyz = np.vstack(blocks)
    triangles = np.vstack(tris)
    cells = np.hstack([np.full((len(triangles), 1), 3, dtype=np.int64), triangles]).ravel()
    surface = pv.PolyData(xyz, cells)
    surface.cell_data["face"] = np.concatenate(ids)
    lo, hi = xyz.min(axis=0), xyz.max(axis=0)
    return surface, boxes, (float(lo[0]), float(lo[1]), float(lo[2]), float(hi[0]), float(hi[1]), float(hi[2]))


def _draw(surface: Any, highlight: Sequence[int], frame: Box | None, camera: Camera, px: int) -> bytes | None:
    import io

    import numpy as np
    import pyvista as pv
    from PIL import Image

    plotter = pv.Plotter(off_screen=True, window_size=[px, px])
    try:
        plotter.background_color = pv.Color("white")
        # every face drawn unmerged, so each face's boundary is its own outline: the B-rep's edges, not the triangles
        # the named faces are cut OUT of the base and drawn on their own: an overlay would z-fight the base
        mask = (np.isin(surface.cell_data["face"], np.asarray(list(highlight), dtype=np.int64)) if highlight
                else np.zeros(surface.n_cells, dtype=bool))
        if mask.all():
            plotter.add_mesh(surface, color=SITE_COLOUR, smooth_shading=False, specular=0.15)
        elif mask.any():
            plotter.add_mesh(surface.extract_cells(np.nonzero(~mask)[0]), color=BASE_COLOUR, smooth_shading=False,
                             specular=0.15)
            plotter.add_mesh(surface.extract_cells(np.nonzero(mask)[0]), color=SITE_COLOUR, smooth_shading=False,
                             specular=0.15)
        else:
            plotter.add_mesh(surface, color=BASE_COLOUR, smooth_shading=False, specular=0.15)
        outline = surface.extract_feature_edges(boundary_edges=True, feature_edges=False,
                                                non_manifold_edges=False, manifold_edges=False)
        if outline.n_points:
            plotter.add_mesh(outline, color=EDGE_COLOUR, line_width=1)
        if frame is not None:
            plotter.add_mesh(pv.Box(bounds=(frame[0], frame[3], frame[1], frame[4], frame[2], frame[5])).outline(),
                             color=FRAME_COLOUR, line_width=2)
        plotter.camera.position = camera.position
        plotter.camera.focal_point = camera.focal_point
        plotter.camera.up = camera.up
        plotter.camera.view_angle = camera.view_angle_deg
        plotter.reset_camera_clipping_range()
        image = plotter.screenshot(None, return_img=True)
    finally:
        plotter.close()
    if image is None:
        return None
    buffer = io.BytesIO()
    Image.fromarray(np.asarray(image)).save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def _camera_json(c: Camera) -> dict:
    return {"position": list(c.position), "focal_point": list(c.focal_point), "up": list(c.up),
            "view_angle_deg": c.view_angle_deg}


def _site_render_kernel(input_path: str, output_path: str, sites: list[dict], views: dict, sizes: list) -> dict:
    """Read both shapes, tessellate once each, frame every site, draw every pair. RUNS IN THE BOUNDED CHILD."""
    from meshpipeline.cad.occ_box import diagonal, loose_box

    t0 = time.monotonic()
    try:
        before_shape, after_shape = _read(input_path), _read(output_path)
    except Exception as exc:  # noqa: BLE001 - reported, not raised: the parent reads `error`
        return {"error": f"could not read a shape: {type(exc).__name__}: {exc}"}
    t_read = time.monotonic() - t0
    diag = max(diagonal(loose_box(before_shape)), diagonal(loose_box(after_shape)), 1e-6)
    chord = max(diag * CHORD_SHARE, 1e-4)
    before, before_faces, before_box = _tessellate(before_shape, chord)
    after, after_faces, after_box = _tessellate(after_shape, chord)
    t_mesh = time.monotonic() - t0 - t_read
    part = union_box([before_box, after_box])
    if part is None or before is None:
        return {"error": "nothing to draw: the input has no displayable faces"}
    site_px, whole_px = int(sizes[0]), int(sizes[1])

    def face_boxes(ids: list[int], table: list[Box | None]) -> list[Box | None]:
        return [table[i] if 0 < i < len(table) else None for i in ids]

    out_sites, skipped = [], []
    for s in sites:
        bbox = tuple(s["bbox"]) if s.get("bbox") else None
        frame = union_box([bbox, *face_boxes(s["faces_before"], before_faces),
                           *face_boxes(s["faces_after"], after_faces)])
        if frame is None:
            skipped.append(s["site_id"])
            continue
        camera = site_camera(frame, part)
        out_sites.append({
            "site_id": s["site_id"], "camera": _camera_json(camera), "frame_bbox": list(frame),
            "before": _draw(before, s["faces_before"], frame, camera, site_px),
            "after": _draw(after, s["faces_after"], frame, camera, site_px) if after is not None else None})
    out_whole = []
    for name, direction in views.items():
        camera = fit_camera(part, direction, margin=1.05)
        out_whole.append({"name": name, "camera": _camera_json(camera),
                          "before": _draw(before, (), None, camera, whole_px),
                          "after": _draw(after, (), None, camera, whole_px) if after is not None else None})
    return {"sites": out_sites, "whole": out_whole, "skipped": skipped, "diagonal": box_diagonal(part),
            "seconds": {"read": round(t_read, 2), "tessellate": round(t_mesh, 2),
                        "draw": round(time.monotonic() - t0 - t_read - t_mesh, 2)}}
