# Responsibility: AILOOP-2 - the pictures the fix loop shows: each region close up (mesh edges drawn, triangles tinted, knots dotted) beside the same view of the CAD, and one wider view with the region outlined.
# Owns: the camera (chosen by code: looking down the region's normal, never by the model), the CAD display tessellation, the colours and the PNG bytes - repeatable byte for byte for the same mesh and region.
# Boundaries: offscreen matplotlib (Agg) over a ShellMesh in millimetres and the mid-surface's own gmsh model; reads, never changes. A picture it cannot make is returned empty, never raised.
# Collaborates with: engines/shell_ai_find (the region frame), engines/shell_ai_decide and engines/shell_ai_loop (send and keep the pictures).
"""AILOOP-2: THE PICTURES.

One camera per region: orthographic, looking straight down the region's mean normal, the region's long side across
the picture, framed to the region plus a margin. The same camera draws the mesh and the CAD (the mid-surface it was
made on), so the two panels line up. A wider view of the whole part from the same direction shows where the region
is. Colours follow the shell look sheets: quads pale blue-grey, triangles sand, CAD edges dark red, knot nodes small
black dots; the region's own edge is a muted dark blue line.

PNG bytes are repeatable: a fixed figure size and dpi, painter's order sorted with a stable key, and no time stamp or
software tag in the file.
"""
from __future__ import annotations

import io
import logging
from dataclasses import dataclass

import numpy as np

from meshpipeline.engines.shell_mesh import ShellMesh

logger = logging.getLogger(__name__)

RULE = "AILOOP-2"

PANEL_PX = 720
DPI = 100
QUAD_RGB = np.array([0.72, 0.77, 0.84])
TRIA_RGB = np.array([0.86, 0.72, 0.45])
REGION_TINT = np.array([0.60, 0.68, 0.80])
CAD_RGB = np.array([0.80, 0.80, 0.78])
EDGE_RGB = "#1d2430"
CAD_EDGE_RGB = "#8b1a1a"
OUTLINE_RGB = "#24476b"
#: the close-up spans the region's larger half-size times this, plus CLOSE_PAD_MM
CLOSE_SCALE = 1.6
CLOSE_PAD_MM = 4.0
#: CAD faces are drawn from a uv grid of this many cells a side (trimmed where the face has holes)
CAD_GRID = 40
CAD_CURVE_SAMPLES = 48


@dataclass(frozen=True)
class Camera:
    centre: tuple[float, float, float]
    normal: tuple[float, float, float]
    u_dir: tuple[float, float, float]
    half_mm: float                    # half the picture's width, in mm
    depth_mm: float | None = None     # elements further than this from the region's plane are left out (a section)

    def basis(self) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        c = np.asarray(self.centre, dtype=float)
        n = np.asarray(self.normal, dtype=float)
        n = n / max(float(np.linalg.norm(n)), 1e-300)
        u = np.asarray(self.u_dir, dtype=float)
        u = u - (u @ n) * n
        u = u / max(float(np.linalg.norm(u)), 1e-300)
        return c, u, np.cross(n, u), n


def close_camera(region) -> Camera:
    half = CLOSE_SCALE * max(region.half_u_mm, region.half_v_mm) + CLOSE_PAD_MM
    return Camera(region.centre, region.normal, region.u_dir, half, depth_mm=1.2 * half + 2.0)


#: the wider view round an area is this many times the close-up's width (never wider than the part)
CONTEXT_SCALE = 3.0


def context_camera(region, mesh: ShellMesh) -> Camera:
    """A wider view round the area (CONTEXT_SCALE x the close-up), so the model sees what is next to it and where a
    box could end on clean mesh; capped at the whole part. Elements far in front of or behind it are left out."""
    X = np.asarray(mesh.xyz, dtype=float)
    c, u, v, _n = Camera(region.centre, region.normal, region.u_dir, 1.0).basis()
    P = X - c
    whole = float(max(np.abs(P @ u).max(), np.abs(P @ v).max())) * 1.05 + 1.0
    half = min(whole, CONTEXT_SCALE * close_camera(region).half_mm)
    return Camera(region.centre, region.normal, region.u_dir, half, depth_mm=None if half >= whole else 1.2 * half)


