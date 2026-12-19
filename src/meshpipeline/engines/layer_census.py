# Responsibility: Count, on any OpenFOAM polyMesh, how many near-wall prism layers each wall face actually got - an engine-neutral measure for meshers that do not report it themselves.
# Boundaries: reads an ASCII polyMesh (points, faces, owner, neighbour, boundary); it meshes nothing. Above CENSUS_MAX_CELLS, or on a binary mesh, it measures nothing and says why.
# Collaborates with: engines/cfmesh/finalize.py (cfMesh writes no layer log), the manifest's layer_coverage_pct that the reviewer and the report read.
"""HOW MANY LAYERS DID EACH WALL FACE GET?

snappyHexMesh prints its layer coverage; cfMesh does not, so a cfMesh mesh shipped with no layer
figure and the reviewer could not judge the layers it asked for. This walks from every wall face
into the mesh. A cell counts as a layer cell while

  - it is flat against the wall (height under FLAT_RATIO of its wall face's width),
  - its far face lies parallel to the face it was entered through (|cos| over PARALLEL_COS), and
  - it is no more than GROWTH_MAX times as tall as the layer cell below it

- the shape an extruded prism stack has and a background cell does not. The last rule matters: on
a cfMesh mesh the first octree cell past the stack can itself read flat and parallel (be014's
5-layer stack is followed by a cell at 0.59 of the face width, 3.4 times the last layer's height),
and without it a mesh with ONE layer could read as two.

It is reported the way snappy reports layers: the share of the requested layer cells that exist
(coverage_pct), per wall patch, plus area shares, the mean count, how the counts are spread, and the
first-layer height and stack thickness. The REQUESTED count is the user's (the request's "5 prism
layers", requested_layers_for) - not only what the mesher was told: the e2e meshes asked cfMesh for
2 where the request said 5, and "2.0 of 2 layers, 100%" hid "2 of 5".

On the HOME-TURF lab (2026-10-05) it read cfMesh's internal meshes at 99.9% of the wall area with a
layer and 98-99.6% with both requested layers. Until 2026-10-17 it refused every mesh over 4M cells
(the 5.5M-cell Circle of Willis among them), so the biggest meshes shipped with no layer figure at
all; the parsing and the face geometry are now lean enough for CENSUS_MAX_CELLS.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from pathlib import Path

import numpy as np

logger = logging.getLogger(__name__)

#: a layer cell's height against the square root of its wall face's area
FLAT_RATIO = 0.6
#: |cos| between the far face and the wall face for the cell to be a layer
PARALLEL_COS = 0.8
#: a layer cell is at most this many times as tall as the layer cell below it: prism stacks grow
#: by their expansion ratio (1.1-1.5); the jump to the background cell is far larger
GROWTH_MAX = 2.0
#: meshes above this are not walked. RUN-18: a flow mesh is built to 20 M without asking, so the census reaches past
#: it - the memory guard below (CENSUS_BYTES_PER_CELL against CENSUS_MEMORY_SHARE of this process's memory) is what
#: stops a walk the machine cannot hold, and says so: about 10 GB at 20 M cells, inside the 32 GB mesh job's share
#: (12.8 GB) and a big machine's, not the 16 GB worker's (6.4 GB: there a 20 M mesh reads "not walked", RUN-17)
CENSUS_MAX_CELLS = 24_000_000
#: RUN-17: the census's working set per cell, read lean and walked a block at a time (1.93 GB at its peak on a
#: 4.36 M-cell cfMesh mesh, a read and one walk - 4.88 GB before; with margin)
CENSUS_BYTES_PER_CELL = 500
#: ...and the share of this process's memory it may hold (the 16 GB worker: about 12.8 M cells, past the 8 M limit)
CENSUS_MEMORY_SHARE = 0.4
#: the deepest stack walked, whatever was asked
MAX_STACK = 30
#: CFDREQ-14: a wall face has the layer asked when its first cell is at most this many times the first layer the
#: mesher was given (the same 1.5 the resolved-wall target reads the first cell by)
PLAN_FIRST_TOL = 1.5
#: CFDREQ-48 amended: a first cell within this band of the height ASKED is at the ask (the wall share the
#: first-layer and y+ rows judge a stack sized on each face by)
ASK_BAND = (0.7, 1.3)
#: CFDREQ-52: a wall face narrower than this share of the plain wall cell is a thin part's (or a curve's, an edge's)
FINER_THAN = 0.7
#: ...and a cell holds a first layer at most this share of its width (snappyHexMesh's cap, cfd_requirements
#: FIRST_CAP_REL): a face whose share is under the ask cannot hold the layer asked
LAYER_FIT_SHARE = 0.6

_ASCII = re.compile(rb"format\s+ascii\s*;")
_PARENS = bytes.maketrans(b"()", b"  ")


class NotMeasurable(ValueError):
    """The polyMesh cannot be walked: why, in a few words."""


def _body(path: Path) -> bytes:
    raw = path.read_bytes()
    if not _ASCII.search(raw[:4096]):
        raise NotMeasurable(f"{path.name} is not written in ascii")
    raw = re.sub(rb"/\*.*?\*/", b" ", raw[:200000], flags=re.S) + raw[200000:]
    i = raw.find(b"FoamFile")
    if i >= 0:
        raw = raw[raw.find(b"}", i) + 1:]
    return re.sub(rb"//[^\n]*", b" ", raw[:200000]) + raw[200000:]


def _list_start(t: bytes) -> tuple[int, int]:
    i = t.find(b"(")
    return int(t[:i].split()[-1]), i


def _numbers(t: bytes, dtype) -> np.ndarray:
    """Every number in the text, parsed in C (the parentheses read as spaces)."""
    return np.fromstring(t.translate(_PARENS), dtype=dtype, sep=" ")


def _lean(path: Path, dtype) -> np.ndarray:
    """RUN-17: an ascii list read in blocks of the file (engines/cfd_cell_measures._ascii_array): never the whole file
    and its copies in memory, never a Python object per number - the census read 3.76 GB on a 4.36 M-cell mesh."""
    from meshpipeline.engines.cfd_cell_measures import _ascii_array
    a = _ascii_array(path, dtype)
    if a is None:
        raise NotMeasurable(f"{path.name} is not written in ascii")
    return a


def _labels(path: Path) -> np.ndarray:
    return _lean(path, np.int32)


def _points(path: Path) -> np.ndarray:
    return _lean(path, np.float64).reshape(-1, 3)


def _faces(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """(offsets, vertex labels) of every face: face f is dat[offs[f]:offs[f+1]]."""
    with open(path, "rb") as fh:
        head = fh.read(4096)
    if b"faceCompactList" not in head:
        # RUN-17: the tokens read lean (int32) and walked without a Python list (cfd_cell_measures._faces_of_tokens)
        from meshpipeline.engines.cfd_cell_measures import _faces_of_tokens, _list_count
        n = _list_count(path)
        if n is None:
            raise NotMeasurable(f"{path.name} has no list")
        tok = _lean(path, np.int32)
        dat, _first, size = _faces_of_tokens(tok, int(n))
        del tok
        return np.concatenate([[0], np.cumsum(size.astype(np.int64))]), dat
    t = _body(path)
    if b"faceCompactList" in head:
        n_off, i = _list_start(t)
        j = t.find(b")", i)
        offs = _numbers(t[i + 1:j], np.int64)[:n_off]
        rest = t[j + 1:]
        n_dat, k = _list_start(rest)
        return offs, _numbers(rest[k + 1:rest.rfind(b")")], np.int64)[:n_dat]
    raise NotMeasurable(f"{path.name} could not be read")


def _boundary(path: Path) -> dict[str, tuple[int, int]]:
    t = _body(path).decode(errors="replace")
    out = {}
    for name, blk in re.findall(r"(\w[\w.:-]*)\s*\{([^}]*)\}", t):
        nf, sf = re.search(r"nFaces\s+(\d+)", blk), re.search(r"startFace\s+(\d+)", blk)
        if nf and sf:
            out[name] = (int(sf.group(1)), int(nf.group(1)))
    return out


class _Geometry:
    """Face centres and area vectors, worked out only for the faces asked about."""

    def __init__(self, P: np.ndarray, offs: np.ndarray, dat: np.ndarray) -> None:
        self.P, self.offs, self.dat = P, offs, dat

    def of(self, ids) -> tuple[np.ndarray, np.ndarray]:
        ids = np.asarray(ids, dtype=np.int64)
        fc = np.zeros((len(ids), 3))
        fa = np.zeros((len(ids), 3))
        sizes = self.offs[ids + 1] - self.offs[ids]
        for s in np.unique(sizes):
            rows = np.flatnonzero(sizes == s)
            pts = self.P[self.dat[self.offs[ids[rows]][:, None] + np.arange(s)[None, :]]]
            fc[rows] = pts.mean(axis=1)
            a = np.zeros((len(rows), 3))
            for k in range(1, int(s) - 1):
                a += 0.5 * np.cross(pts[:, k] - pts[:, 0], pts[:, k + 1] - pts[:, 0])
            fa[rows] = a
        return fc, fa


def _median(values: np.ndarray, weights: np.ndarray) -> float | None:
    if not len(values):
        return None
    order = np.argsort(values)
    c = np.cumsum(weights[order])
    return float(values[order][int(np.searchsorted(c, 0.5 * c[-1]))])


def _quantile(values: np.ndarray, weights: np.ndarray, q: float) -> float | None:
    if not len(values):
        return None
    order = np.argsort(values)
    c = np.cumsum(weights[order])
    return float(values[order][min(len(values) - 1, int(np.searchsorted(c, q * c[-1])))])


def _steps(values: np.ndarray, weights: np.ndarray, k: int) -> list:
    """The weighted quantiles of `values` at 0, 1/k, ..., 1 (k + 1 values), one sort; [] when empty."""
    if not len(values):
        return []
    order = np.argsort(values)
    c = np.cumsum(weights[order])
    at = np.minimum(len(values) - 1, np.searchsorted(c, np.linspace(0.0, 1.0, k + 1) * c[-1]))
    return [float(x) for x in values[order][at]]


#: RUN-17: cells stepped through at a time (a step's temporaries are about 2 kB a cell: ~130 MB a block)
WALK_BLOCK = 1 << 16


def _far_face(owner, cstart, cf_face, geo, cells, centres, n0, entered=None):
    """One step out from the wall: for each cell (entered through the face centred at `centres`, the wall's outward
    normal `n0`), its face farthest in from that face - (face, height, how parallel it is to the wall, its centre).
    With `entered` (the face ids walked in through), a layer cell's OPPOSITE face - the one face that shares no corner
    with the face entered (a prism's other triangle, a hexahedron's far quad) - is taken instead (OPPOSITE_FACE).
    RUN-17: WALK_BLOCK cells at a time (one step over 651 k wall faces held 2.2 GB of temporaries)."""
    if len(cells) <= WALK_BLOCK:
        return _far_face_block(owner, cstart, cf_face, geo, cells, centres, n0, entered)
    parts = [_far_face_block(owner, cstart, cf_face, geo, cells[i:i + WALK_BLOCK], centres[i:i + WALK_BLOCK],
                             n0[i:i + WALK_BLOCK], None if entered is None else entered[i:i + WALK_BLOCK])
             for i in range(0, len(cells), WALK_BLOCK)]
    return tuple(np.concatenate([p[k] for p in parts]) for k in range(4))


#: THE STACK WALKED THROUGH ITS OWN CELLS (16 Dec): the step out of a cell of at most OPPOSITE_MAX_FACES faces, each of at
#: most OPPOSITE_MAX_CORNERS corners, goes through the one face that shares no corner with the face it came in by - not the
#: face whose centre stands farthest from it. On a tall prism leaning off its face the farthest centre can be a side
#: face, and the walk left the stack there: the wing's 36 trailing-edge corner faces read 5-7 of 8 layers on v2412
#: with all 8 prisms standing on each (16 Dec, lab)
OPPOSITE_FACE = True
OPPOSITE_MAX_FACES, OPPOSITE_MAX_CORNERS = 6, 4
#: ...and a triangular prism left through its other triangle is a layer cell however tall against its wall face's width
#: and however its top leans (FLAT_RATIO and PARALLEL_COS are for cells of the fill): the missile's nose cone, v2412
#: 16 Dec - 2,958 faces 0.45-0.64 mm wide under a 1.6 mm stack read 1-4 of 5 layers with all 5 prisms on each; 7 more
#: at the cone-body kink stopped on a leaning top
PRISM_ANY_HEIGHT = True


def _opposite(geo, faces: np.ndarray, valid: np.ndarray, entered: np.ndarray) -> np.ndarray:
    """Per row, the slot of the one valid face sharing no corner with `entered` (rows with any other count: -1). Only
    rows of at most OPPOSITE_MAX_FACES faces of at most OPPOSITE_MAX_CORNERS corners are looked at."""
    n, kmax = faces.shape
    out = np.full(n, -1, dtype=np.int64)
    if kmax > OPPOSITE_MAX_FACES:
        return out
    k = OPPOSITE_MAX_CORNERS
    sz = (geo.offs[faces + 1] - geo.offs[faces]) * valid
    se = geo.offs[entered + 1] - geo.offs[entered]
    rows = np.flatnonzero((sz.max(axis=1) <= k) & (se <= k))
    if not len(rows):
        return out
    f, e, v = faces[rows], entered[rows], valid[rows]
    ar = np.arange(k)
    cf = np.where(ar[None, None, :] < sz[rows][:, :, None],
                  geo.dat[np.minimum(geo.offs[f][:, :, None] + ar, len(geo.dat) - 1)], -1)
    ce = np.where(ar[None, :] < se[rows][:, None], geo.dat[np.minimum(geo.offs[e][:, None] + ar, len(geo.dat) - 1)], -2)
    shared = (cf[:, :, :, None] == ce[:, None, None, :]).any(axis=(2, 3))
    free = v & ~shared & (f != e[:, None])
    one = free.sum(axis=1) == 1
    out[rows[one]] = np.argmax(free[one], axis=1)
    return out


def _far_face_block(owner, cstart, cf_face, geo, cells, centres, n0, entered=None):
    cnt = cstart[cells + 1] - cstart[cells]
    kmax = int(cnt.max())
    slot = cstart[cells][:, None] + np.arange(kmax)[None, :]
    valid = np.arange(kmax)[None, :] < cnt[:, None]
    faces = cf_face[np.minimum(slot, len(cf_face) - 1)]
    uniq, inv = np.unique(faces, return_inverse=True)
    inv = inv.reshape(faces.shape)
    ufc, ufa = geo.of(uniq)
    d = np.einsum("ijk,ik->ij", ufc[inv] - centres[:, None, :], -n0)
    d = np.where(valid, d, -np.inf)
    j = np.argmax(d, axis=1)
    if OPPOSITE_FACE and entered is not None:
        opp = _opposite(geo, faces, valid, np.asarray(entered, dtype=np.int64))
        j = np.where(opp >= 0, opp, j)
    rows = np.arange(len(cells))
    nj = ufa[inv[rows, j]]
    nj = nj / np.maximum(np.linalg.norm(nj, axis=1), 1e-300)[:, None]
    par = np.abs((nj * n0).sum(axis=1))
    return faces[rows, j], d[rows, j], par, ufc[inv[rows, j]]


#: LAD-cfd-tmp11 (placeholder id): A WALL-FUNCTION STACK IS JUDGED BY y+ ON WALL AREA. The ranges of the first cell
#: centre's y+: resolved under Y_PLUS_RESOLVED_MAX, the buffer layer up to WALL_FUNCTIONS_FLOOR, the wall-function band
#: up to WALL_FUNCTIONS_CEIL, over it past that. WALL_FUNCTIONS_FLOOR is cfd_requirements.WALL_FUNCTIONS_FLOOR once
#: that constant lands; until then this one
RULE_Y_PLUS_AREA = "LAD-cfd-tmp11"
Y_PLUS_RESOLVED_MAX = 5.0
WALL_FUNCTIONS_FLOOR = 27.0
WALL_FUNCTIONS_CEIL = 300.0


def wall_functions_floor() -> float:
    """The y+ where the wall-function band starts: cfd_requirements' own constant when it has one, else ours."""
    from meshpipeline.engines import cfd_requirements as CR
    return float(getattr(CR, "WALL_FUNCTIONS_FLOOR", WALL_FUNCTIONS_FLOOR))


