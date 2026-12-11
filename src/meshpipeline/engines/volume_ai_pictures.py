# Responsibility: AIVOL-3 - the pictures the FEA / CFD fix loop shows for one section: the mesh's wall close up (the flagged faces tinted by what is wrong, the section's box drawn), the same view of the CAD, and a SECTION CUT through the middle of the box (a volume mesh cannot be judged from outside), the flagged cells tinted and the CAD's own line drawn through the cut.
# Owns: the cut (every cell the plane crosses, drawn as its own polygon), the wall view's back-face rule, the CAD display for an STL and for a STEP, the tint colours per kind, the three-panel picture.
# Boundaries: offscreen matplotlib (Agg) over a VolumeMesh in mm; reads, never changes; reuses the shell loop's camera, projection, shading, CAD panel and panel joining (engines/shell_ai_pictures) as they are. A picture it cannot make is empty, never raised.
# Collaborates with: engines/volume_ai_find (the sections), engines/volume_ai_decide (sends the picture), the lab sheets and the reference set.
"""AIVOL-3: THE PICTURES OF ONE SECTION.

Three panels from cameras chosen by code (never by the model):
  1. mesh - looking straight at the wall the section lies on (down its mean normal, from the side a person looks at
     it: a solid from outside, an internal flow's wall from outside the fluid, an external body from the air), the
     flagged wall faces tinted by kind, the section's box as a dark blue rectangle, the cut's trace dashed;
  2. CAD - the same camera on the CAD alone, so real features (holes, fillets, sharp edges, gaps) can be told apart
     from mesh defects;
  3. cut - the plane through the box's middle that holds the wall normal (so a wall's thickness, a boundary layer's
     stack, a gap's width are seen edge on), every cell the plane crosses drawn as its own polygon, the flagged cells
     tinted, the mesh wall dark, the CAD's own line through the cut dark red.
"""
from __future__ import annotations

import io
import logging
from types import SimpleNamespace

import numpy as np

from meshpipeline.engines import shell_ai_pictures as SP
from meshpipeline.engines.shell_ai_pictures import CadDisplay, Camera
from meshpipeline.engines.volume_ai_mesh import VolumeMesh

logger = logging.getLogger(__name__)

RULE = "AIVOL-3"
PANEL_PX = 600
BASE_RGB = np.array([0.80, 0.83, 0.87])
CUT_RGB = np.array([0.88, 0.89, 0.91])
#: muted tints per kind (never loud): what is wrong, at a glance
KIND_RGB = {
    "quality": "#b0574f", "thin_wall": "#c49a45", "curvature": "#7b62a3", "raiser": "#a0567a",
    "size_jump": "#4f8a8b", "joint": "#8a8a8a", "no_layers": "#c49a45", "off_cad": "#a0567a",
    "edge_rounded": "#7b62a3", "gap": "#5b7fb0", "changed_elsewhere": "#6d6d6d",
    "wake": "#6f8f5a", "to_refine": "#c49a45", "refined": "#5b7fb0", "reshaped": "#5b7fb0",
}
#: tints that are not findings: a local tool's cells before and after
TINT_NAMES = {"to_refine": "cells picked to split", "refined": "cells made by the split",
              "reshaped": "cells reshaped (points moved)"}
BOX_RGB = "#24476b"
WALL_LINE = "#1d2430"
CLOSE_SCALE = 1.5
#: the close-up never shows less than this many local sizes across, so a cell's neighbours are in view
MIN_CELLS_ACROSS = 10.0


def _rgb(hexs: str) -> np.ndarray:
    hexs = hexs.lstrip("#")
    return np.array([int(hexs[i:i + 2], 16) / 255.0 for i in (0, 2, 4)])


