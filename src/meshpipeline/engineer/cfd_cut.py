# Responsibility: A flow mesh cut through by a plane, as a picture the AI reads (Areen, 16 Dec: the AI must see the layers and the grading of its own flow mesh, not only numbers): the cells cut by the plane drawn straight on, coloured by their size with the picture's own scale strip, the layer cells' top drawn as a line, cells past the non-orthogonality limit outlined in magenta and the worst one in the view in orange, and the CAD's own line on the plane in red.
# Boundaries: reads the OpenFOAM polyMesh the hex core wrote (any cell kinds, polyhedra included) with the product's own
#             reader; draws with the engineer's numpy renderer (no display, no GPU). A cut that shows nothing is said.
# Collaborates with: engineer/pictures.py (renderer, size colours, scale strip), render/face_quality.py (polyMesh reader
#             and geometry), engineer/session.py (look_picture's section and look_views' cuts on a hex core build).
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from meshpipeline.engineer import pictures as PIC

#: a cell counts as a layer cell when it is a prism (5 faces, 2 of them triangles): the hex core's layers are its own
#: prisms (wing: 51,220 wall faces x 8 layers = 409,760 prisms, every prism of the mesh)
LAYER_FACES, LAYER_TRIANGLES = 5, 2
#: the limit a cell is outlined past when the user set none (OpenFOAM's checkMesh severe-face line)
NON_ORTHO_LIMIT = 70.0
LAYER_TOP = np.array([20, 30, 120], np.uint8)
CAD_LINE = np.array([224, 20, 30], np.uint8)
#: the edge of a redone area (local rework), and the case file saying which rework made each cell
AREA_EDGE = np.array([15, 15, 15], np.uint8)
MADE_FILE = "rework_cells.npy"
AXES = {"x": 0, "y": 1, "z": 2}


@dataclass
class Volume:
    """A flow mesh as the cut reads it: points (mm), faces (flat vertex list with offsets), owner / neighbour, and
    per cell its size (cube-equivalent edge, mm), whether it is a layer cell and its worst non-orthogonality (deg)."""
    P: np.ndarray
    flat: np.ndarray
    off: np.ndarray
    owner: np.ndarray
    neighbour: np.ndarray
    size: np.ndarray
    layer: np.ndarray
    cell_no: np.ndarray
    face_no: np.ndarray

    @property
    def cells(self) -> int:
        return len(self.size)


def read(polymesh_dir: Path | str, to_mm: float = 1e3) -> Volume:
    """The hex core's polyMesh (written in metres) read for cutting."""
    from meshpipeline.render import face_quality as FQ

    m = FQ.read_polymesh(Path(polymesh_dir))
    fC, fA = FQ._face_geometry(m.points, m.face_flat, m.face_off)
    nc = int(max(m.owner.max(), m.neighbour.max() if len(m.neighbour) else 0)) + 1
    cC, nfc, cV = FQ._cell_geometry(fC, fA, m.owner, m.neighbour, nc)
    no = FQ._non_orthogonality(cC, fA, m.owner, m.neighbour)
    ni = len(m.neighbour)
    cell_no = np.zeros(nc)
    np.maximum.at(cell_no, m.owner[:ni], no)
    np.maximum.at(cell_no, m.neighbour, no)
    tri = (np.diff(m.face_off) == 3).astype(np.int64)
    ntri = np.bincount(m.owner, weights=tri, minlength=nc) + np.bincount(m.neighbour, weights=tri[:ni], minlength=nc)
    layer = (nfc == LAYER_FACES) & (ntri == LAYER_TRIANGLES)
    return Volume(P=np.asarray(m.points, float) * to_mm, flat=np.asarray(m.face_flat, np.int64),
                  off=np.asarray(m.face_off, np.int64), owner=np.asarray(m.owner, np.int64),
                  neighbour=np.asarray(m.neighbour, np.int64), size=np.cbrt(np.abs(cV)) * to_mm, layer=layer,
                  cell_no=cell_no, face_no=no)