def y_plus_area(yp, area) -> dict:
    """LAD-cfd-tmp11: {resolved, buffer, band, over} - the share of `area` whose y+ `yp` is in each range - and the
    area median ("median"). {} with no area."""
    yp = np.asarray(yp, float)
    area = np.asarray(area, float)
    tot = float(area.sum())
    if tot <= 0 or not len(yp):
        return {}
    lo = wall_functions_floor()
    cuts = {"resolved": yp < Y_PLUS_RESOLVED_MAX, "buffer": (yp >= Y_PLUS_RESOLVED_MAX) & (yp < lo),
            "band": (yp >= lo) & (yp <= WALL_FUNCTIONS_CEIL), "over": yp > WALL_FUNCTIONS_CEIL}
    out = {k: round(float(area[m].sum() / tot), 4) for k, m in cuts.items()}
    out["median"] = round(float(_median(yp, area) or 0.0), 2)
    return out


def y_plus_figures(per: dict) -> dict:
    """LAD-cfd-tmp11: the y+ ranges by wall area over every wall patch of census() (run with visc_m), with the floor
    used and the rule. {} when census() measured no y+."""
    rows = [v for v in (per or {}).values() if isinstance(v, dict) and v.get("y_plus_area") and v.get("area_m2")]
    area = sum(float(v["area_m2"]) for v in rows)
    if not rows or area <= 0:
        return {}
    out: dict[str, float | str] = {
        k: round(sum(float(v["y_plus_area"].get(k) or 0.0) * float(v["area_m2"]) for v in rows) / area, 4)
        for k in ("resolved", "buffer", "band", "over")}
    out["median"] = round(sum(float(v["y_plus_area"].get("median") or 0.0) * float(v["area_m2"]) for v in rows)
                          / area, 2)
    out.update(floor=wall_functions_floor(), ceiling=WALL_FUNCTIONS_CEIL, resolved_max=Y_PLUS_RESOLVED_MAX,
               rule=RULE_Y_PLUS_AREA)
    return out