# ---------------------------------------------------------------------------------------------- cameras
def cameras(sec) -> tuple[Camera, Camera]:
    """(the wall camera, the cut camera) for a section."""
    half = max(CLOSE_SCALE * max(sec.half_u_mm, sec.half_v_mm), MIN_CELLS_ACROSS * sec.h_mm / 2) + sec.h_mm
    wall = Camera(sec.centre, sec.normal, sec.u_dir, half, depth_mm=max(1.2 * half, 3.0 * sec.half_w_mm))
    v = np.asarray(sec.v_dir, float)
    cut = Camera(sec.centre, tuple((-v).tolist()), sec.u_dir, max(half, CLOSE_SCALE * sec.half_w_mm + sec.h_mm),
                 depth_mm=None)
    return wall, cut


# ---------------------------------------------------------------------------------------------- CAD displays
def cad_from_triangles(tris: np.ndarray, *, feature_deg: float = 40.0) -> CadDisplay | None:
    """An STL's triangles (k, 3, 3) mm as the shell loop's CadDisplay: each triangle a degenerate quad, its sharp
    edges (> feature_deg) as curves."""
    try:
        import pyvista as pv
        k = len(tris)
        cells = np.concatenate([tris, tris[:, 2:3]], axis=1)
        nrm = SP_unit(np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0]))
        surf = pv.PolyData(tris.reshape(-1, 3), np.c_[np.full(k, 3), np.arange(3 * k).reshape(-1, 3)].ravel()).clean()
        fe = surf.extract_feature_edges(feature_angle=feature_deg, boundary_edges=True, non_manifold_edges=False,
                                        manifold_edges=False, feature_edges=True)
        curves = []
        if fe.n_cells:
            seg = fe.lines.reshape(-1, 3)[:, 1:]
            curves = [fe.points[s] for s in seg]
        return CadDisplay(cells=cells, cell_normals=nrm, curves=curves)
    except Exception:  # noqa: BLE001
        logger.warning("volume AI pictures: no CAD display from triangles", exc_info=True)
        return None


def SP_unit(a: np.ndarray) -> np.ndarray:  # noqa: N802 - a small helper kept beside its one caller
    return a / np.maximum(np.linalg.norm(a, axis=-1, keepdims=True), 1e-300)


def cad_from_step(path, *, scale: float = 1.0) -> CadDisplay | None:
    """A STEP / BREP file as a CadDisplay, through the shell loop's cad_display (each face sampled on a uv grid; no
    meshing), times `scale` (to the mesh's millimetres)."""
    import gmsh
    own = not gmsh.isInitialized()
    if own:
        gmsh.initialize(["-noenv"])
    gmsh.option.setNumber("General.Terminal", 0)
    prev = gmsh.model.getCurrent() if gmsh.model.list() else None
    name = f"aivol_cad_{abs(hash(str(path))) % 10 ** 8}"
    try:
        gmsh.model.add(name)
        gmsh.model.occ.importShapes(str(path))
        gmsh.model.occ.synchronize()
        faces = [t for _d, t in gmsh.model.getEntities(2)]
        disp = SP.cad_display(SimpleNamespace(model=name, faces=faces))
        if disp is not None and scale != 1.0:
            disp = CadDisplay(cells=disp.cells * scale, cell_normals=disp.cell_normals,
                              curves=[c * scale for c in disp.curves])
        return disp
    except Exception:  # noqa: BLE001
        logger.warning("volume AI pictures: no CAD display from %s", path, exc_info=True)
        return None
    finally:
        try:
            gmsh.model.setCurrent(name)
            gmsh.model.remove()
        except Exception:  # noqa: BLE001
            pass
        if prev:
            try:
                gmsh.model.setCurrent(prev)
            except Exception:  # noqa: BLE001
                pass
        if own:
            gmsh.finalize()


def cad_points(disp: CadDisplay | None) -> np.ndarray:
    return np.zeros((0, 3)) if disp is None or not len(disp.cells) else disp.cells.reshape(-1, 3)


# ---------------------------------------------------------------------------------------------- drawing helpers
def _legend(ax, cam: Camera, kinds: list[str]) -> None:
    from meshpipeline.engines.volume_ai_find import KINDS
    y = cam.half_mm * 0.97
    for k in kinds:
        if k not in KIND_RGB:
            continue
        ax.text(cam.half_mm * 0.97, y, KINDS.get(k, (TINT_NAMES.get(k, k),))[0], fontsize=9, color="white", ha="right", va="top",
                bbox={"facecolor": KIND_RGB[k], "edgecolor": "none", "alpha": 0.95, "pad": 2})
        y -= cam.half_mm * 0.085