def _segments(vol: Volume, k: int, at: float, lo2: np.ndarray, hi2: np.ndarray, oth: list[int]):
    """Every face the plane cuts inside the window, as one segment (its two crossing points) with its face id."""
    d = vol.P[:, k] - at
    s = d >= 0
    cnt = np.diff(vol.off)
    pos = np.add.reduceat(s[vol.flat].astype(np.int64), vol.off[:-1])
    cut = (pos > 0) & (pos < cnt)
    # in the window: a face with a corner inside it (on the other two axes)
    Q = vol.P[vol.flat][:, oth]
    inwin = np.all((Q >= lo2) & (Q <= hi2), axis=1).astype(np.int64)
    cut &= np.add.reduceat(inwin, vol.off[:-1]) > 0
    f = np.nonzero(cut)[0]
    if not len(f):
        return np.zeros((0, 2, 3)), f
    # each cut face's edges (vertex i to i+1, wrapping) where the sign changes
    n = cnt[f]
    start = vol.off[f]
    rep = np.repeat(np.arange(len(f)), n)
    i = np.arange(n.sum()) - np.repeat(np.cumsum(n) - n, n)
    a = vol.flat[start[rep] + i]
    b = vol.flat[start[rep] + (i + 1) % n[rep]]
    ch = s[a] != s[b]
    a, b, rep = a[ch], b[ch], rep[ch]
    t = d[a] / (d[a] - d[b])
    X = vol.P[a] + (vol.P[b] - vol.P[a]) * t[:, None]
    # two crossings per face (a convex face); a face crossed more often keeps its first two
    first = np.r_[True, rep[1:] != rep[:-1]]
    idx0 = np.nonzero(first)[0]
    cnt2 = np.bincount(rep, minlength=len(f))
    ok = cnt2 >= 2
    seg = np.stack([X[idx0[ok]], X[idx0[ok] + 1]], axis=1)
    return seg, f[ok]


def _clip(P0: np.ndarray, P1: np.ndarray, oth: list[int], lo2: np.ndarray, hi2: np.ndarray):
    """Segments cut to the window (on the other two axes); the ones wholly outside dropped. The renderer pins a pixel
    off the picture to its border, so a segment running out of the frame would smear along the edge."""
    if not len(P0):
        return P0, P1
    a, b = P0[:, oth], P1[:, oth]
    d = b - a
    t0, t1 = np.zeros(len(a)), np.ones(len(a))
    for j in range(2):
        for bound, sign in ((lo2[j], -1.0), (hi2[j], 1.0)):
            p = sign * d[:, j]
            q = sign * (bound - a[:, j])
            par = np.abs(p) < 1e-15
            out = par & (q < 0)
            t0[out], t1[out] = 1.0, 0.0
            r = np.where(par, 0.0, q / np.where(par, 1.0, p))
            enter = ~par & (p < 0)
            leave = ~par & (p > 0)
            t0 = np.where(enter, np.maximum(t0, r), t0)
            t1 = np.where(leave, np.minimum(t1, r), t1)
    keep = t0 <= t1
    D = P1 - P0
    return (P0 + D * t0[:, None])[keep], (P0 + D * t1[:, None])[keep]