#: LAD-cfd-tmp11: under this share of the wall in the wall-function band, the result says so and advises an all-y+
#: wall treatment (never a refusal: a solver runs the mesh)
Y_PLUS_BAND_SAY_BELOW = 0.9
ALL_Y_PLUS_ADVICE = ("use an all-y+ wall treatment (for example a Spalding-type wall function) rather than standard "
                     "wall functions")


def y_plus_words(fig: dict) -> str:
    """LAD-cfd-tmp11: the plain sentence for the y+ figures of a wall-function stack ("" when the band holds enough
    of the wall)."""
    if not fig or float(fig.get("band") or 0.0) >= Y_PLUS_BAND_SAY_BELOW:
        return ""
    lo = float(fig.get("floor") or WALL_FUNCTIONS_FLOOR)
    under = float(fig.get("buffer") or 0.0) + float(fig.get("resolved") or 0.0)
    said = (f"The first cell is in the wall-function range (y+ {lo:g} to {WALL_FUNCTIONS_CEIL:g}) on "
            f"{100 * float(fig.get('band') or 0.0):.0f}% of the wall")
    if under > 0:
        said += (f"; on {100 * under:.0f}% it sits lower (y+ under {lo:g}), where the wall cells must be fine to follow "
                 "the shape")
    if float(fig.get("over") or 0.0) > 0:
        said += f"; on {100 * float(fig['over']):.0f}% it is higher (y+ over {WALL_FUNCTIONS_CEIL:g})"
    return said + f". For this mesh, {ALL_Y_PLUS_ADVICE}."


#: LAD-cfd-tmp38, THE LAYERS ARE COUNTED FROM THE EXTRUSION'S OWN RECORD WHERE THERE IS ONE: a mesher that extrudes its
#: layers itself (the hex core's prism_layers.write_polymesh) writes which cells they are beside the polyMesh, with a few
#: of them by the mean of their corners. When every one of those matches this mesh (within LAYER_CELLS_TOL of its span),
#: a cell counts as a layer cell exactly when the record says so: the shape tests read a layer cell taller than
#: FLAT_RATIO of its wall face's width (a stack kept whole on a small face) as "no layer". With no record, or one that
#: does not match (another mesher's mesh in the same folder, a mesh renumbered since), the shape tests as before
LAYER_CELLS_FILE = "layerCells.json"
LAYER_CELLS_TOL = 1e-7


def extruded_layer_cells(polymesh, geo, cstart, cf_face) -> tuple[int, int] | None:
    """LAD-cfd-tmp38: (first cell, count) of the extrusion's layer cells when its record (LAYER_CELLS_FILE) fits this
    mesh - every sampled cell's corners' mean where the record has it - else None."""
    import json
    p = Path(polymesh) / LAYER_CELLS_FILE
    try:
        r = json.loads(p.read_text())
        first, count = int(r["first"]), int(r["count"])
        samples = {int(k): np.asarray(v, float) for k, v in (r.get("samples") or {}).items()}
    except (OSError, ValueError, KeyError, TypeError):
        return None
    n_cells = len(cstart) - 1
    if count <= 0 or first < 0 or first + count > n_cells or not samples:
        return None
    span = float(np.ptp(geo.P, axis=0).max()) if len(geo.P) else 0.0
    for c, want in samples.items():
        if not first <= c < first + count:
            return None
        faces = cf_face[cstart[c]:cstart[c + 1]]
        pts = np.unique(np.concatenate([geo.dat[geo.offs[f]:geo.offs[f + 1]] for f in faces])) if len(faces) else []
        if not len(pts) or np.abs(geo.P[pts].mean(axis=0) - want).max() > LAYER_CELLS_TOL * max(span, 1e-300):
            return None
    return first, count