def _box(ax, hu: float, hv: float, *, dashed: bool = False) -> None:
    ax.plot([-hu, hu, hu, -hu, -hu], [-hv, -hv, hv, hv, -hv], color=BOX_RGB, lw=2.2,
            ls="--" if dashed else "-", zorder=6)


def _face_polys(v: VolumeMesh, faces: np.ndarray) -> list[np.ndarray]:
    st, sz, V, P = v.m["start"], v.m["size"], v.m["verts"], v.points
    return [P[V[st[f]:st[f] + sz[f]]] for f in faces.tolist()]


# ---------------------------------------------------------------------------------------------- the wall view
def render_walls(v: VolumeMesh, cam: Camera, *, tint: dict[str, np.ndarray] | None = None, box=None,
                 cad: CadDisplay | None = None, label: str = "", px: int = PANEL_PX, cut_line: bool = True) -> bytes:
    """The walls seen by `cam`: wall faces facing the camera (a person's side, VolumeMesh.view_sign), shaded, the
    faces in `tint` ({kind: faces}) coloured by kind, the CAD's curves dark red, `box` (half_u, half_v) drawn."""
    try:
        from matplotlib.collections import LineCollection, PolyCollection
        C, S = v.face_geometry
        walls = v.wall_faces
        Cw = C[walls]
        Nw = SP_unit(S[walls]) * v.view_sign
        _c, _u, _v, n = cam.basis()
        C2, depth = SP._project(Cw, cam)
        keep = SP._visible(C2, depth, cam) & ((Nw @ n) > 0.0)
        idx = np.flatnonzero(keep)
        base = np.tile(BASE_RGB, (len(idx), 1))
        colour_of = {}
        for k, fs in (tint or {}).items():
            for f in np.asarray(fs).tolist():
                colour_of[int(f)] = _rgb(KIND_RGB.get(k, "#888888"))
        for j, i in enumerate(idx.tolist()):
            c = colour_of.get(int(walls[i]))
            if c is not None:
                base[j] = c
        cols = SP._shade(base, Nw[idx], n) if len(idx) else np.zeros((0, 3))
        order = np.lexsort((idx, np.round(depth[idx], 6)))
        polys = [SP._project(p, cam)[0] for p in _face_polys(v, walls[idx[order]])]
        fig, ax = SP._figure(px)
        ax.set_xlim(-cam.half_mm, cam.half_mm)
        ax.set_ylim(-cam.half_mm, cam.half_mm)
        lw = 0.8 if len(idx) < 800 else 0.4
        ax.add_collection(PolyCollection(polys, facecolors=cols[order], edgecolors=SP.EDGE_RGB, linewidths=lw))
        if cad is not None and cad.curves:
            segs = []
            for P in cad.curves:
                Q2, d = SP._project(P, cam)
                ok = (cam.depth_mm is None) | (np.abs(d) <= (cam.depth_mm or 0))
                segs.extend(Q2[a:a + 2] for a in range(len(Q2) - 1) if ok[a] and ok[a + 1])
            if segs:
                ax.add_collection(LineCollection(segs, colors=SP.CAD_EDGE_RGB, linewidths=1.2, alpha=0.85))
        if box is not None:
            _box(ax, box[0], box[1])
            if cut_line:
                ax.plot([-cam.half_mm, cam.half_mm], [0, 0], color=BOX_RGB, lw=1.2, ls=(0, (6, 4)), zorder=6)
        _legend(ax, cam, list((tint or {}).keys()))
        SP._scale_bar(ax, cam)
        SP._label(ax, cam, label)
        return SP._png(fig)
    except Exception:  # noqa: BLE001
        logger.warning("volume AI pictures: a wall picture could not be made", exc_info=True)
        return b""


