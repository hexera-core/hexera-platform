# Responsibility: Show the reviewer the CAD beside the mesh (VER-21): the CAD surface the mesh was built from and the mesh's wall, from the same camera, side by side - at body scale and close up where a coarse mesh leaves the part: its thinnest region and its sharpest edge - and the CAD check's measured facts in plain numbers.
# Owns: where the close-ups look (chosen from measurement, never by the model or the component under review), the framing of each view, the composite pictures and the facts line.
# Boundaries: reads the workspace the CAD check reads (engines/cad_fidelity: the same CAD reference and mesh boundary) and its record in the manifest; renders offscreen; never raises - a view it cannot make is left out, and the review runs as before.
# Collaborates with: agents/reviewer/render_runtime (calls build() on the renderer's lane at the opening), agents/reviewer/unified (puts the views in the opening message as evidence), agents/reviewer/context (the facts line), cad/thin_features (the thickness and knife-edge probe).
"""THE REVIEWER SEES THE CAD, NOT ONLY THE MESH.

Before, the reviewer was shown pictures of the mesh alone and the cell-relative surface-capture number,
and told that number decides staircasing. A 1.3 m flying wing at 36 mm cells, 63 mm off its CAD at the
wings, was read as "recognisably the intended fixed-wing body" and passed: with no CAD in view, "does
the mesh follow the part" became "does it look roughly like an aircraft".

Now, when the workspace holds the CAD the check measured against, the opening shows up to MAX_VIEWS
side-by-side pictures - the CAD left, the mesh wall right, one camera:
  * the whole body (it replaces the renderer's own opening view: the same mesh, now beside its CAD);
  * the thinnest region: where the CAD check measured the worst miss of a thin part, else the region
    whose local thickness is least;
  * the sharpest edge: the knife-edge CAD faces the mesh is farthest from.
"""
from __future__ import annotations

import base64
import logging
import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

RULE = "VER-21"
#: the most comparison pictures one opening carries (the body view replaces the renderer's opening view)
MAX_VIEWS = 3
#: CAD faces the probe reads for the close-ups (sampled; enough to find the thinnest region and the worst edge)
PROBE_FACES = 40_000
#: a close-up spans this many local thicknesses ... at least this share of the body, at most that share
CLOSE_THICKNESSES = 12.0
CLOSE_MIN_OF_BODY = 0.08
#: ... and at least this many of the mesh wall's own cells
CLOSE_CELLS = 24.0
CLOSE_MAX_OF_BODY = 0.25
#: the composite's size in pixels (two panels side by side)
WINDOW = [1600, 800]
VIEW_BODY, VIEW_THIN, VIEW_EDGE = "cad_compare_body", "cad_compare_thin", "cad_compare_edge"


@dataclass(frozen=True)
class Spot:
    view_id: str
    centre: tuple[float, float, float]
    normal: tuple[float, float, float]
    span: float
    caption: str


@dataclass(frozen=True)
class CadView:
    view_id: str
    caption: str
    image_b64: str
    #: PIC-look1: the user's copy, in the viewport's look - what the page shows; "" when none was drawn
    user_b64: str = ""


def _mm(m: float) -> str:
    v = float(m) * 1e3
    return f"{v:.2g} mm" if v < 10 else f"{v:.0f} mm"


def _xyz(v) -> tuple[float, float, float]:
    a = [float(x) for x in v]
    return (a[0], a[1], a[2])


def _unit(v) -> tuple[float, float, float]:
    a = np.asarray(v, dtype=float)
    n = float(np.linalg.norm(a))
    return _xyz(a / n if n > 0 else np.array([0.0, 0.0, 1.0]))