def census(polymesh, n_layers: int, patches, planned_first_m: float | None = None, *,
           plain_cell_m: float | None = None, wall_cell_m: float | None = None,
           visc_m: float | None = None, per_face: dict | None = None) -> tuple[dict, str]:
    """(per-patch figures, "") - or ({}, why) when the mesh cannot be measured. Figures per named
    wall patch: faces, area_m2, area_with_any_layer, area_with_full_layers, mean_layers (each face
    capped at `n_layers`), mean_layers_found (uncapped), coverage_pct, layers_by_area {count: area
    share}, first_layer_m and stack_m (area-weighted medians over the faces with a layer), growth
    (median ratio of the second layer's height to the first's), and the wall's FIRST CELL on every
    face, layer or not (first_cell_m; first_cell_p10_m and first_cell_p90_m).

    BY HEIGHT (CFDREQ-14): with `planned_first_m` (the first layer the mesher was given) a layer counts only
    where the wall's first cell is at most PLAN_FIRST_TOL times that height: area_at_plan (share of the wall
    with such a layer), coverage_at_plan_pct (the layer cells asked that stand on such a first layer) and
    first_vs_plan (the median first cell over the plan). Counted by shape alone, a cfMesh mesh asked a
    0.021 mm first layer under 5.9 mm cells read "layers on 54% of the wall" where its first cell was
    3.2 mm (static_mixer_004, resolved wall): a stack 150 times the height asked is not the layer asked.

    A STACK SIZED ON EACH FACE (CFDREQ-33): with `plain_cell_m` (the plain wall cell of a relative snappyHexMesh
    stack, planned_plain_cell_of) a face k levels finer than that cell (its width, to the nearest level) was planned
    a first layer 2^k times thinner, and is judged against that: the first cell 4 times thinner on a face 4 times
    finer is the plan, not a miss.

    RESULT-9: `per_face`, a dict, is filled with each measured set's own faces: {name: {"ids": the global face ids in
    the order walked, "count": the layers found on each (uncapped), "stack": their height together, "growth": the
    second layer's height over the first's}} - for the view that colours the walls and its plots."""
    if n_layers <= 0:
        return {}, "no layers were asked for"
    mesh, why = _read_mesh(polymesh)
    if mesh is None:
        return {}, why
    owner, neigh, geo, bnd, cstart, cf_face, nI = mesh
    depth = min(MAX_STACK, int(n_layers) + 2)
    # LAD-cfd-tmp38: the extrusion's own record of its layer cells, when it fits this mesh (else the shape tests)
    rng = extruded_layer_cells(polymesh, geo, cstart, cf_face)
    res = {}
    # CFDREQ-new11: the first layer's height over the whole wall (every patch pooled), for its median and spread
    pool_h, pool_a, pool_total = [], [], 0.0
    # CFDREQ-65: `patches` may name sets of wall faces instead ({name: global face ids}, a picked place's faces)
    sets = patches if isinstance(patches, Mapping) else None
    for name in patches:
        if sets is not None:
            wall = np.asarray(sets[name], dtype=np.int64).reshape(-1)
            nf = int(len(wall))
        elif name not in bnd:
            continue
        else:
            s0, nf = bnd[name]
            wall = np.arange(s0, s0 + nf)
        if nf == 0:
            continue
        wc, wa = geo.of(wall)
        A = np.linalg.norm(wa, axis=1)
        n0 = wa / np.maximum(A, 1e-300)[:, None]             # out of the domain
        width = np.sqrt(A)
        count = np.zeros(nf, dtype=np.int64)
        heights = np.zeros((nf, depth))
        first_cell = np.zeros(nf)                             # the wall's own first cell, layer or not
        first_par = np.zeros(nf)                              # how parallel its far face is to the wall
        cur_cell = owner[wall].copy()
        cur_f = wall.astype(np.int64).copy()                  # the face entered through
        cur_c = wc.copy()                                     # centre of the face entered through
        prev_h = np.full(nf, np.inf)
        alive = np.ones(nf, dtype=bool)
        first_far = np.full(nf, -1, dtype=np.int64)          # the first cell's far face (CFDREQ-24)
        first_far_c = np.zeros((nf, 3))
        top_jump = np.full(nf, np.nan)                        # CFDREQ-910: the cell over the stack / its last layer
        for step in range(depth):
            if not alive.any():
                break
            idx = np.flatnonzero(alive)
            best_f, h, par, far_c = _far_face(owner, cstart, cf_face, geo, cur_cell[idx], cur_c[idx], n0[idx],
                                              cur_f[idx])
            rows = np.arange(len(idx))
            if step == 0:
                first_cell[idx] = np.maximum(h, 0.0)
                first_par[idx] = par
                first_far[idx], first_far_c[idx] = best_f, far_c
            if rng is not None:
                # LAD-cfd-tmp38: a cell the extrusion made is a layer cell, however tall against its face; no other is
                c_now = cur_cell[idx]
                layer = (h > 0) & (c_now >= rng[0]) & (c_now < rng[0] + rng[1])
            else:
                # A PRISM WALKED TRIANGLE TO TRIANGLE IS A LAYER CELL however tall against its wall face, and however its
                # top leans where the wall bends (PRISM_ANY_HEIGHT):
                # no fill makes triangular prisms, only the extrusion does
                c_now = cur_cell[idx]
                prism = PRISM_ANY_HEIGHT & ((cstart[c_now + 1] - cstart[c_now]) == 5) & (best_f != cur_f[idx]) \
                    & ((geo.offs[cur_f[idx] + 1] - geo.offs[cur_f[idx]]) == 3) \
                    & ((geo.offs[best_f + 1] - geo.offs[best_f]) == 3)
                layer = ((h > 0) & (((h < FLAT_RATIO * width[idx]) & (par > PARALLEL_COS)) | prism)
                         & (h <= GROWTH_MAX * prev_h[idx]))
            # CFDREQ-910: a whole stack (every layer asked) ends where the walk meets a cell that is no layer: its height
            # over the last layer's is the jump the fill starts with
            top = ~layer & (h > 0) & (count[idx] >= n_layers) & np.isfinite(prev_h[idx])
            top_jump[idx[top]] = h[top] / np.maximum(prev_h[idx[top]], 1e-300)
            hit = idx[layer]
            count[hit] += 1
            heights[hit, step] = h[layer]
            prev_h[hit] = h[layer]
            go = layer & (best_f < nI)
            alive[idx[~go]] = False
            nxt = idx[go]
            bf = best_f[go]
            o, nb = owner[bf], neigh[bf]
            cur_cell[nxt] = np.where(o == cur_cell[nxt], nb, o)
            cur_f[nxt] = bf
            cur_c[nxt] = far_c[rows[go]]
        capped = np.minimum(count, n_layers)
        if per_face is not None:
            # (the whole stack's height, and the second layer's over the first's: NaN where there is none)
            with np.errstate(divide="ignore", invalid="ignore"):
                per_face[name] = {"ids": np.asarray(wall, dtype=np.int64), "count": count.copy(),
                                  "stack": np.where(count >= 1, heights.sum(axis=1), np.nan),
                                  "growth": np.where(count >= 2, heights[:, 1] / heights[:, 0], np.nan)}
        total = float(A.sum())
        with_any = count >= 1
        two = count >= 2
        pool_h.append(heights[with_any, 0])
        pool_a.append(A[with_any])
        pool_total += total
        spread = {int(k): round(float(A[count == k].sum() / total), 4)
                  for k in range(0, int(count.max()) + 1) if (count == k).any()}
        res[name] = {
            "faces": int(nf), "area_m2": total,
            "area_with_any_layer": round(float(A[with_any].sum() / total), 4),
            "area_with_full_layers": round(float(A[count >= n_layers].sum() / total), 4),
            "mean_layers": round(float((capped * A).sum() / total), 3),
            "mean_layers_found": round(float((count * A).sum() / total), 3),
            "coverage_pct": round(float(100.0 * capped.sum() / (n_layers * nf)), 2),
            "layers_by_area": spread,
            "first_layer_m": _median(heights[with_any, 0], A[with_any]),
            "stack_m": _median(heights[with_any].sum(axis=1), A[with_any]),
            # LAD-cfd-tmp40: the whole stack's height over EVERY face (none: 0), by area - its 5%-steps (built_layers)
            "stack_all_q_m": _steps(heights.sum(axis=1), A, 20),
            "growth": _median(heights[two, 1] / np.maximum(heights[two, 0], 1e-300), A[two]),
            "first_cell_m": _median(first_cell, A),
            "first_cell_p10_m": _quantile(first_cell, A, 0.10),
            "first_cell_p90_m": _quantile(first_cell, A, 0.90),
            # LAD-cfd-tmp38: how a cell was told to be a layer cell - the extrusion's own record, or its shape
            "layer_count_basis": "extrusion" if rng is not None else "shape",
        }
        if visc_m and visc_m > 0.0:
            # LAD-cfd-tmp11: y+ at each wall face's first cell centre, its wall AREA in each range
            res[name]["y_plus_area"] = y_plus_area(0.5 * first_cell / float(visc_m), A)
        tj = np.isfinite(top_jump)
        if tj.any():
            res[name].update({"core_jump_area": round(float(A[tj].sum() / total), 4),
                              "core_jump_median": round(float(_median(top_jump[tj], A[tj]) or 0.0), 2),
                              "core_jump_p95": round(float(_quantile(top_jump[tj], A[tj], 0.95) or 0.0), 2),
                              "core_jump_max": round(float(top_jump[tj].max()), 2)})
        if planned_first_m and planned_first_m > 0.0:
            plan = np.full(nf, float(planned_first_m))
            if plain_cell_m and plain_cell_m > 0.0:
                finer = np.clip(np.round(np.log2(float(plain_cell_m) / np.maximum(width, 1e-300))), 0, None)
                plan = plan / 2.0 ** finer
            tall_ok = first_cell <= PLAN_FIRST_TOL * plan
            # CFDREQ-21: ONE LAYER AT THE HEIGHT ASKED IS TOLD BY ITS HEIGHT. A wall-function layer is built about
            # half the wall cell high (cfMesh's whole stack; snappyHexMesh's cap 0.6): past FLAT_RATIO of a face's
            # width on faces narrower than the cell, so the shape test read a single full layer as 0-3% of the wall
            # while its first cell sat at y+ 41-63 (yplab_14f21bdd). With a plan, a first cell at the planned height,
            # its far face parallel to the wall and no taller than the face is wide, is that layer
            one = (first_cell > 0) & (first_par > PARALLEL_COS) & (first_cell < width) & tall_ok
            at_plan = (with_any | one) & tall_ok
            capped_p = np.minimum(np.where(one & (count == 0), 1, count), n_layers)
            med = _median(first_cell, A)
            # CFDREQ-24: A FIRST CELL AT THE PLANNED HEIGHT, AND THE CELL ABOVE IT. A wall-function layer as tall as
            # its wall faces are wide fails both shape tests, so a 1.92 mm layer built exactly at plan read "layers
            # on 0% of the wall" (yplab_e11_7821cb5b, three snappyHexMesh parts) - and hid what was wrong there: the
            # cells above it were 0.35 mm, a jump of five times going away from the wall. With a plan, every face
            # whose first cell is at the planned height (within PLAN_FIRST_TOL either way, its far face parallel) is
            # read with the cell next out: under a cell more than GROWTH_MAX times thinner it stands under a jump
            at_height = ((first_cell > 0) & (first_par > PARALLEL_COS) & tall_ok
                         & (first_cell >= plan / PLAN_FIRST_TOL))
            ratio = np.full(nf, np.nan)
            look = np.flatnonzero((at_height | at_plan) & (first_far >= 0) & (first_far < nI))
            if len(look):
                bf = first_far[look]
                o, nb = owner[bf], neigh[bf]
                beyond = np.where(o == owner[wall][look], nb, o)
                _f, h2, _p, _c = _far_face(owner, cstart, cf_face, geo, beyond, first_far_c[look], n0[look])
                ratio[look] = np.maximum(h2, 0.0) / np.maximum(first_cell[look], 1e-300)
            # CFDREQ-52: A CELL SMALLER THAN THE ASK BECAUSE THE PART IS THIN THERE - a face too narrow to hold the
            # first layer asked (LAYER_FIT_SHARE of it under the ask), finer than the plain wall cell, its first cell
            # under the ask: no layer is possible or needed there, and
            # where such a cell sits on the wall with no layer the next cell out is its like (1:1), never a jump
            # (`wall_cell_m`, the plain wall cell the plan sized: a face finer than FINER_THAN of it is a thin part's,
            # curve's or edge's; a plain face whose own cell is under the ask is the plan's miss, said apart)
            ask = float(planned_first_m)
            under = (first_cell > 0) & (first_cell < ASK_BAND[0] * ask) & (width * LAYER_FIT_SHARE <= ask)
            wcell = float(wall_cell_m or plain_cell_m or 0.0)
            finer_face = width < FINER_THAN * wcell if wcell > 0.0 else np.ones(nf, dtype=bool)
            small = under & finer_face
            plain_small = under & ~finer_face
            jump = (at_height | at_plan) & np.isfinite(ratio) & (ratio < 1.0 / GROWTH_MAX) & ~small
            # the share: CFDREQ-21's layers at plan, and a first cell at the planned height taller than its faces are
            # wide - each only where no jump sits above it. CFDREQ-24: a layer at plan under a cell more than
            # GROWTH_MAX times thinner is not the wall-function cell, whatever its shape (yplab_wf_0e83ed87: a part
            # read the y+ met with 71% of its wall under a 3.3x jump); the jump is said, never counted as the layer
            y_share = (at_height | at_plan) & ~jump
            seen = np.isfinite(ratio) & (at_height | at_plan)
            # CFDREQ-48 amended: THE SHARE OF THE WALL AT THE FIRST LAYER ASKED - each face's first cell against the height
            # asked itself (ASK_BAND), never against a face's own thinner plan; and, on a stack sized on each face, the
            # plain faces and the finer ones (curves, edges, thin parts) apart, with their first cell over the ask
            at_ask = (first_cell >= ASK_BAND[0] * ask) & (first_cell <= ASK_BAND[1] * ask)
            res[name]["area_at_ask"] = round(float(A[at_ask].sum() / total), 4)
            # CFDREQ-52: the wall TREATED for a first-cell ask - at the height asked (a layer or a plain cell of that
            # height) or smaller than the ask because the part is thin there; the real misses are a first cell
            # thicker than the ask, and one thinner than it on a face wider than the ask (a collapsed stack, a cut cell)
            big = first_cell > ASK_BAND[1] * ask
            squashed = (first_cell > 0) & (first_cell < ASK_BAND[0] * ask) & ~under
            res[name]["area_treated"] = round(float(A[at_ask | small].sum() / total), 4)
            res[name]["small_cells_area"] = round(float(A[small].sum() / total), 4)
            res[name]["small_first_vs_ask"] = (round(float(_median(first_cell[small], A[small]) or 0.0) / ask, 3)
                                               if small.any() else None)
            res[name]["miss_thick_area"] = round(float(A[big].sum() / total), 4)
            res[name]["miss_thin_area"] = round(float(A[squashed].sum() / total), 4)
            res[name]["miss_plain_small_area"] = round(float(A[plain_small].sum() / total), 4)
            # CFDREQ-50: THE REST OF THE WALL, BY ITS OWN FIRST CELL - the share whose first cell is thinner than the ask
            # band and the share thicker, each with its median over the ask (the y+ row says what y+ they see)
            for tag, msk in (("under", (first_cell > 0) & (first_cell < ASK_BAND[0] * ask)),
                             ("over", first_cell > ASK_BAND[1] * ask)):
                res[name][f"{tag}_ask_area"] = round(float(A[msk].sum() / total), 4)
                res[name][f"{tag}_first_vs_ask"] = (round(float(_median(first_cell[msk], A[msk]) or 0.0) / ask, 3)
                                                    if msk.any() else None)
            if plain_cell_m:
                res[name]["planned_plain_cell_m"] = float(plain_cell_m)
                fin = finer >= 1
                for tag, msk in (("plain", ~fin), ("finer", fin)):
                    res[name][f"{tag}_area"] = round(float(A[msk].sum() / total), 4)
                    res[name][f"{tag}_first_vs_ask"] = (round(float(_median(first_cell[msk], A[msk]) or 0.0) / ask, 3)
                                                        if msk.any() else None)
            res[name].update({
                "planned_first_m": float(planned_first_m),
                "area_at_plan": round(float(A[at_plan].sum() / total), 4),
                # CFDREQ-905 (placeholder id): the wall area with every planned layer on a first cell at the plan
                "area_full_at_plan": round(float(A[at_plan & (capped_p >= n_layers)].sum() / total), 4),
                "coverage_at_plan_pct": round(float(100.0 * capped_p[at_plan].sum() / (n_layers * nf)), 2),
                "first_vs_plan": (None if med is None else round(float(med) / float(planned_first_m), 2)
                                  if not plain_cell_m else round(float(_median(first_cell / plan, A) or 0.0), 2)),
                "area_first_at_plan": round(float(A[y_share].sum() / total), 4),
                "area_under_jump": round(float(A[jump].sum() / total), 4),
                "next_over_first": (round(nof, 3) if (nof := _median(ratio[seen], A[seen])) is not None else None),
            })
    if res:
        # CFDREQ-new11: THE FIRST LAYER AS BUILT, OVER THE WHOLE WALL - the height of the first layer cell on every
        # wall face that has a layer (area-weighted median, 10th and 90th percentile) and the share of the wall with
        # one. The same record on every patch's entry (one wall, however many patches name it)
        h_all = np.concatenate(pool_h) if pool_h else np.zeros(0)
        a_all = np.concatenate(pool_a) if pool_a else np.zeros(0)
        spread = {"median_m": _median(h_all, a_all), "p10_m": _quantile(h_all, a_all, 0.10),
                  "p90_m": _quantile(h_all, a_all, 0.90),
                  "area_pct": round(float(100.0 * a_all.sum() / pool_total), 2) if pool_total > 0 else 0.0}
        for v in res.values():
            v[WALL_FIRST_LAYER] = spread
    return res, ""