# ---------------------------------------------------------------------------------------------- the cut
def plane_cut(v: VolumeMesh, centre, normal, *, window: tuple[np.ndarray, np.ndarray, float] | None = None
              ) -> tuple[np.ndarray, np.ndarray]:
    """Where the plane (centre, normal) crosses each face: (the crossing faces (k,), their segments (k, 2, 3)).
    `window` (u, v, half): only faces whose centre lies within half of the centre along u and v."""
    P, V, st, sz = v.points, v.m["verts"], v.m["start"].astype(np.int64), v.m["size"].astype(np.int64)
    c, n = np.asarray(centre, float), SP_unit(np.asarray(normal, float))
    s = (P - c) @ n
    sv = s[V]
    lo = np.minimum.reduceat(sv, st)
    hi = np.maximum.reduceat(sv, st)
    cross = (lo < 0) & (hi > 0)
    if window is not None:
        u, w, half = window
        Cf = v.face_geometry[0]
        Q = Cf - c
        cross &= (np.abs(Q @ u) <= half) & (np.abs(Q @ w) <= half)
    faces = np.flatnonzero(cross)
    if not len(faces):
        return faces, np.zeros((0, 2, 3))
    k = sz[faces]
    pos = np.repeat(st[faces], k) + (np.arange(int(k.sum())) - np.repeat(np.cumsum(k) - k, k))
    nxt = pos + 1
    endi = np.cumsum(k) - 1
    nxt[endi] = st[faces]
    fid = np.repeat(np.arange(len(faces)), k)
    a, b = V[pos], V[nxt]
    sa, sb = s[a], s[b]
    hit = (sa < 0) != (sb < 0)
    t = sa[hit] / (sa[hit] - sb[hit])
    pts = P[a[hit]] + (P[b[hit]] - P[a[hit]]) * t[:, None]
    f_hit = fid[hit]
    first = np.r_[True, f_hit[1:] != f_hit[:-1]]
    last = np.r_[f_hit[1:] != f_hit[:-1], True]
    ok_faces = f_hit[first]
    seg = np.stack([pts[first], pts[last]], axis=1)
    return faces[ok_faces], seg


def _cut_cad(disp: CadDisplay | None, c: np.ndarray, n: np.ndarray, near: tuple) -> list[np.ndarray]:
    if disp is None or not len(disp.cells):
        return []
    Q = disp.cells
    u, w, half = near
    ctr = Q.mean(axis=1) - c
    keep = (np.abs(ctr @ u) <= half) & (np.abs(ctr @ w) <= half)
    Q = Q[keep]
    s = (Q - c) @ n
    segs = []
    for quad, sq in zip(Q, s, strict=True):
        pts = []
        for i in range(4):
            j = (i + 1) % 4
            if (sq[i] < 0) != (sq[j] < 0):
                t = sq[i] / (sq[i] - sq[j])
                pts.append(quad[i] + (quad[j] - quad[i]) * t)
        if len(pts) >= 2:
            segs.append(np.asarray([pts[0], pts[-1]]))
    return segs