def choose_spots(cad, wall, record: Mapping | None = None, *, seed: int = 20261129) -> list[Spot]:
    """Where the reviewer looks, from measurement only: the body; the worst thin miss the CAD check recorded (else
    the CAD's thinnest region); the knife edge the mesh is farthest from. `cad` and `wall` are cad_fidelity
    Surfaces in metres."""
    from meshpipeline.cad.thin_features import measure_from_triangles, real_thickness
    from meshpipeline.engines.cad_fidelity import _distance

    if not cad.n:
        return []
    lo, hi = cad.points.min(axis=0), cad.points.max(axis=0)
    body = float(np.max(hi - lo)) or 1.0
    spots = [Spot(VIEW_BODY, _xyz((lo + hi) / 2.0), _unit((1.0, -1.0, 0.8)), 1.3 * body,
                  "the whole body")]
    T = cad.corners()
    rng = np.random.default_rng(seed)
    rows = np.arange(cad.n) if cad.n <= PROBE_FACES else np.sort(rng.choice(cad.n, PROBE_FACES, replace=False))
    field = measure_from_triangles(T, rows=rows)
    if not field.measured:
        return spots
    t, coincident = real_thickness(T, field)
    t = np.where(coincident, np.inf, t)
    c = T.mean(axis=1)
    fn = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])

    cell = float(np.median(wall.cell_size)) if wall is not None and len(wall.cell_size) else 0.0

    def _frame(thick: float) -> float:
        # a few of the part's thicknesses, and enough of the mesh's own cells to see whether they step
        want = max(CLOSE_THICKNESSES * thick if np.isfinite(thick) else 0.0, CLOSE_CELLS * cell)
        return float(np.clip(want, CLOSE_MIN_OF_BODY * body, CLOSE_MAX_OF_BODY * body))

    rec = record if isinstance(record, Mapping) else {}
    raw_surf = rec.get("surface")
    raw_body = raw_surf.get("body") if isinstance(raw_surf, Mapping) else None
    b: Mapping = raw_body if isinstance(raw_body, Mapping) else {}
    at = b.get("thin_worst_at")
    if isinstance(at, (list, tuple)) and len(at) == 3:
        p = np.asarray(at, dtype=float)
        i = int(np.argmin(np.linalg.norm(c[rows] - p, axis=1)))
        k = int(rows[i])
        thick = float(b.get("thin_worst_thickness_m") or t[k])
        spots.append(Spot(VIEW_THIN, _xyz(p), _unit(fn[k]), _frame(thick),
                          f"the worst thin miss the CAD check measured: the mesh is {_mm(float(b.get('thin_worst_m') or 0))}"
                          f" off where the part is about {_mm(thick)} thick"))
    else:
        finite = rows[np.isfinite(t[rows])]
        if len(finite):
            k = int(finite[np.argmin(t[finite])])
            spots.append(Spot(VIEW_THIN, _xyz(c[k]), _unit(fn[k]), _frame(float(t[k])),
                              f"the thinnest part of your CAD (about {_mm(float(t[k]))} thick)"))
    sharp = rows[np.asarray(field.sharp, dtype=bool)[rows] & np.isfinite(t[rows])]
    if len(sharp):
        # the probe's "sharp" also marks both faces of a plate thinner than its facets are wide: the EDGE is where the
        # reading closes - the thinnest quarter of the sharp faces - and of those, the one the mesh is farthest from
        sharp = sharp[t[sharp] <= np.quantile(t[sharp], 0.25)]
    if len(sharp) and wall is not None and getattr(wall, "n", 0):
        if len(sharp) > 4000:
            sharp = np.sort(rng.choice(sharp, 4000, replace=False))
        d = _distance(c[sharp], wall)
        j = int(np.argmax(d))
        k = int(sharp[j])
        spots.append(Spot(VIEW_EDGE, _xyz(c[k]), _unit(fn[k]), _frame(float(t[k])),
                          f"the sharpest edge the mesh is farthest from ({_mm(float(d[j]))} away)"))
    elif len(sharp):
        # from the CAD alone (one camera for every mesh of the part): the sharpest edge - its thinnest sharp face
        k = int(sharp[np.argmin(t[sharp])])
        spots.append(Spot(VIEW_EDGE, _xyz(c[k]), _unit(fn[k]), _frame(float(t[k])), "the sharpest edge of your CAD"))
    return spots[:MAX_VIEWS]