#: CFDREQ-new11: the key of census()'s whole-wall first-layer record (on every patch's entry)
WALL_FIRST_LAYER = "wall_first_layer"


def first_layer_quality(per: dict) -> dict:
    """CFDREQ-new11: the quality record's keys for the first layer as built over the whole wall (census()'s
    WALL_FIRST_LAYER): layer_first_layer_m (median), layer_first_layer_p10_m, layer_first_layer_p90_m and
    layer_first_layer_area_pct (the share of the wall with a layer). {} when census() measured no wall."""
    rec = next((v.get(WALL_FIRST_LAYER) for v in (per or {}).values()
                if isinstance(v, dict) and isinstance(v.get(WALL_FIRST_LAYER), dict)), None)
    if not rec:
        return {}
    out = {"layer_first_layer_area_pct": rec.get("area_pct")}
    for k, key in (("median_m", "layer_first_layer_m"), ("p10_m", "layer_first_layer_p10_m"),
                   ("p90_m", "layer_first_layer_p90_m")):
        if rec.get(k) is not None:
            out[key] = rec[k]
    return out


def _read_mesh(polymesh) -> tuple[tuple | None, str]:
    """The polyMesh read for a walk out from the wall: ((owner, neighbour, geometry, boundary, cell -> face
    starts, the faces in cell order, internal face count), "") - or (None, why) when it cannot be read."""
    pm = Path(polymesh)
    try:
        owner = _labels(pm / "owner")
        n_cells = int(owner.max()) + 1 if len(owner) else 0
        if n_cells > CENSUS_MAX_CELLS:
            return None, f"{n_cells:,} cells, above the census limit of {CENSUS_MAX_CELLS:,}"
        # RUN-17: the walk's working set against this process's memory - on the 16 GB worker the census of a big mesh
        # must not be what kills it (measured: 1.93 GB at its peak on a 4.36 M-cell cfMesh mesh, a read and one walk)
        from meshpipeline.engines.cfd_cell_measures import _limit_bytes
        need, have = CENSUS_BYTES_PER_CELL * n_cells, _limit_bytes()
        if need > CENSUS_MEMORY_SHARE * have:
            return None, (f"not walked: a mesh of {n_cells:,} cells needs about {need / 2**30:.1f} GB to walk, more "
                          f"than {CENSUS_MEMORY_SHARE:.0%} of the {have / 2**30:.0f} GB here (RUN-17)")
        neigh = _labels(pm / "neighbour")
        P = _points(pm / "points")
        offs, dat = _faces(pm / "faces")
        bnd = _boundary(pm / "boundary")
    except NotMeasurable as exc:
        return None, str(exc)
    except (OSError, ValueError, IndexError) as exc:
        return None, f"the polyMesh could not be read ({type(exc).__name__})"
    geo = _Geometry(P, offs, dat)
    # cfMesh writes a neighbour entry (-1) for every boundary face too: the internal faces are the
    # ones before the first patch, never the length of that list
    starts = [s for s, n in bnd.values() if n > 0]
    if starts and len(neigh) > min(starts):
        neigh = neigh[:min(starts)]
    nF, nI = len(offs) - 1, len(neigh)
    n_cells = max(n_cells, int(neigh.max()) + 1 if nI else 0)
    cf_cell = np.concatenate([owner, neigh])
    cf_face = np.concatenate([np.arange(nF, dtype=np.int32), np.arange(nI, dtype=np.int32)])
    order = np.argsort(cf_cell, kind="stable")
    cf_cell, cf_face = cf_cell[order], cf_face[order]
    del order
    cstart = np.searchsorted(cf_cell, np.arange(n_cells + 1))
    del cf_cell
    return (owner, neigh, geo, bnd, cstart, cf_face, nI), ""