def cut_image(scene, vol: Volume, *, axis: str = "x", at_mm: float | None = None,
              centre_mm: list[float] | None = None, radius_mm: float | None = None,
              limit_deg: float | None = None, cad: tuple[np.ndarray, np.ndarray] | None = None,
              redone: np.ndarray | None = None,
              width: int = 960, height: int = 720) -> tuple[np.ndarray, dict[str, Any]]:
    """The cut as an image and what it shows. `centre_mm` (a point; the part's middle unless set) and `radius_mm`
    (half the window's width; the part's size unless set) frame it; the plane passes through `at_mm` on `axis`, else
    through the centre. `cad`: a fine tessellation of the part (nodes mm, triangles) for its red line; without one the
    scene's light tessellation is used and the picture says so."""
    k = AXES.get(str(axis).lower(), 0)
    oth = [i for i in range(3) if i != k]
    box = np.asarray(scene.box, float)
    mid = (box[:3] + box[3:]) / 2
    c = np.asarray(centre_mm, float) if centre_mm is not None else mid
    at = float(at_mm) if at_mm is not None else float(c[k])
    r = float(radius_mm) if radius_mm else float(scene.diag) * 0.6
    asp = height / width
    lo2 = np.array([c[oth[0]] - r, c[oth[1]] - r * asp])
    hi2 = np.array([c[oth[0]] + r, c[oth[1]] + r * asp])
    limit = float(limit_deg) if limit_deg else NON_ORTHO_LIMIT
    seg, f = _segments(vol, k, at, lo2, hi2, oth)
    info: dict[str, Any] = {"cut": {"axis": "xyz"[k], "at_mm": round(at, 4),
                                    "window_mm": {"xyz"[oth[0]]: [round(lo2[0], 4), round(hi2[0], 4)],
                                                  "xyz"[oth[1]]: [round(lo2[1], 4), round(hi2[1], 4)]}}}
    img = np.tile(PIC.BG, (height, width, 1))
    if not len(f):
        return img, {**info, "note": "the plane cuts no cell inside this window"}
    ni = len(vol.neighbour)
    # each segment belongs to the face's owner and (inside) its neighbour
    inner = f < ni
    cells = np.concatenate([vol.owner[f], vol.neighbour[f[inner]]])
    segs = np.concatenate([seg, seg[inner]])
    # a cell's section: its crossing points in angle order round their middle, fanned into triangles
    pts = segs.reshape(-1, 3)
    pc = np.repeat(cells, 2)
    u, inv = np.unique(pc, return_inverse=True)
    ctr = np.stack([np.bincount(inv, weights=pts[:, j]) for j in range(3)], axis=1) / np.bincount(inv)[:, None]
    rel = pts - ctr[inv]
    ang = np.arctan2(rel[:, oth[1]], rel[:, oth[0]])
    o = np.lexsort((ang, inv))
    inv_o, pts_o = inv[o], pts[o]
    nxt = np.arange(len(o)) + 1
    last = np.r_[inv_o[1:] != inv_o[:-1], True]
    head = np.r_[0, np.nonzero(last)[0][:-1] + 1]
    nxt[last] = head[np.cumsum(np.r_[0, last[:-1].astype(int)])][last]
    X = np.concatenate([pts_o, ctr])
    T = np.stack([np.arange(len(o)), nxt, len(o) + inv_o], axis=1)
    size = vol.size[u]
    lo, hi = float(size.min()), float(max(size.max(), size.min() * 1.01))
    col = PIC._size_colour(size[inv_o], lo, hi)
    # straight on, the first of the other two axes to the right and the second up (x right z up across Y ...)
    right, up = np.zeros(3), np.zeros(3)
    right[oth[0]], up[oth[1]] = 1.0, 1.0
    forward = np.cross(right, up)
    target = c.copy()
    target[k] = at
    basis = {"eye": target - forward * float(scene.diag) * 2, "target": target, "forward": forward,
             "right": right, "up": up, "diag": float(scene.diag),
             "source": f"straight on to the cut across {'xyz'[k].upper()} at {at:.4g} mm, "
                       f"{'xyz'[oth[0]]} to the right, {'xyz'[oth[1]]} up"}
    corners = np.array([[0.0, 0.0, 0.0]] * 4)
    for j, (p, q) in enumerate([(lo2[0], lo2[1]), (hi2[0], lo2[1]), (lo2[0], hi2[1]), (hi2[0], hi2[1])]):
        corners[j, oth[0]], corners[j, oth[1]], corners[j, k] = p, q, at
    cv = PIC.Canvas(basis, corners, width, height)
    cv.scale /= 0.88                                     # the window fills the picture
    cv.triangles(X, T, col, np.full(len(T), -1, dtype=np.int64))
    tol = float(scene.diag) * 10

    def draw(S: np.ndarray, colour, w: int) -> None:
        a_, b_ = _clip(S[:, 0], S[:, 1], oth, lo2, hi2)
        cv.lines(a_, b_, colour, w, tol)

    draw(segs, PIC.LINE, 1)
    # the layer top: a face between a layer cell and a cell that is not one
    lay = vol.layer
    top = inner & (lay[vol.owner[f]] != lay[np.where(inner, vol.neighbour[np.minimum(f, ni - 1)], 0)])
    if top.any():
        draw(seg[top], LAYER_TOP, 2)
    # a redone area's edge (black): a face between a new cell of that rework and a cell that is not one
    edge_cut = 0
    if redone is not None and len(redone) == vol.cells:
        nb = np.where(inner, vol.neighbour[np.minimum(f, ni - 1)], 0)
        edge = inner & (redone[vol.owner[f]] != redone[nb])
        edge_cut = int(edge.sum())
        if edge.any():
            draw(seg[edge], AREA_EDGE, 3)
    # the CAD's own line on the plane
    fine = cad is not None
    X_cad, T_cad = cad if fine else (np.asarray(scene.X, float), np.asarray(scene.T, np.int64))
    line = _cad_line(X_cad, T_cad, k, at)
    if len(line):
        draw(line, CAD_LINE, 2)
    # cells past the limit (magenta) and the worst in the view (orange)
    past = u[vol.cell_no[u] > limit]
    worst = int(u[np.argmax(vol.cell_no[u])])
    outline: list[dict[str, Any]] = []
    for cell, colour, w in [(int(x), PIC.ELEMENT_OUTLINE[0], 3) for x in past[:200]] + \
            [(worst, PIC.ELEMENT_OUTLINE[1], 3)]:
        m_ = cells == cell
        draw(segs[m_], colour, w)
    outline.append({"worst_in_view_deg": round(float(vol.cell_no[worst]), 2),
                    "at_mm": [round(float(v), 3) for v in ctr[np.searchsorted(u, worst)]],
                    "size_mm": round(float(vol.size[worst]), 4), "layer_cell": bool(lay[worst])})
    img = cv.img
    PIC.scale_strip(img, lo, hi)
    info.update(view=basis["source"], cells_cut=int(len(u)), layer_cells_cut=int(lay[u].sum()),
                size_mm={"min": round(lo, 4), "max": round(hi, 4)},
                colour_scale=f"deep blue = {lo:.3g} mm cells, yellow = {hi:.3g} mm (log scale, cube-equivalent edge)",
                past_limit={"limit_deg": limit, "cells": int(len(past))}, outlined=outline,
                how=("cells cut by the plane, straight on; dark blue line = the top of the layer cells; red = the "
                     "CAD's line; magenta = a cell past the non-orthogonality limit; orange = the worst cell in view"
                     + ("; black = the edge of the redone area (its new cells on one side, kept cells on the other)"
                        if redone is not None else "")))
    if redone is not None:
        info["redone_cells_cut"] = int(redone[u].sum())
        info["area_edge_faces_cut"] = edge_cut
    if not fine:
        info["cad_line"] = ("from the light view tessellation (it can sit a little off a curved or thin wall); the "
                            "fine one could not be made")
    return img, info