def _near(surface, centre, span):
    """The part of a Surface within a box of `span` round `centre` (whole faces, by centroid), its points compacted
    (the framing reads the points' bounds)."""
    c = surface.centroids()
    keep = np.all(np.abs(c - np.asarray(centre)) <= 0.75 * span, axis=1)
    from meshpipeline.engines.cad_fidelity import Surface
    tris = surface.tris[keep]
    used, inv = np.unique(tris.reshape(-1), return_inverse=True)
    return Surface(surface.points[used], inv.reshape(-1, 3),
                   surface.cell_size[keep] if len(surface.cell_size) == surface.n else np.zeros(int(keep.sum())))


def view_direction(points, whole: bool) -> tuple[np.ndarray, np.ndarray]:
    """(the direction the camera looks FROM, the camera's up) for the geometry in `points`, from its own principal
    axes (e1 longest .. e3 thinnest): mostly from above its largest face, so the outline of a thin part - a trailing
    edge, a tip - is drawn as a line the mesh either follows or steps along; a close-up a little more oblique, so the
    part's thickness shows too."""
    P = np.asarray(points, dtype=float)
    if len(P) < 3:
        return np.array([1.0, -1.0, 0.8]) / np.linalg.norm([1.0, -1.0, 0.8]), np.array([0.0, 0.0, 1.0])
    _, _, vt = np.linalg.svd(P - P.mean(axis=0), full_matrices=False)
    e1, e2, e3 = vt[0], vt[1], vt[2]
    d = (0.3 * e1 + 0.45 * e2 + 0.85 * e3) if whole else (0.25 * e1 + 0.4 * e2 + 0.88 * e3)
    d = d / np.linalg.norm(d)
    up = e2
    up = up - d * float(up @ d)
    return d, up / (np.linalg.norm(up) or 1.0)


def window_m(cad, spot: Spot) -> float:
    """How wide (and high) a view of `spot` is, in metres: the whole body with a margin, or the close-up's span."""
    if spot.view_id == VIEW_BODY and cad.n:
        lo, hi = cad.points.min(axis=0), cad.points.max(axis=0)
        return 1.1 * float(np.max(hi - lo))
    return float(spot.span)


def scale_bar_m(window: float) -> float:
    """The scale bar's length: the largest 1, 2 or 5 x 10^k metres no longer than a quarter of the view."""
    want = max(float(window), 1e-12) / 4.0
    k = math.floor(math.log10(want))
    for m in (5.0, 2.0, 1.0):
        if m * 10.0 ** k <= want:
            return m * 10.0 ** k
    return 10.0 ** k


def _bar_words(bar: float) -> str:
    mm = bar * 1e3
    return f"{mm:g} mm" if mm >= 1 else f"{mm * 1e3:g} µm"


#: the two panels' titles
TITLES = ("CAD (your file)", "mesh wall")