#: CFDREQ-22: the most cells a walk across a boundary layer counts (well past the 10 a resolved one is planned with)
BL_WALK_MAX = 40


def bl_cells(polymesh, patches, delta_m: float, *, met_at: float) -> tuple[dict, str]:
    """CFDREQ-22: THE CELLS ACROSS A BOUNDARY LAYER, COUNTED ON THE BUILT MESH. From every face of the wall
    `patches`, cell after cell straight out (each cell's far face along the wall's normal, the walk census() makes
    up a layer stack) - layer cells and core cells alike - the whole cells under `delta_m` and the share of the one
    its edge cuts; a walk that meets another boundary first counts what it crossed. Summed over the patches by area:
    ({"bl_delta_m", "bl_cells_median", "bl_cells_p10", "bl_area_met_pct" (the share of the wall with at least
    `met_at` cells across), "bl_faces"}, "") - or ({}, why) when the mesh cannot be read or has no such wall."""
    delta = float(delta_m)
    if not delta > 0.0:
        return {}, "no boundary layer thickness"
    mesh, why = _read_mesh(polymesh)
    if mesh is None:
        return {}, why
    owner, neigh, geo, bnd, cstart, cf_face, nI = mesh
    ks, As = [], []
    for name in patches:
        if name not in bnd or bnd[name][1] == 0:
            continue
        s0, nf = bnd[name]
        wall = np.arange(s0, s0 + nf)
        wc, wa = geo.of(wall)
        A = np.linalg.norm(wa, axis=1)
        n0 = wa / np.maximum(A, 1e-300)[:, None]             # out of the domain
        k, z = np.zeros(nf), np.zeros(nf)
        cur_cell, cur_c = owner[wall].copy(), wc.copy()
        alive = np.ones(nf, dtype=bool)
        for _ in range(BL_WALK_MAX):
            if not alive.any():
                break
            idx = np.flatnonzero(alive)
            # RUN-17: the same step as the census's own (_far_face), a block of cells at a time
            best_f, h, _par, far_c = _far_face(owner, cstart, cf_face, geo, cur_cell[idx], cur_c[idx], n0[idx])
            step = h > 0
            reach = step & (z[idx] + h >= delta)
            k[idx] += np.where(reach, (delta - z[idx]) / np.maximum(h, 1e-300), np.where(step, 1.0, 0.0))
            z[idx] += np.where(step, h, 0.0)
            go = step & ~reach & (best_f < nI)
            alive[idx[~go]] = False
            nxt, bf = idx[go], best_f[go]
            o, nb = owner[bf], neigh[bf]
            cur_cell[nxt] = np.where(o == cur_cell[nxt], nb, o)
            cur_c[nxt] = far_c[go]
        ks.append(k)
        As.append(A)
    if not ks:
        return {}, "no wall faces"
    k, A = np.concatenate(ks), np.concatenate(As)
    total = float(A.sum()) or 1.0
    return {"bl_delta_m": delta, "bl_cells_median": round(float(_median(k, A) or 0.0), 2),
            "bl_cells_p10": round(float(_quantile(k, A, 0.10) or 0.0), 2),
            "bl_area_met_pct": round(float(100.0 * A[k >= float(met_at)].sum() / total), 2),
            "bl_faces": int(len(k))}, ""


#: where each mesher's case carries the first layer height it was given, and the key (CFDREQ-6's reading too)
PLANNED_FIRST_IN = (("system/snappyHexMeshDict", "firstLayerThickness"), ("system/meshDict", "maxFirstLayerThickness"))


#: CFDREQ-33: the comment a relative snappyHexMesh stack sized on the plain wall cell carries in its dictionary
#: (cfd_requirements writes it): "/* plainWallCell <metres>; */" - the cell its firstLayerThickness is a share of
PLAIN_CELL_KEY = "plainWallCell"


def planned_plain_cell_of(workspace) -> float | None:
    """CFDREQ-33: the plain wall cell (metres) a relative snappyHexMesh stack was sized on, or None (an absolute
    stack, another mesher, or a relative stack the plan did not size on a height)."""
    try:
        text = (Path(workspace) / "system" / "snappyHexMeshDict").read_text(errors="replace")
    except OSError:
        return None
    if not re.search(r"relativeSizes\s+(true|on|yes)\s*;", text):
        return None
    m = re.search(rf"\b{PLAIN_CELL_KEY}\s+([-+\d.eE]+)\s*;", text)
    try:
        v = float(m.group(1)) if m else 0.0
    except ValueError:
        return None
    return v if v > 0.0 else None


def plain_wall_cell_of(workspace) -> float | None:
    """CFDREQ-52: the plain wall cell (metres) the plan sized the wall on - a relative stack's (planned_plain_cell_of),
    else the thin-body plan's record (both engines), else snappyHexMesh's relativeOnRetry note; None unknown."""
    got = planned_plain_cell_of(workspace)
    if got:
        return got
    import json as _json
    try:
        rec = _json.loads((Path(workspace) / "thin_regions.json").read_text())
        v = float(rec.get("wall_cell_m") or 0.0) if isinstance(rec, dict) else 0.0
        if v > 0.0:
            return v
    except (OSError, ValueError, TypeError):
        pass
    try:
        text = (Path(workspace) / "system" / "snappyHexMeshDict").read_text(errors="replace")
    except OSError:
        return None
    m = re.search(r"relativeOnRetry\s+([-+\d.eE]+)\s*;", text)
    try:
        v = float(m.group(1)) if m else 0.0
    except ValueError:
        return None
    return v if v > 0.0 else None


def planned_first_of(workspace) -> float | None:
    """The first layer height the mesher's dictionary was given (metres), or None when it was given none. A
    snappyHexMesh case with relativeSizes on reads None (its height is a share of each cell, not a height) -
    unless the plan sized it on a plain wall cell (CFDREQ-33): then the height on that cell, the share times it."""
    ws = Path(workspace)
    for rel, key in PLANNED_FIRST_IN:
        try:
            text = (ws / rel).read_text(errors="replace")
        except OSError:
            continue
        plain = None
        if key == "firstLayerThickness" and re.search(r"relativeSizes\s+(true|on|yes)\s*;", text):
            plain = planned_plain_cell_of(ws)
            if plain is None:
                return None
        m = re.search(rf"\b{key}\s+([-+\d.eE]+)\s*;", text)
        if m:
            try:
                v = float(m.group(1)) * (plain or 1.0)
            except ValueError:
                return None
            return v if v > 0.0 else None
    return None