def cut(scene, vol: Volume, **kw) -> tuple[bytes, dict[str, Any]]:
    img, info = cut_image(scene, vol, **kw)
    return PIC.png(img), info


def _cad_line(X: np.ndarray, T: np.ndarray, k: int, at: float) -> np.ndarray:
    """The part's own surface (a tessellation: nodes mm, triangles) cut by the plane: segments (n, 2, 3) in mm."""
    d = X[:, k] - at
    s = d[T] >= 0
    n = s.sum(axis=1)
    hit = (n == 1) | (n == 2)
    T, s = T[hit], s[hit]
    pts, chs = [], []
    for i, j in ((0, 1), (1, 2), (2, 0)):
        ch = s[:, i] != s[:, j]
        a, b = T[:, i], T[:, j]
        t = np.where(ch, d[a] / np.where(ch, d[a] - d[b], 1.0), 0.0)
        pts.append(X[a] + (X[b] - X[a]) * t[:, None])
        chs.append(ch)
    pts, chs = np.stack(pts), np.stack(chs)           # (3 edges, n, 3), (3, n)
    two = chs.sum(axis=0) >= 2
    if not two.any():
        return np.zeros((0, 2, 3))
    idx = np.argsort(~chs[:, two], axis=0, kind="stable")[:2]     # the first two crossed edges of each triangle
    rows = np.nonzero(two)[0]
    return np.stack([pts[idx[0], rows], pts[idx[1], rows]], axis=1)


class Cutter:
    """One build's cuts: its polyMesh read once, the part's fine tessellation made once per run (in a child process,
    kept beside the scene as cad_fine.npz), the non-orthogonality limit the user set (else checkMesh's 70)."""

    def __init__(self, scene, polymesh_dir: Path | str, limit_deg: float | None = None):
        self.scene = scene
        self.polymesh = Path(polymesh_dir)
        self.limit = limit_deg
        self._vol: Volume | None = None

    def volume(self) -> Volume:
        if self._vol is None:
            self._vol = read(self.polymesh)
        return self._vol

    def fine_cad(self) -> tuple[np.ndarray, np.ndarray] | None:
        sdir = Path(self.scene.path).parent
        npz = sdir / FINE_FILE
        if not npz.exists():
            job_path = sdir / "job.json"
            if not job_path.exists():
                return None
            import json

            from meshpipeline.engineer.routes.base import run_child, write_json
            job = json.loads(job_path.read_text(encoding="utf-8"))
            fj = sdir / "fine_job.json"
            write_json(fj, {"cad": job["cad"], "unit_to_mm": job.get("unit_to_mm", 1.0), "out": str(sdir)})
            run_child("meshpipeline.engineer.routes.gmsh_fea", ["fine", str(fj)], log=sdir / "fine.log", watch=sdir)
            if not npz.exists():
                return None
        a = np.load(npz)
        return np.asarray(a["X"], float), np.asarray(a["T"], np.int64)

    def __call__(self, params: dict[str, Any], *, width: int = 960, height: int = 720):
        try:
            cad = self.fine_cad()
        except Exception:     # noqa: BLE001 - the light tessellation stands in, and the picture says so
            cad = None
        kw = {k: params.get(k) for k in ("axis", "at_mm", "centre_mm", "radius_mm") if params.get(k) is not None}
        redone = None
        if params.get("rework_index"):
            # the cells this rework made (the case's record of which rework made each cell)
            try:
                made = np.load(self.polymesh.parent.parent / MADE_FILE)
                redone = made == int(params["rework_index"])
            except (OSError, ValueError):
                redone = None
        return cut_image(self.scene, self.volume(), limit_deg=self.limit, cad=cad, redone=redone, width=width,
                         height=height, **kw)


#: the part's fine tessellation for the CAD line on a cut (routes/gmsh_fea writes it)
FINE_FILE = "cad_fine.npz"