def render(cad, wall, spot: Spot, path: Path, *, fixed: bool = False, user: bool = False) -> Path | None:
    """One composite picture: the CAD left, the mesh wall (faces with their edges) right, one camera, parallel
    projection, a red scale bar in each panel. `fixed`: the camera from the CAD alone, so every mesh of one part is
    seen from exactly the same place (the lab's before/after pairs). `user` (PIC-look1): the user's copy - the same
    picture in the viewport's look (render/user_look): the part in copper with dark lines, the words on dark plates,
    see-through round them (the page puts the user's own background behind it)."""
    import pyvista as pv

    from meshpipeline.engines.cad_fidelity import _polydata
    from meshpipeline.render import user_look as UL
    whole = spot.view_id == VIEW_BODY
    # BOTH SURFACES WHOLE, ONE WINDOW: a close-up is framed on the spot by the camera alone, so the two panels show
    # the same piece of space (cutting each surface round the spot cut them differently - a large CAD facet reaches
    # far past the mesh's small faces)
    # the close-up's axes from the MESH's faces round the spot (small and even); a CAD's large facets reach far past it
    local = cad if whole else _near(cad if fixed else wall, spot.centre, spot.span)
    if not local.n:
        local = _near(cad, spot.centre, spot.span)
    if not cad.n or not wall.n or not local.n:
        return None
    pts = local.points
    d, up = view_direction(pts, whole)
    if whole:
        centre = (pts.min(axis=0) + pts.max(axis=0)) / 2.0
        dist = 1.9 * float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0)))
    else:
        centre = np.asarray(spot.centre, dtype=float)
        dist = 1.9 * float(spot.span)
    width = window_m(cad, spot)
    bar = scale_bar_m(width)
    right = np.cross(-d, up)
    right = right / (np.linalg.norm(right) or 1.0)
    # the bar lies between the camera and the part (never hidden behind it), low and left in the view
    b0 = centre + d * 0.5 * dist - right * 0.42 * width - up * 0.42 * width
    bar_line = np.array([b0, b0 + right * bar])
    p = pv.Plotter(shape=(1, 2), off_screen=True, window_size=WINDOW, border=False)
    try:
        for col, (surf, title, edges) in enumerate(((cad, TITLES[0], False), (wall, TITLES[1], not whole))):
            p.subplot(0, col)
            if user:
                UL.clear_background(p.renderer)
                UL.use_headlight(p.renderer)
                actor =p.add_mesh(_polydata(surf), color=UL.unit(UL.PART_COLOURS[0]), show_edges=edges,
                                   smooth_shading=not edges)
                UL.style(actor.GetProperty(), UL.PART_COLOURS[0], edges=edges)
                p.add_lines(bar_line, color=UL.unit(UL.BAR), width=6)
                continue
            p.set_background("white")  # type: ignore[arg-type]
            p.add_mesh(_polydata(surf), color="#c9ccd1", show_edges=edges, edge_color="#30343b", line_width=0.7,
                       smooth_shading=not edges)
            p.add_text(title, font_size=11, color="black")
            p.add_lines(bar_line, color="#c0392b", width=6)
            p.add_text(f"red bar = {_bar_words(bar)}", position="lower_left", font_size=10, color="#c0392b")
        p.link_views()
        p.camera_position = [tuple(centre + dist * d), tuple(centre), tuple(up)]
        # parallel projection: one scale everywhere in the view, so the bar measures what it lies beside
        p.camera.parallel_projection = True
        p.camera.parallel_scale = 0.5 * width
        p.reset_camera_clipping_range()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not user:
            p.screenshot(str(path))
            return path
        from PIL import Image
        img = Image.fromarray(UL.see_through(p))      # RGBA: the page puts the user's background behind it
        half = WINDOW[0] // 2
        for col, title in enumerate(TITLES):
            UL.label(img, title, (col * half + 12, 12), size=20)
            UL.label(img, f"red bar = {_bar_words(bar)}", (col * half + 12, WINDOW[1] - 12), size=17,
                     anchor_bottom=True)
        img.save(str(path), format="PNG")
        return path
    finally:
        p.close()


def _user_copy(cad, wall, spot: Spot, png: Path) -> str:
    """PIC-look1: the user's copy of a comparison picture, kept beside it, as base64; "" when it is off or cannot be
    drawn (the page then shows the reviewer's own picture)."""
    from meshpipeline.render import user_look
    if not user_look.ENABLED:
        return ""
    target = user_look.user_path(png)
    try:
        target.unlink(missing_ok=True)
        got = render(cad, wall, spot, target, user=True)
        return base64.b64encode(got.read_bytes()).decode() if got is not None and got.exists() else ""
    except Exception:  # noqa: BLE001 - the reviewer's picture stands in for it
        logger.warning("cad views: the user's copy of %s was not drawn", spot.view_id, exc_info=True)
        return ""