#: CFDREQ-905: what the two layer figures mean, said once
FULL_STACK_WORDS = "share of the wall's area with every planned layer, its first cell at the planned height"
ANY_LAYER_WORDS = "share of the wall's area with at least one layer"


def layer_figures(per: dict) -> dict:
    """CFDREQ-905: THE TWO LAYER FIGURES, both by wall area over every wall patch of census(): full_stack_area_pct (every
    planned layer, the first cell at the plan - by shape alone when the census had no plan) and any_layer_area_pct,
    with their words. {} when nothing was measured."""
    rows = [v for v in (per or {}).values() if isinstance(v, dict) and v.get("area_m2")]
    area = sum(float(v["area_m2"]) for v in rows)
    if not rows or area <= 0:
        return {}
    at_plan = all("area_full_at_plan" in v for v in rows)
    full = sum(float(v["area_full_at_plan"] if at_plan else v["area_with_full_layers"]) * float(v["area_m2"])
               for v in rows)
    anyl = sum(float(v["area_with_any_layer"]) * float(v["area_m2"]) for v in rows)
    return {"full_stack_area_pct": round(100.0 * full / area, 2), "any_layer_area_pct": round(100.0 * anyl / area, 2),
            "full_stack_basis": "at_plan" if at_plan else "shape", "full_stack_words": FULL_STACK_WORDS,
            "any_layer_words": ANY_LAYER_WORDS}


#: CFDREQ-910 (placeholder id): the median jump from a whole stack's last layer to the cell over it past which the result
#: warns. The CFD board's last-layer-to-core band starts at 0.3 by cell volume; by height a tetrahedron over a triangle
#: of side a is 0.82 a high and the hex core's stack aims its last layer at 0.15 a (plan.TOP_MIN_REL), a jump of 5.4 -
#: so past 5 the stack stops short of what the plan itself aims at (lab, 3 Dec: 5 layers from 0.05 mm typed on the
#: straight pipe end near 0.1 mm under 3.3 mm cells, about 30 times)
CORE_JUMP_WARN = 5.0
#: LAD-cfd-tmp5: one measure for the jump (core_jump's middle value), foreseen by the plan, judged by the verdict
RULE_CORE_JUMP = "LAD-cfd-tmp5"


def core_jump(per: dict) -> dict:
    """CFDREQ-910: {median, p95, worst, area_pct} of the jump from a whole stack's last layer to the cell over it, over
    every wall patch of census() (median and p95 area-weighted by patch, worst the largest), plus "words" - a plain
    warning when the median is past CORE_JUMP_WARN. {} when no whole stack was measured."""
    rows = [v for v in (per or {}).values() if isinstance(v, dict) and v.get("core_jump_median") is not None]
    if not rows:
        return {}
    w = np.array([float(v["area_m2"]) * float(v.get("core_jump_area") or 0.0) for v in rows])
    if w.sum() <= 0:
        return {}
    med = float(np.dot(w, [float(v["core_jump_median"]) for v in rows]) / w.sum())
    p95 = float(np.dot(w, [float(v["core_jump_p95"]) for v in rows]) / w.sum())
    worst = max(float(v["core_jump_max"]) for v in rows)
    area = sum(float(v["area_m2"]) for v in (per or {}).values() if isinstance(v, dict) and v.get("area_m2")) or 1.0
    out = {"median": round(med, 1), "p95": round(p95, 1), "worst": round(worst, 1),
           "area_pct": round(100.0 * float(w.sum()) / area, 1), "warn_above": CORE_JUMP_WARN, "rule": "CFDREQ-910"}
    if med > CORE_JUMP_WARN:
        # LAD-cfd-tmp5: ONE FIGURE, SAID AS WHAT IT IS - the cell just above the last layer, its height over the last
        # layer's, the middle value over the wall (the worst is kept in the record, never said beside it)
        out["words"] = (f"The cells just above the wall layers are about {med:.0f} times the last layer's height "
                        f"(the middle value over the wall). A jump over {CORE_JUMP_WARN:g} times can spoil the flow "
                        "near the wall: use more layers or a larger growth so the last layer ends closer to the cell "
                        "size.")
    return out


def _stack_over(rows: list, planned_m: float) -> dict:
    """LAD-cfd-tmp40: from census()'s stack_all_q_m (each patch's whole-stack height at 5% steps of its area): the
    middle height built over the walls (bare counted 0) and the share of the wall at least half `planned_m` tall."""
    hs, ws = [], []
    for v in rows:
        q = v.get("stack_all_q_m")
        if not isinstance(q, list) or len(q) != 21 or any(x is None for x in q):
            return {}
        # each 5% step of the patch's area stands at the height between its two ends
        hs += [0.5 * (float(q[i]) + float(q[i + 1])) for i in range(20)]
        ws += [float(v["area_m2"]) / 20.0] * 20
    h, w = np.asarray(hs), np.asarray(ws)
    o = np.argsort(h)
    c = np.cumsum(w[o]) / max(float(w.sum()), 1e-300)
    return {"stack_planned_m": float(planned_m),
            "stack_built_p50_m": float(h[o][min(len(o) - 1, int(np.searchsorted(c, 0.5)))]),
            "stack_half_height_pct": round(100.0 * float(w[h >= 0.5 * planned_m].sum()) / max(float(w.sum()), 1e-300), 1)}


def built_layers(per: dict, n_layers: int, asked: int | None = None, planned_stack_m: float | None = None) -> dict:
    """LAD-cfd-tmp39: the layers BUILT, over every wall patch of census(), the way the stack is reported: {asked (the
    user's count, else the plan's), aimed (`n_layers`, the count the mesher was given), the middle count built by wall
    area (median_built), the share of the wall with at least half the asked (half_area_pct, half rounded up), the
    share with all the ASKED (full_area_pct, LAY-tmp1: 0 when fewer were aimed), the share with all the aimed
    (full_aimed_area_pct), how the cells were told (basis)}; with `planned_stack_m` (LAD-cfd-tmp40)
    the stack's height too (_stack_over). {} when nothing was measured."""
    rows = [v for v in (per or {}).values() if isinstance(v, dict) and v.get("area_m2") and v.get("layers_by_area")]
    n = int(n_layers)
    if not rows or n <= 0:
        return {}
    want = int(asked) if asked and int(asked) > 0 else n
    area: dict[int, float] = {}
    for v in rows:
        for k, sh in v["layers_by_area"].items():
            area[int(k)] = area.get(int(k), 0.0) + float(sh) * float(v["area_m2"])
    tot = sum(area.values())
    if tot <= 0:
        return {}
    ks = sorted(area)
    acc, med = 0.0, ks[-1]
    for k in ks:
        acc += area[k]
        if acc >= 0.5 * tot:
            med = k
            break
    half = (want + 1) // 2
    bases = {str(v.get("layer_count_basis") or "shape") for v in rows}
    out = {"rule": "LAD-cfd-tmp39", "asked": want, "aimed": n, "median_built": int(min(med, n)), "half_of_asked": half,
           # a count over the aimed is not counted (the census stops there): half of an ask past it is never met
           "half_area_pct": (round(100.0 * sum(a for k, a in area.items() if k >= half) / tot, 2) if half <= n
                             else 0.0),
           # LAY-tmp1: ONE full stack - every ASKED layer (none where fewer were aimed); every aimed one said apart
           "full_area_pct": (round(100.0 * sum(a for k, a in area.items() if k >= want) / tot, 2) if want <= n
                             else 0.0),
           "full_aimed_area_pct": round(100.0 * sum(a for k, a in area.items() if k >= n) / tot, 2),
           "basis": bases.pop() if len(bases) == 1 else "mixed"}
    if planned_stack_m and planned_stack_m > 0:
        out.update(_stack_over(rows, float(planned_stack_m)))
    return out