def render_cut(v: VolumeMesh, cam: Camera, *, tint: dict[str, np.ndarray] | None = None, box=None,
               cad: CadDisplay | None = None, label: str = "", px: int = PANEL_PX) -> bytes:
    """The section cut: the plane through cam.centre normal to cam.normal; every crossed cell filled (flagged cells
    by kind), cell outlines thin, the mesh wall dark, the CAD's line through the plane dark red."""
    try:
        from matplotlib.collections import LineCollection, PolyCollection
        c, u, w, n = cam.basis()
        half = cam.half_mm * 1.3
        # a plane exactly on a row of nodes crosses no face: nudge it by a hair
        c = c + n * 1e-4 * cam.half_mm
        faces, seg = plane_cut(v, c, n, window=(u, w, half))
        fig, ax = SP._figure(px)
        ax.set_xlim(-cam.half_mm, cam.half_mm)
        ax.set_ylim(-cam.half_mm, cam.half_mm)
        if len(faces):
            own, nei = v.m["owner"], v.m["neighbour"]
            ni = len(nei)
            cells = np.r_[own[faces], nei[faces[faces < ni]]]
            segs_c = np.r_[seg, seg[faces < ni]]
            colour_of = {}
            for k, cs in (tint or {}).items():
                for x in np.asarray(cs).tolist():
                    colour_of[int(x)] = _rgb(KIND_RGB.get(k, "#888888"))
            o = np.argsort(cells, kind="stable")
            cells, segs_c = cells[o], segs_c[o]
            starts = np.flatnonzero(np.r_[True, cells[1:] != cells[:-1]])
            ends = np.r_[starts[1:], len(cells)]
            polys, cols = [], []
            for a, b in zip(starts.tolist(), ends.tolist(), strict=True):
                pts2 = SP._project(segs_c[a:b].reshape(-1, 3), cam)[0]
                m = pts2.mean(axis=0)
                ang = np.arctan2(pts2[:, 1] - m[1], pts2[:, 0] - m[0])
                polys.append(pts2[np.argsort(ang)])
                cols.append(colour_of.get(int(cells[a]), CUT_RGB))
            ax.add_collection(PolyCollection(polys, facecolors=cols, edgecolors="none"))
            seg2 = [SP._project(s_, cam)[0] for s_ in seg]
            lw = 0.6 if len(seg) < 3000 else 0.3
            ax.add_collection(LineCollection(seg2, colors="#4a5160", linewidths=lw))
            wall = np.isin(faces, v.wall_faces)
            if wall.any():
                ax.add_collection(LineCollection([seg2[i] for i in np.flatnonzero(wall)], colors=WALL_LINE,
                                                 linewidths=2.2))
        cad_segs = _cut_cad(cad, c, n, (u, w, half))
        if cad_segs:
            ax.add_collection(LineCollection([SP._project(s_, cam)[0] for s_ in cad_segs], colors=SP.CAD_EDGE_RGB,
                                             linewidths=1.6, linestyles=(0, (4, 2)), zorder=7))
        if box is not None:
            _box(ax, box[0], box[1], dashed=True)
        _legend(ax, cam, list((tint or {}).keys()))
        SP._scale_bar(ax, cam)
        SP._label(ax, cam, label)
        return SP._png(fig)
    except Exception:  # noqa: BLE001
        logger.warning("volume AI pictures: a cut picture could not be made", exc_info=True)
        return b""


def join(panels: list[bytes], gap: int = 8) -> bytes:
    """Panels side by side, one picture (empty panels left out)."""
    panels = [p for p in panels if p]
    if not panels:
        return b""
    if len(panels) == 1:
        return panels[0]
    try:
        from PIL import Image
        ims = [Image.open(io.BytesIO(p)).convert("RGB") for p in panels]
        out = Image.new("RGB", (sum(i.width for i in ims) + gap * (len(ims) - 1), max(i.height for i in ims)),
                        "white")
        x = 0
        for im in ims:
            out.paste(im, (x, 0))
            x += im.width + gap
        buf = io.BytesIO()
        out.save(buf, format="PNG", optimize=False)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return panels[0]


def section_picture(v: VolumeMesh, sec, *, cad: CadDisplay | None = None, px: int = PANEL_PX) -> bytes:
    """mesh | CAD | cut for one section, one picture."""
    wall_cam, cut_cam = cameras(sec)
    tint_f = {k: f for k, f in sec.kind_faces.items() if len(f)}
    tint_c = {k: c for k, c in sec.kind_cells.items() if len(c)}
    a = render_walls(v, wall_cam, tint=tint_f, box=(sec.half_u_mm, sec.half_v_mm), cad=cad,
                     label=f"{sec.label} mesh", px=px)
    b = SP.render_cad(cad, wall_cam, label=f"{sec.label} CAD", px=px) if cad is not None else b""
    c = render_cut(v, cut_cam, tint=tint_c, box=(sec.half_u_mm, sec.half_w_mm), cad=cad,
                   label=f"{sec.label} cut (dashed line in panel 1)", px=px)
    return join([a, b, c])


__all__ = ["KIND_RGB", "PANEL_PX", "RULE", "cad_from_step", "cad_from_triangles", "cad_points", "cameras", "join",
           "plane_cut", "render_cut", "render_walls", "section_picture"]