# ------------------------------------------------------------------------------------------------ the CAD
@dataclass
class CadDisplay:
    cells: np.ndarray          # (m, 4, 3) trimmed uv-grid cells of every face
    cell_normals: np.ndarray   # (m, 3)
    curves: list[np.ndarray]   # every CAD curve as a polyline (k, 3)


def cad_display(cad) -> CadDisplay | None:
    """The mid-surface as drawable cells and curves, from its own gmsh model. None when there is no CAD or it
    cannot be read."""
    if cad is None or not hasattr(cad, "model"):
        return None
    try:
        import gmsh
        prev = gmsh.model.getCurrent() if gmsh.model.list() else None
        gmsh.model.setCurrent(cad.model)
        try:
            cells, normals, curves = [], [], []
            for tag in sorted(cad.faces):
                c, nn = _face_cells(gmsh, tag)
                cells.extend(c)
                normals.extend(nn)
            for _d, tag in sorted(gmsh.model.getEntities(1)):
                lo, hi = gmsh.model.getParametrizationBounds(1, tag)
                ts = np.linspace(lo[0], hi[0], CAD_CURVE_SAMPLES)
                curves.append(np.asarray(gmsh.model.getValue(1, tag, ts.tolist()), dtype=float).reshape(-1, 3))
        finally:
            if prev:
                gmsh.model.setCurrent(prev)
        cells_a = np.asarray(cells, dtype=float).reshape(-1, 4, 3)
        nor = np.asarray(normals, dtype=float).reshape(-1, 3)
        nor = nor / np.maximum(np.linalg.norm(nor, axis=1, keepdims=True), 1e-300)
        return CadDisplay(cells=cells_a, cell_normals=nor, curves=curves)
    except Exception:  # noqa: BLE001 - no CAD picture is ever worth failing over
        return None