def height_quality(per: dict) -> dict:
    """CFDREQ-14: the quality record's figures for the wall's first cell against the planned first layer, from
    census() with a plan: the layer coverage counted at that height (layer_coverage_pct, with the count by shape
    kept as layer_coverage_shape_pct), the first cell (median), the plan, their ratio and the share of the wall
    at the plan. {} when the census had no plan."""
    s = wall_summary(per)
    if "planned_first_m" not in s:
        return {**{k: v for k, v in (("layer_first_cell_m", s.get("first_cell_m")),) if v is not None},
                **first_layer_quality(per)}
    out = {**first_layer_quality(per), "layer_coverage_basis": "height", "layer_first_planned_m": s["planned_first_m"],
           "layer_area_at_plan_pct": s["area_at_plan_pct"], "layer_coverage_at_plan_pct": s["coverage_at_plan_pct"]}
    if s.get("area_full_at_plan_pct") is not None:
        out["layer_area_full_at_plan_pct"] = s["area_full_at_plan_pct"]
    if s.get("first_cell_m") is not None:
        out["layer_first_cell_m"] = s["first_cell_m"]
        out["layer_first_vs_plan"] = s.get("first_vs_plan")
    for k in ("area_first_at_plan_pct", "area_under_jump_pct", "next_over_first", "area_at_ask_pct",
              "plain_area_pct", "plain_first_vs_ask", "finer_area_pct", "finer_first_vs_ask", "under_ask_area_pct",
              "under_first_vs_ask", "over_ask_area_pct", "over_first_vs_ask", "area_treated_pct",
              "small_cells_area_pct", "small_first_vs_ask", "miss_thick_area_pct", "miss_thin_area_pct",
              "miss_plain_small_area_pct"):
        if s.get(k) is not None:
            out[f"layer_{k}"] = s[k]
    return out


def wall_summary(per: dict) -> dict:
    """The figures of census() over all its wall patches, weighted by area (faces for the coverage): the
    first cell (median of the patches' medians by area), and, with a plan, the share of the wall at it,
    the coverage there and the first cell over the plan. {} when nothing was measured."""
    rows = [v for v in (per or {}).values() if isinstance(v, dict) and v.get("area_m2")]
    if not rows:
        return {}
    area = sum(float(v["area_m2"]) for v in rows) or 1.0
    faces = sum(int(v["faces"]) for v in rows) or 1
    meds = [v for v in rows if v.get("first_cell_m") is not None]
    out: dict = {}
    if meds:
        meds.sort(key=lambda v: float(v["first_cell_m"]))
        c, half = 0.0, 0.5 * sum(float(v["area_m2"]) for v in meds)
        for v in meds:
            c += float(v["area_m2"])
            if c >= half:
                out["first_cell_m"] = float(v["first_cell_m"])
                break
    planned = [v for v in rows if v.get("planned_first_m")]
    if planned:
        p = float(planned[0]["planned_first_m"])
        out["planned_first_m"] = p
        out["area_at_plan_pct"] = round(100.0 * sum(float(v.get("area_at_plan") or 0.0) * float(v["area_m2"])
                                                    for v in planned) / area, 2)
        out["coverage_at_plan_pct"] = round(sum(float(v.get("coverage_at_plan_pct") or 0.0) * int(v["faces"])
                                                for v in planned) / faces, 2)
        if all("area_full_at_plan" in v for v in planned):
            out["area_full_at_plan_pct"] = round(100.0 * sum(float(v["area_full_at_plan"]) * float(v["area_m2"])
                                                             for v in planned) / area, 2)
        if out.get("first_cell_m") is not None:
            out["first_vs_plan"] = round(out["first_cell_m"] / p, 2)
        # CFDREQ-24: the wall share at the planned height with no jump to the cell above, the share under one, and
        # the cell above over the first cell (the largest patch's median)
        if all("area_at_ask" in v for v in planned):
            out["area_at_ask_pct"] = round(100.0 * sum(float(v["area_at_ask"]) * float(v["area_m2"])
                                                       for v in planned) / area, 2)
        if all("area_treated" in v for v in planned):
            out["area_treated_pct"] = round(100.0 * sum(float(v["area_treated"]) * float(v["area_m2"])
                                                        for v in planned) / area, 2)
            for k in ("miss_thick_area", "miss_thin_area", "miss_plain_small_area"):
                out[f"{k}_pct"] = round(100.0 * sum(float(v.get(k) or 0.0) * float(v["area_m2"]) for v in planned)
                                        / area, 2)
        for tag, key in (("plain", "plain_area"), ("finer", "finer_area"), ("under", "under_ask_area"),
                         ("over", "over_ask_area"), ("small", "small_cells_area")):
            have = [v for v in planned if v.get(key) is not None]
            if have:
                a = sum(float(v[key]) * float(v["area_m2"]) for v in have)
                out[f"{key}_pct"] = round(100.0 * a / area, 2)
                big = max(have, key=lambda v: float(v[key]) * float(v["area_m2"]))
                out[f"{tag}_first_vs_ask"] = big.get(f"{tag}_first_vs_ask")
        if all("area_first_at_plan" in v for v in planned):
            for k in ("area_first_at_plan", "area_under_jump"):
                out[f"{k}_pct"] = round(100.0 * sum(float(v.get(k) or 0.0) * float(v["area_m2"])
                                                    for v in planned) / area, 2)
            ratios = [v for v in planned if v.get("next_over_first") is not None]
            if ratios:
                out["next_over_first"] = float(max(ratios, key=lambda v: float(v["area_m2"]))["next_over_first"])
    return out


def layer_census(polymesh, n_layers: int, patches) -> dict:
    """census() without the reason: {} when the mesh cannot be measured or no layers were asked."""
    out, why = census(polymesh, n_layers, patches)
    if why:
        logger.info("layer census: not measured - %s", why)
    return out


def requested_layers(meshdict) -> int:
    """nLayers asked for in a cfMesh meshDict (the largest, if several); 0 when none."""
    try:
        text = Path(meshdict).read_text(errors="replace")
    except OSError:
        return 0
    found = [int(n) for n in re.findall(r"nLayers\s+(\d+)\s*;", text)]
    return max(found) if found else 0


_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
          "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15, "twenty": 20}
_NUM = r"\b(\d{1,2}|" + "|".join(_WORDS) + r")"
#: a layer word near a bare "N layers": only then is it a near-wall layer count
_LAYER_CONTEXT = re.compile(r"prism|boundary|inflation|near[- ]wall|y\+|\bwall", re.I)
_STATED = (
    # "5 prism layers", "five boundary layers", "10 inflation layers", "5 near-wall layers"
    # "5 prism boundary layers", "five wall boundary layers": up to three layer words in a row
    re.compile(_NUM + r"\s+(?:(?:prism(?:atic)?|boundary|inflation|near[- ]wall|wall)[\s-]*){1,3}"
               r"layers?\b", re.I),
    # "5 layers" - counted only with a layer word around it
    re.compile(_NUM + r"\s+layers\b", re.I),
    # "n_layers = 5", "nLayers 5"
    re.compile(r"\bn_?layers\s*[:=]?\s*(\d{1,2})\b", re.I),
)


def stated_layers(text: str) -> int:
    """The number of near-wall layers a request states ("Resolve the near-wall flow with 5 prism
    layers"), or 0 when it states none. The largest stated count wins: a request that asks for
    "5 prism layers" is not met by 2."""
    text = str(text or "")
    found: list[int] = []
    for i, rx in enumerate(_STATED):
        for m in rx.finditer(text):
            if i == 1 and not _LAYER_CONTEXT.search(text[max(0, m.start() - 80):m.end() + 80]):
                continue
            tok = m.group(1).lower()
            n = _WORDS[tok] if tok in _WORDS else int(tok)
            if 0 < n <= 50:
                found.append(n)
    return max(found) if found else 0


def requested_layers_for(workspace) -> tuple[int, int, int]:
    """(target, stated in the request, written in the meshDict) for a cfMesh workspace. The target
    is the request's count when it states one, else the meshDict's: what the user asked for is
    what the delivered layers are measured against."""
    from meshpipeline.engines.workspace_facts import read_request_txt

    ws = Path(workspace)
    stated = stated_layers(read_request_txt(ws))
    in_dict = requested_layers(ws / "system" / "meshDict")
    return (stated or in_dict), stated, in_dict


__all__ = ["ASK_BAND", "CENSUS_MAX_CELLS", "CORE_JUMP_WARN", "GROWTH_MAX", "LAYER_CELLS_FILE", "PLAIN_CELL_KEY",
           "PLANNED_FIRST_IN", "PLAN_FIRST_TOL", "built_layers", "census", "extruded_layer_cells", "core_jump", "height_quality", "layer_census", "planned_first_of", "planned_plain_cell_of", "requested_layers", "requested_layers_for", "stated_layers",
           "wall_summary"]