def build(workspace, manifest: Mapping | None, save_dir) -> tuple[CadView, ...]:
    """The comparison views for the review of the mesh in `workspace`, written under `save_dir`. () when the CAD or
    the mesh wall cannot be read, or nothing could be rendered - the review then runs exactly as before."""
    try:
        from meshpipeline.engines import cad_fidelity as F
        ws = Path(workspace)
        m = dict(manifest or {})
        flow = str(m.get("flow_topology") or "")
        rec = (m.get("quality") or {}).get(F.RECORD_KEY) if isinstance(m.get("quality"), Mapping) else None
        if not isinstance(rec, Mapping) or rec.get("verdict") in (None, F.UNMEASURED):
            return ()
        patches = F.mesh_patches(ws)
        names = [n for n in (rec.get("patches_compared") or []) if n in patches]
        if not names:
            return ()
        wall = F.join([patches[n] for n in names])
        cad, _source, _fluid = F.cad_reference(ws, flow, None, cell=float(np.median(wall.cell_size)))
        if not cad.n or not wall.n:
            return ()
        out: list[CadView] = []
        for s in choose_spots(cad, wall, rec):
            try:
                png = render(cad, wall, s, Path(save_dir) / f"{s.view_id}.png")
            except Exception:  # noqa: BLE001 - one view that cannot be drawn is left out
                logger.warning("cad views: %s not rendered", s.view_id, exc_info=True)
                png = None
            if png is not None and png.exists():
                w = window_m(cad, s)
                caption = f"{s.caption}; the view is about {_mm(w)} across, the red bar {_bar_words(scale_bar_m(w))}"
                out.append(CadView(s.view_id, caption, base64.b64encode(png.read_bytes()).decode(),
                                   _user_copy(cad, wall, s, png)))
        return tuple(out)
    except Exception:  # noqa: BLE001 - the comparison is evidence added, never a reason a review cannot run
        logger.warning("cad views: not built", exc_info=True)
        return ()


def facts_line(manifest: Mapping | None) -> str:
    """The CAD check's body-relative facts (VER-20) for the reviewer's opening context, in plain numbers; "" when
    the check did not measure them."""
    from meshpipeline.engines.cad_fidelity import RECORD_KEY
    q = (manifest or {}).get("quality") if isinstance((manifest or {}).get("quality"), Mapping) else {}
    rec = q.get(RECORD_KEY) if isinstance(q, Mapping) else None
    if not isinstance(rec, Mapping):
        return ""
    raw = rec.get("surface")
    surf: Mapping = raw if isinstance(raw, Mapping) else {}
    body = surf.get("body") if isinstance(surf.get("body"), Mapping) else None
    if not body:
        return ""
    c2m = body.get("cad_to_mesh") or {}
    m2c = body.get("mesh_to_cad") or {}
    verdict = (rec.get("verdicts") or {}).get("follows_body") or "not judged"
    worst_m = max(float((surf.get("mesh_to_cad") or {}).get("max_m") or 0.0),
                  float((surf.get("cad_to_mesh") or {}).get("max_m") or 0.0))
    parts = [f"CAD FIDELITY AGAINST THE BODY (measured, {RULE}/VER-20; the cells are not the ruler here): the mesh's "
             f"wall is up to {_mm(worst_m)} from your CAD"]
    if body.get("thin_worst_m"):
        parts.append(f"the worst spot on a thin part is {_mm(float(body['thin_worst_m']))} off where the part is "
                     f"about {_mm(float(body.get('thin_worst_thickness_m') or 0.0))} thick")
    parts.append(f"{float(c2m.get('body_missed_share') or 0.0) * 100:.1f}% of the CAD surface and "
                 f"{float(m2c.get('body_missed_share') or 0.0) * 100:.1f}% of the mesh wall are farther from the other "
                 "than the part is thick there (or, for the mesh wall, than half a percent of the part's size)")
    if body.get("wall_cell_m") and body.get("cad_thin5_m"):
        parts.append(f"the wall cells are about {_mm(float(body['wall_cell_m']))} against "
                     f"{_mm(float(body['cad_thin5_m']))} for the thinnest 5% of the CAD surface "
                     f"({float(body['cad_thin5_m']) / float(body['wall_cell_m']):.1f} cells across it)")
    parts.append(f"the check's verdict on this: {verdict}")
    return "; ".join(parts) + "."


__all__ = ["CadView", "MAX_VIEWS", "RULE", "Spot", "VIEW_BODY", "VIEW_EDGE", "VIEW_THIN", "build", "choose_spots",
           "facts_line", "render", "scale_bar_m", "window_m"]