def _grid(gmsh, tag: int, us: np.ndarray, vs: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Points, normals and inside flags of a uv grid (len(us) x len(vs), u major) on face `tag`."""
    UV = np.array([[a, b] for a in us for b in vs], dtype=float)
    P = np.asarray(gmsh.model.getValue(2, tag, UV.ravel().tolist()), dtype=float).reshape(-1, 3)
    Nn = np.asarray(gmsh.model.getNormal(tag, UV.ravel().tolist()), dtype=float).reshape(-1, 3)
    inside = np.array([gmsh.model.isInside(2, tag, [float(a), float(b)], parametric=True) > 0 for a, b in UV])
    return P, Nn, inside


def _trim_uv(gmsh, tag: int) -> np.ndarray:
    """The face's boundary curves as uv segments (s, 2, 2); empty when they cannot be read."""
    try:
        segs = []
        for _d, c in gmsh.model.getBoundary([(2, tag)], combined=False, oriented=False, recursive=False):
            c = abs(int(c))
            lo, hi = gmsh.model.getParametrizationBounds(1, c)
            ts = np.linspace(lo[0], hi[0], CAD_TRIM_SAMPLES)
            xyz = gmsh.model.getValue(1, c, ts.tolist())
            uv = np.asarray(gmsh.model.getParametrization(2, tag, xyz), dtype=float).reshape(-1, 2)
            segs.extend(np.stack([uv[:-1], uv[1:]], axis=1))
        return np.asarray(segs, dtype=float).reshape(-1, 2, 2)
    except Exception:  # noqa: BLE001 - no snapping, the cells stay as they are
        return np.zeros((0, 2, 2))


def _snap(Q: np.ndarray, segs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The nearest point on the trim segments to each uv point, and its distance."""
    a, b = segs[:, 0], segs[:, 1]
    d = b - a
    t = np.clip(np.einsum("ksj,sj->ks", Q[:, None, :] - a[None], d) / np.maximum((d * d).sum(1), 1e-300), 0, 1)
    P = a[None] + t[..., None] * d[None]
    dist = np.linalg.norm(P - Q[:, None, :], axis=2)
    k = dist.argmin(axis=1)
    rows = np.arange(len(Q))
    return P[rows, k], dist[rows, k]


def _face_cells(gmsh, tag: int) -> tuple[list, list]:
    """A face's trimmed display cells: a CAD_GRID uv grid; a cell with only some corners inside is cut into
    CAD_SPLIT x CAD_SPLIT smaller cells; of those, the ones inside are kept and the ones partly inside have their
    outside corners moved onto the face's own boundary curves, so trimmed edges and holes are drawn along the curves
    and not as steps. A face with no grid point inside (a narrow strip between grid lines) is sampled finely."""
    lo, hi = gmsh.model.getParametrizationBounds(2, tag)
    us = np.linspace(lo[0], hi[0], CAD_GRID + 1)
    vs = np.linspace(lo[1], hi[1], CAD_GRID + 1)
    P, Nn, inside = _grid(gmsh, tag, us, vs)
    k = CAD_GRID + 1
    cells, normals = [], []
    none_inside = not inside.any()
    segs = None
    for i in range(CAD_GRID):
        for j in range(CAD_GRID):
            ids = [i * k + j, (i + 1) * k + j, (i + 1) * k + j + 1, i * k + j + 1]
            got = inside[ids]
            if got.all():
                cells.append(P[ids])
                normals.append(Nn[ids].mean(axis=0))
            elif got.any() or none_inside:
                if segs is None:
                    segs = _trim_uv(gmsh, tag)
                su = np.linspace(us[i], us[i + 1], CAD_SPLIT + 1)
                sv = np.linspace(vs[j], vs[j + 1], CAD_SPLIT + 1)
                p2, n2, in2 = _grid(gmsh, tag, su, sv)
                m = CAD_SPLIT + 1
                diag = float(np.hypot(su[1] - su[0], sv[1] - sv[0]))
                for a in range(CAD_SPLIT):
                    for b in range(CAD_SPLIT):
                        sid = [a * m + b, (a + 1) * m + b, (a + 1) * m + b + 1, a * m + b + 1]
                        if in2[sid].all():
                            cells.append(p2[sid])
                            normals.append(n2[sid].mean(axis=0))
                        elif in2[sid].any() and len(segs):
                            uv = np.array([[su[a], sv[b]], [su[a + 1], sv[b]], [su[a + 1], sv[b + 1]],
                                           [su[a], sv[b + 1]]])
                            out = ~in2[sid]
                            near, dist = _snap(uv[out], segs)
                            if (dist > 1.5 * diag).any():
                                continue
                            uv[out] = near
                            xyz = np.asarray(gmsh.model.getValue(2, tag, uv.ravel().tolist()), dtype=float)
                            cells.append(xyz.reshape(4, 3))
                            normals.append(n2[np.asarray(sid)[~out]].mean(axis=0))
    return cells, normals


#: a part-inside display cell is cut into this many a side
CAD_SPLIT = 4
#: points per boundary curve when a face's trimmed edge is traced in its own uv
CAD_TRIM_SAMPLES = 64


# ------------------------------------------------------------------------------------------------ drawing
def _figure(px: int = PANEL_PX):
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib.figure import Figure
    fig = Figure(figsize=(px / DPI, px / DPI), dpi=DPI)
    ax = fig.add_axes((0, 0, 1, 1))
    ax.set_axis_off()
    ax.set_aspect("equal")
    return fig, ax


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=DPI, metadata={"Software": None}, facecolor="white")
    return buf.getvalue()


def _project(P: np.ndarray, cam: Camera) -> tuple[np.ndarray, np.ndarray]:
    c, u, v, n = cam.basis()
    Q = P - c
    return np.stack([Q @ u, Q @ v], axis=-1), Q @ n


def _shade(rgb: np.ndarray, normals: np.ndarray, n: np.ndarray) -> np.ndarray:
    lam = np.abs(normals @ n)
    base = np.atleast_2d(np.asarray(rgb, dtype=float))      # one colour for all, or one per element
    return np.clip(base * (0.55 + 0.45 * lam[:, None]), 0, 1)


def _scale_bar(ax, cam: Camera) -> None:
    span = 2 * cam.half_mm
    nice = [0.5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000]
    bar = max(x for x in nice if x <= span / 4) if span / 4 >= 0.5 else 0.5
    x0, y0 = -cam.half_mm * 0.92, -cam.half_mm * 0.92
    ax.plot([x0, x0 + bar], [y0, y0], color="black", lw=2.5, solid_capstyle="butt")
    ax.text(x0, y0 + cam.half_mm * 0.03, f"{bar:g} mm", fontsize=11, color="black", va="bottom")


def _label(ax, cam: Camera, text: str) -> None:
    if text:
        ax.text(-cam.half_mm * 0.97, cam.half_mm * 0.97, text, fontsize=12, color="black", va="top",
                ha="left", bbox={"facecolor": "white", "edgecolor": "none", "alpha": 0.8, "pad": 2})


def _visible(C2: np.ndarray, depth: np.ndarray, cam: Camera, margin: float = 1.25) -> np.ndarray:
    keep = (np.abs(C2[:, 0]) <= margin * cam.half_mm) & (np.abs(C2[:, 1]) <= margin * cam.half_mm)
    if cam.depth_mm is not None:
        keep &= np.abs(depth) <= cam.depth_mm
    return keep


def render_mesh(mesh: ShellMesh, cam: Camera, *, tint=(), outline: list[np.ndarray] | None = None,
                knots: np.ndarray | None = None, cad: CadDisplay | None = None, label: str = "",
                px: int = PANEL_PX, marks: list[tuple] | None = None, flags: dict | None = None) -> bytes:
    """The mesh seen by `cam`: every element shaded by how squarely it faces the camera, triangles sand, the
    elements in `tint` a little darker, the CAD curves dark red, knot nodes dotted, `outline` loops drawn on top;
    `flags` (AILOOP-12 flag -> elements) tints each flag's elements in its own colour (shell_ai_look.FLAG_RGB)."""
    try:
        from matplotlib.collections import LineCollection, PolyCollection

        from meshpipeline.engines.shell_ai_find import conn_of, element_geometry
        conn = conn_of(mesh)
        X = np.asarray(mesh.xyz, dtype=float)
        C, N, _A = element_geometry(mesh, conn)
        C2, depth = _project(C, cam)
        keep = np.flatnonzero(_visible(C2, depth, cam))
        _c, _u, _v, n = cam.basis()
        nq = len(mesh.quads)
        tint_set = {int(e) for e in tint}
        flag_rgb: dict[int, np.ndarray] = {}
        if flags:
            from meshpipeline.engines.shell_ai_look import FLAG_RGB
            for k in FLAG_RGB:                       # (a fixed order: the later flag wins where two meet)
                for e in flags.get(k, ()):
                    flag_rgb[int(e)] = np.asarray(FLAG_RGB[k])
        base = np.asarray([TRIA_RGB if e >= nq else flag_rgb.get(int(e), REGION_TINT if e in tint_set else QUAD_RGB)
                           for e in keep])
        cols = _shade(base.reshape(-1, 3), N[keep], n) if len(keep) else np.zeros((0, 3))
        order = sorted(range(len(keep)), key=lambda i: (round(float(depth[keep[i]]), 6), int(keep[i])))
        polys = [_project(X[conn[keep[i]]], cam)[0] for i in order]
        fig, ax = _figure(px)
        ax.set_xlim(-cam.half_mm, cam.half_mm)
        ax.set_ylim(-cam.half_mm, cam.half_mm)
        lw = 0.9 if len(keep) < 600 else 0.5
        ax.add_collection(PolyCollection(polys, facecolors=[cols[i] for i in order], edgecolors=EDGE_RGB,
                                         linewidths=lw))
        if cad is not None and cad.curves:
            segs = []
            for P in cad.curves:
                Q2, d = _project(P, cam)
                ok = (cam.depth_mm is None) | (np.abs(d) <= (cam.depth_mm or 0))
                for a in range(len(Q2) - 1):
                    if ok[a] and ok[a + 1]:
                        segs.append(Q2[a:a + 2])
            if segs:
                ax.add_collection(LineCollection(segs, colors=CAD_EDGE_RGB, linewidths=1.3, alpha=0.85))
        if knots is not None and len(knots):
            K2, kd = _project(X[np.asarray(knots, dtype=np.int64)], cam)
            ok = _visible(K2, kd, cam, margin=1.0)
            ax.scatter(K2[ok, 0], K2[ok, 1], s=14, c="black", zorder=5)
        for lp in outline or []:
            L2, _d = _project(np.vstack([lp, lp[:1]]), cam)
            ax.plot(L2[:, 0], L2[:, 1], color=OUTLINE_RGB, lw=2.6, zorder=6)
        for xyz, text, colour in marks or []:
            M2, _d = _project(np.asarray([xyz], dtype=float), cam)
            ax.text(float(M2[0, 0]), float(M2[0, 1]), text, fontsize=10, color="white", ha="center", va="center",
                    zorder=8, bbox={"facecolor": colour, "edgecolor": "none", "alpha": 0.85, "pad": 1.5})
        _scale_bar(ax, cam)
        _label(ax, cam, label)
        return _png(fig)
    except Exception:  # noqa: BLE001 - a picture that cannot be made is left out
        logger.warning("shell AI loop: a mesh picture could not be made", exc_info=True)
        return b""


def render_cad(disp: CadDisplay | None, cam: Camera, *, label: str = "", px: int = PANEL_PX) -> bytes:
    """The mid-surface seen by the same camera: shaded faces and dark red curves, no mesh."""
    if disp is None:
        return b""
    try:
        from matplotlib.collections import LineCollection, PolyCollection
        _c, _u, _v, n = cam.basis()
        fig, ax = _figure(px)
        ax.set_xlim(-cam.half_mm, cam.half_mm)
        ax.set_ylim(-cam.half_mm, cam.half_mm)
        if len(disp.cells):
            C = disp.cells.mean(axis=1)
            C2, depth = _project(C, cam)
            keep = np.flatnonzero(_visible(C2, depth, cam))
            order = sorted(keep.tolist(), key=lambda i: (round(float(depth[i]), 6), i))
            cols = _shade(CAD_RGB, disp.cell_normals[order], n) if order else np.zeros((0, 3))
            polys = [_project(disp.cells[i], cam)[0] for i in order]
            ax.add_collection(PolyCollection(polys, facecolors=cols, edgecolors=cols, linewidths=0.3))
        segs = []
        for P in disp.curves:
            Q2, d = _project(P, cam)
            ok = (cam.depth_mm is None) | (np.abs(d) <= (cam.depth_mm or 0))
            for a in range(len(Q2) - 1):
                if ok[a] and ok[a + 1]:
                    segs.append(Q2[a:a + 2])
        if segs:
            ax.add_collection(LineCollection(segs, colors=CAD_EDGE_RGB, linewidths=1.6))
        _scale_bar(ax, cam)
        _label(ax, cam, label)
        return _png(fig)
    except Exception:  # noqa: BLE001
        logger.warning("shell AI loop: a CAD picture could not be made", exc_info=True)
        return b""


def side_by_side(left: bytes, right: bytes) -> bytes:
    """Two panels as one picture (left | right); one alone when the other is empty."""
    if not left or not right:
        return left or right
    try:
        from PIL import Image
        a = Image.open(io.BytesIO(left)).convert("RGB")
        b = Image.open(io.BytesIO(right)).convert("RGB")
        out = Image.new("RGB", (a.width + b.width + 8, max(a.height, b.height)), "white")
        out.paste(a, (0, 0))
        out.paste(b, (a.width + 8, 0))
        buf = io.BytesIO()
        out.save(buf, format="PNG", optimize=False)
        return buf.getvalue()
    except Exception:  # noqa: BLE001
        return left


def region_outline(mesh: ShellMesh, elements) -> list[np.ndarray]:
    """The region's boundary loops as point lists (shell_region_tools.region_boundary)."""
    try:
        from meshpipeline.engines.gmsh import shell_region_tools as RT
        X = np.asarray(mesh.xyz, dtype=float)
        return [X[lp.nodes] for lp in RT.region_boundary(mesh, RT.region_from_elements(elements))]
    except Exception:  # noqa: BLE001
        return []


@dataclass(frozen=True)
class RegionPictures:
    close: bytes        # mesh close-up | CAD close-up, one picture
    context: bytes      # the whole part from the same direction, the region outlined
    camera: Camera


def region_pictures(mesh: ShellMesh, region, *, cad: CadDisplay | None = None,
                    knots: np.ndarray | None = None, label: str = "") -> RegionPictures:
    cam = close_camera(region)
    outline = region_outline(mesh, region.elements)
    mesh_png = render_mesh(mesh, cam, tint=region.elements, outline=outline, knots=knots, cad=cad,
                           label=f"{label} mesh" if label else "mesh", flags=getattr(region, "tints", None))
    cad_png = render_cad(cad, cam, label=f"{label} CAD" if label else "CAD")
    ctx = context_camera(region, mesh)
    ctx_png = render_mesh(mesh, ctx, tint=region.elements, outline=outline, cad=cad, knots=knots,
                          label=f"{label} round it" if label else "round it")
    return RegionPictures(close=side_by_side(mesh_png, cad_png), context=ctx_png, camera=cam)


def before_after(before_mesh: ShellMesh, after_mesh: ShellMesh, cam: Camera, *, before_tint=(), after_tint=(),
                 cad: CadDisplay | None = None, knots_before=None, knots_after=None) -> bytes:
    """The same camera on the mesh before and after an edit, side by side (for the second look)."""
    a = render_mesh(before_mesh, cam, tint=before_tint, cad=cad, knots=knots_before, label="before")
    b = render_mesh(after_mesh, cam, tint=after_tint, cad=cad, knots=knots_after, label="after")
    return side_by_side(a, b)


#: label colours on the overview: areas, holes, slits
MARK_RGB = {"region": "#24476b", "hole": "#2f6b3a", "slit": "#8b1a1a"}


def overview_pictures(mesh: ShellMesh, findings, *, px: int = 900) -> list[bytes]:
    """AILOOP-9: the whole part from three directions (down its thinnest direction, and two corners), every area
    tinted and labelled R1.., holes H1.., slits S1.. at their centres."""
    X = np.asarray(mesh.xyz, dtype=float)
    if not len(X):
        return []
    lo, hi = X.min(axis=0), X.max(axis=0)
    centre = (lo + hi) / 2
    half = 0.55 * float(np.linalg.norm(hi - lo))
    _u, _s, vt = np.linalg.svd(X - X.mean(axis=0), full_matrices=False)
    thin = vt[2] * (1 if vt[2][int(np.argmax(np.abs(vt[2])))] > 0 else -1)
    a, b = vt[0], vt[1]
    dirs = [thin, thin + a + b, thin - a + b]
    tint = sorted({int(e) for r in findings.regions for e in r.core})
    marks = [(r.centre, r.label, MARK_RGB["region"]) for r in findings.regions]
    marks += [(h.centre, h.label, MARK_RGB["slit" if getattr(h, "kind", "hole") == "slit" else "hole"])
              for h in findings.holes]
    out = []
    for k, d in enumerate(dirs):
        n = d / max(float(np.linalg.norm(d)), 1e-300)
        u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
        u = u / max(float(np.linalg.norm(u)), 1e-300)
        cam = Camera(centre=tuple(map(float, centre)), normal=tuple(map(float, n)), u_dir=tuple(map(float, u)),
                     half_mm=half, depth_mm=None)
        out.append(render_mesh(mesh, cam, tint=tint, knots=np.flatnonzero(findings.irregular), marks=marks,
                               label=f"view {k + 1} of {len(dirs)}", px=px))
    return out
